"""让测试可以直接导入项目根目录下的 core 包与 client 目录下的模块。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "client"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))


@pytest.fixture(autouse=True)
def _restore_tkinter_modules():
    """`test_client_feedback` 会往 sys.modules 里塞一个哑 tkinter 且不清理。

    那个替身是全局副作用：后面的界面测试（test_client_ui）拿到的 Tk 是假的，
    winfo_children() 返回 None 直接 TypeError。这里每条用例前后各还原一次，
    让替身只在需要它的用例里生效。
    """
    saved = {name: mod for name, mod in sys.modules.items()
             if name == "tkinter" or name.startswith("tkinter.")}
    yield
    for name in [n for n in sys.modules if n == "tkinter" or n.startswith("tkinter.")]:
        sys.modules.pop(name, None)
    sys.modules.update(saved)
