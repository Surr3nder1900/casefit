r"""从真实的 `.epro2` 工程直接生成外壳（兼容快捷脚本，底层复用 `casefit.cli`）。

用法：

    python demo_from_eda.py "path/to/board.epro2" --default-height 2.0 --out-dir out/real
    python demo_from_eda.py "path/to/board.epro2" --height CN3=10.0 --auto-fix --apertures
    python demo_from_eda.py "path/to/board.epro2" --config casefit.toml

推荐使用统一 CLI：`casefit build ...` / `python -m casefit build ...`。
"""

from __future__ import annotations

import argparse
from typing import List, Optional

from casefit._console import setup_console
from casefit.cli import _add_build_arguments, parse_height_args, run_build


def main(argv: Optional[List[str]] = None) -> int:
    setup_console()
    parser = argparse.ArgumentParser(description="从 .epro2 生成外壳（CaseFit）")
    _add_build_arguments(parser)
    args = parser.parse_args(argv)
    return run_build(args)


__all__ = ["main", "parse_height_args", "setup_console"]


if __name__ == "__main__":
    raise SystemExit(main())
