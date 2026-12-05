"""Loopback workbench with durable job, version, and review state."""

import argparse
from collections import Counter
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import sqlite3
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, quote, unquote, urlsplit
from uuid import uuid4
import webbrowser

from engine import CAPABILITY, KNOWN_RULES, ROOT, encoded, inside, jsonl, manifest, path_digest, read, rows
from contracts import safe_relative, strict_loads
from evaluate import PLUGINS
from review_intake import UPLOAD_LIMIT, unpack_review
from review_view import material_name, review_view, unit_view

APP = Path(__file__).parent
CLI = APP / "engine.py"
RELEASE = "o2_agent/runs/release"
PUBLIC_TASKS = "03_公开开发集/inputs/audit_inputs.jsonl"


class Store:
    def __init__(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("""CREATE TABLE IF NOT EXISTS objects (
            kind TEXT, key TEXT, data TEXT NOT NULL, PRIMARY KEY (kind, key))""")
        self.connection.commit()
        self.lock = threading.RLock()

    def put(self, kind, key, data):
        with self.lock, self.connection:
            self.connection.execute("INSERT INTO objects VALUES (?, ?, ?) ON CONFLICT(kind,key) DO UPDATE SET data=excluded.data",
                                    (kind, key, encoded(data)))

    def get(self, kind, key, default=None):
        with self.lock:
            row = self.connection.execute("SELECT data FROM objects WHERE kind=? AND key=?", (kind, key)).fetchone()
            return json.loads(row[0]) if row else default

    def all(self, kind):
        with self.lock:
            return [json.loads(row[0]) for row in self.connection.execute(
                "SELECT data FROM objects WHERE kind=? ORDER BY rowid DESC", (kind,))]

    def close(self):
        with self.lock:
            self.connection.close()


class Workbench:
    def __init__(self, state, config):
        self.root = Path(state).resolve()
        self.config = Path(config).resolve()
        self.db = Store(self.root / "state.sqlite3")
        self.wakeup = threading.Event()
        self.stop = threading.Event()
        for job in self.db.all("job"):
            if job["status"] == "running":
                events = job.setdefault("attempts", [])
                if events and events[-1]["status"] == "running":
                    events[-1]["status"] = "interrupted"
                job.update(status="queued", recovered=True)
                self.db.put("job", job["id"], job)
        for plugin in PLUGINS:
            if self.db.get("plugin", plugin) is None:
                self.db.put("plugin", plugin, {"id": plugin, "enabled": True})
        self.worker = threading.Thread(target=self.work, name="o2-workbench", daemon=True)

    @staticmethod
    def file(relative, *, directory=False):
        if not safe_relative(relative):
            raise ValueError("请填写工作区内的相对路径。")
        path = inside(ROOT, relative)
        if not (path.is_dir() if directory else path.is_file()):
            raise ValueError(f"找不到 {'目录' if directory else '文件'} {relative}")
        return path

    @staticmethod
    def relative(absolute):
        return Path(absolute).resolve().relative_to(ROOT.resolve()).as_posix()

    def import_rules(self, contents):
        if not isinstance(contents, str) or len(contents) > 2_000_000:
            raise ValueError("请选择有效规则 JSONL。")
        bad, created, reused = [], 0, 0
        with self.db.lock:
            for i, line in enumerate(contents.splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    record = strict_loads(line)
                    rid, version = record["rule_id"], record["version"]
                    if (rid, version) not in KNOWN_RULES:
                        raise ValueError("未知的规则 ID 或版本。")
                    if not isinstance(record["rule_text"], str) or not record["rule_text"].strip():
                        raise ValueError("规则原文为空。")
                    key = f"{rid}@{version}"
                    existing = self.db.get("rule", key)
                    if existing:
                        if existing["source"]["rule_text"] != record["rule_text"]:
                            raise ValueError("同版本规则原文冲突。请检查规则来源。")
                        reused += 1
                        continue
                    self.db.put("rule", key, {"id": key, "source": record})
                    created += 1
                except (KeyError, TypeError, ValueError) as err:
                    bad.append({"line": i, "code": "invalid_rule_row", "reason": str(err)})
            result = {"id": uuid4().hex, "created": created, "reused": reused, "errors": bad}
            self.db.put("import", result["id"], result)
        return result

    def queue_job(self, kind, payload, *, fingerprint=None):
        with self.db.lock:
            key = self.db.get("job_key", fingerprint) if fingerprint else None
            if key:
                return self.db.get("job", key["job_id"])
            job = {"id": uuid4().hex, "kind": kind, "status": "queued", "payload": payload,
                   "attempts": [], "started_at": time.time()}
            self.db.put("job", job["id"], job)
            if fingerprint:
                self.db.put("job_key", fingerprint, {"job_id": job["id"]})
        self.wakeup.set()
        return job

    def queue_builds(self, rule_keys):
        config_digest = path_digest(self.config)
        jobs = []
        for key in rule_keys:
            rule = self.db.get("rule", key)
            if rule is None:
                raise ValueError(f"规则未导入 {key}")
            fingerprint = encoded([rule, config_digest, CAPABILITY])
            jobs.append(self.queue_job("build", {"rule": rule}, fingerprint=fingerprint)["id"])
        batch = {"id": uuid4().hex, "jobs": jobs}
        self.db.put("batch", batch["id"], batch)
        return batch

    def set_paused(self, value):
        self.db.put("settings", "paused", {"value": value})
        self.wakeup.set()

    def retry(self, job_id):
        with self.db.lock:
            job = self.db.get("job", job_id)
            if not job:
                raise ValueError("未找到该任务。")
            if job["status"] == "failed":
                job.update(status="queued", error=None)
                self.db.put("job", job_id, job)
        self.wakeup.set()
        return job

    def version(self, path, kind):
        directory = self.file(path, directory=True)
        entries = manifest(directory)
        if not entries:
            raise ValueError("产物清单为空。")
        for entry in entries.values():
            if path_digest(inside(directory, entry["path"])) != entry["sha256"]:
                raise ValueError("产物 SHA-256 与清单不符。")
        sha = path_digest(directory)
        record = {"id": sha, "path": path, "sha256": sha, "kind": kind, "rule_count": len(entries)}
        if kind == "candidate":
            report = json.loads(read(directory / "iteration_report.json"))
            record["parent"] = report["base_artifact_sha256"]
        with self.db.lock:
            prior = self.db.get("version", sha)
            if prior:
                return prior
            self.db.put("version", sha, record)
            if kind == "baseline" and self.db.get("settings", "active") is None:
                self.db.put("settings", "active", {"id": sha})
        return record

    def activate(self, identifier, regression_path=None):
        with self.db.lock:
            target = self.db.get("version", identifier)
            if target is None:
                raise ValueError("未登记该产物版本。")
            directory = self.file(target["path"], directory=True)
            if path_digest(directory) != target["sha256"]:
                raise ValueError("指定版本的冻结摘要已变化。")
            if target["kind"] == "candidate":
                if not regression_path:
                    raise ValueError("候选必须关联回归门槛报告。")
                gate = json.loads(read(self.file(regression_path)))
                if (gate.get("promotion_eligible") is not True or gate.get("schema_version") != "1.3.1"
                        or gate.get("candidate_sha256") != identifier or gate.get("baseline_sha256") != target["parent"]):
                    raise ValueError("回归门槛未通过，或报告与候选版本不匹配。")
            self.db.put("settings", "active", {"id": identifier})
            event = {"id": uuid4().hex, "version": identifier, "action": "activate" if target["kind"] == "candidate"
                     else "rollback", "at": time.time(), "gate": regression_path}
            self.db.put("activation", event["id"], event)
        return target

    def current_version(self):
        pointer = self.db.get("settings", "active")
        if not pointer:
            raise ValueError("请先登记可运行的基线版本。")
        return self.db.get("version", pointer["id"])

    def intake(self, payload, file_name):
        key = uuid4().hex
        directory = inside(ROOT, self.relative(self.root / "intakes" / key))
        path, count = unpack_review(payload, directory)
        result = {"id": key, "name": file_name[:160] or "审核资料包.zip",
                  "inputs": self.relative(path), "count": count}
        self.db.put("intake", key, result)
        return result

    def start_review(self, source):
        if source == "public":
            dataset = {"name": "公开教学材料", "inputs": PUBLIC_TASKS}
        else:
            dataset = self.db.get("intake", source)
            if not dataset:
                raise ValueError("请先导入审核资料包。")
        self.file(dataset["inputs"])
        with self.db.lock:
            pointer = self.db.get("settings", "active")
            if not pointer:
                try:
                    self.version(f"{RELEASE}/build", "baseline")
                except (ValueError, KeyError, OSError) as err:
                    raise ValueError("审核规则尚未准备好，请联系工作台管理员。") from err
            version = self.current_version()
            for job in self.db.all("job"):
                if (job["kind"] == "infer" and job["status"] in ("queued", "running")
                        and job["payload"]["inputs"] == dataset["inputs"]
                        and job["payload"]["version"]["id"] == version["id"]):
                    return job
            return self.queue_job("infer", {"inputs": dataset["inputs"], "version": version, "name": dataset["name"]})

    def demo_job(self):
        output = f"{RELEASE}/public/predictions.jsonl"
        if not (ROOT / output).is_file() or not (ROOT / PUBLIC_TASKS).is_file():
            return None
        return {"id": "example", "kind": "infer", "status": "completed",
                "payload": {"inputs": PUBLIC_TASKS, "version": {"path": f"{RELEASE}/build"}, "name": "公开教学示例"},
                "result": {"outputs": output}}

    def review_job(self, job_id):
        return self.demo_job() if job_id == "example" else self.db.get("job", job_id)

    def state(self):
        jobs = self.db.all("job")
        by_id = {j["id"]: j for j in jobs}
        batches = []
        for batch in self.db.all("batch"):
            batches.append(batch | {"counts": dict(Counter(by_id[key]["status"] for key in batch["jobs"]))})
        active = self.db.get("settings", "active")
        return {"rules": sorted(self.db.all("rule"), key=lambda r: r["id"]), "imports": self.db.all("import"),
                "jobs": jobs, "batches": batches, "versions": self.db.all("version"),
                "plugins": self.db.all("plugin"), "active": active["id"] if active else None,
                "paused": self.db.get("settings", "paused", {}).get("value", False),
                "activations": self.db.all("activation"), "intakes": self.db.all("intake"),
                "has_example": self.demo_job() is not None, "has_public_tasks": (ROOT / PUBLIC_TASKS).is_file()}

    def jobdir(self, job):
        return self.root / "jobs" / job["id"]

    def run_cli(self, args, *, env=None):
        result = subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)], cwd=ROOT,
                                capture_output=True, encoding="utf-8", errors="replace", env=env)
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout)[-2400:])

    def execute(self, job):
        out, payload = self.jobdir(job), job["payload"]
        attempt = out / str(len(job["attempts"]))
        attempt.mkdir(parents=True, exist_ok=True)
        if job["kind"] == "build":
            # Resuming can reuse a complete artifact from an interrupted worker.
            rule = payload["rule"]["source"]
            jsonl(attempt / "rules.jsonl", [rule])
            destination = out / "artifact"
            self.run_cli(["build", "--rules", attempt / "rules.jsonl", "--config", self.config, "--out", destination])
            report = json.loads(read(destination / "build_report.json"))
            if report["errors"] or len(report["rules"]) != 1:
                raise ValueError(encoded(report["errors"]) or "单条构建未生成产物")
            return {"artifact": self.relative(destination), "entry": report["rules"][0]}
        if job["kind"] == "infer":
            version = payload["version"]
            directory = self.file(version["path"], directory=True)
            if path_digest(directory) != version["sha256"]:
                raise ValueError("冻结产物摘要发生变化。")
            target = attempt / "predictions.jsonl"
            self.run_cli(["infer", "--input", self.file(payload["inputs"]), "--artifacts", directory, "--out", target])
            return {"outputs": self.relative(target), "count": len(rows(target)),
                    "counts": dict(Counter(p["label"] or p["execution_status"] for p in rows(target)))}
        if job["kind"] == "compare":
            target = attempt / "comparison.json"
            self.run_cli(["compare", "--inputs", self.file(payload["inputs"]), "--baseline", self.file(payload["baseline"]),
                          "--candidate", self.file(payload["candidate"]), "--references", self.file(payload["references"]),
                          "--out", target])
            return {"report": self.relative(target), **json.loads(read(target))}
        if job["kind"] == "evaluate":
            target = attempt / "evaluation.json"
            env = os.environ.copy()
            env["O2_DISABLED_PLUGINS"] = ",".join(payload["disabled"])
            self.run_cli(["evaluate", "--plugin", "all", "--inputs", self.file(payload["inputs"]),
                          "--outputs", self.file(payload["outputs"]), "--references", self.file(payload["references"]),
                          "--out", target], env=env)
            return {"report": self.relative(target), **json.loads(read(target))}
        raise ValueError("未知任务类型。")

    def work(self):
        while not self.stop.is_set():
            with self.db.lock:
                paused = self.db.get("settings", "paused", {}).get("value", False)
                job = None if paused else next((j for j in reversed(self.db.all("job")) if j["status"] == "queued"), None)
                if job:
                    job["status"] = "running"
                    attempt = {"id": uuid4().hex, "number": len(job["attempts"]) + 1, "status": "running"}
                    job["attempts"].append(attempt)
                    self.db.put("job", job["id"], job)
            if not job:
                self.wakeup.wait(.20)
                self.wakeup.clear()
                continue
            started = time.monotonic()
            try:
                result = self.execute(job)
                job.update(status="built" if job["kind"] == "build" else "completed", result=result, error=None)
            except (ValueError, KeyError, OSError, RuntimeError, TypeError) as err:
                job.update(status="failed", error={"code": type(err).__name__, "reason": str(err)})
            attempt.update(status=job["status"], elapsed_ms=round((time.monotonic() - started) * 1000, 2),
                           error=job.get("error"))
            self.db.put("job", job["id"], job)

    def run_evidence(self, job_id, uid=None):
        job = self.review_job(job_id)
        if not job or job["kind"] != "infer" or job["status"] != "completed":
            raise ValueError("选择已完成的审核任务。")
        output = rows(self.file(job["result"]["outputs"]))
        tasks = {t["audit_unit_id"]: t for t in rows(self.file(job["payload"]["inputs"]))}
        if uid is None:
            return {"job": job, "results": output, "units": [unit_view(tasks[r["audit_unit_id"]], r) for r in output]}
        task = tasks[uid]
        prediction = next(r for r in output if r["audit_unit_id"] == uid)
        directory = self.file(job["payload"]["version"]["path"], directory=True)
        entry = manifest(directory).get((task["rule_id"], task["rule_version"]))
        rule_text = None
        if entry and entry["artifact_version"] == prediction["artifact_version"]:
            policy_path = inside(directory, entry["path"])
            if path_digest(policy_path) != entry["sha256"]:
                raise ValueError("证据记录与运行时的规则版本无法核对。")
            rule_text = json.loads(read(policy_path))["source"]
        elif prediction["execution_status"] == "completed":
            raise ValueError("证据记录与运行时的规则版本无法核对。")
        materials = {m["material_id"]: m for m in task["materials"]}
        evidence = [e | {"media": f"/media/{job_id}/{quote(uid, safe='')}/{quote(e['material_id'], safe='')}",
                         "name": material_name(task, materials[e["material_id"]])} for e in prediction["evidence"]]
        return {"prediction": prediction | {"evidence": evidence}, "entry": entry if rule_text else None,
                "rule_text": rule_text, "view": review_view(task, prediction)}

    def media(self, job_id, uid, mid):
        job = self.review_job(job_id)
        if not job or job["kind"] != "infer":
            raise ValueError("审核记录不存在。")
        source = self.file(job["payload"]["inputs"])
        task = next(t for t in rows(source) if t["audit_unit_id"] == uid)
        material = next(m for m in task["materials"] if m["material_id"] == mid)
        path = inside(source.parent, material["relative_path"])
        mime = material["media_type"]
        if mime == "application/pdf":
            import pymupdf

            with pymupdf.open(path) as doc:
                return doc[material["page_index"] - 1].get_pixmap().tobytes("png"), "image/png"
        if mime not in ("image/png", "image/jpeg"):
            raise ValueError("无法显示该材料类型。")
        return path.read_bytes(), mime

    def action(self, name, data):
        if name == "start-review":
            return self.start_review(data["source"])
        if name == "import":
            if data.get("official"):
                book = ROOT / "01_规则包"
                return self.import_rules(read(book / "基础规则版本.jsonl") + "\n" + read(book / "进阶规则60条.jsonl"))
            return self.import_rules(data["text"])
        if name == "build":
            keys = [data["rule"]] if data.get("rule") else sorted(
                r["id"] for r in self.db.all("rule") if r["id"].startswith("R"))
            if not keys:
                raise ValueError("请先导入规则。")
            return self.queue_builds(keys)
        if name == "pause":
            self.set_paused(bool(data["paused"]))
            return {"paused": bool(data["paused"])}
        if name == "retry":
            return self.retry(data["id"])
        if name == "version":
            if data["kind"] not in ("baseline", "candidate"):
                raise ValueError("版本类型无效。")
            return self.version(data["path"], data["kind"])
        if name == "activate":
            return self.activate(data["id"], data.get("gate"))
        if name == "infer":
            self.file(data["inputs"])
            return self.queue_job("infer", {"inputs": data["inputs"], "version": self.current_version()})
        if name in ("compare", "evaluate"):
            fields = ("inputs", "references", "baseline", "candidate") if name == "compare" else ("inputs", "outputs", "references")
            for field in fields:
                self.file(data[field])
            payload = {field: data[field] for field in fields}
            if name == "evaluate":
                payload["disabled"] = [p["id"] for p in self.db.all("plugin") if not p["enabled"]]
            return self.queue_job(name, payload)
        if name == "plugin":
            if data["id"] not in PLUGINS or type(data["enabled"]) is not bool:
                raise ValueError("插件配置无效。")
            self.db.put("plugin", data["id"], data)
            return data
        raise ValueError("未知操作。")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def respond(self, data, mime, status=HTTPStatus.OK, attachment=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{attachment}"')
        self.end_headers()
        self.wfile.write(data)

    def result(self, obj, status=HTTPStatus.OK):
        self.respond(encoded(obj).encode(), "application/json; charset=utf-8", status)

    def allowed_host(self):
        name = self.headers.get("Host", "").split(":")[0].lower()
        return name in ("127.0.0.1", "localhost")

    def do_POST(self):
        try:
            if not self.allowed_host():
                return self.result({"error": "请求来源或内容类型无效。"}, HTTPStatus.FORBIDDEN)
            length = int(self.headers.get("Content-Length", "0"))
            content_type = self.headers.get_content_type()
            if self.path == "/api/intake" and content_type == "application/zip":
                if not 0 < length <= UPLOAD_LIMIT:
                    raise ValueError("资料包为空或超过 128 MB，请分批导入。")
                name = unquote(self.headers.get("X-O2-Filename", ""))
                return self.result(self.server.app.intake(self.rfile.read(length), name))
            if content_type != "application/json":
                return self.result({"error": "请求来源或内容类型无效。"}, HTTPStatus.FORBIDDEN)
            if not 0 < length <= 3_000_000 or not self.path.startswith("/api/"):
                raise ValueError("请求无效。")
            data = json.loads(self.rfile.read(length))
            self.result(self.server.app.action(self.path[len("/api/"):], data))
        except (ValueError, KeyError, OSError, TypeError) as err:
            self.result({"error": str(err)}, HTTPStatus.BAD_REQUEST)

    def do_GET(self):
        url = urlsplit(self.path)
        app = self.server.app
        try:
            if not self.allowed_host():
                return self.result({"error": "仅接受来自回环地址的访问。"}, HTTPStatus.FORBIDDEN)
            match url.path.split("/"):
                case ["", ""]:
                    return self.respond((APP / "workbench.html").read_bytes(), "text/html; charset=utf-8")
                case ["", "operator.js"]:
                    return self.respond((APP / "operator.js").read_bytes(), "text/javascript; charset=utf-8")
                case ["", "api", "state"]:
                    return self.result(app.state())
                case ["", "api", "evidence", job]:
                    return self.result(app.run_evidence(job, parse_qs(url.query).get("uid", [None])[0]))
                case ["", "media", job, unit, material]:
                    blob, mime = app.media(job, unquote(unit), unquote(material))
                    return self.respond(blob, mime)
                case ["", "export", job]:
                    entry = app.review_job(job)
                    name = entry["result"].get("outputs") or entry["result"].get("report")
                    file = app.file(name)
                    return self.respond(file.read_bytes(), "application/octet-stream", attachment=file.name)
        except (ValueError, KeyError, OSError, StopIteration, TypeError) as err:
            return self.result({"error": str(err) or "记录不存在。"}, HTTPStatus.BAD_REQUEST)
        self.result({"error": "页面不存在。"}, HTTPStatus.NOT_FOUND)


def create_server(state, config, port):
    app = Workbench(state, config)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.app = app
    app.worker.start()
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()
    server = create_server(args.state, args.config, args.port)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"O2 工作台 {url}", flush=True)
    if args.open_browser:
        threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.app.stop.set()
        server.app.wakeup.set()
        server.server_close()


if __name__ == "__main__":
    main()
