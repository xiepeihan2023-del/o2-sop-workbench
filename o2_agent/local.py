"""Local audit and annotation entry points."""

import re

from decision import Audit, F, T, U, material_number, normalize, test
from core_rules import CORE, dated_batch, matrix_cells


def local_scope(a):
    key = {
        "R001": "has_outer_package", "R004": "uses_tag", "R009": "independent_sale",
        "R034": "can_disassemble_in_storage", "R059": "is_practice_box", "R060": "is_practice_box",
    }.get(a.rule)
    if key is not None:
        flag = a.flag(key)
        if flag is False:
            return "not_applicable", test(T, f"申报条件 {key} 明确为否。")
        if flag is not True:
            return "unknown", test(U, f"不能从申报确认适用条件 {key}。")
    return None, None


def local_review(task, policy, directory, trace):
    a = Audit(task, policy, directory, trace)
    applicability, result = local_scope(a)
    if applicability:
        return a.finish(result, applicability, "rule_not_applicable" if applicability == "not_applicable" else None)
    handler = CORE.get(a.rule)
    if handler is None:
        from advanced_rules import ADVANCED
        handler = ADVANCED[a.rule]
    result = handler(a)
    applicability = getattr(a, "applicability", "applicable")
    return a.finish(result, applicability, "rule_not_applicable" if applicability == "not_applicable" else None)


def local_annotation(task, policy, directory, trace, target):
    a = Audit(task, policy, directory, trace)
    page = next((p for p in a.get() if p.id == target["material_id"]
                 and p.material["page_index"] == target["page_index"]), None)
    if page is None:
        raise ValueError("annotation_material_not_found")
    description = normalize(target["target"])
    if "矩阵" in description or "单元格" in description or "交叉格" in description:
        cells = matrix_cells(page) or []
        ids = set(re.findall(r"[A-Za-z0-9_-]+", description))
        matches = [(state, box) for row, col, state, box in cells if row.text in ids and col.text in ids]
        if len(matches) != 1:
            raise ValueError("annotation_cell_not_resolved")
        state, box = matches[0]
        return {"value": {T: "有记录", F: "无记录", U: None}[state],
                "status": "unreadable" if state == U else "value", "bbox": page.bbox(box)}
    names = ("有效起始日", "有效截止日", "覆盖型号", "兼容型号", "标称重量", "材料编号", "主型号",
             "序列号", "生产日期", "签发日期", "批次号", "型号", "联系方", "版本", "产品名称", "件数")
    matches = [(description.find(name), -len(name), name) for name in names if name in description]
    if not matches:
        raise ValueError("annotation_target_field_not_resolved")
    _, _, name = min(matches)
    line = page.field(name)
    if line.status != "READABLE":
        if line.region is None:
            raise ValueError("annotation_region_not_resolved")
        return {"value": None, "status": "unreadable", "bbox": page.bbox(line.region)}
    validator = {
        "材料编号": material_number if a.rule in ("B001", "R013") else bool,
        "批次号": dated_batch if a.rule == "R014" else bool,
    }.get(name, bool)
    value = line.line.raw
    if "完整" not in description and "包含字段名" not in description and "字段值" in description:
        value = line.value
    return {"value": value, "status": "value" if validator(line.value) else "invalid_value",
            "bbox": page.bbox(line.region)}
