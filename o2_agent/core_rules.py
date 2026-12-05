"""B001 and the ten public representative rules."""

from collections import defaultdict
from datetime import date
from decimal import Decimal
from itertools import combinations
import re

from decision import (
    DOC, PACK, TAG, F, T, U, active_regions, combine, date_checks, decimal,
    field_check, fixed_carrier, iso, material_number, measure, norm_model, normalize,
    test, text_check, tokens,
)
from vision import Box
import cv2
import numpy as np


def values_match(one, two):
    if one.status == "UNREADABLE" or two.status == "UNREADABLE":
        return None
    return bool(one.value and two.value and one.value == two.value)


def label_pair(page, region):
    return (page.field("型号", region), page.field("材料编号", region))


def cert_records(pages):
    for p in pages:
        for region in active_regions(p):
            if (region is None or p.fields("材料编号", region) or p.fields("覆盖型号", region)
                    or p.fields("有效起始日", region) or p.fields("有效截止日", region)):
                yield p, region


def baseline(a):
    packs = a.get((*PACK, *TAG), source="photo")
    if not packs:
        untyped = a.get((*PACK, *TAG))
        if untyped and any(p.source not in ("design", "render") for p in untyped):
            package_state = test(U, "包装或附签的模拟实拍来源未知。", *(p.overview() for p in untyped))
        else:
            package_state = test(F, "未提交可用的包装实拍图。", *(p.overview() for p in untyped))
    else:
        package_state = None
    documents = a.get(DOC)
    certificates = list(cert_records(documents))
    labels = [(p, region, *label_pair(p, region))
              for p in packs for region in active_regions(p)
              if region is None or p.fields("型号", region) or p.fields("材料编号", region)]

    verified_numbers = [n for p, region, m, n in labels
                        if n.status == "READABLE" and n.value and p.carrier(region)[0] == "package"]
    if len({n.value for n in verified_numbers}) > 1:
        return test(U, "同件外包装上未作废的标签编号冲突。",
                    *(n.evidence() for n in verified_numbers))
    cert_dates = defaultdict(list)
    for p, region in certificates:
        number, start, end = (p.field(key, region) for key in ("材料编号", "有效起始日", "有效截止日"))
        if all(f.status == "READABLE" and f.value for f in (number, start, end)):
            cert_dates[number.value].append((number, start, end))
    for records in cert_dates.values():
        if len({(s.value, e.value) for _, s, e in records}) > 1:
            return test(U, "两份未作废的同号证明文件有效期冲突。",
                        *(f.evidence() for record in records for f in record))

    size = decimal(a.meta.get("package_longest_edge_mm"))
    size = size if size is not None and size > 0 else None
    limit = a.policy["sop"]["parameters"]["package_longest_edge_mm"]["value"]
    declared = norm_model(a.meta.get("declared_model"))
    proof_checks = []
    for p, region in certificates:
        coverage = p.field("覆盖型号", region)
        proof_checks.append((p, region, combine([
            field_check(coverage, lambda s: declared in map(norm_model, tokens(s)) if declared else None,
                        "证明须逐项完整覆盖申报型号。"),
            date_checks(p, a.date, region),
            field_check(p.field("材料编号", region), bool, "证明应有材料编号。"),
        ])))
    proofs = (combine([check for _, _, check in proof_checks], alternative=True) if proof_checks
              else test(F, "没有有效的关联证明文件。", *(p.overview() for p in documents)))

    paths = []
    for p, region, model, number in labels:
        checks = [
            field_check(model, lambda s: norm_model(s) == declared if declared else None,
                        "型号须与申报值匹配。"),
            field_check(number, material_number, "编号须为大写 QLAB- 加六位数字。"),
            fixed_carrier(p, region, limit, size),
        ]
        if region is None:
            checks.append(test(U, "型号和编号的同一标签边界无法确认。", p.overview()))
        if proof_checks:
            matches = []
            for cert, cert_region, proof in proof_checks:
                cert_number = cert.field("材料编号", cert_region)
                matches.append(combine([proof, test(values_match(number, cert_number),
                                                   "包装或附签编号须与关联证明一致。",
                                                   number.evidence(), cert_number.evidence())]))
            checks.append(combine(matches, alternative=True))
        paths.append(combine(checks))
    package = (combine(paths, alternative=True) if paths else package_state
               or test(F if all(p.clear for p in packs) else U,
                       "未找到含规定字段的有效标签。", *(p.overview() for p in packs)))
    return combine([package, proofs])


def supplementary(a):
    name = normalize(a.meta.get("target_field"))
    pages = a.get((*PACK, *TAG, "product_photos"))
    if not name:
        return test(U, "未申报待核验字段。", *(p.overview() for p in pages))
    fields = [p.field(name) for p in pages]
    covered = [f for f in fields if f.status == "UNREADABLE" and f.page.visual.covers]
    readable = [f for f in fields if f.status == "READABLE" and f.value]
    if not covered:
        if readable:
            return test(T, "规定字段在实拍中清楚可见，未触发遮挡补图要求。",
                        *(f.evidence() for f in readable))
        return test(U, "无法确认主图规定字段的可见性。", *(p.overview() for p in pages))
    checks = []
    for original in covered:
        alternatives = []
        location = original.page.visual.group(original.line) if original.line else None
        for retake in (f for f in fields if f.page != original.page):
            other = retake.page.visual.group(retake.line) if retake.line else None
            anchors = [original.evidence(), retake.evidence()]
            relations = []
            for key in ("型号", "材料编号", "主型号", "序列号"):
                if key == name:
                    continue
                one, two = original.page.field(key, location), retake.page.field(key, other)
                if all(f.status == "READABLE" and f.value for f in (one, two)):
                    relations.append(norm_model(one.value) == norm_model(two.value) if "型号" in key
                                     else one.value == two.value)
                    anchors.extend((one.evidence(), two.evidence()))
            if False in relations:
                alternatives.append(test(F, "补图可读业务锚点明确不同。", *anchors))
            elif not relations:
                alternatives.append(test(U, "无法通过可见业务字段确认与原图是同一对象。", *anchors))
            elif retake.status != "READABLE" or not retake.value:
                alternatives.append(test(F, "补图属于同一对象，但目标字段仍未无遮挡展示。", *anchors))
            else:
                alternatives.append(test(T, "同一对象的可见业务字段一致，补图展示了无遮挡目标。", *anchors))
        checks.append(combine(alternatives, alternative=True) if alternatives
                      else test(F, "主图目标被遮挡且未提交补图。", original.evidence()))
    return combine(checks)


def principal_model(a):
    declared = norm_model(a.meta.get("declared_model"))
    return a.field_check(a.get(PACK), "主型号", lambda x: norm_model(x) == declared if declared else None,
                         "须匹配申报主型号，兼容列表不可代替。")


def dated_batch(value):
    match = re.fullmatch(r"([0-9]{4})([0-9]{2})([0-9]{2})-[0-9]{3}", value)
    return bool(match and iso("-".join(match.groups())))


def same_label(a):
    checks = []
    for p in a.get(PACK):
        model, number = label_pair(p, None)
        if p.visual.boundary_cover or any(b.width > .25 * p.visual.width for b in p.visual.covers):
            checks.append(test(U, "遮挡涉及独立标签的边界，无法确认是否同一标签。",
                               p.anchor("标签边界遮挡区域", max(p.visual.covers, key=lambda b: b.area))))
            continue
        for location in p.labels():
            left, right = label_pair(p, location)
            if left.line and right.line:
                checks.append(test(T, "型号与材料编号位于同一清楚可辨的标签边界。",
                                   left.evidence(), right.evidence(), p.anchor("同一标签边框", location)))
        if not any(c.state == T and c.evidence and c.evidence[0]["material_id"] == p.id for c in checks):
            missing = any(f.status == "CONFIRMED_ABSENT" for f in (model, number))
            different = (model.line is not None and number.line is not None
                         and p.visual.group(model.line) and p.visual.group(number.line)
                         and p.visual.group(model.line) != p.visual.group(number.line))
            checks.append(test(F if missing or different else U,
                               "两字段分布于独立标签，或完整标签内缺少规定字段。" if missing or different
                               else "未能确认两字段处于同一可辨认边框。",
                               model.evidence(), number.evidence()))
    return combine(checks, alternative=True) if checks else test(F, "未提交包装材料。")


def triangle(a):
    checks = []
    for p in a.get(PACK):
        shapes = p.visual.shapes
        frames = [s for s in shapes if s.kind == "triangle" and not s.filled]
        points = [s for s in shapes if s.kind == "circle" and s.filled]
        loc = [p.anchor("闭合三角边框", s.box) for s in frames]
        loc.extend(p.anchor("实心点", s.box) for s in points)
        if len(frames) == 1 and len(points) == 1:
            inside = cv2.pointPolygonTest(frames[0].contour, points[0].box.center, False) > 0
            checks.append(test(inside, "三角形内恰有一个实心点。" if inside
                               else "唯一实心点在三角形边框外。", *loc))
        else:
            checks.append(test(U if not p.clear or p.visual.covers else F,
                               f"可见 {len(frames)} 个闭合三角边框和 {len(points)} 个实心点。",
                               *(loc or [p.overview()])))
    return combine(checks, alternative=True) if checks else test(F, "未提交标记所在包装。")


def dry(a):
    language = a.meta.get("language_mode")
    phrases = {"中文": ["保持干燥"], "英文": ["Keep dry"], "双语": ["保持干燥", "Keep dry"]}.get(language)
    pages = a.get(PACK)
    if not phrases:
        return test(U, "申报语言模式缺失或未知。", *(p.overview() for p in pages))
    return combine([text_check(pages, phrase) for phrase in phrases])


def weights(a, pairs):
    pages = [(a.get(PACK, face=name), name) for name in pairs]
    if any(not group for group, _ in pages):
        return test(U, "缺少正面或背面的指定重量证据。")
    fields = [group[0].field("标称重量") for group, _ in pages]
    checks = [field_check(f, lambda s: (measure(s, {"g": 1, "kg": 1000}) or 0) > 0,
                          "重量须为正数，单位限 g 或 kg。") for f in fields]
    if all(c.state == T for c in checks):
        amounts = [measure(f.value, {"g": 1, "kg": 1000}) for f in fields]
        checks.append(test(abs(amounts[0] - amounts[1]) <= max(amounts) * Decimal(".01"),
                           f"正背面分别为 {amounts[0]} g 和 {amounts[1]} g，允许差为较大值的 1%。",
                           *(f.evidence() for f in fields)))
    return combine(checks)


def withdrawal(a):
    pages = a.get(DOC)
    when = iso(a.meta.get("withdrawal_date"))
    if not pages:
        return test(F, "未提交证明文件。")
    records = []
    for p in pages:
        issued = p.field("签发日")
        issued_day = iso(issued.value) if issued.status == "READABLE" else None
        if when and issued_day and when < issued_day:
            return test(U, f"撤回日 {when} 早于可见签发日 {issued_day}，命中条款的时间冲突。", issued.evidence())
        if when and a.date and a.date >= when:
            records.append(test(F, f"审核基准日 {a.date} 不早于撤回日 {when}。", issued.evidence()))
        elif when and a.date and issued_day:
            records.append(date_checks(p, a.date))
        else:
            records.append(combine([date_checks(p, a.date),
                                    test(U, "撤回日或签发日不足以核验。", issued.evidence())]))
    return combine(records, alternative=True)


def component_id(text):
    return normalize(text)


def matrix_cells(page, recover=True):
    lines = page.body
    if not any("矩阵" in line.text or ("黑点" in line.text and "记录" in line.text) for line in lines):
        return None
    frames = [b for b in page.visual.frames if page.visual.whole.area * .007 < b.area < page.visual.whole.area * .3]
    # Closed rectangular cells of the same grid share borders and comparable dimensions.
    frames = [b for b in frames if any(
        other is not b and abs(other.width - b.width) <= 8 and abs(other.height - b.height) <= 8
        and ((abs(other.right - b.left) <= 8 or abs(other.left - b.right) <= 8)
             and abs(other.top - b.top) <= 8 or
             (abs(other.bottom - b.top) <= 8 or abs(other.top - b.bottom) <= 8)
             and abs(other.left - b.left) <= 8)
        for other in frames)]
    if not frames:
        return []
    if recover:
        def merge_edges(edges):
            merged = []
            for value in sorted(set(edges)):
                if not merged or value - merged[-1] > 5:
                    merged.append(value)
            return merged

        xs = merge_edges(edge for b in frames for edge in (b.left, b.right))
        ys = merge_edges(edge for b in frames for edge in (b.top, b.bottom))
        # A hatch can touch every bounding stroke of one cell. Infer its rectangle
        # from continuing grid lines in the other rows and columns.
        grid = [Box(l, t, r, b) for l, r in zip(xs, xs[1:]) for t, b in zip(ys, ys[1:])]
        frames = [rect for rect in grid if any(abs(rect.width - f.width) <= 8 and
                                               abs(rect.height - f.height) <= 8 for f in frames)]
    edge_x, edge_y = min(b.left for b in frames), min(b.top for b in frames)
    cells = []
    for box in sorted(frames, key=lambda b: (b.top, b.left)):
        row = [l for l in lines if l.box.right < edge_x and box.top < l.box.center[1] < box.bottom]
        col = [l for l in lines if l.box.bottom < edge_y and box.left < l.box.center[0] < box.right]
        row = max(row, key=lambda l: l.box.right, default=None)
        col = max(col, key=lambda l: l.box.bottom, default=None)
        if row is None or col is None or page.unreadable(row) or page.unreadable(col):
            continue
        crop = Box(box.left + 4, box.top + 4, box.right - 4, box.bottom - 4).crop(page.visual.gray)
        if not crop.size:
            continue
        if np.mean(crop < 210) > .30 or any(
                b.contains(box.center) for b in page.visual.covers):
            visible = U
        elif np.count_nonzero(crop < 100) >= max(7, crop.size * .0007):
            visible = T
        else:
            visible = F
        cells.append((row, col, visible, box))
    return cells


def component_table(a):
    raw = a.meta.get("declared_components")
    expected = {component_id(r.get("component_id")): norm_model(r.get("model"))
                for r in raw if isinstance(r, dict)} if isinstance(raw, list) else {}
    pages = a.get(DOC)
    if not expected or not all(expected) or not all(expected.values()):
        return test(U, "申报组件对应清单不足。", *(p.overview() for p in pages))
    observed = defaultdict(list)
    unknown = defaultdict(list)
    covered_pages = []
    for p in pages:
        recover = a.policy.get("local_capabilities", {}).get("reconstruct_matrix_grid", True)
        cells = matrix_cells(p, recover)
        if cells is not None:
            if not cells:
                covered_pages.append(p.overview())
            a.trace.setdefault("matrix_cells", {})[p.id] = [
                {"component_id": r.text, "model": c.text, "state": status, "bbox": p.bbox(b)}
                for r, c, status, b in cells
            ]
            for row, col, status, box in cells:
                cid, model = component_id(row.text), norm_model(col.text)
                wording = {U: "斜纹不可读", T: "黑点表示有记录", F: "空白表示无记录"}[status]
                evidence = p.anchor(f"组件 {row.text} × 型号 {col.text}：{wording}", box)
                if status == T:
                    observed[cid].append((model, evidence, p.ink_anchor(row), p.ink_anchor(col)))
                if status == U:
                    unknown[cid].append(evidence)
            continue
        for line in p.body:
            match = re.fullmatch(r"([A-Za-z0-9_-]+)\s*(?:→|->|[:=])\s*(.*)", line.text)
            if not match:
                continue
            cid, model = component_id(match[1]), norm_model(match[2])
            if p.unreadable(line) or not model:
                cover = p.visual.cover_for(line)
                unknown[cid].append(p.anchor(f"组件 {cid} 的型号不可辨读。",
                                             line.box.join(cover) if cover else line.box))
            else:
                observed[cid].append((model, p.line_anchor(line)))
        if not p.clear:
            covered_pages.append(p.overview())
    checks = []
    for cid, pairs in observed.items():
        for model, *evidence in pairs:
            checks.append(test(model == expected.get(cid),
                               f"组件 {cid} 的材料配对为 {model}，申报为 {expected.get(cid) or '无此组件'}。",
                               *evidence))
    for cid in expected:
        if not any(model == expected[cid] for model, *_ in observed.get(cid, [])):
            unknown_evidence = unknown.get(cid, []) + covered_pages
            checks.append(test(U if unknown_evidence else F, f"未找到组件 {cid} 的申报配对。",
                               *(unknown_evidence or [p.overview() for p in pages])))
        elif cid in unknown:
            checks.append(test(U, f"组件 {cid} 存在额外不可读的可能配对。", *unknown[cid]))
    for cid in unknown.keys() - expected.keys():
        checks.append(test(U, f"无法确认额外组件 {cid} 的记录。", *unknown[cid]))
    return combine(checks)


def undefined_small(a):
    pack, tags = [], []
    for p in a.get((*PACK, *TAG)):
        fields = p.fields("型号") or [p.field("型号")]
        for field in fields:
            region = p.visual.group(field.line) if field.line else None
            carrier, link = p.carrier(region)
            item = field_check(field, bool, "型号须可读。")
            if carrier == "tag":
                tags.append(item)
            else:
                pack.append(item)
    if any(c.state == T for c in pack):
        return combine(pack, alternative=True)
    candidates = pack + tags
    if any(c.state == U for c in candidates) or any(c.state == T for c in tags):
        return test(U, "外包装路径仍无法确认，或只有附签载明型号而「较小」缺少定义。",
                    *(e for c in candidates if c.state != F for e in c.evidence))
    return test(F, "检查范围内外包装与附签均无型号。", *(e for c in candidates for e in c.evidence))


CORE = {
    "B001": baseline, "R005": supplementary, "R010": principal_model,
    "R014": lambda a: a.field_check(a.get(PACK), "批次号", dated_batch, "应为合法 YYYYMMDD-三位数字。"),
    "R021": same_label, "R026": triangle, "R035": dry,
    "R041": lambda a: weights(a, ("front", "back")), "R048": withdrawal,
    "R050": component_table, "R060": undefined_small,
}
