"""Windows 控制台 UTF-8 编码初始化工具。"""

from __future__ import annotations

import subprocess
import sys


def setup_console() -> None:
    """把 Windows 控制台切到 UTF-8，避免打印 `mm³` 等字符时触发 GBK 编码错误。

    非 Windows 系统默认即为 UTF-8，直接返回。
    """
    if sys.platform != "win32":
        return
    try:
        subprocess.run(
            ["chcp", "65001"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except OSError:
        pass
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
