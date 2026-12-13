"""外壳与板卡的 VTK 离屏预览渲染。

使用 CadQuery 自带的 VTK 离屏模式生成等轴测图和剖视图，不需要显卡窗口。
所有临时 STL 均写入独立临时目录并在渲染完成后自动清理。
"""

from __future__ import annotations

import math
import tempfile
from pathlib import Path
from typing import Tuple, Union

import cadquery as cq
import vtk

from .casegen import build_case, build_lid, pcb_envelope, pcb_plate
from .params import CaseParams

PathLike = Union[str, Path]


def setup_axonometric(
    renderer: vtk.vtkRenderer,
    elevation_deg: float = 30.0,
    azimuth_deg: float = 45.0,
    margin: float = 1.25,
) -> vtk.vtkCamera:
    """把相机摆成确定的平行投影等轴测视角，保证任何机器出图一致。"""
    bounds = renderer.ComputeVisiblePropBounds()
    xmin, xmax, ymin, ymax, zmin, zmax = bounds
    cx, cy, cz = (xmin + xmax) / 2, (ymin + ymax) / 2, (zmin + zmax) / 2
    extent = max(xmax - xmin, ymax - ymin, zmax - zmin, 1e-3)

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


def _add_shape(
    renderer: vtk.vtkRenderer,
    shape: cq.Workplane,
    color: Tuple[float, float, float],
    tmp_path: Path,
    opacity: float = 1.0,
) -> vtk.vtkActor:
    """把一个 CadQuery 形状导出到指定临时 STL 后加入渲染器。"""
    cq.exporters.export(shape, str(tmp_path), tolerance=0.15)

    reader = vtk.vtkSTLReader()
    reader.SetFileName(str(tmp_path))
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


def _write_png(renderer: vtk.vtkRenderer, out_path: Path, size: Tuple[int, int]) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)

    win = vtk.vtkRenderWindow()
    win.SetOffScreenRendering(1)
    win.AddRenderer(renderer)
    win.SetSize(*size)
    # 依赖下方 w2i.SetScale(2) 做 2x 超采样抗锯齿；关闭硬件 MSAA 以兼容无头软件渲染器（Mesa/Xvfb）
    win.SetMultiSamples(0)
    win.Render()

    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(win)
    w2i.SetScale(2)
    w2i.ReadFrontBufferOff()
    w2i.Update()

    writer = vtk.vtkPNGWriter()
    writer.SetFileName(str(out_path))
    writer.SetInputConnection(w2i.GetOutputPort())
    writer.Write()
    return out_path


def render_preview(
    params: CaseParams,
    out_path: PathLike,
    size: Tuple[int, int] = (1200, 900),
    show_board: bool = False,
    auto_fix: bool = False,
    apertures: bool = False,
    with_lid: bool = False,
) -> Path:
    """渲染壳体等轴测预览图（可选叠加板厚薄片与配套上盖）。"""
    dest = Path(out_path)
    case = build_case(params, auto_fix=auto_fix, apertures=apertures)

    ren = vtk.vtkRenderer()
    ren.SetBackground(1.0, 1.0, 1.0)
    ren.SetUseHiddenLineRemoval(True)

    with tempfile.TemporaryDirectory(prefix="casefit_render_") as tmpdir:
        tmp = Path(tmpdir)
        _add_shape(ren, case, (0.42, 0.66, 0.88), tmp / "case.stl", opacity=1.0)
        if with_lid:
            lid = build_lid(params, auto_fix=auto_fix)
            # 等轴测图上盖给半透明，既看清合盖外形，又能透视止口与内腔
            _add_shape(ren, lid, (0.30, 0.50, 0.72), tmp / "lid.stl", opacity=0.55)
        if show_board:
            _add_shape(ren, pcb_envelope(params), (0.92, 0.52, 0.18), tmp / "env.stl", opacity=0.10)
            _add_shape(ren, pcb_plate(params), (0.20, 0.62, 0.34), tmp / "plate.stl", opacity=0.90)

        setup_axonometric(ren)
        return _write_png(ren, dest, size)


def render_cutaway(
    params: CaseParams,
    out_path: PathLike,
    size: Tuple[int, int] = (1200, 900),
    auto_fix: bool = False,
    apertures: bool = False,
    show_board: bool = False,
    with_lid: bool = False,
) -> Path:
    """渲染沿 y=0 切掉前半的剖视图，露出底板、支撑柱、PCB 与上盖止口配合关系。"""
    dest = Path(out_path)
    case = build_case(params, auto_fix=auto_fix, apertures=apertures)
    board = pcb_envelope(params)

    total_h = params.assembly_h + 10.0
    half = (
        cq.Workplane("XY")
        .box(params.outer_l * 2, params.outer_w, total_h * 2)
        .translate((0, params.outer_w / 2, total_h / 2))
    )

    case_half = case.intersect(half)
    board_half = board.intersect(half)

    ren = vtk.vtkRenderer()
    ren.SetBackground(1.0, 1.0, 1.0)

    with tempfile.TemporaryDirectory(prefix="casefit_cutaway_") as tmpdir:
        tmp = Path(tmpdir)
        _add_shape(ren, case_half, (0.42, 0.66, 0.88), tmp / "case_half.stl", opacity=1.0)
        if with_lid:
            lid_half = build_lid(params, auto_fix=auto_fix).intersect(half)
            _add_shape(ren, lid_half, (0.28, 0.46, 0.68), tmp / "lid_half.stl", opacity=1.0)
        if show_board:
            plate_half = pcb_plate(params).intersect(half)
            _add_shape(ren, board_half, (0.92, 0.52, 0.18), tmp / "env_half.stl", opacity=0.18)
            _add_shape(ren, plate_half, (0.20, 0.62, 0.34), tmp / "plate_half.stl", opacity=0.85)
        else:
            _add_shape(ren, board_half, (0.92, 0.52, 0.18), tmp / "env_half.stl", opacity=1.0)

        setup_axonometric(ren, elevation_deg=32.0, azimuth_deg=42.0)
        return _write_png(ren, dest, size)
