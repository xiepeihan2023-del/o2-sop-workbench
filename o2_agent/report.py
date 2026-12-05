"""Export a local evidence review workspace."""
from html import escape
from pathlib import Path
import shutil

from engine import inside, load, manifest, rows, save


def report(a):
    destination = Path(a.out)
    tasks = {t["audit_unit_id"]: t for t in rows(a.input)}
    entries = manifest(a.artifacts)
    cards = []
    for p in rows(a.outputs):
        task = tasks[p["audit_unit_id"]]
        entry = entries.get((p["rule_id"], p["rule_version"]), {})
        bound = entry.get("artifact_version") == p["artifact_version"]
        policy = load(a.artifacts, task, entries) if bound else {"source": "当前产物与运行版本不一致。"}
        media = {(m["material_id"], m["page_index"]): m for m in task["materials"]}
        figures = []
        for e in p["evidence"]:
            material = media.get((e["material_id"], e["page_index"]))
            if material is None:
                continue
            path = inside(Path(a.input).parent, material["relative_path"])
            if path.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
                continue
            relative = Path("media") / material["relative_path"]
            target = inside(destination.parent, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            box = ""
            if coords := e.get("bbox"):
                x1, y1, x2, y2 = coords
                box = f'<span class="box" style="left:{x1*100}%;top:{y1*100}%;width:{(x2-x1)*100}%;height:{(y2-y1)*100}%"></span>'
            figures.append(f'<figure><div class="image"><img src="{escape(relative.as_posix())}" alt="审核材料">{box}</div>'
                           f'<figcaption>{escape(e["material_id"])} · 源页 {e["page_index"]}<br>{escape(e["fact"])}</figcaption></figure>')
        cards.append(f'<article><h2>{escape(p["rule_id"])} · {escape(p["rule_version"])}</h2>'
                     f'<p class="result">{escape(p["label"] or "执行错误")} · {escape(p["applicability"] or "适用性未定")}</p>'
                     f'<p>{escape(p["reason"])}</p><small>{escape(p["audit_unit_id"])}<br>'
                     f'产物版本 {escape(p["artifact_version"])}<br>产物 SHA-256 {escape(entry.get("sha256", "—") if bound else "—")}</small>'
                     f'<details><summary>查看规则原文</summary><pre>{escape(policy["source"])}</pre></details>'
                     f'<div class="grid">{"".join(figures)}</div></article>')
    save(destination, """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>O2 商品审核记录</title><style>
*{box-sizing:border-box}body{margin:0;background:#f4f6f8;color:#152632;font:16px/1.5 system-ui,sans-serif}
main{max-width:1080px;margin:auto;padding:24px}article{background:white;padding:20px;margin:16px 0;border:1px solid #cad4df;border-radius:12px}
h2{margin:0}.result{font-weight:700;color:#145d6b}small{overflow-wrap:anywhere}details{margin-top:12px}
pre{white-space:pre-wrap;font:inherit}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(280px,100%),1fr));gap:16px}
figure{margin:12px 0;overflow-wrap:anywhere}.image{position:relative}img{display:block;width:100%}
.box{position:absolute;border:3px solid #ef2249;background:#ef224920;pointer-events:none}
</style><main><h1>O2 商品审核记录</h1>""" + f"<p>{len(cards)} 条运行结果</p>" + "".join(cards) + "</main></html>")
