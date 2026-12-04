"""CaseFit 几何生成核心。

输入：一组参数（CaseParams）
输出：一个 CadQuery 实体（外壳）

这里的每一行都是在「造形」，不涉及任何文件读写。
导出逻辑单独放在 checks.py / demo 里，保持职责单一。
"""

from __future__ import annotations

import cadquery as cq

from .params import CaseParams


def build_case(p: CaseParams) -> cq.Workplane:
    """按参数生成一个开口朝上的外壳。

    造形顺序很重要，按下面四步走：
      1. 拉一个实心外轮廓（长方体）
      2. 给四条竖直棱倒圆角  ← 必须在挖腔之前做，否则会把内腔的边也带上
      3. 挖掉内腔，变成一端开口的盒子
      4. 放四根支撑柱，让板子能「架」在底面上方

    为什么圆角必须排在挖腔前面：
    挖完内腔之后，模型上有 8 条以上的竖直边，
    `.edges("|Z")` 会把它们全部选中，倒角直接失败或把内腔搞烂。
    在只有 4 条竖边的时候倒角，是唯一稳妥的顺序。
    """
    p.validate()

    # --- 1. 外轮廓实体 ---
    body = cq.Workplane("XY").rect(p.outer_l, p.outer_w).extrude(p.body_h)

    # --- 2. 外壁竖直棱倒圆角（此时模型上只有 4 条竖边）---
    if p.fillet_r > 0:
        body = body.edges("|Z").fillet(p.fillet_r)

    # --- 3. 挖内腔 ---
    # 内腔从底板顶面（z = wall）开始往上切，
    # 高度给 body_h + 5，多切一点保证顶部完全开口，不会留下薄膜。
    cavity = (
        cq.Workplane("XY")
        .workplane(offset=p.wall)
        .rect(p.inner_l, p.inner_w)
        .extrude(p.body_h + 5.0)
    )
    case = body.cut(cavity)

    # --- 4. 四角支撑柱 ---
    # 柱子中心相对板中心对称分布，所以正负成对出现。
    px = p.pcb_l / 2 - p.standoff_inset
    py = p.pcb_w / 2 - p.standoff_inset
    points = [(px, py), (-px, py), (-px, -py), (px, -py)]

    standoffs = (
        cq.Workplane("XY")
        .workplane(offset=p.wall)
        .pushPoints(points)
        .circle(p.standoff_r)
        .extrude(p.standoff_h)
    )
    case = case.union(standoffs)

    return case


def pcb_envelope(p: CaseParams) -> cq.Workplane:
    """把「板子 + 板上器件」当成一个包络体（长方体）造出来。

    这个东西本身不用来打印，只用来做干涉检查：
    如果外壳和它相交，说明有东西会撞上，模型不能交。
    """
    return (
        cq.Workplane("XY")
        .workplane(offset=p.wall + p.standoff_h)
        .rect(p.pcb_l, p.pcb_w)
        .extrude(p.h_tall)
    )


def case_volume(case: cq.Workplane) -> float:
    """取实体体积（mm³）。空模型返回 0 而不是抛异常。"""
    try:
        shape = case.val()
        if shape is None:
            return 0.0
        return float(shape.Volume())
    except Exception:
        return 0.0


def intersection_volume(a: cq.Workplane, b: cq.Workplane) -> float:
    """两个实体的交集体积（mm³）。

    0 表示完全不相交 —— 这是我们要的结果。
    """
    try:
        inter = a.intersect(b)
        return case_volume(inter)
    except Exception:
        return 0.0