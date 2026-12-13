"""CaseFit —— PCB 到外壳的参数化协同生成器。

对外只暴露四样东西，够用就行：

    from casefit import CaseParams, build_case, check_all, export_case

想看得更细就直接 from casefit.casegen import ... / from casefit.checks import ...
"""

from .params import CaseParams, Overhang
from .casegen import (
    build_case,
    build_lid,
    case_volume,
    intersection_volume,
    needs_aperture,
    needs_notch,
    pcb_envelope,
    pcb_plate,
)
from .checks import (
    build_and_check,
    build_assembly_and_check,
    check_all,
    check_dimensions,
    check_interference,
    check_lid,
    export_assembly,
    export_case,
    format_report,
)

__version__ = "0.2.0"

__all__ = [
    "CaseParams",
    "Overhang",
    "build_case",
    "build_lid",
    "needs_notch",
    "needs_aperture",
    "pcb_envelope",
    "pcb_plate",
    "case_volume",
    "intersection_volume",
    "build_and_check",
    "build_assembly_and_check",
    "check_all",
    "check_dimensions",
    "check_interference",
    "check_lid",
    "export_assembly",
    "export_case",
    "format_report",
]