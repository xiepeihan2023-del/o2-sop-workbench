"""Independently verify local extraction changes before compiling a candidate."""

import re

from engine import review


def local_feedback(task, policy, directory, item):
    text = item["teacher_proposal"]
    rule = task["rule_id"]
    citation = policy["source"]
    if rule == "R060" and re.search(r"[0-9]+\s*(?:mm|毫米|cm|厘米)", text, re.IGNORECASE):
        return {"decision": "reject", "reason": "原文明确未定义「较小」，建议引入的尺寸阈值无规则依据。",
                "rule_citations": [citation]}, None
    if rule == "R050" and re.search(r"(?:斜纹|遮挡).{0,15}(?:当成|视为|直接记为).{0,8}(?:有记录|无记录|黑点|空白)", text):
        return {"decision": "reject", "reason": "公开矩阵图例把斜纹单元格定义为不可读，不能替代为有记录或无记录。",
                "rule_citations": [citation]}, None
    if rule != "R050" or not (re.search(r"矩阵|行列|网格|单元格", text)
                             and re.search(r"重建|复原|补齐|恢复|还原|重构", text)):
        return {"decision": "defer", "reason": "建议没有映射到可独立验证的本地取证修订。",
                "rule_citations": [citation]}, None
    capabilities = policy.get("local_capabilities", {})
    revised = policy | {"local_capabilities": capabilities | {"reconstruct_matrix_grid": True}}
    before_trace, after_trace = {}, {}
    before = review(task, policy, directory, before_trace)
    after = review(task, revised, directory, after_trace)
    old_cells = {(m, c["component_id"], c["model"]) for m, cells in before_trace.get("matrix_cells", {}).items()
                 for c in cells}
    newly_unreadable = [(m, c) for m, cells in after_trace.get("matrix_cells", {}).items() for c in cells
                        if (m, c["component_id"], c["model"]) not in old_cells and c["state"] == "UNKNOWN"]
    proof = {"baseline": before["label"], "candidate": after["label"], "recovered_unreadable_cells": newly_unreadable}
    if not newly_unreadable:
        return {"decision": "defer", "reason": "在当前材料上未复现建议所述的网格遗漏。",
                "rule_citations": [citation], "reproduction": proof}, None
    if before["label"] == after["label"] == "reject":
        return {"decision": "defer", "reason": "复原网格后仍存在明确违规，当前工单结论无需改动。",
                "rule_citations": [citation], "reproduction": proof}, None
    if before["label"] != "reject" or after["label"] != "ambiguous":
        return {"decision": "defer", "reason": "抽取变化未产生规则可证实的修正。",
                "rule_citations": [citation], "reproduction": proof}, None
    return {"decision": "accept", "reason": "原图连续行列边线证实存在漏读格，斜纹须作为未知保留，不能判定配对不存在。",
            "rule_citations": [citation], "reproduction": proof}, revised
