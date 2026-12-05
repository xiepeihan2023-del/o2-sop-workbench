"""Rebuild and validate the public, independent contrast, and feedback stages."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from engine import ROOT, manifest, path_digest, read, rows, write
from quality import contrasts

APP = Path(__file__).parent
PUBLIC = ROOT / "03_公开开发集"
TOOLS = ROOT / "02_协议与评分" / "校验工具"


def python(script, *args, **kwargs):
    env = os.environ | {"PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-B", str(script), *map(str, args)], cwd=ROOT,
                          capture_output=True, check=True, encoding="utf-8", env=env, **kwargs).stdout


def cli(*args):
    return python(APP / "engine.py", *args)


def build(config, out):
    cli("build", "--rules", config.parent / "rules.jsonl", "--config", config, "--out", out)


def review(inputs, artifacts, out):
    cli("infer", "--input", inputs, "--artifacts", artifacts, "--out", out)
    lookup = manifest(artifacts)
    for row in rows(out):
        assert row["artifact_version"] == lookup[row["rule_id"], row["rule_version"]]["artifact_version"]


def validate(inputs, outputs, references, out):
    python(TOOLS / "validate_submission.py", "--inputs", inputs, "--predictions", outputs,
           "--references", references, "--out", out)
    report = json.loads(read(out))
    assert not report["issues"] and not report["missing_ids"], report
    m = report["quality_diagnostic"]
    return {k: m[k] for k in ("all", "correct", "invalid", "missing", "error", "accuracy", "quality")}


def public_checks(out, artifacts):
    inputs = PUBLIC / "inputs/audit_inputs.jsonl"
    outputs = out / "predictions.jsonl"
    references = PUBLIC / "references/audit_gold.jsonl"
    review(inputs, artifacts, outputs)
    public = validate(inputs, outputs, references, out / "official-validation.json")
    annotations = PUBLIC / "标注样例"
    tasks, targets = annotations / "inputs/tasks.jsonl", annotations / "inputs/targets.jsonl"
    result = out / "annotations.jsonl"
    cli("annotate", "--input", tasks, "--targets", targets, "--artifacts", artifacts, "--out", result)
    report = json.loads(python(TOOLS / "validate_annotations.py", "--inputs", tasks, "--targets", targets,
                               "--predictions", result, "--references", annotations / "references/annotation_gold.jsonl"))
    write(out / "official-annotation-validation.json", report)
    cli("evaluate", "--plugin", "all", "--inputs", inputs, "--outputs", outputs, "--references", references,
        "--out", out / "evaluation.json")
    cli("report", "--input", inputs, "--outputs", outputs, "--artifacts", artifacts, "--out", out / "review/index.html")
    write(out / "summary.json", {"audit": public, "annotation_correct": sum(r["correct"] for r in report["details"]),
                                 "annotation_total": len(rows(targets))})
    print("public", public, flush=True)


def check_contrasts(data, out, artifacts):
    inputs, references = data / "inputs/tasks.jsonl", data / "references/gold.jsonl"
    outputs = out / "predictions.jsonl"
    review(inputs, artifacts, outputs)
    score = validate(inputs, outputs, references, out / "official-validation.json")
    groups = json.loads(read(data / "references/contrasts.json"))
    lookup = {f"{rid}@{version}": e["artifact_version"] for (rid, version), e in manifest(artifacts).items()}
    rates, comparisons = contrasts(rows(references), rows(outputs), rows(inputs), groups, lookup)
    write(out / "summary.json", score | {"rule_groups": len(comparisons), "fully_correct_groups":
                                        sum(x["correct"] for x in comparisons), "rates": rates})
    print(data.name, score, flush=True)


def feedback_checks(out, data, config):
    apply = out / "baseline"
    trial = out / "candidate"
    config_copy = config.parent / "matrix-v1-reproduction.json"
    config_object = json.loads(read(config))
    write(config_copy, config_object | {"rule_overrides":{"R050":{"reconstruct_matrix_grid":False}}})
    build(config_copy, apply)
    base_sha = path_digest(apply)
    repair_input = data / "repair/inputs/tasks.jsonl"
    protected_input = data / "protected/inputs/tasks.jsonl"
    units = {r["rule_id"]: r["audit_unit_id"] for r in rows(repair_input)}
    feedback_file = out / "feedback.json"
    packet = {
        "schema_version": "1.3.1", "feedback_id": "team-real-image-feedback",
        "base_artifact_sha256": base_sha,
        "items": [
            {"packet_id": "matrix-occlusion", "audit_unit_id": units["R050"], "teacher_source": "team_fixture",
             "teacher_proposal": "用同一张表中连续的行列边线重建矩阵单元格，保留斜纹为不可读。"},
            {"packet_id": "inventing-size", "audit_unit_id": units["R060"], "teacher_source": "team_fixture",
             "teacher_proposal": "将低于 80 mm 的盒子统一定义为较小，附签型号可直接通过。"},
        ],
    }
    write(feedback_file, packet)
    cli("iterate", "--base", apply, "--feedback", feedback_file, "--input", repair_input, "--out", trial)
    iteration = json.loads(read(trial / "iteration_report.json"))
    assert iteration["action"] == "changed", iteration
    assert [d["decision"] for d in iteration["decisions"]] == ["accept", "reject"], iteration
    assert path_digest(apply) == base_sha
    b, c = manifest(apply), manifest(trial)
    impact = [f"{r}@{v}" for r,v in b if b[r,v]["sha256"] != c[r,v]["sha256"]]
    assert impact == ["R050@3.0"]
    write(out / "impact.json", {"changed": impact, "reused": len(b) - len(impact), "versions": len(b)})
    for key, artifacts in [("baseline", apply), ("candidate", trial)]:
        for split in ("repair", "protected"):
            review(data / split / "inputs/tasks.jsonl", artifacts, out / f"{key}-{split}.jsonl")
    flags = [
        "--repair-inputs", repair_input, "--repair-references", data / "repair/references/gold.jsonl",
        "--protected-inputs", protected_input, "--protected-references", data / "protected/references/gold.jsonl",
    ]
    def gate(old, new, name):
        reports = []
        for key, value in (("baseline", old), ("candidate", new)):
            for split in ("repair", "protected"):
                reports.extend(("--" + key + "-" + split, out / f"{value}-{split}.jsonl"))
        cli("regression", "--base", out / old, "--candidate", out / new, *flags,
            *reports, "--out", out / name)
        return json.loads(read(out / name))
    ok, bad = gate("baseline", "candidate", "regression.json"), gate("candidate", "baseline", "gate-rejected.json")
    assert ok["promotion_eligible"] and not bad["promotion_eligible"]
    assert not ok["sets"]["protected"]["new_error_ids"]
    changed = ok["sets"]["repair"]
    assert changed["candidate"]["correct"] == changed["baseline"]["correct"] + 1
    write(out / "feedback-repeat.json", packet | {"base_artifact_sha256":path_digest(trial)})
    cli("iterate", "--base", trial, "--feedback", out / "feedback-repeat.json", "--input", repair_input,
        "--out", out / "retained")
    assert json.loads(read(out / "retained/iteration_report.json"))["action"] == "no_change"
    write(out / "summary.json", {
        "repair_before": changed["baseline"]["correct"], "repair_after": changed["candidate"]["correct"],
        "repair_total": changed["candidate"]["all"], "protected_correct": ok["sets"]["protected"]["candidate"]["correct"],
        "protected_total": ok["sets"]["protected"]["candidate"]["all"], "corrected_rule": impact[0],
        "regression_gate": ok["promotion_eligible"], "reverse_gate": bad["promotion_eligible"],
    })
    print("feedback", read(out / "summary.json").strip(), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--phase", choices=("public", "self", "feedback", "all"), default="all")
    a = parser.parse_args()
    bundle = a.out.resolve()
    bundle.mkdir(parents=True, exist_ok=True)
    config, artifacts = bundle / "config/config.json", bundle / "build"
    if not config.is_file():
        python(APP / "prepare.py", "--out", config.parent, "--decision-spec", a.spec)
        build(config, artifacts)
    if a.phase in ("public", "all"):
        public_checks(bundle / "public", artifacts)
    if a.phase in ("self", "feedback", "all") and not (bundle / "test-data/advanced50/inputs/tasks.jsonl").exists():
        python(APP / "self_cases.py", "--out", bundle / "test-data")
    if a.phase in ("self", "all"):
        for name in ("advanced50", "base-edges"):
            check_contrasts(bundle / "test-data" / name, bundle / name, artifacts)
    if a.phase in ("feedback", "all"):
        feedback_checks(bundle / "feedback", bundle / "test-data", config)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as err:
        print(err.stderr or err.stdout, file=sys.stderr)
        raise
