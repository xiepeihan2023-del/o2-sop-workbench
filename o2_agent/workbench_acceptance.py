"""Exercise the 16 workbench tasks through the real loopback HTTP interface."""

import argparse
from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import quote
from zipfile import ZipFile

from engine import ROOT, encoded, manifest, path_digest, read, rows, write

APP = Path(__file__).parent


class Client:
    def __init__(self, port):
        self.port = port

    def call(self, route, payload=None, *, binary=False, status=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET" if payload is None else "POST", route,
                         None if payload is None else json.dumps(payload).encode(),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = response.read()
            if response.status != status:
                raise AssertionError(f"{route} HTTP {response.status}: {data[:700]!r}")
            return data if binary else json.loads(data)
        finally:
            conn.close()

    def post(self, key, data, *, status=200):
        return self.call(f"/api/{key}", data, status=status)

    def state(self):
        return self.call("/api/state")

    def wait(self, predicate, seconds=180):
        stop = time.monotonic() + seconds
        last = None
        while time.monotonic() < stop:
            last = self.state()
            if result := predicate(last):
                return result
            time.sleep(.06)
        jobs = Counter(j["status"] for j in last.get("jobs", [])) if last else {}
        raise TimeoutError(f"workbench job did not reach expected state: {jobs}")


def job(state, uid):
    return next((j for j in state["jobs"] if j["id"] == uid), {})


def wait_job(client, uid, statuses):
    return client.wait(lambda s: job(s, uid) if job(s, uid).get("status") in statuses else None)


@contextmanager
def station(directory, config):
    with (directory / "server.log").open("ab") as log:
        process = subprocess.Popen(
            [sys.executable, "-u", str(APP / "workbench.py"), "--state", str(directory / "state"),
             "--config", str(config), "--port", "0"], cwd=ROOT,
            stdout=subprocess.PIPE, stderr=log, encoding="utf-8",
        )
        try:
            first = process.stdout.readline()
            if not first.startswith("O2") or "127.0.0.1:" not in first:
                raise RuntimeError("workbench_failed_to_start, see server.log")
            port = int(first.split("127.0.0.1:")[1].split("/")[0])
            yield Client(port)
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=12)


def relative(path):
    return Path(path).resolve().relative_to(ROOT.resolve()).as_posix()


def browser_check(client, out, run_id, unit_id, executable):
    from playwright.sync_api import sync_playwright, expect

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=executable, args=["--no-first-run"])
        page = browser.new_page(viewport={"width": 1440, "height": 1024})
        failures = []
        page.on("pageerror", lambda e: failures.append(str(e)))
        page.goto(f"http://127.0.0.1:{client.port}/")
        page.get_by_role("button", name="管理设置", exact=True).click()
        expect(page.locator("#ruleCounts")).to_contain_text("进阶 60 条")
        expect(page.get_by_role("button", name="导入赛方规则")).to_be_visible()
        page.get_by_role("button", name="构建与恢复").click()
        expect(page.locator("#batches")).to_contain_text("已构建 60")
        page.get_by_role("button", name="审核", exact=True).click()
        page.locator("#runChoice").select_option(run_id)
        page.locator(f'button[data-unit="{unit_id}"]').click()
        expect(page.locator("#detail img").first).to_be_visible()
        expect(page.locator("#detail .box").first).to_be_visible()
        expect(page.locator("#detail img").first).to_have_js_property("complete", True)
        page.screenshot(path=str(out / "evidence-view.png"), full_page=True)
        page.get_by_role("button", name="管理设置", exact=True).click()
        page.get_by_role("button", name="版本与对比").click()
        expect(page.get_by_role("button", name="激活候选")).to_be_visible()
        expect(page.get_by_role("button", name="回滚到此基线")).to_be_visible()
        page.get_by_role("button", name="评估插件", exact=True).click()
        expect(page.get_by_role("button", name="证据依据 · 停用")).to_be_visible()
        browser.close()
        if failures:
            raise AssertionError(failures)
    return {"viewport": [1440,1024], "screenshot": "evidence-view.png", "javascript_errors": failures}


def operator_check(bundle, output, executable):
    """Start from a blank station and complete a reviewer handoff in Edge."""
    from playwright.sync_api import sync_playwright, expect

    output.mkdir()
    inputs = ROOT / "03_公开开发集/inputs/audit_inputs.jsonl"
    sample = rows(bundle / "public/predictions.jsonl")
    mismatched = next(p for p in sample if p["label"] == "reject" and p["rule_id"] == "B001"
                      and p["reason"] == "包装或附签编号须与关联证明一致。")
    uncertain = next(p for p in sample if p["label"] == "ambiguous" and p["rule_id"] == "B001")
    uid = mismatched["audit_unit_id"]
    task = next(t for t in rows(inputs) if t["audit_unit_id"] == uid)
    package = output / "审核资料样例.zip"
    with ZipFile(package, "w") as archive:
        archive.writestr("样例/audit_inputs.jsonl", encoded(task) + "\n")
        for material in task["materials"]:
            relative_path = material["relative_path"]
            archive.write(inputs.parent / relative_path, "样例/" + relative_path)

    with station(output, bundle / "config/config.json") as app, sync_playwright() as p:
        assert app.state()["active"] is None
        browser = p.chromium.launch(headless=True, executable_path=executable, args=["--no-first-run"])
        page = browser.new_page(viewport={"width": 1440, "height": 1000})
        failures = []
        page.on("pageerror", lambda e: failures.append(str(e)))
        url = f"http://127.0.0.1:{app.port}/"
        page.goto(url)
        expect(page.get_by_role("button", name="开始审核")).to_be_enabled()
        expect(page.locator("#statusFilters")).to_contain_text("全部 64")
        expect(page.locator("#adminTabs")).to_be_hidden()
        expect(page.locator("#detail .badge")).to_have_text("通过")
        expect(page.locator("#detail .product-name")).to_have_text("桌面灯")
        expect(page.locator("#detail .attributes")).to_contain_text("可充电")
        expect(page.locator("#detail .reasons")).to_contain_text("标签上的型号与申报一致")

        page.locator('button[data-filter="reject"]').click()
        page.locator(f'button[data-unit="{uid}"]').click()
        expect(page.locator("#detail .badge")).to_have_text("驳回")
        expect(page.locator("#detail .reasons")).to_contain_text("两处不一致")
        expect(page.locator("#detail .reasons")).to_contain_text("QLAB-")
        expect(page.locator("#detail img").first).to_have_js_property("complete", True)
        expect(page.locator("#detail .box").first).to_be_visible()
        expect(page.locator("#detail .trace")).not_to_have_attribute("open", "")
        page.screenshot(path=str(output / "审核员工作台.png"), full_page=False)

        page.locator('button[data-filter="ambiguous"]').click()
        page.locator(f'button[data-unit="{uncertain["audit_unit_id"]}"]').click()
        expect(page.locator("#detail .badge")).to_have_text("待核对")
        expect(page.locator("#detail .reasons")).to_contain_text("看不清")
        page.locator("#reviewPackage").set_input_files(str(package))
        expect(page.locator("#reviewSource option:checked")).to_contain_text("审核资料样例.zip")
        expect(page.locator("#notice")).to_contain_text("已导入 1 项")
        assert app.state()["active"] is None
        page.get_by_role("button", name="开始审核", exact=True).click()
        expect(page.locator("#jobStatus")).to_contain_text("审核完成，共 1 项", timeout=45000)
        expect(page.locator("#unitRows .unit")).to_have_count(1)
        expect(page.locator("#detail .reasons")).to_contain_text("两处不一致")
        result = app.state()
        version = next(v for v in result["versions"] if v["id"] == result["active"])
        assert version["path"] == "o2_agent/runs/release/build"
        job_id = next(j["id"] for j in result["jobs"] if j["kind"] == "infer")

        page.reload()
        expect(page.locator("#runChoice")).to_have_value(job_id)
        expect(page.locator("#detail .badge")).to_have_text("驳回")
        page.set_viewport_size({"width": 412, "height": 880})
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        page.screenshot(path=str(output / "小屏审核.png"), full_page=False)
        browser.close()
        assert not failures, failures
    return {"blank_state_to_demo":64, "outcomes_seen":["通过","驳回","待核对"],
            "zip_to_result":1, "automatic_release_version":version["id"],
            "history_after_reload":job_id, "javascript_errors":failures,
            "screenshots":["operator/审核员工作台.png","operator/小屏审核.png"]}


def acceptance(bundle, out, browser_path):
    out.mkdir(parents=True, exist_ok=False)
    config = out / "config.json"
    plan = json.loads(read(bundle / "config/config.json"))
    plan["decision_spec"] = "decision-spec.json"
    write(config, plan)
    artifacts = bundle / "feedback"
    data = bundle / "test-data" / "repair"
    inputs = relative(data / "inputs/tasks.jsonl")
    refs = relative(data / "references/gold.jsonl")
    checks = {}

    def passed(n, **detail):
        key = f"P-TASK-{n:02}"
        checks[key] = {"status": "passed_local", **detail}
        write(out / "report.json", {"official": False, "checks": checks})
        print(key, "passed", flush=True)

    with station(out, config) as app:
        first = app.post("import", {"official": True})
        state = app.state()
        assert first["created"] == 62 and not first["errors"]
        assert len({r["id"] for r in state["rules"] if r["id"].startswith("R")}) == 60
        passed(1, import_id=first["id"], advanced=60, basic_versions=2)
        repeat = app.post("import", {"official": True})
        assert repeat["created"] == 0 and repeat["reused"] == 62 and len(app.state()["rules"]) == 62
        passed(2, import_id=repeat["id"], reused=62)
        one = state["rules"][3]["source"]
        bad = app.post("import", {"text": "not JSON\n" + json.dumps(one, ensure_ascii=False) + "\n"})
        assert len(bad["errors"]) == 1 and bad["errors"][0]["line"] == 1 and bad["reused"] == 1
        passed(3, import_id=bad["id"], errors=bad["errors"])

        fail_batch = app.post("build", {"rule": "R002@3.0"})
        failed_id = fail_batch["jobs"][0]
        failed = wait_job(app, failed_id, {"failed"})
        assert failed["attempts"][0]["error"] and "decision-spec.json" in failed["error"]["reason"]
        flagged = [j["id"] for j in app.state()["jobs"] if j["status"] == "failed"]
        assert flagged == [failed_id]
        passed(6, failed_jobs=flagged, import_error_count=len(bad["errors"]),
               build_error_code=failed["error"]["code"])
        app.post("pause", {"paused": True})
        (out / "decision-spec.json").write_bytes((bundle / "config/decision-spec.json").read_bytes())
        retried = [app.post("retry", {"id": failed_id}) for _ in range(2)]
        assert all(j["id"] == failed_id and j["status"] == "queued" for j in retried)
        app.post("pause", {"paused": False})
        built = wait_job(app, failed_id, {"built"})
        entry = built["result"]["entry"]
        assert len(built["attempts"]) == 2 and built["attempts"][0]["status"] == "failed"
        assert path_digest(ROOT / built["result"]["artifact"] / entry["path"]) == entry["sha256"]
        passed(4, job_id=failed_id, version=entry["artifact_version"], sha256=entry["sha256"])
        passed(10, job_id=failed_id, attempts=[a["id"] for a in built["attempts"]])

        batch = app.post("build", {})
        assert len(set(batch["jobs"])) == 60
        interrupted = app.wait(lambda s: next((j for j in s["jobs"] if j["status"] == "running"
                                                and j["id"] in batch["jobs"]), None))
        already_built = {j["id"] for j in app.state()["jobs"] if j["status"] == "built"}
        # Context shutdown terminates the live server with its worker active.

    with station(out, config) as app:
        completed_batch = app.wait(lambda s: next((b for b in s["batches"] if b["id"] == batch["id"]
                                                   and b["counts"] == {"built":60}), None))
        state = app.state()
        assert all(job(state, uid)["status"] == "built" for uid in already_built)
        recovered = [j for j in state["jobs"] if j.get("recovered")]
        assert any(a["status"] == "interrupted" for j in recovered for a in j["attempts"])
        for uid in completed_batch["jobs"]:
            j = job(state, uid)
            e = j["result"]["entry"]
            assert path_digest(ROOT / j["result"]["artifact"] / e["path"]) == e["sha256"]
        passed(5, batch_id=batch["id"], counts=completed_batch["counts"])
        passed(11, batch_id=batch["id"], observed_running=interrupted["id"],
               recovered_ids=[j["id"] for j in recovered], prior_built=sorted(already_built))

        base = app.post("version", {"kind":"baseline", "path":relative(artifacts / "baseline")})
        candidate = app.post("version", {"kind":"candidate", "path":relative(artifacts / "candidate")})
        broken = app.post("activate", {"id":candidate["id"], "gate":relative(artifacts / "gate-rejected.json")}, status=400)
        assert "回归门槛" in broken["error"] and app.state()["active"] == base["id"]
        app.post("activate", {"id":candidate["id"], "gate":relative(artifacts / "regression.json")})
        run = app.post("infer", {"inputs":inputs})
        result = wait_job(app, run["id"], {"completed"})
        predictions = rows(ROOT / result["result"]["outputs"])
        regs = manifest(artifacts / "candidate")
        assert all(regs[p["rule_id"], p["rule_version"]]["artifact_version"] == p["artifact_version"] for p in predictions)
        passed(13, job_id=run["id"], candidate_sha256=candidate["sha256"], rejected_gate=broken["error"])

        target = next(p for p in predictions if p["rule_id"] == "R050")
        uid = target["audit_unit_id"]
        evidence = app.call(f"/api/evidence/{run['id']}?uid={quote(uid)}")
        entry = evidence["entry"]
        material = next(e for e in evidence["prediction"]["evidence"] if "bbox" in e)
        source_task = next(t for t in rows(ROOT / inputs) if t["audit_unit_id"] == uid)
        original = next(m for m in source_task["materials"] if m["material_id"] == material["material_id"])
        expected = (ROOT / inputs).parent / original["relative_path"]
        assert app.call(material["media"], binary=True) == expected.read_bytes()
        assert material["page_index"] == original["page_index"]
        passed(7, audit_unit=uid, material_id=material["material_id"], bbox=material["bbox"], page=material["page_index"])
        assert evidence["rule_text"] == next(x["rule_text"] for x in rows(bundle / "config/rules.jsonl")
                                             if x["rule_id"] == "R050")
        passed(8, artifact_version=entry["artifact_version"], sha256=entry["sha256"])
        export = app.call(f"/export/{run['id']}", binary=True)
        assert export == (ROOT / result["result"]["outputs"]).read_bytes()
        assert len(export.splitlines()) == 2
        passed(12, job_id=run["id"], records=2, active_sha256=candidate["sha256"])

        comparison = app.post("compare", {"inputs": inputs, "references":refs,
                                           "baseline":relative(artifacts/"baseline-repair.jsonl"),
                                           "candidate":result["result"]["outputs"]})
        comparison = wait_job(app, comparison["id"], {"completed"})
        assert comparison["result"]["metrics"] == {"fixed":1,"unchanged_correctness":1}
        passed(9, job_id=comparison["id"], metrics=comparison["result"]["metrics"])
        app.post("activate", {"id":base["id"]})
        old_run = app.post("infer", {"inputs":inputs})
        old = wait_job(app, old_run["id"], {"completed"})
        assert app.state()["active"] == base["sha256"] == path_digest(artifacts / "baseline")
        assert next(p for p in rows(ROOT / old["result"]["outputs"]) if p["rule_id"] == "R050")["label"] == "reject"
        passed(14, job_id=old_run["id"], baseline_sha256=base["sha256"])

        app.post("plugin", {"id":"o2.evidence","enabled":False})
        evaluation = app.post("evaluate", {"inputs":inputs,"outputs":result["result"]["outputs"],"references":refs})
        evaluation = wait_job(app, evaluation["id"], {"completed"})
        reports = {r["plugin_id"]:r for r in evaluation["result"]["reports"]}
        disabled = reports["o2.evidence"]
        conclude = reports["o2.conclusion"]
        assert disabled["status"] == "disabled" and disabled["invocations"] == 0
        assert conclude["metrics"]["accuracy"] == 1 and conclude["invocations"] == 1
        passed(15, job_id=evaluation["id"], disabled_invocations=0, enabled_accuracy=1)
        before = app.state()

    with station(out, config) as app:
        after = app.state()
        for key in ("rules","versions","jobs","plugins","activations"):
            assert sorted(x["id"] for x in before[key]) == sorted(x["id"] for x in after[key])
        assert before["active"] == after["active"] and before["plugins"] == after["plugins"]
        assert app.call(f"/api/evidence/{run['id']}?uid={quote(uid)}")["entry"]["sha256"] == entry["sha256"]
        passed(16, object_counts={k:len(after[k]) for k in ("rules","versions","jobs","plugins")},
               active=after["active"])
        if browser_path:
            checks["browser"] = browser_check(app, out, run["id"], uid, browser_path)
            write(out / "report.json", {"official": False, "checks": checks})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--browser")
    a = parser.parse_args()
    acceptance(a.bundle.resolve(), a.out.resolve(), a.browser)
    if a.browser:
        report_path = a.out.resolve() / "report.json"
        report = json.loads(read(report_path))
        report["operator"] = operator_check(a.bundle.resolve(), a.out.resolve() / "operator", a.browser)
        write(report_path, report)


if __name__ == "__main__":
    from collections import Counter
    main()
