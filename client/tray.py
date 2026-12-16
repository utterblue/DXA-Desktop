"""系统托盘图标（右下角通知区域）：纯 ctypes 调 Shell_NotifyIconW，不依赖第三方库。

为什么不复用 pystray：它依赖 Pillow，两个包会多 7MB；而托盘只需要
「一个图标 + 左键恢复窗口 + 右键菜单（显示主界面 / 退出）」这点能力。

线程模型：隐藏窗口和消息循环跑在独立守护线程里；菜单/点击回调不直接碰 Tk，
通过 on_show / on_quit 交给调用方（通常是 app.post() 投回主线程），
避免跨线程操作 Tk 导致崩溃。
"""
from __future__ import annotations

import ctypes
import sys
import threading

WM_APP = 0x8000
WM_TRAY = WM_APP + 20          # 托盘图标回调消息
WM_TRAY_QUIT = WM_APP + 21     # 通知图标线程退出
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
MF_STRING = 0x0000
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
IDI_APPLICATION = 32512
IDC_ARROW = 32512
MENU_SHOW, MENU_QUIT = 1, 2

if sys.platform == "win32":
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", _GUID),
            ("hBalloonIcon", wintypes.HICON),
        ]

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", ctypes.c_void_p),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    _WNDPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
        wintypes.WPARAM, wintypes.LPARAM)

    _BOUND = False

    def _bind() -> None:
        """显式声明 argtypes/restype：64 位下句柄默认按 c_int 传会被截断。"""
        global _BOUND
        if _BOUND:
            return
        _BOUND = True
        u = ctypes.windll.user32
        k = ctypes.windll.kernel32
        s = ctypes.windll.shell32

        k.GetModuleHandleW.restype = wintypes.HMODULE
        k.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        u.LoadIconW.restype = wintypes.HICON
        u.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
        u.LoadCursorW.restype = wintypes.HANDLE
        u.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
        u.CreateWindowExW.restype = wintypes.HWND
        u.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HWND, wintypes.HANDLE, wintypes.HINSTANCE, ctypes.c_void_p,
        ]
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM]
        u.CreatePopupMenu.restype = wintypes.HANDLE
        u.CreatePopupMenu.argtypes = []
        u.AppendMenuW.restype = wintypes.BOOL
        u.AppendMenuW.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_size_t,
                                  wintypes.LPCWSTR]
        u.TrackPopupMenu.restype = ctypes.c_int
        u.TrackPopupMenu.argtypes = [
            wintypes.HANDLE, wintypes.UINT, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, wintypes.HWND, ctypes.c_void_p,
        ]
        u.DestroyMenu.restype = wintypes.BOOL
        u.DestroyMenu.argtypes = [wintypes.HANDLE]
        u.SetForegroundWindow.restype = wintypes.BOOL
        u.SetForegroundWindow.argtypes = [wintypes.HWND]
        u.GetCursorPos.restype = wintypes.BOOL
        u.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
        u.PostMessageW.restype = wintypes.BOOL
        u.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                   wintypes.WPARAM, wintypes.LPARAM]
        u.PostQuitMessage.restype = None
        u.PostQuitMessage.argtypes = [ctypes.c_int]
        u.GetMessageW.restype = wintypes.BOOL
        u.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                  wintypes.UINT, wintypes.UINT]
        u.DispatchMessageW.restype = ctypes.c_ssize_t
        u.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        u.RegisterWindowMessageW.restype = wintypes.UINT
        u.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        s.Shell_NotifyIconW.restype = wintypes.BOOL
        s.Shell_NotifyIconW.argtypes = [wintypes.DWORD,
                                        ctypes.POINTER(_NOTIFYICONDATAW)]


class TrayIcon:
    """常驻右下角的托盘图标。start() 后一直显示，destroy() 时移除。"""

    def __init__(self, tooltip: str, on_show, on_quit) -> None:
        self.tooltip = (tooltip or "DXA")[:120]
        self.on_show = on_show
        self.on_quit = on_quit
        self._hwnd = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._ok = False
        self._nid = None
        self._wndproc = None
        self._taskbar_created = 0

    # ------------------------------------------------------------------
    def start(self, timeout: float = 3.0) -> bool:
        if sys.platform != "win32":
            return False
        if self._thread is not None and self._thread.is_alive():
            return self._ok
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="dxa-tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self._ok

    def destroy(self) -> None:
        hwnd = self._hwnd
        if hwnd and sys.platform == "win32":
            try:
                ctypes.windll.user32.PostMessageW(hwnd, WM_TRAY_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        self._hwnd = None

    # ------------------------------------------------------------------
    def _invoke(self, callback) -> None:
        try:
            callback()
        except Exception:  # noqa: BLE001 - 托盘回调不能把图标线程弄崩
            pass

    def _load_icon(self):
        u = ctypes.windll.user32
        hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
        # exe 内嵌图标资源号是 1（PyInstaller 打包时写入）；源码运行没有就退回系统默认
        icon = u.LoadIconW(hinst, ctypes.cast(ctypes.c_void_p(1), wintypes.LPCWSTR))
        if not icon:
            icon = u.LoadIconW(
                None, ctypes.cast(ctypes.c_void_p(IDI_APPLICATION), wintypes.LPCWSTR))
        return icon

    def _add_icon(self) -> bool:
        if not self._hwnd:
            return False
        if self._nid is None:
            data = _NOTIFYICONDATAW()
            data.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            data.hWnd = self._hwnd
            data.uID = 1
            data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            data.uCallbackMessage = WM_TRAY
            data.hIcon = self._load_icon()
            data.szTip = self.tooltip
            self._nid = data
        shell = ctypes.windll.shell32
        ok = bool(shell.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid)))
        if not ok:
            ok = bool(shell.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid)))
        return ok

    def _remove_icon(self) -> None:
        if self._nid is not None and sys.platform == "win32":
            try:
                ctypes.windll.shell32.Shell_NotifyIconW(
                    NIM_DELETE, ctypes.byref(self._nid))
            except Exception:  # noqa: BLE001
                pass
            self._nid = None

    def _popup(self, hwnd) -> None:
        u = ctypes.windll.user32
        menu = u.CreatePopupMenu()
        try:
            u.AppendMenuW(menu, MF_STRING, MENU_SHOW, "显示主界面")
            u.AppendMenuW(menu, MF_STRING, MENU_QUIT, "退出 DXA")
            point = _POINT()
            u.GetCursorPos(ctypes.byref(point))
            # 必须先 SetForegroundWindow，否则菜单点到别处不会自动消失
            u.SetForegroundWindow(hwnd)
            choice = u.TrackPopupMenu(
                menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y, 0, hwnd, None)
            u.PostMessageW(hwnd, WM_NULL, 0, 0)
        finally:
            u.DestroyMenu(menu)
        if choice == MENU_SHOW:
            self._invoke(self.on_show)
        elif choice == MENU_QUIT:
            self._invoke(self.on_quit)

    def _run(self) -> None:
        try:
            _bind()
            u = ctypes.windll.user32
            hinst = ctypes.windll.kernel32.GetModuleHandleW(None)
            class_name = "DXATrayIconWnd"

            def wnd_proc(hwnd, msg, wparam, lparam):
                try:
                    if msg == WM_TRAY:
                        if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                            self._invoke(self.on_show)
                        elif lparam == WM_RBUTTONUP:
                            self._popup(hwnd)
                        return 0
                    if msg == WM_TRAY_QUIT:
                        self._remove_icon()
                        u.PostQuitMessage(0)
                        return 0
                    if self._taskbar_created and msg == self._taskbar_created:
                        self._add_icon()
                        return 0
                except Exception:  # noqa: BLE001
                    pass
                return u.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc = _WNDPROC(wnd_proc)
            wnd_class = _WNDCLASSW()
            wnd_class.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
            wnd_class.hInstance = hinst
            wnd_class.lpszClassName = class_name
            wnd_class.hCursor = u.LoadCursorW(
                None, ctypes.cast(ctypes.c_void_p(IDC_ARROW), ctypes.c_void_p))
            if not u.RegisterClassW(ctypes.byref(wnd_class)):
                # 同进程第二次注册同一个类会失败，但窗口照样能建
                pass
            hwnd = u.CreateWindowExW(
                0, class_name, "DXA Tray", 0, 0, 0, 0, 0, None, None, hinst, None)
            if not hwnd:
                self._ready.set()
                return
            self._hwnd = hwnd
            self._taskbar_created = u.RegisterWindowMessageW("TaskbarCreated")
            self._ok = self._add_icon()
            self._ready.set()
            msg = wintypes.MSG()
            while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
        except Exception:  # noqa: BLE001 - 托盘失败不影响主程序
            self._ready.set()
        finally:
            self._remove_icon()
            self._hwnd = None
