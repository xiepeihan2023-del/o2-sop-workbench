"""Evaluation subprocess. References enter through this boundary only."""
from collections import Counter
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import re

from engine import encoded, read, rows, write
from contracts import bbox_ok, iou, prediction_errors
from quality import gate, metric
from normalization import annotation_values_equal


def conclusion(inputs, outputs, references, context=None):
    result = metric(references, outputs, inputs)
    diagnostics = [{"audit_unit_id": uid, "outcome": outcome,
                    "correct": uid in result["correct_ids"], "issues": result["issues"].get(uid, [])}
                   for uid, outcome in result["outcomes"].items()]
    return {k: v for k, v in result.items() if k not in ("outcomes", "correct_ids", "issues")}, diagnostics


def support(item, ref):
    text = item.get("fact")
    if not isinstance(text, str):
        return "unverified_content"
    matching_text = [f for f in ref.get("visible_facts", [])
                     if isinstance(f, dict) and f.get("readable") is True
                     and annotation_values_equal(text, f.get("text"))]
    if any(iou(item.get("bbox"), f.get("bbox")) >= .5 for f in matching_text):
        return "supported_by_reference"
    cell = re.fullmatch(r"组件 ([^ ]+) × 型号 ([^：]+)：(斜纹不可读|黑点表示有记录|空白表示无记录)", text)
    if cell:
        expected = ref.get("shape", {}).get("matrix_cells", {}).get(cell[1] + "\t" + cell[2])
        if expected and iou(item.get("bbox"), expected.get("bbox")) >= .5:
            wanted = {"斜纹不可读": None, "黑点表示有记录": "有记录", "空白表示无记录": "无记录"}[cell[3]]
            return "supported_by_reference" if expected.get("value") == wanted else "contradicted_by_reference"
    if matching_text and "bbox" in item:
        return "text_found_region_mismatch"
    return "unverified_content"


def evidence(inputs, outputs, references, context=None):
    tasks = {t["audit_unit_id"]: t for t in inputs}
    gold = {r["audit_unit_id"]: r for r in references}
    counts = Counter(p.get("audit_unit_id") for p in outputs if isinstance(p, dict)
                     and isinstance(p.get("audit_unit_id"), str))
    diagnostics = []
    for output in outputs:
        uid = output.get("audit_unit_id") if isinstance(output, dict) else None
        uid = uid if isinstance(uid, str) else None
        if uid not in tasks or counts[uid] > 1:
            diagnostics.append({"audit_unit_id": uid, "status": "unknown_or_duplicate_unit"})
            continue
        errors = prediction_errors(output, tasks[uid])
        items = output.get("evidence", [])
        if not isinstance(items, list):
            diagnostics.append({"audit_unit_id": uid, "status": "invalid_evidence_array"})
            continue
        if not items and errors:
            diagnostics.append({"audit_unit_id": uid, "status": "invalid_structure", "contract_issues": errors})
        for item in items:
            if not isinstance(item, dict):
                diagnostics.append({"audit_unit_id": uid, "status": "invalid_evidence"})
                continue
            anchor = {"material_id": item.get("material_id"), "page_index": item.get("page_index")}
            same_page = [m for m in tasks[uid]["materials"] if all(m[k] == v for k, v in anchor.items())]
            refs = [e for e in gold.get(uid, {}).get("evidence", [])
                    if all(e.get(k) == v for k, v in anchor.items())]
            status = "unverified_content"
            if not same_page or type(anchor["page_index"]) is not int:
                status = "invalid_material_or_page"
            elif "bbox" in item and not bbox_ok(item["bbox"]):
                status = "invalid_bbox"
            elif not errors:
                tested = [support(item, ref) for ref in refs]
                status = next((s for s in ("supported_by_reference", "contradicted_by_reference",
                                           "text_found_region_mismatch") if s in tested), "unverified_content")
            diagnostics.append({"audit_unit_id": uid, **anchor, "status": status, "contract_issues": errors})
    totals = Counter(d["status"] for d in diagnostics)
    return {"status_counts": dict(totals), "verified_count": totals["supported_by_reference"]}, diagnostics


def comparison(inputs, baseline, candidate, references):
    before = metric(references, baseline, inputs)
    after = metric(references, candidate, inputs)
    old, new = set(before["correct_ids"]), set(after["correct_ids"])
    outcomes = {}
    for uid in before["outcomes"]:
        outcomes[uid] = "fixed" if uid in new - old else "regressed" if uid in old - new else "unchanged_correctness"
    return dict(Counter(outcomes.values())), [{"audit_unit_id": uid, "status": value} for uid, value in outcomes.items()]


def compare(a):
    metrics, units = comparison(rows(a.inputs), rows(a.baseline), rows(a.candidate), rows(a.references))
    write(a.out, {"metrics": metrics, "units": units})


def regression(a):
    from engine import manifest, path_digest
    versions = {
        tag: {f"{rid}@{version}": e["artifact_version"] for (rid, version), e in manifest(directory).items()}
        for tag, directory in [("baseline", a.base), ("candidate", a.candidate)]
    }
    result = gate(rows(a.repair_references), rows(a.repair_inputs),
                  rows(a.protected_references), rows(a.protected_inputs),
                  {name: rows(getattr(a, name)) for name in
                   ("baseline_repair", "baseline_protected", "candidate_repair", "candidate_protected")}, versions)
    write(a.out, result | {"schema_version": "1.3.1", "baseline_sha256": path_digest(a.base),
                          "candidate_sha256": path_digest(a.candidate)})


def registry():
    file = Path(os.environ.get("O2_PLUGIN_MANIFEST", Path(__file__).with_name("plugins.json")))
    return {p["plugin_id"]: p for p in json.loads(read(file))}


PLUGINS = registry()


def evaluate(a):
    disabled = {s.strip() for s in os.environ.get("O2_DISABLED_PLUGINS", "").split(",")}
    ids = list(PLUGINS) if a.plugin == "all" else [a.plugin]
    reports = []
    for name in ids:
        plugin = PLUGINS.get(name, {})
        report = {"plugin_id": name, "plugin_version": plugin.get("plugin_version", "unregistered"),
                  "input_schema_version": "1.3.1", "metrics": {}, "diagnostics": [],
                  "errors": [], "invocations": 0}
        if name in disabled:
            report["status"] = "disabled"
        elif name not in PLUGINS:
            report["errors"].append({"code": "unregistered_plugin"})
        else:
            try:
                payload = {"entrypoint": plugin["entrypoint"],
                           "paths": [str(Path(path).resolve()) for path in (a.inputs, a.outputs, a.references)],
                           "context": {"schema_version": "1.3.1", "purpose": "public_development"}}
                report["invocations"] = 1
                result = subprocess.run([sys.executable, str(Path(__file__).resolve())],
                                        input=encoded(payload), encoding="utf-8", capture_output=True,
                                        timeout=float(os.environ.get("O2_PLUGIN_TIMEOUT", "20")), check=True)
                data = json.loads(result.stdout)
                if not isinstance(data["metrics"], dict) or not all(isinstance(data[k], list)
                        for k in ("diagnostics", "errors")):
                    raise ValueError("invalid_plugin_report")
                report.update(data)
            except subprocess.TimeoutExpired:
                report["errors"].append({"code": "plugin_timeout"})
            except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError) as err:
                detail = err.stderr if isinstance(err, subprocess.CalledProcessError) else str(err)
                report["errors"].append({"code": "plugin_failed", "detail": detail[-1000:]})
        reports.append(report)
    write(a.out, {"reports": reports} if a.plugin == "all" else reports[0])


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.modules["evaluate"] = sys.modules[__name__]
    payload = json.load(sys.stdin)
    module, func = payload["entrypoint"].rsplit(":", 1)
    worker = getattr(importlib.import_module(module), func)
    arguments = [*(rows(path) for path in payload["paths"]), payload["context"]]
    before = encoded(arguments)
    result = worker(*arguments)
    if encoded(arguments) != before:
        raise ValueError("plugin_mutated_inputs")
    if isinstance(result, tuple):
        result = {"metrics": result[0], "diagnostics": result[1], "errors": []}
    print(encoded({k: result[k] for k in ("metrics", "diagnostics", "errors")}))
