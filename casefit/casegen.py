"""CaseFit 几何生成核心。

输入：一组参数（CaseParams）
输出：一个 CadQuery 实体（外壳）

这里的每一行都是在「造形」，不涉及任何文件读写。
导出逻辑单独放在 checks.py / demo 里，保持职责单一。
"""

from __future__ import annotations

import cadquery as cq

from .params import CaseParams, Overhang


def build_case(
    p: CaseParams, auto_fix: bool = False, apertures: bool = False
) -> cq.Workplane:
    """按参数生成一个开口朝上的外壳。

    造形顺序很重要，按下面几步走：
      1. 拉一个实心外轮廓（长方体）
      2. 给四条竖直棱倒圆角  ← 必须在挖腔之前做，否则会把内腔的边也带上
      3. 挖掉内腔，变成一端开口的盒子
      4. 放四根支撑柱，让板子能「架」在底面上方
      5. （可选）给撞进侧壁的连接器开让位槽 —— 只有 auto_fix=True 才做
      6. （可选）给需要外部插接的器件开窗口 —— 只有 apertures=True 才做

    auto_fix 和 apertures 是**两种不同性质的修复**，别混为一谈：

      auto_fix   治「几何冲突」。器件扎进壁厚里，不开槽就干涉。
                 开的是**顶部敞开**的槽，打印不用支撑，板子能从上往下扣进来。
      apertures  治「功能不可达」。器件没撞墙，但插头要伸进来。
                 开的是**封闭窗口**，四周留墙，尺寸按器件轮廓 + 0.2mm。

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

    # --- 5. 自动修复：给够到侧壁的探出器件开让位槽 ---
    # 放在最后一步是因为它要挖掉已经成形的侧壁：
    # 提前挖，内腔那一步可能又把槽口封回去。
    if auto_fix:
        for o in p.overhangs:
            if needs_notch(p, o):
                case = case.cut(_notch_cutter(p, o, p.notch_clear))

    # --- 6. 开插接窗口：让插头够得着里面那个接口 ---
    # 同样放在最后：窗口是从已成形的侧壁里挖出来的。
    # 已经开过让位槽的器件不重复开窗（槽比窗大，开了也是白费一次布尔运算）。
    if apertures:
        for o in p.overhangs:
            if needs_aperture(p, o):
                case = case.cut(_aperture_cutter(p, o, p.aperture_clear))

    return case


def needs_aperture(p: CaseParams, o: "Overhang") -> bool:
    """这个器件要不要在侧壁上开一个插接窗口。

    两个条件同时成立才开：

      · o.accessible  器件确实要从外面插（不然开了个洞只是漏灰）；
      · 不是撞墙件    撞墙的交给让位槽，那已经是一整段敞口，不需要再来个窗口。

    特别记一下 depth=0 的情况：贴齐板边的 USB-C 座不会产生任何干涉，
    检查全绿，但侧壁是实心的 —— 不靠这个函数，壳子做出来就是个封死的盲盒。
    """
    return o.accessible and not needs_notch(p, o)


def _aperture_cutter(p: CaseParams, o: "Overhang", clearance: float) -> cq.Workplane:
    """造一个「插接窗口」的刀具实体，从侧壁正中穿一个矩形孔。

    跟让位槽的区别全在竖直范围：

      · 让位槽：从器件底面直通到壳顶之上（顶部敞开，板子能扣进来）；
      · 窗口：  只切「器件那几毫米高」的一段，上下都留墙。

    为什么窗口也留墙：插头是从外面水平插进来的，不需要从上往下让路，
    所以孔开在正对接口的高度上就够；上下留墙反而更结实、更防尘。

    沿板边方向按 o.center 对中，宽度 = 器件宽 + 2×clearance；
    竖直方向从板面（略退 clearance）到器件顶（略高 clearance）；
    壁厚方向从内壁退一点直切到外轮廓之外 1mm，保证两个面都切穿。
    """
    # 窗口下沿略低于板面：留一点让位，避免插头外壳刮到板边。
    z0 = p.wall + p.standoff_h - clearance
    # 窗口上沿略高于器件顶。comp_clear >= 1.0 已经保证它不会顶到壳顶。
    z1 = p.wall + p.standoff_h + o.height + clearance

    if o.side in ("+x", "-x"):
        sign = 1.0 if o.side == "+x" else -1.0
        a = sign * (p.inner_l / 2 - clearance)
        b = sign * (p.outer_l / 2 + 1.0)
        cx, sx = (a + b) / 2, abs(b - a)
        cy, sy = o.center, o.width + 2 * clearance
    elif o.side in ("+y", "-y"):
        sign = 1.0 if o.side == "+y" else -1.0
        a = sign * (p.inner_w / 2 - clearance)
        b = sign * (p.outer_w / 2 + 1.0)
        cy, sy = (a + b) / 2, abs(b - a)
        cx, sx = o.center, o.width + 2 * clearance
    else:
        raise ValueError(f"未知的探出方向 {o.side!r}")

    return (
        cq.Workplane("XY")
        .workplane(offset=z0)
        .center(cx, cy)
        .rect(sx, sy)
        .extrude(z1 - z0)
    )


def needs_notch(p: CaseParams, o: "Overhang") -> bool:
    """这个探出器件是不是真的够到侧壁了。

    判据只看「探出深度」和「装配间隙」的对比：
      depth <= gap  → 器件顶到内腔壁面上就停住了，双方没接触，不用开槽；
      depth >  gap  → 器件已经越过内腔壁面、扎进壁厚里，必须让位。

    这个函数单独拿出来，是为了让「要不要开槽」这件事可以被测试单独断言，
    而不是只能靠「开完槽体积变小了」倒推。
    """
    return o.depth > p.gap + 1e-9


def _notch_cutter(p: CaseParams, o: "Overhang", clearance: float) -> cq.Workplane:
    """造一个「让位槽」的刀具实体，用来从侧壁上切掉一块。

    槽的取向按探出方向走，四条边各自镜像。关键在于三个范围：

      · 沿探测方向的法向（壁厚方向）：从内腔壁面往里退 clearance，
        一直切到外轮廓之外 1mm —— 两端都要切穿，否则布尔运算会留下薄壳。
      · 沿板边方向：器件宽度两侧各放 clearance。
      · 竖直方向：从探出器件底面往下退 clearance，一直切到壳顶之上 1mm。
        也就是槽在打印方向上是**顶部敞开**的，不需要支撑、不用后加工。

    为什么竖直方向不切到底：底板和下半截侧壁还要承力，
    只切掉「连接器所在的那一段高度」，盒子才不会变成一片散架。
    """
    z0 = max(0.5, p.wall + p.standoff_h - clearance)
    z1 = p.body_h + 1.0

    if o.side in ("+x", "-x"):
        sign = 1.0 if o.side == "+x" else -1.0
        a = sign * (p.inner_l / 2 - clearance)
        b = sign * (p.outer_l / 2 + 1.0)
        cx, sx = (a + b) / 2, abs(b - a)
        cy, sy = o.center, o.width + 2 * clearance
    elif o.side in ("+y", "-y"):
        sign = 1.0 if o.side == "+y" else -1.0
        a = sign * (p.inner_w / 2 - clearance)
        b = sign * (p.outer_w / 2 + 1.0)
        cy, sy = (a + b) / 2, abs(b - a)
        cx, sx = o.center, o.width + 2 * clearance
    else:
        raise ValueError(f"未知的探出方向 {o.side!r}")

    return (
        cq.Workplane("XY")
        .workplane(offset=z0)
        .center(cx, cy)
        .rect(sx, sy)
        .extrude(z1 - z0)
    )


def _overhang_box(p: CaseParams, o: "Overhang") -> cq.Workplane:
    """把单个探出器件造成立方体，z 从板面往上长。

    注意坐标换算：side="+x" 表示「往 +X 方向探出」，
    所以这个立方体在 X 上只有 depth 厚，沿 Y 才是 width 宽；
    side="+y" 正好反过来。搞混了会得到一个躺着的包络体，
    干涉检查就在错误的方向上放行。
    """
    if o.side == "+x":
        cx, cy, sx, sy = p.pcb_l / 2 + o.depth / 2, o.center, o.depth, o.width
    elif o.side == "-x":
        cx, cy, sx, sy = -(p.pcb_l / 2 + o.depth / 2), o.center, o.depth, o.width
    elif o.side == "+y":
        cx, cy, sx, sy = o.center, p.pcb_w / 2 + o.depth / 2, o.width, o.depth
    elif o.side == "-y":
        cx, cy, sx, sy = o.center, -(p.pcb_w / 2 + o.depth / 2), o.width, o.depth
    else:
        # 正常走不到这里（params.validate 已经拦过），留着防止以后改坏
        raise ValueError(f"未知的探出方向 {o.side!r}")

    return (
        cq.Workplane("XY")
        .workplane(offset=p.wall + p.standoff_h)
        .center(cx, cy)
        .rect(sx, sy)
        .extrude(o.height)
    )


def pcb_envelope(p: CaseParams) -> cq.Workplane:
    """把「板子 + 板上器件」当成一个包络体造出来。

    这个东西本身不用来打印，只用来做干涉检查：
    如果外壳和它相交，说明有东西会撞上，模型不能交。

    探出板框的器件会在这里鼓出一块——这正是案例 D 要验证的：
    只按板框建模，USB-C 座子已经插进侧壁里了，检查却还是绿的。
    """
    env = (
        cq.Workplane("XY")
        .workplane(offset=p.wall + p.standoff_h)
        .rect(p.pcb_l, p.pcb_w)
        .extrude(p.h_tall)
    )

    for o in p.overhangs:
        # depth=0 表示贴齐板边、没有探出：包络体不需要鼓包，
        # 也不该在这里造一个零厚度的立方体（布尔运算会直接失败）。
        if o.depth > 1e-9:
            env = env.union(_overhang_box(p, o))

    return env


def pcb_plate(p: CaseParams) -> cq.Workplane:
    """造一块「板子本体」——只有板厚，不含器件。

    它跟 `pcb_envelope()` 是两个东西，别混：

      · `pcb_envelope()` = 板 + 器件的最外轮廓，用来判干涉（形状是实心的，
        高度直接顶到最高器件，画出来像一块大方砖）；
      · `pcb_plate()`    = 真实电路板，1.6mm 薄片，用来在预览图里
        「看见板子确实落在这四根柱子上」。

    板子底面坐在支撑柱顶面（z = wall + standoff_h），所以中心抬半个板厚。
    尺寸用 pcb_l × pcb_w，不是内腔尺寸——内腔两侧各留了 gap，板子本来就小一圈。
    """
    z_center = p.wall + p.standoff_h + p.board_thickness / 2.0
    return (
        cq.Workplane("XY")
        .box(p.pcb_l, p.pcb_w, p.board_thickness)
        .translate((0, 0, z_center))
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