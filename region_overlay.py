# -*- coding: utf-8 -*-
"""Display the Hearthstone client calibration regions as a Windows overlay."""
from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from typing import Callable, Optional

from screen_regions import (
    draw_region_boxes, draw_state_probe_points, label_font,
)
from version import NAME as APP_NAME

# ---------------------------------------------------------------- Win32
USER32 = ctypes.windll.user32
GDI32 = ctypes.windll.gdi32
KERNEL32 = ctypes.windll.kernel32

WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020      # 鼠标穿透：点击落到下面的炉石上
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
ULW_ALPHA = 0x00000002
PM_REMOVE = 0x0001
VK_ESCAPE = 0x1B
CLASS_NAME = "HSLegendArriverRegionBox"

class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt_x", wintypes.LONG),
                ("pt_y", wintypes.LONG)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
    wintypes.WPARAM, wintypes.LPARAM)


def _passive_wndproc(hwnd, msg, wparam, lparam):
    return USER32.DefWindowProcW(hwnd, msg, wparam, lparam)


_WNDPROC_IMPL = WNDPROC(_passive_wndproc)  # 全局引用防止被回收


class LayeredWindow:
    """整屏分层窗口：把一张 RGBA 图直接贴到屏幕上（UpdateLayeredWindow）。

    「屏幕区域框叠加层」与「校准工具」共用这一套窗口实现，避免各自维护一份
    Win32 样板：

      * 置顶、不抢焦点、不进任务栏；
      * ``click_through`` 决定鼠标是否穿透 —— 叠加层恒为穿透（点得到炉石），
        校准工具则按光标位置动态切换（只有框/按钮上拦鼠标）。
    """

    def __init__(self, title: str, class_name: str = CLASS_NAME,
                 click_through: bool = True):
        self.title = title
        self.class_name = class_name
        self.click_through = bool(click_through)
        self.hwnd = None
        self._mem_dc = None
        self._dib = None
        self._bits = None
        self._size = None
        self._blend = None
        self._point_dst = None
        self._point_src = None

    # -------------------------------------------------- 生命周期
    def open(self, width: int, height: int) -> bool:
        """创建整屏窗口并准备好 DIB；失败返回 False。"""
        self.close()
        if width <= 0 or height <= 0:
            return False
        inst = KERNEL32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(_WNDPROC_IMPL, ctypes.c_void_p).value
        wc.hInstance = inst
        wc.lpszClassName = self.class_name
        USER32.RegisterClassW(ctypes.byref(wc))
        ex_style = (WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
                    | WS_EX_NOACTIVATE)
        if self.click_through:
            ex_style |= WS_EX_TRANSPARENT
        hwnd = USER32.CreateWindowExW(
            ex_style, self.class_name, self.title, WS_POPUP | WS_VISIBLE,
            0, 0, width, height, None, None, inst, None)
        if not hwnd:
            return False

        hdc = USER32.GetDC(None)
        mem_dc = GDI32.CreateCompatibleDC(hdc)
        info = BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height            # 顶向下
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        info.bmiHeader.biCompression = 0
        bits = ctypes.c_void_p()
        dib = GDI32.CreateDIBSection(hdc, ctypes.byref(info), 0,
                                     ctypes.byref(bits), None, 0)
        GDI32.SelectObject(mem_dc, dib)
        USER32.ReleaseDC(None, hdc)

        self.hwnd = hwnd
        self._mem_dc = mem_dc
        self._dib = dib
        self._bits = bits
        self._size = wintypes.SIZE(width, height)
        self._blend = BLENDFUNCTION(0, 0, 255, 1)
        self._point_dst = wintypes.POINT(0, 0)
        self._point_src = wintypes.POINT(0, 0)
        return True

    def blit(self, image) -> bool:
        """把一张尺寸等于屏幕的 RGBA 图贴上去（PIL 的 RGBA 要转成 BGRA）。"""
        if self.hwnd is None or self._bits is None:
            return False
        data = image.tobytes("raw", "BGRA")
        ctypes.memmove(self._bits.value, data, len(data))
        return bool(USER32.UpdateLayeredWindow(
            self.hwnd, None, ctypes.byref(self._point_dst),
            ctypes.byref(self._size), self._mem_dc, ctypes.byref(self._point_src),
            0, ctypes.byref(self._blend), ULW_ALPHA))

    def set_click_through(self, enabled: bool) -> None:
        """动态切换鼠标穿透（只在状态真的变了才调 SetWindowLongW）。"""
        if self.hwnd is None or bool(enabled) == self.click_through:
            return
        style = USER32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
        if enabled:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        USER32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, style)
        self.click_through = bool(enabled)

    def close(self) -> None:
        if self.hwnd is not None:
            USER32.DestroyWindow(self.hwnd)
            self.hwnd = None
        if self._mem_dc is not None:
            GDI32.DeleteDC(self._mem_dc)
            self._mem_dc = None
        if self._dib is not None:
            GDI32.DeleteObject(self._dib)
            self._dib = None
        self._bits = None

USER32.RegisterClassW.argtypes = [ctypes.c_void_p]
USER32.RegisterClassW.restype = ctypes.c_ushort
USER32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR,
                                   wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE,
                                   wintypes.LPVOID]
USER32.CreateWindowExW.restype = wintypes.HWND
USER32.PeekMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND,
                                wintypes.UINT, wintypes.UINT, wintypes.UINT]
USER32.PeekMessageW.restype = wintypes.BOOL
USER32.TranslateMessage.argtypes = [ctypes.c_void_p]
USER32.DispatchMessageW.argtypes = [ctypes.c_void_p]
USER32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM]
USER32.DefWindowProcW.restype = ctypes.c_ssize_t
USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
USER32.GetSystemMetrics.restype = ctypes.c_int
USER32.GetAsyncKeyState.argtypes = [ctypes.c_int]
USER32.GetAsyncKeyState.restype = ctypes.c_short
USER32.GetDC.argtypes = [wintypes.HWND]
USER32.GetDC.restype = wintypes.HDC
USER32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
USER32.DestroyWindow.argtypes = [wintypes.HWND]
GDI32.CreateCompatibleDC.argtypes = [wintypes.HDC]
GDI32.CreateCompatibleDC.restype = wintypes.HDC
GDI32.CreateDIBSection.argtypes = [wintypes.HDC, ctypes.c_void_p,
                                   wintypes.UINT, ctypes.c_void_p,
                                   wintypes.HANDLE, wintypes.DWORD]
GDI32.CreateDIBSection.restype = wintypes.HBITMAP
GDI32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
GDI32.DeleteDC.argtypes = [wintypes.HDC]
GDI32.DeleteObject.argtypes = [wintypes.HANDLE]
KERNEL32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
KERNEL32.GetModuleHandleW.restype = wintypes.HINSTANCE
USER32.UpdateLayeredWindow.argtypes = [wintypes.HWND, wintypes.HDC,
                                       ctypes.c_void_p, ctypes.c_void_p,
                                       wintypes.HDC, ctypes.c_void_p,
                                       wintypes.DWORD, ctypes.c_void_p,
                                       wintypes.DWORD]
USER32.UpdateLayeredWindow.restype = wintypes.BOOL
# 动态切换鼠标穿透（校准工具：只有框上拦鼠标，空白处照常落到炉石上）。
GWL_EXSTYLE = -20
USER32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
USER32.GetWindowLongW.restype = ctypes.c_long
USER32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
USER32.SetWindowLongW.restype = ctypes.c_long

# ---------------------------------------------------------------- 提示条
HINT_TITLE = "请对齐相应UI"
HINT_DETAIL = "对齐游戏截图区域。黄十字标出游戏阶段判定点。"
HINT_CLOSE = "按 Esc 或再点浮窗「校准」关闭"

_CARD_BG = (18, 13, 8, 222)
_CARD_BORDER = (232, 185, 59, 240)
_TITLE_COLOR = (247, 217, 126, 255)
_TEXT_COLOR = (240, 228, 200, 255)
_OK_COLOR = (99, 199, 111, 255)
_WARN_COLOR = (226, 168, 78, 255)


def hint_lines(mapping_text: str = "", status: Optional[dict] = None) -> list[dict]:
    """Describe region alignment and the active calibration target."""
    lines = [
        {"text": HINT_TITLE, "color": _TITLE_COLOR, "size": 22, "bold": True},
        {"text": HINT_DETAIL, "color": _TEXT_COLOR, "size": 13, "bold": False},
    ]
    if mapping_text:
        lines.append({"text": mapping_text, "color": _TEXT_COLOR,
                      "size": 13, "bold": False})
    if status and status.get("text"):
        lines.append({"text": str(status["text"]),
                      "color": _OK_COLOR if status.get("ok") else _WARN_COLOR,
                      "size": 15, "bold": True})
    lines.append({"text": HINT_CLOSE, "color": _TEXT_COLOR,
                  "size": 12, "bold": False})
    return lines


# 哨兵：区分"调用方没传映射（自动探测）"与"显式传 None（不换算）"。
# **函数的默认值必须是这个哨兵**：以前写成 `mapping=None`，于是"不传参"和
# "显式传 None"完全无法区分 —— `auto_mapping()` 会直接返回 None（不换算），
# 校准窗口因此永远拿不到客户区几何：框全都画在配置的原始坐标上，拖动炉石时
# 一个都不跟着动（用户报告的核心问题）。
_AUTO_MAPPING = object()


def auto_mapping(mapping=_AUTO_MAPPING):
    """解析映射参数：显式传了就用（包括 None），没传才自动探测客户区几何。

    调用方在同一帧里要画多条路径（区域框 + 当前高亮框）时必须**只解析一次**，
    否则两条路径可能拿到不同的映射，同一个框会被画到两个位置。
    """
    if mapping is not _AUTO_MAPPING:
        return mapping
    from display_mapping import display_mapping
    try:
        return display_mapping()
    except Exception:
        return None


def paint_layer(width: int, height: int, config=None, skip_labels=(), skip_keys=(),
                mapping=_AUTO_MAPPING, overrides=None, status=None):
    """画出一整屏的叠加层（RGBA，背景全透明）——纯函数，方便离线检查。

    区域框是**客户区相对坐标**，mapping（display_mapping.DisplayMapping）负责
    换算成屏幕坐标。不传时自动探测炉石客户区；显式传 None 则不换算（离线渲染
    与测试用，框按桌面坐标画）。

    overrides：``{区域 key: 屏幕坐标框}``，直接用给定坐标画（校准窗口用它把
    自己 screen 口径的框画出来，避免往返换算被夹取破坏）。

    skip_keys  ：这些 key 的区域不在这层里画（校准窗口让当前目标由它自己的
                 高亮那张单独画，避免同一个框叠两次）。
    skip_labels：这些 key 的区域只画框、不画标签（标签底紧贴框边时会被看成
                 第二个框）。
    status     ：当前校准目标自己的实时判定（见 hint_lines）；不传 = 不画那一行，
                 输出与以前逐字节相同。
    """
    from PIL import Image, ImageDraw

    mapping = auto_mapping(mapping)

    canvas = Image.new("RGBA", (max(1, width), max(1, height)), (0, 0, 0, 0))
    draw_region_boxes(canvas, config, skip_labels=skip_labels,
                      skip_keys=skip_keys, mapping=mapping,
                      overrides=overrides)
    draw_state_probe_points(canvas, mapping=mapping)

    draw = ImageDraw.Draw(canvas)
    mapping_text = mapping.debug_text() if mapping is not None else \
        "客户区未知（炉石未运行）：框按桌面坐标绘制"
    # 跟踪状态并进同一行：不额外增加提示条高度（提示条是居中卡片，变高会往下
    # 压到区域框上）。
    try:
        from display_mapping import tracker_stats
        tracker_text = tracker_stats().get("text", "")
    except Exception:
        tracker_text = ""
    if tracker_text:
        mapping_text = f"{mapping_text} · {tracker_text}"
    lines = hint_lines(mapping_text, status)
    fonts = [label_font(line["size"]) for line in lines]

    pad_x, pad_y, gap = 18, 12, 6
    widths, heights = [], []
    for line, font in zip(lines, fonts):
        try:
            box = draw.textbbox((0, 0), line["text"], font=font)
        except Exception:
            box = (0, 0, len(line["text"]) * line["size"], line["size"] + 4)
        widths.append(box[2] - box[0])
        heights.append(box[3] - box[1])
    card_w = min(width, max(widths) + pad_x * 2)
    card_h = sum(heights) + gap * (len(lines) - 1) + pad_y * 2
    card_x = max(0, (width - card_w) // 2)
    card_y = 24
    draw.rectangle((card_x, card_y, card_x + card_w, card_y + card_h),
                   fill=_CARD_BG, outline=_CARD_BORDER, width=2)
    y = card_y + pad_y
    for line, font, text_w, text_h in zip(lines, fonts, widths, heights):
        x = card_x + (card_w - text_w) // 2
        try:
            draw.text((x, y), line["text"], fill=line["color"], font=font)
        except Exception:
            draw.text((x, y), line["text"], fill=line["color"])
        y += text_h + gap
    return canvas


class RegionBoxOverlay:
    """屏幕上的截图区域框叠加层（单例用法见 default_overlay()）。"""

    def __init__(self,
                 runner: Optional[Callable[[], None]] = None,
                 screen_size: Optional[Callable[[], tuple]] = None,
                 config_provider: Optional[Callable[[], object]] = None):
        self._runner = runner or self._run_window
        self._screen_size = screen_size or (
            lambda: (USER32.GetSystemMetrics(0), USER32.GetSystemMetrics(1)))
        self._config_provider = config_provider
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._visible = False

    # -------------------------------------------------- 状态
    def is_visible(self) -> bool:
        with self._lock:
            return self._visible

    def show(self) -> bool:
        with self._lock:
            if self._visible:
                return True
            self._visible = True
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run_safely, name="hs-region-box", daemon=True)
        self._thread.start()
        return True

    def hide(self) -> bool:
        self._stop.set()
        with self._lock:
            self._visible = False
        return False

    def toggle(self) -> bool:
        """切换显示状态，返回切换后是否正在显示。"""
        return self.hide() if self.is_visible() else self.show()

    def _run_safely(self):
        try:
            self._runner()
        except Exception as exc:
            print(f"[校准] 屏幕区域框叠加层异常：{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                self._visible = False

    def _config(self):
        if self._config_provider is not None:
            try:
                return self._config_provider()
            except Exception:
                return None
        try:
            from config import RecommendationConfig
            return RecommendationConfig()
        except Exception:
            return None

    # -------------------------------------------------- 窗口主循环
    def _run_window(self):
        width, height = self._screen_size()
        if width <= 0 or height <= 0:
            print("[校准] 读不到屏幕尺寸，无法显示区域框")
            return
        window = LayeredWindow(f"{APP_NAME} · 截图区域", CLASS_NAME,
                               click_through=True)
        if not window.open(width, height):
            print("[校准] 创建区域框窗口失败")
            return
        msg = MSG()
        esc_held = False
        # 区域坐标一帧都不该重读配置文件：进来读一次，之后复用。
        config = self._config()
        try:
            while not self._stop.is_set():
                while USER32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                    USER32.TranslateMessage(ctypes.byref(msg))
                    USER32.DispatchMessageW(ctypes.byref(msg))
                esc = bool(USER32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
                if esc and not esc_held:
                    break
                esc_held = esc
                window.blit(paint_layer(width, height, config))
                time.sleep(0.06)
        finally:
            window.close()


_DEFAULT = RegionBoxOverlay()


def default_overlay() -> RegionBoxOverlay:
    return _DEFAULT


def toggle() -> bool:
    """显示/隐藏屏幕上的截图区域框，返回切换后是否正在显示。"""
    return _DEFAULT.toggle()


def hide() -> None:
    _DEFAULT.hide()


def is_visible() -> bool:
    return _DEFAULT.is_visible()


def main() -> int:
    """命令行直接跑（调试/验证用）：

        python region_overlay.py --render out.png   # 只画图，不显示窗口
        python region_overlay.py --selftest [秒]     # 真显示，N 秒后自动关
    """
    import sys

    args = sys.argv[1:]
    if "--render" in args:
        index = args.index("--render")
        out = args[index + 1] if len(args) > index + 1 else "region_overlay.png"
        width, height = _DEFAULT._screen_size()
        preview = paint_layer(width, height, None)
        preview.save(out)
        print(f"已生成叠加层预览：{out}（{width}×{height}）")
        return 0
    seconds = 3.0
    if "--selftest" in args:
        index = args.index("--selftest")
        if len(args) > index + 1:
            try:
                seconds = float(args[index + 1])
            except ValueError:
                pass
    _DEFAULT.show()
    print(f"[校准] 已显示截图区域框，{seconds:.0f}s 后自动关闭"
          f"（{HINT_TITLE}）")
    time.sleep(max(0.1, seconds))
    _DEFAULT.hide()
    time.sleep(0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
