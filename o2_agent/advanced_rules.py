"""The remaining 50 rule handlers. Each handler evaluates only its own rule."""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from itertools import combinations
from urllib.parse import urlsplit
import re

from core_rules import cert_records
from decision import (
    BODY, DOC, PACK, TAG, TEXT, NUMBER, F, T, U, active_regions, combine,
    date_checks, decimal, field_check, iso, material_number, measure, norm_model,
    normalize, test, text_check, tokens,
)
from vision import Box
import cv2
import numpy as np


def unseen(pages, reason, missing=F):
    return test(U if any(not p.clear or p.visual.covers for p in pages) else missing,
                reason, *(p.overview() for p in pages))


def pass_none(a, reason, *evidence):
    a.applicability = "not_applicable"
    return test(T, reason, *evidence)


def scope_unknown(a, reason, *evidence):
    a.applicability = "unknown"
    return test(U, reason, *evidence)


def front_edges(a):
    pages = a.get(PACK, face="front", source="photo")
    if not pages:
        possible = [p for p in a.get(PACK) if p.face in (None, "front") and p.source not in ("design", "render")]
        return test(U if possible else F, "未确认提交包装主视图实拍。", *(p.overview() for p in possible))
    checks = []
    for p in pages:
        b = p.visual.boundary
        if b and not p.visual.boundary_cover:
            checks.append(test(T, "包装主面完整展示四边。", p.anchor("包装主面四边", b)))
        else:
            h, v = p.visual.grid
            margin = max(2, round(p.visual.width * .004))
            cropped = (np.any(h[:, :margin]) or np.any(h[:, -margin:])
                       or np.any(v[:margin, :]) or np.any(v[-margin:, :]))
            checks.append(test(F if cropped else U, "主面边缘有明确裁切。" if cropped
                               else "无法确认主面四边，检查是否遮挡。",
                               p.anchor("主面可见范围", b)))
    return combine(checks, alternative=True)


def face_coverage(a):
    required = a.meta.get("required_faces")
    if not isinstance(required, list) or not all(isinstance(face, str) and face for face in required):
        return test(U, "缺少可用的规定检查面清单。")
    covered = defaultdict(list)
    for p in a.get(PACK):
        faces = p.context.get("face_ids", [])
        faces = faces if isinstance(faces, list) else []
        reading = {face for name, face in {"正面": "front", "背面": "back", "左侧": "left",
                                         "右侧": "right", "顶面": "top", "底面": "bottom"}.items()
                   if any(line.text.endswith("/" + name) or line.text == name for line in p.visual.lines)}
        for face in ({p.face} | {f for f in faces if isinstance(f, str)} | reading):
            covered[face].append(p)
    if not required:
        return test(T, "申报检查面清单为空。")
    checks = []
    for face in required:
        pages = covered.get(face, [])
        photo = [p for p in pages if p.source == "photo"]
        if photo:
            checks.append(test(T, f"已提交检查面 {face} 的实拍。", *(p.overview() for p in photo)))
        else:
            unknown = any(p.source not in ("design", "render") for p in pages)
            checks.append(test(U if unknown else F, f"没有确认检查面 {face} 的实拍。",
                               *(p.overview() for p in pages)))
    return combine(checks)


def printed_page(p):
    for line in p.body:
        match = re.search(r"(?:^第\s*([0-9]+)\s*页|(?:^页码\s*[:：]?|^Page\s*)([0-9]+)(?:\b|/))", line.text)
        if match:
            return (None if p.unreadable(line) else int(match[1] or match[2])), p.line_anchor(line)
    return None, p.overview()


def page_coverage(a):
    total = a.meta.get("expected_page_count")
    if type(total) is not int or not 0 < total <= 100000:
        return scope_unknown(a, "缺少可用的申报总页数 N。")
    pages = a.get(DOC)
    entries = [printed_page(p) for p in pages]
    known = {n for n, _ in entries if n is not None}
    unknown = sum(n is None for n, _ in entries)
    facts = [e for _, e in entries]
    if any(n < 1 or n > total for n in known) or len(known) + unknown < total:
        return test(F, f"印刷页码超出 1–{total} 或已证实缺页。", *facts)
    return test(U if unknown else T, f"可辨印刷页码为 {sorted(known)}，共有 {unknown} 张页码未确认。", *facts)


def connected_tag(a):
    pages = a.get((*PACK, *BODY, *TAG))
    possibilities = []
    for p in pages:
        body = p.body_box()
        for region in p.labels():
            if body == region:
                continue
            link = p.visual.link(body, region)
            if link:
                return test(T, "同一材料中可见本体或包装、连接件及独立附签。",
                            p.anchor("相连的包装或本体", body), p.anchor("连接件", link), p.anchor("附签", region))
        possibilities.append(p)
    return unseen(possibilities, "未见同时展示附签、连接件和载体的图面。")


def photo_source(a):
    all_materials = a.task["materials"]
    photos = [m for m in all_materials if a.ctx(m).get("source_type") == "photo"]
    unknown = any(a.ctx(m).get("source_type") not in ("photo", "design", "render") for m in all_materials)
    if not photos:
        return test(U if unknown else F, "没有确认来源为实拍的批次号或序列号证据。")
    pages = a.get(source="photo")
    readable = [f.evidence() for p in pages for key in ("批次号", "序列号")
                for f in p.fields(key) if f.value and f.status == "READABLE"]
    if readable:
        return test(T, "所用编号证据来自申报的模拟实拍且编号可见。", *readable)
    return unseen(pages, "实拍材料没有可用的批次号或序列号。", U if unknown else F)


def model_matches(a, confusable=False):
    declared = norm_model(a.meta.get("declared_model"))
    pages = a.get(PACK)
    visible = [norm_model(f.value) for p in pages for f in p.fields("型号") if f.status == "READABLE"]
    if confusable and declared and visible and not any(c in declared + "".join(visible) for c in "01"):
        return pass_none(a, "可见型号和申报型号均未触发数字 0/1 条件。",
                         *(p.overview() for p in pages))
    return a.field_check(pages, "型号", lambda x: norm_model(x) == declared if declared else None,
                         "按总则型号规则比对，数字 0/1 不与 O/I 互换。")


def component_set(a):
    raw = a.meta.get("declared_component_models")
    if not isinstance(raw, list) or any(not normalize(x) for x in raw):
        return test(U, "缺少可用的申报组件集合。")
    expected = {norm_model(x) for x in raw}
    return a.field_check(a.get(PACK), "组件型号", lambda s: set(map(norm_model, tokens(s))) == expected,
                         "实物组件型号集合必须与申报完全相等。")


def serials(a):
    expected = a.meta.get("declared_quantity")
    refs = a.meta.get("declared_components", [])
    expected_ids = {normalize(c.get("component_id")) for c in refs if isinstance(c, dict)} if isinstance(refs, list) else set()
    pages = a.get(BODY)
    if not pages:
        return test(F, "未提交各件商品本体材料。")
    groups = defaultdict(list)
    for page in pages:
        fields = page.fields("序列号") or [page.field("序列号")]
        for i, f in enumerate(fields):
            groups[page.context.get("component_id") or (page.id, i)].append(f)
    checks, known = [], {}
    for key, group in groups.items():
        checks.append(combine([field_check(f, bool, "每件须有可读序列号。")
                               for f in group], alternative=True))
        read = {f.value: f for f in group if f.status == "READABLE" and f.value}
        if len(read) == 1:
            known[key] = next(iter(read.values()))
        elif len(read) > 1:
            checks.append(test(U, "同一件商品上读到不同序列号。", *(f.evidence() for f in read.values())))
    for first, second in combinations(known.values(), 2):
        if first.value == second.value:
            checks.append(test(F, f"两件独立商品重复使用序列号 {first.value}。", first.evidence(), second.evidence()))
    if (type(expected) is int and len(groups) < expected) or (expected_ids and not expected_ids <= set(groups)):
        checks.append(test(F, "未覆盖全部申报的独立销售商品。", *(p.overview() for p in pages)))
    return combine(checks)


def replacement(a):
    old, new = (norm_model(a.meta.get(k)) for k in ("old_model", "declared_model"))
    packs, documents = a.get(PACK), a.get(DOC)
    fields = [p.field("型号") for p in packs]
    if not old or not fields or any(f.status == "UNREADABLE" for f in fields):
        return scope_unknown(a, "无法确认包装是否使用申报旧型号。", *(f.evidence() for f in fields))
    if not any(norm_model(f.value) == old for f in fields):
        return pass_none(a, "包装未使用申报的旧型号。", *(f.evidence() for f in fields))
    if not new:
        return test(U, "申报新型号缺失。")
    relations = []
    for page in documents:
        for line in page.body:
            matched = re.fullmatch(r"(?:替代(?:关系)?[:：]\s*)?([^：:]+?)\s*(?:→|->|替换为|替代为|变更为)\s*([^：:]+)", line.text)
            if matched and norm_model(matched[1]) == old:
                relations.append((page, line, norm_model(matched[2])))
    if any(p.unreadable(l) for p, l, _ in relations):
        return test(U, "旧型号替代关系不可完整读取。", *(p.line_anchor(l) for p, l, _ in relations))
    if not relations:
        return unseen(documents, "证明中未找到有向的一对一替代关系。")
    return test({model for _, _, model in relations} == {new},
                "核对旧型号明确指向唯一的申报新型号。",
                *(p.line_anchor(l) for p, l, _ in relations))


def https_host(s):
    try:
        return s.startswith("https://") and bool(urlsplit(s).hostname) and not re.search(r"\s", s)
    except ValueError:
        return False


def label_dates(a):
    checks = []
    for p in a.get((*PACK, *TAG)):
        for region in p.labels() or [None]:
            first, last = (p.field(name, region) for name in ("启用日", "截止日"))
            if not first.line and not last.line and p.clear and not p.visual.covers:
                continue
            fields = [field_check(f, lambda x: iso(x) is not None, "日期必须合法。") for f in (first, last)]
            if all(c.state == T for c in fields):
                fields.append(test(iso(first.value) <= iso(last.value), "启用日不得晚于截止日。",
                                   first.evidence(), last.evidence()))
            checks.append(combine(fields))
    if not checks:
        return pass_none(a, "未触发标签有效区间核验。")
    return combine(checks)


def bilingual(a):
    pages = a.get(PACK)
    mode = a.meta.get("language_mode")
    if mode in ("中文", "英文"):
        return pass_none(a, "申报为单语包装。")
    if mode != "双语" and not any("双语版" in l.text for p in pages for l in p.body):
        return scope_unknown(a, "未确认包装是否标为双语版。", *(p.overview() for p in pages))
    return combine([a.field_check(pages, key, bool, "双语版须有非空字段。")
                    for key in ("产品名称", "Product Name")])


def location(a, key, roles, face=None):
    pages = a.get(roles, face=face)
    if not pages and face:
        return test(U, "未提交指定正面证据。")
    checks = []
    for p in pages:
        fields = p.fields(key)
        for f in fields:
            region = p.visual.group(f.line)
            if f.line.score >= .64 and (f.page.carrier(region)[0] != "tag"):
                return test(T, f"规定位置可辨认「{key}」字段，无需额外读取值。", f.evidence())
        checks.append(unseen([p], f"规定位置未见「{key}」。"))
    wrong = [f.evidence() for p in a.get((*PACK, *BODY, *TAG)) if p not in pages
             for f in p.fields(key) if f.line.score >= .64]
    if not checks or all(c.state == F for c in checks):
        return test(F, f"「{key}」未见于规定位置。", *wrong, *(p.overview() for p in pages))
    return combine(checks, alternative=True)


def size_carrier(a):
    size = decimal(a.meta.get("package_longest_edge_mm"))
    if size is None or size <= 0:
        return test(U, "包装最长边未申报或非法。")
    return number_paths(a, allow_tag=size < 80)


def number_paths(a, allow_tag=True):
    checks = []
    for p in a.get((*PACK, *TAG)):
        for region in p.labels() or [None]:
            number = p.field("材料编号", region)
            field = field_check(number, bool, "材料编号须可辨。")
            carrier, link = p.carrier(region)
            if carrier == "package":
                checks.append(field)
            elif carrier == "tag":
                attached = test(bool(link) if p.clear or link else None,
                                "附签路径需要明确固定连接。", p.anchor("附签和相邻载体区域", link or region))
                if not allow_tag:
                    attached = test(F, "申报最长边已达 80 mm，编号须在外包装。",
                                    p.anchor("独立附签区域", region))
                checks.append(combine([field, attached]))
            else:
                checks.append(test(U, "承载材料编号的对象无法确认。", number.evidence()))
    return combine(checks, alternative=True) if checks else test(F, "未提交包装或附签证据。")


def cutline_points(meta):
    found = defaultdict(list)
    for item in meta.get("opening_cut_lines", []):
        if not isinstance(item, dict) or not isinstance(item.get("material_id"), str):
            continue
        pair = item.get("points", item.get("endpoints", item.get("line")))
        if pair is None:
            pair = [item.get("start", item.get("p1")), item.get("end", item.get("p2"))]
        if (isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, list) and len(x) == 2
                and all(type(v) in (int, float) and 0 <= v <= 1 for v in x) for x in pair)):
            found[item["material_id"]].append(pair)
    return found


def cutline(a):
    lines = cutline_points(a.meta)
    checks = []
    for page in a.get((*PACK, *TAG)):
        for region in page.labels() or [None]:
            first, second = [page.field(key, region) for key in ("型号", "材料编号")]
            if not first.line or not second.line:
                if not page.clear or page.visual.covers:
                    checks.append(test(U, "无法确认标签上的两个字段位置。", page.overview()))
                continue
            if not lines.get(page.id):
                checks.append(test(U, "缺少该材料的开封切线端点。", first.evidence(), second.evidence()))
            for pair in lines.get(page.id, []):
                endpoints = [(round(x * page.visual.width), round(y * page.visual.height)) for x, y in pair]
                clipped = any(cv2.clipLine((f.region.left, f.region.top, f.region.width, f.region.height),
                                           *endpoints)[0] for f in (first, second))
                checks.append(test(not clipped, "核验给定线段是否穿过型号或材料编号的文字区域。",
                                   first.evidence(), second.evidence()))
    if checks:
        return combine(checks)
    return pass_none(a, "没有确认标签同时承载型号与材料编号。")


def selected_shapes(a, *, front=False, standard=False):
    return a.get(PACK, face="front" if front else None, standard=True if standard else None)


def shape_check(pages, kind, predicate, reason, *, allow=None):
    for p in pages:
        matches = [s for s in p.visual.shapes if k_match(s, kind) and (allow is None or allow(p, s))]
        if any(predicate(p, s) for s in matches):
            return test(T, reason, *(p.anchor(f"符合检查的{kind}图形", s.box)
                                      for s in matches if predicate(p, s)))
    return unseen(pages, "未见满足条件的图形。")


def k_match(shape, kind):
    return kind == "练习标志" or shape.kind == {"圆": "circle", "星": "star", "方": "square"}.get(kind)


def shape_position(a, height=False):
    pages = selected_shapes(a, front=True, standard=True)
    if not pages:
        return test(U, "缺少可量测的标准正视图。")
    checks = []
    for p in pages:
        models = p.fields("型号") or p.fields("主型号")
        candidates = p.visual.shapes
        if not p.visual.boundary or not candidates or p.visual.boundary_cover:
            checks.append(unseen([p], "缺少可量测的展示面或标志。", U))
            continue
        mark = max(candidates, key=lambda s: s.box.area).box
        if height:
            if not models or any(f.status == "UNREADABLE" for f in models):
                checks.append(test(U, "缺少同组可读的型号字符高度。", p.anchor("练习标志", mark)))
                continue
            field = models[0]
            ink = field.line.box.crop(p.visual.gray) < 130
            rows = np.flatnonzero(ink.any(axis=1))
            char_height = int(rows[-1] - rows[0] + 1) if len(rows) else 0
            checks.append(test(mark.height * 2 >= char_height * 3 if char_height else None,
                               f"标志高度 {mark.height} px，型号文字墨迹高度 {char_height} px，核对 1.5 倍界值。",
                               p.anchor("练习标志", mark), field.evidence()))
        else:
            middle = p.visual.boundary.center[1]
            checks.append(test(mark.center[1] <= middle,
                               f"展示面水平中线 y={middle:g}，标志中心 y={mark.center[1]:g}。",
                               p.anchor("展示面边界", p.visual.boundary), p.anchor("练习标志", mark)))
    return combine(checks, alternative=True)


def hollow(a, front=False):
    pages = selected_shapes(a, front=front)
    return shape_check(pages, "圆", lambda p, s: not s.filled
                       and not any(s.box.contains(l.box.center) and l.box.area < s.box.area * .68 for l in p.body),
                       "可见闭合空心圆且圆内无文字。")


def declared_circle(a):
    mark = a.flag("declared_mark_type")
    if not normalize(mark):
        return scope_unknown(a, "未申报标志类型。")
    if mark != "圆标":
        return pass_none(a, "申报标志类型未触发圆标义务。")
    return hollow(a)


def shape_order(a):
    pages = selected_shapes(a, front=True)
    checks = []
    for p in pages:
        circles = [s for s in p.visual.shapes if s.kind == "circle"]
        squares = [s for s in p.visual.shapes if s.kind == "square"]
        if not circles or not squares:
            checks.append(unseen([p], "正视图未确认圆标与方标同时出现。"))
            continue
        for circle, square in ((x, y) for x in circles for y in squares):
            checks.append(test(circle.box.center[0] < square.box.center[0],
                               "比较同一正视图内圆标和方标中心横坐标。",
                               p.anchor("圆标", circle.box), p.anchor("方标", square.box)))
    return combine(checks, alternative=True) if checks else test(U, "未提交指定正视图。")


def mark_color(a):
    version = normalize(a.flag("declared_color_version") or a.meta.get("declared_color_name"))
    if version not in ("蓝版", "黄版"):
        return scope_unknown(a, "未确认蓝版或黄版声明。") if not version else pass_none(a, "颜色版本未触发本条。")
    pages = a.get(PACK)
    if a.meta.get("image_color_mode") in ("grayscale", "black_white", "monochrome"):
        return test(U, "材料为黑白图，无法核对圆点颜色。", *(p.overview() for p in pages))
    color = shape_check(pages, "圆", lambda p, s: s.filled and (s.blue if version == "蓝版" else s.yellow),
                        f"{version}所需的实心彩色圆点可见。")
    if color.state == F and pages and all(np.max(np.ptp(p.visual.bgr, axis=2)) < 6 for p in pages):
        return test(U, "图像通道近似灰度，无法判色。", *(p.overview() for p in pages))
    return color


def cancelled(page, shape):
    for line in page.body:
        if "作废" not in line.text or page.unreadable(line):
            continue
        frame = page.visual.group(line)
        if line.box.intersects(shape.box) or (frame and frame.contains(shape.box.center)):
            return True
    return False


def star_count(a):
    pages = selected_shapes(a, front=True)
    checks = []
    for p in pages:
        stars = [s for s in p.visual.shapes if s.kind == "star" and s.filled and not cancelled(p, s)]
        count = len(stars)
        valid = count == 3 if p.clear and not p.visual.covers else False if count > 3 else None
        checks.append(test(valid, f"包装正面有 {count} 个可辨、未作废实心星标。",
                           *(p.anchor("未作废实心星标", s.box) for s in stars), p.overview()))
    return combine(checks, alternative=True) if checks else test(U, "缺少完整包装正面。")


def phrase_conflict(a):
    pages = a.get(PACK)
    first = text_check(pages, "仅供室内使用")
    second = text_check(pages, "适合室外长期放置")
    if first.state == F or second.state == F:
        return test(T, "完整检查未发现两句矛盾文案共存。", *first.evidence, *second.evidence)
    return test(F if first.state == second.state == T else U, "核对室内限制与室外长期使用文案是否共存。",
                *first.evidence, *second.evidence)


def assembly(a):
    pages = a.get(TEXT)
    expected = [("1", "连接底座"), ("2", "固定主体"), ("3", "检查连接")]
    steps = []
    for page in sorted(pages, key=lambda p: (p.context.get("document_id", ""), p.material["page_index"])):
        for line in page.body:
            match = re.fullmatch(r"([0-9]+)\s*[.、]?\s*(.+)", line.text)
            if match and not page.unreadable(line):
                steps.append(((match[1], match[2]), page.line_anchor(line)))
    if [key for key, _ in steps] == expected:
        return test(T, "完整读到三个编号与对应动作，顺序正确。", *(e for _, e in steps))
    if len(steps) > 3 or len({key[0] for key, _ in steps}) < len(steps):
        return test(F, "步骤编号重复或多于规定步骤。", *(e for _, e in steps))
    return unseen(pages, "规定的动作、编号或阅读顺序缺失或不一致。")


def required_phrases(a, phrases, *, roles=PACK, join=False):
    pages = a.get(roles)
    return combine([text_check(pages, phrase, join_lines=join) for phrase in phrases])


def capacity(a):
    declared = decimal(a.meta.get("declared_capacity_ml"))
    return a.field_check(a.get(PACK), "容量",
                         lambda s: measure(s, {"mL": 1, "ml": 1, "L": 1000}) == declared if declared is not None else None,
                         "仅允许 L 与 mL 的精确换算。")


def net_gross(a):
    checks = []
    for p in a.get(PACK):
        net, gross = (p.field(name) for name in ("净重", "总重"))
        units = {"g": 1, "kg": 1000}
        fields = [field_check(f, lambda s: (measure(s, units) or 0) > 0,
                              "只允许正数及 g、kg。") for f in (net, gross)]
        if all(c.state == T for c in fields):
            fields.append(test(measure(net.value, units) <= measure(gross.value, units),
                               "净重须不大于总重。", net.evidence(), gross.evidence()))
        checks.append(combine(fields))
    return combine(checks, alternative=True) if checks else test(F, "未提交标注净重、总重的包装。")


def range_value(value, units):
    pattern = rf"^({NUMBER})\s*([A-Za-z]+)?\s*(?:-|–|—|~|至|到)\s*({NUMBER})\s*([A-Za-z]+)?$"
    match = re.fullmatch(pattern, value.strip("[]【】 "))
    if not match:
        return None
    left, right = match[2] or match[4], match[4] or match[2]
    if left not in units or right not in units:
        return None
    return Decimal(match[1]) * units[left], Decimal(match[3]) * units[right]


def adjustable(a):
    declared = decimal(a.meta.get("declared_height_cm"))

    def contains(s):
        interval = range_value(s, {"cm": 10, "mm": 1})
        if not interval:
            return False
        return interval[0] <= declared * 10 <= interval[1] if declared is not None else None

    return a.field_check(a.get(PACK), "可调高度", contains, "只按 cm 和 mm 换算，并包含端点。")


def percentages(a):
    pages = a.get(PACK)
    checks = []
    for p in pages:
        facts = []
        for line in p.body:
            if not p.unreadable(line):
                matches = re.findall(rf"({NUMBER})\s*%", line.text)
                if matches:
                    facts.append((list(map(Decimal, matches)), p.line_anchor(line)))
        values = [n for nums, _ in facts for n in nums]
        if any(n < 0 or n > 100 for n in values) or sum(values) > 100 or len(values) > 3:
            checks.append(test(F, "可读百分数已超出单项、总和或数量要求。", *(e for _, e in facts)))
        elif len(values) == 3:
            checks.append(test(sum(values) == 100, f"三项填充物百分比合计 {sum(values)}%。", *(e for _, e in facts)))
        else:
            checks.append(unseen([p], "未读到三项规定百分比。"))
    return combine(checks, alternative=True) if checks else test(F, "未提交填充物标注材料。")


def days_since_production(a):
    pages = a.get(PACK)
    use = normalize(a.meta.get("declared_use"))
    if use and not re.search(r"生产后\s*30\s*天内用于练习", use):
        return pass_none(a, "申报用途未触发生产后 30 天条款。")
    if not use and not any(re.search(r"生产后\s*30\s*天内用于练习", l.text) for p in pages for l in p.body):
        return scope_unknown(a, "未确认生产后 30 天内用于练习的声明。")

    def valid(s):
        start = iso(s)
        if not start or not a.date:
            return False
        return 0 <= (a.date - start).days <= 30

    return a.field_check(pages, "生产日", valid, f"审核日 {a.date} 须位于生产日后第 0–30 个自然日。")


def first_pages(a):
    pages = a.get(DOC)
    explicit = [(p, printed_page(p)[0]) for p in pages]
    # A recognized printed number is authoritative. A one-page source with an
    # unidentified printed page can be the standalone certificate, not page 2.
    return [p for p, n in explicit if n == 1 or (n is None and p.material["page_index"] == 1
                                               and len(pages) == 1)]


def document_validity(a):
    checks = [date_checks(p, a.date) for p in a.get(DOC)]
    return combine(checks, alternative=True) if checks else test(F, "未提交证明文件。")


def covers_model(a):
    declared = norm_model(a.meta.get("declared_model"))
    return a.field_check(a.get(DOC), "覆盖型号",
                         lambda s: declared in map(norm_model, tokens(s)) if declared else None,
                         "必须逐项写全型号，不接受通配符。")


def void_document(a):
    pages = a.get(DOC)
    for p in pages:
        visible = [l for l in p.body if "作废" in l.text]
        if any(not p.unreadable(l) for l in visible):
            return test(F, "证明出现清楚可读的作废标记。", *(p.line_anchor(l) for l in visible))
        if visible or any(l.score < .64 and ("作" in l.text or "废" in l.text) for l in p.body):
            return test(U, "无法确认疑似作废标记。", p.overview())
    return unseen(pages, "未见作废标记。", T) if pages else test(F, "未提交证明文件。")


def triple_number(a):
    declared = normalize(a.meta.get("declared_material_number"))
    pages = a.get(PACK)
    proof = first_pages(a)
    checks = [a.field_check(group, "材料编号", lambda v: v == declared if declared else None,
                            "包装、证明首页与申报编号均须一致。", missing=U if group is proof else F)
              for group in (pages, proof)]
    for p in pages:
        for doc in proof:
            pnum, dnum = p.field("材料编号"), doc.field("材料编号")
            if all(n.status == "READABLE" and n.value for n in (pnum, dnum)) and pnum.value != dnum.value:
                checks.append(test(F, "包装与证明首页可读编号已明确不同。", pnum.evidence(), dnum.evidence()))
    return combine(checks)


def batch_range(a):
    packs, documents = a.get(PACK), a.get(DOC)
    def integer(v):
        return int(v) if re.fullmatch(r"[0-9]+", v) else None

    def interval(v):
        pair = re.fullmatch(r"\[?\s*([0-9]+)\s*(?:-|–|—|至|~|,|、)\s*([0-9]+)\s*\]?", v)
        return (int(pair[1]), int(pair[2])) if pair and int(pair[1]) <= int(pair[2]) else None

    one = a.field_check(packs, "批次号", lambda s: integer(s) is not None, "批次号须为非负整数。")
    two = a.field_check(documents, "批次区间", lambda s: interval(s) is not None, "证明须提供合法数字闭区间。")
    if one.state != T or two.state != T:
        return combine([one, two])
    comparisons = []
    for page in packs:
        batch = page.field("批次号")
        if batch.status != "READABLE" or integer(batch.value) is None:
            continue
        for doc in documents:
            limits = doc.field("批次区间")
            pair = interval(limits.value) if limits.status == "READABLE" else None
            if pair:
                comparisons.append(test(pair[0] <= integer(batch.value) <= pair[1],
                                        f"批次 {batch.value} 须落在闭区间 {pair}。", batch.evidence(), limits.evidence()))
    return combine(comparisons, alternative=True)


def specification(a):
    declared = norm_model(a.meta.get("declared_model"))
    packages, proofs = a.get(PACK), a.get(DOC)
    spec = [p.field("规格") for p in packages]
    if not declared:
        return test(U, "申报型号缺失。", *(f.evidence() for f in spec))
    candidates = []
    for p in proofs:
        for region in p.labels() or [None]:
            mf, sf = p.field("型号", region), p.field("规格", region)
            if mf.status == "READABLE" and norm_model(mf.value) == declared and sf.value and sf.status == "READABLE":
                candidates.append((sf.value, sf.evidence()))
        for line in p.body:
            match = re.fullmatch(r"([A-Za-z0-9_-]+)\s*(?:→|->|[:=])\s*(?:规格\s*[:=]\s*)?(.+)", line.text)
            if match and norm_model(match[1]) == declared and not p.unreadable(line):
                candidates.append((match[2], p.line_anchor(line)))
    if not candidates:
        return unseen(proofs, "未在证明中找到指定型号对应的规格。")
    choices = {s for s, _ in candidates}
    anchors = [e for _, e in candidates]
    if len(choices) != 1:
        return test(U, "指定型号存在互相冲突的证明规格。", *anchors)
    return combine([field_check(f, lambda s: s in choices, "只允许比对同型号证明规格。")
                    for f in spec] + [test(T, "已定位对应型号规格。", *anchors)])


def image_match(a):
    packages = a.get(PACK, source="photo")
    proof = a.get((*DOC, "certificate_attachments"))
    matching = []
    for p in packages:
        for q in proof:
            fields = [(p.field(key), q.field(key)) for key in ("主型号", "材料编号")]
            checks = [test(None if any(f.status == "UNREADABLE" for f in pair) else
                           bool(pair[0].value and pair[1].value and
                                (norm_model(pair[0].value) == norm_model(pair[1].value) if i == 0
                                 else pair[0].value == pair[1].value)),
                           f"包装与证明附图的「{pair[0].key}」须匹配。",
                           *(f.evidence() for f in pair)) for i, pair in enumerate(fields)]
            matching.append(combine(checks))
    return combine(matching, alternative=True) if matching else test(F, "缺少包装实拍或证明附图。")


def contact_conflict(a):
    pages = a.get(DOC)
    candidates = [(p, p.field("材料编号", region), p.field("联系方", region))
                  for p in pages for region in active_regions(p)]
    checks = []
    for (p, num, contact), (q, other, other_contact) in combinations(candidates, 2):
        if p.id == q.id or (p.context.get("document_id") and p.context.get("document_id") == q.context.get("document_id")):
            continue
        facts = [f.evidence() for f in (num, contact, other, other_contact)]
        if num.status == other.status == "READABLE" and num.value and num.value == other.value:
            if contact.status == other_contact.status == "READABLE" and contact.value and other_contact.value:
                if contact.value != other_contact.value:
                    return test(U, "同号且未作废的证明中联系方明确冲突。", *facts)
                checks.append(test(T, "同号证明联系方一致。", *facts))
            else:
                checks.append(test(U, "同号证明联系方未读全。", *facts))
        elif num.status == other.status == "READABLE":
            checks.append(test(T, "两份证明编号不同。", *facts))
        else:
            checks.append(test(U, "无法核实两份证明是否同号。", *facts))
    return combine(checks) if checks else test(T, "当前材料未触发两份有效同号证明联系方冲突。",
                                              *(p.overview() for p in pages))


def production_prefix(a):
    production = iso(a.meta.get("production_date"))
    pages = a.get(PACK)
    if not production:
        dates = {iso(f.value) for p in pages for f in p.fields("生产日") if f.status == "READABLE"}
        if len(dates) == 1:
            production = next(iter(dates))
    if not production:
        return test(U, "生产日缺失或不可读。", *(p.overview() for p in pages))
    prefix = "OLD-" if production < date(2026, 1, 1) else "NEW-"
    return a.field_check(pages, "型号", lambda s: s.startswith(prefix),
                         f"生产日 {production} 对应精确前缀 {prefix}。")


def blue_conflict(a):
    color = normalize(a.meta.get("declared_color_name"))
    if color in ("蓝色", "蓝盒", "蓝色练习盒", "蓝", "蓝版"):
        return test(U, "蓝色练习盒同时受必须展示和不得展示正面空心圆约束，同级条款未给优先级。")
    if not color:
        return test(U, "无法由申报确定是否触发蓝色同级冲突。")
    return hollow(a, front=True)


ADVANCED = {
    "R001": front_edges, "R002": face_coverage, "R003": page_coverage,
    "R004": connected_tag, "R006": photo_source, "R007": model_matches,
    "R008": component_set, "R009": serials, "R011": replacement,
    "R012": lambda a: model_matches(a, confusable=True),
    "R013": lambda a: a.field_check(a.get(PACK), "材料编号", material_number, "须为大写 QLAB- 加恰好六位数字。"),
    "R015": lambda a: a.field_check(a.get(PACK), "件数", lambda s: bool(re.fullmatch(r"[0-9]+件", s))
                                   and int(s[:-1]) > 0, "须为正整数后接「件」。"),
    "R016": lambda a: a.field_check(a.get(PACK), "支持地址", https_host, "须以 https:// 开头且主机非空。"),
    "R017": label_dates, "R018": bilingual,
    "R019": lambda a: location(a, "主型号", PACK, "front"),
    "R020": lambda a: location(a, "序列号", BODY),
    "R022": size_carrier, "R023": cutline, "R024": shape_position,
    "R025": declared_circle, "R027": shape_order, "R028": mark_color, "R029": star_count,
    "R030": lambda a: shape_position(a, height=True),
    "R031": lambda a: required_phrases(a, ["仅供练习使用"], join=True),
    "R032": phrase_conflict, "R033": assembly,
    "R034": lambda a: required_phrases(a, ["使用时不可拆卸", "收纳时可拆卸"], roles=TEXT),
    "R036": lambda a: required_phrases(a, ["请勿倒置"]),
    "R037": capacity, "R038": net_gross, "R039": adjustable, "R040": percentages,
    "R042": days_since_production,
    "R043": lambda a: a.field_check(first_pages(a), "材料编号", bool, "须在证明首页明确展示。"),
    "R044": document_validity, "R045": covers_model, "R046": void_document,
    "R047": lambda a: a.field_check(a.get(DOC), "版本",
                                   lambda s: s == normalize(a.meta.get("required_document_version"))
                                   if normalize(a.meta.get("required_document_version")) else None,
                                   "证明版本必须精确匹配申报。"),
    "R049": triple_number, "R051": batch_range, "R052": specification,
    "R053": image_match, "R054": contact_conflict,
    "R055": lambda a: required_phrases(a, ["充电前阅读说明"]),
    "R056": lambda a: a.field_check(a.get(PACK), "内含物", bool, "多件装须有非空内含物清单。"),
    "R057": number_paths, "R058": production_prefix, "R059": blue_conflict,
}
