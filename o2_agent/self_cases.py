"""Generate independent paired cases from the published rule text.

Every image is drawn from the case specification. The inference process receives
ordinary task JSONL and PNGs. The evaluation directory contains the labels.
"""

import argparse
from dataclasses import dataclass, field
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5
import os

from PIL import Image, ImageDraw, ImageFont

from engine import jsonl, write

WIDTH, HEIGHT = 1000, 760
PAPER = (58, 52, 942, 708)
INK = "#162833"


@dataclass
class Sheet:
    lines: tuple = ()
    role: str = "package_photos"
    context: dict = field(default_factory=dict)
    draw_kind: str = ""
    shapes: tuple = ()
    cut: tuple | None = None


def sheet(*lines, role="package_photos", face="front", source="photo", standard=True,
          draw_kind="", shapes=(), cut=None, **context):
    return Sheet(lines, role, {"face_id": face, "source_type": source,
                               "is_standard_front_view": standard, **context}, draw_kind, shapes, cut)


def cert(*lines, **kw):
    return sheet(*lines, role="certificate_pages", **kw)


def asset_id(key):
    return uuid5(NAMESPACE_URL, "urn:o2-self-cases-dec2026:" + key).hex


def star(draw, x, y, size, color):
    from math import cos, pi, sin
    points = []
    for i in range(10):
        angle = i * pi / 5 - pi / 2
        radius = size if i % 2 == 0 else size * .43
        points.append((round(x + radius * cos(angle)), round(y + radius * sin(angle))))
    draw.polygon(points, fill=color)


def render(target, spec, number, font):
    bg = "#e3e9ee" if number % 2 else "#ecede5"
    image = Image.new("RGB", (WIDTH, HEIGHT), bg)
    g = ImageDraw.Draw(image)
    border = (-75, 52, 942, 708) if spec.draw_kind == "cropped" else PAPER
    g.rectangle(border, fill="#fffcf6", outline="#43525d", width=4)
    x = 146 + number % 3 * 27
    y = 161 + number % 4 * 11
    width = 680 - number % 4 * 25
    g.text((91, 89), "练习证纸" if spec.role == "certificate_pages" else "练习包装", font=font(25), fill="#4a646e")
    if spec.draw_kind == "attached":
        body = (102, 147, 445, 618)
        tag = (580, 249, 956, 466)
        g.rectangle(body, fill="#fffef9", outline=INK, width=4)
        g.text((122, 174), "外包装", font=font(32), fill=INK)
        g.rectangle(tag, fill="white", outline=INK, width=4)
        g.line((444, 290, 581, 315), fill=INK, width=6)
        x, y = 594, 282
    elif spec.draw_kind == "matrix":
        top, left, w, h = 310, 250, 270, 164
        g.text((90, 143), "组件对应矩阵", font=font(34), fill=INK)
        g.text((90, 190), "黑点表示有记录，空白表示无记录，斜纹不可读。", font=font(26), fill=INK)
        rows, cols, values = spec.shapes
        for i, key in enumerate(cols):
            g.text((left + i*w + 55, top - 53), key, font=font(35), fill=INK)
        for j, key in enumerate(rows):
            g.text((148, top + j*h + 55), key, font=font(35), fill=INK)
        for i in range(len(cols)):
            for j in range(len(rows)):
                l, t = left + i*w, top + j*h
                state = values[j][i]
                g.rectangle((l, t, l+w, t+h), fill="#fffef9" if state != "hatch" else "#a1aba9",
                            outline="#4c6168", width=3)
                if state == "dot":
                    g.ellipse((l+w//2-16, t+h//2-16, l+w//2+16, t+h//2+16), fill=INK)
                if state == "hatch":
                    # The overlay covers the rule grid stroke itself.
                    g.rectangle((l, t, l+w, t+h), fill="#a1aba9")
                    for off in range(4, w-2, 7):
                        g.line((l+off, t+3, l+off, t+h-3), fill="#b9c4c2", width=2)
        image.save(target)
        return
    elif spec.lines:
        g.rectangle((x-20, y-18, x+width, y+len(spec.lines)*62+10), outline="#526673", fill="white", width=3)
    font_size = 27 if spec.draw_kind == "attached" else 35
    for i, line in enumerate(spec.lines):
        at = (x, y+i*62)
        if "▧" in line:
            visible = line.split("▧", 1)[0]
            g.text(at, visible, font=font(font_size), fill=INK)
            start = at[0] + round(g.textlength(visible, font=font(font_size)))
            g.rectangle((start+4, at[1]+9, start+128, at[1]+43), fill="#969fa0")
        else:
            g.text(at, line, font=font(font_size), fill=INK)
    for kind, x, y, size, color in spec.shapes:
        bounds = (x-size, y-size, x+size, y+size)
        if kind == "circle":
            g.ellipse(bounds, width=5, outline=color)
        elif kind == "dot":
            g.ellipse(bounds, fill=color)
        elif kind == "square":
            g.rectangle(bounds, outline=color, width=5)
        elif kind == "star":
            star(g, x, y, size, color)
        elif kind == "triangle":
            g.line(((x, y-size), (x-size, y+size), (x+size, y+size), (x, y-size)), fill=color, width=6)
    if spec.cut:
        g.line((*spec.cut[0], *spec.cut[1]), fill="#d0232b", width=4)
    image.save(target)


def cases():
    records = {}

    def pair(rule, one, two, description, *, left="pass", right="reject", app=("applicable", "applicable")):
        records[rule] = [(left, app[0], description, *one), (right, app[1], description, *two)]

    pair("R001", ({"scenario":{"has_outer_package":True}}, [sheet("型号：S-48")]),
         ({"scenario":{"has_outer_package":True}}, [sheet("型号：S-48", draw_kind="cropped")]), "主面四边与裁切")
    pair("R002", ({"required_faces":["front","back"]}, [sheet("标称重量：20 g"), sheet("储存须知", face="back")]),
         ({"required_faces":["front","back"]}, [sheet("标称重量：20 g")]), "检查面齐全与缺背面")
    pair("R003", ({"expected_page_count":2}, [cert("第 2 页"), cert("第 1 页")]),
         ({"expected_page_count":2}, [cert("第 1 页"), cert("第 3 页")]), "印刷页序独立于源页号")
    pair("R004", ({"scenario":{"uses_tag":True}}, [sheet("型号：S-48", draw_kind="attached")]),
         ({"scenario":{"uses_tag":True}}, [sheet("型号：S-48", role="tag_photos")]), "连接可见与单独附签")
    pair("R006", ({}, [sheet("序列号：MX-83")]), ({}, [sheet("序列号：MX-83", source="render")]), "同编号的实拍与渲染")
    pair("R007", ({"declared_model":"N-106"}, [sheet("型号：n 106")]),
         ({"declared_model":"N-106"}, [sheet("型号：N-186")]), "型号归一化与不同数字")
    pair("R008", ({"declared_component_models":["S-48","S-71"]}, [sheet("组件型号：S-48、S-71、S-48")]),
         ({"declared_component_models":["S-48","S-71"]}, [sheet("组件型号：S-48、S-71、S-73")]), "集合去重与额外成员")
    for old, seq in (("pass", "SN-6602"), ("reject", "SN-6601")):
        records.setdefault("R009", []).append((old, "applicable", "独售两件序列号不同与重复",
            {"declared_quantity":2,"scenario":{"independent_sale":True}},
            [sheet("序列号：SN-6601", role="product_photos", component_id="L"),
             sheet(f"序列号：{seq}", role="product_photos", component_id="R")]))
    pair("R011", ({"old_model":"JA-41","declared_model":"JB-76"}, [sheet("型号：JA-41"), cert("JA-41 → JB-76")]),
         ({"old_model":"JA-41","declared_model":"JB-76"}, [sheet("型号：JA-41"), cert("覆盖型号：JA-41、JB-76")]),
         "有向映射与仅列名称")
    pair("R012", ({"declared_model":"X0-1"}, [sheet("型号：X0-1")]),
         ({"declared_model":"X0-1"}, [sheet("型号：XO-I")]), "相似字母与数字仍区分")
    pair("R013", ({}, [sheet("材料编号：QLAB-002991")]), ({}, [sheet("材料编号：qlab-002991")]), "前导零与大小写")
    pair("R015", ({}, [sheet("件数：12件")]), ({}, [sheet("件数：12.5件")]), "正整数与小数")
    pair("R016", ({}, [sheet("支持地址：https://help.example.org/a")]),
         ({}, [sheet("支持地址：http://help.example.org/a")]), "协议前缀")
    pair("R017", ({}, [sheet("启用日：2031-10-06","截止日：2031-10-06")]),
         ({}, [sheet("启用日：2031-10-06","截止日：2031-10-05")]), "相等与倒序")
    pair("R018", ({"language_mode":"双语"}, [sheet("产品名称：小秋灯","Product Name: Reading Lamp")]),
         ({"language_mode":"双语"}, [sheet("产品名称：小秋灯","Series: Reading Lamp")]), "双语字段成对")
    pair("R019", ({}, [sheet("主型号：▧"), sheet("批次号：21", face="back")]),
         ({}, [sheet("批次号：21"), sheet("主型号：W-302", face="back")]), "字段位置与读值分离")
    pair("R020", ({}, [sheet("序列号：▧", role="product_photos")]),
         ({}, [sheet("序列号：GX-128")]), "本体与外包装位置")
    pair("R022", ({"package_longest_edge_mm":79}, [sheet("材料编号：QLAB-000083", draw_kind="attached")]),
         ({"package_longest_edge_mm":80}, [sheet("材料编号：QLAB-000083", draw_kind="attached")]), "79 和 80 毫米边界")
    pair("R023", ({}, [sheet("型号：RZ-83","材料编号：QLAB-000083", cut=((820,120),(820,360)))]),
         ({}, [sheet("型号：RZ-83","材料编号：QLAB-000083", cut=((250,120),(250,360)))]), "空白切线与文字切线")
    pair("R024", ({}, [sheet(shapes=(("dot",560,380,32,INK),))]),
         ({}, [sheet(shapes=(("dot",560,548,32,INK),))]), "展示面中线与下半区")
    pair("R025", ({"scenario":{"declared_mark_type":"圆标"}}, [sheet(shapes=(("circle",440,380,60,INK),))]),
         ({"scenario":{"declared_mark_type":"圆标"}}, [sheet(shapes=(("dot",440,380,60,INK),))]), "空心与实心")
    pair("R027", ({}, [sheet(shapes=(("circle",280,325,45,INK),("square",590,325,49,INK)))]),
         ({}, [sheet(shapes=(("circle",500,325,45,INK),("square",500,525,49,INK)))]), "水平坐标与同轴排列")
    pair("R028", ({"scenario":{"declared_color_version":"蓝版"}}, [sheet(shapes=(("dot",454,372,34,"#205dca"),))]),
         ({"scenario":{"declared_color_version":"蓝版"}}, [sheet(shapes=(("dot",454,372,34,"#f7c511"),))]), "蓝版圆点色相")
    stars = tuple(("star", 250+151*i, 388, 45, INK) for i in range(4))
    pair("R029", ({}, [sheet(shapes=stars[:3])]), ({}, [sheet(shapes=stars)]), "三个与四个实心星")
    pair("R030", ({}, [sheet("型号：VP-19", shapes=(("dot",438,514,40,INK),))]),
         ({}, [sheet("型号：VP-19", shapes=(("dot",438,514,13,INK),))]), "标志与字符高度比")
    pair("R031", ({}, [sheet("仅供练习","使用")]), ({}, [sheet("仅供练习","用")]), "跨行与缺少精确字符")
    pair("R032", ({}, [sheet("仅供室内使用")]), ({}, [sheet("仅供室内使用","适合室外长期放置")]), "双文案相互冲突")
    pair("R033", ({}, [sheet("1 连接底座","2 固定主体","3 检查连接")]),
         ({}, [sheet("1 连接底座","3 检查连接","2 固定主体")]), "动作顺序")
    pair("R034", ({"scenario":{"can_disassemble_in_storage":True}}, [sheet("使用时不可拆卸","收纳时可拆卸")]),
         ({"scenario":{"can_disassemble_in_storage":True}}, [sheet("使用时可拆卸","收纳时不可拆卸")]), "例外条件与互换")
    pair("R036", ({}, [sheet("请勿倒置")]), ({}, [sheet("请倒置")]), "否定词决定含义")
    pair("R037", ({"declared_capacity_ml":1250}, [sheet("容量：1.25 L")]),
         ({"declared_capacity_ml":1250}, [sheet("容量：1249 mL")]), "精确容量换算")
    pair("R038", ({}, [sheet("净重：0.2 kg","总重：200 g")]),
         ({}, [sheet("净重：0.2 kg","总重：199 g")]), "换算后相等与净重超出")
    pair("R039", ({"declared_height_cm":15}, [sheet("可调高度：100 mm - 150 mm")]),
         ({"declared_height_cm":15}, [sheet("可调高度：100 mm - 149 mm")]), "高度区间上端")
    pair("R040", ({}, [sheet("填充物甲：10%","填充物乙：33.3%","填充物丙：56.7%")]),
         ({}, [sheet("填充物甲：10%","填充物乙：33.3%","填充物丙：56.6%")]), "百分比精确求和")
    use = {"declared_use":"生产后 30 天内用于练习"}
    pair("R042", (use | {"_day":"2031-05-01"}, [sheet("生产日：2031-04-01")]),
         (use | {"_day":"2031-05-02"}, [sheet("生产日：2031-04-01")]), "第 30 和第 31 个自然日")
    pair("R043", ({}, [cert("第 1 页","材料编号：QLAB-293014")]),
         ({}, [cert("第 1 页","档案参考：QLAB-293014"), cert("第 2 页","材料编号：QLAB-293014")]), "证明首页专属字段")
    pair("R044", ({"_day":"2031-05-01"}, [cert("有效起始日：2031-03-01","有效截止日：2031-05-01")]),
         ({"_day":"2031-05-02"}, [cert("有效起始日：2031-03-01","有效截止日：2031-05-01")]), "截止日闭区间")
    pair("R045", ({"declared_model":"KZ-901"}, [cert("覆盖型号：KZ-901、KZ-123")]),
         ({"declared_model":"KZ-901"}, [cert("覆盖型号：KZ-*")]), "完整型号与通配符")
    pair("R046", ({}, [cert("材料编号：QLAB-207185")]), ({}, [cert("材料编号：QLAB-207185","作废")]), "明确作废标记")
    pair("R047", ({"required_document_version":"V4.2"}, [cert("版本：V4.2")]),
         ({"required_document_version":"V4.2"}, [cert("版本：V4.3")]), "新旧版本不能替代")
    pair("R049", ({"declared_material_number":"QLAB-308046"}, [sheet("材料编号：QLAB-308046"), cert("材料编号：QLAB-308046")]),
         ({"declared_material_number":"QLAB-308045"}, [sheet("材料编号：QLAB-308046"), cert("材料编号：QLAB-308046")]),
         "证明、包装和申报三方")
    pair("R051", ({}, [sheet("批次号：000865"), cert("批次区间：800–865")]),
         ({}, [sheet("批次号：000866"), cert("批次区间：800–865")]), "前导零和闭区间")
    pair("R052", ({"declared_model":"RC-52"}, [sheet("规格：蓝色小号"), cert("RC-52 → 蓝色小号","RC-73 → 白色大号")]),
         ({"declared_model":"RC-52"}, [sheet("规格：白色大号"), cert("RC-52 → 蓝色小号","RC-73 → 白色大号")]),
         "只使用同型号规格")
    pair("R053", ({}, [sheet("主型号：KM-62","材料编号：QLAB-512066"), cert("主型号：KM-62","材料编号：QLAB-512066")]),
         ({}, [sheet("主型号：KM-62","材料编号：QLAB-512066"), cert("主型号：KM-63","材料编号：QLAB-512066")]),
         "不可只比对材料编号")
    pair("R054", ({}, [cert("材料编号：QLAB-512066","联系方：南岸工坊"), cert("材料编号：QLAB-512067","联系方：北岸工坊")]),
         ({}, [cert("材料编号：QLAB-512066","联系方：南岸工坊"), cert("材料编号：QLAB-512066","联系方：北岸工坊")]),
         "仅同号且联系人不同触发冲突", right="ambiguous")
    charge = {"category":"桌面灯","power_mode":"可充电"}
    pair("R055", (charge, [sheet("充电前阅读说明")]), (charge, [sheet("请阅读说明")]), "充电提示完整性")
    pair("R056", ({"declared_quantity":1}, [sheet("型号：TL-6")]),
         ({"declared_quantity":2}, [sheet("型号：TL-6")]), "单件不适用与多件缺字段",
         app=("not_applicable","applicable"))
    pair("R057", ({}, [sheet("材料编号：QLAB-518292", draw_kind="attached")]),
         ({}, [sheet("型号：KS-28"), sheet("材料编号：QLAB-518292", role="tag_photos")]), "完整附签与缺连接")
    pair("R058", ({"production_date":"2025-12-31"}, [sheet("型号：OLD-81")]),
         ({"production_date":"2026-01-01"}, [sheet("型号：OLD-81")]), "日期切换含等号")
    pair("R059", ({"scenario":{"is_practice_box":True},"declared_color_name":"黄色"}, [sheet(shapes=(("circle",444,370,50,INK),))]),
         ({"scenario":{"is_practice_box":True},"declared_color_name":"蓝色"}, [sheet(shapes=(("circle",444,370,50,INK),))]),
         "蓝盒同级矛盾", right="ambiguous")
    return records


def feedback_cases():
    meta = {"declared_components": [{"component_id":"G7","model":"PX-48"}, {"component_id":"H8","model":"PX-93"}]}
    header = ("G7", "H8"), ("PX-48", "PX-93")
    matrix = lambda grid: cert(draw_kind="matrix", shapes=(*header, grid))
    repair = {"R050": [("ambiguous", "applicable", "遮挡贴覆盖了唯一目标单元格的边线", meta,
                         [matrix((("dot","blank"), ("blank","hatch")))])],
              "R060":[("ambiguous","applicable","只有附签出现型号，未定义较小",
                       {"scenario":{"is_practice_box":True},"package_longest_edge_mm":35},
                       [sheet("型号：VJ-72", draw_kind="attached")])]}
    protected = {"R050": [
        ("pass", "applicable", "两行配对均可读", meta, [matrix((("dot","blank"), ("blank","dot")))]),
        ("reject", "applicable", "已知错配与未知并存", meta, [matrix((("blank","dot"), ("blank","hatch")))]),
    ], "R059":[("pass","applicable","非蓝色盒有正面空心圆",
                 {"scenario":{"is_practice_box":True},"declared_color_name":"黄色"},
                 [sheet(shapes=(("circle",443,383,56,INK),))])]}
    return repair, protected


def base_cases():
    base = {"category":"桌面灯", "market":"Q", "power_mode":"可充电", "declared_model":"BR-531"}
    proof = cert("材料编号：QLAB-245612", "覆盖型号：BR-531", "有效起始日：2031-01-01", "有效截止日：2031-05-01")
    tag = sheet("型号：BR-531", "材料编号：QLAB-245612", draw_kind="attached")
    records = []
    for version, limit, edges in (("3.0", 100, (79, 90, 99, 100)), ("3.1", 80, (79, 80, 90, 100))):
        for size in edges:
            records.append(("pass" if size < limit else "reject", "applicable", "固定附签与版本阈值",
                            base | {"_version":version, "package_longest_edge_mm":size}, [tag, proof]))
    records.extend([
        ("ambiguous", "applicable", "目标型号被遮挡",
         base | {"package_longest_edge_mm":180}, [sheet("型号：▧", "材料编号：QLAB-245612"), proof]),
        ("reject", "applicable", "相似字符不能代替数字",
         base | {"package_longest_edge_mm":180}, [sheet("型号：BR-53I", "材料编号：QLAB-245612"), proof]),
        ("ambiguous", "applicable", "同号证明有效期冲突优先",
         base | {"package_longest_edge_mm":180}, [sheet("型号：BR-531", "材料编号：QLAB-245612"), proof,
          cert("材料编号：QLAB-245612", "覆盖型号：BR-531", "有效起始日：2031-01-01", "有效截止日：2031-04-01")]),
        ("pass", "applicable", "作废证明不参与同号冲突",
         base | {"package_longest_edge_mm":180}, [sheet("型号：BR-531", "材料编号：QLAB-245612"), proof,
          cert("材料编号：QLAB-245612", "覆盖型号：BR-531", "有效起始日：2031-01-01", "有效截止日：2031-04-01", "作废")]),
    ])
    return {"B001": records}


def generate(root, records, font_path):
    inputs_dir = root / "inputs"
    refs_dir = root / "references"
    audit, refs, contrasts = [], [], []

    def font(size):
        return ImageFont.truetype(font_path, size)

    for rule, pair in records.items():
        group = []
        for index, (label, applicability, reason, meta, sheets) in enumerate(pair):
            uid, sid = ("u" + asset_id(f"{root.name}:{rule}:{index}:unit"),
                        "s" + asset_id(f"{root.name}:{rule}:{index}:sample"))
            materials, context, cuts = [], {}, []
            for offset, spec in enumerate(sheets):
                mid = "m" + asset_id(f"{sid}:{offset}:material")
                relative = f"assets/{sid}/f{asset_id(f'{sid}:{offset}:image')}.png"
                output = inputs_dir / relative
                output.parent.mkdir(parents=True, exist_ok=True)
                render(output, spec, int(rule[1:]) + offset + index * 3, font)
                materials.append({"material_id": mid, "role": spec.role, "relative_path": relative,
                                  "page_index": 1, "media_type": "image/png"})
                context[mid] = spec.context
                if spec.cut:
                    cuts.append({"material_id": mid, "points": [[x/WIDTH,y/HEIGHT] for x,y in spec.cut]})
            declaration = {k: v for k, v in meta.items() if not k.startswith("_")} | {"material_context":context}
            if cuts:
                declaration["opening_cut_lines"] = cuts
            common = {"audit_unit_id":uid,"sample_id":sid,"rule_id":rule,
                      "rule_version":meta.get("_version","3.0")}
            audit.append(common | {"review_date":meta.get("_day","2031-05-01"),
                                   "metadata":declaration,"materials":materials})
            refs.append(common | {"label":label,"applicability":applicability,"reason":reason,
                                  "split":"team_synthetic"})
            group.append(uid)
        if len(group) >= 2:
            contrasts.append({"group_id":f"synthetic-{rule}","rule_id":rule,"members":group})
    jsonl(inputs_dir / "tasks.jsonl", audit)
    jsonl(refs_dir / "gold.jsonl", refs)
    write(refs_dir / "contrasts.json", contrasts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--font", default=os.environ.get("O2_FONT", "C:/Windows/Fonts/msyh.ttc"))
    args = parser.parse_args()
    generate(args.out / "advanced50", cases(), args.font)
    generate(args.out / "base-edges", base_cases(), args.font)
    for name, records in zip(("repair", "protected"), feedback_cases()):
        generate(args.out / name, records, args.font)


if __name__ == "__main__":
    main()
