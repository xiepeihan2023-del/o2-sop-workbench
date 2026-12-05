"""Shared evidence and three-valued operators for the public rule book."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from itertools import combinations
from pathlib import Path
import re

from contracts import safe_relative, visual_evidence_required
from vision import Box, digest, inspect, model_signature, normalize
import numpy as np

T, F, U = "TRUE", "FALSE", "UNKNOWN"
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
PACK = ("package_photos",)
DOC = ("certificate_pages",)
TAG = ("tag_photos",)
BODY = ("product_photos",)
TEXT = ("package_photos", "product_photos", "tag_photos", "instruction_pages", "manual_pages")
NAMES = {
    "型号": ("型号",),
    "主型号": ("主型号",),
    "材料编号": ("材料编号",),
    "覆盖型号": ("覆盖型号", "覆盖机型"),
    "有效起始日": ("有效起始日", "有效开始日", "有效期起始日"),
    "有效截止日": ("有效截止日", "有效结束日", "有效期截止日"),
    "签发日": ("签发日", "签发日期"),
    "生产日": ("生产日", "生产日期"),
    "标称重量": ("标称重量", "重量"),
    "容量": ("容量", "标称容量"),
    "规格": ("规格", "包装规格"),
    "版本": ("版本", "文件版本"),
    "联系方": ("联系方", "联系方名称"),
    "组件型号": ("组件型号", "组件型号清单", "组件清单", "套装组件"),
    "可调高度": ("可调高度", "高度范围", "可调高度区间"),
    "批次区间": ("批次区间", "批次号范围", "批次号区间", "数字批次区间"),
}


def norm_model(value):
    source = normalize(value)
    upper = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")
    return source.translate(upper).replace(" ", "").replace("-", "")


def iso(value):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", normalize(value)):
        return None
    try:
        return date.fromisoformat(normalize(value))
    except ValueError:
        return None


def decimal(value):
    if type(value) not in (str, int, float, Decimal):
        return None
    try:
        n = Decimal(str(value))
        return n if n.is_finite() else None
    except InvalidOperation:
        return None


def measure(value, units):
    match = re.fullmatch(rf"({NUMBER})\s*([A-Za-z]+)", normalize(value))
    if not match or match[2] not in units:
        return None
    return Decimal(match[1]) * units[match[2]]


def tokens(value):
    return [part.strip() for part in re.split(r"[,、;|/\n]+", normalize(value)) if part.strip()]


def material_number(value):
    return bool(re.fullmatch(r"QLAB-[0-9]{6}", normalize(value)))


def state(value):
    return U if value is None else T if value else F


def deduplicate(items):
    return list({(item["material_id"], item["page_index"], tuple(item.get("bbox", ())), item["fact"]): item
                 for item in items}.values())


@dataclass
class Check:
    state: str
    reason: str
    evidence: list


def test(value, reason, *evidence):
    return Check(value if value in (T, F, U) else state(value), reason, list(evidence))


def combine(checks, alternative=False):
    if not checks:
        raise ValueError("missing_required_checks")
    decisive = T if alternative else F
    weakest = F if alternative else T
    selected = [c for c in checks if c.state == decisive]
    if selected:
        value = decisive
    else:
        selected = [c for c in checks if c.state == U]
        value = U if selected else weakest
    selected = selected or checks
    return Check(value, "；".join(dict.fromkeys(c.reason for c in selected)),
                 deduplicate(e for c in selected for e in c.evidence))


@dataclass
class Field:
    key: str
    value: str
    status: str
    page: "Page"
    line: object = None
    region: Box | None = None

    def evidence(self):
        if self.status == "READABLE":
            return self.page.anchor(self.line.raw, self.region or self.line.box)
        if self.status == "CONFIRMED_ABSENT":
            return self.page.anchor(f"所示检查区域未见「{self.key}」字段。", self.region)
        return self.page.anchor(f"「{self.key}」字段所在区域不可完整辨读。", self.region)


class Page:
    def __init__(self, material, context, directory, trace):
        path = Path(directory).resolve()
        if not safe_relative(material["relative_path"]):
            raise ValueError("unsafe_material_path")
        for part in material["relative_path"].split("/"):
            path = path / part
            if path.is_symlink() or path.is_junction():
                raise ValueError("symlink_material")
        raw = path.read_bytes()
        previous_hits = inspect.cache_info().hits
        self.visual = inspect(raw, material["media_type"], material["page_index"])
        self.material = material
        self.context = context
        self.id = material["material_id"]
        self.role = material["role"]
        self.face = context.get("face_id")
        self.source = context.get("source_type")
        self.standard = context.get("is_standard_front_view")
        sha = digest(raw)
        trace.setdefault("material_hashes", {})[self.id] = sha
        trace.setdefault("observations", {})[self.id] = {
            "source_page": material["page_index"],
            "image_sha256": sha,
            "ocr_cache_hit": inspect.cache_info().hits > previous_hits,
            "frame": self.bbox(self.visual.boundary) if self.visual.boundary else None,
            "labels": [self.bbox(b) for b in self.visual.frames if b != self.visual.boundary],
            "occlusions": [self.bbox(c) for c in self.visual.covers],
            "lines": [{"raw": line.raw, "confidence": round(line.score, 4),
                       "status": "UNREADABLE" if self.unreadable(line) else "READABLE",
                       "bbox": self.bbox(line.box)} for line in self.body],
        }

    @property
    def body(self):
        return tuple(line for line in self.visual.lines
                     if not re.match(r"^(?:档案\s*[0-9]|运输记录|批次备注|练习资料[·•]|"
                                     r"(?:包装资料|证明文件|商品资料|附签资料)\s*[/／])", line.text))

    @property
    def inspection_box(self):
        return self.visual.boundary

    @property
    def clear(self):
        return bool(self.inspection_box) and not self.visual.boundary_cover

    def bbox(self, box):
        return box.relative(self.visual.width, self.visual.height)

    def anchor(self, fact, box=None):
        result = {"material_id": self.id, "page_index": self.material["page_index"], "fact": fact}
        if box and box.area > 0:
            result["bbox"] = self.bbox(box)
        return result

    def overview(self):
        if self.body:
            lines = "、".join(line.text for line in self.body[:5] if not self.unreadable(line))
            if lines:
                return self.anchor(f"可辨文字：{lines}", self.inspection_box)
        return self.anchor("规定区域及可见边界" if self.clear else "当前材料的可见范围", self.inspection_box)

    def unreadable(self, line):
        return line.score < .64 or self.visual.cover_for(line) is not None

    def line_anchor(self, line):
        return self.anchor(line.raw, line.box)

    def ink_anchor(self, line):
        """Tighten the evidence for a small printed row or column header."""
        box = line.box
        ink = box.crop(self.visual.gray) < 145
        y, x = np.nonzero(ink)
        if len(x):
            box = Box(box.left + int(x.min()), box.top + int(y.min()),
                      box.left + int(x.max()) + 1, box.top + int(y.max()) + 1)
        return self.anchor(line.raw, box)

    def fields(self, name, region=None):
        names = NAMES.get(name, (name,))
        pattern = r"^(" + "|".join(re.escape(alias) for alias in sorted(names, key=len, reverse=True)) + r")\s*[:=]\s*(.*)$"
        result = []
        for line in self.body:
            if region and not region.contains(line.box.center):
                continue
            match = re.match(pattern, line.text)
            if not match:
                continue
            cover = self.visual.cover_for(line)
            box = line.box.join(cover) if cover else line.box
            status = "UNREADABLE" if cover is not None or line.score < .64 else "READABLE"
            result.append(Field(name, match[2].strip(), status, self, line, box))
        return result

    def field(self, name, region=None):
        found = self.fields(name, region)
        if found:
            values = {f.value for f in found if f.status == "READABLE"}
            if len(values) <= 1:
                return next((f for f in found if f.status == "READABLE"), found[0])
            return Field(name, "", "UNREADABLE", self, region=region or self.inspection_box)
        cover = next((b for b in self.visual.covers if region is None or region.intersects(b)), None)
        box = region or self.inspection_box
        if cover or (not box or self.visual.boundary_cover and region is None):
            return Field(name, "", "UNREADABLE", self, region=cover or box)
        return Field(name, "", "CONFIRMED_ABSENT", self, region=box)

    def labels(self):
        return sorted({self.visual.group(line) for line in self.body
                       if self.visual.group(line) is not None}, key=lambda b: (b.top, b.left))

    def body_box(self):
        for line in self.body:
            if line.text in ("外包装", "包装盒", "商品本体", "产品本体"):
                return self.visual.group(line)
        return None

    def carrier(self, region):
        body = self.body_box()
        if body and region and not body.intersects(region):
            connection = self.visual.link(body, region)
            return ("tag", connection) if connection or self.role in (*PACK, *TAG, *BODY) else ("unknown", None)
        if self.role in TAG:
            return "tag", None
        if self.role in PACK:
            return "package", None
        if self.role in BODY:
            return "product", None
        return "unknown", None


class Audit:
    def __init__(self, task, policy, directory, trace):
        self.task = task
        self.rule = task["rule_id"]
        self.meta = task["metadata"]
        self.policy = policy
        self.directory = directory
        self.trace = trace
        self.date = iso(task["review_date"])
        self.context = self.meta.get("material_context", {})
        self.context = self.context if isinstance(self.context, dict) else {}
        self.loaded = {}

    def ctx(self, material):
        context = self.context.get(material["material_id"], {})
        return context if isinstance(context, dict) else {}

    def get(self, roles=(), face=None, source=None, standard=None):
        result = []
        for m in self.task["materials"]:
            context = self.ctx(m)
            if ((roles and m["role"] not in roles) or (face is not None and context.get("face_id") != face)
                    or (source is not None and context.get("source_type") != source)
                    or (standard is not None and context.get("is_standard_front_view") is not standard)):
                continue
            mid = m["material_id"]
            if mid not in self.loaded:
                self.loaded[mid] = Page(m, context, self.directory, self.trace)
            result.append(self.loaded[mid])
        return result

    def flag(self, key):
        scenario = self.meta.get("scenario", {})
        return scenario.get(key) if isinstance(scenario, dict) else None

    def field_check(self, pages, name, predicate, requirement, *, missing=F):
        if not pages:
            return test(missing, f"未提交可核验「{name}」的指定材料。")
        checks = [field_check(p.field(name), predicate, requirement) for p in pages]
        return combine(checks, alternative=True)

    def finish(self, check, applicability="applicable", reason_code=None):
        label = {T: "pass", F: "reject", U: "ambiguous"}[check.state]
        evidence = check.evidence
        if not evidence and visual_evidence_required(self.task, applicability):
            pages = list(self.loaded.values()) or self.get()
            evidence = [p.overview() for p in pages[:3]]
        source = self.policy["source"]
        if self.rule == "B001":
            parts = [part for part in source.splitlines() if re.match(r"[1-6]\. ", part)]
            matches = ("冲突", "有效", "覆盖", "载体", "型号", "不可")
            selectors = (5, 4, 3, 2, 1, 6)
            position = next((index for keyword, index in zip(matches, selectors)
                             if keyword in check.reason), 6)
            source = next((part for part in parts if part.startswith(str(position))), source)
        evidence = [item | {"rule_quote": source} for item in deduplicate(evidence)[:100]]
        self.trace.update(decision_state=check.state, applicability=applicability,
                          material_model=model_signature(), ocr_calls=sum(
                              not item["ocr_cache_hit"] for item in self.trace.get("observations", {}).values()))
        return {"label": label, "applicability": applicability, "execution_status": "completed",
                "reason": check.reason[:16000], "reason_code": reason_code or {
                    T: "requirements_satisfied", F: "confirmed_violation", U: "needs_verification"
                }[check.state], "evidence": evidence}


def field_check(field, predicate, requirement):
    evidence = field.evidence()
    if field.status == "UNREADABLE":
        return test(U, f"「{field.key}」不可读或检查范围不足。", evidence)
    if field.status == "CONFIRMED_ABSENT" or not field.value:
        return test(F, f"完整检查区没有非空「{field.key}」。", evidence)
    result = predicate(field.value)
    return test(result, f"「{field.key}」读值为 {field.value}。{requirement}", evidence)


def text_check(pages, phrase, *, join_lines=False):
    for page in pages:
        found = [line for line in page.body if not page.unreadable(line) and phrase in line.text]
        if found:
            return test(T, f"所需文案「{phrase}」清楚可见。", *(page.line_anchor(l) for l in found))
        if join_lines:
            lines = [line for line in page.body if not page.unreadable(line)]
            if phrase in "".join(line.text for line in lines):
                return test(T, f"跨行读到完整文案「{phrase}」。", *(page.line_anchor(l) for l in lines))
    uncertain = any(not p.clear or p.visual.covers for p in pages)
    return test(U if uncertain else F, f"未能确认所需文案「{phrase}」。", *(p.overview() for p in pages))


def date_checks(page, review, region=None):
    start, end = (page.field(name, region) for name in ("有效起始日", "有效截止日"))
    checks = [field_check(f, lambda s: iso(s) is not None, "应为合法公历日期。") for f in (start, end)]
    if all(c.state == T for c in checks):
        dating = iso(start.value), iso(end.value)
        checks.append(test(dating[0] <= dating[1] and dating[0] <= review <= dating[1] if review
                           else False, f"审核日 {review}，有效期闭区间 {dating[0]} 至 {dating[1]}。",
                           start.evidence(), end.evidence()))
    return combine(checks)


def fixed_carrier(page, label, limit, size):
    kind, connection = page.carrier(label)
    if kind == "package":
        return test(T if size is not None else U,
                    "标签位于外包装。" if size is not None else "包装最长边申报缺失或非法。",
                    page.anchor("外包装标签所在区域", label))
    if kind != "tag":
        return test(U, "无法确认承载标签的对象。", page.overview())
    facts = [page.anchor("附签独立区域", label)]
    if connection:
        facts.append(page.anchor("连接两轮廓的细线", connection))
    if size is not None and size >= limit:
        return test(F, f"申报最长边 {size} mm 已达 {limit} mm，独立附签不符合外包装载体要求。", *facts)
    if not connection:
        return test(U if page.visual.covers or not page.clear else F, "同图未能确认附签固定连接关系。", *facts)
    return test(T if size is not None else U, f"固定附签可见，申报最长边须小于 {limit} mm。", *facts)


def active_regions(page):
    regions = page.labels()
    if not regions:
        regions = [None]
    for region in regions:
        lines = [line for line in page.body if region is None or region.contains(line.box.center)]
        if not any("作废" in line.text and not page.unreadable(line) for line in lines):
            yield region
