"""高 DPI 支持：按显示器真实 DPI 渲染，避免窗口被 Windows 当位图拉伸。

Windows 在 125% / 150% 缩放下，没声明 DPI 感知的进程只会拿到 96 DPI 的虚拟坐标：
界面按 96 DPI 画好，系统再把整窗位图放大一遍 —— 中文小字就是这么糊掉的。
这里做两件事：

1. `enable_dpi_awareness()`：创建 `Tk()` 之前声明系统级 DPI 感知。
   Tk 8.6 不处理 `WM_DPICHANGED`，所以用系统级（而非 Per-Monitor V2）最稳：
   主屏清晰，拖到另一块不同缩放的屏幕时由系统做位图拉伸（退化成今天的样子）。
2. `apply_scaling()`：把 Tk 的 `scaling` 和所有写死的窗口像素尺寸一起按比例放大。
   字是矢量渲染的，布局按同一比例走，视觉大小不变。

96 DPI（scale=1.0）下行为与以前完全一致，老机器不受影响。
"""
from __future__ import annotations

import sys

# 96 DPI 下的基准字号放大比例：沿用界面原本的视觉大小（原来直接写死 1.2）
BASE_SCALING = 1.2
MIN_SCALE = 1.0
MAX_SCALE = 3.0

# 最近一次 apply_scaling 生效的比例，供各处换算像素时取用
SCALE = 1.0


def enable_dpi_awareness() -> bool:
    """声明 DPI 感知，必须在 `Tk()` 之前调用。非 Windows 或失败时返回 False。

    已经在进程清单（manifest）里声明过时，`SetProcessDpiAwareness` 会返回
    `E_ACCESSDENIED`，这同样说明「已经感知了」，按成功处理。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
    except Exception:  # noqa: BLE001
        return False

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # PROCESS_SYSTEM_DPI_AWARE
        return True
    except Exception:  # noqa: BLE001 - Win7 没有 shcore
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return True
    except Exception:  # noqa: BLE001
        return False


def detect_scale(root) -> float:
    """按 Tk 初始化时探测到的真实 DPI 算缩放比（96 DPI = 1.0）。

    必须在 `apply_scaling()` 之前调用：Tk 启动时会把 `scaling` 设成
    `屏幕DPI / 72`，所以 `scaling * 72` 就是真实 DPI；一旦被我们改写，
    再读就是自己的值了（会算成 0.9 之类）。
    """
    try:
        dpi = float(root.tk.call("tk", "scaling")) * 72.0
    except Exception:  # noqa: BLE001 - 没有 Tk 的环境按 96 DPI 处理
        return 1.0
    if not dpi or dpi < 48 or dpi > 480:
        dpi = 96.0
    return round(max(MIN_SCALE, min(MAX_SCALE, dpi / 96.0)), 2)


def apply_scaling(root, scale: float | None = None) -> float:
    """设置 tk scaling 并记住比例；返回实际生效的缩放比。"""
    global SCALE
    SCALE = 1.0 if scale is None else max(MIN_SCALE, min(MAX_SCALE, float(scale)))
    try:
        root.tk.call("tk", "scaling", BASE_SCALING * SCALE)
    except Exception:  # noqa: BLE001
        pass
    return SCALE


def px(value: float, scale: float | None = None) -> int:
    """把 96 DPI 下设计的像素值换算成当前 DPI 的像素值。"""
    factor = SCALE if scale is None else float(scale)
    return max(1, int(round(float(value) * (factor or 1.0))))


def size_box(width: int, height: int, scale: float | None = None) -> str:
    """`720x520` 这类几何字符串的等比换算版。"""
    return f"{px(width, scale)}x{px(height, scale)}"


def system_dpi() -> int:
    """系统 DPI（96 = 100%）。声明感知之前拿到的是虚拟化后的 96。"""
    if sys.platform != "win32":
        return 96
    try:
        import ctypes
        value = int(ctypes.windll.user32.GetDpiForSystem())
        if value >= 48:
            return value
    except Exception:  # noqa: BLE001 - Win7/8 没有 GetDpiForSystem
        pass
    try:
        import ctypes
        hdc = ctypes.windll.user32.GetDC(0)
        try:
            return int(ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)) or 96  # LOGPIXELSX
        finally:
            ctypes.windll.user32.ReleaseDC(0, hdc)
    except Exception:  # noqa: BLE001
        return 96


def describe() -> str:
    """给自检/日志用的一句话：感知有没有生效、按几倍渲染。"""
    aware = enable_dpi_awareness()
    value = system_dpi()
    percent = int(round(value / 96.0 * 100))
    scale = round(max(MIN_SCALE, min(MAX_SCALE, value / 96.0)), 2)
    if not aware:
        return f"DPI ×{percent}%（未声明感知，整窗会被系统位图拉伸）"
    return f"DPI ×{percent}%（已声明感知，窗口按 {scale} 倍渲染）"


def clamp_to_screen(window, width: int, height: int) -> tuple[int, int]:
    """高 DPI 下固定尺寸的对话框可能高过屏幕，按屏幕留出余量收一收。

    只用于 `resizable(False, False)` 的弹窗：底部按钮是 side="bottom"，
    内容被裁也不会把「保存/取消」挤出屏幕。
    """
    try:
        screen_w = window.winfo_screenwidth()
        screen_h = window.winfo_screenheight()
    except Exception:  # noqa: BLE001
        return width, height
    return (min(width, int(screen_w * 0.95)), min(height, int(screen_h * 0.92)))
