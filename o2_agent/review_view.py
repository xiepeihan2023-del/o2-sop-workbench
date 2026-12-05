"""Plain-language views derived from the task and the recorded decision."""

from collections import defaultdict
from functools import lru_cache
import re

from engine import ROOT, rows


FIELDS = {
    "market": "销售市场", "category": "商品类别", "power_mode": "供电方式",
    "declared_model": "申报型号", "old_model": "原型号", "declared_color_name": "申报颜色",
    "package_longest_edge_mm": "包装最长边", "declared_quantity": "申报件数",
    "declared_capacity_ml": "申报容量", "declared_height_cm": "申报高度",
    "declared_material_number": "申报材料编号", "required_document_version": "要求的证明版本",
    "language_mode": "标签语言", "target_field": "核查字段", "expected_page_count": "应提交页数",
    "production_date": "生产日期", "withdrawal_date": "撤回日期",
    "declared_component_models": "申报组件型号", "required_faces": "需要的包装视图",
    "has_outer_package": "是否有外包装", "can_disassemble_in_storage": "收纳时是否可拆卸",
    "uses_tag": "是否使用附签", "independent_sale": "是否独立销售", "is_practice_box": "是否为练习盒",
}
UNITS = {
    "package_longest_edge_mm": " 毫米", "declared_capacity_ml": " 毫升", "declared_height_cm": " 厘米",
    "declared_quantity": " 件", "expected_page_count": " 页",
}
FACE_NAMES = {"front": "正面", "back": "背面", "side": "侧面", "left": "左侧",
              "right": "右侧", "top": "顶部", "bottom": "底部"}
MATERIAL_NAMES = {
    "package_photos": "包装照片", "package_photo": "包装照片", "product_photos": "商品照片",
    "label_photos": "标签照片", "tag_photos": "附签照片", "certificate_pages": "证明文件",
    "instruction_photos": "说明书照片", "manual_pages": "说明书",
}


def text(value):
    return value.strip() if isinstance(value, str) else ""


def status(prediction):
    if prediction["execution_status"] != "completed":
        return "error"
    return prediction["label"]


@lru_cache(maxsize=1)
def rule_titles():
    return {r["rule_id"]: r["title"] for r in rows(ROOT / "01_规则包/进阶规则60条.jsonl")}


def product(task):
    metadata = task["metadata"]
    scenario = metadata.get("scenario")
    name = (text(metadata.get("declared_product_name")) or text(metadata.get("product_name"))
            or text(metadata.get("category")))
    if not name and isinstance(scenario, dict) and scenario.get("is_practice_box") is True:
        name = "练习盒"
    attributes = []
    for key, label in FIELDS.items():
        value = metadata.get(key)
        if text(value):
            if key == "category" and value.strip() == name:
                continue
            display = value.strip()
        elif type(value) in (int, float):
            display = f"{value}{UNITS.get(key, '')}"
        elif isinstance(value, list) and all(isinstance(v, str) for v in value) and value:
            display = "、".join(FACE_NAMES.get(v, v) if key == "required_faces" else v for v in value)
        else:
            continue
        attributes.append({"label": label, "value": display})
    components = metadata.get("declared_components")
    if isinstance(components, list) and components:
        attributes.append({"label": "申报组件数", "value": f"{len(components)} 个"})
    if isinstance(scenario, dict):
        for key, label in (("declared_color_version", "申报颜色版本"), ("declared_mark_type", "申报标志")):
            if value := text(scenario.get(key)):
                attributes.append({"label": label, "value": value})
    return {"name": name or "商品名称未填写", "name_provided": bool(name),
            "model": text(metadata.get("declared_model")), "attributes": attributes}


def unit_view(task, prediction):
    rule_id = task["rule_id"]
    return {
        "id": task["audit_unit_id"], "status": status(prediction), "product": product(task),
        "applicability": prediction["applicability"],
        "check": "包装标签与证明文件" if rule_id == "B001" else rule_titles().get(rule_id, "商品材料检查"),
    }


def scope_reason(parts, not_applicable):
    names = [label for field, label in FIELDS.items()
             if re.search(rf"(?<![A-Za-z_]){re.escape(field)}(?![A-Za-z_])", " ".join(parts))]
    subject = "、".join(names)
    if not_applicable:
        return [f"申报的{subject}不在这条规则的适用范围内。"] if names else parts
    return [f"请先核对{subject}，现有申报信息不足以判断这条规则是否适用。"] if names else parts


def check_facts(task, evidence, field):
    materials = {m["material_id"]: m["role"] for m in task["materials"]}
    observed = defaultdict(set)
    for e in evidence:
        match = re.fullmatch(rf"{re.escape(field)}\s*[：:]\s*(.+)", e["fact"])
        if match:
            role = materials.get(e["material_id"])
            observed[MATERIAL_NAMES.get(role, "审核材料")].add(match[1])
    return observed


def baseline_pass(parts, meta):
    results = []
    model = text(meta.get("declared_model"))
    if model and any("型号须与申报值匹配" in p for p in parts):
        results.append(f"标签上的型号与申报一致，证明覆盖型号 {model}。")
    number = next((m[1] for p in parts if (m := re.match(r"「材料编号」读值为 (.+?)。", p))), None)
    if number:
        results.append(f"标签和证明上的材料编号都是 {number}，编号格式符合要求。")
    date = next((m.groups() for p in parts if (m := re.fullmatch(
        r"审核日 (\S+)，有效期闭区间 (\S+) 至 (\S+)。", p))), None)
    if date:
        results.append(f"证明有效期为 {date[1]} 至 {date[2]}，覆盖审核日 {date[0]}。")
    if any("标签位于外包装" in p for p in parts):
        results.append("标签在外包装上。")
    elif any("固定附签可见" in p for p in parts):
        results.append("附签固定在包装上，申报尺寸符合使用附签的条件。")
    return results


def component_reasons(parts, signed, evidence):
    mismatched = set()
    missing = []
    reasons = []
    for part in parts:
        found = re.fullmatch(r"组件 (.+?) 的材料配对为 (.+?)，申报为 (.+?)。", part)
        if found:
            component, seen, stated = found.groups()
            if seen != stated:
                mismatched.add(component)
                reasons.append(f"组件 {component} 在证明中对应 {seen}，申报的是 {stated}，两处不一致。")
            else:
                reasons.append(f"组件 {component} 在证明中对应 {seen}，与申报一致。")
        elif found := re.fullmatch(r"未找到组件 (.+?) 的申报配对。", part):
            missing.append(found[1])
        else:
            reasons.append(part)
    for component in missing:
        if component in mismatched:
            continue
        covered = any((e["fact"].startswith(f"组件 {component} ×") and "斜纹不可读" in e["fact"])
                      for e in evidence)
        if signed == "ambiguous":
            detail = "对应的表格被遮挡" if covered else "证明上的对应信息还无法确认"
            reasons.append(f"组件 {component} 的型号待核对，{detail}。")
        else:
            reasons.append(f"证明中缺少组件 {component} 所申报的型号对应关系。")
    return reasons


def plain_reason(part, signed, task, evidence):
    metadata = task["metadata"]
    rule_id = task["rule_id"]
    if part == "包装或附签编号须与关联证明一致。":
        facts = check_facts(task, evidence, "材料编号")
        doc = facts.get("证明文件", set())
        package = facts.get("包装照片", set()) | facts.get("附签照片", set())
        if signed == "reject" and len(doc) == len(package) == 1:
            return f"包装或附签上的编号是 {next(iter(package))}，证明上的编号是 {next(iter(doc))}，两处不一致。"
        return "包装或附签的材料编号与证明上的编号不一致。" if signed == "reject" else "请核对标签与证明上的材料编号是否一致。"
    if match := re.fullmatch(r"申报最长边 (.+?) mm 已达 (.+?) mm，独立附签不符合外包装载体要求。", part):
        return f"包装最长边申报为 {match[1]} 毫米。达到 {match[2]} 毫米时，标签必须在外包装上，单独的附签不符合要求。"
    if match := re.match(r"完整检查区没有非空「(.+?)」。", part):
        field = match[1]
        matches = {e["material_id"] for e in evidence if f"未见「{field}」" in e["fact"]}
        roles = {MATERIAL_NAMES.get(m["role"], "审核材料") for m in task["materials"] if m["material_id"] in matches}
        return f"{'、'.join(sorted(roles)) or '检查范围'}中没有填写「{field}」。"
    if match := re.fullmatch(r"「(.+?)」读值为 (.+?)。(.*)", part):
        field, value, requirement = match.groups()
        declared = text(metadata.get("declared_model"))
        if signed == "reject" and field in ("型号", "主型号") and declared and rule_id in {"B001", "R007", "R010", "R012"}:
            return f"包装上的{field}是 {value}，申报的是 {declared}，两处不一致。"
        if signed == "reject" and "合法公历日期" in requirement:
            return f"「{field}」填写的是 {value}，这个日期无效。"
        if signed == "reject" and field == "材料编号" and "QLAB-" in requirement:
            return f"材料编号写的是 {value}。要求大写 QLAB- 后接 6 位数字。"
        if signed == "reject" and rule_id == "R014" and field == "批次号":
            return f"批次号写的是 {value}。须由 8 位真实日期、连字符和 3 位流水号组成。"
        if signed == "reject" and rule_id == "R037" and metadata.get("declared_capacity_ml") is not None:
            return f"包装容量写的是 {value}，申报容量为 {metadata['declared_capacity_ml']} 毫升。两处容量应一致，单位用升或毫升。"
        if signed == "reject" and rule_id == "R039" and metadata.get("declared_height_cm") is not None:
            return f"包装标的高度范围是 {value}。范围必须包含申报高度 {metadata['declared_height_cm']} 厘米。"
        if signed == "reject" and rule_id == "R047" and text(metadata.get("required_document_version")):
            return f"证明的版本是 {value}，要求的版本是 {metadata['required_document_version']}。"
        return f"「{field}」显示为 {value}。{requirement}"
    if match := re.fullmatch(r"审核日 (\S+)，有效期闭区间 (\S+) 至 (\S+)。", part):
        if signed == "reject":
            day, start, end = match.groups()
            if start > end:
                return f"证明的开始日期是 {start}，比截止日期 {end} 更晚。"
            return f"审核日为 {day}，没有落在证明的有效期 {start} 至 {end} 内。"
        return f"证明的有效期为 {match[2]} 至 {match[3]}，覆盖审核日 {match[1]}。"
    if part.startswith("未能确认所需文案"):
        phrase = part.removeprefix("未能确认所需文案").rstrip("。")
        return f"材料中没有找到规定文案 {phrase}。" if signed == "reject" else f"请核对材料上是否有 {phrase}。"
    if part == "两字段分布于独立标签，或完整标签内缺少规定字段。":
        absent = [m[1] for e in evidence if (m := re.search(r"未见「(.+?)」字段", e["fact"]))]
        if absent:
            return f"标签上缺少「{'、'.join(dict.fromkeys(absent))}」。型号和材料编号应放在同一张标签上。"
        return "型号和材料编号分开印在不同标签上，要求放在同一张标签上。"
    if part == "检查范围内外包装与附签均无型号。":
        return "外包装和附签上都没有找到型号。"
    if part == "外包装路径仍无法确认，或只有附签载明型号而「较小」缺少定义。":
        return "现有图片不足以确认外包装是否标出了型号。仅凭附签也无法确认，规则没有规定多小的包装可以只用附签。"
    if part.startswith("没有确认检查面 "):
        for key, face in FACE_NAMES.items():
            part = part.replace(f"检查面 {key} ", f"包装{face}")
    if signed == "reject":
        if part == "未见满足条件的图形。" and rule_id == "R025":
            return "包装上需要有一个闭合的空心圆，圆内不能有文字。提交的照片没有符合这个要求的标志。"
        if part == "未见满足条件的图形。" and rule_id == "R028":
            color = metadata.get("scenario", {}).get("declared_color_version") if isinstance(metadata.get("scenario"), dict) else None
            return f"包装上的圆点颜色不符合申报的{color or '版本'}要求。"
        wording = {
            "核验给定线段是否穿过型号或材料编号的文字区域。": "开封线压到了型号或材料编号的文字，要求开封线避开两项文字。",
            "比较同一正视图内圆标和方标中心横坐标。": "圆标没有位于方标的左边，要求圆标在左、方标在右。",
            "核对室内限制与室外长期使用文案是否共存。": "包装同时写了仅供室内使用和适合室外长期使用，两个说明相互冲突。",
            "包装与证明附图的「主型号」须匹配。": "包装上的主型号与证明附图上的主型号不一致或缺失。",
            "包装与证明附图的「材料编号」须匹配。": "包装上的材料编号与证明附图上的编号不一致或缺失。",
            "净重须不大于总重。": "申报材料上的净重大于总重，要求净重不超过总重。",
            "启用日不得晚于截止日。": "标签上的启用日比截止日更晚，日期顺序填反了。",
        }
        if part in wording:
            return wording[part]
        if rule_id == "R024" and part.startswith("展示面水平中线"):
            return "标志位于包装展示面中线下方，要求位于中线或中线以上。"
    return (part.replace("不可完整辨读", "看不清").replace("不可读或检查范围不足", "看不清，或照片没有拍全")
            .replace("业务锚点", "用来确认是同一商品的信息").replace("固定连接关系", "是否固定在包装上")
            .replace("明确裁切", "被裁掉").replace("待核验", "待核对"))


def review_view(task, prediction):
    view = unit_view(task, prediction)
    parts = list(dict.fromkeys(part.strip() for part in prediction["reason"].split("；") if part.strip()))
    signed = view["status"]
    evidence = prediction["evidence"]
    headline = {
        "pass": "这次检查通过", "reject": "有要求未满足", "ambiguous": "需要人工核对",
        "error": "本次未能完成检查",
    }[signed]
    app = prediction["applicability"]
    if signed == "error":
        reasons = ["审核程序未能读完或处理材料。请检查资料是否齐全，再试一次。"]
    elif app == "not_applicable":
        headline = "这条规则不适用于该商品"
        reasons = scope_reason(parts, True)
    elif app == "unknown":
        reasons = scope_reason(parts, False)
    elif task["rule_id"] == "R050":
        reasons = component_reasons(parts, signed, evidence)
    else:
        matched = baseline_pass(parts, task["metadata"]) if signed == "pass" and task["rule_id"] == "B001" else []
        reasons = matched or [plain_reason(part, signed, task, evidence) for part in parts]
    return view | {
        "headline": headline, "reasons": list(dict.fromkeys(reasons)), "review_date": task["review_date"],
        "reason_title": {"pass": "通过依据", "reject": "没满足的要求", "ambiguous": "需要核对的地方",
                         "error": "如何处理"}[signed],
    }


def material_name(task, material):
    context = task["metadata"].get("material_context", {})
    detail = context.get(material["material_id"], {}) if isinstance(context, dict) else {}
    face = FACE_NAMES.get(detail.get("face_id")) if isinstance(detail, dict) else None
    base = MATERIAL_NAMES.get(material["role"], "审核材料")
    return f"{base} · {face}" if face and base == "包装照片" else base
