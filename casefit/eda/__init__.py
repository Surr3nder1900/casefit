"""EDA 工程文件读取。

目前只支持嘉立创 EDA 专业版的 `.epro2`（内部是 `.epru` 行式文档）。
这一层只负责「把设计文件读成数字」，不碰几何，也不碰打印参数。
"""

from .epro2 import (
    Board,
    Component,
    DetectedOverhang,
    Epro2Error,
    StandoffWarning,
    check_standoff_collisions,
    detect_overhangs,
    format_standoff_warnings,
    read_board,
    suggest_footprint_height,
    to_case_params,
)

__all__ = [
    "Board",
    "Component",
    "DetectedOverhang",
    "Epro2Error",
    "StandoffWarning",
    "check_standoff_collisions",
    "detect_overhangs",
    "format_standoff_warnings",
    "read_board",
    "suggest_footprint_height",
    "to_case_params",
]