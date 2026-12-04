"""把生成的壳体渲染成一张预览图（VTK 离屏渲染，不需要显卡窗口）。

用法：
    python render_preview.py                 # 默认 A 案例，输出 out/case_preview.png
    python render_preview.py B               # 换案例
    python render_preview.py D --fix         # 案例 D 自动开让位槽，输出 *_fixed.png

注意：VTK 的默认相机朝 -Z 看、屏幕上方是 +Y。这里显式把屏幕上方设成 +Z，
所以画出来是「壳子平放在桌上、开口朝上」的正常视角，而不是从底下看。
"""

import sys

import vtk

from casefit import CaseParams, Overhang
from casefit.casegen import build_case, pcb_envelope, pcb_plate
from casefit.checks import export_case

CASES = {
    "A": dict(pcb_l=60, pcb_w=40, heights=[12.0]),
    "B": dict(pcb_l=40, pcb_w=30, wall=1.5, standoff_h=3.0, heights=[8.0]),
    "C": dict(pcb_l=100, pcb_w=60, heights=[25.0, 12.0, 5.0]),
    # 案例 D 故意是「会撞」的配置：USB-C 座探出板框 3mm，而单边间隙只有 0.4mm。
    # 渲染出来能直接看到橙色包络扎进蓝色侧壁里，比任何文字解释都直观。
    "D": dict(
        pcb_l=60,
        pcb_w=40,
        heights=[10.0],
        overhangs=[Overhang(side="+x", depth=3.0, width=9.0, height=3.4)],
    ),
    # 案例 E 跟 D 相反：USB-C 座**贴齐板边**（depth=0），不产生任何干涉，
    # 但侧壁是实心的 —— 不开窗，接口就被这层塑料封死了。
    # 用 --open 渲染，能看见侧壁正中多出一个矩形窗口。
    "E": dict(
        pcb_l=60,
        pcb_w=40,
        heights=[10.0],
        overhangs=[Overhang(side="+x", depth=0.0, width=9.0, height=3.4)],
    ),
}


def setup_axonometric(renderer, elevation_deg=30.0, azimuth_deg=45.0, margin=1.25):
    """把相机摆成一个确定的等轴测视角。

    为什么不直接 ResetCamera：透视投影会把 64.8x64.8 的方壳画成梯形，
    看图的人第一反应是「尺寸算错了」。这里用平行投影 + 显式角度 +
    显式 parallel scale，三样都写死，任何机器出图都一样。
    """
    import math

    bounds = renderer.ComputeVisiblePropBounds()
    xmin, xmax, ymin, ymax, zmin, zmax = bounds
    cx, cy, cz = (xmin + xmax) / 2, (ymin + ymax) / 2, (zmin + zmax) / 2
    extent = max(xmax - xmin, ymax - ymin, zmax - zmin)

    el = math.radians(elevation_deg)
    az = math.radians(azimuth_deg)
    distance = extent * 4.0

    cam = renderer.GetActiveCamera()
    cam.SetViewUp(0, 0, 1)
    cam.ParallelProjectionOn()
    cam.SetFocalPoint(cx, cy, cz)
    cam.SetPosition(
        cx + distance * math.cos(el) * math.sin(az),
        cy - distance * math.cos(el) * math.cos(az),
        cz + distance * math.sin(el),
    )
    cam.SetParallelScale(extent * margin / 2)
    cam.OrthogonalizeViewUp()
    cam.SetClippingRange(distance * 0.01, distance * 3)
    return cam


def add_shape(renderer, shape, color, opacity=1.0):
    """把一个 CadQuery 形状（已转 STL）加进渲染器。"""
    import tempfile, os

    tmp = os.path.join(tempfile.gettempdir(), f"_preview_{color[0]:.2f}.stl")
    from cadquery import exporters

    exporters.export(shape, tmp, tolerance=0.15)

    reader = vtk.vtkSTLReader()
    reader.SetFileName(tmp)
    reader.Update()

    mapper = vtk.vtkPolyDataMapper()
    mapper.SetInputConnection(reader.GetOutputPort())
    mapper.ScalarVisibilityOff()

    actor = vtk.vtkActor()
    actor.SetMapper(mapper)

    prop = actor.GetProperty()
    prop.SetColor(*color)
    prop.SetOpacity(opacity)
    prop.SetSpecular(0.35)
    prop.SetSpecularPower(28)
    prop.SetAmbient(0.20)
    prop.SetDiffuse(0.80)

    renderer.AddActor(actor)
    return actor


def cut_half(params, out_path, size=(1200, 900), auto_fix=False, apertures=False,
             show_board=False):
    """剖视图：沿 y=0 切掉前半，露出支撑柱和 PCB 的落位关系。"""
    import cadquery as cq

    case = build_case(params, auto_fix=auto_fix, apertures=apertures)
    board = pcb_envelope(params)
    plate = pcb_plate(params)

    # 保留 y >= 0 的那一半（切面朝 -Y，正好对着相机）
    half = (
        cq.Workplane("XY")
        .box(params.outer_l * 2, params.outer_w, params.body_h * 2)
        .translate((0, params.outer_w / 2, params.body_h / 2))
    )

    case_half = case.intersect(half)
    board_half = board.intersect(half)
    plate_half = plate.intersect(half)

    ren = vtk.vtkRenderer()
    ren.SetBackground(1.0, 1.0, 1.0)

    add_shape(ren, case_half, (0.42, 0.66, 0.88), 1.0)
    if show_board:
        add_shape(ren, board_half, (0.92, 0.52, 0.18), 0.18)   # 器件包络：淡橙
        add_shape(ren, plate_half, (0.20, 0.62, 0.34), 0.85)   # 板子本体：绿
    else:
        add_shape(ren, board_half, (0.92, 0.52, 0.18), 1.0)    # PCB 包络：橙色实心

    win = vtk.vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.AddRenderer(ren)
    win.SetSize(*size)
    win.SetMultiSamples(8)

    setup_axonometric(ren, elevation_deg=32.0, azimuth_deg=42.0)
    win.Render()

    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(win)
    w2i.SetScale(2)
    w2i.ReadFrontBufferOff()
    w2i.Update()

    writer = vtk.vtkPNGWriter()
    writer.SetFileName(out_path)
    writer.SetInputConnection(w2i.GetOutputPort())
    writer.Write()
    return out_path


def render(params, out_path, size=(1200, 900), show_board=False, auto_fix=False, apertures=False):
    case = build_case(params, auto_fix=auto_fix, apertures=apertures)
    board = pcb_envelope(params)

    ren = vtk.vtkRenderer()
    ren.SetBackground(1.0, 1.0, 1.0)
    ren.SetUseHiddenLineRemoval(True)

    add_shape(ren, case, (0.42, 0.66, 0.88), 1.0)      # 壳体：蓝色
    if show_board:
        # 板子本体画成 1.6mm 薄片：能看见它落在四根柱子上。
        # 器件包络给一点点透明度垫在后面，表示「这块高度被器件占了」。
        add_shape(ren, pcb_envelope(params), (0.92, 0.52, 0.18), 0.10)
        add_shape(ren, pcb_plate(params), (0.20, 0.62, 0.34), 0.90)

    win = vtk.vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.AddRenderer(ren)
    win.SetSize(*size)
    win.SetMultiSamples(8)

    # 显式相机：等轴测、Z 轴朝上
    setup_axonometric(ren)
    win.Render()

    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(win)
    w2i.SetScale(2)
    w2i.ReadFrontBufferOff()
    w2i.Update()

    writer = vtk.vtkPNGWriter()
    writer.SetFileName(out_path)
    writer.SetInputConnection(w2i.GetOutputPort())
    writer.Write()
    return out_path


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    key = (args[0] if args else "A").upper()
    if key not in CASES:
        raise SystemExit(f"未知案例 {key}，可选：{', '.join(CASES)}")

    # --fix：给探出板框的器件自动开让位槽，用来对比「修之前 / 修之后」
    auto_fix = "--fix" in sys.argv
    # --open：给贴边的接口开插接窗口（不开的话侧壁把接口封死）
    apertures = "--open" in sys.argv
    # --board：把真实板子（1.6mm 薄片）画进去，看它是不是真落在四根柱子上
    show_board = "--board" in sys.argv

    params = CaseParams(**CASES[key])
    suffix = "_fixed" if auto_fix else ("_open" if apertures else "")
    if show_board:
        suffix += "_board"
    out = f"out/case_preview{suffix}.png"
    out_cut = f"out/case_cutaway{suffix}.png"

    case = build_case(params, auto_fix=auto_fix, apertures=apertures)
    export_case(case, "out/case")                 # 一并刷新 STEP/STL
    render(params, out, show_board=show_board, auto_fix=auto_fix, apertures=apertures)
    cut_half(params, out_cut, show_board=show_board, auto_fix=auto_fix, apertures=apertures)

    print(f"预览图 → {out}")
    print(f"剖视图 → {out_cut}")
    print(f"案例 {key}: 板 {params.pcb_l}x{params.pcb_w} -> "
          f"外壳 {params.outer_l}x{params.outer_w}x{params.body_h} mm"
          f"{'（已自动开让位槽）' if auto_fix else ''}"
          f"{'（已开插接窗口）' if apertures else ''}"
          f"{'（已画出板子）' if show_board else ''}")


if __name__ == "__main__":
    main()