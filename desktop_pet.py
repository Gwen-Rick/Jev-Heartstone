"""Native Windows desktop companion for the DeepSeek battle controller."""

from contextlib import ExitStack
from math import sin
from pathlib import Path
import re
from threading import Event, Thread
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk

from PIL import Image, ImageTk
import keyboard
import win32api
import win32con
import win32gui

from pet_speech import BUBBLE_GAP, SpeechStack, bubble_surface, stack_positions
from version import NAME as APP_NAME


_DECISION = re.compile(r"^\s*(?:\[SYS\]\s*)?(?:DeepSeek|本地 Jev)\s+(?:#\d+|换牌|发现|选牌)\s+(\S.*)$")
_KEY_COLOR = "#ff00ff"
_FONT = "Microsoft YaHei UI"
_ART_DIR = Path(__file__).resolve().parent / "web"
_PET_WIDTH = 186
_PET_HEIGHT = 248
_SPEECH_FRAME_MS = 25
_STACK_MOVE_TIME = 0.22
_MENU_HOTKEY = "ctrl+alt+d"
_EXIT_HOTKEY = "ctrl+alt+q"
_PINNED_FLAGS = win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER


class DecisionFeed:
    def __init__(self, seq):
        self.seq = seq

    def read(self, lines, seq, *, running):
        decisions = []
        if running:
            for line in lines:
                if line["seq"] > self.seq and (match := _DECISION.match(line["msg"])):
                    decisions.append(match[1].rstrip())
        self.seq = seq
        return decisions


def _outer_window(widget):
    widget.update_idletasks()
    return win32gui.GetAncestor(widget.winfo_id(), win32con.GA_ROOT)


def _rounded(canvas, left, top, right, bottom, radius, **style):
    return canvas.create_polygon(
        left + radius, top, right - radius, top, right, top,
        right, top + radius, right, bottom - radius, right, bottom,
        right - radius, bottom, left + radius, bottom, left, bottom,
        left, bottom - radius, left, top + radius, left, top,
        smooth=True, splinesteps=24, **style,
    )


class _BubbleWindow:
    def __init__(self, pet, message):
        self.window = tk.Toplevel(pet.root)
        self.window.withdraw()
        pet._transparent(self.window)
        self.window.attributes("-alpha", 0.0)
        self.canvas = tk.Canvas(self.window, highlightthickness=0, bg=_KEY_COLOR)
        self.canvas.pack()
        self.back = self.canvas.create_image(0, 0, anchor="nw")
        self.text = self.canvas.create_text(0, 0, text=message, anchor="nw", width=252,
                                            justify="left", fill="#23446c", font=pet.speech_font)
        x0, y0, x1, y1 = self.canvas.bbox(self.text)
        self.size = (max(128, x1 - x0 + 62), max(54, y1 - y0 + 34))
        self.canvas.configure(width=self.size[0], height=self.size[1])
        self.window.deiconify()
        self.hwnd = _outer_window(self.window)
        style = win32gui.GetWindowLong(self.hwnd, win32con.GWL_EXSTYLE)
        win32gui.SetWindowLong(self.hwnd, win32con.GWL_EXSTYLE,
                               style | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE)
        self.side = None
        self.image = None
        self.destination_y = None
        self.origin_y = 0
        self.moved_at = 0.0
        self.coords = None
        self.opacity = 0.0
        self.entered = False

    def _current_y(self, now):
        progress = min(1.0, (now - self.moved_at) / _STACK_MOVE_TIME)
        return self.destination_y + (self.origin_y - self.destination_y) * (1 - progress) ** 3

    def show(self, pet, x, y, on_left, opacity, rise, now, *, work_area, above_bottom):
        if self.side != on_left:
            self.side = on_left
            self.image = ImageTk.PhotoImage(bubble_surface(self.size, on_left), master=self.window)
            self.canvas.itemconfigure(self.back, image=self.image)
            self.canvas.coords(self.text, 24 if on_left else 38, 17)
        _, work_top, _, work_bottom = work_area
        lowest_top = work_bottom - self.size[1]
        if self.destination_y != y:
            if self.destination_y is None:
                self.origin_y = y if above_bottom is None else min(
                    lowest_top, max(y, above_bottom + BUBBLE_GAP))
            else:
                self.origin_y = self._current_y(now)
            self.destination_y, self.moved_at = y, now
        top = max(work_top, min(lowest_top, round(self._current_y(now)) - rise))
        coords = (x, top)
        if coords != self.coords:
            pet._move_window(self.hwnd, *coords)
            self.coords = coords
        opacity = round(opacity, 3)
        if not self.entered and above_bottom is not None and top < above_bottom:
            opacity = 0.0
        self.entered |= opacity > 0
        if opacity != self.opacity:
            self.window.attributes("-alpha", opacity)
            self.opacity = opacity
        return top + self.size[1]


class DesktopPet:
    def __init__(self, backend):
        self.backend = backend
        _, seq = backend.take_logs_after(0)
        self.feed = DecisionFeed(seq)
        self.speech = SpeechStack()
        self.bubbles = {}
        self.speech_frame = None
        self.last_status = None
        self.settings = None
        self.drag = None
        self.menu_requested = Event()
        self.exit_requested = Event()
        self.menu_open = False
        self.passing_clicks = False

        root = self.root = tk.Tk()
        root.withdraw()
        root.title(APP_NAME)
        self._transparent(root)
        root.protocol("WM_DELETE_WINDOW", root.quit)
        families = {family.casefold() for family in tkfont.families(root)}
        speech_family = next(
            (family for family in ("幼圆", "YouYuan") if family.casefold() in families),
            _FONT,
        )
        self.speech_font = tkfont.Font(root=root, family=speech_family, size=12)
        self.canvas = tk.Canvas(root, width=_PET_WIDTH, height=_PET_HEIGHT,
                                bg=_KEY_COLOR, highlightthickness=0)
        self.canvas.pack()
        self.images = {mood: self._load_image(mood) for mood in ("idle", "speaking")}
        self.art = self.canvas.create_image(_PET_WIDTH // 2, 2, anchor="n",
                                            image=self.images["idle"], tags="art")
        _rounded(self.canvas, 47, 219, 139, 245, 13, fill="#f7faff",
                 outline="#d4e4ff", tags="controls")
        self.indicator = self.canvas.create_oval(57, 229, 63, 235, fill="#86a0c4",
                                                 outline="", tags="controls")
        self.status_text = self.canvas.create_text(92, 231, text="待机",
                                                   fill="#294b80", font=(_FONT, 9),
                                                   tags="controls")
        self.canvas.create_text(125, 231, text="···", fill="#486da7",
                                font=(_FONT, 11, "bold"), tags="controls")

        self.menu = tk.Menu(root, tearoff=False, font=(_FONT, 10))
        self.canvas.tag_bind("controls", "<ButtonRelease-1>", self._show_menu)
        self.canvas.bind("<ButtonRelease-3>", self._show_menu)
        self.canvas.tag_bind("art", "<ButtonPress-1>", self._begin_drag)
        self.canvas.bind("<B1-Motion>", self._move_pet)
        self.canvas.bind("<ButtonRelease-1>", self._end_drag)

        monitor = win32api.MonitorFromPoint(win32api.GetCursorPos(),
                                            win32con.MONITOR_DEFAULTTONEAREST)
        work_left, _, _, work_bottom = win32api.GetMonitorInfo(monitor)["Work"]
        root.geometry(f"+{max(0, work_left + 32)}+{max(0, work_bottom - _PET_HEIGHT - 24)}")
        root.deiconify()
        self.hwnd = _outer_window(root)
        self._move_window(self.hwnd, work_left + 32, work_bottom - _PET_HEIGHT - 24)
        self._poll()
        self._breathe()

    @staticmethod
    def _transparent(window):
        window.overrideredirect(True)
        window.configure(bg=_KEY_COLOR)
        window.attributes("-transparentcolor", _KEY_COLOR, "-topmost", True)

    def _load_image(self, mood):
        with Image.open(_ART_DIR / f"deepseek-sailor-{mood}.webp") as image:
            image = image.convert("RGBA").resize((168, 210), Image.Resampling.LANCZOS)
            # Tk's color-key transparency would blend partial alpha into the key color.
            image.putalpha(image.getchannel("A").point(lambda alpha: 255 if alpha >= 112 else 0))
            return ImageTk.PhotoImage(image, master=self.root)

    @staticmethod
    def _move_window(hwnd, x, y):
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, x, y, 0, 0,
                              _PINNED_FLAGS | win32con.SWP_NOSIZE)

    def _begin_drag(self, event):
        left, top, _, _ = win32gui.GetWindowRect(self.hwnd)
        self.drag = (event.x_root - left, event.y_root - top)

    def _move_pet(self, event):
        if self.drag is not None:
            dx, dy = self.drag
            self._move_window(self.hwnd, event.x_root - dx, event.y_root - dy)
            if self.bubbles:
                self._render_speech()

    def _end_drag(self, _event):
        self.drag = None

    def _breathe(self):
        if not self.bubbles:
            offset = round(2 + 2 * sin(time.monotonic() * 2.1))
            self.canvas.coords(self.art, _PET_WIDTH // 2, 2 + offset)
        self.root.after(60, self._breathe)

    def _pass_clicks(self, enabled):
        if enabled == self.passing_clicks:
            return
        style = win32gui.GetWindowLong(self.hwnd, win32con.GWL_EXSTYLE)
        passthrough = win32con.WS_EX_TRANSPARENT
        new_style = style | passthrough if enabled else style & ~passthrough
        win32gui.SetWindowLong(self.hwnd, win32con.GWL_EXSTYLE, new_style)
        self.passing_clicks = enabled

    def _poll(self):
        status = self.backend.desktop_pet_status()
        self._pass_clicks(status["running"] or status["starting"] or status["preparing"])
        if status != self.last_status:
            self.last_status = status
            label, color = "待机", "#86a0c4"
            if status["starting"]:
                label, color = "启动中", "#657df3"
            elif status["preparing"]:
                label, color = "准备中", "#657df3"
            elif status["running"]:
                label = "本局后停" if status["stop_after_game"] else "对战中"
                color = "#4472ed"
            elif status["last_error"]:
                label, color = "有错误", "#da7b71"
            elif status["prepared"]:
                label, color = "已就绪", "#58a08e"
            self.canvas.itemconfigure(self.status_text, text=label)
            self.canvas.itemconfigure(self.indicator, fill=color)
        lines, seq = self.backend.take_logs_after(self.feed.seq)
        advice = self.feed.read(lines, seq, running=status["running"])
        if advice:
            self.speech.add(advice, time.monotonic())
            self._render_speech()
        elif not status["running"] and self.bubbles:
            self._hide_speech()
        if self.menu_requested.is_set():
            self.menu_requested.clear()
            left, _, _, bottom = win32gui.GetWindowRect(self.hwnd)
            self.root.after_idle(self._menu_at, left + _PET_WIDTH // 2, bottom - 17)
        self.root.after(150, self._poll)

    def _speech_tick(self):
        self.speech_frame = None
        self._render_speech()

    def _render_speech(self):
        now = time.monotonic()
        frames = self.speech.frames(now)
        live = {line for line, _, _ in frames}
        for line in self.bubbles.keys() - live:
            self.bubbles.pop(line).window.destroy()
        if not frames:
            self.canvas.itemconfigure(self.art, image=self.images["idle"])
            return
        for line, _, _ in frames:
            if line not in self.bubbles:
                self.bubbles[line] = _BubbleWindow(self, line.text)

        self.canvas.itemconfigure(self.art, image=self.images["speaking"])
        self.canvas.coords(self.art, _PET_WIDTH // 2, 2)
        pet = win32gui.GetWindowRect(self.hwnd)
        monitor = win32api.MonitorFromWindow(self.hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        work = win32api.GetMonitorInfo(monitor)["Work"]
        sizes = [self.bubbles[line].size for line, _, _ in frames]
        positions, on_left = stack_positions(pet, work, sizes)
        above_bottom = None
        for (line, opacity, rise), (x, y) in zip(frames, positions):
            above_bottom = self.bubbles[line].show(self, x, y, on_left, opacity, rise, now,
                                                   work_area=work, above_bottom=above_bottom)
        if self.speech_frame is None:
            self.speech_frame = self.root.after(_SPEECH_FRAME_MS, self._speech_tick)

    def _hide_speech(self):
        if self.speech_frame is not None:
            self.root.after_cancel(self.speech_frame)
            self.speech_frame = None
        self.speech.clear()
        self._render_speech()

    def _show_menu(self, event):
        self._menu_at(event.x_root, event.y_root)

    def _prepare(self):
        self._pass_clicks(True)
        self._call(self.backend.api_prepare)

    def _start(self):
        self._pass_clicks(True)
        self._call(self.backend.api_start, {})

    def _menu_at(self, x, y):
        if self.menu_open:
            return
        status = self.backend.desktop_pet_status()
        menu = self.menu
        menu.delete(0, "end")
        active = status["preparing"] or status["starting"] or status["running"]
        menu.add_command(label="准备对战", command=self._prepare,
                         state="disabled" if active else "normal")
        menu.add_command(label="开始对战", command=self._start,
                         state="normal" if status["prepared"] and not active else "disabled")
        menu.add_command(label="本局结束后停止",
                         command=lambda: self._call(self.backend.api_stop, {"mode": "after_game"}),
                         state="normal" if status["running"] and not status["stop_after_game"]
                         else "disabled")
        menu.add_command(label="立即停止", command=lambda: self._call(self.backend.api_stop, {}),
                         state="normal" if status["running"] else "disabled")
        if status["last_error"]:
            menu.add_command(label="查看错误", command=lambda: self._show_error(status["last_error"]))
        menu.add_separator()
        menu.add_command(label="设置", command=self._open_settings)
        menu.add_command(label="校准炉石窗口", command=lambda: self._call(self.backend.api_calibrate),
                         state="disabled" if active else "normal")
        menu.add_separator()
        menu.add_command(label="退出桌宠", accelerator="Ctrl+Alt+Q", command=self.root.quit)
        self.menu_open = True
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
            self.menu_open = False

    def _show_error(self, error, parent=None):
        messagebox.showerror(APP_NAME, error, parent=parent or self.root)

    def _call(self, action, *args, parent=None):
        try:
            result = action(*args)
        except Exception as exc:
            self._show_error(str(exc), parent=parent)
            return None
        if not result.get("ok"):
            self._show_error(result.get("error") or "操作失败。", parent=parent)
            return None
        return result

    def _open_settings(self):
        if self.settings is not None and self.settings.winfo_exists():
            self.settings.lift()
            return
        cfg = self.backend.load_config()
        dialog = self.settings = tk.Toplevel(self.root)
        settings_title = f"{APP_NAME} · 设置"
        dialog.title(settings_title)
        dialog.attributes("-topmost", True)
        dialog.resizable(False, False)
        panel = ttk.Frame(dialog, padding=20)
        panel.grid()
        name = tk.StringVar(dialog, cfg.get("name") or "")
        log_root = tk.StringVar(dialog, cfg.get("log_root") or "")
        api_key = tk.StringVar(dialog)
        key_source = self.backend.desktop_pet_api_key_source()
        key_status = tk.StringVar(dialog, {
            "windows": "已配置 · Windows 凭据管理器",
            "environment": "当前使用环境变量 DEEPSEEK_API_KEY。",
        }.get(key_source, "尚未配置密钥。"))

        def browse():
            folder = filedialog.askdirectory(parent=dialog, title="选择炉石 Logs 目录")
            if folder:
                log_root.set(folder)

        def save():
            result = self._call(self.backend.api_save_config,
                                {"name": name.get(), "log_root": log_root.get()}, parent=dialog)
            if result is not None:
                if warnings := result.get("warnings"):
                    messagebox.showwarning(settings_title, "\n".join(warnings), parent=dialog)
                dialog.destroy()

        def save_key(_event=None):
            value = api_key.get()
            api_key.set("")
            result = self._call(self.backend.desktop_pet_save_api_key, value, parent=dialog)
            if result is not None:
                key_status.set("密钥已保存。当前仍优先使用环境变量 DEEPSEEK_API_KEY。"
                               if result["source"] == "environment"
                               else "密钥已保存到 Windows 凭据管理器。")

        ttk.Label(panel, text="BattleTag（含 #编号）").grid(row=0, column=0, sticky="w")
        entry = ttk.Entry(panel, textvariable=name, width=45)
        entry.grid(row=1, column=0, sticky="ew", pady=(4, 14))
        ttk.Label(panel, text="炉石 Logs 目录").grid(row=2, column=0, sticky="w")
        ttk.Entry(panel, textvariable=log_root, width=45).grid(row=3, column=0, pady=(4, 16))
        ttk.Button(panel, text="浏览…", command=browse).grid(row=3, column=1, padx=(8, 0),
                                                            pady=(4, 16))
        ttk.Separator(panel).grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 12))
        ttk.Label(panel, text="云端 DeepSeek API 密钥").grid(row=5, column=0, sticky="w")
        key_entry = ttk.Entry(panel, textvariable=api_key, width=45, show="•")
        key_entry.grid(row=6, column=0, sticky="ew", pady=(4, 3))
        key_entry.bind("<Return>", save_key)
        ttk.Button(panel, text="保存密钥", command=save_key).grid(row=6, column=1, padx=(8, 0),
                                                               pady=(4, 3), sticky="ew")
        ttk.Label(panel, textvariable=key_status, wraplength=385).grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(0, 14))
        ttk.Button(panel, text="保存设置", command=save).grid(row=8, column=1, sticky="e")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        entry.focus_set()

    def _request_exit(self):
        # A Windows popup can hold the Tk event loop while it is open.
        if self.exit_requested.is_set():
            return
        self.exit_requested.set()
        Thread(target=self.backend.shutdown_desktop_pet, name="hs-pet-quit", daemon=True).start()

    def run(self):
        with ExitStack() as cleanup:
            cleanup.callback(self.root.destroy)
            for key, callback in ((_MENU_HOTKEY, self.menu_requested.set),
                                  (_EXIT_HOTKEY, self._request_exit)):
                cleanup.callback(keyboard.remove_hotkey, keyboard.add_hotkey(key, callback))
            self.root.mainloop()
