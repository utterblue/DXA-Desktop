"""高 DPI：缩放比例必须按真实 DPI 算，96 DPI 与老机器上行为不能变。

这些换算一旦算错，界面会在 125%/150% 屏上直接跑版（字大窗口小、控件被裁）。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _path in (ROOT, ROOT / "client"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import dpi  # noqa: E402


class FakeTk:
    """只实现 dpi 用到的那一小撮 Tk 接口。"""

    def __init__(self, points_per_inch: float = 96.0):
        self.scaling = points_per_inch / 72.0
        self.applied: list[float] = []

    def call(self, *args):
        if args[:2] != ("tk", "scaling"):
            raise RuntimeError(f"unexpected Tcl call: {args}")
        if len(args) == 2:
            return self.scaling
        value = float(args[2])
        self.applied.append(value)
        self.scaling = value
        return None


class FakeRoot:
    def __init__(self, points_per_inch: float = 96.0):
        self.tk = FakeTk(points_per_inch)


@pytest.fixture(autouse=True)
def _restore_scale():
    """dpi.SCALE 是模块级状态，用例之间必须还原，否则会污染别的界面用例。"""
    saved = dpi.SCALE
    yield
    dpi.SCALE = saved


@pytest.mark.parametrize("ppi,expected", [
    (96.0, 1.0),    # 100%
    (120.0, 1.25),  # 125%
    (144.0, 1.5),   # 150%
    (192.0, 2.0),   # 200%
])
def test_detect_scale_follows_screen_dpi(ppi, expected) -> None:
    assert dpi.detect_scale(FakeRoot(ppi)) == expected


@pytest.mark.parametrize("ppi", [0.0, 24.0, 960.0])
def test_detect_scale_rejects_absurd_dpi(ppi) -> None:
    """驱动报 0 或者离谱值时退回 96 DPI，别把界面放大十倍。"""
    assert dpi.detect_scale(FakeRoot(ppi)) == 1.0


def test_detect_scale_without_tk_falls_back_to_one() -> None:
    class Broken:
        class tk:  # noqa: N801 - 模拟 Tcl 调用失败
            @staticmethod
            def call(*_args):
                raise RuntimeError("no display")

    assert dpi.detect_scale(Broken()) == 1.0


def test_apply_scaling_keeps_base_1_2_and_records_scale() -> None:
    """96 DPI 下 tk scaling 仍是 1.2，与改造前完全一致。"""
    root = FakeRoot()
    assert dpi.apply_scaling(root, 1.0) == 1.0
    assert root.tk.applied == [pytest.approx(1.2)]
    assert dpi.SCALE == 1.0


def test_apply_scaling_multiplies_base_at_150() -> None:
    root = FakeRoot()
    dpi.apply_scaling(root, 1.5)
    # 字号按 1.2 的基准放大，1.5 倍屏 → 1.8 点/像素比
    assert root.tk.applied == [pytest.approx(1.8)]


def test_apply_scaling_clamps_extremes() -> None:
    root = FakeRoot()
    assert dpi.apply_scaling(root, 0.5) == dpi.MIN_SCALE
    assert dpi.apply_scaling(root, 9.0) == dpi.MAX_SCALE


def test_px_and_size_box() -> None:
    dpi.apply_scaling(FakeRoot(), 1.5)
    assert dpi.px(360) == 540
    assert dpi.px(300) == 450
    assert dpi.size_box(720, 520) == "1080x780"
    # 显式传比例时不受全局状态影响
    assert dpi.px(360, 1.0) == 360
    assert dpi.px(0, 1.0) == 1


def test_px_at_base_dpi_matches_old_numbers() -> None:
    dpi.apply_scaling(FakeRoot(), 1.0)
    for value in (360, 440, 470, 560, 600, 720):
        assert dpi.px(value) == value


def test_enable_dpi_awareness_is_noop_off_windows(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert dpi.enable_dpi_awareness() is False


def test_describe_reports_unaware_state_off_windows(monkeypatch) -> None:
    """非 Windows 上自检仍能输出一句可读结论，不能抛异常。"""
    monkeypatch.setattr(sys, "platform", "linux")
    text = dpi.describe()
    assert text.startswith("DPI ×100%")
    assert "未声明感知" in text
    assert dpi.system_dpi() == 96


def test_clamp_to_screen_shrinks_tall_dialog() -> None:
    class Screen:
        def winfo_screenwidth(self):
            return 1920

        def winfo_screenheight(self):
            return 1080

    # 720 → 1080 的设置在 150% 屏上正好顶到屏幕，必须收一收
    width, height = dpi.clamp_to_screen(Screen(), 930, 1080)
    assert width == 930
    assert height == int(1080 * 0.92)
