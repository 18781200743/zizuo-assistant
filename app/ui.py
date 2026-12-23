"""主界面：首页、抽卡、辅助工具、运行命令。"""

from __future__ import annotations

import copy
import csv
import os
import json
import queue
import subprocess
import sys
import threading
import time
import webbrowser
import tkinter as tk
from datetime import date, datetime, timedelta
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any, Dict, List

try:  # Windows 全局热键；macOS 上没有这个库，界面按钮照样能用
    import keyboard
except Exception:  # noqa: BLE001
    keyboard = None

from .config_store import (
    load_config,
    normalize_assist,
    save_config,
)
from .gacha_store import normalize_gacha
from .instance import (
    acquire_instance_lock,
    current_instance,
    data_root,
    default_port,
    default_stop_hotkey,
    launch_new_instance,
    log_event,
    release_instance_lock,
    saves_dir,
    window_title,
)
from .game_window import (
    SIZE_PRESETS,
    open_game_window,
    terminate_game_window,
)
from .cdp_click import find_page_ws
from .game_assist import GameAssist, load_mapping
from .treasure_script import (
    RUNTIME_JS as TREASURE_RUNTIME_JS,
    load_routes as load_treasure_routes,
    match_route as match_treasure_route,
)
from .instruction_library import (
    CATEGORY_ALL,
    FAST_GOLD_MONSTERS,
    FAST_GOLD_ROUTE,
    convert_to_coords,
    fast_gold_script,
    fast_meat_script,
    fast_wood_script,
    format_content,
    library_instructions,
    load_library,
    load_sync_presets,
    script_title,
)
from .instruction_runner import InstructionRunner
from .commands_store import SLOT_COUNT, load_slots, save_slots, set_slot, slot_label
from .command_recorder import CommandRecorder
from .build_info import APP_VERSION, dev_mode
from .gacha_cdp import GachaCdp
from .camp_official import CampOfficial, CampOfficialError, parse_conf

# 是否允许「用系统浏览器打开游戏」。
# 先关闭：浏览器里没有 9229 调试端口，辅助/抽卡注入不了。以后要恢复改成 True。
ENABLE_BROWSER_OPEN = False

# 抽卡固定目标名单（要保留的英雄）；界面可勾选，保存在 config 的 gacha_cdp.checked
# 参考工具「最大倍数招募」页面上的 19 个英雄（编号已按游戏内数据核对）
GACHA_POOL = [
    (84007, "敖丙"), (84008, "雅丽娜"), (84013, "乌瑟尔"), (84016, "卡卡西"),
    (84017, "达斯坦"), (84018, "杜康"), (85001, "李白"), (85002, "玛法里奥"),
    (82005, "莱特宁"), (83003, "王昭君"), (83027, "史矛革"), (83030, "卡尔"),
    (83031, "吉尔"), (84003, "亚瑟"), (84005, "缘壹"), (84009, "拉斐尔"),
    (84011, "谢必安"), (84014, "莉娜"), (84019, "甘道夫"),
]

# 品级（游戏 yx_mulu 里读出来的）：6 = 红，5 = 橙。红卡第一屏那 8 个
GACHA_QUALITY = {
    84007: 6, 84008: 6, 84013: 6, 84016: 6, 84017: 6, 84018: 6,
    85001: 6, 85002: 6,
    82005: 5, 83003: 5, 83027: 5, 83030: 5, 83031: 5,
    84003: 5, 84005: 5, 84009: 5, 84011: 5, 84014: 5, 84019: 5,
}

DEFAULT_FIXED_HEROES = [
    (84007, "敖丙"),
    (84008, "雅丽娜"),
    (84013, "乌瑟尔"),
    (84016, "卡卡西"),
    (84017, "达斯坦"),
    (84018, "杜康"),
    (85001, "李白"),
    (85002, "玛法里奥"),
    (84003, "亚瑟"),
    (84004, "阿狸"),
    (84005, "缘壹"),
    (84009, "拉斐尔"),
    (84011, "谢必安"),
    (84019, "甘道夫"),
    (83031, "吉尔"),
]
from .window_lock import lock_game_window, unlock_game_window

DEFAULT_GAME_URL = (
    "https://mprogram.boomegg.cn/box/game/wx77200645d1c7f35f/h5"
    "?appid=wx77200645d1c7f35f&game_platform=h5"
)


def _seconds_text(value: Any) -> str:
    """2.0 → '2'，0.5 → '0.5'。"""
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return "1"


# 视野（初始索敌）三档：参考工具里 0 = 关闭初始索敌，1 = 把半径放大到 1400
VISION_OFF = "关闭"
VISION_ZERO = "0 · 不让怪发现"
VISION_WIDE = "1 · 扩大索敌"
VISION_CHOICES = [VISION_OFF, VISION_ZERO, VISION_WIDE]


def _fmt_hp(value: Any) -> str:
    """血量显示：1.2亿 / 15.8万 / 3780。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "-"
    if number >= 1e8:
        return "%.1f亿" % (number / 1e8)
    if number >= 1e4:
        return "%.1f万" % (number / 1e4)
    return "%d" % number


def _vision_text(mode: Any) -> str:
    try:
        number = int(mode)
    except (TypeError, ValueError):
        return VISION_OFF
    return {0: VISION_ZERO, 1: VISION_WIDE}.get(number, VISION_OFF)


def _vision_mode(text: Any) -> int:
    """界面文字 → -1 关闭 / 0 不让怪发现 / 1 扩大索敌。"""
    value = str(text or "")
    if value.startswith("0"):
        return 0
    if value.startswith("1"):
        return 1
    return -1


class AppUI:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self._instance_lock = acquire_instance_lock()
        if self._instance_lock is None:
            number = current_instance()
            messagebox.showwarning(
                "实例已在运行",
                f"实例 {number} 已经在运行。\n"
                "需要多开请用首页「＋ 多开」，或双击 run2.bat / 运行 run.bat 2。",
                parent=self.root,
            )
            self.root.destroy()
            raise SystemExit(1)
        self.root.title(window_title() if current_instance() == 1 else f"{window_title()} 助手")
        _w, _h = 480, 760
        try:
            _sw = self.root.winfo_screenwidth()
            _sh = self.root.winfo_screenheight()
            _x = max(0, (_sw - _w) // 2)
            _y = max(0, (_sh - _h) // 3)
            self.root.geometry("%dx%d+%d+%d" % (_w, _h, _x, _y))
        except Exception:  # noqa: BLE001
            self.root.geometry("480x760")
        # 固定窗口大小：拉大后缩回来会错位，干脆不让拉伸
        self.root.resizable(False, False)
        self._apply_window_icon()

        self.config: Dict[str, Any] = load_config()
        # 配置写盘放到后台线程，避免点开关按钮时同步等磁盘/杀毒软件
        self._save_config_q: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        threading.Thread(target=self._config_saver_loop, daemon=True).start()
        # 后台线程只往队列里丢日志，由 UI 线程统一写进日志框（跨线程操作 Tk 会卡死/丢日志）
        self._log_queue: "queue.Queue[str]" = queue.Queue()
        # 运行命令页只显示指令日志，辅助状态日志单独走 _log_queue
        self._cmd_log_queue: "queue.Queue[str]" = queue.Queue()
        assist_cfg = normalize_assist(self.config.get("assist"))
        self.assist = GameAssist(
            self.append_log,
            port=int(assist_cfg.get("cdp_port") or default_port()),
        )
        self.assist.names = {
            "bossKeywords": assist_cfg.get("boss_keywords") or [],
            "bossIds": assist_cfg.get("boss_ids") or [],
        }
        for key, value in (assist_cfg.get("names") or {}).items():
            self.assist.names[key] = value
        self._hotkeys_bound = False
        self._game_proc = None
        self._assist_auto_started = False
        self.instruction_runner = InstructionRunner(
            lambda: getattr(self.assist, "bridge", None),
            log=self._instruction_log,
            on_step=self._on_instruction_step,
            on_finished=self._on_instruction_finished,
            on_slot=self._on_instruction_slot,
        )
        self._cmd_events: "queue.Queue[tuple]" = queue.Queue()
        self._convert_mode = False
        self._convert_source = ""
        self._convert_pending = None
        # 开发模式：源码运行显示开发功能；打包成 exe 默认隐藏（--dev / ZIZUO_DEV=1 可强制打开）
        self.dev_mode = dev_mode()
        self.card_vars: Dict[str, tk.BooleanVar] = {}
        self._frag_base: Dict[str, int] = {}
        self._gold_base = None

        self._init_dark_styles()
        self._build()
        try:
            self.root.after(150, self._pump_cmd_events)
        except tk.TclError:
            pass
        self.bind_hotkeys()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        # 开界面就自动接上游戏窗（参考工具那样：不用点「启动辅助」）
        self.root.after(1200, self._auto_connect_assist)

    def _setup_style(self) -> None:
        """统一配色和控件风格（白底 + 浅灰分隔 + 蓝色主按钮）。"""
        self.colors = {
            "page": "#ffffff",
            "card": "#ffffff",
            "line": "#e5e7eb",
            "text": "#111827",
            "sub": "#6b7280",
            "accent": "#2563eb",
            "soft": "#f3f4f6",
            "green": "#059669",
            "red": "#dc2626",
        }
        c = self.colors
        self.root.configure(bg=c["page"])
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=("Microsoft YaHei UI", 9), background=c["page"], foreground=c["text"])
        style.configure("TFrame", background=c["page"])
        style.configure("TLabelframe", background=c["card"], bordercolor=c["line"], relief="solid", borderwidth=1)
        style.configure(
            "TLabelframe.Label",
            background=c["card"],
            foreground="#4b5563",
            font=("Microsoft YaHei UI", 9, "bold"),
        )
        style.configure("TLabel", background=c["card"], foreground=c["text"])
        style.configure("TButton", padding=(10, 4))
        style.configure("Accent.TButton", background=c["accent"], foreground="#ffffff", padding=(14, 6))
        style.map(
            "Accent.TButton",
            background=[("active", "#1d4ed8"), ("pressed", "#1e40af"), ("disabled", "#93b4f5")],
            foreground=[("disabled", "#f3f4f6")],
        )
        style.configure("TEntry", padding=4)
        style.configure("TCheckbutton", background=c["card"])
        style.configure("TCombobox", padding=2)
        style.configure("TSeparator", background=c["line"])
        style.configure("Treeview", background=c["card"], fieldbackground=c["card"], rowheight=24)
        style.configure(
            "Home.TButton",
            font=("Microsoft YaHei UI", 14),
            padding=(0, 14),
        )

    DARK_PAGE = "#231e3d"
    DARK_CARD = "#16233c"
    DARK_LINE = "#2a3b5c"
    DARK_TXT = "#e6ebf5"
    DARK_SUB = "#9fb0c9"

    def _init_dark_styles(self) -> None:
        """深色控件样式（只给要用深色的页面套）。"""
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        dark, card, txt, sub, line = (
            self.DARK_PAGE, self.DARK_CARD, self.DARK_TXT, self.DARK_SUB, self.DARK_LINE,
        )
        style.configure("Dark.TFrame", background=dark)
        style.configure("Dark.TLabel", background=dark, foreground=txt)
        style.configure(
            "Dark.TLabelframe", background=dark, bordercolor=line, relief="solid", borderwidth=1
        )
        style.configure("Dark.TLabelframe.Label", background=dark, foreground="#8ecbff")
        style.configure(
            "Dark.TButton", background=card, foreground=txt, bordercolor=line,
            focusthickness=0, relief="flat", padding=(6, 3),
        )
        style.map("Dark.TButton", background=[("active", "#24365a")])
        style.configure(
            "Dark.Accent.TButton", background="#2f7fe8", foreground="#ffffff",
            bordercolor="#2f7fe8",
        )
        style.map("Dark.Accent.TButton", background=[("active", "#2568c7")])
        style.configure("Dark.TCheckbutton", background=dark, foreground=txt)
        style.map("Dark.TCheckbutton", background=[("active", dark)])
        style.configure(
            "Dark.TEntry", fieldbackground="#1b2a44", background="#1b2a44",
            foreground=txt, insertcolor=txt, bordercolor=line,
            lightcolor=line, darkcolor=line,
        )
        style.map(
            "Dark.TEntry",
            fieldbackground=[("disabled", "#16233c"), ("readonly", "#16233c")],
            foreground=[("disabled", sub)],
        )
        style.configure(
            "Dark.TCombobox", fieldbackground="#1b2a44", background="#1b2a44",
            foreground=txt, arrowcolor=txt, bordercolor=line,
            lightcolor=line, darkcolor=line,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", "#1b2a44")],
            background=[("readonly", "#1b2a44"), ("active", "#24365a")],
            foreground=[("readonly", txt)],
            selectbackground=[("readonly", "#1b2a44")],
            selectforeground=[("readonly", txt)],
            arrowcolor=[("readonly", txt)],
        )
        style.configure(
            "Dark.Vertical.TScrollbar", background="#24365a", troughcolor=dark,
            bordercolor=dark, arrowcolor=sub,
        )
        style.configure(
            "Dark.Horizontal.TScrollbar", background="#24365a", troughcolor=dark,
            bordercolor=dark, arrowcolor=sub,
        )
        style.configure("Dark.TPanedwindow", background=dark)
        style.configure("AssistBody.TFrame", background="#231e3d")

        # 白天（浅色）
        style.configure("Light.TFrame", background="#ffffff")
        style.configure("Light.TLabel", background="#ffffff", foreground="#1f2937")
        style.configure(
            "Light.TLabelframe", background="#ffffff", bordercolor="#dce3ee",
            relief="solid", borderwidth=1,
        )
        style.configure("Light.TLabelframe.Label", background="#ffffff", foreground="#1c4f9c")
        style.configure(
            "Light.TButton", background="#eef2f8", foreground="#1f2937",
            bordercolor="#c9d3e4", focusthickness=0, relief="flat", padding=(6, 3),
        )
        style.map("Light.TButton", background=[("active", "#e2e8f4")])
        style.configure(
            "Light.Accent.TButton", background="#2f7fe8", foreground="#ffffff",
            bordercolor="#2f7fe8",
        )
        style.map("Light.Accent.TButton", background=[("active", "#2568c7")])
        style.configure("Light.TCheckbutton", background="#ffffff", foreground="#1f2937")
        style.map("Light.TCheckbutton", background=[("active", "#ffffff")])
        style.configure(
            "Light.TEntry", fieldbackground="#f7f9fc", background="#f7f9fc",
            foreground="#1f2937", insertcolor="#1f2937", bordercolor="#c9d3e4",
            lightcolor="#c9d3e4", darkcolor="#c9d3e4",
        )
        style.configure(
            "Light.TCombobox", fieldbackground="#f7f9fc", background="#eef2f8",
            foreground="#1f2937", arrowcolor="#1f2937", bordercolor="#c9d3e4",
            lightcolor="#c9d3e4", darkcolor="#c9d3e4",
        )
        style.map(
            "Light.TCombobox",
            fieldbackground=[("readonly", "#f7f9fc")],
            foreground=[("readonly", "#1f2937")],
        )
        style.configure(
            "Light.Vertical.TScrollbar", background="#dfe6f2", troughcolor="#ffffff",
            bordercolor="#ffffff", arrowcolor="#5b6478",
        )
        style.configure(
            "Light.Horizontal.TScrollbar", background="#dfe6f2", troughcolor="#ffffff",
            bordercolor="#ffffff", arrowcolor="#5b6478",
        )
        style.configure("Light.TPanedwindow", background="#ffffff")

    _FG_TO_LIGHT = {
        "#9fb0c9": "#6b7280", "#4ade80": "#15803d", "#f87171": "#b91c1c",
        "#fbbf24": "#b45309", "#7cc4ff": "#1d4ed8", "#c7d4e8": "#374151",
        "#e6ebf5": "#1f2937", "#ffffff": "#1f2937", "#dbe4f5": "#374151",
    }

    def _retint(self, widget, light: bool) -> None:
        """把区块里写死的前景色换成当前主题的深浅色。"""
        for child in widget.winfo_children():
            cls = child.winfo_class()
            try:
                if cls in ("TLabel", "Label"):
                    key = "foreground" if cls == "TLabel" else "fg"
                    cur = str(child.cget(key) or "").lower()
                    if cur:
                        orig = getattr(child, "_orig_fg", None) or cur
                        child._orig_fg = orig
                        if light:
                            new = self._FG_TO_LIGHT.get(orig, orig)
                        else:
                            new = orig
                        child.configure(**{key: new})
                elif cls == "Listbox":
                    if light:
                        child.configure(
                            bg="#f7f9fc", fg="#1f2937",
                            selectbackground="#2f7fe8", selectforeground="#ffffff",
                        )
                    else:
                        child.configure(
                            bg="#1b2a44", fg="#e6ebf5",
                            selectbackground="#2f7fe8", selectforeground="#ffffff",
                        )
            except tk.TclError:
                pass
            self._retint(child, light)

    def _apply_page_theme(self, widget, light: bool) -> None:
        prefix = "Light." if light else "Dark."
        for child in widget.winfo_children():
            try:
                cls = child.winfo_class()
                if cls == "TScrollbar":
                    orient = str(child.cget("orient"))
                    child.configure(
                        style=prefix + ("Vertical.TScrollbar" if orient == "vertical" else "Horizontal.TScrollbar")
                    )
                elif cls == "TButton":
                    current = str(child.cget("style") or "")
                    child.configure(
                        style=prefix + ("Accent.TButton" if "Accent" in current else "TButton")
                    )
                elif cls in ("TFrame", "TLabel", "TLabelframe", "TCheckbutton",
                             "TEntry", "TCombobox", "TPanedwindow"):
                    child.configure(style=prefix + cls)
            except tk.TclError:
                pass
            self._apply_page_theme(child, light)

    def _apply_dark(self, widget) -> None:
        """把某个页面里所有 ttk 控件换成深色样式。"""
        for child in widget.winfo_children():
            try:
                cls = child.winfo_class()
                if cls == "TScrollbar":
                    orient = str(child.cget("orient"))
                    child.configure(
                        style="Dark.Vertical.TScrollbar"
                        if orient == "vertical"
                        else "Dark.Horizontal.TScrollbar"
                    )
                elif cls == "TButton":
                    current = str(child.cget("style") or "")
                    child.configure(
                        style="Dark.Accent.TButton" if "Accent" in current else "Dark.TButton"
                    )
                elif cls in ("TFrame", "TLabel", "TLabelframe", "TCheckbutton",
                             "TEntry", "TCombobox", "TPanedwindow"):
                    child.configure(style="Dark." + cls)
                elif cls == "Listbox":
                    child.configure(
                        bg="#1b2a44", fg=self.DARK_TXT,
                        selectbackground="#2f7fe8", selectforeground="#ffffff",
                    )
            except tk.TclError:
                pass
            self._apply_dark(child)

    def _build(self) -> None:
        self._setup_style()
        c = self.colors
        # 顶部标题
        head = tk.Frame(self.root, bg=c["page"])
        # head 不再显示（首页自己画标题）
        tk.Label(
            head,
            text="小太阳脚本",
            bg=c["page"],
            fg=c["text"],
            font=("Microsoft YaHei UI", 15, "bold"),
        ).pack(side=tk.LEFT)

        # 模式切换（胶囊样式）
        mode_bar = tk.Frame(self.root, bg=c["page"])
        # mode_bar 不再显示（导航在页面内）
        self.mode_var = tk.StringVar(value="home")
        self._mode_btn_home = tk.Button(
            mode_bar,
            text="首页",
            relief=tk.FLAT,
            bd=0,
            padx=9,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
            command=lambda: self._switch_mode("home"),
        )
        self._mode_btn_home.pack(side=tk.LEFT)

        self._mode_btn_gacha = tk.Button(
            mode_bar,
            text="抽卡",
            relief=tk.FLAT,
            bd=0,
            padx=9,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
            command=lambda: self._switch_mode("gacha"),
        )
        self._mode_btn_gacha.pack(side=tk.LEFT)
        self._mode_btn_assist = tk.Button(
            mode_bar,
            text="功能",
            relief=tk.FLAT,
            bd=0,
            padx=9,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
            command=lambda: self._switch_mode("assist"),
        )
        self._mode_btn_assist.pack(side=tk.LEFT, padx=(6, 0))
        self._mode_btn_commands = tk.Button(
            mode_bar,
            text="运行命令",
            relief=tk.FLAT,
            bd=0,
            padx=9,
            pady=5,
            font=("Microsoft YaHei UI", 9, "bold"),
            command=lambda: self._switch_mode("commands"),
        )
        self._mode_btn_commands.pack(side=tk.LEFT, padx=(6, 0))
        # 分隔线也不显示

        # 窗口参数：变量始终创建（保存/读取要用），控件只在开发模式显示
        self.window_var = tk.StringVar(
            value=self.config.get("target_window_title") or window_title()
        )
        self.width_var = tk.StringVar(value=str(self.config.get("game_width", 390)))
        self.height_var = tk.StringVar(value=str(self.config.get("game_height", 844)))
        self.preset_var = tk.StringVar(value="常见 390x844")
        self.interval_var = tk.StringVar(value=str(self.config.get("loop_interval_ms", 800)))

        # 开发用的窗口标题/尺寸行不再显示（首页已有「打开游戏窗口」）
        if False:
            pass

        self._content = ttk.Frame(self.root)
        self._content.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        self._page_gacha = ttk.Frame(self._content, padding=4)
        self._page_assist = ttk.Frame(self._content, padding=4)
        self._page_commands = ttk.Frame(self._content, padding=4)
        self._page_play = ttk.Frame(self._content, padding=4)
        self._page_home = tk.Frame(self._content, bg="#f3f5f9")
        self._scroll_canvases: Dict[str, tk.Canvas] = {}
        # 存档脚本功能暂时隐藏（后续重写），页面仍构建但默认不显示
        self._build_gacha_tab(self._make_scroll(self._page_gacha, "gacha", fit_width=True))
        self._page_assist.configure(style="Dark.TFrame")
        self._build_assist_tab(
            self._make_scroll(self._page_assist, "assist", bg=self.DARK_PAGE)
        )
        # 构建完后按当前主题（默认白天）套用配色
        self.root.after(60, self._apply_assist_theme)
        self._build_commands_tab(self._page_commands)
        self._build_play_tab(self._page_play)
        self._build_home_tab(self._page_home)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self._switch_mode("home")

        # 日志框：运行命令页里有
        if not hasattr(self, "log"):
            self.log = None

        self.root.after(200, self._tick_cursor)

    def _apply_window_icon(self) -> None:
        """窗口/任务栏图标：Windows 用 ico，其它平台退回 png。"""
        try:
            ico = os.path.join(self.ASSET_DIR, "sunny.ico")
            png = os.path.join(self.ASSET_DIR, "sunny.png")
            if os.name == "nt" and os.path.exists(ico):
                self.root.iconbitmap(default=ico)
                return
            if os.path.exists(png):
                self._window_icon_photo = tk.PhotoImage(file=png)
                self.root.iconphoto(True, self._window_icon_photo)
        except Exception:  # noqa: BLE001
            pass

    def _switch_mode(self, mode: str) -> None:
        self.mode_var.set(mode)
        pages = {
            "home": self._page_home,
            "gacha": self._page_gacha,
            "assist": self._page_assist,
            "commands": self._page_commands,
            "play": self._page_play,
        }
        buttons = {
            "home": self._mode_btn_home,
            "gacha": self._mode_btn_gacha,
            "assist": self._mode_btn_assist,
            "commands": self._mode_btn_commands,
        }
        for name, page in pages.items():
            if name == mode:
                page.pack(fill=tk.BOTH, expand=True)
            else:
                page.pack_forget()
        c = getattr(self, "colors", {}) or {}
        accent = c.get("accent", "#2563eb")
        soft = c.get("soft", "#f3f4f6")
        text = c.get("text", "#111827")
        for name, button in buttons.items():
            if name == mode:
                button.configure(bg=accent, fg="#ffffff", activebackground=accent, activeforeground="#ffffff")
            else:
                button.configure(bg=soft, fg=text, activebackground="#e5e7eb", activeforeground=text)
        if mode == "gacha":
            pass
        elif mode == "assist":
            self._update_assist_labels()
        if mode == "home":
            try:
                self.root.after_idle(self._draw_home)
            except Exception:  # noqa: BLE001
                pass

    def _make_scroll(
        self, parent: ttk.Frame, key: str, bg: str = "#ffffff", frame_style: str = "",
        fit_width: bool = False,
    ) -> ttk.Frame:
        """给页面套一个可滚动容器，返回里面真正放内容的 frame。"""
        canvas = tk.Canvas(parent, highlightthickness=0, bd=0, bg=bg)
        sb = ttk.Scrollbar(parent, orient=tk.VERTICAL, command=canvas.yview)
        hb = ttk.Scrollbar(parent, orient=tk.HORIZONTAL, command=canvas.xview)
        inner = ttk.Frame(canvas, style=frame_style) if frame_style else ttk.Frame(canvas)

        shown = {"v": True, "h": False}

        def _sync(_e=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            # fit_width：内容永远跟窗口同宽（抽卡页在 Mac 上字号偏宽时，
            # 否则整页会被撑宽，右边按钮直接跑到窗口外）。
            width = canvas.winfo_width() if fit_width else max(
                canvas.winfo_width(), inner.winfo_reqwidth())
            canvas.itemconfigure(win, width=width)
            # 内容比窗口矮时铺满，避免底部留一大片空白
            height = max(inner.winfo_reqheight(), canvas.winfo_height())
            canvas.itemconfigure(win, height=height)
            try:
                # 滚动条只在放不下时才出现，能放下就收起来
                need_v = inner.winfo_reqheight() > canvas.winfo_height() + 1
                if need_v != shown["v"]:
                    shown["v"] = need_v
                    if need_v:
                        sb.pack(side=tk.RIGHT, fill=tk.Y)
                    else:
                        sb.pack_forget()
                need_h = (not fit_width) and (
                    inner.winfo_reqwidth() > canvas.winfo_width() + 1)
                if need_h != shown["h"]:
                    shown["h"] = need_h
                    if need_h:
                        hb.pack(side=tk.BOTTOM, fill=tk.X)
                    else:
                        hb.pack_forget()
            except Exception:  # noqa: BLE001
                pass

        inner.bind("<Configure>", _sync)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind("<Configure>", _sync)
        canvas.configure(yscrollcommand=sb.set, xscrollcommand=hb.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._scroll_canvases[key] = canvas
        return inner

    def _on_mousewheel(self, event) -> None:
        """滚轮滚动当前页面（抽卡页的英雄列表自己滚动，不拦）。"""
        w = getattr(event, "widget", None)
        if w is getattr(self, "_gacha_hero_canvas", None):
            return
        canvases = getattr(self, "_scroll_canvases", {}) or {}
        if not canvases:
            return
        canvas = canvases.get(self.mode_var.get()) if hasattr(self, "mode_var") else None
        if canvas is None:
            canvas = next(iter(canvases.values()))
        try:
            canvas.yview_scroll(-1 if getattr(event, "delta", 0) > 0 else 1, "units")
        except Exception:  # noqa: BLE001
            pass

    def _card(self, parent, title: str, pady=(0, 8)):
        """统一的卡片容器。"""
        card = ttk.LabelFrame(parent, text=title, padding=8)
        card.pack(fill=tk.X, pady=pady)
        card.columnconfigure(4, weight=1)
        return card

    def _build_gacha_tab(self, parent: ttk.Frame) -> None:
        nav = ttk.Frame(parent)
        nav.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(nav, text="‹ 返回首页", command=lambda: self._switch_mode("home")).pack(side=tk.LEFT)
        ttk.Button(nav, text="辅助工具", command=lambda: self._switch_mode("assist")).pack(side=tk.RIGHT)

        gacha = normalize_gacha(self.config.get("gacha"))

        # ---------- 变量 ----------
        self.gacha_cdp_targets_var = tk.StringVar(value=str(gacha.get("cdp_targets", "")))
        self.gacha_cdp_red_var = tk.BooleanVar(value=False)
        self.gacha_cdp_max_var = tk.StringVar(value=str(gacha.get("cdp_max_draws", 0)))
        self.gacha_cdp_delay_var = tk.StringVar(value=str(gacha.get("cdp_delay_ms", 1200)))
        # 不刷新候选池、红不算目标（界面上不再提供开关）
        self.gacha_cdp_refresh_var = tk.BooleanVar(value=False)
        self.gacha_cdp_green_var = tk.StringVar(value=str(gacha.get("cdp_max_green", 0)))
        # 固定「有目标就用最大倍率抽」「抽中也放弃，一直抽」
        self.gacha_cdp_maxbet_var = tk.BooleanVar(value=True)
        self.gacha_cdp_abandon_var = tk.BooleanVar(value=True)
        self.gacha_turbo_var = tk.BooleanVar(value=bool(gacha.get("cdp_turbo")))
        self.gacha_pool_var = tk.StringVar(value="当前候选：未读取（打开招募面板后开始抽卡会自动读取）")
        self.gacha_records_var = tk.StringVar(value="抽中：尚未出货")
        self.gacha_cdp_status = tk.StringVar(value="打开酒馆/招募界面，再点「开始招募」")

        page_bg = "#ffffff"
        card_bg = "#f6f8fa"
        line = "#dde3ea"
        sub = "#6b7280"

        # ---------- 标题 ----------
        head = tk.Frame(parent, bg=page_bg)
        head.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            head, text="英雄招募", bg=page_bg, fg="#111827",
            font=("Microsoft YaHei UI", 13, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            head, text="开始招募时自动打开招募界面", bg=page_bg, fg=sub,
            font=("Microsoft YaHei UI", 8),
        ).pack(side=tk.LEFT, padx=(8, 0))

        # ---------- 设置卡 ----------
        cfg_card = tk.Frame(parent, bg=card_bg, highlightbackground=line, highlightthickness=1)
        cfg_card.pack(fill=tk.X, pady=(0, 8))

        row_a = tk.Frame(cfg_card, bg=card_bg)
        row_a.pack(fill=tk.X, padx=10, pady=(10, 6))
        tk.Label(row_a, text="抽奖次数", bg=card_bg, fg="#374151").pack(side=tk.LEFT)
        tk.Entry(
            row_a, textvariable=self.gacha_cdp_max_var, width=5, justify="center",
            relief=tk.FLAT, bg="#ffffff", fg="#111827", highlightbackground=line,
            highlightthickness=1, insertbackground="#111827",
        ).pack(side=tk.LEFT, padx=(6, 4), ipady=3)
        tk.Label(row_a, text="0 为无限", bg=card_bg, fg=sub).pack(side=tk.LEFT)

        # Mac 字体偏宽，设置项拆成多行，避免整行超出窗口宽度
        row_b = tk.Frame(cfg_card, bg=card_bg)
        row_b.pack(fill=tk.X, padx=10, pady=(0, 6))
        tk.Label(row_b, text="绿钻消耗", bg=card_bg, fg="#374151").pack(side=tk.LEFT)
        tk.Entry(
            row_b, textvariable=self.gacha_cdp_green_var, width=5, justify="center",
            relief=tk.FLAT, bg="#ffffff", fg="#111827", highlightbackground=line,
            highlightthickness=1, insertbackground="#111827",
        ).pack(side=tk.LEFT, padx=(6, 4), ipady=3)
        tk.Label(row_b, text="0 为不花", bg=card_bg, fg=sub).pack(side=tk.LEFT)

        row_c = tk.Frame(cfg_card, bg=card_bg)
        row_c.pack(fill=tk.X, padx=10, pady=(0, 10))
        tk.Label(row_c, text="每次间隔", bg=card_bg, fg="#374151").pack(side=tk.LEFT)
        tk.Entry(
            row_c, textvariable=self.gacha_cdp_delay_var, width=6, justify="center",
            relief=tk.FLAT, bg="#ffffff", fg="#111827", highlightbackground=line,
            highlightthickness=1, insertbackground="#111827",
        ).pack(side=tk.LEFT, padx=(6, 4), ipady=3)
        tk.Label(
            row_c, text="毫秒（普通最低 300，极速最低 20）", bg=card_bg, fg=sub,
        ).pack(side=tk.LEFT)


        # ---------- 统计卡 ----------
        stat_card = tk.Frame(parent, bg=card_bg, highlightbackground=line, highlightthickness=1)
        stat_card.pack(fill=tk.X, pady=(0, 8))

        stat_left = tk.Frame(stat_card, bg=card_bg)
        stat_left.pack(fill=tk.X, padx=10, pady=(8, 4))
        self.gacha_stat_draws_var = tk.StringVar(value="0")
        self.gacha_stat_red_var = tk.StringVar(value="0")
        self.gacha_stat_cost_var = tk.StringVar(value="0")
        self.gacha_stat_green_var = tk.StringVar(value="0")
        self.gacha_stat_time_var = tk.StringVar(value="0:00")
        stat_rows = [
            ("总次数", self.gacha_stat_draws_var, "红出现", self.gacha_stat_red_var),
            ("总消耗", self.gacha_stat_cost_var, "绿钻消耗", self.gacha_stat_green_var),
        ]
        for r, (l1, v1, l2, v2) in enumerate(stat_rows):
            tk.Label(stat_left, text=l1, bg=card_bg, fg=sub).grid(row=r, column=0, sticky="w", pady=1)
            tk.Label(
                stat_left, textvariable=v1, bg=card_bg, fg="#111827",
                font=("Microsoft YaHei UI", 10, "bold"),
            ).grid(row=r, column=1, sticky="w", padx=(4, 18))
            tk.Label(stat_left, text=l2, bg=card_bg, fg=sub).grid(row=r, column=2, sticky="w")
            tk.Label(
                stat_left, textvariable=v2, bg=card_bg, fg="#111827",
                font=("Microsoft YaHei UI", 10, "bold"),
            ).grid(row=r, column=3, sticky="w", padx=(4, 0))
        tk.Label(stat_left, text="总时间", bg=card_bg, fg=sub).grid(row=2, column=0, sticky="w", pady=1)
        tk.Label(
            stat_left, textvariable=self.gacha_stat_time_var, bg=card_bg, fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).grid(row=2, column=1, sticky="w", padx=(4, 0))

        # 按钮单独一行，避免 Mac 上被统计区挤到窗口外
        btns = tk.Frame(stat_card, bg=card_bg)
        btns.pack(fill=tk.X, padx=10, pady=(0, 8))
        tk.Button(
            btns, text="清空", command=self.clear_gacha_stats, relief=tk.FLAT, bd=0,
            bg="#e9edf2", fg="#374151", activebackground="#dfe4ea",
            font=("Microsoft YaHei UI", 10), padx=14, pady=9, cursor="hand2",
        ).pack(side=tk.LEFT)
        self.gacha_turbo_btn = tk.Button(
            btns, text="极速模式", command=self.toggle_gacha_turbo, relief=tk.FLAT, bd=0,
            bg="#fff3e0", fg="#b45309", activebackground="#ffe8c7",
            font=("Microsoft YaHei UI", 10, "bold"), padx=12, pady=9, cursor="hand2",
        )
        self.gacha_turbo_btn.pack(side=tk.LEFT, padx=(8, 0))
        self._sync_gacha_turbo_btn()
        self.gacha_cdp_btn = tk.Button(
            btns, text="开始招募", command=self.toggle_gacha_cdp, relief=tk.FLAT, bd=0,
            bg="#2f9e5f", fg="#ffffff", activebackground="#26864f", activeforeground="#ffffff",
            font=("Microsoft YaHei UI", 10, "bold"), padx=16, pady=9, cursor="hand2",
        )
        self.gacha_cdp_btn.pack(side=tk.LEFT, padx=(8, 0))

        # 状态 + 名单按钮同一行，省高度
        line2 = tk.Frame(parent, bg=page_bg)
        line2.pack(fill=tk.X, pady=(0, 6))
        # 先给右侧按钮留位置，再让状态文字吃剩余宽度（否则窄窗口按钮会被挤掉）
        for text, cmd in (
            ("重载", self.reload_gacha_heroes),
            ("全不选", lambda: self._set_all_heroes(False)),
            ("全选", lambda: self._set_all_heroes(True)),
        ):
            tk.Button(
                line2, text=text, command=cmd, relief=tk.FLAT, bd=0,
                bg="#eef1f6", fg="#374151", activebackground="#e2e8f0",
                font=("Microsoft YaHei UI", 8), padx=8, pady=2, cursor="hand2",
            ).pack(side=tk.RIGHT, padx=(4, 0))
        tk.Label(
            line2, textvariable=self.gacha_cdp_status, bg=page_bg, fg="#555",
            anchor="w", justify=tk.LEFT,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)

        # ---------- 英雄列表 ----------
        head2 = tk.Frame(parent, bg=page_bg)
        head2.pack(fill=tk.X)
        self.gacha_hero_count = tk.StringVar(value="最大倍数招募（已选 0）")
        tk.Label(
            head2, text="出现 / 中 / 碎片（红=品级6+）", bg=page_bg, fg=sub
        ).pack(side=tk.RIGHT)
        tk.Label(
            head2, textvariable=self.gacha_hero_count, bg=page_bg, fg="#111827",
            font=("Microsoft YaHei UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        holder = tk.Frame(parent, bg=page_bg)
        holder.pack(fill=tk.BOTH, expand=True)
        self._gacha_hero_canvas = tk.Canvas(
            holder, height=88, width=300, highlightthickness=0, bd=0, bg=page_bg
        )
        hero_sb = ttk.Scrollbar(holder, orient=tk.VERTICAL, command=self._gacha_hero_canvas.yview)
        self._gacha_hero_inner = tk.Frame(self._gacha_hero_canvas, bg=page_bg)
        self._gacha_hero_inner.columnconfigure(0, weight=1)
        self._gacha_hero_inner.columnconfigure(1, weight=1)
        win_id = self._gacha_hero_canvas.create_window(
            (0, 0), window=self._gacha_hero_inner, anchor="nw"
        )
        self._gacha_hero_canvas.configure(yscrollcommand=hero_sb.set)

        hero_shown = {"v": True}

        def _sync_hero(_e=None):
            # 两列铺满宽度；名单能一屏放完就不要滚动条
            try:
                self._gacha_hero_canvas.configure(
                    scrollregion=self._gacha_hero_canvas.bbox("all")
                )
                self._gacha_hero_canvas.itemconfigure(
                    win_id, width=self._gacha_hero_canvas.winfo_width()
                )
                need = (
                    self._gacha_hero_inner.winfo_reqheight()
                    > self._gacha_hero_canvas.winfo_height() + 1
                )
                if need != hero_shown["v"]:
                    hero_shown["v"] = need
                    if need:
                        hero_sb.pack(side=tk.RIGHT, fill=tk.Y)
                    else:
                        hero_sb.pack_forget()
            except tk.TclError:
                pass

        self._gacha_hero_inner.bind("<Configure>", _sync_hero, add="+")
        self._gacha_hero_canvas.bind("<Configure>", _sync_hero)
        self._gacha_hero_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        hero_sb.pack(side=tk.RIGHT, fill=tk.Y)

        self._gacha_hero_vars: Dict[int, tk.BooleanVar] = {}
        self._gacha_hero_counter_vars: Dict[int, tk.StringVar] = {}
        self._hero_name_cache: Dict[int, str] = {}
        self._gacha_running = False
        self._gacha_start_ts = None

        self.card_vars: Dict[str, tk.BooleanVar] = {}

        self.reload_gacha_heroes()

    # ---------------- 游戏辅助 ----------------
    # ------------------------------------------------------------ 首页（深色）

    BG_TOP = "#0b1220"
    BG_BOTTOM = "#182540"
    BANNER_TOP = "#0a2f66"
    BANNER_BOTTOM = "#2b8ae6"
    CARD_BG = "#16233c"
    CARD_LINE = "#2a3b5c"
    TXT = "#e6ebf5"
    SUB = "#9fb0c9"

    @staticmethod
    def _round_points(x0: float, y0: float, x1: float, y1: float, r: float):
        """圆角矩形的顶点（用折线近似）。"""
        import math

        r = max(1.0, min(r, (x1 - x0) / 2, (y1 - y0) / 2))
        pts = []
        for cx, cy, start_deg in (
            (x1 - r, y0 + r, -90),
            (x1 - r, y1 - r, 0),
            (x0 + r, y1 - r, 90),
            (x0 + r, y0 + r, 180),
        ):
            for i in range(7):
                a = math.radians(start_deg + 90.0 * i / 6)
                pts.extend((cx + r * math.cos(a), cy + r * math.sin(a)))
        return pts

    @staticmethod
    def _vgrad(canvas: tk.Canvas, x0, y0, x1, y1, top: str, bottom: str) -> None:
        steps = max(2, int(y1 - y0))
        c1 = canvas.winfo_rgb(top)
        c2 = canvas.winfo_rgb(bottom)
        for i in range(steps):
            t = i / float(steps - 1)
            r = int(c1[0] + (c2[0] - c1[0]) * t) >> 8
            g = int(c1[1] + (c2[1] - c1[1]) * t) >> 8
            b = int(c1[2] + (c2[2] - c1[2]) * t) >> 8
            canvas.create_line(x0, y0 + i, x1, y0 + i, fill="#%02x%02x%02x" % (r, g, b))

    ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

    # 首页按参考图（1152x2048）的比例排版
    HOME_W, HOME_H = 1152.0, 2048.0

    def _home_bg_custom_path(self):
        try:
            ui = self.config.get("ui") or {}
            path = str(ui.get("bg_image") or "").strip()
        except Exception:  # noqa: BLE001
            return ""
        return path if path and os.path.exists(path) else ""

    def _home_bg(self, w: int, h: int):
        """整页背景：自定义图片优先，否则内置原画；按尺寸缓存。"""
        custom = self._home_bg_custom_path()
        key = (int(w), int(h), custom)
        if getattr(self, "_home_bg_key", None) == key:
            return getattr(self, "_home_bg_photo", None)
        photo = None
        try:
            from PIL import Image, ImageEnhance, ImageTk

            if custom:
                im = Image.open(custom).convert("RGB")
                tw, th = max(1, int(w)), max(1, int(h))
                src_w, src_h = im.size
                scale = max(tw / src_w, th / src_h)
                nw, nh = max(1, int(src_w * scale + 0.5)), max(1, int(src_h * scale + 0.5))
                im = im.resize((nw, nh), Image.LANCZOS)
                left = max(0, (nw - tw) // 2)
                top = max(0, (nh - th) // 2)
                im = im.crop((left, top, left + tw, top + th))
                im = ImageEnhance.Brightness(im).enhance(0.62)
                self._home_bg_pil = im
                photo = ImageTk.PhotoImage(im)
            else:
                for name in ("home_bg.jpg", "home_bg.png"):
                    path = os.path.join(self.ASSET_DIR, name)
                    if not os.path.exists(path):
                        continue
                    im = Image.open(path).convert("RGB")
                    im = im.resize((max(1, int(w)), max(1, int(h))), Image.LANCZOS)
                    self._home_bg_pil = im
                    photo = ImageTk.PhotoImage(im)
                    break
        except Exception:  # noqa: BLE001
            photo = None
        self._home_bg_key = key
        self._home_bg_photo = photo
        return photo

    def _frosted(self, w: int, h: int, box, tint, alpha: float, radius: float, key: str):
        """从背景裁一块做磨砂玻璃卡片（圆角），按尺寸缓存。"""
        cache = getattr(self, "_frosted_cache", {})
        ck = (key, int(w), int(h), tuple(int(v) for v in box))
        if ck in cache:
            return cache[ck]
        photo = None
        try:
            from PIL import Image, ImageDraw, ImageFilter, ImageTk

            bg = getattr(self, "_home_bg_pil", None)
            if bg is None:
                return None
            x0, y0, x1, y1 = [int(round(v)) for v in box]
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(bg.width, x1), min(bg.height, y1)
            if x1 - x0 < 4 or y1 - y0 < 4:
                return None
            card = bg.crop((x0, y0, x1, y1)).filter(ImageFilter.GaussianBlur(8))
            veil = Image.new("RGB", card.size, tint)
            card = Image.blend(card, veil, alpha).convert("RGBA")
            mask = Image.new("L", card.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, 0, card.width - 1, card.height - 1], radius=int(radius), fill=255
            )
            card.putalpha(mask)
            photo = ImageTk.PhotoImage(card)
        except Exception:  # noqa: BLE001
            photo = None
        cache[ck] = photo
        self._frosted_cache = cache
        return photo

    @staticmethod
    def _offset_polygon(pts, d):
        """把凸多边形向内收缩 d（用于双描边的内框）。"""
        import math

        n = len(pts)
        cx = sum(p[0] for p in pts) / n
        cy = sum(p[1] for p in pts) / n
        lines = []
        for i in range(n):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % n]
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy) or 1
            nx, ny = -dy / length, dx / length
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            if (mx + nx - cx) ** 2 + (my + ny - cy) ** 2 > (mx - cx) ** 2 + (my - cy) ** 2:
                nx, ny = -nx, -ny
            lines.append(((x1 + nx * d, y1 + ny * d), (x2 + nx * d, y2 + ny * d)))
        out = []
        for i in range(n):
            (ax, ay), (bx, by) = lines[i - 1]
            (cx1, cy1), (dx1, dy1) = lines[i]
            den = (ax - bx) * (cy1 - dy1) - (ay - by) * (cx1 - dx1)
            if abs(den) < 1e-6:
                out.append((bx, by))
                continue
            t = ((ax - cx1) * (cy1 - dy1) - (ay - cy1) * (cx1 - dx1)) / den
            out.append((ax + (bx - ax) * t, ay + (by - ay) * t))
        return out

    def _hex_photo(self, hexw: int, hexh: int):
        """辅助工具按钮：直接使用设计好的图标（app/assets/hex_button.png）。"""
        cache = getattr(self, "_hex_cache", {})
        key = (int(hexw), int(hexh))
        if key in cache:
            return cache[key]
        result = None
        try:
            from PIL import Image, ImageTk

            base = getattr(self, "_hex_button_src", None)
            if base is None:
                base = Image.open(os.path.join(self.ASSET_DIR, "hex_button.png")).convert("RGBA")
                self._hex_button_src = base
            img = base.resize((max(1, int(hexw)), max(1, int(hexh))), Image.LANCZOS)
            result = (ImageTk.PhotoImage(img), 0, 0)
        except Exception:  # noqa: BLE001
            result = None
        cache[key] = result
        self._hex_cache = cache
        return result
    def _build_home_tab(self, parent: tk.Frame) -> None:
        """首页：原画背景 + 卡片 + 发光按钮。"""
        parent.configure(bg=self.BG_TOP)
        canvas = tk.Canvas(parent, highlightthickness=0, bd=0, bg=self.BG_TOP)
        canvas.pack(fill=tk.BOTH, expand=True)
        self._home_canvas = canvas
        self.home_status_var = tk.StringVar(value="未打开（点下面「打开游戏窗口」）")
        self.home_status_var.trace_add("write", lambda *_a: self._sync_home_status())
        canvas.bind("<Configure>", lambda _e: self._draw_home())
        parent.after(30, self._draw_home)

    def _sync_home_status(self) -> None:
        item = getattr(self, "_home_status_item", None)
        canvas = getattr(self, "_home_canvas", None)
        if not item or canvas is None:
            return
        try:
            canvas.itemconfigure(item, text=self.home_status_var.get())
        except tk.TclError:
            pass

    def _draw_home(self) -> None:
        c = getattr(self, "_home_canvas", None)
        if c is None:
            return
        try:
            w = c.winfo_width()
            h = c.winfo_height()
        except tk.TclError:
            return
        if w <= 2 or h <= 2:
            return

        c.delete("all")
        ui_font = "Microsoft YaHei UI"

        def sx(v: float) -> float:
            return v * w / self.HOME_W

        def sy(v: float) -> float:
            return v * h / self.HOME_H

        # ---------- 背景原画 ----------
        photo = self._home_bg(w, h)
        if photo is not None:
            c.create_image(0, 0, image=photo, anchor="nw")
        else:
            self._vgrad(c, 0, 0, w, h, "#241b47", "#182742")

        card_bg = "#f3f5fb"
        card_line = "#e2e8f4"
        dark_txt = "#1f2937"
        sub_txt = "#4b5768"

        # ---------- 标题 ----------
        c.create_text(
            sx(52), sy(243), anchor="w", text="小太阳脚本",
            fill="#ffffff", font=(ui_font, 19, "bold"),
        )
        subtitle = "小太阳脚本 · 电脑版"
        if current_instance() > 1:
            subtitle += f" · 多开实例 {current_instance()}"
        c.create_text(
            sx(52), sy(332), anchor="w", text=subtitle,
            fill="#dbe3f5", font=(ui_font, 9),
        )

        # ---------- 本机游戏卡片 ----------
        x0, y0, x1, y1 = sx(50), sy(510), sx(1105), sy(1085)
        card_img = self._frosted(
            w, h, (x0, y0, x1, y1), "#ffffff", 0.85, sx(30), "card"
        )
        if card_img is not None:
            c.create_image(x0, y0, image=card_img, anchor="nw")
        else:
            c.create_polygon(
                self._round_points(x0, y0, x1, y1, sx(30)),
                fill=card_bg, outline=card_line,
            )
        c.create_polygon(
            self._round_points(x0, y0, x1, y1, sx(30)),
            fill="", outline=card_line,
        )
        c.create_text(
            sx(84), sy(577), anchor="w", text="本机游戏",
            fill=dark_txt, font=(ui_font, 13, "bold"),
        )
        self._home_status_item = c.create_text(
            sx(84), sy(648), anchor="nw", text=self.home_status_var.get(),
            fill="#26303f", width=x1 - sx(130), font=(ui_font, 12), justify="left",
        )
        instance_no = current_instance()
        instance_port = int(getattr(self.assist.bridge, "port", default_port()))
        stop_hotkey = str(
            self.config.get("hotkey_stop") or default_stop_hotkey()
        ).strip().upper()
        c.create_text(
            sx(84), sy(790), anchor="w",
            text=f"实例 {instance_no} · 端口 {instance_port} · 停止热键 {stop_hotkey}",
            fill=sub_txt, font=(ui_font, 9),
        )

        # 多开按钮（卡片右上角）
        mx0, mx1 = sx(850), sx(1055)
        my0, my1 = sy(545), sy(625)
        c.create_polygon(
            self._round_points(mx0, my0, mx1, my1, sx(16)),
            fill="#eaf2ff", outline="#b9d4ff", tags=("home_multi",),
        )
        c.create_text(
            (mx0 + mx1) / 2, (my0 + my1) / 2, text="＋ 多开",
            fill="#1c4f9c", font=(ui_font, 10, "bold"), tags=("home_multi",),
        )
        c.tag_bind("home_multi", "<Button-1>", lambda _e: self.launch_new_instance_ui())
        c.tag_bind("home_multi", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("home_multi", "<Leave>", lambda _e: c.configure(cursor=""))

        # 两个按钮
        by0, by1 = sy(925), sy(1000)
        bx0, bx1 = sx(95), sx(570)
        cx0, cx1 = sx(610), sx(1050)
        c.create_polygon(
            self._round_points(bx0, by0, bx1, by1, (by1 - by0) / 2),
            fill="#2f7fe8", outline="#8fc7ff", width=1, tags=("home_open",),
        )
        c.create_text(
            (bx0 + bx1) / 2, (by0 + by1) / 2, text="打开游戏窗口", fill="#ffffff",
            font=(ui_font, 11, "bold"), tags=("home_open",),
        )
        c.create_polygon(
            self._round_points(cx0, by0, cx1, by1, (by1 - by0) / 2),
            fill="#eef2f9", outline="#c8d3e5", tags=("home_reconnect",),
        )
        c.create_text(
            (cx0 + cx1) / 2, (by0 + by1) / 2, text="重新连接", fill="#374151",
            font=(ui_font, 11), tags=("home_reconnect",),
        )
        for tag in ("home_open", "home_reconnect"):
            c.tag_bind(tag, "<Enter>", lambda _e: c.configure(cursor="hand2"))
            c.tag_bind(tag, "<Leave>", lambda _e: c.configure(cursor=""))
        c.tag_bind("home_open", "<Button-1>", lambda _e: self.ask_open_game())
        c.tag_bind("home_reconnect", "<Button-1>", lambda _e: self.reconnect_assist())

        # ---------- 关于 ----------
        ax0, ay0, ax1, ay1 = sx(959), sy(108), sx(1117), sy(195)
        c.create_polygon(
            self._round_points(ax0, ay0, ax1, ay1, sx(14)),
            fill="#ffffff", outline="#e6ecf7", tags=("home_about",),
        )
        c.create_text(
            (ax0 + ax1) / 2, (ay0 + ay1) / 2, text="关于", fill="#1c4f9c",
            font=(ui_font, 10, "bold"), tags=("home_about",),
        )
        c.tag_bind("home_about", "<Button-1>", lambda _e: self._show_about())
        c.tag_bind("home_about", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("home_about", "<Leave>", lambda _e: c.configure(cursor=""))

        # ---------- 赞助 ----------
        px0, py0, px1, py1 = sx(775), sy(108), sx(931), sy(195)
        c.create_polygon(
            self._round_points(px0, py0, px1, py1, sx(14)),
            fill="#ffffff", outline="#e6ecf7", tags=("home_sponsor",),
        )
        c.create_text(
            (px0 + px1) / 2, (py0 + py1) / 2, text="赞助", fill="#0f9d58",
            font=(ui_font, 10, "bold"), tags=("home_sponsor",),
        )
        c.tag_bind("home_sponsor", "<Button-1>", lambda _e: self._show_sponsor())
        c.tag_bind("home_sponsor", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("home_sponsor", "<Leave>", lambda _e: c.configure(cursor=""))

        # ---------- 辅助工具（发光六边形） ----------
        hx0, hx1 = sx(150), sx(1000)
        hy0, hy1 = sy(1145), sy(1345)
        mid = (hy0 + hy1) / 2
        hexw, hexh = int(hx1 - hx0), int(hy1 - hy0)
        art = self._hex_photo(hexw, hexh)
        if art is not None:
            photo, dx, dy = art
            self._hex_photo_ref = photo
            c.create_image(hx0 - dx, hy0 - dy, image=photo, anchor="nw", tags=("home_assist",))
        else:
            cut = hexw * 0.3
            hexa = [
                hx0 + cut, hy0, hx1 - cut, hy0, hx1, mid,
                hx1 - cut, hy1, hx0 + cut, hy1, hx0, mid,
            ]
            c.create_polygon(
                hexa, fill="#0e3b45", outline="#a5f3ff", width=2, tags=("home_assist",)
            )
        c.create_text(
            (hx0 + hx1) / 2, mid + 1, text="辅助工具", fill="#0b2f38",
            font=(ui_font, 20, "bold"), tags=("home_assist",),
        )
        c.create_text(
            (hx0 + hx1) / 2, mid, text="辅助工具", fill="#ffffff",
            font=(ui_font, 20, "bold"), tags=("home_assist",),
        )
        c.tag_bind("home_assist", "<Button-1>", lambda _e: self._switch_mode("assist"))
        c.tag_bind("home_assist", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("home_assist", "<Leave>", lambda _e: c.configure(cursor=""))

        # ---------- 使用说明 ----------
        ix0, iy0, ix1, iy1 = sx(50), sy(1430), sx(1105), sy(1790)
        info_img = self._frosted(
            w, h, (ix0, iy0, ix1, iy1), "#223154", 0.86, sx(30), "info"
        )
        if info_img is not None:
            c.create_image(ix0, iy0, image=info_img, anchor="nw")
        else:
            c.create_polygon(
                self._round_points(ix0, iy0, ix1, iy1, sx(30)),
                fill="#223154", outline="#33466c",
            )
        c.create_polygon(
            self._round_points(ix0, iy0, ix1, iy1, sx(30)),
            fill="", outline="#33466c",
        )
        c.create_text(
            sx(84), sy(1478), anchor="w", text="使用说明",
            fill="#ffffff", font=(ui_font, 11, "bold"),
        )
        lines = [
            "1. 打开游戏窗口，用验证码登录",
            "2. 进入主界面后会自动连接",
            "3. 点「辅助工具」开启红包 / 复活 / 刷新 / 闪现",
            "4. 需要多开点「＋ 多开」，新窗口登录另一个账号",
        ]
        for i, line in enumerate(lines):
            c.create_text(
                sx(84), sy(1548 + i * 62), anchor="w", text=line,
                fill="#dbe4f5", font=(ui_font, 10),
            )

        # ---------- 底部说明 ----------
        c.create_text(
            w / 2, sy(1912), text="说明：使用脚本，封号自己负责",
            fill="#f97316", font=(ui_font, 10),
        )
        qq_item = c.create_text(
            w / 2, sy(1952), text="QQ群：1090324996（点击复制）",
            fill="#9fd0ff", font=(ui_font, 10), tags=("home_qq",),
        )

        def copy_qq(_event=None) -> None:
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append("1090324996")
                c.itemconfigure(qq_item, text="QQ群：1090324996（已复制）")
                self.root.after(
                    1500,
                    lambda: c.itemconfigure(qq_item, text="QQ群：1090324996（点击复制）"),
                )
            except tk.TclError:
                pass

        c.tag_bind("home_qq", "<Button-1>", copy_qq)
        c.tag_bind("home_qq", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("home_qq", "<Leave>", lambda _e: c.configure(cursor=""))
        c.create_text(
            w / 2, sy(2006), text="脚本版本 %s" % APP_VERSION,
            fill="#a9b8d4", font=(ui_font, 9),
        )

    def launch_new_instance_ui(self) -> None:
        """首页「＋ 多开」：启动下一个空闲实例的独立助手窗口。"""
        if getattr(self, "_launching_multi", False):
            return
        self._launching_multi = True
        try:
            try:
                number, _proc = launch_new_instance()
            except Exception as exc:  # noqa: BLE001
                self.append_log(f"多开失败：{exc}")
                messagebox.showerror("多开失败", str(exc))
                return
            self.append_log(
                f"已启动多开实例 {number}（端口 {default_port(number)}，"
                f"窗口标题 {window_title(number)}）"
            )
        finally:
            self._launching_multi = False

    def _show_about(self) -> None:
        messagebox.showinfo(
            "关于",
            "小太阳脚本\n\n"
            "脚本版本：%s\n"
            "游戏辅助工具（安卓 / 电脑同一套运行时）\n"
            "功能：红包、复活、地图刷新、闪现、取坐标、运行命令\n\n"
            "说明：使用脚本，封号自己负责。" % APP_VERSION,
        )

    def _show_sponsor(self) -> None:
        """首页「赞助」：显示微信收款二维码。"""
        win = tk.Toplevel(self.root)
        win.title("赞助作者")
        win.configure(bg="#f7f8fb")
        win.transient(self.root)
        win.resizable(False, False)
        try:
            win.grab_set()
        except tk.TclError:
            pass
        tk.Label(
            win, text="感谢支持！", bg="#f7f8fb", fg="#1f2937",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(pady=(16, 2))
        tk.Label(
            win, text="微信扫码赞助，金额随意", bg="#f7f8fb", fg="#4b5768",
            font=("Microsoft YaHei UI", 10),
        ).pack(pady=(0, 10))
        photo = None
        try:
            from PIL import Image, ImageTk

            path = os.path.join(self.ASSET_DIR, "sponsor_qr.png")
            if os.path.exists(path):
                im = Image.open(path).convert("RGB")
                im.thumbnail((340, 340), Image.LANCZOS)
                photo = ImageTk.PhotoImage(im)
        except Exception:  # noqa: BLE001
            photo = None
        if photo is not None:
            label = tk.Label(win, image=photo, bg="#ffffff", bd=0)
            label.image = photo  # type: ignore[attr-defined]  # 防止被回收
            label.pack(padx=18, pady=(0, 8))
        else:
            tk.Label(
                win, text="二维码图片还没放好：\napp/assets/sponsor_qr.png",
                bg="#f7f8fb", fg="#b45309", font=("Microsoft YaHei UI", 10),
                justify="center",
            ).pack(padx=24, pady=10)
        tk.Label(
            win, text="赞助完全自愿，不影响任何功能", bg="#f7f8fb", fg="#8a94a6",
            font=("Microsoft YaHei UI", 9),
        ).pack(pady=(0, 8))
        tk.Button(win, text="关闭", width=14, command=win.destroy).pack(pady=(0, 14))
        win.update_idletasks()
        try:
            x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - win.winfo_width()) // 2)
            y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - win.winfo_height()) // 2)
            win.geometry("+%d+%d" % (x, y))
        except tk.TclError:
            pass

    ASSIST_TOP_H = 352

    def _sync_assist_status(self) -> None:
        item = getattr(self, "_assist_status_item", None)
        c = getattr(self, "_assist_top", None)
        if item is None or c is None:
            return
        try:
            c.itemconfigure(item, text=self.assist_message_var.get())
            bbox = c.bbox(item)
            bottom = bbox[3] if bbox else 0
            if abs(bottom - getattr(self, "_assist_status_bottom", 0)) > 2:
                self._assist_status_bottom = bottom
                self._draw_assist_top()
        except tk.TclError:
            pass

    def _click_tool(self, key: str) -> None:
        if key in ("commands", "play"):
            self._switch_mode(key)
            return
        self._show_tool(key)
        self._draw_assist_top()

    def _click_reconnect(self) -> None:
        try:
            self.assist_message_var.set("正在重新连接游戏窗口…")
        except tk.TclError:
            pass
        self.reconnect_assist()

    def _click_stopall(self) -> None:
        try:
            self.assist_message_var.set("已全部关闭")
        except tk.TclError:
            pass
        self.stop_all_assist()

    def toggle_assist_theme(self) -> None:
        """夜间（魔法阵）/ 白天（深蓝）背景切换。"""
        self.assist_theme = "day" if self.assist_theme == "night" else "night"
        try:
            self.config["assist_theme"] = self.assist_theme
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        self._apply_assist_theme()

    def _apply_assist_theme(self) -> None:
        light = getattr(self, "assist_theme", "day") == "day"
        color = "#ffffff" if light else "#231e3d"
        try:
            style = ttk.Style(self.root)
            style.configure("AssistBody.TFrame", background=color)
            canvas = self._scroll_canvases.get("assist")
            if canvas is not None:
                canvas.configure(bg=color)
            self._page_assist.configure(style="Light.TFrame" if light else "Dark.TFrame")
            self._apply_page_theme(self._page_assist, light)
            self._retint(self._page_assist, light)
        except tk.TclError:
            pass
        self._draw_assist_top()

    def _draw_assist_top(self) -> None:
        """画辅助工具页顶部：背景、返回、状态、两个按钮、图例、分类按钮。"""
        c = getattr(self, "_assist_top", None)
        if c is None:
            return
        try:
            w = c.winfo_width()
            h = c.winfo_height()
        except tk.TclError:
            return
        if w <= 2 or h <= 2:
            return

        c.delete("all")
        ui_font = "Microsoft YaHei UI"

        light = getattr(self, "assist_theme", "day") == "day"
        if not light:
            photo = self._assist_bg_photo(w, h)
            if photo is not None:
                self._assist_bg_ref = photo
                c.create_image(0, 0, image=photo, anchor="nw")
            else:
                c.configure(bg="#241d40")
        else:
            c.configure(bg="#ffffff")

        title_fg = "#16213a" if light else "#ffffff"
        sub_fg = "#33405a" if light else "#e9e5ff"
        legend_fg = "#5b6478" if light else "#c9c2ea"
        chip_bg = "#eef2f8" if light else "#1a1630"
        chip_line = "#c9d3e4" if light else "#9a8fe0"
        back_fg = "#2b3550" if light else "#e8e3ff"
        btn_bg = "#ffffff" if light else "#0f2f3d"
        btn_line = "#2aa6c8" if light else "#3fc4e0"
        btn_inner = "#bfe8f3" if light else "#2a8ea8"
        btn_fg = "#0f5c74" if light else "#dff6ff"
        legend_colors = (
            ("绿", "#15803d"), ("黄", "#b45309"), ("红", "#b91c1c")
        ) if light else (
            ("绿", "#4ade80"), ("黄", "#facc15"), ("红", "#f87171")
        )

        # 返回 + 标题
        c.create_polygon(
            self._round_points(12, 14, 96, 48, 6),
            fill=chip_bg, outline=chip_line, tags=("a_back",),
        )
        c.create_text(
            54, 31, text="‹ 返回", fill=back_fg, font=(ui_font, 10), tags=("a_back",),
        )
        c.tag_bind("a_back", "<Button-1>", lambda _e: self._switch_mode("home"))
        c.create_text(
            110, 31, anchor="w", text="辅助工具", fill=title_fg,
            font=(ui_font, 15, "bold"),
        )

        # 状态文字
        self._assist_status_item = c.create_text(
            12, 56, anchor="nw", text=self.assist_message_var.get(),
            fill=sub_fg, width=w - 24, font=(ui_font, 11), justify="left",
        )
        bbox = c.bbox(self._assist_status_item)
        self._assist_status_bottom = bbox[3] if bbox else 0

        # 夜间 / 白天 切换
        tx0, tx1 = w - 100, w - 12
        c.create_polygon(
            self._round_points(tx0, 14, tx1, 48, 6),
            fill=chip_bg, outline=chip_line, tags=("a_theme",),
        )
        c.create_text(
            (tx0 + tx1) / 2, 31,
            text="☾ 夜间" if light else "☀ 白天",
            fill=back_fg, font=(ui_font, 9), tags=("a_theme",),
        )
        c.tag_bind("a_theme", "<Button-1>", lambda _e: self.toggle_assist_theme())

        # 重新连接 / 全部关闭
        for text, x0, x1, cmd, tag in (
            ("重新连接", w - 268, w - 172, self._click_reconnect, "a_reconnect"),
            ("全部关闭", w - 164, w - 12, self._click_stopall, "a_stopall"),
        ):
            c.create_polygon(
                self._round_points(x0, 116, x1, 158, 6),
                fill=btn_bg, outline=btn_line, tags=(tag,),
            )
            c.create_polygon(
                self._round_points(x0 + 3, 119, x1 - 3, 155, 5),
                fill="", outline=btn_inner, tags=(tag,),
            )
            c.create_text(
                (x0 + x1) / 2, 137, text=text, fill=btn_fg,
                font=(ui_font, 11, "bold"), tags=(tag,),
            )
            c.tag_bind(tag, "<Button-1>", lambda _e, cmd=cmd: cmd())

        # 安全等级图例
        c.create_text(12, 170, anchor="w", text="安全等级", fill=legend_fg, font=(ui_font, 9))
        x = 74
        for text, color in legend_colors:
            c.create_polygon(
                self._round_points(x - 4, 160, x + 22, 180, 4),
                fill=chip_bg, outline="",
            )
            c.create_text(x + 9, 170, text=text, fill=color, font=(ui_font, 10, "bold"))
            x += 28
            if text != "红":
                c.create_text(x, 170, anchor="w", text="→", fill="#8b84ad", font=(ui_font, 9))
                x += 20
        c.create_text(x + 8, 170, anchor="w", text="红色最危险", fill=legend_fg, font=(ui_font, 9))

        # 分类按钮
        items = [
            ("地图 / 红包", "map", "teal"),
            ("复活 / 闪现", "revive", "orange"),
            ("战斗参数", "combat", "red"),
            ("抽卡", "gacha", "teal"),
            ("运行命令", "commands", "teal"),
            ("功能玩法", "play", "teal"),
        ]
        gap = 8
        bw = (w - 24 - gap) // 2
        bh = 48
        for index, (text, key, kind) in enumerate(items):
            row, col = divmod(index, 2)
            x0 = 12 + col * (bw + gap)
            y0 = 186 + row * (bh + 7)
            btn = self._tool_button_photo(bw, bh, kind)
            tag = "a_tool_%s" % key
            if btn is not None:
                c.create_image(x0, y0, image=btn, anchor="nw", tags=(tag,))
                setattr(self, "_tool_btn_%s" % key, btn)
            else:
                c.create_rectangle(x0, y0, x0 + bw, y0 + bh, fill="#153a48", outline="#3fc4e0", tags=(tag,))
            if getattr(self, "_tool_current", None) == key:
                c.create_polygon(
                    self._round_points(x0 - 2, y0 - 2, x0 + bw + 2, y0 + bh + 2, 7),
                    fill="", outline="#a5f3ff", width=2, tags=(tag,),
                )
            c.create_text(
                x0 + bw / 2, y0 + bh / 2, text=text, fill="#ffffff",
                font=(ui_font, 11, "bold"), tags=(tag,),
            )
            c.tag_bind(tag, "<Button-1>", lambda _e, k=key: self._click_tool(k))

        c.tag_bind("a_back", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("a_reconnect", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("a_stopall", "<Enter>", lambda _e: c.configure(cursor="hand2"))
        c.tag_bind("a_back", "<Leave>", lambda _e: c.configure(cursor=""))

    def _assist_bg_photo(self, w: int, h: int):
        """辅助工具页背景（魔法阵），按尺寸缓存。"""
        key = (int(w), int(h))
        if getattr(self, "_assist_bg_key", None) == key:
            return getattr(self, "_assist_bg_ref", None)
        photo = None
        try:
            from PIL import Image, ImageTk

            path = os.path.join(self.ASSET_DIR, "assist_bg.jpg")
            im = Image.open(path).convert("RGB")
            cw, ch = im.size
            scale = max(w / cw, h / ch)
            nw, nh = max(1, int(cw * scale)), max(1, int(ch * scale))
            im = im.resize((nw, nh), Image.LANCZOS)
            left = (nw - w) // 2
            top = (nh - h) // 2
            photo = ImageTk.PhotoImage(im.crop((left, top, left + w, top + h)))
        except Exception:  # noqa: BLE001
            photo = None
        self._assist_bg_key = key
        self._assist_bg_ref = photo
        return photo

    def _tool_button_photo(self, w: int, h: int, kind: str):
        """分类按钮（玻璃质感 + 描边 + 底部光），返回 PhotoImage。"""
        cache = getattr(self, "_tool_btn_cache", {})
        key = (int(w), int(h), kind)
        if key in cache:
            return cache[key]
        photo = None
        try:
            import numpy as np
            from PIL import Image, ImageDraw, ImageFilter, ImageTk

            styles = {
                "teal": ((26, 76, 92), (10, 40, 50), (70, 214, 240)),
                "orange": ((240, 150, 52), (198, 92, 22), (255, 198, 120)),
                "red": ((140, 44, 62), (92, 22, 38), (240, 120, 140)),
            }
            top_c, bot_c, line_c = styles.get(kind, styles["teal"])
            ss = 3
            W, H = max(2, int(w)) * ss, max(2, int(h)) * ss
            img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            # 渐变填充
            arr = np.zeros((H, W, 3), np.uint8)
            for y in range(H):
                t = y / max(1, H - 1)
                arr[y, :, :] = [
                    int(top_c[i] + (bot_c[i] - top_c[i]) * t) for i in range(3)
                ]
            body = Image.fromarray(arr, "RGB").convert("RGBA")
            mask = Image.new("L", (W, H), 0)
            ImageDraw.Draw(mask).rounded_rectangle(
                [0, 0, W - 1, H - 1], radius=int(6 * ss), fill=255
            )
            body.putalpha(mask)
            # 外发光
            glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(glow).rounded_rectangle(
                [ss, ss, W - 1 - ss, H - 1 - ss], radius=int(6 * ss),
                outline=line_c + (200,), width=2 * ss,
            )
            glow = glow.filter(ImageFilter.GaussianBlur(3 * ss))
            img = Image.alpha_composite(img, glow)
            img = Image.alpha_composite(img, body)
            d = ImageDraw.Draw(img)
            d.rounded_rectangle(
                [ss, ss, W - 1 - ss, H - 1 - ss], radius=int(6 * ss),
                outline=line_c + (255,), width=max(1, ss),
            )
            # 底边高光
            d.line(
                [(int(W * 0.12), H - 2 * ss), (int(W * 0.88), H - 2 * ss)],
                fill=line_c + (190,), width=max(1, ss),
            )
            photo = ImageTk.PhotoImage(img.resize((int(w), int(h)), Image.LANCZOS))
        except Exception:  # noqa: BLE001
            photo = None
        cache[key] = photo
        self._tool_btn_cache = cache
        return photo

    def _build_assist_tab(self, parent: ttk.Frame) -> None:
        assist = normalize_assist(self.config.get("assist"))
        self.assist_theme = str(self.config.get("assist_theme") or "day")

        # ---------- 顶部：背景 + 状态 + 分类按钮 ----------
        top = tk.Canvas(parent, height=self.ASSIST_TOP_H, highlightthickness=0, bd=0, bg="#0c1220")
        top.pack(fill=tk.X)
        self._assist_top = top
        self.assist_message_var = tk.StringVar(
            value="辅助已自动连接，等待游戏窗口（点上方「打开游戏窗口」即可）"
        )
        self.assist_message_var.trace_add("write", lambda *_a: self._sync_assist_status())
        top.bind("<Configure>", lambda _e: self._draw_assist_top())
        parent.after(30, self._draw_assist_top)

        # ---------- 下面：各功能区块（可滚动） ----------
        body = self._make_scroll(parent, "assist", bg="#231e3d", frame_style="AssistBody.TFrame")
        parent = body

        self._tool_sections = {}
        self._tool_current = None

        # ---------- 地图刷新 ----------
        refresh = ttk.LabelFrame(parent, text="地图刷新", padding=6)
        refresh.columnconfigure(0, weight=1)
        refresh.columnconfigure(1, weight=1)

        mob_row = ttk.Frame(refresh)
        mob_row.grid(row=0, column=0, sticky=tk.W)
        ttk.Label(mob_row, text="小怪").pack(side=tk.LEFT)
        self.assist_mob_var = tk.StringVar(value=_seconds_text(assist.get("mob_seconds", 1)))
        ttk.Entry(mob_row, textvariable=self.assist_mob_var, width=5, justify="center").pack(
            side=tk.LEFT, padx=(6, 2)
        )
        ttk.Label(mob_row, text="秒").pack(side=tk.LEFT)
        self.assist_mob_btn = ttk.Button(
            mob_row, text="开启", width=8, command=lambda: self.toggle_assist("mob")
        )
        self.assist_mob_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.assist_mob_status = tk.StringVar(value="待接入")
        self.assist_map_summary = tk.StringVar(value="地图刷新：未开启")

        boss_row = ttk.Frame(refresh)
        boss_row.grid(row=0, column=1, sticky=tk.W)
        ttk.Label(boss_row, text="BOSS").pack(side=tk.LEFT)
        self.assist_boss_var = tk.StringVar(value=_seconds_text(assist.get("boss_seconds", 3)))
        ttk.Entry(boss_row, textvariable=self.assist_boss_var, width=5, justify="center").pack(
            side=tk.LEFT, padx=(6, 2)
        )
        ttk.Label(boss_row, text="秒").pack(side=tk.LEFT)
        self.assist_boss_btn = ttk.Button(
            boss_row, text="开启", width=8, command=lambda: self.toggle_assist("boss")
        )
        self.assist_boss_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.assist_boss_status = tk.StringVar(value="待接入")

        action_row = ttk.Frame(refresh)
        action_row.grid(row=1, column=0, columnspan=2, sticky=tk.W, pady=(8, 0))
        ttk.Button(action_row, text="清除卡图", width=10, command=self.clear_stuck).pack(
            side=tk.LEFT
        )
        self._chest_toggle_pending = 0.0
        self.assist_chest_var = tk.BooleanVar(value=False)
        self.assist_chest_check = ttk.Checkbutton(
            action_row, text="自动开宝箱", variable=self.assist_chest_var,
            command=lambda: self.toggle_assist("chest"),
        )
        self.assist_chest_check.pack(side=tk.LEFT, padx=(14, 0))
        self.assist_chest_status = tk.StringVar(value="尚未开启")
        self._reward_toggle_pending = 0.0
        self.assist_reward_var = tk.BooleanVar(value=False)
        self.assist_reward_check = ttk.Checkbutton(
            action_row, text="自动领奖", variable=self.assist_reward_var,
            command=lambda: self.toggle_assist("autoReward"),
        )
        self.assist_reward_check.pack(side=tk.LEFT, padx=(14, 0))
        self.assist_reward_status = tk.StringVar(value="尚未开启")
        ttk.Label(
            action_row, textvariable=self.assist_reward_status, foreground="#9fb0c9"
        ).pack(side=tk.LEFT, padx=(8, 0))

        self.assist_gold_var = tk.StringVar(value="BOSS 金币 0")
        ttk.Label(
            refresh, textvariable=self.assist_gold_var, foreground="#fbbf24"
        ).grid(row=2, column=0, columnspan=2, sticky=tk.W, pady=(8, 0))

        # 经验记录：和刷金无关，只要辅助连着就一直累计
        exp_row = ttk.Frame(refresh)
        exp_row.grid(row=3, column=0, columnspan=2, sticky=tk.W, pady=(6, 0))
        self.assist_exp_var = tk.StringVar(
            value="经验：本次 +0% · 升级 0 次 · 效率 --（至少 10 秒）"
        )
        ttk.Label(
            exp_row, textvariable=self.assist_exp_var, foreground="#0f766e",
        ).pack(side=tk.LEFT)
        ttk.Button(exp_row, text="重置", width=6, command=self.reset_exp_record).pack(
            side=tk.LEFT, padx=(8, 0)
        )

        # ---------- 红包 ----------
        free = ttk.LabelFrame(parent, text="红包", padding=6)
        free.columnconfigure(4, weight=1)

        ttk.Label(free, text="快速抢红包").grid(row=0, column=0, sticky=tk.W)
        self.assist_green_var = tk.StringVar(value="已领 0 个红包 · 0 绿钻")
        ttk.Label(free, textvariable=self.assist_green_var, foreground="#4ade80", wraplength=160).grid(row=0, column=1, columnspan=2, sticky=tk.W, padx=6)
        self.assist_red_btn = ttk.Button(free, text="开启", width=10, command=lambda: self.toggle_assist("redPacket"))
        self.assist_red_btn.grid(row=0, column=3, padx=(6, 4))
        self.assist_red_status = tk.StringVar(value="尚未开启")

        gap_row = ttk.Frame(free)
        gap_row.grid(row=1, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))
        ttk.Label(gap_row, text="领取间隔").pack(side=tk.LEFT)
        gap_labels = {
            "1-10": "1-10ms 随机",
            "10-50": "10-50ms 随机",
            "50-100": "50-100ms 随机",
            "100-200": "100-200ms 随机",
        }
        gap_code = str(assist.get("red_gap") or "100-200")
        self.assist_red_gap_var = tk.StringVar(
            value=gap_labels.get(gap_code, gap_labels["100-200"])
        )
        self.assist_red_gap_box = ttk.Combobox(
            gap_row, textvariable=self.assist_red_gap_var, state="readonly",
            width=15, values=tuple(gap_labels.values()),
        )
        self.assist_red_gap_box.pack(side=tk.LEFT, padx=(8, 0))
        self.assist_red_gap_box.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_red_gap_change()
        )

        ch_row = ttk.Frame(free)
        ch_row.grid(row=2, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))
        ttk.Label(ch_row, text="领取频道").pack(side=tk.LEFT)
        red_channels = set(assist.get("red_channels") or ("world", "cross", "guild"))
        self.assist_red_ch_vars: Dict[str, tk.BooleanVar] = {}
        for key, text in (("world", "世界"), ("cross", "跨服"), ("guild", "公会")):
            var = tk.BooleanVar(value=key in red_channels)
            self.assist_red_ch_vars[key] = var
            ttk.Checkbutton(
                ch_row, text=text, variable=var, command=self._on_red_channels_change,
            ).pack(side=tk.LEFT, padx=(8, 0))

        # 状态单独占一行，避免和按钮挤在一起被截断
        ttk.Label(
            free, textvariable=self.assist_red_status, foreground="#9fb0c9",
            wraplength=430, justify=tk.LEFT,
        ).grid(row=3, column=0, columnspan=5, sticky=tk.W, pady=(4, 0))

        # ---------- 快速复活 ----------
        revive = ttk.LabelFrame(parent, text="快速复活", padding=6)
        revive.columnconfigure(4, weight=1)
        self._revive_flash_job = None
        self._revive_btn_pending = 0.0
        self.assist_revive_btn = ttk.Button(
            revive, text="快速复活", width=9, command=self.toggle_revive_auto,
            style="Accent.TButton",
        )
        self.assist_revive_btn.grid(row=0, column=0, sticky=tk.W)
        self.assist_revive_now_btn = ttk.Button(
            revive, text="手动复活", width=9, command=self.revive_now
        )
        self.assist_revive_now_btn.grid(row=0, column=1, padx=(5, 0))
        self.assist_clear_stuck_btn = ttk.Button(
            revive, text="清除卡图", width=9, command=self.clear_stuck
        )
        self.assist_clear_stuck_btn.grid(row=0, column=2, padx=(5, 0))
        self._fog_toggle_pending = 0.0
        self.assist_fog_btn = ttk.Button(
            revive, text="解锁迷雾", width=9, command=self.toggle_fog,
        )
        self.assist_fog_btn.grid(row=0, column=3, padx=(5, 0), sticky=tk.W)
        self.assist_fog_status = tk.StringVar(value="")
        self.assist_click_tp_var = tk.BooleanVar(value=False)
        self.assist_click_tp_check = ttk.Checkbutton(
            revive, text="鼠标瞬移", variable=self.assist_click_tp_var,
            style="Toolbutton", command=self.toggle_click_teleport,
        )
        self.assist_click_tp_check.grid(row=0, column=4, padx=(5, 0), sticky=tk.W)
        self.assist_revive_status = tk.StringVar(value="")
        timing = ttk.Frame(revive)
        timing.grid(row=1, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))
        ttk.Label(timing, text="检测间隔").pack(side=tk.LEFT)
        self.assist_revive_scan_var = tk.StringVar(value=str(assist.get("revive_scan_ms", 100)))
        self.assist_revive_scan_entry = ttk.Entry(
            timing, textvariable=self.assist_revive_scan_var, width=6, justify="center",
        )
        self.assist_revive_scan_entry.pack(side=tk.LEFT, padx=4)
        ttk.Label(timing, text="毫秒").pack(side=tk.LEFT)
        ttk.Label(timing, text="MEMK 等待").pack(side=tk.LEFT, padx=(12, 0))
        self.assist_revive_memk_var = tk.StringVar(value=str(assist.get("revive_memk_ms", 800)))
        self.assist_revive_memk_entry = ttk.Entry(
            timing, textvariable=self.assist_revive_memk_var, width=6, justify="center",
        )
        self.assist_revive_memk_entry.pack(side=tk.LEFT, padx=4)
        ttk.Label(timing, text="毫秒").pack(side=tk.LEFT)
        cooldown = ttk.Frame(revive)
        cooldown.grid(row=2, column=0, columnspan=5, sticky=tk.W, pady=(2, 0))
        ttk.Label(cooldown, text="复活冷却").pack(side=tk.LEFT)
        self.assist_revive_cooldown_var = tk.StringVar(value=str(assist.get("revive_cooldown_ms", 500)))
        self.assist_revive_cooldown_entry = ttk.Entry(
            cooldown, textvariable=self.assist_revive_cooldown_var, width=6, justify="center",
        )
        self.assist_revive_cooldown_entry.pack(side=tk.LEFT, padx=4)
        ttk.Label(cooldown, text="毫秒").pack(side=tk.LEFT)
        for entry in (
            self.assist_revive_scan_entry,
            self.assist_revive_memk_entry,
            self.assist_revive_cooldown_entry,
        ):
            entry.bind("<Return>", self._apply_revive_timing)
            entry.bind("<FocusOut>", self._apply_revive_timing)
        ttk.Label(
            revive, textvariable=self.assist_revive_status, foreground="#4ade80", wraplength=440
        ).grid(row=3, column=0, columnspan=5, sticky=tk.W, pady=(4, 0))

        # ---------- 闪现寻怪 ----------
        blink = ttk.LabelFrame(parent, text="闪现寻怪", padding=6)
        blink.columnconfigure(6, weight=1)
        self.assist_blink_mode_var = tk.StringVar(value="瞬移")
        ttk.Label(blink, text="筛选").grid(row=0, column=0, sticky=tk.W)
        self.assist_monster_filter_var = tk.StringVar(value="全部")
        filter_box = ttk.Combobox(
            blink, textvariable=self.assist_monster_filter_var, values=["全部", "BOSS", "小怪"],
            width=5, state="readonly",
        )
        filter_box.grid(row=0, column=1, sticky=tk.W, padx=(4, 6))
        filter_box.bind("<<ComboboxSelected>>", lambda _e: self.render_monster_list())
        ttk.Button(blink, text="刷新怪物", width=8, command=self.refresh_blink_list).grid(
            row=0, column=2, sticky=tk.W, padx=(0, 5)
        )
        self.assist_blink_btn = ttk.Button(blink, text="闪现", width=6, command=self.blink_assist)
        self.assist_blink_btn.grid(row=0, column=3, sticky=tk.W, padx=(0, 6))
        # 闪现采集：瞬移到最近的木材/矿石并采集（走运行指令里的「采集」）
        ttk.Button(
            blink, text="打木", width=6,
            command=lambda: self.collect_resource("木材", "打木"),
        ).grid(row=0, column=4, sticky=tk.W, padx=(0, 4))
        ttk.Button(
            blink, text="打矿", width=6,
            command=lambda: self.collect_resource("矿石", "打矿"),
        ).grid(row=0, column=5, sticky=tk.W, padx=(0, 6))
        self.assist_blink_status = tk.StringVar(value="")
        ttk.Label(
            blink, textvariable=self.assist_blink_status, foreground="#9fb0c9", wraplength=440,
            justify=tk.LEFT,
        ).grid(row=1, column=0, columnspan=7, sticky=tk.W, pady=(4, 0))

        list_frame = ttk.Frame(blink)
        list_frame.grid(row=2, column=0, columnspan=7, sticky=tk.EW, pady=(4, 0))
        self.assist_monster_list = tk.Listbox(list_frame, height=7, activestyle="none")
        list_sb = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.assist_monster_list.yview)
        self.assist_monster_list.configure(yscrollcommand=list_sb.set)
        self.assist_monster_list.pack(side=tk.LEFT, fill=tk.X, expand=True)
        list_sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.assist_monster_list.bind("<Double-Button-1>", lambda _e: self.blink_assist())
        self.assist_monster_list.bind("<<ListboxSelect>>", lambda _e: self._update_monster_stats())
        self.assist_monster_stats = tk.StringVar(value="")
        ttk.Label(
            blink, textvariable=self.assist_monster_stats, foreground="#c7d2fe",
            wraplength=460, justify=tk.LEFT,
        ).grid(row=3, column=0, columnspan=7, sticky=tk.W, pady=(3, 0))
        self._monster_rows: List[Dict[str, Any]] = []
        self._picked_world = None
        self.assist_blink_var = tk.StringVar(value=str(assist.get("blink_target", "")))

        # ---------- 取坐标 ----------
        coord = ttk.LabelFrame(parent, text="取坐标", padding=6)
        ttk.Button(coord, text="取坐标", width=8, command=self.pick_coord).pack(side=tk.LEFT)
        ttk.Button(coord, text="飞过去", width=8, command=self.fly_to_picked).pack(side=tk.LEFT, padx=(6, 0))
        self.assist_coord_status = tk.StringVar(
            value="点「取坐标」，再到游戏画面上点一下要记录的位置"
        )
        ttk.Label(
            coord, textvariable=self.assist_coord_status, foreground="#9fb0c9", wraplength=280
        ).pack(side=tk.LEFT, padx=6)

        # ---------- 日常任务 ----------
        # 入口暂时移除（后续重写）。状态变量保留：取坐标也复用它显示进度。
        self.assist_daily_status = tk.StringVar(value="")

        # ---------- 战斗参数（保留，默认关；实测会被服务端校验）----------
        combat = ttk.LabelFrame(parent, text="战斗参数（改战斗数值，会被服务端校验，默认关）", padding=6)
        combat.columnconfigure(4, weight=1)

        ttk.Label(combat, text="英雄倍伤").grid(row=0, column=0, sticky=tk.W)
        self.assist_damage_var = tk.StringVar(value=_seconds_text(assist.get("damage_value", 2)))
        ttk.Entry(combat, textvariable=self.assist_damage_var, width=6, justify="center").grid(row=0, column=1, padx=(8, 2))
        ttk.Label(combat, text="倍").grid(row=0, column=2, sticky=tk.W)
        self.assist_damage_btn = ttk.Button(combat, text="开启", width=6, command=lambda: self.toggle_combat("damage"))
        self.assist_damage_btn.grid(row=0, column=3, padx=(6, 4))
        self.assist_damage_status = tk.StringVar(value="尚未开启")
        ttk.Label(combat, textvariable=self.assist_damage_status, foreground="#9fb0c9", wraplength=320).grid(row=0, column=4, sticky=tk.W)

        ttk.Label(combat, text="英雄免伤").grid(row=1, column=0, sticky=tk.W, pady=(6, 0))
        self.assist_shield_var = tk.StringVar(value=_seconds_text(assist.get("shield_percent", 100)))
        ttk.Entry(combat, textvariable=self.assist_shield_var, width=6, justify="center").grid(row=1, column=1, padx=(8, 2), pady=(6, 0))
        ttk.Label(combat, text="%").grid(row=1, column=2, sticky=tk.W, pady=(6, 0))
        self.assist_shield_btn = ttk.Button(combat, text="开启", width=6, command=lambda: self.toggle_combat("shield"))
        self.assist_shield_btn.grid(row=1, column=3, padx=(6, 4), pady=(6, 0))
        self.assist_shield_status = tk.StringVar(value="尚未开启")
        ttk.Label(combat, textvariable=self.assist_shield_status, foreground="#9fb0c9", wraplength=320).grid(row=1, column=4, sticky=tk.W, pady=(6, 0))

        ttk.Label(combat, text="技能冷却").grid(row=2, column=0, sticky=tk.W, pady=(6, 0))
        self.assist_cooldown_var = tk.StringVar(value=_seconds_text(assist.get("cooldown_seconds", 3)))
        ttk.Entry(combat, textvariable=self.assist_cooldown_var, width=6, justify="center").grid(row=2, column=1, padx=(8, 2), pady=(6, 0))
        ttk.Label(combat, text="秒").grid(row=2, column=2, sticky=tk.W, pady=(6, 0))
        self.assist_cooldown_btn = ttk.Button(combat, text="开启", width=6, command=lambda: self.toggle_combat("cooldown"))
        self.assist_cooldown_btn.grid(row=2, column=3, padx=(6, 4), pady=(6, 0))
        self.assist_cooldown_status = tk.StringVar(value="尚未开启")
        ttk.Label(combat, textvariable=self.assist_cooldown_status, foreground="#9fb0c9", wraplength=320).grid(row=2, column=4, sticky=tk.W, pady=(6, 0))

        ttk.Label(combat, text="隐身").grid(row=3, column=0, sticky=tk.W, pady=(6, 0))
        self.assist_stealth_btn = ttk.Button(
            combat, text="开启", width=6, command=self.toggle_stealth,
        )
        self.assist_stealth_btn.grid(row=3, column=1, sticky=tk.W, padx=(8, 4), pady=(6, 0))
        self.assist_stealth_status = tk.StringVar(value="尚未开启")
        ttk.Label(
            combat, textvariable=self.assist_stealth_status, foreground="#9fb0c9", wraplength=352,
        ).grid(row=3, column=2, columnspan=3, sticky=tk.W, pady=(6, 0))

        self.assist_long_btn = ttk.Button(
            combat, text="实验：远程攻击", width=13, command=self.toggle_long_range,
        )
        self.assist_long_btn.grid(row=4, column=0, columnspan=2, sticky=tk.W, pady=(6, 0))
        self.assist_long_status = tk.StringVar(value="默认关闭；可能被服务器判定战斗数据不一致")
        ttk.Label(
            combat, textvariable=self.assist_long_status, foreground="#f87171",
            wraplength=300, justify=tk.LEFT,
        ).grid(row=4, column=2, columnspan=3, sticky=tk.W, padx=(8, 0), pady=(6, 0))

        ttk.Label(
            combat,
            text=(
                "⚠ 实测：倍伤 / 免伤 / 技能冷却 / 视野 都会被服务端校验，"
                "用了会弹「战斗数据与服务器不一致」。功能默认关闭，要不要开你自己决定；"
                "开着时不能开地图刷新。"
            ),
            foreground="#f87171",
            wraplength=432,
        ).grid(row=5, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))

        if self.dev_mode:
            row = ttk.Frame(combat)
            row.grid(row=6, column=0, columnspan=5, sticky=tk.W, pady=(4, 0))
            ttk.Button(row, text="诊断（查字段）", command=self.diagnose_assist).pack(side=tk.LEFT, padx=2)
            ttk.Button(row, text="自测重进", command=self.self_test_assist).pack(side=tk.LEFT, padx=2)
            ttk.Button(row, text="保存辅助设置", command=self.save_all).pack(side=tk.LEFT, padx=2)

        self.root.after(800, self._tick_assist)

    # ---------------------------------------------------------------- 分类区块

        self._tool_sections = {
            "map": refresh,
            "red": free,
            "combat": combat,
            "revive": revive,
            "blink": blink,
        }

    # 测试完成前先从「功能玩法」隐藏，代码保留；清空这个集合即可恢复

    def _show_tool(self, key: str) -> None:
        """点分类：只显示这一个功能；再点一次收起。"""
        if key == "gacha":
            self._switch_mode(key)
            return
        sections = getattr(self, "_tool_sections", {}) or {}
        for widget in sections.values():
            try:
                widget.pack_forget()
            except Exception:  # noqa: BLE001
                pass
        if key == "all":
            for widget in sections.values():
                widget.pack(fill=tk.X, pady=(0, 8))
            self._tool_current = "all"
            return
        if key == self._tool_current:
            self._tool_current = None
            return
        group = {
            "map": ("map", "red"),
            "revive": ("revive", "blink"),
        }.get(key, (key,))
        shown = False
        for name in group:
            widget = sections.get(name)
            if widget is not None:
                widget.pack(fill=tk.X, pady=(0, 8))
                shown = True
        if shown:
            self._tool_current = key

    COMMAND_TEMPLATE = (
        "# 运行命令：一行一条，# 开头是注释；Ctrl+Enter 运行\n"
        "# 示例：\n"
        "# 点击(50.00,50.00)\n"
        "# 等待(1)\n"
        "# 移动(上,2)\n"
        "# 不回城也能直接传送：传送(章节,地图)，例如 传送(1,2)\n"
        "# 传送(1,2)\n"
        "# 回城()\n"
    )

    def _build_commands_tab(self, parent: ttk.Frame) -> None:
        nav = ttk.Frame(parent)
        nav.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(nav, text="‹ 返回首页", command=lambda: self._switch_mode("home")).pack(side=tk.LEFT)
        ttk.Button(nav, text="辅助工具", command=lambda: self._switch_mode("assist")).pack(side=tk.RIGHT)

        c = self.colors
        bar = tk.Frame(parent, bg=c["page"])
        bar.pack(fill=tk.X, pady=(0, 2))
        tk.Label(
            bar, text="运行命令", bg=c["page"], fg=c["text"], font=("Microsoft YaHei UI", 11, "bold")
        ).pack(side=tk.LEFT)
        self.cmd_run_btn = ttk.Button(
            bar, text="运行", width=10, style="Accent.TButton", command=self.toggle_instruction
        )
        self.cmd_run_btn.pack(side=tk.RIGHT)
        self.cmd_convert_btn = ttk.Button(
            bar, text="运行并转坐标", width=13, command=self.run_and_convert
        )
        self.cmd_convert_btn.pack(side=tk.RIGHT, padx=(0, 6))
        self.cmd_status = tk.StringVar(value="编辑脚本，点「运行」")
        tk.Label(
            parent,
            textvariable=self.cmd_status,
            bg=c["page"],
            fg="#1a4d8f",
            anchor="w",
            justify=tk.LEFT,
            wraplength=440,
        ).pack(fill=tk.X, pady=(0, 4))

        # 槽位 + 录制
        slot_data = load_slots(default_content=str(self.config.get("commands_text") or self.COMMAND_TEMPLATE))
        self.cmd_slots = slot_data["slots"]
        self._cmd_slot_index = max(0, min(SLOT_COUNT - 1, int(slot_data.get("active") or 1) - 1))
        self._cmd_running_slot = self._cmd_slot_index + 1
        self._cmd_syncing_slot = False
        self._cmd_recorder = CommandRecorder(
            lambda: getattr(self.assist, "bridge", None), log=self.append_log
        )

        self._cmd_preset_loaded = False
        self._cmd_preset_title = ""
        self._cmd_text_guard_until = 0.0

        ttk.Separator(parent, orient=tk.HORIZONTAL).pack(fill=tk.X, pady=(0, 6))

        # 指令列表（按分类）
        presets = []
        categories = [{"id": 0, "name": "全部"}]
        library = {}
        try:
            library = load_library()
            for cat in library.get("categories") or []:
                cid = int(cat.get("id") or 0)
                name = str(cat.get("name") or "").strip()
                if cid and name and all(row["id"] != cid for row in categories):
                    categories.append({"id": cid, "name": name})
        except Exception:  # noqa: BLE001
            library = {}
        try:
            for item in load_sync_presets():
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                presets.append(
                    {
                        "title": str(item.get("title") or script_title(content) or "未命名指令"),
                        "content": content,
                        "category_id": int(item.get("category_id") or 3),
                    }
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            for item in library_instructions(library, CATEGORY_ALL):
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                presets.append(
                    {
                        "title": str(item.get("title") or script_title(content) or "未命名指令"),
                        "content": content,
                        "category_id": int(item.get("category_id") or 3),
                    }
                )
        except Exception:  # noqa: BLE001
            pass
        for item in presets:
            cid = int(item.get("category_id") or 0)
            if cid and all(row["id"] != cid for row in categories):
                categories.append({"id": cid, "name": "分类%d" % cid})
        categories.append({"id": -1, "name": "我的"})
        self._cmd_presets = presets
        self._cmd_category_ids = [row["id"] for row in categories]
        self._cmd_category_names = [row["name"] for row in categories]
        self._cmd_category_id = 0
        self._cmd_visible_presets: list = []

        cat_row = ttk.Frame(parent)
        cat_row.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(cat_row, text="分类").pack(side=tk.LEFT)
        self.cmd_category_var = tk.StringVar(value="全部")
        self.cmd_category_box = ttk.Combobox(
            cat_row,
            textvariable=self.cmd_category_var,
            values=self._cmd_category_names,
            state="readonly",
            width=12,
        )
        self.cmd_category_box.pack(side=tk.LEFT, padx=6)
        self.cmd_category_box.bind("<<ComboboxSelected>>", lambda _e: self._on_category_selected())

        pick = ttk.Frame(parent)
        pick.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(pick, text="指令列表").pack(side=tk.LEFT)
        self.cmd_preset_var = tk.StringVar()
        self.cmd_preset_box = ttk.Combobox(
            pick,
            textvariable=self.cmd_preset_var,
            values=[],
            state="readonly",
            height=20,
        )
        self.cmd_preset_box.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self.cmd_preset_box.bind("<<ComboboxSelected>>", lambda _e: self._load_selected_preset())

        action_row = ttk.Frame(parent)
        action_row.pack(fill=tk.X, pady=(0, 6))
        self.cmd_save_btn = ttk.Button(
            action_row, text="保存", width=7, command=self._save_slot_clicked
        )
        self.cmd_save_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.cmd_new_btn = ttk.Button(
            action_row, text="新建", width=7, command=self._new_slot_clicked
        )
        self.cmd_new_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.cmd_rename_btn = ttk.Button(
            action_row, text="重命名", width=8, command=self._rename_slot_clicked
        )
        self.cmd_rename_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.cmd_clear_btn = ttk.Button(
            action_row, text="清空", width=7, command=self._clear_slot_clicked
        )
        self.cmd_clear_btn.pack(side=tk.LEFT, padx=(0, 3))
        self.cmd_record_btn = ttk.Button(
            action_row, text="录制", width=7, command=self.toggle_recording
        )
        self.cmd_record_btn.pack(side=tk.LEFT)

        self._refresh_preset_box()

        ttk.Label(
            parent,
            text=(
                "一行一条指令，# 开头是注释。支持：移动(方向或角度,秒) / 等待(秒) / "
                "点击(X%,Y%) / 滚轮(上|下|左|右,量[,X%,Y%]) / 传送(章节,地图[,大陆]，不用先回城) / "
                "瞬移(X,Y) / 当前位置() / 取坐标(目标) / 采集坐标(X,Y[,目标]) / 回城() / 采集(目标) / 跳转(槽位) / 停止()"
            ),
            foreground="#6b7280",
            wraplength=430,
            justify=tk.LEFT,
        ).pack(side=tk.BOTTOM, anchor=tk.W, pady=(6, 0))

        frame = ttk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True)
        self.cmd_text = tk.Text(frame, wrap=tk.NONE, undo=True, height=18, font=("Consolas", 10))
        ysb = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=self.cmd_text.yview)
        xsb = ttk.Scrollbar(frame, orient=tk.HORIZONTAL, command=self.cmd_text.xview)
        self.cmd_text.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        self.cmd_text.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.cmd_text.tag_configure("run", background="#fff3cd")
        self.cmd_text.bind("<<Modified>>", self._on_cmd_text_modified)
        self.cmd_text.bind("<Control-Return>", self._run_from_shortcut)

        log_frame = ttk.LabelFrame(parent, text="坐标输出", padding=4)
        log_frame.pack(fill=tk.BOTH, expand=False, pady=(6, 0))
        self.log = tk.Text(
            log_frame,
            height=8,
            wrap=tk.WORD,
            state=tk.DISABLED,
            font=("Consolas", 9),
        )
        log_sb = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log.yview)
        self.log.configure(yscrollcommand=log_sb.set)
        self.log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_sb.pack(side=tk.RIGHT, fill=tk.Y)

        self._load_slot_into_editor()

    # ------------------------------------------------------------ 功能玩法

    def _build_play_tab(self, parent: ttk.Frame) -> None:
        nav = ttk.Frame(parent)
        nav.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(nav, text="‹ 返回首页", command=lambda: self._switch_mode("home")).pack(side=tk.LEFT)
        ttk.Button(nav, text="辅助工具", command=lambda: self._switch_mode("assist")).pack(side=tk.RIGHT)

        ttk.Label(
            parent,
            text="功能玩法",
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(anchor=tk.W, pady=(0, 6))

        # 功能选择：默认什么都不选，点哪个才在下面显示哪个
        self._play_buttons: Dict[str, tk.Button] = {}
        self._play_panels: Dict[str, ttk.LabelFrame] = {}
        self._play_current = None
        self._guild_rows: List[Dict[str, Any]] = []
        self._guild_polling = False
        self._guild_teams_cache: Dict[tuple, Dict[str, Any]] = {}
        self._guild_teams_loading = False
        self._guild_teams_key = None
        self._guild_exporting = False
        self._guild_export_pending = False
        self._guild_export_rows: List[Dict[str, Any]] = []
        self._guild_export_index = 0
        self._guild_export_errors: List[str] = []
        self._guild_export_retry = 0

        chooser = ttk.Frame(parent)
        chooser.pack(fill=tk.X, pady=(0, 8))
        for col in range(2):
            chooser.columnconfigure(col, weight=1)
        # 功能玩法：极速快乐 + 跳一跳 + 百炼营地官方接口 + 公会情报
        play_items = [
            ("fast", "极速快乐"),
            ("plank", "跳一跳"),
            ("treasure", "找藏宝图"),
            ("camp", "百炼营地"),
            ("guild", "公会情报"),
        ]
        for index, (key, text) in enumerate(play_items):
            row, col = divmod(index, 2)
            span = 2 if index == len(play_items) - 1 and len(play_items) % 2 else 1
            button = tk.Button(
                chooser, text=text, command=lambda k=key: self._play_select(k),
                relief=tk.FLAT, bd=0, padx=10, pady=8, cursor="hand2",
                bg="#eef2ff", fg="#1e3a8a",
                activebackground="#dbeafe", activeforeground="#1e3a8a",
                font=("Microsoft YaHei UI", 10, "bold"),
            )
            button.grid(
                row=row, column=col, columnspan=span, sticky="ew",
                padx=(0 if col == 0 else 6, 0), pady=(0, 6),
            )
            self._play_buttons[key] = button

        content = ttk.Frame(parent)
        content.pack(fill=tk.BOTH, expand=True)
        self._play_content = content

        # ---- 跳一跳（秘境探宝） ----
        plank = ttk.LabelFrame(content, text="跳一跳（秘境探宝自动跳）", padding=8)
        self.plank_status = tk.StringVar(value="进入秘境探宝后点「开始自动跳」")
        ttk.Label(
            plank, textvariable=self.plank_status, foreground="#1a4d8f",
            wraplength=440, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 6))
        ttk.Label(
            plank,
            text="先进入游戏「秘境探宝」，再点开始；会自动选力度连续跳。",
            foreground="#7a5b00",
            wraplength=440,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 6))
        plank_btns = ttk.Frame(plank)
        plank_btns.pack(fill=tk.X, pady=(0, 6))
        self.plank_run_btn = ttk.Button(
            plank_btns, text="开始自动跳", width=12, style="Accent.TButton",
            command=self.toggle_plank,
        )
        self.plank_run_btn.pack(side=tk.LEFT)
        plank_log_frame = ttk.Frame(plank)
        plank_log_frame.pack(fill=tk.BOTH, expand=True)
        self.plank_log_text = tk.Text(
            plank_log_frame, height=6, wrap=tk.WORD, state=tk.DISABLED,
            font=("Microsoft YaHei UI", 9), background="#f8fafc",
        )
        plank_sb = ttk.Scrollbar(
            plank_log_frame, orient=tk.VERTICAL, command=self.plank_log_text.yview
        )
        self.plank_log_text.configure(yscrollcommand=plank_sb.set)
        self.plank_log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        plank_sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._plank_running = False
        self._plank_last = ""
        self._append_plank_log("跳一跳：进入秘境探宝后点「开始自动跳」。")
        self._play_panels["plank"] = plank

        # ---- 找藏宝图 ----
        treasure = ttk.LabelFrame(content, text="找藏宝图（读取线索找藏宝图）", padding=8)
        self.treasure_status_var = tk.StringVar(
            value="点「读取线索」查看背包藏宝图，点「开始找藏宝图」自动执行"
        )
        ttk.Label(
            treasure, textvariable=self.treasure_status_var, foreground="#1a4d8f",
            wraplength=440, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 4))
        ttk.Label(
            treasure,
            text="自动读取背包里的藏宝图线索和位置，匹配路线传送后开启、领取；"
                 "需要游戏已进入主界面。",
            foreground="#7a5b00", wraplength=440, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 6))
        treasure_btns = ttk.Frame(treasure)
        treasure_btns.pack(fill=tk.X, pady=(0, 6))
        self.treasure_read_btn = ttk.Button(
            treasure_btns, text="读取线索", width=12,
            command=self.read_treasure_clues,
        )
        self.treasure_read_btn.pack(side=tk.LEFT)
        self.treasure_run_btn = ttk.Button(
            treasure_btns, text="开始找藏宝图", width=14, style="Accent.TButton",
            command=self.run_treasure_hunt,
        )
        self.treasure_run_btn.pack(side=tk.LEFT, padx=(6, 0))
        self.treasure_stop_btn = ttk.Button(
            treasure_btns, text="停止", width=8,
            command=self.stop_treasure_hunt,
        )
        self.treasure_stop_btn.pack(side=tk.LEFT, padx=(6, 0))
        treasure_log_frame = ttk.Frame(treasure)
        treasure_log_frame.pack(fill=tk.BOTH, expand=True)
        self.treasure_log_text = tk.Text(
            treasure_log_frame, height=8, wrap=tk.WORD, state=tk.DISABLED,
            font=("Microsoft YaHei UI", 9), background="#f8fafc",
        )
        treasure_sb = ttk.Scrollbar(
            treasure_log_frame, orient=tk.VERTICAL, command=self.treasure_log_text.yview
        )
        self.treasure_log_text.configure(yscrollcommand=treasure_sb.set)
        self.treasure_log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        treasure_sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._treasure_running = False
        self._treasure_stop = threading.Event()
        self._treasure_events: "queue.Queue[tuple]" = queue.Queue()
        self._treasure_runner = None
        self._append_treasure_log("找藏宝图：先进入游戏主界面，再点「读取线索」或「开始找藏宝图」。")
        self.root.after(200, self._treasure_tick)
        self._play_panels["treasure"] = treasure

        # ---- 百炼营地（微信小程序官方接口） ----
        camp = ttk.LabelFrame(content, text="百炼营地", padding=8)
        camp_top = ttk.Frame(camp)
        camp_top.pack(fill=tk.X, pady=(0, 2))
        ttk.Label(
            camp_top, text="百炼营地福利活动",
            font=("Microsoft YaHei UI", 10, "bold"), foreground="#1e3a8a",
        ).pack(side=tk.LEFT)
        self.camp_reset_var = tk.StringVar(value="")
        ttk.Label(camp_top, textvariable=self.camp_reset_var, foreground="#1a4d8f").pack(side=tk.RIGHT)

        camp_cfg_state = self.config.get("camp_official")
        if not isinstance(camp_cfg_state, dict):
            camp_cfg_state = {}
        camp_keys = camp_cfg_state.get("keys")
        if not isinstance(camp_keys, dict):
            camp_keys = {}
        month_now = date.today().strftime("%Y-%m")
        initial_snapshot = camp_cfg_state.get("snapshot")
        if not isinstance(initial_snapshot, dict):
            initial_snapshot = {}
        initial_month = str(initial_snapshot.get("start_at") or "")[:7] or month_now
        self.camp_unionid_var = tk.StringVar(value=str(camp_cfg_state.get("unionid") or ""))
        self.camp_key_var = tk.StringVar(
            value=str(camp_keys.get(initial_month) or camp_cfg_state.get("key") or "")
        )
        self.camp_month_var = tk.StringVar(value=initial_month)

        camp_cfg = ttk.Frame(camp)
        camp_cfg.pack(fill=tk.X, pady=(0, 4))
        camp_cfg.columnconfigure(1, weight=1)
        ttk.Label(camp_cfg, text="账号").grid(row=0, column=0, sticky=tk.W)
        self.camp_unionid_entry = ttk.Entry(camp_cfg, textvariable=self.camp_unionid_var)
        self.camp_unionid_entry.grid(row=0, column=1, sticky=tk.EW, padx=(4, 6))
        self.camp_current_btn = ttk.Button(
            camp_cfg, text="当前账号", width=8, command=self._camp_use_current_clicked,
        )
        self.camp_current_btn.grid(row=0, column=2, sticky=tk.E, padx=(0, 4))
        self.camp_load_btn = ttk.Button(
            camp_cfg, text="读取", width=6, command=self._camp_load_clicked,
        )
        self.camp_load_btn.grid(row=0, column=3, rowspan=2, sticky=tk.NS)
        ttk.Label(camp_cfg, text="活动 key").grid(row=1, column=0, sticky=tk.W, pady=(3, 0))
        key_row = ttk.Frame(camp_cfg)
        key_row.grid(row=1, column=1, sticky=tk.EW, padx=(4, 6), pady=(3, 0))
        self.camp_key_entry = ttk.Entry(key_row, textvariable=self.camp_key_var, width=12)
        self.camp_key_entry.pack(side=tk.LEFT)
        self.camp_month_box = ttk.Combobox(
            key_row, textvariable=self.camp_month_var, state="readonly", width=9,
            values=sorted(set(camp_keys) | {initial_month}),
        )
        self.camp_month_box.pack(side=tk.LEFT, padx=(8, 0))
        self.camp_month_box.bind(
            "<<ComboboxSelected>>", lambda _event: self._camp_month_selected(),
        )
        self.camp_auto_btn = ttk.Button(
            key_row, text="自动", width=5, command=self._camp_auto_discover_clicked,
        )
        self.camp_auto_btn.pack(side=tk.LEFT, padx=(6, 0))
        for _entry in (self.camp_unionid_entry, self.camp_key_entry):
            _entry.bind("<Return>", lambda _event: self._camp_load_clicked())

        self.camp_title_var = tk.StringVar(value="")
        ttk.Label(
            camp, textvariable=self.camp_title_var, foreground="#1f2937",
            wraplength=440, justify=tk.LEFT,
        ).pack(anchor=tk.W)
        self.camp_status_var = tk.StringVar(value="")
        ttk.Label(
            camp, textvariable=self.camp_status_var, foreground="#1a4d8f",
            wraplength=440, justify=tk.LEFT,
        ).pack(anchor=tk.W)
        self.camp_hint_var = tk.StringVar(value="")
        ttk.Label(
            camp, textvariable=self.camp_hint_var, foreground="#7a5b00",
            wraplength=440, justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(0, 4))

        camp_page = ttk.Frame(camp)
        camp_page.pack(fill=tk.BOTH, expand=True)
        self.camp_canvas = tk.Canvas(
            camp_page, width=420, height=430, highlightthickness=0, bd=0,
            background="#2f6b2f",
        )
        camp_vsb = ttk.Scrollbar(
            camp_page, orient=tk.VERTICAL, command=self.camp_canvas.yview,
        )
        self.camp_canvas.configure(yscrollcommand=camp_vsb.set)
        self.camp_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        camp_vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.camp_canvas.bind("<MouseWheel>", self._camp_on_wheel)
        self._camp_images: Dict[str, Any] = {}
        self._camp_events: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._camp_busy = False
        self._camp_loaded_once = False
        self._camp_hint_text = ""
        snapshot = camp_cfg_state.get("snapshot")
        self._camp_snapshot: Dict[str, Any] = snapshot if isinstance(snapshot, dict) else {}
        self._camp_build_page()
        self._camp_last_day = date.today().isoformat()
        self._camp_refresh()
        self.root.after(1000, self._camp_tick)
        self._play_panels["camp"] = camp

        # ---- 公会情报（内嵌）----
        guild = ttk.LabelFrame(content, text="公会情报", padding=8)
        self._build_guild_panel(guild)
        self._play_panels["guild"] = guild

        # ---- 极速快乐（快乐刷金 / 刷木 + 收益统计）----
        fast = ttk.LabelFrame(content, text="极速快乐", padding=8)
        fast.columnconfigure(4, weight=1)
        ttk.Label(fast, text="模式", foreground="#1e3a8a").grid(
            row=0, column=0, sticky=tk.W
        )
        self.assist_fast_mode_var = tk.StringVar(value="快乐刷金")
        self.assist_fast_mode_box = ttk.Combobox(
            fast,
            textvariable=self.assist_fast_mode_var,
            state="readonly",
            width=10,
            values=("快乐刷金", "刷木", "刷肉"),
        )
        self.assist_fast_mode_box.grid(row=0, column=1, sticky=tk.W, padx=6)
        self.assist_fast_mode_box.bind(
            "<<ComboboxSelected>>", lambda _e: self._on_fast_mode_change()
        )
        self.assist_fast_btn = ttk.Button(
            fast,
            text="开始",
            width=8,
            style="Accent.TButton",
            command=self.toggle_fast_farm,
        )
        self.assist_fast_btn.grid(row=0, column=2, sticky=tk.W, padx=(6, 0))
        self.assist_fast_monsters_btn = ttk.Button(
            fast, text="选择怪物", width=9, command=self.toggle_fast_monster_panel,
        )
        self.assist_fast_monsters_btn.grid(row=0, column=3, sticky=tk.W, padx=(6, 0))
        self.assist_fast_monsters_var = tk.StringVar(value="刷金怪物：8 只")
        self.assist_fast_monsters_label = ttk.Label(
            fast, textvariable=self.assist_fast_monsters_var, foreground="#1a4d8f",
        )
        self.assist_fast_monsters_label.grid(row=0, column=4, sticky=tk.W, padx=6)

        # 勾选怪物：直接在这下面勾，不做弹框
        self._fast_monster_vars: Dict[str, tk.BooleanVar] = {}
        self.assist_fast_monsters_frame = ttk.Frame(fast)
        self.assist_fast_monsters_frame.grid(
            row=1, column=0, columnspan=5, sticky=tk.W, pady=(6, 0)
        )
        _selected = set(self._fast_gold_selected())
        for _i, (_name, _x, _y) in enumerate(FAST_GOLD_ROUTE):
            _var = tk.BooleanVar(value=_name in _selected)
            ttk.Checkbutton(
                self.assist_fast_monsters_frame,
                text=_name,
                variable=_var,
                command=self._on_fast_monster_toggle,
            ).grid(row=_i // 2, column=_i % 2, sticky=tk.W, padx=(0, 18), pady=1)
            self._fast_monster_vars[_name] = _var
        self.assist_fast_monsters_frame.grid_remove()

        # 每小时金币上限 / 定时停止
        self.assist_fast_cap_on_var = tk.BooleanVar(
            value=bool(self._fast_limit_cfg().get("cap_enabled"))
        )
        self.assist_fast_cap_var = tk.StringVar(
            value=str(int(self._fast_limit_cfg().get("cap") or 0))
        )
        _timer_minutes = int(self._fast_limit_cfg().get("timer_minutes") or 0)
        self.assist_fast_timer_h_var = tk.StringVar(value=str(_timer_minutes // 60))
        self.assist_fast_timer_m_var = tk.StringVar(value=str(_timer_minutes % 60))
        limit_row = ttk.Frame(fast)
        limit_row.grid(row=2, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))
        self.assist_fast_cap_frame = limit_row
        ttk.Checkbutton(
            limit_row,
            text="每小时金币上限",
            variable=self.assist_fast_cap_on_var,
            command=self._on_fast_limit_change,
        ).pack(side=tk.LEFT)
        entry_cap = ttk.Entry(limit_row, textvariable=self.assist_fast_cap_var, width=8)
        entry_cap.pack(side=tk.LEFT, padx=(4, 2))
        ttk.Label(limit_row, text="金币（达到后休息到下一个整点自动继续）").pack(side=tk.LEFT)
        _start_minutes = int(self._fast_limit_cfg().get("start_delay_minutes") or 0)
        self.assist_fast_start_h_var = tk.StringVar(value=str(_start_minutes // 60))
        self.assist_fast_start_m_var = tk.StringVar(value=str(_start_minutes % 60))
        start_row = ttk.Frame(fast)
        start_row.grid(row=3, column=0, columnspan=5, sticky=tk.W, pady=(4, 0))
        ttk.Label(start_row, text="定时开始").pack(side=tk.LEFT)
        entry_sth = ttk.Entry(
            start_row, textvariable=self.assist_fast_start_h_var, width=4
        )
        entry_sth.pack(side=tk.LEFT, padx=(4, 1))
        ttk.Label(start_row, text="小时").pack(side=tk.LEFT)
        entry_stm = ttk.Entry(
            start_row, textvariable=self.assist_fast_start_m_var, width=4
        )
        entry_stm.pack(side=tk.LEFT, padx=(8, 1))
        ttk.Label(start_row, text="分钟（0 = 立即开始）").pack(side=tk.LEFT)

        timer_row = ttk.Frame(fast)
        timer_row.grid(row=4, column=0, columnspan=5, sticky=tk.W, pady=(2, 0))
        ttk.Label(timer_row, text="定时停止").pack(side=tk.LEFT)
        entry_h = ttk.Entry(timer_row, textvariable=self.assist_fast_timer_h_var, width=4)
        entry_h.pack(side=tk.LEFT, padx=(4, 1))
        ttk.Label(timer_row, text="小时").pack(side=tk.LEFT)
        entry_m = ttk.Entry(timer_row, textvariable=self.assist_fast_timer_m_var, width=4)
        entry_m.pack(side=tk.LEFT, padx=(8, 1))
        ttk.Label(timer_row, text="分钟（0 = 不启用）").pack(side=tk.LEFT)

        shutdown_row = ttk.Frame(fast)
        shutdown_row.grid(row=5, column=0, columnspan=5, sticky=tk.W, pady=(2, 0))
        _shutdown_minutes = int(self._fast_limit_cfg().get("shutdown_minutes") or 0)
        self.assist_fast_shutdown_h_var = tk.StringVar(
            value=str(_shutdown_minutes // 60)
        )
        self.assist_fast_shutdown_m_var = tk.StringVar(
            value=str(_shutdown_minutes % 60)
        )
        ttk.Label(shutdown_row, text="定时关机").pack(side=tk.LEFT)
        entry_sh = ttk.Entry(
            shutdown_row, textvariable=self.assist_fast_shutdown_h_var, width=4
        )
        entry_sh.pack(side=tk.LEFT, padx=(4, 1))
        ttk.Label(shutdown_row, text="小时").pack(side=tk.LEFT)
        entry_sm = ttk.Entry(
            shutdown_row, textvariable=self.assist_fast_shutdown_m_var, width=4
        )
        entry_sm.pack(side=tk.LEFT, padx=(8, 1))
        ttk.Label(shutdown_row, text="分钟（0 = 不启用）").pack(side=tk.LEFT)
        ttk.Button(
            shutdown_row, text="取消关机", width=9, command=self.cancel_shutdown,
        ).pack(side=tk.LEFT, padx=(8, 0))
        self.assist_fast_shutdown_tip = tk.StringVar(value="定时关机：未设置")
        ttk.Label(
            fast, textvariable=self.assist_fast_shutdown_tip,
            foreground="#64748b",
        ).grid(row=6, column=0, columnspan=5, sticky=tk.W, pady=(2, 0))

        for _w in (entry_cap, entry_h, entry_m, entry_sh, entry_sm, entry_sth, entry_stm):
            _w.bind("<FocusOut>", lambda _e: self._on_fast_limit_change())
            _w.bind("<Return>", lambda _e: self._on_fast_limit_change())

        self.assist_fast_gold_var = tk.StringVar(value="本轮金币 +0")
        self.assist_fast_today_var = tk.StringVar(value="今日金币 +0")
        self.assist_fast_rate_var = tk.StringVar(value="效率：-- 金币/小时")
        fast_stats = ttk.Frame(fast)
        fast_stats.grid(row=7, column=0, columnspan=5, sticky=tk.W, pady=(6, 0))
        ttk.Label(
            fast_stats, textvariable=self.assist_fast_gold_var, foreground="#b45309",
        ).pack(anchor=tk.W)
        ttk.Label(
            fast_stats, textvariable=self.assist_fast_today_var, foreground="#475569",
        ).pack(anchor=tk.W)
        ttk.Label(
            fast_stats, textvariable=self.assist_fast_rate_var, foreground="#4338ca",
        ).pack(anchor=tk.W)
        self.assist_fast_status = tk.StringVar(value="未开始")
        ttk.Label(
            fast, textvariable=self.assist_fast_status, foreground="#475569",
            wraplength=440, justify=tk.LEFT,
        ).grid(row=8, column=0, columnspan=5, sticky=tk.W, pady=(4, 0))

        # 极速快乐运行状态（toggle_fast_farm / _update_fast_farm_stats 里读写）
        self._fast_running = False
        self._fast_resting = False
        self._fast_waiting = False
        self._fast_start_at = 0.0
        self._fast_wait_mode = ""
        self._fast_wait_content = ""
        self._fast_restart_at = 0.0
        self._fast_stop_at = 0.0
        self._fast_content = ""
        self._fast_build = ""
        self._fast_auto = False
        self._fast_auto_at = 0.0
        self._fast_mode = ""
        self._shutdown_after_id = None
        self._shutdown_at = 0.0
        self._fast_shutdown_at = 0.0
        self._fast_gold_earned = 0
        self._fast_gold_last = None
        self._fast_wood_base = 0
        self._fast_wood_last = 0
        self._fast_meat_base = 0
        self._fast_meat_last = 0
        self._fast_started_at = 0.0
        self._fast_elapsed = 0.0
        self._fast_rate_frozen = False
        self._fast_pending = None
        self._fast_daily = self._load_fast_daily()
        self._fast_save_at = 0.0
        self._refresh_fast_daily_label()
        self._refresh_fast_monster_label()
        self._on_fast_mode_change()
        self._play_panels["fast"] = fast

        # 进页面先显示极速快乐
        self._play_select("fast")

    def _play_select(self, key: str) -> None:
        """点功能按钮：只显示选中功能的下面内容，并高亮按钮。"""
        panel = self._play_panels.get(key)
        if panel is None:
            return
        for widget in self._play_panels.values():
            try:
                widget.pack_forget()
            except Exception:  # noqa: BLE001
                pass
        panel.pack(fill=tk.BOTH, expand=True)
        self._play_current = key
        for name, button in self._play_buttons.items():
            if name == key:
                button.configure(
                    bg="#2563eb", fg="#ffffff",
                    activebackground="#1d4ed8", activeforeground="#ffffff",
                )
            else:
                button.configure(
                    bg="#eef2ff", fg="#1e3a8a",
                    activebackground="#dbeafe", activeforeground="#1e3a8a",
                )
        if key in ("plank", "guild", "fast") and not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        if key == "camp":
            try:
                self.root.after_idle(lambda: self.camp_canvas.yview_moveto(0.24))
            except tk.TclError:
                pass
            if not getattr(self, "_camp_loaded_once", False):
                self._camp_loaded_once = True
                self.root.after(150, self._camp_auto_refresh)

    # ------------------------------------------------------------ 找藏宝图

    def _treasure_emit(self, kind: str, value: Any = None) -> None:
        try:
            self._treasure_events.put((kind, value))
        except Exception:  # noqa: BLE001
            pass

    def _append_treasure_log(self, text: str) -> None:
        try:
            self.treasure_log_text.configure(state=tk.NORMAL)
            self.treasure_log_text.insert(tk.END, str(text) + "\n")
            self.treasure_log_text.see(tk.END)
            self.treasure_log_text.configure(state=tk.DISABLED)
        except tk.TclError:
            pass

    def _treasure_tick(self) -> None:
        try:
            while True:
                kind, value = self._treasure_events.get_nowait()
                if kind == "log":
                    self._append_treasure_log(str(value))
                elif kind == "status":
                    self.treasure_status_var.set(str(value))
                elif kind == "done":
                    self._treasure_running = False
        except queue.Empty:
            pass
        except Exception:  # noqa: BLE001
            pass
        try:
            running = bool(getattr(self, "_treasure_running", False))
            self.treasure_run_btn.configure(text="正在查找…" if running else "开始找藏宝图")
            self.treasure_run_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
            self.treasure_read_btn.configure(state=tk.DISABLED if running else tk.NORMAL)
        except (tk.TclError, AttributeError):
            pass
        try:
            self.root.after(200, self._treasure_tick)
        except tk.TclError:
            pass

    def _treasure_prepare_bridge(self):
        if not getattr(self.assist, "running", False):
            self.assist.start()
        bridge = getattr(self.assist, "bridge", None)
        if bridge is None:
            raise RuntimeError("还没连上游戏窗口")
        # 等待游戏页加载并确认 build / 运行时
        last = ""
        for _ in range(50):
            if self._treasure_stop.is_set():
                raise RuntimeError("已停止")
            installed = bridge.ensure_runtime(self.assist.names)
            if installed == "ok" or installed == "installed":
                break
            if installed.startswith("fail:"):
                raise RuntimeError(installed[5:])
            last = installed
            time.sleep(0.2)
        else:
            raise RuntimeError(last or "游戏页面尚未就绪")
        build = self.assist.current_build()
        if build and build != "65117":
            raise RuntimeError(f"当前游戏版本 {build} 未适配找藏宝图（只适配 65117）")
        ret = bridge.eval_js(TREASURE_RUNTIME_JS)
        if str(ret) != "ok":
            raise RuntimeError(f"找藏宝图脚本注入失败：{ret}")
        return bridge, build

    def read_treasure_clues(self) -> None:
        if getattr(self, "_treasure_running", False):
            return
        self._treasure_stop.clear()
        threading.Thread(target=self._treasure_read_worker, daemon=True).start()

    def _treasure_read_worker(self) -> None:
        self._treasure_running = True
        try:
            self._treasure_emit("status", "正在读取背包藏宝图线索…")
            bridge, _build = self._treasure_prepare_bridge()
            raw = bridge.eval_js("window.__zzTreasure.scan()")
            data = json.loads(str(raw or "{}"))
            if not data.get("ok"):
                raise RuntimeError(str(data.get("error") or "读取失败"))
            items = data.get("items") or []
            if not items:
                self._treasure_emit("log", "背包里没有可用的藏宝图。")
                self._treasure_emit("status", "没有可用藏宝图")
                return
            self._treasure_emit("log", f"找到 {len(items)} 张可用藏宝图：")
            for index, item in enumerate(items, 1):
                status = ""
                if item.get("completed"):
                    status = "（任务已完成，可领取）"
                elif item.get("taskStatus") is not None:
                    status = f"（任务状态 {item.get('taskStatus')}）"
                self._treasure_emit(
                    "log",
                    f"[{index}] {item.get('clue') or '(无线索)'}\n"
                    f"     位置：{item.get('position') or '-'}{status} 实例：{item.get('instanceId')}",
                )
            self._treasure_emit("status", f"共 {len(items)} 张可用藏宝图")
        except Exception as exc:  # noqa: BLE001
            self._treasure_emit("log", f"读取线索失败：{exc}")
            self._treasure_emit("status", "读取失败")
        finally:
            self._treasure_emit("done")

    def run_treasure_hunt(self) -> None:
        if getattr(self, "_treasure_running", False):
            return
        self._treasure_stop.clear()
        self._treasure_running = True
        threading.Thread(target=self._treasure_worker, daemon=True).start()

    def stop_treasure_hunt(self) -> None:
        self._treasure_stop.set()
        runner = getattr(self, "_treasure_runner", None)
        if runner is not None:
            try:
                runner.stop()
            except Exception:  # noqa: BLE001
                pass
        self._treasure_emit("status", "正在停止找藏宝图…")

    def _treasure_worker(self) -> None:
        try:
            bridge, build = self._treasure_prepare_bridge()
            raw = bridge.eval_js("window.__zzTreasure.scan()")
            data = json.loads(str(raw or "{}"))
            if not data.get("ok"):
                raise RuntimeError(str(data.get("error") or "读取藏宝图失败"))
            items = data.get("items") or []
            if not items:
                self._treasure_emit("log", "背包里没有可用的藏宝图。")
                self._treasure_emit("status", "没有可用藏宝图")
                return
            routes = load_treasure_routes()
            if not routes:
                raise RuntimeError("没有藏宝图路线数据（app/treasure_routes.json）")
            self._treasure_emit("status", f"共 {len(items)} 张藏宝图，开始查找…")
            claimed = 0
            for index, item in enumerate(items, 1):
                if self._treasure_stop.is_set():
                    break
                clue = str(item.get("clue") or "")
                instance_id = str(item.get("instanceId") or "")
                self._treasure_emit("status", f"[{index}/{len(items)}] {clue or instance_id}")
                route = match_treasure_route(routes, clue)
                if route is None:
                    self._treasure_emit(
                        "log",
                        f"[{index}/{len(items)}] 没有匹配到路线：{clue or '(无线索)'}，跳过",
                    )
                    continue
                self._treasure_emit("log", f"[{index}/{len(items)}] 线索：{clue}")
                self._treasure_emit("log", f"    匹配路线：{route.get('raw_keyword')}")
                # 1) 执行路线（传送 / 移动 / 等待）
                done = threading.Event()
                outcome = {"ok": False, "msg": ""}

                def _on_finished(ok: bool, msg: str) -> None:
                    outcome["ok"] = ok
                    outcome["msg"] = msg
                    done.set()

                runner = InstructionRunner(
                    lambda: getattr(self.assist, "bridge", None),
                    log=lambda msg: self._treasure_emit("log", str(msg)),
                    on_finished=_on_finished,
                )
                self._treasure_runner = runner
                try:
                    runner.start(
                        f"找藏宝图路线 {route.get('raw_keyword')}",
                        route.get("content") or "",
                        load_mapping(),
                        build=build or None,
                        slots={1: route.get("content") or ""},
                        start_slot=1,
                        silent_slot=True,
                    )
                except Exception as exc:  # noqa: BLE001
                    self._treasure_emit("log", f"    路线启动失败：{exc}")
                    continue
                while not done.is_set() and not self._treasure_stop.is_set():
                    time.sleep(0.1)
                if done.is_set() and not outcome["ok"]:
                    self._treasure_emit("log", f"    路线执行失败：{outcome['msg']}")
                    continue
                if self._treasure_stop.is_set():
                    try:
                        runner.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    break
                # 2) 原生加载 / 开启 / 领取
                self._treasure_emit("status", f"到达线索位置，正在开启藏宝图…")
                ret = bridge.eval_js(
                    "window.__zzTreasure.process(%s)" % json.dumps(instance_id)
                )
                if str(ret) != "ok":
                    self._treasure_emit("log", f"    原生开启未启动：{ret}")
                    continue
                deadline = time.time() + 40.0
                state = {}
                while time.time() < deadline and not self._treasure_stop.is_set():
                    try:
                        state = json.loads(str(bridge.eval_js("window.__zzTreasure.status()") or "{}"))
                    except Exception:  # noqa: BLE001
                        state = {}
                    if not state.get("busy") and state.get("phase") in ("done", "error"):
                        break
                    time.sleep(0.25)
                if self._treasure_stop.is_set():
                    break
                if state.get("phase") == "error":
                    self._treasure_emit("log", f"    开启/领取失败：{state.get('error') or '未知错误'}")
                    continue
                if state.get("phase") != "done":
                    self._treasure_emit("log", "    开启/领取超时，请检查游戏界面")
                    continue
                result = state.get("result") or {}
                if result.get("status") == "exhausted":
                    self._treasure_emit("log", "    今日藏宝图次数已用完，停止。")
                    break
                if result.get("status") == "claimed":
                    claimed += 1
                    self._treasure_emit("log", f"    已领取：{clue}")
            if not self._treasure_stop.is_set():
                self._treasure_emit("status", f"找藏宝图完成，成功领取 {claimed} 张")
                self._treasure_emit("log", f"找藏宝图完成，共领取 {claimed} 张。")
            else:
                self._treasure_emit("status", "已停止找藏宝图")
        except Exception as exc:  # noqa: BLE001
            self._treasure_emit("log", f"找藏宝图失败：{exc}")
            self._treasure_emit("status", "执行失败")
        finally:
            self._treasure_runner = None
            self._treasure_emit("done")

    # ------------------------------------------------------------ 跳一跳

    def _append_plank_log(self, text: str) -> None:
        widget = getattr(self, "plank_log_text", None)
        if widget is None:
            return
        try:
            state = str(widget.cget("state"))
            if state == tk.DISABLED:
                widget.configure(state=tk.NORMAL)
            widget.insert(tk.END, str(text) + "\n")
            widget.see(tk.END)
            if state == tk.DISABLED:
                widget.configure(state=tk.DISABLED)
        except tk.TclError:
            pass

    def _plank_reset_button(self) -> None:
        try:
            self.plank_run_btn.configure(text="开始自动跳")
        except tk.TclError:
            pass

    def _plank_eval(self, expression: str) -> Any:
        bridge = getattr(self.assist, "bridge", None)
        if bridge is None:
            raise RuntimeError("还没连上游戏窗口")
        return bridge.eval_js(expression)

    def _stop_plank(self, quiet: bool = False) -> None:
        try:
            self._plank_eval(
                "(window.__zzAssist&&window.__zzAssist.autoJumpStop"
                "&&window.__zzAssist.autoJumpStop(),'ok')"
            )
        except Exception as exc:  # noqa: BLE001
            if not quiet:
                self._append_plank_log("停止失败：%s" % exc)
        self._plank_running = False
        self._plank_reset_button()
        try:
            self.plank_status.set("已停止" if not quiet else "已关闭")
        except tk.TclError:
            pass
        if not quiet:
            self._append_plank_log("已停止自动跳")

    def toggle_plank(self) -> None:
        if getattr(self, "_plank_running", False):
            self._stop_plank()
            return
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        try:
            raw = self._plank_eval(
                "(function(){try{var a=window.__zzAssist;"
                "if(!a||!a.autoJumpStart)return JSON.stringify({ok:false,message:'运行时还没注入'});"
                "return JSON.stringify(a.autoJumpStart({}));}"
                "catch(e){return JSON.stringify({ok:false,message:String((e&&e.message)||e)})}})()"
            )
            data = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception as exc:  # noqa: BLE001
            try:
                self.plank_status.set("启动失败：%s" % exc)
            except tk.TclError:
                pass
            return
        if not isinstance(data, dict) or not data.get("ok"):
            message = ""
            if isinstance(data, dict):
                message = str(data.get("message") or "")
            try:
                self.plank_status.set(message or "启动失败")
            except tk.TclError:
                pass
            self._append_plank_log(message or "启动失败")
            return
        self._plank_running = True
        self._plank_last = ""
        try:
            self.plank_run_btn.configure(text="停止")
            self.plank_status.set("自动跳中…")
        except tk.TclError:
            pass
        self._append_plank_log("开始自动跳（秘境探宝）")
        self.root.after(300, self._plank_poll)

    def _plank_poll(self) -> None:
        if not getattr(self, "_plank_running", False):
            return
        try:
            raw = self._plank_eval(
                "(function(){try{var a=window.__zzAssist;"
                "return a&&a.autoJumpState?JSON.stringify(a.autoJumpState()):'{}';}"
                "catch(e){return '{}'}})()"
            )
            state = json.loads(raw) if isinstance(raw, str) else (raw or {})
            if not isinstance(state, dict):
                state = {}
        except Exception as exc:  # noqa: BLE001
            self._plank_running = False
            self._plank_reset_button()
            try:
                self.plank_status.set("读取状态失败：%s" % exc)
            except tk.TclError:
                pass
            return
        last = str(state.get("last") or "")
        if last and last != self._plank_last:
            self._plank_last = last
            self._append_plank_log(last)
        error = str(state.get("error") or "")
        if error:
            self._plank_running = False
            self._plank_reset_button()
            try:
                self.plank_status.set("失败：" + error)
            except tk.TclError:
                pass
            self._append_plank_log("失败：" + error)
            return
        if not state.get("running"):
            self._plank_running = False
            self._plank_reset_button()
            try:
                self.plank_status.set("已结束：" + (last or "完成"))
            except tk.TclError:
                pass
            self._append_plank_log("自动跳结束：" + (last or "完成"))
            return
        try:
            jumps = int(state.get("jumps") or 0)
        except (TypeError, ValueError):
            jumps = 0
        text = "自动跳中：已跳 %d 次" % jumps
        if last:
            text += " · " + last
        try:
            self.plank_status.set(text)
        except tk.TclError:
            pass
        try:
            self.root.after(500, self._plank_poll)
        except tk.TclError:
            pass

    # ------------------------------------------------------------ 百炼营地（官方接口）

    @staticmethod
    def _camp_to_int(value: Any):
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _camp_calendar_signed(client: CampOfficial):
        """返回今天是否已签到；日历读取失败时返回 None，页面显示“状态未知”。"""
        try:
            calendar = client.sign_calendar()
        except CampOfficialError:
            return None
        if not isinstance(calendar, dict) or calendar.get("code") not in (0, "0"):
            return None
        calendar_data = calendar.get("data")
        if not isinstance(calendar_data, dict):
            return None
        calendar_list = calendar_data.get("calendar_list") or []
        today = date.today().isoformat()
        return any(
            str(item.get("date") or "")[:10] == today
            for item in calendar_list
            if isinstance(item, dict)
        )

    def _camp_cfg_state(self) -> Dict[str, Any]:
        data = self.config.get("camp_official")
        if not isinstance(data, dict):
            data = {}
            self.config["camp_official"] = data
        keys = data.get("keys")
        if not isinstance(keys, dict):
            keys = {}
            data["keys"] = keys
        return data

    def _camp_credentials(self):
        unionid = self.camp_unionid_var.get().strip()
        key = self.camp_key_var.get().strip()
        return unionid, key

    def _camp_save_credentials(self) -> None:
        unionid, key = self._camp_credentials()
        data = self._camp_cfg_state()
        data["unionid"] = unionid
        data["key"] = key
        self._save_config_async()

    @staticmethod
    def _camp_unionid_js() -> str:
        """从当前游戏登录态里取微信 unionid；不弹二维码，直接用游戏已经登录的身份。"""
        return (
            "JSON.stringify((function(){try{"
            "var info=(window.FNSdk&&window.FNSdk.loginInfo)||{};"
            "var cache=(window.AladinSDK&&typeof window.AladinSDK.loginCache==='object')"
            "?window.AladinSDK.loginCache:{};"
            "var list=[info.union_id,info.mini_unionid,info.unionid,"
            "cache.union_id,cache.mini_unionid,cache.unionid];"
            "var pick='';"
            "for(var i=0;i<list.length;i++){if(typeof list[i]==='string'&&list[i]){pick=list[i];break}}"
            "return {unionId:pick,openId:info.openid||info.mini_openid||'',"
            "nickname:info.nickname||'',appId:info.mini_appid||''};"
            "}catch(e){return {error:String((e&&e.message)||e)}}})())"
        )

    def _camp_use_current_clicked(self) -> None:
        """读取当前游戏账号的 unionid，成功后自动去官方社区页找当月活动 key。"""
        if getattr(self, "_camp_busy", False):
            return
        self._camp_busy = True
        self._camp_set_loading(True)
        self._camp_hint_text = "正在读取当前游戏账号…"
        self._camp_refresh_hint()
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        expr = self._camp_unionid_js()

        def work() -> None:
            event: Dict[str, Any] = {"kind": "unionid", "ok": False}
            last_error = ""
            for _ in range(20):
                try:
                    raw = self.assist.bridge.eval_js(expr)
                    data = json.loads(raw or "{}")
                    unionid = str(data.get("unionId") or "").strip()
                    if unionid:
                        event.update(
                            ok=True,
                            unionid=unionid,
                            openid=str(data.get("openId") or ""),
                            nickname=str(data.get("nickname") or ""),
                            app_id=str(data.get("appId") or ""),
                        )
                        break
                    last_error = str(data.get("error") or "当前页面没有登录 unionid")
                except Exception as exc:  # noqa: BLE001
                    last_error = str(exc)
                time.sleep(0.3)
            if not event.get("ok"):
                event["error"] = last_error or "没有读到当前游戏账号，请先进入游戏主界面后重试"
            self._camp_events.put(event)

        threading.Thread(target=work, daemon=True).start()

    def _camp_set_loading(self, loading: bool) -> None:
        for name in ("camp_load_btn", "camp_auto_btn", "camp_current_btn"):
            button = getattr(self, name, None)
            if button is None:
                continue
            try:
                button.configure(state=tk.DISABLED if loading else tk.NORMAL)
                if name == "camp_load_btn":
                    button.configure(text="读取中" if loading else "读取")
            except tk.TclError:
                pass

    def _camp_refresh_hint(self) -> None:
        try:
            self.camp_hint_var.set(
                self._camp_hint_text
                or "数据来自官方接口；点「当前账号」可直接复用游戏登录的微信身份，"
                "没有当月 key 时会自动从官方社区页获取。签到/抽奖会消耗账号次数。"
            )
        except tk.TclError:
            pass

    def _camp_saved_key(self, month: str) -> str:
        data = self._camp_cfg_state()
        keys = data.get("keys") or {}
        if not isinstance(keys, dict):
            return ""
        return str(keys.get(month) or "").strip()

    def _camp_auto_refresh(self) -> None:
        """进入营地或跨月时：有当月 key 就读取，没有就自动去官方社区页找。"""
        month = date.today().strftime("%Y-%m")
        key = self._camp_saved_key(month)
        if key:
            self.camp_key_var.set(key)
            self._camp_fetch_async()
            return
        self._camp_auto_discover_async()

    def _camp_auto_discover_clicked(self) -> None:
        unionid, _key = self._camp_credentials()
        if not unionid:
            # 没填账号时先尝试读当前游戏登录态，读到了再自动找 key。
            self._camp_use_current_clicked()
            return
        self._camp_auto_discover_async(manual=True)

    def _camp_auto_discover_async(self, manual: bool = False) -> None:
        if getattr(self, "_camp_busy", False):
            return
        unionid, _key = self._camp_credentials()
        if not unionid:
            self._camp_hint_text = "请先填写 unionid，才能自动获取活动 key。"
            self._camp_refresh_hint()
            return
        data = self._camp_cfg_state()
        data["unionid"] = unionid
        self._save_config_async()
        self._camp_busy = True
        self._camp_set_loading(True)
        self._camp_hint_text = "正在从官方社区页自动获取活动 key…"
        self._camp_refresh_hint()

        def work() -> None:
            event: Dict[str, Any] = {
                "kind": "discover", "ok": False, "unionid": unionid,
                "manual": bool(manual),
            }
            try:
                client = CampOfficial(unionid, "")
                found = client.discover_activity_keys()
                if not found:
                    raise CampOfficialError("官方社区页没有找到活动入口")
                items = []
                errors = []
                for item in found:
                    key = str(item.get("key") or "").strip()
                    if not key:
                        continue
                    try:
                        info = parse_conf(
                            CampOfficial(unionid, key).fetch_conf()
                        )
                    except Exception as exc:  # noqa: BLE001
                        errors.append("%s：%s" % (key, exc))
                        continue
                    if not info.get("id") or not str(info.get("start_at") or "").strip():
                        errors.append("%s：不是可用的福利活动配置" % key)
                        continue
                    items.append({
                        "key": key,
                        "title": str(item.get("title") or ""),
                        "info": info,
                    })
                if not items:
                    detail = errors[0] if errors else "没有可用的 key"
                    raise CampOfficialError("读取活动配置失败：%s" % detail)
                event.update(ok=True, items=items)
            except Exception as exc:  # noqa: BLE001
                event["error"] = str(exc)
            self._camp_events.put(event)

        threading.Thread(target=work, daemon=True).start()

    def _camp_month_selected(self) -> None:
        month = self.camp_month_var.get().strip()
        data = self._camp_cfg_state()
        key = str((data.get("keys") or {}).get(month) or "")
        if not key:
            self._camp_hint_text = "%s 还没有保存 key，请手动填写后点「读取」。" % month
            self._camp_refresh_hint()
            return
        self.camp_key_var.set(key)
        self._camp_load_clicked()

    def _camp_load_clicked(self) -> None:
        unionid, key = self._camp_credentials()
        if not unionid:
            self._camp_use_current_clicked()
            return
        if not key:
            self._camp_auto_discover_async()
            return
        self._camp_save_credentials()
        self._camp_fetch_async()

    def _camp_fetch_async(self, keep_hint: bool = False) -> None:
        if getattr(self, "_camp_busy", False):
            return
        unionid, key = self._camp_credentials()
        if not unionid or not key:
            self._camp_hint_text = "请先填写 unionid 和当月活动 key。"
            self._camp_refresh_hint()
            return
        self._camp_busy = True
        self._camp_set_loading(True)
        if not keep_hint:
            self._camp_hint_text = "正在连接官方接口读取活动…"
            self._camp_refresh_hint()

        def work() -> None:
            event: Dict[str, Any] = {
                "kind": "refresh", "ok": False, "key": key, "unionid": unionid,
            }
            try:
                client = CampOfficial(unionid, key)
                info = parse_conf(client.fetch_conf())
                info["signed_today"] = self._camp_calendar_signed(client)
                info["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                event.update(ok=True, info=info)
            except Exception as exc:  # noqa: BLE001
                event["error"] = str(exc)
            self._camp_events.put(event)

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _camp_reply_message(action: str, reply: Dict[str, Any]) -> str:
        data = reply.get("data") if isinstance(reply, dict) else None
        candidates = []
        if isinstance(data, dict):
            candidates.append(data)
            if isinstance(data.get("prize"), dict):
                candidates.append(data["prize"])
            if isinstance(data.get("reward"), dict):
                candidates.append(data["reward"])
        for item in candidates:
            for name in ("title", "prize_title", "reward_title", "name"):
                value = item.get(name)
                if value:
                    return str(value)
        return "签到成功" if action == "sign" else "抽奖成功"

    def _camp_action(self, action: str) -> None:
        if getattr(self, "_camp_busy", False):
            return
        unionid, key = self._camp_credentials()
        if not unionid or not key:
            self._camp_hint_text = "请先读取官方活动，再操作。"
            self._camp_refresh_hint()
            return
        info = self._camp_snapshot if isinstance(self._camp_snapshot, dict) else {}
        label = "签到" if action == "sign" else "抽奖"
        remaining = self._camp_to_int(info.get("lottery_remaining"))
        if action == "sign" and info.get("signed_today") is True:
            messagebox.showinfo(
                "百炼营地", "官方签到记录显示今天已经签到过了。", parent=self.root,
            )
            return
        if action == "lottery" and remaining is not None and remaining <= 0:
            messagebox.showinfo(
                "百炼营地", "官方显示今日抽奖次数已经用完。", parent=self.root,
            )
            return
        detail = ""
        if action == "lottery" and remaining is not None:
            detail = "\n官方显示当前剩余 %d 次。" % remaining
        if not messagebox.askyesno(
            "百炼营地",
            "确定现在用官方接口%s吗？%s\n操作会立即生效，无法撤销。" % (label, detail),
            parent=self.root,
        ):
            return
        self._camp_busy = True
        self._camp_set_loading(True)
        self._camp_hint_text = "正在通过官方接口%s…" % label
        self._camp_refresh_hint()

        def work() -> None:
            event: Dict[str, Any] = {
                "kind": "action", "action": action, "ok": False,
                "key": key, "unionid": unionid,
            }
            try:
                client = CampOfficial(unionid, key)
                reply = client.sign() if action == "sign" else client.lottery()
                if not isinstance(reply, dict) or reply.get("code") not in (0, "0"):
                    message = reply.get("msg") if isinstance(reply, dict) else ""
                    raise CampOfficialError(str(message or "官方接口返回失败"))
                event["reply"] = reply
                info = parse_conf(client.fetch_conf())
                info["signed_today"] = self._camp_calendar_signed(client)
                info["fetched_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                event.update(ok=True, info=info)
            except Exception as exc:  # noqa: BLE001
                event["error"] = str(exc)
            self._camp_events.put(event)

        threading.Thread(target=work, daemon=True).start()

    def _camp_drain_events(self) -> None:
        while True:
            try:
                event = self._camp_events.get_nowait()
            except queue.Empty:
                return
            try:
                self._camp_handle_event(event)
            except Exception as exc:  # noqa: BLE001
                self._camp_busy = False
                self._camp_set_loading(False)
                self._camp_hint_text = "处理官方返回失败：%s" % exc
                self._camp_refresh_hint()

    def _camp_handle_event(self, event: Dict[str, Any]) -> None:
        self._camp_busy = False
        self._camp_set_loading(False)
        kind = str(event.get("kind") or "")
        action = str(event.get("action") or "")
        if kind == "unionid":
            if not event.get("ok"):
                self._camp_hint_text = "读取当前游戏账号失败：%s" % (
                    event.get("error") or "请先进入游戏主界面"
                )
                self._camp_refresh_hint()
                messagebox.showwarning(
                    "百炼营地", self._camp_hint_text, parent=self.root,
                )
                return
            unionid = str(event.get("unionid") or "").strip()
            self.camp_unionid_var.set(unionid)
            data = self._camp_cfg_state()
            data["unionid"] = unionid
            self._save_config_async()
            hint = "已读取当前游戏账号"
            if event.get("nickname"):
                hint += "（%s）" % event.get("nickname")
            self._camp_hint_text = hint + "，正在获取活动 key…"
            self._camp_refresh_hint()
            self._camp_auto_discover_async(manual=True)
            return
        if kind == "discover":
            self._camp_apply_discovery(event)
            return
        if not event.get("ok"):
            label = "签到" if action == "sign" else ("抽奖" if action == "lottery" else "读取")
            self._camp_hint_text = "%s失败：%s" % (label, event.get("error") or "未知错误")
            self._camp_refresh_hint()
            if kind == "action":
                messagebox.showwarning(
                    "百炼营地", self._camp_hint_text, parent=self.root,
                )
            return

        info = event.get("info") or {}
        key = str(event.get("key") or "")
        month = str(info.get("start_at") or "")[:7] or date.today().strftime("%Y-%m")
        data = self._camp_cfg_state()
        data["unionid"] = str(event.get("unionid") or data.get("unionid") or "")
        data["key"] = key
        if key:
            data.setdefault("keys", {})[month] = key
        try:
            self.camp_month_box.configure(values=sorted(data["keys"].keys()))
        except tk.TclError:
            pass
        # 只缓存页面要用的字段，避免把整份活动奖励明细都写进 config.json
        data["snapshot"] = {
            "id": info.get("id"),
            "title": info.get("title"),
            "start_at": info.get("start_at"),
            "end_at": info.get("end_at"),
            "lottery_remaining": info.get("lottery_remaining"),
            "sign_count": info.get("sign_count"),
            "signed_today": info.get("signed_today"),
            "fetched_at": info.get("fetched_at"),
        }
        self._camp_snapshot = data["snapshot"]
        self._save_config_async()
        self._camp_refresh()
        if kind == "action":
            reward = self._camp_reply_message(action, event.get("reply") or {})
            self._camp_hint_text = "官方%s完成：%s" % (
                "签到" if action == "sign" else "抽奖", reward,
            )
            self._camp_refresh_hint()
            messagebox.showinfo("百炼营地", self._camp_hint_text, parent=self.root)
        else:
            self._camp_hint_text = "已读取官方数据（%s）。" % (
                info.get("fetched_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            )
            self._camp_refresh_hint()

    def _camp_apply_discovery(self, event: Dict[str, Any]) -> None:
        manual = bool(event.get("manual"))
        if not event.get("ok"):
            self._camp_hint_text = "自动获取 key 失败：%s" % (
                event.get("error") or "未知错误"
            )
            self._camp_refresh_hint()
            if manual:
                messagebox.showwarning(
                    "百炼营地", self._camp_hint_text, parent=self.root,
                )
            return

        items = event.get("items") or []
        data = self._camp_cfg_state()
        keys = data.setdefault("keys", {})
        current = date.today().strftime("%Y-%m")
        with_month = []
        for item in items:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            if not key:
                continue
            info = item.get("info") or {}
            month = str(info.get("start_at") or "")[:7]
            if month:
                keys[month] = key
            with_month.append((month, item))
        try:
            self.camp_month_box.configure(values=sorted(keys.keys()))
        except tk.TclError:
            pass

        selected = None
        for month, item in with_month:
            if month == current:
                selected = item
                break
        if selected is None and with_month:
            selected = max(with_month, key=lambda pair: pair[0])[1]
        if selected is None:
            self._camp_hint_text = "官方社区页没有找到活动 key，请手动填写。"
            self._camp_refresh_hint()
            return

        info = selected.get("info") or {}
        month = str(info.get("start_at") or "")[:7] or current
        key = str(selected.get("key") or "").strip()
        data["unionid"] = str(event.get("unionid") or data.get("unionid") or "")
        data["key"] = key
        self.camp_key_var.set(key)
        self.camp_month_var.set(month)
        self._save_config_async()
        if month == current:
            self._camp_hint_text = "已自动获取 %s 的 key：%s" % (month, key)
        else:
            self._camp_hint_text = (
                "当前月还没挂出活动，已载入最近月份 %s 的 key：%s"
                % (month, key)
            )
        self._camp_refresh_hint()
        self._camp_fetch_async(keep_hint=True)

    def _camp_canvas_text(self, x, y, text, size=9, fill="#ffffff", anchor="center",
                          justify="center", width=None):
        font = ("Microsoft YaHei UI", size, "bold")
        shadow = self.camp_canvas.create_text(
            x + 1, y + 1, text=text, fill="#1b3a1b", font=font, anchor=anchor,
            justify=justify, width=width,
        )
        main = self.camp_canvas.create_text(
            x, y, text=text, fill=fill, font=font, anchor=anchor,
            justify=justify, width=width,
        )
        return shadow, main

    def _camp_bind_click(self, item, command) -> None:
        canvas = self.camp_canvas
        canvas.tag_bind(item, "<Button-1>", lambda _event: command())
        canvas.tag_bind(item, "<Enter>", lambda _event: canvas.configure(cursor="hand2"))
        canvas.tag_bind(item, "<Leave>", lambda _event: canvas.configure(cursor=""))

    def _camp_on_wheel(self, event) -> None:
        try:
            step = -1 if event.delta > 0 else 1
            self.camp_canvas.yview_scroll(step * 3, "units")
        except tk.TclError:
            pass

    def _camp_build_page(self) -> None:
        """用参考页面的原素材拼出百炼营地页面。"""
        try:
            from PIL import Image, ImageTk
        except Exception:  # noqa: BLE001
            return
        canvas = self.camp_canvas
        width = 420
        scale = width / 750.0
        height = int(2250 * scale)

        def load(name, size):
            path = os.path.join(self.ASSET_DIR, "camp", name)
            try:
                image = Image.open(path).convert("RGBA")
            except Exception:  # noqa: BLE001
                return None
            if isinstance(size, int):
                size = (size, size)
            try:
                image = image.resize(size, Image.LANCZOS)
            except Exception:  # noqa: BLE001
                return None
            photo = ImageTk.PhotoImage(image)
            self._camp_images[name] = photo
            return photo

        bg_path = os.path.join(self.ASSET_DIR, "camp", "bg.jpg")
        try:
            bg = Image.open(bg_path).convert("RGB").crop((0, 0, 750, 2250))
            bg = bg.resize((width, height), Image.LANCZOS)
            self._camp_images["bg"] = ImageTk.PhotoImage(bg)
            canvas.create_image(0, 0, anchor="nw", image=self._camp_images["bg"])
        except Exception:  # noqa: BLE001
            canvas.configure(background="#2f6b2f")
        canvas.configure(scrollregion=(0, 0, width, height))

        rewards = [
            "reward_hero.png", "reward_gold.png", "reward_green.png", "reward_ticket.png",
            "reward_stone.png", "reward_ore.png", "reward_star.png", "reward_awaken.png",
        ]
        card = 70
        gap = 8
        total_w = 4 * card + 3 * gap
        x0 = (width - total_w) // 2
        y0 = 338
        for index, name in enumerate(rewards):
            photo = load(name, card)
            if photo is None:
                continue
            row, col = divmod(index, 4)
            x = x0 + col * (card + gap)
            y = y0 + row * (card + gap + 2)
            canvas.create_image(x, y, anchor="nw", image=photo)

        self._camp_draw_info = self._camp_canvas_text(
            width // 2, 515, "剩余抽奖 — 次", size=10, anchor="s",
        )
        draw_photo = load("btn_draw.png", 95)
        if draw_photo is not None:
            item = canvas.create_image((width - 95) // 2, 528, anchor="nw", image=draw_photo)
            self._camp_bind_click(item, self._camp_mark_draw)

        self._camp_sign_info = self._camp_canvas_text(
            width // 2, 868, "签到状态未知", size=9, anchor="s",
        )
        sign_names = ["sign_3.png", "sign_10.png", "sign_20.png"]
        sign_labels = ["3天", "10天", "20天"]
        sign_size = 56
        sign_gap = 18
        total_sign = 3 * sign_size + 2 * sign_gap
        sx0 = (width - total_sign) // 2
        sy = 770
        for index, (name, label) in enumerate(zip(sign_names, sign_labels)):
            photo = load(name, sign_size)
            if photo is None:
                continue
            x = sx0 + index * (sign_size + sign_gap)
            canvas.create_image(x, sy, anchor="nw", image=photo)
            self._camp_canvas_text(x + sign_size // 2, sy - 6, label, size=8, anchor="s")
        sign_photo = load("btn_sign.png", (210, 54))
        if sign_photo is not None:
            item = canvas.create_image((width - 210) // 2, 885, anchor="nw", image=sign_photo)
            self._camp_bind_click(item, self._camp_mark_sign)

        rules = (
            "1、抽奖次数以官方页面显示为准，每日 00:00 刷新。\n"
            "2、累计签到 3/10/20 天可领进度奖励。\n"
            "3、每月一期，过期未抽/未领不补发。\n"
            "小程序：#小程序://百炼营地/0dCcnuoapFXIIPt"
        )
        self._camp_canvas_text(
            width // 2, 955, rules, size=8, anchor="n", justify="center", width=390,
        )

    def _camp_refresh(self) -> None:
        info = self._camp_snapshot if isinstance(self._camp_snapshot, dict) else {}
        if not info:
            self.camp_title_var.set("官方活动：尚未读取")
            self.camp_status_var.set("填写账号和当月活动 key 后点「读取」。")
            self.camp_month_var.set(date.today().strftime("%Y-%m"))
            draw_text = "剩余抽奖 — 次"
            sign_text = "签到状态未知"
        else:
            title = str(info.get("title") or "百炼营地")
            start = str(info.get("start_at") or "")
            end = str(info.get("end_at") or "")
            period = ""
            if start or end:
                period = "  %s ~ %s" % (start[:16], end[:16])
            self.camp_title_var.set("官方活动：%s%s" % (title, period))
            remaining = self._camp_to_int(info.get("lottery_remaining"))
            sign_count = self._camp_to_int(info.get("sign_count"))
            signed = info.get("signed_today")
            self.camp_status_var.set(
                "剩余抽奖 %s 次 · 累计签到 %s 天 · %s" % (
                    "?" if remaining is None else remaining,
                    "?" if sign_count is None else sign_count,
                    "今日已签到" if signed is True else (
                        "今日未签到" if signed is False else "签到状态未知"
                    ),
                )
            )
            month = str(info.get("start_at") or "")[:7]
            self.camp_month_var.set(month or date.today().strftime("%Y-%m"))
            if remaining is None:
                draw_text = "剩余抽奖 — 次"
            elif remaining <= 0:
                draw_text = "抽奖次数已用完"
            else:
                draw_text = "剩余抽奖 %d 次" % remaining
            sign_text = "今日已签到" if signed is True else (
                "今日未签到" if signed is False else "签到状态未知"
            )
        for item in getattr(self, "_camp_draw_info", ()):
            try:
                self.camp_canvas.itemconfigure(item, text=draw_text)
            except tk.TclError:
                pass
        for item in getattr(self, "_camp_sign_info", ()):
            try:
                self.camp_canvas.itemconfigure(item, text=sign_text)
            except tk.TclError:
                pass
        self._camp_refresh_hint()

    def _camp_tick(self) -> None:
        try:
            self._camp_drain_events()
            now = datetime.now()
            tomorrow = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0,
            )
            left = max(0, int((tomorrow - now).total_seconds()))
            hours, rem = divmod(left, 3600)
            minutes, seconds = divmod(rem, 60)
            self.camp_reset_var.set(
                "距 00:00 刷新：%02d:%02d:%02d" % (hours, minutes, seconds)
            )
            today = now.date().isoformat()
            if getattr(self, "_camp_last_day", "") != today:
                self._camp_last_day = today
                if isinstance(self._camp_snapshot, dict):
                    self._camp_snapshot["signed_today"] = None
                self._camp_refresh()
                if getattr(self, "_camp_loaded_once", False):
                    self._camp_auto_refresh()
            self.root.after(1000, self._camp_tick)
        except tk.TclError:
            pass

    def _camp_mark_draw(self) -> None:
        self._camp_action("lottery")

    def _camp_mark_sign(self) -> None:
        self._camp_action("sign")

    def _slot_label(self, index: int) -> str:
        if 0 <= index < len(self.cmd_slots):
            return slot_label(self.cmd_slots[index], index)
        return "槽位 %d · 空" % (index + 1)

    def _on_cmd_text_modified(self, _event=None) -> None:
        """用户手动改内容后，取消“从指令列表载入”的未保存状态。"""
        try:
            if not self.cmd_text.edit_modified():
                return
            if time.monotonic() < getattr(self, "_cmd_text_guard_until", 0.0):
                self.cmd_text.edit_modified(False)
                return
            if not getattr(self, "_cmd_syncing_slot", False):
                self._cmd_preset_loaded = False
            self.cmd_text.edit_modified(False)
        except tk.TclError:
            pass

    def _save_current_slot_into_memory(self) -> None:
        if not hasattr(self, "cmd_text"):
            return
        content = self.cmd_text.get("1.0", "end-1c")
        set_slot(self.cmd_slots, self._cmd_slot_index, content)
        self._cmd_preset_loaded = False
        self._refresh_preset_box()

    def _set_editor_content(self, content: str) -> None:
        self._cmd_syncing_slot = True
        old_state = str(self.cmd_text.cget("state"))
        try:
            if old_state == tk.DISABLED:
                self.cmd_text.configure(state=tk.NORMAL)
            self.cmd_text.delete("1.0", tk.END)
            self.cmd_text.insert("1.0", content)
            self.cmd_text.tag_remove("run", "1.0", tk.END)
            self.cmd_text.see("1.0")
            self.cmd_text.edit_modified(False)
        finally:
            if old_state == tk.DISABLED:
                try:
                    self.cmd_text.configure(state=tk.DISABLED)
                except tk.TclError:
                    pass
            self._cmd_syncing_slot = False
            self._cmd_text_guard_until = time.monotonic() + 0.25
        self._cmd_step_line = 1

    def _load_slot_into_editor(self) -> None:
        self._convert_pending = None
        content = str(self.cmd_slots[self._cmd_slot_index].get("content") or "")
        self._set_editor_content(content)
        self._cmd_preset_loaded = False
        self._cmd_preset_title = ""
        self._refresh_preset_box()

    def _persist_slots(self) -> None:
        try:
            save_slots({"active": self._cmd_slot_index + 1, "slots": self.cmd_slots})
        except Exception:  # noqa: BLE001
            pass

    def _save_slot_clicked(self) -> None:
        if getattr(self, "_convert_pending", None):
            self._save_converted_as()
            return
        self._save_current_slot_into_memory()
        self._persist_slots()
        self.cmd_status.set("已保存：%s" % self._slot_label(self._cmd_slot_index))

    def _ask_convert_save_target(self, default_title: str):
        labels = [self._slot_label(i) for i in range(SLOT_COUNT)]
        default_index = self._cmd_slot_index
        for i in range(SLOT_COUNT):
            if i == self._cmd_slot_index:
                continue
            if not str(self.cmd_slots[i].get("content") or "").strip():
                default_index = i
                break
        dialog = tk.Toplevel(self.root)
        dialog.title("保存坐标版")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="保存到槽位").grid(row=0, column=0, sticky=tk.W, pady=4)
        slot_var = tk.StringVar(value=labels[default_index])
        combo = ttk.Combobox(
            frame, textvariable=slot_var, values=labels, state="readonly", width=42
        )
        combo.grid(row=0, column=1, sticky="ew", pady=4)
        ttk.Label(frame, text="脚本名称").grid(row=1, column=0, sticky=tk.W, pady=4)
        name_var = tk.StringVar(value=default_title)
        entry = ttk.Entry(frame, textvariable=name_var, width=44)
        entry.grid(row=1, column=1, sticky="ew", pady=4)
        result = {"value": None}

        def on_ok() -> None:
            try:
                index = labels.index(slot_var.get())
            except ValueError:
                index = default_index
            name = name_var.get().strip() or default_title or "坐标版"
            result["value"] = (index, name)
            dialog.destroy()

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="保存", command=on_ok).pack(side=tk.RIGHT, padx=4)
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side=tk.RIGHT)
        entry.focus_set()
        try:
            entry.selection_range(0, tk.END)
        except tk.TclError:
            entry.icursor(tk.END)
        self.root.wait_window(dialog)
        return result["value"]

    def _save_converted_as(self) -> None:
        pending = getattr(self, "_convert_pending", None)
        if not pending:
            return
        target = self._ask_convert_save_target(
            str(pending.get("title") or "坐标版")
        )
        if not target:
            return
        index, name = target
        if index == self._cmd_slot_index:
            if not messagebox.askyesno(
                "覆盖原脚本",
                "你选择了原来的槽位，会覆盖原脚本，确定吗？",
                parent=self.root,
            ):
                return
        elif str(self.cmd_slots[index].get("content") or "").strip():
            if not messagebox.askyesno(
                "覆盖槽位",
                "槽位 %d 已有脚本，覆盖吗？" % (index + 1),
                parent=self.root,
            ):
                return
        set_slot(self.cmd_slots, index, self.cmd_text.get("1.0", "end-1c"), title=name)
        self._cmd_slot_index = index
        self._load_slot_into_editor()
        self._persist_slots()
        self._convert_pending = None
        self.cmd_status.set("已保存为 %s" % self._slot_label(index))

    def _new_slot_clicked(self) -> None:
        if self.instruction_runner.running or self._cmd_recorder.recording:
            return
        if getattr(self, "_convert_pending", None):
            messagebox.showinfo("新建脚本", "先点「保存」把坐标版存到槽位")
            return
        if not self._cmd_preset_loaded:
            self._save_current_slot_into_memory()
        empty = None
        for i, slot in enumerate(self.cmd_slots):
            if not str(slot.get("content") or "").strip():
                empty = i
                break
        if empty is None:
            messagebox.showinfo("新建脚本", "10 个槽位都满了，先清空一个再新建")
            return
        name = simpledialog.askstring(
            "新建脚本", "脚本名称：", initialvalue="未命名", parent=self.root
        )
        if name is None:
            return
        name = name.strip() or "未命名"
        self._cmd_slot_index = empty
        set_slot(self.cmd_slots, empty, "", title=name)
        self._load_slot_into_editor()
        self._persist_slots()
        self._cmd_category_id = -1
        try:
            index = self._cmd_category_ids.index(-1)
            self.cmd_category_box.current(index)
            self.cmd_category_var.set(self._cmd_category_names[index])
            self._refresh_preset_box()
        except (ValueError, tk.TclError):
            pass
        self.cmd_status.set("已新建到 %s，写完后点「保存」" % self._slot_label(empty))

    def _rename_slot_clicked(self) -> None:
        if self.instruction_runner.running or self._cmd_recorder.recording:
            return
        current = str(self.cmd_slots[self._cmd_slot_index].get("title") or "")
        name = simpledialog.askstring(
            "重命名",
            "给 %s 起个名字：" % self._slot_label(self._cmd_slot_index),
            initialvalue=current,
            parent=self.root,
        )
        if name is None:
            return
        name = name.strip()
        if not name:
            return
        self.cmd_slots[self._cmd_slot_index]["title"] = name
        self._persist_slots()
        self._refresh_preset_box()
        self.cmd_status.set("已重命名：%s" % name)

    def _clear_slot_clicked(self) -> None:
        if self.instruction_runner.running or self._cmd_recorder.recording:
            return
        if getattr(self, "_convert_pending", None):
            messagebox.showinfo("清空槽位", "先点「保存」把坐标版存到槽位")
            return
        if not messagebox.askyesno("清空槽位", "清空 %s？" % self._slot_label(self._cmd_slot_index)):
            return
        set_slot(self.cmd_slots, self._cmd_slot_index, "")
        self._load_slot_into_editor()
        self._persist_slots()
        self.cmd_status.set("已清空：%s" % self._slot_label(self._cmd_slot_index))

    def _cmd_slot_map(self) -> dict:
        slots = {}
        for i, slot in enumerate(self.cmd_slots):
            content = str(slot.get("content") or "")
            if i == self._cmd_slot_index:
                content = self.cmd_text.get("1.0", "end-1c")
            if content.strip():
                slots[i + 1] = content
        return slots

    def _set_commands_editable(self, editable: bool) -> None:
        state = tk.NORMAL if editable else tk.DISABLED
        try:
            self.cmd_text.configure(state=state)
        except tk.TclError:
            pass
        for widget in (
            getattr(self, "cmd_category_box", None),
            getattr(self, "cmd_preset_box", None),
        ):
            if widget is None:
                continue
            try:
                widget.configure(state="readonly" if editable else "disabled")
            except tk.TclError:
                pass
        for widget in (
            getattr(self, "cmd_save_btn", None),
            getattr(self, "cmd_new_btn", None),
            getattr(self, "cmd_rename_btn", None),
            getattr(self, "cmd_clear_btn", None),
            getattr(self, "cmd_record_btn", None),
        ):
            if widget is None:
                continue
            try:
                widget.configure(state="normal" if editable else "disabled")
            except tk.TclError:
                pass

    def _append_recorded_lines(self, lines: List[str]) -> None:
        if not lines:
            return
        try:
            state = str(self.cmd_text.cget("state"))
            if state == tk.DISABLED:
                self.cmd_text.configure(state=tk.NORMAL)
            text = self.cmd_text.get("1.0", "end-1c")
            if text and not text.endswith("\n"):
                self.cmd_text.insert(tk.END, "\n")
            self.cmd_text.insert(tk.END, "\n".join(lines) + "\n")
            self.cmd_text.see(tk.END)
            if state == tk.DISABLED:
                self.cmd_text.configure(state=tk.DISABLED)
        except tk.TclError:
            pass

    def toggle_recording(self) -> None:
        if self._cmd_recorder.recording:
            lines = self._cmd_recorder.stop()
            self._append_recorded_lines(lines)
            self._save_current_slot_into_memory()
            self._persist_slots()
            try:
                self.cmd_record_btn.configure(text="录制")
            except tk.TclError:
                pass
            self._set_commands_editable(True)
            try:
                self.cmd_run_btn.configure(state=tk.NORMAL)
            except tk.TclError:
                pass
            self.cmd_status.set("录制结束，已写入 %s" % self._slot_label(self._cmd_slot_index))
            return

        if self.instruction_runner.running:
            messagebox.showinfo("录制", "先停止当前指令再录制")
            return
        if getattr(self.assist, "bridge", None) is None:
            messagebox.showinfo(
                "录制",
                "还没连上游戏窗口。\n\n请用首页「打开游戏窗口」打开游戏，"
                "等顶部显示「辅助已连接（版本号）」后再录制。",
            )
            return
        if not self._cmd_recorder.start():
            messagebox.showerror("录制", "录制启动失败，先重新连接游戏窗口再试")
            return

        self._save_current_slot_into_memory()
        stamp = time.strftime("%H:%M:%S")
        self._append_recorded_lines(["# 录制 %s" % stamp])
        try:
            self.cmd_record_btn.configure(text="停止录制")
        except tk.TclError:
            pass
        self._set_commands_editable(False)
        try:
            self.cmd_run_btn.configure(state=tk.DISABLED)
            self.cmd_record_btn.configure(state=tk.NORMAL)
        except tk.TclError:
            pass
        self.cmd_status.set("录制中：在游戏窗口里点击/拖动摇杆/滚轮，回来点「停止录制」")
        self._poll_recording()

    def _poll_recording(self) -> None:
        if not self._cmd_recorder.recording:
            return
        self._append_recorded_lines(self._cmd_recorder.poll())
        try:
            self.root.after(250, self._poll_recording)
        except tk.TclError:
            pass

    def _on_instruction_slot(self, slot: int) -> None:
        self._cmd_events.put(("slot", int(slot)))

    def _on_category_selected(self) -> None:
        index = self.cmd_category_box.current()
        if 0 <= index < len(self._cmd_category_ids):
            self._cmd_category_id = int(self._cmd_category_ids[index])
            self._refresh_preset_box()

    def _refresh_preset_box(self) -> None:
        if self._cmd_category_id == -1:
            rows = []
            for i, slot in enumerate(self.cmd_slots):
                rows.append(
                    {
                        "slot_index": i,
                        "title": slot_label(slot, i),
                        "content": str(slot.get("content") or ""),
                        "category_id": -1,
                    }
                )
            labels = [str(item.get("title") or "") for item in rows]
        else:
            if self._cmd_category_id == 0:
                rows = list(self._cmd_presets)
            else:
                rows = [
                    item
                    for item in self._cmd_presets
                    if int(item.get("category_id") or 0) == self._cmd_category_id
                ]
            labels = [str(item.get("title") or "") for item in rows]
        self._cmd_visible_presets = rows
        try:
            self.cmd_preset_box.configure(values=labels)
            self.cmd_preset_var.set("")
            self.cmd_preset_box.set("")
            if self._cmd_category_id == -1:
                for index, item in enumerate(rows):
                    if int(item.get("slot_index")) == self._cmd_slot_index:
                        self.cmd_preset_box.current(index)
                        break
        except tk.TclError:
            pass

    def _load_selected_preset(self) -> None:
        if self.instruction_runner.running or self._cmd_recorder.recording:
            messagebox.showinfo("运行命令", "先停止当前指令/录制，再切换指令列表")
            return
        index = self.cmd_preset_box.current()
        presets = getattr(self, "_cmd_visible_presets", [])
        if index < 0 or index >= len(presets):
            return
        item = presets[index]
        if item.get("slot_index") is not None:
            target = int(item["slot_index"])
            if target == self._cmd_slot_index:
                self.cmd_status.set("当前：%s" % self._slot_label(self._cmd_slot_index))
                return
            if not self._cmd_preset_loaded:
                self._save_current_slot_into_memory()
            self._cmd_slot_index = target
            self._load_slot_into_editor()
            self._persist_slots()
            self.cmd_status.set("当前：%s" % self._slot_label(self._cmd_slot_index))
            return
        if not self._cmd_preset_loaded:
            self._save_current_slot_into_memory()
        content = format_content(str(item.get("content") or ""))
        if not content:
            return
        self._set_editor_content(content)
        self._cmd_preset_loaded = True
        self._cmd_preset_title = str(item.get("title") or "未命名指令")
        self.cmd_status.set(
            "已载入：%s（点「保存」写入 %s，或点「运行」直接执行）"
            % (self._cmd_preset_title, self._slot_label(self._cmd_slot_index))
        )

    def toggle_instruction(self) -> None:
        """一个按钮：没跑就运行，跑着就停止。"""
        if self.instruction_runner.running:
            self.stop_instruction()
        else:
            self.run_instruction()

    def _set_run_button(self, running: bool) -> None:
        try:
            self.cmd_run_btn.configure(text="停止" if running else "运行")
        except tk.TclError:
            pass

    def _highlight_step(self, raw: str) -> None:
        """把当前执行的那一行标黄（重复的行接着上次往下找）。"""
        def norm(value: str) -> str:
            return (
                str(value).replace("（", "(").replace("）", ")").replace("，", ",").strip()
            )

        try:
            text = self.cmd_text
            target = norm(raw)
            last = int(str(text.index("end-1c")).split(".")[0])
            start = getattr(self, "_cmd_step_line", 1)
            found = 0
            for lineno in range(start, last + 1):
                if norm(text.get("%d.0" % lineno, "%d.end" % lineno)) == target:
                    found = lineno
                    break
            if not found:
                for lineno in range(1, start):
                    if norm(text.get("%d.0" % lineno, "%d.end" % lineno)) == target:
                        found = lineno
                        break
            text.tag_remove("run", "1.0", tk.END)
            if found:
                text.tag_add("run", "%d.0" % found, "%d.end" % found)
                text.see("%d.0" % found)
                self._cmd_step_line = found + 1
        except tk.TclError:
            pass

    def run_and_convert(self) -> None:
        """运行当前脚本，并把采集点录下来转成坐标版。"""
        if self.instruction_runner.running:
            messagebox.showinfo("运行命令", "先停止当前运行")
            return
        if self._cmd_recorder.recording:
            messagebox.showinfo("运行命令", "先停止录制")
            return
        self._convert_mode = True
        self._convert_source = format_content(self.cmd_text.get("1.0", "end-1c"))
        self.instruction_runner.record_coords = True
        try:
            self.run_instruction()
        finally:
            if not self.instruction_runner.running:
                self._convert_mode = False
                self.instruction_runner.record_coords = False

    def _finish_convert(self) -> None:
        self._convert_mode = False
        self.instruction_runner.record_coords = False
        records = list(getattr(self.instruction_runner, "recorded_coords", []) or [])
        source = str(getattr(self, "_convert_source", "") or "")
        if not records:
            collect_steps = 0
            for line in source.splitlines():
                text = line.strip()
                if (
                    text.startswith("采集(")
                    or text.startswith("采集（")
                    or text.startswith("等待(")
                    or text.startswith("等待（")
                ):
                    collect_steps += 1
            if collect_steps:
                self.cmd_status.set(
                    "脚本有 %d 个采集/等待步骤，但运行没执行到（可能中途停止，或传送/移动报错）"
                    % collect_steps
                )
            else:
                self.cmd_status.set("这个脚本里没有 采集/等待 行，无法转坐标")
            return
        try:
            new_content = convert_to_coords(source, records)
        except Exception as exc:  # noqa: BLE001
            self.cmd_status.set("转换失败：%s" % exc)
            return
        if not new_content:
            self.cmd_status.set("转换失败：脚本为空")
            return
        try:
            self.cmd_text.delete("1.0", tk.END)
            self.cmd_text.insert("1.0", new_content)
            self._cmd_text_guard_until = time.monotonic() + 0.5
        except tk.TclError:
            return
        title = script_title(source) or str(
            self.cmd_slots[self._cmd_slot_index].get("title") or ""
        )
        title = (title or "坐标版").strip()
        if not title.endswith("（坐标版）"):
            title += "（坐标版）"
        self._convert_pending = {"content": new_content, "title": title}
        self.cmd_status.set(
            "已转成坐标版（记录 %d 个点），点「保存」选择槽位和名称"
            % len(records)
        )

    def run_instruction(self) -> None:
        if self._cmd_recorder.recording:
            messagebox.showinfo("运行命令", "先停止录制")
            return
        if self.instruction_runner.running:
            self.cmd_status.set("上一条还在跑，先点「停止」")
            return
        if not getattr(self, "_convert_pending", None):
            self._save_current_slot_into_memory()
            self._persist_slots()
        content = format_content(self.cmd_text.get("1.0", "end-1c"))
        if not content:
            messagebox.showinfo("运行命令", "先写点指令再运行")
            return
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        try:
            build = self.assist.current_build()
        except Exception:  # noqa: BLE001
            build = ""
        if not build:
            try:
                status = self.assist_message_var.get()
            except Exception:  # noqa: BLE001
                status = ""
            # 状态栏里的「辅助已连接（4758a）」也来自运行时，snapshot 读不到时兜底用它。
            if "已连接" in status and "（" in status and "）" in status:
                candidate = status.split("（", 1)[1].split("）", 1)[0].strip()
                if candidate and candidate != "未知版本":
                    build = candidate
            if not build:
                messagebox.showinfo(
                    "运行命令",
                    "还没识别到游戏版本。\n\n"
                    "当前辅助状态：%s\n\n"
                    "请用首页的「打开游戏窗口」打开游戏（不要用普通浏览器），"
                    "登录并进入主界面，等顶部显示「辅助已连接（版本号）」后再运行。"
                    % (status or "辅助未连接"),
                )
                return
        self._cmd_step_line = 1
        self._cmd_running_slot = self._cmd_slot_index + 1
        slots = self._cmd_slot_map()
        self.instruction_runner.record_coords = bool(
            getattr(self, "_convert_mode", False)
        )
        try:
            self.instruction_runner.start(
                script_title(content) or "槽位%d" % (self._cmd_slot_index + 1),
                content,
                load_mapping(),
                build=build,
                slots=slots,
                start_slot=self._cmd_slot_index + 1,
            )
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("运行命令", str(exc))
            return
        self.config["commands_text"] = content
        try:
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        self.cmd_text.tag_remove("run", "1.0", tk.END)
        self._set_run_button(True)
        self._set_commands_editable(False)
        self.cmd_status.set("运行中：%s" % self._slot_label(self._cmd_slot_index))

    def _run_from_shortcut(self, _event=None):
        self.toggle_instruction()
        return "break"

    def stop_instruction(self) -> None:
        if self.instruction_runner.running:
            self.instruction_runner.stop()
            self.cmd_status.set("正在停止…")

    def _on_instruction_step(self, index: int, total: int, text: str) -> None:
        """运行器线程回调：只丢队列，界面由主线程 _pump_cmd_events 更新。"""
        self._cmd_events.put(("step", index, total, text))

    def _instruction_log(self, text: str) -> None:
        """运行命令页的日志框只收坐标结果，其他执行日志只走状态条。"""
        raw = str(text)
        line = raw.strip()
        if line.startswith("瞬移(") or line.startswith("采集坐标("):
            self._cmd_log_queue.put(line)
        self._cmd_events.put(("log", raw))

    def _on_instruction_finished(self, ok: bool, message: str) -> None:
        self._cmd_events.put(("done", ok, message))

    def _pump_cmd_events(self) -> None:
        """主线程定时取指令事件，更新状态条、当前行高亮、按钮文字。"""
        while True:
            try:
                event = self._cmd_events.get_nowait()
            except queue.Empty:
                break
            if not event:
                continue
            kind = event[0]
            try:
                if kind == "slot":
                    _, slot_no = event
                    self._cmd_running_slot = int(slot_no)
                    self._cmd_slot_index = max(0, min(SLOT_COUNT - 1, int(slot_no) - 1))
                    self._load_slot_into_editor()
                    self.cmd_status.set("运行中：%s" % self._slot_label(self._cmd_slot_index))
                elif kind == "step":
                    _, index, total, raw = event
                    self.cmd_status.set(
                        "运行中 槽位%d %d/%d：%s"
                        % (self._cmd_running_slot, index, total, raw)
                    )
                    self._highlight_step(str(raw))
                elif kind == "log":
                    _, text = event
                    text = str(text).strip()
                    if text:
                        self.cmd_status.set(text)
                elif kind == "done":
                    _, ok, message = event
                    self._set_run_button(False)
                    self._set_commands_editable(True)
                    self.cmd_status.set(("✔ " if ok else "■ ") + str(message or ""))
                    if getattr(self, "_blink_collect_running", False):
                        self._blink_collect_running = False
                        self.assist_blink_status.set(
                            ("✔ " if ok else "■ ") + "闪现采集"
                            + ("完成" if ok else "：" + str(message or ""))
                        )
                    if getattr(self, "_fast_running", False):
                        self._finish_fast_rate()
                        self._fast_running = False
                        self._save_fast_daily()
                        try:
                            self.assist_fast_btn.configure(text="开始")
                            self.assist_fast_mode_box.configure(state="readonly")
                        except tk.TclError:
                            pass
                        self.assist_fast_status.set(
                            ("✔ " if ok else "■ ") + "极速快乐已停止"
                            + ("" if ok else "：" + str(message or ""))
                        )
                    self.cmd_text.tag_remove("run", "1.0", tk.END)
                    if getattr(self, "_convert_mode", False):
                        self._finish_convert()
            except tk.TclError:
                pass
        try:
            self.root.after(150, self._pump_cmd_events)
        except tk.TclError:
            pass

    def _restore_feature(self, feature: str, seconds: float, btn, status, attempt: int = 0) -> None:
        """恢复上次开着的刷新；刚启动时运行时可能还没装好，失败就过几秒重试。"""
        try:
            state = self.assist.state or {}
            enabled = bool((state.get(feature) or {}).get("enabled"))
            if enabled:
                btn.configure(text="关闭")
                if status is not None:
                    status.set("已恢复上次的开启状态")
                return
            self.assist.set_feature(feature, seconds)
            btn.configure(text="关闭")
            if status is not None:
                status.set("正在恢复上次的开启状态…")
            if attempt == 0:
                self.append_log(
                    "已恢复%s地图刷新：等 %g 秒" % ("小怪" if feature == "mob" else "BOSS", seconds)
                )
        except Exception:  # noqa: BLE001
            pass
        if attempt < 5:
            try:
                self.root.after(
                    4000,
                    lambda: self._restore_feature(feature, seconds, btn, status, attempt + 1),
                )
            except tk.TclError:
                pass

    def _assist_names(self) -> Dict[str, Any]:
        assist = normalize_assist(self.config.get("assist"))
        names: Dict[str, Any] = {
            "bossKeywords": assist.get("boss_keywords") or [],
            "bossIds": assist.get("boss_ids") or [],
        }
        names.update(assist.get("names") or {})
        return names

    def _read_assist_into_config(self) -> None:
        assist = normalize_assist(self.config.get("assist"))
        for key, var in (("mob_seconds", self.assist_mob_var), ("boss_seconds", self.assist_boss_var)):
            try:
                assist[key] = max(0.0, min(600.0, float(var.get().strip())))
            except (ValueError, AttributeError):
                continue
        for key, var, low, high in (
            ("damage_value", getattr(self, "assist_damage_var", None), 1.0, 70000.0),
            ("shield_percent", getattr(self, "assist_shield_var", None), 1.0, 100.0),
            ("cooldown_seconds", getattr(self, "assist_cooldown_var", None), 0.1, 3600.0),
        ):
            if var is None:
                continue
            try:
                assist[key] = max(low, min(high, float(var.get().strip())))
            except (ValueError, AttributeError, TypeError):
                continue
        blink_var = getattr(self, "assist_blink_var", None)
        if blink_var is not None:
            assist["blink_target"] = blink_var.get().strip()
        vision_var = getattr(self, "assist_vision_var", None)
        if vision_var is not None:
            assist["vision_mode"] = _vision_mode(vision_var.get())
        revive_delay_var = getattr(self, "assist_revive_delay_var", None)
        if revive_delay_var is not None:
            try:
                assist["revive_delay"] = max(0.0, min(10.0, float(revive_delay_var.get().strip())))
            except (ValueError, AttributeError, TypeError):
                pass
        revive_scan_var = getattr(self, "assist_revive_scan_var", None)
        if revive_scan_var is not None:
            try:
                assist["revive_scan_ms"] = max(30, min(1000, int(round(float(
                    revive_scan_var.get().strip() or "100"
                )))))
            except (ValueError, AttributeError, TypeError):
                pass
        revive_memk_var = getattr(self, "assist_revive_memk_var", None)
        if revive_memk_var is not None:
            try:
                assist["revive_memk_ms"] = max(0, min(5000, int(round(float(
                    revive_memk_var.get().strip() or "800"
                )))))
            except (ValueError, AttributeError, TypeError):
                pass
        revive_cooldown_var = getattr(self, "assist_revive_cooldown_var", None)
        if revive_cooldown_var is not None:
            try:
                assist["revive_cooldown_ms"] = max(0, min(5000, int(round(float(
                    revive_cooldown_var.get().strip() or "500"
                )))))
            except (ValueError, AttributeError, TypeError):
                pass
        ch_vars = getattr(self, "assist_red_ch_vars", None)
        if isinstance(ch_vars, dict):
            picked = []
            for key in ("world", "cross", "guild"):
                var = ch_vars.get(key)
                try:
                    if var is not None and bool(var.get()):
                        picked.append(key)
                except Exception:  # noqa: BLE001
                    pass
            assist["red_channels"] = picked
        if getattr(self, "assist_red_gap_var", None) is not None:
            assist["red_gap"] = self._red_gap_code()
        assist["revive_mode"] = "tp"
        assist["revive_delay"] = 0
        self.config["assist"] = assist

    def _red_gap_code(self) -> str:
        text = ""
        try:
            text = str(self.assist_red_gap_var.get()).strip()
        except Exception:  # noqa: BLE001
            text = ""
        if text.startswith("1-10"):
            return "1-10"
        if text.startswith("10-50"):
            return "10-50"
        if text.startswith("50-100"):
            return "50-100"
        return "100-200"

    def _on_red_gap_change(self) -> None:
        gap = self._red_gap_code()
        try:
            assist_cfg = normalize_assist(self.config.get("assist"))
            assist_cfg["red_gap"] = gap
            self.config["assist"] = assist_cfg
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        if self.assist.running:
            try:
                self.assist.set_feature("redGap", gap)
            except Exception:  # noqa: BLE001
                pass

    def _red_channel_values(self) -> List[str]:
        ch_vars = getattr(self, "assist_red_ch_vars", None) or {}
        out: List[str] = []
        for key in ("world", "cross", "guild"):
            var = ch_vars.get(key)
            try:
                if var is not None and bool(var.get()):
                    out.append(key)
            except Exception:  # noqa: BLE001
                pass
        return out

    def _on_red_channels_change(self) -> None:
        channels = self._red_channel_values()
        try:
            assist_cfg = normalize_assist(self.config.get("assist"))
            assist_cfg["red_channels"] = channels
            self.config["assist"] = assist_cfg
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        if self.assist.running:
            try:
                self.assist.set_feature("redChannels", channels)
            except Exception:  # noqa: BLE001
                pass

    def start_assist(self) -> None:
        self._read_assist_into_config()
        self.assist.set_names(self._assist_names())
        if not self.assist.running:
            self.assist.start()
            self.append_log("游戏辅助已自动连接：打开游戏窗口后会自己注入运行时")
        try:
            cfg = normalize_assist(self.config.get("assist"))
            channels = list(cfg.get("red_channels") or ("world", "cross", "guild"))
            self.assist.set_feature("redChannels", channels)
            self.assist.set_feature("redGap", str(cfg.get("red_gap") or "100-200"))
        except Exception:  # noqa: BLE001
            pass
        self._restore_assist_features()

    def _restore_assist_features(self) -> None:
        """重启工具后恢复上次开着的「小怪 / BOSS 地图刷新 / 自动复活」。"""
        cfg = normalize_assist(self.config.get("assist"))
        if cfg.get("revive_enabled"):
            try:
                self.assist.set_feature("revive", {
                    "mode": cfg.get("revive_mode") or "tp",
                    "delay": cfg.get("revive_delay") or 0,
                    "scanMs": cfg.get("revive_scan_ms") or 100,
                    "memkMs": cfg.get("revive_memk_ms") if cfg.get("revive_memk_ms") is not None else 800,
                    "cooldownMs": cfg.get("revive_cooldown_ms") if cfg.get("revive_cooldown_ms") is not None else 500,
                })
            except Exception:  # noqa: BLE001
                pass
        rows = (
            ("mob", "mob_enabled", getattr(self, "assist_mob_var", None),
             getattr(self, "assist_mob_btn", None), getattr(self, "assist_mob_status", None)),
            ("boss", "boss_enabled", getattr(self, "assist_boss_var", None),
             getattr(self, "assist_boss_btn", None), getattr(self, "assist_boss_status", None)),
        )
        for feature, key, var, btn, status in rows:
            if not cfg.get(key) or var is None or btn is None:
                continue
            try:
                seconds = max(1.0, float(str(var.get()).strip() or "1"))
            except (tk.TclError, ValueError):
                seconds = 1.0
            self._restore_feature(feature, seconds, btn, status, attempt=0)

        if cfg.get("chest_enabled"):
            try:
                self.assist.set_feature("chest", True)
                self._chest_toggle_pending = time.monotonic() + 1.5
                chest_var = getattr(self, "assist_chest_var", None)
                chest_status = getattr(self, "assist_chest_status", None)
                if chest_var is not None:
                    chest_var.set(True)
                if chest_status is not None:
                    chest_status.set("正在恢复上次的开启状态…")
            except Exception:  # noqa: BLE001
                pass
        if cfg.get("fog_enabled"):
            try:
                self.assist.set_feature("fog", True)
                fog_btn = getattr(self, "assist_fog_btn", None)
                fog_status = getattr(self, "assist_fog_status", None)
                if fog_btn is not None:
                    fog_btn.configure(text="恢复迷雾")
                if fog_status is not None:
                    fog_status.set("正在恢复上次的解锁状态…")
            except Exception:  # noqa: BLE001
                pass
        if cfg.get("auto_reward_enabled"):
            try:
                self.assist.set_feature("autoReward", True)
                self._reward_toggle_pending = time.monotonic() + 1.5
                reward_var = getattr(self, "assist_reward_var", None)
                reward_status = getattr(self, "assist_reward_status", None)
                if reward_var is not None:
                    reward_var.set(True)
                if reward_status is not None:
                    reward_status.set("正在恢复上次的开启状态…")
            except Exception:  # noqa: BLE001
                pass

    def _auto_connect_assist(self) -> None:
        """界面一打开就连上（和参考工具一样，不需要「启动辅助」这一步）。"""
        if self._assist_auto_started:
            return
        self._assist_auto_started = True
        try:
            self.start_assist()
        except Exception as exc:  # noqa: BLE001
            self.append_log(f"游戏辅助自动连接失败：{exc}")
        # 不自动打开游戏窗口（用户要求）；需要时点首页「打开游戏窗口」
        # self.root.after(600, self._auto_open_game_window)
        self.root.after(4000, self.reload_gacha_heroes)

    def _game_open_mode(self) -> str:
        mode = str(self.config.get("game_open_mode") or "ask").strip().lower()
        if not ENABLE_BROWSER_OPEN and mode == "browser":
            return "ask"
        return mode if mode in ("ask", "builtin", "browser") else "ask"

    def _auto_open_game_window(self) -> None:
        """启动时打开游戏：默认直接开内置窗口（系统浏览器已关闭）。"""
        if not normalize_assist(self.config.get("assist")).get("auto_open_window", False):
            return
        if self._game_proc is not None and self._game_proc.poll() is None:
            return
        try:
            from .capture import find_window_hwnd

            if find_window_hwnd(window_title()):
                return
        except Exception:  # noqa: BLE001
            pass
        if not ENABLE_BROWSER_OPEN:
            self.append_log("没有检测到游戏窗口，正在打开内置游戏窗口…")
            self.open_game_window()
            return
        mode = self._game_open_mode()
        if mode == "builtin":
            self.append_log("按设置打开内置游戏窗口…")
            self.open_game_window()
        elif mode == "browser":
            self.append_log("按设置用系统浏览器打开游戏…")
            self.open_game_browser()
        else:
            self.ask_open_game(startup=True)

    def ask_open_game(self, startup: bool = False) -> None:
        """打开游戏：系统浏览器关闭时直接开内置窗口，否则弹窗让用户选。"""
        if not ENABLE_BROWSER_OPEN:
            self.open_game_window()
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("打开游戏")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()

        frame = ttk.Frame(dialog, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="用哪种方式打开游戏？", font=("", 11, "bold")).pack(anchor=tk.W)
        ttk.Label(
            frame,
            text=(
                "内置窗口：带调试端口，游戏辅助 / 抽卡可以直接接管。\n"
                "系统浏览器：你平时用的浏览器，辅助无法注入，只能自己手动玩。"
            ),
            foreground="#555",
            justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(6, 10))
        remember = tk.BooleanVar(value=False)
        ttk.Checkbutton(frame, text="记住我的选择（以后不再询问）", variable=remember).pack(
            anchor=tk.W
        )

        btns = ttk.Frame(frame)
        btns.pack(fill=tk.X, pady=(12, 0))

        def choose(mode: str) -> None:
            if remember.get():
                self.config["game_open_mode"] = mode
                try:
                    self._save_config_async()
                except Exception:  # noqa: BLE001
                    pass
            dialog.destroy()
            if mode == "builtin":
                self.append_log("已选择：内置游戏窗口")
                self.open_game_window()
            else:
                self.append_log("已选择：系统浏览器")
                self.open_game_browser()

        ttk.Button(btns, text="内置游戏窗口", command=lambda: choose("builtin")).pack(
            side=tk.LEFT, padx=2
        )
        ttk.Button(btns, text="系统浏览器", command=lambda: choose("browser")).pack(
            side=tk.LEFT, padx=2
        )
        ttk.Button(btns, text="取消", command=dialog.destroy).pack(side=tk.RIGHT, padx=2)

        dialog.update_idletasks()
        try:
            x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - dialog.winfo_width()) // 2)
            y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - dialog.winfo_height()) // 3)
            dialog.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        if startup:
            dialog.lift()

    def reconnect_assist(self) -> None:
        self._read_assist_into_config()
        self.assist.set_names(self._assist_names())
        self._role_id_cache = ""
        self._role_id_cache_at = 0.0
        self.assist.reconnect()
        self.append_log("已重新连接游戏窗口：正在重新注入运行时…")

    def stop_assist(self) -> None:
        if getattr(self, "_fast_running", False):
            try:
                self.instruction_runner.stop()
            except Exception:  # noqa: BLE001
                pass
            self._fast_running = False
            self._save_fast_daily()
        self._disable_click_teleport()
        self.assist.stop()
        self.append_log("游戏辅助已停止（页面里的开关状态会在下次连接时恢复）")

    def stop_all_assist(self) -> None:
        if getattr(self, "_fast_waiting", False):
            self._cancel_fast_wait()
        if (getattr(self, "_fast_running", False)
                or getattr(self, "_fast_resting", False)):
            self._stop_fast_farm_hard("已停止")
        self.assist.stop_all()
        self.append_log("已发送：全部关闭")

    def toggle_fog(self) -> None:
        """解锁/恢复当前地图迷雾：只隐藏 mistLayer，不改服务器探索数据。"""
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception as exc:  # noqa: BLE001
                self.assist_fog_status.set("连接失败：%s" % exc)
                return
        state = self.assist.state or {}
        fog = state.get("fog") or {}
        enabled = not bool(fog.get("enabled"))
        try:
            self.assist.set_feature("fog", enabled)
        except Exception as exc:  # noqa: BLE001
            self.assist_fog_status.set("失败：%s" % exc)
            return
        self._fog_toggle_pending = time.monotonic() + 1.5
        self.assist_fog_btn.configure(text="恢复迷雾" if enabled else "解锁迷雾")
        self.assist_fog_status.set("正在解锁…" if enabled else "正在恢复…")
        try:
            assist_cfg = normalize_assist(self.config.get("assist"))
            assist_cfg["fog_enabled"] = enabled
            self.config["assist"] = assist_cfg
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        self.append_log("已发送：%s迷雾" % ("解锁" if enabled else "恢复"))

    def toggle_assist(self, feature: str) -> None:
        if not self.assist.running:
            self.start_assist()
        state = self.assist.state or {}
        if feature in ("mob", "boss"):
            var = self.assist_mob_var if feature == "mob" else self.assist_boss_var
            btn = self.assist_mob_btn if feature == "mob" else self.assist_boss_btn
            status = self.assist_mob_status if feature == "mob" else self.assist_boss_status
            try:
                seconds = float(var.get().strip())
            except ValueError:
                messagebox.showerror("参数错误", "等待秒数需要是数字")
                return
            if not 0 <= seconds <= 600:
                messagebox.showerror("参数错误", "等待秒数需要在 0-600 之间")
                return
            enabled = bool((state.get(feature) or {}).get("enabled"))
            try:
                assist_cfg = normalize_assist(self.config.get("assist"))
                assist_cfg["mob_enabled" if feature == "mob" else "boss_enabled"] = not enabled and seconds > 0
                self.config["assist"] = assist_cfg
                self._save_config_async()
            except Exception:  # noqa: BLE001
                pass
            if enabled or seconds <= 0:
                self.assist.set_feature(feature, 0)
                # 先把按钮/状态改过来，别等 0.6 秒后的快照，看起来像没生效
                btn.configure(text="开启")
                status.set("正在关闭…")
                self.append_log(f"已发送：关闭{'小怪' if feature == 'mob' else 'BOSS'}地图刷新")
            else:
                self.assist.set_feature(feature, seconds)
                btn.configure(text="关闭")
                status.set(f"正在开启（{seconds:g} 秒）…")
                self.append_log(
                    f"已发送：{'小怪' if feature == 'mob' else 'BOSS'} 死亡后等待 {seconds:g} 秒重进地图"
                )
            return

        if feature == "chest":
            enabled = bool(self.assist_chest_var.get())
            self._chest_toggle_pending = time.monotonic() + 1.5
            try:
                self.assist.set_feature("chest", enabled)
            except Exception as exc:  # noqa: BLE001
                self.assist_chest_var.set(not enabled)
                self.assist_chest_status.set("失败：%s" % exc)
                return
            try:
                assist_cfg = normalize_assist(self.config.get("assist"))
                assist_cfg["chest_enabled"] = enabled
                self.config["assist"] = assist_cfg
                self._save_config_async()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.assist_chest_status.set("正在开启…" if enabled else "正在关闭…")
            except tk.TclError:
                pass
            self.append_log(f"已发送：{'开启' if enabled else '关闭'}自动宝箱")
            return

        if feature == "autoReward":
            enabled = bool(self.assist_reward_var.get())
            self._reward_toggle_pending = time.monotonic() + 1.5
            try:
                self.assist.set_feature("autoReward", enabled)
            except Exception as exc:  # noqa: BLE001
                self.assist_reward_var.set(not enabled)
                self.assist_reward_status.set("失败：%s" % exc)
                return
            try:
                assist_cfg = normalize_assist(self.config.get("assist"))
                assist_cfg["auto_reward_enabled"] = enabled
                self.config["assist"] = assist_cfg
                self._save_config_async()
            except Exception:  # noqa: BLE001
                pass
            try:
                self.assist_reward_status.set("正在开启…" if enabled else "正在关闭…")
            except tk.TclError:
                pass
            self.append_log(f"已发送：{'开启' if enabled else '关闭'}自动领奖")
            return

        enabled = bool((state.get(feature) or {}).get("enabled"))
        self.assist.set_feature(feature, not enabled)
        label = {"redPacket": "快速抢红包"}.get(feature, feature)
        if feature == "redPacket":
            self.assist_red_btn.configure(text="关闭" if not enabled else "开启")
            self.assist_red_status.set("正在开启…" if not enabled else "正在关闭…")
        self.append_log(f"已发送：{'关闭' if enabled else '开启'}{label}")

    def toggle_long_range(self) -> None:
        """实验：临时放大客户端英雄攻击半径；默认关，不持久化，服务端可能校验。"""
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception as exc:  # noqa: BLE001
                self.assist_long_status.set("连接失败：%s" % exc)
                return
        state = self.assist.state or {}
        box = state.get("longRange") or {}
        enabled = not bool(box.get("enabled"))
        try:
            self.assist.set_feature("longRange", enabled)
        except Exception as exc:  # noqa: BLE001
            self.assist_long_status.set("失败：%s" % exc)
            return
        self.assist_long_btn.configure(text="关闭远程攻击" if enabled else "实验：远程攻击")
        self.assist_long_status.set(
            "已尝试开启；出现「战斗数据不一致」立刻关闭" if enabled else "正在恢复…"
        )
        self.append_log(
            "已发送：%s实验远程攻击（可能被服务端校验）"
            % ("开启" if enabled else "关闭")
        )

    def toggle_combat(self, name: str) -> None:
        """倍伤 / 视野 / 冷却：读界面值 → 发指令（0 或 -1 表示关闭）。"""
        if not self.assist.running:
            self.start_assist()
        combat = (self.assist.state or {}).get("combat") or {}
        item = combat.get(name) or {}
        enabled = bool(item.get("enabled"))

        if name == "damage":
            try:
                value = float(self.assist_damage_var.get().strip())
            except (ValueError, AttributeError):
                messagebox.showerror("参数错误", "倍率需要是数字")
                return
            if not 1 <= value <= 70000:
                messagebox.showerror("参数错误", "倍率需要在 1 - 70000 之间")
                return
            send: Any = 0 if enabled else value
            btn, status, label = (self.assist_damage_btn, self.assist_damage_status, "英雄倍伤")
        elif name == "shield":
            try:
                value = float(self.assist_shield_var.get().strip())
            except (ValueError, AttributeError):
                messagebox.showerror("参数错误", "免伤比例需要是数字")
                return
            if not 1 <= value <= 100:
                messagebox.showerror("参数错误", "免伤比例需要在 1 - 100 之间")
                return
            send = 0 if enabled else value
            btn, status, label = (self.assist_shield_btn, self.assist_shield_status, "英雄免伤")
        else:
            try:
                value = float(self.assist_cooldown_var.get().strip())
            except (ValueError, AttributeError):
                messagebox.showerror("参数错误", "冷却需要是数字")
                return
            if not 0.1 <= value <= 3600:
                messagebox.showerror("参数错误", "冷却需要在 0.1 - 3600 秒之间")
                return
            send = 0 if enabled else value
            btn, status, label = (self.assist_cooldown_btn, self.assist_cooldown_status, "技能冷却")

        self._read_assist_into_config()
        self.assist.set_feature(name, send)
        closing = (send < 0) if name == "vision" else (send <= 0)
        if name == "vision":
            btn.configure(text="应用")
        else:
            btn.configure(text="开启" if closing else "关闭")
        status.set("正在关闭…" if closing else "正在应用…")
        self.append_log(f"已发送：{'关闭' if closing else '开启'}{label}")

    def toggle_stealth(self) -> None:
        """隐身：把怪物（含 BOSS）的索敌半径压成 0（只改客户端配置，会被服务端校验）。"""
        if not self.assist.running:
            self.start_assist()
        combat = (self.assist.state or {}).get("combat") or {}
        vision = combat.get("vision") or {}
        on = bool(vision.get("enabled")) and int(vision.get("value") or 0) == 0
        try:
            self.assist.set_feature("vision", -1 if on else 0)
        except Exception as exc:  # noqa: BLE001
            try:
                self.assist_stealth_status.set("失败：%s" % exc)
            except tk.TclError:
                pass
            return
        self.assist_stealth_btn.configure(text="开启" if on else "关闭")
        self.assist_stealth_status.set("正在关闭…" if on else "正在开启…")
        self.append_log(
            "已发送：" + ("关闭" if on else "开启") + "隐身（怪物索敌 0，含 BOSS）"
        )

    def _revive_flash(self, text: str) -> None:
        """只显示按钮点击结果，1.6 秒后自动清掉。"""
        try:
            self.assist_revive_status.set(text)
            job = getattr(self, "_revive_flash_job", None)
            if job is not None:
                self.root.after_cancel(job)
            self._revive_flash_job = self.root.after(
                1600, lambda: self.assist_revive_status.set("")
            )
        except tk.TclError:
            pass

    def _apply_revive_timing(self, _event=None) -> None:
        """检测间隔 / MEMK 等待改了之后：存配置；复活正在跑就立即下发新参数。"""
        scan_var = getattr(self, "assist_revive_scan_var", None)
        memk_var = getattr(self, "assist_revive_memk_var", None)
        cooldown_var = getattr(self, "assist_revive_cooldown_var", None)
        if scan_var is None or memk_var is None:
            return
        try:
            scan_ms = max(30, min(1000, int(round(float(scan_var.get().strip() or "100")))))
            memk_ms = max(0, min(5000, int(round(float(memk_var.get().strip() or "800")))))
            cooldown_ms = 500
            if cooldown_var is not None:
                cooldown_ms = max(0, min(5000, int(round(float(
                    cooldown_var.get().strip() or "500"
                )))))
        except (ValueError, AttributeError, TypeError):
            return
        scan_var.set(str(scan_ms))
        memk_var.set(str(memk_ms))
        if cooldown_var is not None:
            cooldown_var.set(str(cooldown_ms))
        try:
            assist_cfg = normalize_assist(self.config.get("assist"))
            assist_cfg["revive_scan_ms"] = scan_ms
            assist_cfg["revive_memk_ms"] = memk_ms
            assist_cfg["revive_cooldown_ms"] = cooldown_ms
            self.config["assist"] = assist_cfg
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        revive = (self.assist.state or {}).get("revive") or {}
        if revive.get("enabled"):
            self.assist.set_feature("revive", {
                "mode": revive.get("mode") or "tp",
                "delay": 0,
                "scanMs": scan_ms,
                "memkMs": memk_ms,
                "cooldownMs": cooldown_ms,
            })
            self._revive_flash("已应用")

    def toggle_revive_auto(self) -> None:
        """开启/关闭自动复活。"""
        if not self.assist.running:
            self.start_assist()
        revive = (self.assist.state or {}).get("revive") or {}
        enabled = bool(revive.get("enabled"))
        scan_ms = 100
        memk_ms = 800
        cooldown_ms = 500
        try:
            scan_var = getattr(self, "assist_revive_scan_var", None)
            if scan_var is not None:
                scan_ms = max(30, min(1000, int(round(float(scan_var.get().strip() or "100")))))
            memk_var = getattr(self, "assist_revive_memk_var", None)
            if memk_var is not None:
                memk_ms = max(0, min(5000, int(round(float(memk_var.get().strip() or "800")))))
            cooldown_var = getattr(self, "assist_revive_cooldown_var", None)
            if cooldown_var is not None:
                cooldown_ms = max(0, min(5000, int(round(float(
                    cooldown_var.get().strip() or "500"
                )))))
        except (ValueError, AttributeError, TypeError):
            pass
        try:
            assist_cfg = normalize_assist(self.config.get("assist"))
            assist_cfg["revive_enabled"] = not enabled
            assist_cfg["revive_mode"] = "tp"
            assist_cfg["revive_delay"] = 0
            assist_cfg["revive_scan_ms"] = scan_ms
            assist_cfg["revive_memk_ms"] = memk_ms
            assist_cfg["revive_cooldown_ms"] = cooldown_ms
            self.config["assist"] = assist_cfg
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        self._revive_btn_pending = time.monotonic() + 1.5
        if enabled:
            self.assist.set_feature("revive", 0)
            self.assist_revive_btn.configure(text="快速复活")
            self._revive_flash("关闭成功")
            self.append_log("已发送：关闭自动复活")
            return
        self.assist.set_feature("revive", {
            "mode": "tp",
            "delay": 0,
            "scanMs": scan_ms,
            "memkMs": memk_ms,
            "cooldownMs": cooldown_ms,
        })
        self.assist_revive_btn.configure(text="关闭")
        self._revive_flash("开启成功")
        self.append_log("已发送：开启自动复活")

    def clear_stuck(self) -> None:
        """清除卡住的切图标记：传送/回城点了没反应时用。"""
        if not self.assist.running:
            self.start_assist()
        # 排队发给后台线程，避免点击时 UI 同步等游戏返回
        self.assist.set_feature("clearStuck", 1)
        self._revive_flash("已发送")
        try:
            self.append_log("已发送：清除卡图")
        except Exception:  # noqa: BLE001
            pass

    def revive_now(self) -> None:
        """手动复活一次（免费：0.1 秒原地拉起倒地的英雄，不传送、不花货币）。"""
        if not self.assist.running:
            self.start_assist()
        self.assist.set_feature("reviveNow", 1)
        self._revive_flash("手动复活成功")
        self.append_log("已发送：立即复活（免费，瞬移营地复活后回到原地）")

    def refresh_blink_list(self) -> None:
        """读当前地图的怪（客户端已加载的全部），按筛选条件显示。"""
        if not self.assist.running:
            self.start_assist()
        rows = []
        try:
            rows = self.assist.list_monsters() or []
        except Exception:  # noqa: BLE001
            rows = []
        self._monster_rows = rows
        self.render_monster_list()

    def render_monster_list(self) -> None:
        """按「全部 / BOSS / 小怪」筛选后填到列表。"""
        rows = getattr(self, "_monster_rows", []) or []
        mode = str(self.assist_monster_filter_var.get() or "全部")
        if mode == "BOSS":
            view = [r for r in rows if r.get("boss")]
        elif mode == "小怪":
            view = [r for r in rows if not r.get("boss")]
        else:
            view = list(rows)
        self._monster_view = view

        lb = self.assist_monster_list
        lb.delete(0, tk.END)
        for item in view[:400]:
            name = str(item.get("name") or "怪")
            dist = int(item.get("d") or 0)
            hp = item.get("hp")
            max_hp = item.get("maxHp")
            if isinstance(hp, (int, float)) and isinstance(max_hp, (int, float)) and max_hp > 0:
                hp_text = "血量 %s/%s" % (_fmt_hp(hp), _fmt_hp(max_hp))
            elif isinstance(hp, (int, float)):
                hp_text = "血量 %s" % _fmt_hp(hp)
            else:
                hp_text = ""
            tail = ("    " + hp_text if hp_text else "") + "    距离 %d" % dist
            if item.get("boss"):
                lb.insert(tk.END, "★ %s%s" % (name, tail))
                try:
                    lb.itemconfig(tk.END, foreground="#c62828")
                except tk.TclError:
                    pass
            else:
                lb.insert(tk.END, "%s%s" % (name, tail))

        if not rows:
            self.assist_blink_status.set("没读到怪（先进地图、等辅助连上再刷新）")
            self.assist_monster_stats.set("")
            return
        bosses = sum(1 for r in rows if r.get("boss"))
        label = {"BOSS": "BOSS", "小怪": "小怪"}.get(mode, "全部")
        self.assist_blink_status.set(
            "当前地图 %d 只（BOSS %d / 小怪 %d）· %s：显示 %d 只"
            % (len(rows), bosses, len(rows) - bosses, label, len(view))
        )
        self._update_monster_stats()

    def _update_monster_stats(self) -> None:
        """列表下方显示当前选中（没选就第一只）的属性。"""
        var = getattr(self, "assist_monster_stats", None)
        if var is None:
            return
        rows = getattr(self, "_monster_view", []) or []
        if not rows:
            var.set("")
            return
        sel = self.assist_monster_list.curselection()
        idx = int(sel[0]) if sel else 0
        if idx < 0 or idx >= len(rows):
            idx = 0
        item = rows[idx]
        parts = []
        for stat in item.get("stats") or []:
            if not isinstance(stat, dict):
                continue
            name = str(stat.get("label") or stat.get("key") or "")
            text = stat.get("text")
            if text is None or text == "":
                text = stat.get("value")
            if name and text is not None:
                parts.append("%s %s" % (name, text))
        hp = item.get("hp")
        max_hp = item.get("maxHp")
        hp_text = ""
        if isinstance(hp, (int, float)) and isinstance(max_hp, (int, float)) and max_hp > 0:
            hp_text = "%s/%s" % (_fmt_hp(hp), _fmt_hp(max_hp))
        elif isinstance(hp, (int, float)):
            hp_text = _fmt_hp(hp)
        head = "第%d只" % (idx + 1) if not sel else "选中"
        detail = " · ".join(parts)
        if hp_text:
            detail = ("血量 " + hp_text + (" · " if detail else "")) + detail
        if not detail:
            detail = "该版本暂不支持读取属性"
        try:
            var.set(head + "：" + detail)
        except tk.TclError:
            pass

    def fly_to_picked(self) -> None:
        """飞到最近一次「取坐标」取到的位置。"""
        point = getattr(self, "_picked_world", None)
        if not point:
            self.assist_coord_status.set("先点「取坐标」，在游戏画面上点一下")
            return
        if not self.assist.running:
            self.start_assist()
        mode = "fly" if self.assist_blink_mode_var.get() == "飞过去" else "instant"
        self.assist.set_feature("blinkTo", {"x": point[0], "y": point[1], "mode": mode})
        self.assist_coord_status.set("正在飞过去…" if mode == "fly" else "正在瞬移…")
        self.append_log("已发送：飞到坐标 (%d, %d)" % (int(point[0]), int(point[1])))

    def _disable_click_teleport(self) -> None:
        try:
            if getattr(self, "assist_click_tp_var", None) is not None:
                self.assist_click_tp_var.set(False)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.assist.click_teleport(False)
        except Exception:  # noqa: BLE001
            pass

    def toggle_click_teleport(self) -> None:
        on = bool(self.assist_click_tp_var.get())
        if on and not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        result = self.assist.click_teleport(on)
        if result.get("ok"):
            if on:
                self.append_log("鼠标瞬移已开启：点地图任意位置即闪现")
                self.assist_coord_status.set("鼠标瞬移：点地图任意位置")
            else:
                self.append_log("鼠标瞬移已关闭")
                self.assist_coord_status.set("鼠标瞬移已关闭")
        else:
            self.assist_click_tp_var.set(False)
            msg = result.get("error") or "未知原因"
            self.assist_coord_status.set("鼠标瞬移开启失败：%s" % msg)

    def pick_coord(self) -> None:
        if getattr(self, "assist_click_tp_var", None) is not None and self.assist_click_tp_var.get():
            self._disable_click_teleport()
        """取坐标：先点按钮，再在游戏画面上点一下要记录的位置。"""
        if not self.assist.running:
            self.start_assist()
        result = self.assist.pick_coord()
        if not result.get("ok"):
            self.assist_daily_status.set("取坐标失败：%s" % (result.get("error") or "未知原因"))
            return
        self.assist_daily_status.set("请到游戏画面上点一下要记录的位置…")
        self.root.after(700, self._poll_picked)

    def _poll_picked(self, attempt: int = 0) -> None:
        picked = self.assist.picked_coord()
        armed_at = 0
        try:
            armed_at = int(self.assist.bridge.eval_js("String(window.__zzPickArmedAt || 0)") or 0)
        except Exception:  # noqa: BLE001
            armed_at = 0
        fresh = bool(picked) and int(picked.get("at") or 0) >= armed_at
        if picked and (fresh or picked.get("error") or picked.get("canceled")):
            if picked.get("error"):
                self.assist_daily_status.set("取坐标出错：%s" % picked["error"])
                return
            if picked.get("canceled"):
                self.assist_coord_status.set("已取消")
                return
            try:
                self._picked_world = (float(picked.get("x")), float(picked.get("y")))
            except (TypeError, ValueError):
                self._picked_world = None
            text = "坐标 (%s, %s)" % (picked.get("x"), picked.get("y"))
            self.assist_coord_status.set(text + "  已复制（点「飞过去」过去）")
            self.assist_daily_status.set(text + "  已复制")
            copy_text = str(picked.get("text") or ("%s,%s" % (picked.get("x"), picked.get("y"))))
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(copy_text)
            except tk.TclError:
                pass
            self.append_log("取坐标：" + text + "（%s）" % copy_text)
            return
        if attempt < 60:
            self.root.after(500, lambda: self._poll_picked(attempt + 1))

    def blink_assist(self) -> None:
        """过去：瞬移或飞过去（选列表里那只怪）。"""
        if not self.assist.running:
            self.start_assist()
        mode = "fly" if self.assist_blink_mode_var.get() == "飞过去" else "instant"
        rows = getattr(self, "_monster_view", None)
        if rows is None:
            rows = getattr(self, "_monster_rows", []) or []
        sel = self.assist_monster_list.curselection()
        if sel and 0 <= int(sel[0]) < len(rows):
            item = rows[int(sel[0])]
            self.assist.set_feature(
                "blinkTo",
                {"x": item.get("x"), "y": item.get("y"), "mode": mode},
            )
            self.assist_blink_status.set("正在飞过去…" if mode == "fly" else "正在闪现…")
            self.append_log(
                ("已发送：飞过去 → " if mode == "fly" else "已发送：闪现 → ")
                + str(item.get("name") or "")
            )
            return
        target = self.assist_blink_var.get().strip()
        if not target:
            self.assist_blink_status.set("先在列表里选一只怪，或填名字")
            return
        self.assist.set_feature("blink", target)
        self.assist_blink_status.set(f"正在找「{target}」…")
        self.append_log(f"已发送：闪现到「{target}」")

    def collect_resource(self, keyword: str, label: str) -> None:
        """闪现采集：用运行指令里的「采集」瞬移到最近的木材/矿石并采集。"""
        if self.instruction_runner.running:
            messagebox.showinfo("闪现采集", "正在运行指令，先停止再试")
            return
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        try:
            build = self.assist.current_build()
        except Exception:  # noqa: BLE001
            build = ""
        if not build:
            messagebox.showinfo("闪现采集", "还没识别到游戏版本，请先进游戏主界面")
            return
        content = f"# 闪现{label}\n采集({keyword})"
        try:
            self.instruction_runner.start(
                f"闪现{label}",
                content,
                load_mapping(),
                build=build,
                slots={1: content},
                start_slot=1,
                silent_slot=True,
            )
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("闪现采集", str(exc))
            return
        self._blink_collect_running = True
        self.assist_blink_status.set(f"正在闪现{label}…")
        self.append_log(f"已开始：闪现{label}（采集 {keyword}）")

    def _fast_daily_path(self):
        return saves_dir() / "fast_farm_stats.json"

    def _load_fast_daily(self) -> Dict[str, Any]:
        today = time.strftime("%Y-%m-%d")
        hour_key = time.strftime("%Y-%m-%d %H")
        try:
            data = json.loads(self._fast_daily_path().read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
        if not isinstance(data, dict) or str(data.get("date") or "") != today:
            return {"date": today, "gold": 0, "wood": 0, "meat": 0,
                    "hour_key": hour_key, "hour_gold": 0}
        try:
            gold = max(0, int(data.get("gold") or 0))
        except (TypeError, ValueError):
            gold = 0
        try:
            wood = max(0, int(data.get("wood") or 0))
        except (TypeError, ValueError):
            wood = 0
        try:
            meat = max(0, int(data.get("meat") or 0))
        except (TypeError, ValueError):
            meat = 0
        hour_gold = 0
        if str(data.get("hour_key") or "") == hour_key:
            try:
                hour_gold = max(0, int(data.get("hour_gold") or 0))
            except (TypeError, ValueError):
                hour_gold = 0
        return {"date": today, "gold": gold, "wood": wood, "meat": meat,
                "hour_key": hour_key, "hour_gold": hour_gold}

    def _save_fast_daily(self) -> None:
        try:
            self._fast_daily_path().write_text(
                json.dumps(self._fast_daily, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _fmt_amount(value: Any) -> str:
        try:
            num = int(value)
        except (TypeError, ValueError):
            return str(value)
        if abs(num) >= 100000000:
            return "%.2f亿" % (num / 100000000.0)
        if abs(num) >= 10000:
            return "%.2f万" % (num / 10000.0)
        return str(num)

    def _update_fast_rate(self, elapsed: float, wood_earned: int = 0,
                          meat_earned: int = 0) -> None:
        if elapsed < 10:
            try:
                self.assist_fast_rate_var.set("效率：计算中…（至少跑 10 秒）")
            except tk.TclError:
                pass
            return
        gold_rate = int(round(max(0, self._fast_gold_earned) * 3600.0 / elapsed))
        wood_rate = int(round(max(0, int(wood_earned or 0)) * 3600.0 / elapsed))
        meat_rate = int(round(max(0, int(meat_earned or 0)) * 3600.0 / elapsed))
        mode = self._fast_ui_mode()
        if mode == "wood":
            text = "效率：约 %d 木头/小时" % wood_rate
        elif mode == "meat":
            text = "效率：约 %d 肉块/小时" % meat_rate
        else:
            text = "效率：约 %s 金币/小时" % self._fmt_amount(gold_rate)
        try:
            self.assist_fast_rate_var.set(text)
        except tk.TclError:
            pass

    def _finish_fast_rate(self) -> None:
        if not self._fast_started_at or getattr(self, "_fast_rate_frozen", False):
            return
        elapsed = float(self._fast_elapsed or 0) + max(
            0.0, time.monotonic() - float(self._fast_started_at)
        )
        self._fast_elapsed = elapsed
        wood = int(getattr(self.instruction_runner, "fast_wood", 0) or 0)
        wood_earned = max(0, wood - int(self._fast_wood_base or 0))
        meat = int(getattr(self.instruction_runner, "fast_meat", 0) or 0)
        meat_earned = max(0, meat - int(self._fast_meat_base or 0))
        self._update_fast_rate(self._fast_elapsed, wood_earned, meat_earned)
        self._fast_rate_frozen = True

    def _refresh_fast_daily_label(self, mode: str = "") -> None:
        try:
            daily = getattr(self, "_fast_daily", {}) or {}
            mode = mode or self._fast_ui_mode()
            if mode == "wood":
                text = "今日木头 +%s" % int(daily.get("wood") or 0)
            elif mode == "meat":
                text = "今日肉块 +%s" % int(daily.get("meat") or 0)
            else:
                text = "今日金币 +%s" % int(daily.get("gold") or 0)
            self.assist_fast_today_var.set(text)
        except (tk.TclError, TypeError, ValueError):
            pass

    def _fast_ui_mode(self) -> str:
        """当前界面上的极速快乐模式：gold / wood / meat。"""
        if (getattr(self, "_fast_running", False)
                or getattr(self, "_fast_resting", False)) and getattr(self, "_fast_mode", ""):
            return str(self._fast_mode)
        try:
            label = self.assist_fast_mode_var.get()
        except tk.TclError:
            label = ""
        if label == "刷木":
            return "wood"
        if label == "刷肉":
            return "meat"
        return "gold"

    @staticmethod
    def _fast_unit_name(mode: str) -> str:
        return {"wood": "木头", "meat": "肉块"}.get(mode, "金币")

    def _fast_limit_cfg(self) -> Dict[str, Any]:
        """极速快乐的金币上限/定时配置：界面上的输入优先，其次配置文件。"""
        cap_enabled = True
        cap = 12000
        minutes = 0
        shutdown_minutes = 0
        start_delay_minutes = 0
        try:
            cfg = normalize_assist((getattr(self, "config", {}) or {}).get("assist"))
            cap_enabled = bool(cfg.get("fast_gold_cap_enabled", True))
            cap = int(cfg.get("fast_gold_cap") or 0)
            minutes = int(cfg.get("fast_timer_minutes") or 0)
            shutdown_minutes = int(cfg.get("fast_shutdown_minutes") or 0)
            start_delay_minutes = int(cfg.get("fast_start_delay_minutes") or 0)
        except Exception:  # noqa: BLE001
            pass
        var = getattr(self, "assist_fast_cap_on_var", None)
        if var is not None:
            try:
                cap_enabled = bool(var.get())
            except tk.TclError:
                pass
        var = getattr(self, "assist_fast_cap_var", None)
        if var is not None:
            try:
                cap = int(float(str(var.get()).strip() or 0))
            except (tk.TclError, TypeError, ValueError):
                pass
        hv = getattr(self, "assist_fast_timer_h_var", None)
        mv = getattr(self, "assist_fast_timer_m_var", None)
        if hv is not None and mv is not None:
            try:
                hours = int(float(str(hv.get()).strip() or 0))
                mins = int(float(str(mv.get()).strip() or 0))
                minutes = hours * 60 + mins
            except (tk.TclError, TypeError, ValueError):
                pass
        svar = getattr(self, "assist_fast_shutdown_h_var", None)
        smv = getattr(self, "assist_fast_shutdown_m_var", None)
        if svar is not None and smv is not None:
            try:
                hours = int(float(str(svar.get()).strip() or 0))
                mins = int(float(str(smv.get()).strip() or 0))
                shutdown_minutes = hours * 60 + mins
            except (tk.TclError, TypeError, ValueError):
                pass
        dsvar = getattr(self, "assist_fast_start_h_var", None)
        dsmv = getattr(self, "assist_fast_start_m_var", None)
        if dsvar is not None and dsmv is not None:
            try:
                hours = int(float(str(dsvar.get()).strip() or 0))
                mins = int(float(str(dsmv.get()).strip() or 0))
                start_delay_minutes = hours * 60 + mins
            except (tk.TclError, TypeError, ValueError):
                pass
        return {
            "cap_enabled": bool(cap_enabled),
            "cap": max(0, min(100000000, int(cap))),
            "timer_minutes": max(0, min(72 * 60, int(minutes))),
            "shutdown_minutes": max(0, min(72 * 60, int(shutdown_minutes))),
            "start_delay_minutes": max(0, min(72 * 60, int(start_delay_minutes))),
        }

    def _on_fast_limit_change(self) -> None:
        """金币上限 / 定时停止输入框变化：夹到合法范围并写回配置。"""
        values = self._fast_limit_cfg()
        try:
            self.assist_fast_cap_var.set(str(values["cap"]))
            self.assist_fast_timer_h_var.set(str(values["timer_minutes"] // 60))
            self.assist_fast_timer_m_var.set(str(values["timer_minutes"] % 60))
            if getattr(self, "assist_fast_shutdown_h_var", None) is not None:
                self.assist_fast_shutdown_h_var.set(
                    str(values["shutdown_minutes"] // 60)
                )
                self.assist_fast_shutdown_m_var.set(
                    str(values["shutdown_minutes"] % 60)
                )
            if getattr(self, "assist_fast_start_h_var", None) is not None:
                self.assist_fast_start_h_var.set(
                    str(values["start_delay_minutes"] // 60)
                )
                self.assist_fast_start_m_var.set(
                    str(values["start_delay_minutes"] % 60)
                )
        except tk.TclError:
            pass
        try:
            assist = normalize_assist((self.config or {}).get("assist"))
            assist["fast_gold_cap_enabled"] = bool(values["cap_enabled"])
            assist["fast_gold_cap"] = int(values["cap"])
            assist["fast_timer_minutes"] = int(values["timer_minutes"])
            assist["fast_shutdown_minutes"] = int(values["shutdown_minutes"])
            assist["fast_start_delay_minutes"] = int(values["start_delay_minutes"])
            self.config["assist"] = assist
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _next_hour_epoch() -> float:
        """下一个整点的 epoch（多给 2 秒，避开整点瞬间服务器还没结算）。"""
        lt = time.localtime()
        base = time.mktime(
            (lt.tm_year, lt.tm_mon, lt.tm_mday, lt.tm_hour, 0, 0, 0, 0, -1)
        )
        return base + 3600 + 2

    def _fast_gold_selected(self) -> List[str]:
        """当前勾选的刷金怪物；配置缺失时默认全选。"""
        try:
            cfg = normalize_assist(self.config.get("assist"))
            names = cfg.get("fast_gold_monsters")
            if not isinstance(names, list):
                return list(FAST_GOLD_MONSTERS)
            return [str(name).strip() for name in names if str(name).strip()]
        except Exception:  # noqa: BLE001
            return list(FAST_GOLD_MONSTERS)

    def _fast_meat_route_text(self) -> str:
        try:
            cfg = normalize_assist((self.config or {}).get("assist"))
            text = cfg.get("fast_meat_route")
            return str(text or "")
        except Exception:  # noqa: BLE001
            return ""

    def _fast_meat_route_count(self) -> int:
        count = 0
        for raw in self._fast_meat_route_text().replace("，", ",").replace("、", ",").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                count += 1
        return count

    def _refresh_fast_monster_label(self) -> None:
        try:
            mode = self.assist_fast_mode_var.get()
            if mode == "刷肉":
                self.assist_fast_monsters_var.set(
                    "刷肉点位：%d 个" % self._fast_meat_route_count()
                )
            else:
                names = self._fast_gold_selected()
                self.assist_fast_monsters_var.set("刷金怪物：%d 只" % len(names))
        except tk.TclError:
            pass

    def _on_fast_mode_change(self) -> None:
        mode = self.assist_fast_mode_var.get()
        gold = mode == "快乐刷金"
        meat = mode == "刷肉"
        try:
            btn = self.assist_fast_monsters_btn
            label = getattr(self, "assist_fast_monsters_label", None)
            if gold or meat:
                btn.grid()
                btn.configure(
                    state=tk.NORMAL,
                    text="刷肉路线" if meat else "选择怪物",
                )
                if label is not None:
                    label.grid()
            else:
                btn.grid_remove()
                if label is not None:
                    label.grid_remove()
            if not gold:
                self.assist_fast_monsters_frame.grid_remove()
            cap_frame = getattr(self, "assist_fast_cap_frame", None)
            if cap_frame is not None:
                if gold:
                    cap_frame.grid()
                else:
                    cap_frame.grid_remove()
            if getattr(self, "assist_fast_gold_var", None) is not None:
                self.assist_fast_gold_var.set(
                    "本轮%s +0" % self._fast_unit_name(self._fast_ui_mode())
                )
                self.assist_fast_rate_var.set(
                    "效率：-- %s/小时" % self._fast_unit_name(self._fast_ui_mode())
                )
            self._refresh_fast_daily_label()
        except tk.TclError:
            pass
        self._refresh_fast_monster_label()

    def toggle_fast_monster_panel(self) -> None:
        """展开/收起怪物勾选框；刷肉模式打开路线编辑框。"""
        if self.assist_fast_mode_var.get() == "刷肉":
            self.open_fast_meat_route_dialog()
            return
        try:
            frame = self.assist_fast_monsters_frame
            if frame.winfo_ismapped():
                frame.grid_remove()
            else:
                frame.grid()
        except tk.TclError:
            pass

    def _on_fast_monster_toggle(self) -> None:
        """勾/取消一只怪，立刻写回配置。"""
        selected = [
            name
            for name, _x, _y in FAST_GOLD_ROUTE
            if self._fast_monster_vars.get(name) is not None
            and self._fast_monster_vars[name].get()
        ]
        try:
            cfg = normalize_assist(self.config.get("assist"))
            cfg["fast_gold_monsters"] = selected
            self.config["assist"] = cfg
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        self._refresh_fast_monster_label()

    def _close_fast_meat_dialog(self) -> None:
        win = getattr(self, "_meat_route_win", None)
        self._meat_route_win = None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def open_fast_meat_route_dialog(self) -> None:
        """刷肉路线：走到游戏里的刷新点，填怪物名，点「取当前坐标」记录。"""
        existing = getattr(self, "_meat_route_win", None)
        if existing is not None:
            try:
                existing.deiconify()
                existing.lift()
                return
            except tk.TclError:
                self._meat_route_win = None

        win = tk.Toplevel(self.root)
        self._meat_route_win = win
        win.title("刷肉路线")
        win.transient(self.root)
        win.geometry("660x440")
        win.protocol("WM_DELETE_WINDOW", self._close_fast_meat_dialog)

        ttk.Label(
            win,
            text="走到游戏里的刷新点 → 点「获取当前坐标」。"
                 "怪物名可以留空（留空就让英雄到点自己打）。",
            foreground="#334155",
        ).pack(anchor=tk.W, padx=10, pady=(10, 4))

        body = ttk.Frame(win)
        body.pack(fill=tk.BOTH, expand=True, padx=10, pady=4)

        left = ttk.LabelFrame(body, text="记录点位", padding=8)
        left.pack(side=tk.LEFT, fill=tk.Y)
        ttk.Label(left, text="怪物名（可留空）", foreground="#334155").pack(anchor=tk.W)
        name_var = tk.StringVar()
        name_entry = ttk.Entry(left, textvariable=name_var, width=18)
        name_entry.pack(anchor=tk.W, pady=(2, 8))
        ttk.Button(left, text="获取当前坐标 →", command=lambda: record_point()).pack(anchor=tk.W)
        status_var = tk.StringVar(value="站到刷新点后点上面按钮")
        ttk.Label(
            left, textvariable=status_var, wraplength=170,
            foreground="#475569", justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(8, 0))
        ttk.Label(
            left,
            text="留空 = 只记坐标，英雄到点自己打；"
                 "填名字 = 瞬移到点后清掉这只怪。",
            wraplength=170, foreground="#64748b", justify=tk.LEFT,
        ).pack(anchor=tk.W, pady=(8, 0))

        right = ttk.LabelFrame(body, text="刷肉路线（一行一个：怪物名,x,y 或 直接 x,y）", padding=6)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(10, 0))
        text = tk.Text(right, height=14, width=30, wrap=tk.NONE)
        tsb = ttk.Scrollbar(right, orient=tk.VERTICAL, command=text.yview)
        text.configure(yscrollcommand=tsb.set)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tsb.pack(side=tk.RIGHT, fill=tk.Y)
        saved = self._fast_meat_route_text()
        if saved:
            text.insert("1.0", saved)

        def record_point() -> None:
            name = str(name_var.get() or "").strip()
            if not self.assist.running:
                try:
                    self.start_assist()
                except Exception:  # noqa: BLE001
                    pass
            pos = []
            try:
                pos = self.assist.player_pos() or []
            except Exception:  # noqa: BLE001
                pos = []
            if not isinstance(pos, (list, tuple)) or len(pos) < 2:
                status_var.set("读不到坐标：先连上游戏、进地图")
                return
            x = int(pos[0])
            y = int(pos[1])
            line = ("%s,%d,%d" % (name, x, y)) if name else ("%d,%d" % (x, y))
            prefix = text.get("1.0", tk.END).strip()
            text.delete("1.0", tk.END)
            if prefix:
                text.insert("1.0", prefix + "\n")
            text.insert(tk.END, line)
            status_var.set(("已记录：" if name else "已记录坐标：") + line)
            try:
                name_entry.focus_set()
            except tk.TclError:
                pass

        def remove_last() -> None:
            lines = [ln for ln in text.get("1.0", tk.END).strip().splitlines() if ln.strip()]
            if not lines:
                return
            lines.pop()
            text.delete("1.0", tk.END)
            if lines:
                text.insert("1.0", "\n".join(lines))
            status_var.set("已删除最后一行")

        def clear_route() -> None:
            text.delete("1.0", tk.END)
            status_var.set("路线已清空")

        def save() -> None:
            route = text.get("1.0", tk.END).strip()
            try:
                cfg = normalize_assist(self.config.get("assist"))
                cfg["fast_meat_route"] = route
                self.config["assist"] = cfg
                self._save_config_async()
            except Exception:  # noqa: BLE001
                pass
            self._refresh_fast_monster_label()
            self._close_fast_meat_dialog()

        buttons = ttk.Frame(win)
        buttons.pack(fill=tk.X, padx=10, pady=(4, 10))
        ttk.Button(buttons, text="删除最后一行", command=remove_last).pack(side=tk.LEFT)
        ttk.Button(buttons, text="清空路线", command=clear_route).pack(side=tk.LEFT, padx=6)
        ttk.Button(buttons, text="取消", command=self._close_fast_meat_dialog).pack(side=tk.RIGHT)
        ttk.Button(buttons, text="保存", command=save).pack(side=tk.RIGHT, padx=6)

    def toggle_fast_farm(self) -> None:
        """极速快乐：快乐刷金 / 刷木 / 刷肉，循环跑并统计收益。"""
        if getattr(self, "_fast_waiting", False):
            self._cancel_fast_wait()
            return
        if getattr(self, "_fast_running", False) or getattr(self, "_fast_resting", False):
            self._stop_fast_farm_hard("已停止")
            return
        if getattr(self, "_fast_pending", None):
            self._fast_pending = None
            self.assist_fast_status.set("已取消")
            return
        self._on_fast_limit_change()
        if self.instruction_runner.running:
            messagebox.showinfo("极速快乐", "运行指令正在跑，先停止再试")
            return
        mode_text = self.assist_fast_mode_var.get()
        mode = "wood" if mode_text == "刷木" else "meat" if mode_text == "刷肉" else "gold"
        if mode == "wood":
            content = fast_wood_script()
        elif mode == "meat":
            content = fast_meat_script(self._fast_meat_route_text())
            if not content:
                messagebox.showinfo(
                    "极速快乐",
                    "刷肉路线还是空的。\n\n先点「刷肉路线」，走到游戏里的刷新点，"
                    "填怪物名后点「取当前坐标」记录；也可以手填一行一个「怪物名,x,y」。",
                )
                return
        else:
            selected = self._fast_gold_selected()
            if not selected:
                messagebox.showinfo(
                    "极速快乐", "先点「选择怪物」勾选至少一只怪"
                )
                return
            content = fast_gold_script(selected)
        if not content:
            messagebox.showinfo(
                "极速快乐", "没有找到刷金脚本，请先在「选择怪物」里勾选怪物"
            )
            return
        delay = int(self._fast_limit_cfg().get("start_delay_minutes") or 0)
        if delay > 0:
            self._begin_fast_wait(mode, content, delay)
            return
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        build = self._fast_current_build()
        if not build:
            # 游戏页/运行时可能刚启动，先等 8 秒，别一上来就弹失败
            self._fast_pending = {
                "mode": mode,
                "content": content,
                "until": time.monotonic() + 8.0,
            }
            self.assist_fast_status.set("正在等待游戏页/版本识别…（点开始取消）")
            self.append_log("极速快乐：正在等待游戏页连接和版本识别…")
            self.root.after(300, self._poll_fast_farm_ready)
            return
        self._start_fast_farm(mode, content, build)

    def _fast_current_build(self) -> str:
        """优先读运行时 build；读不到再从状态栏「辅助已连接（xxx）」兜底。"""
        try:
            build = str(self.assist.current_build() or "").strip()
        except Exception:  # noqa: BLE001
            build = ""
        if build:
            return build
        try:
            status = self.assist_message_var.get()
        except Exception:  # noqa: BLE001
            status = ""
        if "已连接" in status and "（" in status and "）" in status:
            candidate = status.split("（", 1)[1].split("）", 1)[0].strip()
            if candidate and candidate != "未知版本":
                return candidate
        return ""

    def _poll_fast_farm_ready(self) -> None:
        pending = getattr(self, "_fast_pending", None)
        if not pending:
            return
        build = self._fast_current_build()
        if build:
            self._fast_pending = None
            self._start_fast_farm(pending["mode"], pending["content"], build)
            return
        if time.monotonic() >= float(pending.get("until") or 0):
            self._fast_pending = None
            try:
                status = self.assist_message_var.get()
            except Exception:  # noqa: BLE001
                status = ""
            self.assist_fast_status.set("未连接：等待游戏页")
            messagebox.showinfo(
                "极速快乐",
                "还没连上游戏页 / 没识别到版本。\n\n"
                "当前状态：%s\n\n"
                "请用 zizuo 的「打开游戏窗口」打开游戏（不要用普通浏览器或百氪的窗口），"
                "登录并进入游戏主界面，等顶部显示「辅助已连接（版本号）」后再点开始。"
                % (status or "未连接"),
            )
            return
        self.root.after(300, self._poll_fast_farm_ready)

    def _begin_fast_wait(self, mode: str, content: str, minutes: int) -> None:
        """定时开始：先不跑，等到点再启动。"""
        self._fast_waiting = True
        self._fast_start_at = time.time() + max(0, int(minutes)) * 60
        self._fast_wait_mode = mode
        self._fast_wait_content = content
        self._fast_pending = None
        try:
            self.assist_fast_btn.configure(text="取消等待")
            self.assist_fast_mode_box.configure(state=tk.DISABLED)
        except tk.TclError:
            pass
        self.assist_fast_status.set("定时开始：%d 分钟后开始" % int(minutes))
        self.append_log("极速快乐：已设定 %d 分钟后开始" % int(minutes))

    def _cancel_fast_wait(self) -> None:
        self._fast_waiting = False
        self._fast_start_at = 0.0
        self._fast_wait_mode = ""
        self._fast_wait_content = ""
        try:
            self.assist_fast_btn.configure(text="开始")
            self.assist_fast_mode_box.configure(state="readonly")
        except tk.TclError:
            pass
        self.assist_fast_status.set("已取消定时开始")
        self.append_log("极速快乐：已取消定时开始")

    def _tick_fast_start(self) -> None:
        if not getattr(self, "_fast_waiting", False):
            return
        now = time.time()
        left = int(round(float(self._fast_start_at or 0) - now))
        if left > 0:
            hours = left // 3600
            mins = (left % 3600) // 60
            if hours > 0:
                text = "定时开始：%d 小时 %d 分后开始" % (hours, mins)
            else:
                text = "定时开始：%d 分 %d 秒后开始" % (mins, left % 60)
            try:
                self.assist_fast_status.set(text)
            except tk.TclError:
                pass
            return
        mode = str(getattr(self, "_fast_wait_mode", "") or "gold")
        content = str(getattr(self, "_fast_wait_content", "") or "")
        self._fast_waiting = False
        self._fast_start_at = 0.0
        self._fast_wait_mode = ""
        self._fast_wait_content = ""
        try:
            self.assist_fast_btn.configure(text="开始")
            self.assist_fast_mode_box.configure(state="readonly")
            # 定时开始是一次性的：触发后把延迟清零，下次点开始立即跑
            self.assist_fast_start_h_var.set("0")
            self.assist_fast_start_m_var.set("0")
            self._on_fast_limit_change()
        except tk.TclError:
            pass
        if not content:
            self.assist_fast_status.set("定时开始失败：脚本为空")
            return
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        build = self._fast_current_build()
        if not build:
            self._fast_pending = {
                "mode": mode,
                "content": content,
                "until": time.monotonic() + 8.0,
            }
            self.assist_fast_status.set("定时开始：等待游戏页/版本识别…")
            self.root.after(300, self._poll_fast_farm_ready)
            return
        self._start_fast_farm(mode, content, build)
        self.append_log("极速快乐：定时开始已触发")

    def _start_fast_farm(self, mode: str, content: str, build: str,
                         auto: bool = False) -> None:
        if not auto:
            # 这个小时已经刷够了：直接休息到下一个整点，不再启动脚本
            daily = self._load_fast_daily()
            cap_cfg = self._fast_limit_cfg()
            cap = int(cap_cfg.get("cap") or 0)
            if (cap_cfg.get("cap_enabled") and cap > 0 and mode == "gold"
                    and int(daily.get("hour_gold") or 0) >= cap):
                self._fast_daily = daily
                self._fast_mode = mode
                self._fast_content = content
                self._fast_build = build
                self._fast_running = False
                self._fast_resting = True
                self._fast_auto = False
                self._fast_restart_at = self._next_hour_epoch()
                self._fast_elapsed = 0.0
                self._fast_gold_earned = 0
                self._fast_gold_last = None
                self._fast_wood_base = int(
                    getattr(self.instruction_runner, "fast_wood", 0) or 0
                )
                self._fast_wood_last = self._fast_wood_base
                self._fast_meat_base = int(
                    getattr(self.instruction_runner, "fast_meat", 0) or 0
                )
                self._fast_meat_last = self._fast_meat_base
                self._fast_started_at = 0.0
                self._fast_rate_frozen = False
                minutes = int(cap_cfg.get("timer_minutes") or 0)
                self._fast_stop_at = (
                    time.time() + minutes * 60 if minutes > 0 else 0.0
                )
                shutdown_minutes = int(cap_cfg.get("shutdown_minutes") or 0)
                self._fast_shutdown_at = (
                    time.time() + shutdown_minutes * 60
                    if shutdown_minutes > 0 else 0.0
                )
                try:
                    self.assist_fast_btn.configure(text="停止")
                except tk.TclError:
                    pass
                self.assist_fast_gold_var.set("本轮金币 +0")
                self._refresh_fast_daily_label()
                self._save_fast_daily()
                left = max(0, int(round(self._fast_restart_at - time.time())))
                self.assist_fast_status.set(
                    "本小时已达上限 %s 金币，休息中；%02d:%02d 后自动继续（点停止可取消）"
                    % (self._fmt_amount(cap), left // 60, left % 60)
                )
                self.append_log("极速快乐：本小时已刷够 %s 金币，等下一个整点自动继续"
                                % self._fmt_amount(cap))
                return
        try:
            self.instruction_runner.start(
                "极速快乐·" + {"wood": "刷木", "meat": "刷肉"}.get(mode, "快乐刷金"),
                content,
                load_mapping(),
                build=build,
                slots={1: content},
                start_slot=1,
                silent_slot=True,
            )
        except Exception as exc:  # noqa: BLE001
            if auto:
                raise
            messagebox.showerror("极速快乐", str(exc))
            return
        self._fast_running = True
        self._fast_resting = False
        self._fast_restart_at = 0.0
        self._fast_pending = None
        self._fast_mode = mode
        self._fast_content = content
        self._fast_build = build
        self._fast_auto = bool(auto)
        self._fast_auto_at = time.monotonic() if auto else 0.0
        self._fast_started_at = time.monotonic()
        self._fast_rate_frozen = False
        try:
            if mode == "meat":
                self.instruction_runner.reset_meat_watch()
        except Exception:  # noqa: BLE001
            pass
        if not auto:
            self._fast_elapsed = 0.0
            self._fast_gold_earned = 0
            gold = ((self.assist.state or {}).get("map") or {}).get("gold")
            try:
                self._fast_gold_last = int(gold)
            except (TypeError, ValueError):
                self._fast_gold_last = None
            self._fast_wood_base = int(getattr(self.instruction_runner, "fast_wood", 0) or 0)
            self._fast_wood_last = self._fast_wood_base
            self._fast_meat_base = int(getattr(self.instruction_runner, "fast_meat", 0) or 0)
            self._fast_meat_last = self._fast_meat_base
            self._fast_daily = self._load_fast_daily()
            minutes = int(self._fast_limit_cfg().get("timer_minutes") or 0)
            self._fast_stop_at = time.time() + minutes * 60 if minutes > 0 else 0.0
            shutdown_minutes = int(
                self._fast_limit_cfg().get("shutdown_minutes") or 0
            )
            self._fast_shutdown_at = (
                time.time() + shutdown_minutes * 60 if shutdown_minutes > 0 else 0.0
            )
            self._refresh_fast_daily_label()
            unit = self._fast_unit_name(mode)
            self.assist_fast_gold_var.set("本轮%s +0" % unit)
            if minutes > 0:
                self.append_log("极速快乐：定时 %d 分钟后停止" % minutes)
        self.assist_fast_btn.configure(text="停止")
        try:
            self.assist_fast_mode_box.configure(state=tk.DISABLED)
        except tk.TclError:
            pass
        cap_cfg = self._fast_limit_cfg()
        cap = int(cap_cfg.get("cap") or 0)
        hour_gold = int((self._fast_daily or {}).get("hour_gold") or 0)
        mode_label = {"wood": "刷木", "meat": "刷肉"}.get(mode, "快乐刷金")
        status = "运行中：" + mode_label
        if cap_cfg.get("cap_enabled") and cap > 0 and mode == "gold":
            status += " · 本小时 %s/%s 金币" % (self._fmt_amount(hour_gold),
                                              self._fmt_amount(cap))
        self.assist_fast_status.set(status)
        self.append_log("已开始：极速快乐 · " + mode_label)

    def _enter_fast_rest(self, cap: int) -> None:
        """本小时金币封顶：停脚本，休息到下一个整点自动继续。"""
        try:
            self.instruction_runner.stop()
        except Exception:  # noqa: BLE001
            pass
        self._finish_fast_rate()
        self._fast_started_at = 0.0
        self._fast_running = False
        self._fast_resting = True
        self._fast_restart_at = self._next_hour_epoch()
        self._fast_auto = False
        try:
            self.assist_fast_btn.configure(text="停止")
        except tk.TclError:
            pass
        self._save_fast_daily()
        left = max(0, int(round(self._fast_restart_at - time.time())))
        self.assist_fast_status.set(
            "本小时已达上限 %s 金币，休息中；%02d:%02d 后自动继续（点停止可取消）"
            % (self._fmt_amount(cap), left // 60, left % 60)
        )
        self.append_log(
            "极速快乐：本小时金币达到 %s，休息到 %s 自动继续"
            % (self._fmt_amount(cap),
               time.strftime("%H:%M", time.localtime(self._fast_restart_at)))
        )

    def _restart_fast_farm(self) -> None:
        """整点到了：用上次的脚本和模式自动重新开始。"""
        content = str(getattr(self, "_fast_content", "") or "")
        build = str(getattr(self, "_fast_build", "") or "")
        mode = str(getattr(self, "_fast_mode", "") or "gold")
        self._fast_resting = False
        if not content or not build:
            self._stop_fast_farm_hard("整点自动继续失败：脚本或版本丢失，已停止")
            return
        try:
            if not self.assist.running:
                try:
                    self.start_assist()
                except Exception:  # noqa: BLE001
                    pass
            self._start_fast_farm(mode, content, build, auto=True)
            self.append_log("极速快乐：整点已到，自动继续")
        except Exception as exc:  # noqa: BLE001
            self._fast_resting = True
            self._fast_restart_at = time.time() + 30
            self.assist_fast_status.set("整点自动继续失败：%s；30 秒后重试" % exc)

    def _stop_fast_farm_hard(self, message: str) -> None:
        """彻底停止：手动停止 / 定时到点 / 出错，都不会再自动继续。"""
        try:
            self.instruction_runner.stop()
        except Exception:  # noqa: BLE001
            pass
        self._finish_fast_rate()
        self._fast_started_at = 0.0
        self._fast_running = False
        self._fast_resting = False
        self._fast_auto = False
        self._fast_restart_at = 0.0
        self._fast_stop_at = 0.0
        try:
            self.assist_fast_btn.configure(text="开始")
            self.assist_fast_mode_box.configure(state="readonly")
        except tk.TclError:
            pass
        self.assist_fast_status.set(message)
        self._save_fast_daily()
        self.append_log("极速快乐：" + message)

    def _tick_shutdown(self) -> None:
        """每秒/每 tick 检查「定时关机」，并更新剩余时间提示。"""
        now = time.time()
        at = float(getattr(self, "_fast_shutdown_at", 0) or 0)
        if at and now >= at:
            self._fast_shutdown_at = 0.0
            if getattr(self, "_fast_running", False) or getattr(self, "_fast_resting", False):
                self._stop_fast_farm_hard("定时关机：已停止脚本")
            self._schedule_shutdown()
        at = float(getattr(self, "_fast_shutdown_at", 0) or 0)
        if at:
            left = max(0, int(round(at - now)))
            hours = left // 3600
            mins = (left % 3600) // 60
            if hours > 0:
                tip = "定时关机：%d 小时 %d 分后关机" % (hours, mins)
            else:
                tip = "定时关机：%d 分 %d 秒后关机" % (mins, left % 60)
        elif getattr(self, "_shutdown_at", 0):
            left = max(0, int(round(float(self._shutdown_at) - now)))
            tip = "定时关机：已触发，%d 秒后关机（点「取消关机」可撤销）" % left
            if left <= 0:
                self._shutdown_at = 0.0
        else:
            tip = "定时关机：未设置"
        try:
            self.assist_fast_shutdown_tip.set(tip)
        except tk.TclError:
            pass

    def _schedule_shutdown(self) -> None:
        """定时到点后延迟 60 秒关机；期间可以点「取消关机」。"""
        delay = 60
        after_id = getattr(self, "_shutdown_after_id", None)
        if after_id:
            try:
                self.root.after_cancel(after_id)
            except Exception:  # noqa: BLE001
                pass
        self._shutdown_at = time.time() + delay
        if os.name == "nt":
            # Windows 直接交给系统倒计时：就算工具被关掉也会关机，取消用 shutdown /a
            try:
                subprocess.run(
                    ["shutdown", "/s", "/t", str(delay)],
                    capture_output=True, timeout=5,
                    creationflags=0x08000000,
                )
            except Exception as exc:  # noqa: BLE001
                self._shutdown_at = 0.0
                self.append_log("自动关机安排失败：%s" % exc)
                return
        else:
            self._shutdown_after_id = self.root.after(
                int(delay * 1000), self._do_shutdown
            )
        self.assist_fast_status.set(
            "定时关机：%d 秒后自动关机（点「取消关机」可撤销）" % delay
        )
        self.append_log("定时关机：%d 秒后自动关机，可点「取消关机」撤销" % delay)

    def cancel_shutdown(self) -> None:
        """取消待执行的自动关机（包括还没到点的定时关机）。"""
        if (not getattr(self, "_shutdown_at", 0)
                and not getattr(self, "_shutdown_after_id", None)
                and not getattr(self, "_fast_shutdown_at", 0)):
            try:
                self.assist_fast_status.set("当前没有待执行的自动关机")
                self.assist_fast_shutdown_tip.set("定时关机：未设置")
            except tk.TclError:
                pass
            return
        self._fast_shutdown_at = 0.0
        after_id = getattr(self, "_shutdown_after_id", None)
        if after_id:
            try:
                self.root.after_cancel(after_id)
            except Exception:  # noqa: BLE001
                pass
        self._shutdown_after_id = None
        self._shutdown_at = 0.0
        if os.name == "nt":
            try:
                subprocess.run(
                    ["shutdown", "/a"], capture_output=True, timeout=5,
                    creationflags=0x08000000,
                )
            except Exception:  # noqa: BLE001
                pass
        try:
            self.assist_fast_status.set("已取消定时关机")
            self.assist_fast_shutdown_tip.set("定时关机：未设置")
        except tk.TclError:
            pass
        self.append_log("已取消定时关机")

    def _do_shutdown(self) -> None:
        self._shutdown_after_id = None
        self._shutdown_at = 0.0
        try:
            if os.name == "nt":
                subprocess.Popen(
                    ["shutdown", "/s", "/t", "0"],
                    creationflags=0x08000000,
                )
            elif sys.platform == "darwin":
                subprocess.Popen(
                    ["osascript", "-e",
                     'tell application "System Events" to shut down']
                )
            else:
                self.append_log("当前系统不支持自动关机")
                return
        except Exception as exc:  # noqa: BLE001
            self.append_log("自动关机失败：%s" % exc)
            return
        self.append_log("已执行自动关机")

    def _update_fast_farm_stats(self) -> None:
        resting = bool(getattr(self, "_fast_resting", False))
        if not getattr(self, "_fast_running", False) and not resting:
            return
        now_wall = time.time()
        # 1) 定时停止：运行中、休息中都算
        stop_at = float(getattr(self, "_fast_stop_at", 0) or 0)
        if stop_at and now_wall >= stop_at:
            self._stop_fast_farm_hard("定时到点，已停止")
            return
        # 2) 小时统计：跨整点就把本小时金币清零
        today = time.strftime("%Y-%m-%d")
        hour_key = time.strftime("%Y-%m-%d %H")
        if str((self._fast_daily or {}).get("date") or "") != today:
            self._fast_daily = {
                "date": today, "gold": 0, "wood": 0, "meat": 0,
                "hour_key": hour_key, "hour_gold": 0,
            }
        elif str((self._fast_daily or {}).get("hour_key") or "") != hour_key:
            self._fast_daily["hour_key"] = hour_key
            self._fast_daily["hour_gold"] = 0
        # 3) 休息中：等下一个整点自动继续
        if resting:
            restart_at = float(getattr(self, "_fast_restart_at", 0) or 0)
            if now_wall >= restart_at:
                self._restart_fast_farm()
            else:
                left = max(0, int(round(restart_at - now_wall)))
                cap = int(self._fast_limit_cfg().get("cap") or 0)
                self.assist_fast_status.set(
                    "本小时已达上限 %s 金币，休息中；%02d:%02d 后自动继续（点停止可取消）"
                    % (self._fmt_amount(cap), left // 60, left % 60)
                )
            return
        if not self.instruction_runner.running:
            self._finish_fast_rate()
            self._fast_started_at = 0.0
            self._fast_running = False
            # 刚自动继续就掉了（游戏没连上/脚本报错）：先重试，不要直接结束
            if getattr(self, "_fast_auto", False) and (
                time.monotonic() - float(getattr(self, "_fast_auto_at", 0) or 0) < 30.0
            ):
                self._fast_resting = True
                self._fast_restart_at = time.time() + 30
                self.assist_fast_status.set("自动继续失败：游戏页未连接，30 秒后重试")
                self.append_log("极速快乐：自动继续失败，30 秒后重试")
                return
            self._fast_stop_at = 0.0
            try:
                self.assist_fast_btn.configure(text="开始")
                self.assist_fast_mode_box.configure(state="readonly")
            except tk.TclError:
                pass
            last_msg = str(getattr(self.instruction_runner, "last_message", "") or "")
            last_ok = bool(getattr(self.instruction_runner, "last_ok", False))
            if last_msg and not last_ok:
                self.assist_fast_status.set("■ 极速快乐已停止：" + last_msg)
                self.append_log("极速快乐：已停止：" + last_msg)
            else:
                self.assist_fast_status.set("已停止")
            self._save_fast_daily()
            return
        state = self.assist.state or {}
        gold = (state.get("map") or {}).get("gold")
        try:
            gold = int(gold)
        except (TypeError, ValueError):
            gold = None
        if gold is not None:
            if self._fast_gold_last is None:
                self._fast_gold_last = gold
            elif gold > self._fast_gold_last:
                gain = gold - self._fast_gold_last
                self._fast_gold_earned += gain
                self._fast_daily["gold"] = int(self._fast_daily.get("gold") or 0) + gain
                self._fast_daily["hour_gold"] = (
                    int(self._fast_daily.get("hour_gold") or 0) + gain
                )
                self._fast_gold_last = gold
            else:
                self._fast_gold_last = gold
        wood = int(getattr(self.instruction_runner, "fast_wood", 0) or 0)
        if wood > int(self._fast_wood_last or 0):
            add = wood - int(self._fast_wood_last or 0)
            self._fast_daily["wood"] = int(self._fast_daily.get("wood") or 0) + add
            self._fast_wood_last = wood
        wood_earned = max(0, wood - int(self._fast_wood_base or 0))
        if self._fast_mode == "meat":
            try:
                self.instruction_runner.drain_meat_drops()
            except Exception:  # noqa: BLE001
                pass
        meat = int(getattr(self.instruction_runner, "fast_meat", 0) or 0)
        if meat > int(getattr(self, "_fast_meat_last", 0) or 0):
            add = meat - int(getattr(self, "_fast_meat_last", 0) or 0)
            self._fast_daily["meat"] = int(self._fast_daily.get("meat") or 0) + add
            self._fast_meat_last = meat
        meat_earned = max(0, meat - int(getattr(self, "_fast_meat_base", 0) or 0))
        mode = self._fast_ui_mode()
        unit = self._fast_unit_name(mode)
        current = {
            "wood": wood_earned,
            "meat": meat_earned,
        }.get(mode, self._fast_gold_earned)
        self.assist_fast_gold_var.set(
            "本轮%s +%s" % (unit, self._fmt_amount(current))
        )
        self._refresh_fast_daily_label(mode)
        active = float(self._fast_elapsed or 0)
        if self._fast_started_at:
            active += max(0.0, time.monotonic() - float(self._fast_started_at))
        self._update_fast_rate(active, wood_earned, meat_earned)
        now_save = time.monotonic()
        if now_save - float(self._fast_save_at or 0) >= 5.0:
            self._fast_save_at = now_save
            self._save_fast_daily()
        # 4) 每小时金币上限：到了就休息到下一个整点（刷肉不看金币）
        cap_cfg = self._fast_limit_cfg()
        cap = int(cap_cfg.get("cap") or 0)
        cap_on = (bool(cap_cfg.get("cap_enabled")) and cap > 0
                  and self._fast_mode == "gold")
        hour_gold = int(self._fast_daily.get("hour_gold") or 0)
        mode_label = {"wood": "刷木", "meat": "刷肉"}.get(self._fast_mode, "快乐刷金")
        status = "运行中：%s" % mode_label
        if cap_on:
            status += " · 本小时 %s/%s 金币" % (
                self._fmt_amount(hour_gold), self._fmt_amount(cap)
            )
        stop_at = float(getattr(self, "_fast_stop_at", 0) or 0)
        if stop_at:
            left = max(0, int(round(stop_at - now_wall)))
            status += " · 定时剩 %d:%02d" % (left // 60, left % 60)
        if self._fast_mode == "wood":
            status += " · 今日木头 %s" % self._fmt_amount(self._fast_daily.get("wood") or 0)
        elif self._fast_mode == "meat":
            status += " · 今日肉块 %s" % self._fmt_amount(self._fast_daily.get("meat") or 0)
        else:
            status += " · 今日金币 %s" % self._fmt_amount(self._fast_daily.get("gold") or 0)
        self.assist_fast_status.set(status)
        if cap_on and hour_gold >= cap:
            self._enter_fast_rest(cap)

    def _track_exp(self, state: Dict[str, Any]) -> None:
        """经验记录：累计 HUD 经验条涨幅、升级次数、每小时效率。

        不依赖极速快乐 - 只要辅助连着、能读到经验条就一直统计。
        """
        exp = state.get("exp") or {}
        try:
            fill = float(exp.get("fill"))
        except (TypeError, ValueError):
            return
        if not 0 <= fill <= 1:
            return
        now = time.monotonic()
        if getattr(self, "_exp_last", None) is None:
            self._exp_last = fill
            self._exp_started = now
            self._exp_earned = 0.0
            self._exp_levelups = 0
        elif fill >= self._exp_last:
            self._exp_earned = float(getattr(self, "_exp_earned", 0.0)) + (fill - self._exp_last)
            self._exp_last = fill
        else:
            # 经验条倒退 = 升级了：补满上一级再加当前进度
            self._exp_earned = (
                float(getattr(self, "_exp_earned", 0.0)) + (1.0 - self._exp_last) + fill
            )
            self._exp_levelups = int(getattr(self, "_exp_levelups", 0)) + 1
            self._exp_last = fill
        elapsed = max(0.0, now - float(getattr(self, "_exp_started", now) or now))
        earned = float(getattr(self, "_exp_earned", 0.0))
        levels = int(getattr(self, "_exp_levelups", 0))
        rate_text = (
            "约 %.1f%%/小时" % (earned * 3600.0 / elapsed * 100.0)
            if elapsed >= 10 else "--（至少 10 秒）"
        )
        try:
            self.assist_exp_var.set(
                "经验：本次 +%.1f%% · 升级 %d 次 · 效率 %s"
                % (earned * 100.0, levels, rate_text)
            )
        except tk.TclError:
            pass

    def reset_exp_record(self) -> None:
        """清零经验记录，下一帧快照重新开始计时。"""
        self._exp_last = None
        self._exp_earned = 0.0
        self._exp_levelups = 0
        self._exp_started = time.monotonic()
        try:
            self.assist_exp_var.set("经验：本次 +0% · 升级 0 次 · 效率 --（至少 10 秒）")
        except tk.TclError:
            pass

    def _update_assist_labels(self) -> None:
        state = self.assist.state or {}
        if not state:
            self.assist_message_var.set("辅助已自动连接，等待游戏窗口（点上方「打开游戏窗口」即可）")
            return
        gap = bool(state.get("missingMapping")) and not state.get("ready")
        try:
            self._track_exp(state)
        except Exception:  # noqa: BLE001
            pass
        try:
            if state.get("ready"):
                red = (state.get("redPacket") or {})
                self.home_status_var.set(
                    "已连接 · %s · 今日红包 %s 个" % (state.get("build") or "?", red.get("today") or 0)
                )
            elif state.get("error"):
                self.home_status_var.set("未就绪：%s" % state.get("error"))
            else:
                self.home_status_var.set("等待游戏进入主界面…（若停在登录页，请在游戏窗口点「立即登录」）")
        except Exception:  # noqa: BLE001
            pass
        if gap:
            self.assist_message_var.set(
                "辅助未就绪：没有当前游戏版本的字段映射（游戏每次更新都会重新随机内部名）。"
                "把新版本补进 app/assist_mapping.json 后即可启用。"
            )
        elif not state.get("ok") or (state.get("error") and not state.get("ready")):
            self.assist_message_var.set(f"辅助未就绪：{state.get('error') or '未知原因'}")
        else:
            self.assist_message_var.set(str(state.get("message") or "辅助已连接"))

        mob = state.get("mob") or {}
        boss = state.get("boss") or {}
        chest = state.get("chest") or {}
        auto_reward = state.get("autoReward") or {}
        fog = state.get("fog") or {}
        red = state.get("redPacket") or {}

        combat = state.get("combat") or {}
        damage = combat.get("damage") or {}
        vision = combat.get("vision") or {}
        cooldown = combat.get("cooldown") or {}
        long_range = state.get("longRange") or {}

        revive = state.get("revive") or {}

        blink = state.get("blink") or {}
        self.assist_blink_btn.configure(
            state=tk.DISABLED if gap else tk.NORMAL,
            text="闪现中…" if blink.get("busy") else "闪现",
        )
        self.assist_blink_status.set(str(blink.get("reason") or ""))

        for button in (self.assist_mob_btn, self.assist_boss_btn,
                       self.assist_red_btn,
                       self.assist_damage_btn, self.assist_shield_btn,
                       self.assist_cooldown_btn, self.assist_long_btn,
                       self.assist_stealth_btn,
                       self.assist_revive_btn, self.assist_revive_now_btn,
                       self.assist_clear_stuck_btn, self.assist_fog_btn):
            button.configure(state=tk.DISABLED if gap else tk.NORMAL)
        try:
            self.assist_chest_check.configure(state=tk.DISABLED if gap else tk.NORMAL)
        except tk.TclError:
            pass
        if time.monotonic() >= getattr(self, "_chest_toggle_pending", 0.0):
            try:
                self.assist_chest_var.set(bool(chest.get("enabled")))
            except tk.TclError:
                pass
        try:
            self.assist_reward_check.configure(state=tk.DISABLED if gap else tk.NORMAL)
        except tk.TclError:
            pass
        if time.monotonic() >= getattr(self, "_reward_toggle_pending", 0.0):
            try:
                self.assist_reward_var.set(bool(auto_reward.get("enabled")))
            except tk.TclError:
                pass
        self.assist_reward_status.set(str(auto_reward.get("reason") or "尚未开启"))

        self.assist_mob_btn.configure(text="关闭" if mob.get("enabled") else "开启")
        self.assist_boss_btn.configure(text="关闭" if boss.get("enabled") else "开启")
        self.assist_damage_btn.configure(text="关闭" if damage.get("enabled") else "开启")
        self.assist_shield_btn.configure(text="关闭" if (combat.get("shield") or {}).get("enabled") else "开启")
        self.assist_cooldown_btn.configure(text="关闭" if cooldown.get("enabled") else "开启")
        stealth_on = bool(vision.get("enabled")) and int(vision.get("value") or 0) == 0
        self.assist_stealth_btn.configure(text="关闭" if stealth_on else "开启")
        self.assist_stealth_status.set(
            str(vision.get("reason") or "") if vision.get("enabled") else "尚未开启"
        )
        self.assist_red_btn.configure(text="关闭" if red.get("enabled") else "开启")

        self.assist_mob_status.set(str(mob.get("reason") or "待接入"))
        self.assist_damage_status.set(str(damage.get("reason") or ("需要版本映射" if gap else "尚未开启")))
        self.assist_shield_status.set(str((combat.get("shield") or {}).get("reason") or ("需要版本映射" if gap else "尚未开启")))
        self.assist_cooldown_status.set(str(cooldown.get("reason") or ("需要版本映射" if gap else "尚未开启")))
        self.assist_long_btn.configure(
            text="关闭远程攻击" if long_range.get("enabled") else "实验：远程攻击"
        )
        self.assist_long_status.set(
            str(long_range.get("reason") or "默认关闭；可能被服务器判定战斗数据不一致")
        )
        self.assist_boss_status.set(str(boss.get("reason") or "待接入"))
        self.assist_chest_status.set(
            str(chest.get("reason") or ("需要版本映射" if gap else "尚未开启"))
        )
        # 只展示一行总状态：异常/重试优先，其次显示已开启的监控项
        alert = ""
        for item in (mob, boss):
            reason = str(item.get("reason") or "")
            if any(key in reason for key in ("失败", "异常", "拒绝", "没生效", "超时")):
                alert = reason
                break
        if alert:
            summary = alert
        else:
            running = []
            if mob.get("enabled"):
                running.append("小怪 %s 秒" % (mob.get("seconds", 1),))
            if boss.get("enabled"):
                running.append("BOSS %s 秒" % (boss.get("seconds", 3),))
            summary = (
                "地图刷新：" + " · ".join(running) + " 监控中"
                if running else "地图刷新：未开启"
            )
        self.assist_map_summary.set(summary)
        red_reason = str(red.get("reason") or ("需要版本映射" if gap else "尚未开启"))
        if red.get("failReason"):
            red_reason = red_reason + " · " + str(red.get("failReason"))
        self.assist_red_status.set(red_reason)
        if time.monotonic() >= getattr(self, "_revive_btn_pending", 0.0):
            self.assist_revive_btn.configure(
                text="关闭" if revive.get("enabled") else "快速复活"
            )
        if time.monotonic() >= getattr(self, "_fog_toggle_pending", 0.0):
            self.assist_fog_btn.configure(
                text="恢复迷雾" if fog.get("enabled") else "解锁迷雾"
            )
            self.assist_fog_status.set(str(fog.get("reason") or ""))

        green, green_gem, gold = self.assist.display_stats()
        self.assist_green_var.set(f"已领 {green} 个红包 · {green_gem} 绿钻")
        build = str(state.get("build") or "")
        self.assist_gold_var.set("BOSS 金币 " + str(gold))

    def _tick_assist(self) -> None:
        try:
            self._update_assist_labels()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._tick_fast_start()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._update_fast_farm_stats()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._tick_shutdown()
        except Exception:  # noqa: BLE001
            pass
        # 看门狗：连接线程万一意外退出，这里自动接上，界面不会一直卡在旧状态
        if self._assist_auto_started and not self.assist.running:
            try:
                self.assist.start()
            except Exception:  # noqa: BLE001
                pass
        self.root.after(250, self._tick_assist)

    def diagnose_assist(self) -> None:
        self.append_log("正在诊断游戏辅助（检查模块表与各业务入口）…")

        def work() -> None:
            info = self.assist.diagnose()
            if not info:
                self.append_log("诊断失败：游戏页无返回，请确认已打开游戏窗口并进入游戏")
                return
            if info.get("error"):
                self.append_log(f"诊断失败：{info['error']}")
                return
            self.append_log(
                f"模块 {info.get('modules')} 个，System "
                f"{'有' if info.get('hasSystem') else '无'}，地址 {info.get('url')}"
            )
            for label, value in (info.get("services") or {}).items():
                self.append_log(f"  {label}: {value}")
            monsters = info.get("monsters") or []
            if monsters:
                parts = []
                for item in monsters[:12]:
                    text = str(item.get("id"))
                    if item.get("boss"):
                        text += "(BOSS)"
                    if item.get("dead"):
                        text += "(已死)"
                    if item.get("name"):
                        text += f"[{item['name']}]"
                    parts.append(text)
                self.append_log("  当前怪物：" + "，".join(parts))
            combat = info.get("combat")
            if isinstance(combat, dict):
                if combat.get("error"):
                    self.append_log(f"  战斗参数：{combat['error']}")
                else:
                    self.append_log(
                        "  战斗参数：视野可改 %s 项、冷却可改 %s 个技能、倍伤 %s"
                        % (
                            combat.get("visionRows", 0),
                            combat.get("cooldownRows", 0),
                            combat.get("damage", "-"),
                        )
                    )
            revive = info.get("revive")
            if isinstance(revive, dict):
                if revive.get("error"):
                    self.append_log(f"  快速复活：{revive['error']}")
                else:
                    self.append_log(
                        "  快速复活：复活接口 %s，全灭面板 %s"
                        % (
                            "可用" if revive.get("reviveMethod") else "缺失",
                            "正在显示" if revive.get("panelFound") else "未显示",
                        )
                    )
            for error in info.get("errors") or []:
                self.append_log(f"  问题：{error}")

        threading.Thread(target=work, daemon=True).start()

    def self_test_assist(self) -> None:
        """一键自测：假装 BOSS 死亡，看 N 秒后会不会自己重进地图。"""
        try:
            seconds = float(self.assist_boss_var.get().strip())
        except (ValueError, AttributeError):
            messagebox.showerror("参数错误", "等待秒数需要是数字")
            return
        if not 0 < seconds <= 600:
            messagebox.showerror("参数错误", "等待秒数需要在 0-600 之间")
            return
        self.append_log(f"自测：假装击杀 BOSS，{seconds:g} 秒后应自动重进地图…")

        def work() -> None:
            result = self.assist.self_test("boss", seconds)
            if result.get("error"):
                self.append_log(f"自测失败：{result['error']}")
            else:
                self.append_log(
                    "自测指令已生效，接下来看 BOSS 状态里的倒计时，倒数完应出现「重新进入地图」"
                )

        threading.Thread(target=work, daemon=True).start()

    def _tick_cursor(self) -> None:
        self._drain_logs()
        self.root.after(200, self._tick_cursor)

    def _save_config_async(self) -> None:
        """把当前配置丢给后台线程写盘；连续点击时只保留最后一份。"""
        try:
            self._save_config_q.put(copy.deepcopy(self.config))
        except Exception:  # noqa: BLE001
            pass

    def _config_saver_loop(self) -> None:
        while True:
            snapshot = self._save_config_q.get()
            try:
                while True:
                    snapshot = self._save_config_q.get_nowait()
            except queue.Empty:
                pass
            try:
                save_config(snapshot)
            except Exception:  # noqa: BLE001
                pass

    def append_log(self, msg: str) -> None:
        """任何线程都可以调用：只入队，由 UI 线程统一写日志框。"""
        self._log_queue.put(str(msg))

    def _drain_logs(self) -> None:
        rows = []
        try:
            while True:
                rows.append(self._cmd_log_queue.get_nowait())
        except queue.Empty:
            pass
        # 辅助状态日志不再显示在运行命令页，直接丢弃，避免刷屏
        try:
            while True:
                self._log_queue.get_nowait()
        except queue.Empty:
            pass
        if self.log is None:
            return
        if rows:
            # 相同内容 1 秒内只显示一次，避免注入/状态轮询刷屏
            now = time.monotonic()
            seen = getattr(self, "_log_dedupe", None)
            if seen is None:
                seen = self._log_dedupe = {}
            fresh = []
            for msg in rows:
                last = seen.get(msg)
                if last is not None and now - last < 1.0:
                    continue
                seen[msg] = now
                fresh.append(msg)
            if len(seen) > 400:
                for key, when in list(seen.items()):
                    if now - when > 10:
                        seen.pop(key, None)
            rows = fresh
        if rows:
            try:
                self.log.configure(state=tk.NORMAL)
            except tk.TclError:
                return
            for msg in rows:
                self.log.insert(tk.END, msg + "\n")
            try:
                self.log.configure(state=tk.DISABLED)
            except tk.TclError:
                pass
            # 长时间挂机日志会很长，Tk Text 越满 see() 越慢；只留最近 1500 行
            try:
                lines = int(self.log.index("end-1c").split(".")[0])
                if lines > 1500:
                    self.log.delete("1.0", "%d.0" % (lines - 1500))
            except tk.TclError:
                pass
            self.log.see(tk.END)

    def _on_preset(self, _event=None) -> None:
        name = self.preset_var.get()
        size = SIZE_PRESETS.get(name)
        if not size:
            return
        w, h = size
        self.width_var.set(str(w))
        self.height_var.set(str(h))

    def _read_game_size(self) -> tuple[int, int]:
        try:
            w = int(self.width_var.get().strip())
            h = int(self.height_var.get().strip())
        except ValueError as exc:
            raise ValueError("宽高必须是整数") from exc
        if w < 280 or h < 400:
            raise ValueError("建议宽≥280、高≥400")
        return w, h

    def open_game_window(self) -> None:
        try:
            width, height = self._read_game_size()
        except ValueError as exc:
            messagebox.showerror("尺寸错误", str(exc))
            return

        url = str(self.config.get("game_url") or DEFAULT_GAME_URL).strip() or DEFAULT_GAME_URL
        self.config["game_url"] = url
        self.config["game_width"] = width
        self.config["game_height"] = height
        self.window_var.set(window_title())
        self.config["target_window_title"] = window_title()

        backend = str(self.config.get("game_window_backend") or "auto").strip().lower()
        if backend not in ("auto", "webview2", "edge", "chrome", "browser"):
            backend = "auto"
        launch_backend = "webview2" if backend == "auto" else backend

        log_event("ui", f"点击打开游戏窗口 backend={launch_backend}")
        if self._game_proc is not None and self._game_proc.poll() is None:
            self.append_log("已有游戏窗口进程，正在重新打开…")
            terminate_game_window(self._game_proc)

        try:
            self._game_proc = open_game_window(
                url=url, width=width, height=height,
                browser=str(self.config.get("browser_path") or "").strip() or None,
                backend=launch_backend,
                port=int(getattr(self.assist.bridge, "port", default_port())),
            )
        except Exception as exc:  # noqa: BLE001
            log_event("ui", f"打开游戏窗口失败：{exc}")
            messagebox.showerror("打开失败", f"无法打开游戏窗口：{exc}")
            return

        log_event("ui", f"游戏窗口进程已启动 pid={self._game_proc.pid}")
        self._save_config_async()
        # 顺手把辅助运行时接上：进游戏后点开关就能用，不用再点「启动辅助」
        try:
            self.assist.set_names(self._assist_names())
            self.assist.start()
        except Exception:  # noqa: BLE001
            pass
        self.append_log(
            f"已打开游戏窗 {width}x{height}，标题「{window_title()}」；"
            "平时可拖拽缩放；抽卡/存档运行时会恢复并锁定尺寸；"
            "已开启调试端口用于稳定点击"
        )
        if launch_backend == "webview2":
            self.append_log("正在检查调试端口；Win10 若 WebView2 不可用，会自动切换 Edge 兼容模式")
            self.root.after(1200, lambda: self._watch_game_port(self._game_proc, 0, "webview2"))
        else:
            self.root.after(1200, lambda: self._watch_game_port(self._game_proc, 0, launch_backend))

    def _watch_game_port(self, proc, tries: int = 0, backend: str = "webview2") -> None:
        """Win10 兼容：WebView2 没开调试端口时，自动切到 Edge/Chrome 窗口。"""
        if proc is None or proc is not getattr(self, "_game_proc", None):
            return
        if proc.poll() is not None:
            log_event("ui", f"游戏窗口进程已退出 pid={proc.pid} code={proc.poll()} tries={tries}")
            if backend == "webview2" and tries <= 3:
                self._open_edge_fallback(proc)
            return
        try:
            ready = bool(find_page_ws(int(getattr(self.assist.bridge, "port", default_port()))))
        except Exception:  # noqa: BLE001
            ready = False
        if ready:
            if tries > 0:
                log_event("ui", f"调试端口已就绪 tries={tries}")
                self.append_log("游戏窗口调试端口已就绪")
            return
        if tries < 15:
            self.root.after(1000, lambda: self._watch_game_port(proc, tries + 1, backend))
            return
        log_event("ui", f"调试端口等待超时 backend={backend} pid={proc.pid}")
        if backend != "webview2":
            self.append_log("兼容模式仍未连上调试端口：请检查防火墙，或关闭游戏窗重开")
            return
        self._open_edge_fallback(proc)

    def _open_edge_fallback(self, proc) -> None:
        """WebView2 不可用时，用 Edge/Chrome 窗口打开同一游戏。"""
        log_event("ui", f"触发 Edge 兼容模式，结束旧窗口 pid={getattr(proc, 'pid', '?')}")
        self.append_log("WebView2 没有开启调试端口（Win10 常见问题），自动切换 Edge 兼容模式…")
        try:
            width, height = self._read_game_size()
        except ValueError:
            width, height = 390, 844
        url = str(self.config.get("game_url") or DEFAULT_GAME_URL)
        terminate_game_window(proc)
        try:
            self._game_proc = open_game_window(
                url=url, width=width, height=height,
                browser=str(self.config.get("browser_path") or "").strip() or None,
                backend="edge",
                port=int(getattr(self.assist.bridge, "port", default_port())),
            )
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror(
                "Win10 兼容模式失败",
                "%s\n\n请安装 Microsoft Edge 或 Google Chrome 后再试。" % exc,
            )
            return
        self.append_log("已切换到 Edge 兼容模式，请在新窗口登录游戏")
        try:
            self.assist.start()
        except Exception:  # noqa: BLE001
            pass
        self.root.after(1200, lambda: self._watch_game_port(self._game_proc, 0, "edge"))

    def open_game_browser(self) -> None:
        url = str(self.config.get("game_url") or DEFAULT_GAME_URL).strip() or DEFAULT_GAME_URL
        webbrowser.open(url)
        self.append_log(f"已用系统浏览器打开: {url}")

    def _read_form_into_config(self, silent: bool = False) -> bool:
        try:
            self.config["target_window_title"] = self.window_var.get().strip()
            self.config["match_threshold"] = float(self.threshold_var.get().strip())
            self.config["loop_interval_ms"] = int(self.interval_var.get().strip())
            self.config["game_width"] = int(self.width_var.get().strip())
            self.config["game_height"] = int(self.height_var.get().strip())
            try:
                self.config["gacha_cdp"] = {
                    "checked": [
                        str(hero_id)
                        for hero_id, var in self._gacha_hero_vars.items()
                        if var.get()
                    ]
                }
            except tk.TclError:
                pass
            if not self.config.get("game_url"):
                self.config["game_url"] = DEFAULT_GAME_URL
        except ValueError:
            if not silent:
                messagebox.showerror("参数错误", "阈值、间隔或宽高格式不对")
            return False
        self._read_assist_into_config()
        return True

    def save_all(self) -> None:
        if not self._read_form_into_config():
            return
        self._save_config_async()
        self.append_log("配置已保存")

    # ---- 直连抽卡（CDP，调游戏招募接口） ----

    def _gacha_cdp(self) -> GachaCdp:
        obj = getattr(self, "_gacha_cdp_obj", None)
        if obj is None:
            port = int(getattr(self.assist.bridge, "port", default_port()))
            obj = GachaCdp(port=port)
            self._gacha_cdp_obj = obj
        return obj

    def _update_hero_count(self) -> None:
        try:
            checked = sum(1 for v in self._gacha_hero_vars.values() if v.get())
            self.gacha_hero_count.set(f"最大倍数招募（已选 {checked}）")
        except tk.TclError:
            pass

    def _set_all_heroes(self, value: bool) -> None:
        for var in getattr(self, "_gacha_hero_vars", {}).values():
            try:
                var.set(value)
            except tk.TclError:
                pass
        self._update_hero_count()

    def _fixed_checked_ids(self) -> set:
        """默认一个都不勾，由用户自己选。"""
        section = self.config.get("gacha_cdp") or {}
        checked = section.get("checked")
        ids: set = set()
        if isinstance(checked, list):
            for item in checked:
                text = str(item).strip()
                if text.isdigit():
                    ids.add(int(text))
        return ids

    def reload_gacha_heroes(self) -> None:
        rows = list(GACHA_POOL)
        for widget in self._gacha_hero_inner.winfo_children():
            widget.destroy()
        self._gacha_hero_vars.clear()
        self._gacha_hero_counter_vars.clear()
        self._hero_name_cache = {hid: name for hid, name in rows}
        checked = self._fixed_checked_ids()
        for index, (hero_id, name) in enumerate(rows):
            # 红卡（品级 6+）=红底，其余=黄底
            if GACHA_QUALITY.get(int(hero_id), 5) >= 6:
                card_bg, card_line, name_fg = "#fdecea", "#f0c4be", "#b3261e"
            else:
                card_bg, card_line, name_fg = "#fff8e1", "#efe0b4", "#8a6100"
            cell = tk.Frame(
                self._gacha_hero_inner, bg=card_bg,
                highlightbackground=card_line, highlightthickness=1,
            )
            cell.grid(row=index // 2, column=index % 2, sticky="ew", padx=3, pady=1)
            var = tk.BooleanVar(value=(hero_id in checked))
            tk.Checkbutton(
                cell, text=name, variable=var, command=self._update_hero_count,
                bg=card_bg, fg=name_fg, activebackground=card_bg,
                activeforeground=name_fg, selectcolor="#ffffff",
                bd=0, highlightthickness=0, anchor="w",
                font=("Microsoft YaHei UI", 10, "bold"),
            ).pack(side=tk.LEFT, padx=(6, 0), pady=2)
            counter = tk.StringVar(value="0/0/0")
            tk.Label(
                cell, textvariable=counter, bg=card_bg, fg=name_fg,
            ).pack(side=tk.RIGHT, padx=(0, 8))
            self._gacha_hero_vars[hero_id] = var
            self._gacha_hero_counter_vars[hero_id] = counter
        self._update_hero_count()

    def list_gacha_heroes(self) -> None:
        gacha_cdp = self._gacha_cdp()
        state = gacha_cdp.ensure()
        if str(state).startswith("fail"):
            self.append_log("读取英雄列表失败：" + str(state)[5:])
            return
        heroes = gacha_cdp.heroes()
        if not heroes:
            self.append_log("没读到英雄列表（游戏可能还没进主界面）")
            return
        rows = [f"{h.get('name')}={h.get('id')}（品级{h.get('quality')}）" for h in heroes]
        self.append_log("可选英雄（红/橙，名字=编号）：" + "，".join(rows))

    def start_gacha_cdp(self) -> None:
        self._frag_base = {}
        self._gold_base = None
        targets: List[str] = []
        raw = (self.gacha_cdp_targets_var.get() or "").replace("，", ",").replace("、", ",")
        for part in raw.split(","):
            part = part.strip()
            if part:
                targets.append(part)
        # 勾选的英雄也加进目标
        for hero_id, var in getattr(self, "_gacha_hero_vars", {}).items():
            try:
                if var.get() and hero_id > 0:
                    targets.append(str(hero_id))
            except tk.TclError:
                pass
        keep_quality = 6 if self.gacha_cdp_red_var.get() else 0
        turbo = bool(getattr(self, "gacha_turbo_var", None) and self.gacha_turbo_var.get())
        try:
            max_draws = int(self.gacha_cdp_max_var.get().strip() or "0")
            delay_ms = int(self.gacha_cdp_delay_var.get().strip() or ("50" if turbo else "1200"))
            delay_ms = max(20, delay_ms) if turbo else max(300, delay_ms)
            max_green = int(self.gacha_cdp_green_var.get().strip() or "0")
        except ValueError:
            messagebox.showerror("参数错误", "抽卡参数格式不对")
            return
        if not targets and not keep_quality:
            messagebox.showinfo("提示", "请先勾选要保留的目标英雄")
            return

        # 勾选状态落盘，下次打开还在
        try:
            self._read_form_into_config()
            try:
                self.config["gacha"]["cdp_always_abandon"] = bool(self.gacha_cdp_abandon_var.get())
                self.config["gacha"]["cdp_turbo"] = bool(turbo)
                self.config["gacha"]["cdp_delay_ms"] = int(delay_ms)
            except Exception:  # noqa: BLE001
                pass
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass

        gacha_cdp = self._gacha_cdp()
        state = gacha_cdp.ensure()
        if str(state).startswith("fail"):
            self.gacha_cdp_status.set("直连失败：" + str(state)[5:])
            self.append_log("直连抽卡失败：" + str(state)[5:])
            return
        result = gacha_cdp.start(
            targets=targets,
            keep_quality=keep_quality,
            max_draws=max_draws,
            delay_ms=delay_ms,
            refresh=bool(self.gacha_cdp_refresh_var.get()),
            max_green=max_green,
            max_bet=bool(self.gacha_cdp_maxbet_var.get()),
            always_abandon=bool(self.gacha_cdp_abandon_var.get()),
            turbo=turbo,
        )
        if not result.get("ok"):
            self.gacha_cdp_status.set("开始失败：" + str(result.get("message")))
            self.append_log("直连抽卡开始失败：" + str(result.get("message")))
            return
        self._gacha_running = True
        self._gacha_start_ts = time.monotonic()
        try:
            self.gacha_cdp_btn.configure(text="停止", bg="#c0392b", activebackground="#a93226")
        except tk.TclError:
            pass
        for var, value in (
            (self.gacha_stat_draws_var, "0"),
            (self.gacha_stat_red_var, "0"),
            (self.gacha_stat_cost_var, "0"),
            (self.gacha_stat_green_var, "0"),
            (self.gacha_stat_time_var, "0:00"),
        ):
            try:
                var.set(value)
            except tk.TclError:
                pass
        self.gacha_cdp_status.set(
            "已开始（极速 %dms/次），读取招募面板…" % delay_ms
            if turbo else "已开始（%dms/次），读取招募面板…" % delay_ms
        )
        self.append_log("已开始直连抽卡")
        self.root.after(600, self._tick_gacha_cdp)

    def stop_gacha_cdp(self) -> None:
        try:
            self._gacha_cdp().stop()
        except Exception:  # noqa: BLE001
            pass
        self._gacha_running = False
        try:
            self.gacha_cdp_btn.configure(text="开始招募", bg="#2f9e5f", activebackground="#26864f")
        except tk.TclError:
            pass
        try:
            self.gacha_cdp_status.set("已停止")
        except tk.TclError:
            pass

    def _sync_gacha_turbo_btn(self) -> None:
        try:
            on = bool(self.gacha_turbo_var.get())
            if on:
                self.gacha_turbo_btn.configure(
                    text="极速：开", bg="#e67e22", fg="#ffffff",
                    activebackground="#cf711f", activeforeground="#ffffff",
                )
            else:
                self.gacha_turbo_btn.configure(
                    text="极速模式", bg="#fff3e0", fg="#b45309",
                    activebackground="#ffe8c7", activeforeground="#b45309",
                )
        except (tk.TclError, AttributeError):
            pass

    def toggle_gacha_turbo(self) -> None:
        """开关极速模式：约 50ms 一步，下次「开始招募」生效。"""
        on = not bool(self.gacha_turbo_var.get())
        self.gacha_turbo_var.set(on)
        self._sync_gacha_turbo_btn()
        try:
            delay = int(self.gacha_cdp_delay_var.get().strip() or "0")
        except (TypeError, ValueError):
            delay = 0
        if on and (delay <= 0 or delay > 300):
            self.gacha_cdp_delay_var.set("50")
            delay = 50
        try:
            self.config.setdefault("gacha", {})["cdp_turbo"] = on
            self.config.setdefault("gacha", {})["cdp_delay_ms"] = max(20, delay or 50)
            self._save_config_async()
        except Exception:  # noqa: BLE001
            pass
        try:
            if on:
                self.gacha_cdp_status.set(
                    "极速模式已开：约 %dms/次，下次开始生效（注意风控）" % (delay or 50)
                )
            else:
                self.gacha_cdp_status.set("极速模式已关闭")
        except tk.TclError:
            pass

    def toggle_gacha_cdp(self) -> None:
        """一个按钮：没跑就开，跑着就停。"""
        if getattr(self, "_gacha_running", False):
            self.stop_gacha_cdp()
        else:
            self.start_gacha_cdp()

    def clear_gacha_stats(self) -> None:
        """清空统计数字（引擎自己的计数在下次开始时才重置）。"""
        if getattr(self, "_gacha_running", False):
            try:
                self.gacha_cdp_status.set("先点「停止」再清空")
            except tk.TclError:
                pass
            return
        self._frag_base = {}
        self._gold_base = None
        self._gacha_start_ts = None
        for var in (
            self.gacha_stat_draws_var, self.gacha_stat_red_var,
            self.gacha_stat_cost_var, self.gacha_stat_green_var,
        ):
            try:
                var.set("0")
            except tk.TclError:
                pass
        try:
            self.gacha_stat_time_var.set("0:00")
            self.gacha_cdp_status.set("统计已清空")
        except tk.TclError:
            pass
        for var in getattr(self, "_gacha_hero_counter_vars", {}).values():
            try:
                var.set("0/0/0")
            except tk.TclError:
                pass

    def _tick_gacha_cdp(self) -> None:
        try:
            snap = self._gacha_cdp().snapshot()
        except Exception:  # noqa: BLE001
            snap = None
        if snap:
            stats = snap.get("stats") or {}
            text = ""
            candidates = snap.get("candidates") or []
            if candidates:
                cache = getattr(self, "_hero_name_cache", {})
                names = []
                for item in candidates:
                    hero_id = int(item.get("heroId") or 0)
                    name = cache.get(hero_id) or str(hero_id)
                    names.append(name + ("(已抽)" if item.get("selected") else ""))
                try:
                    self.gacha_pool_var.set("当前候选：" + "、".join(names))
                except tk.TclError:
                    pass
            else:
                try:
                    self.gacha_pool_var.set("当前候选：未读取（打开招募面板后开始抽卡会自动读取）")
                except tk.TclError:
                    pass

            counters = snap.get("counters") or {}
            frag_map = snap.get("fragments") or {}
            # 第一次拿到碎片数据时记基准，之后算「本次抽中多少」
            if isinstance(frag_map, dict) and frag_map:
                if not self._frag_base:
                    self._frag_base = {str(k): int(v) for k, v in frag_map.items()}
            for hero_id, var in getattr(self, "_gacha_hero_counter_vars", {}).items():
                info = counters.get(str(hero_id)) or counters.get(hero_id) or {}
                appear = int(info.get("appear") or 0)
                hit = int(info.get("hit") or 0)
                gained = None
                if isinstance(frag_map, dict):
                    cur = frag_map.get(str(hero_id), frag_map.get(hero_id))
                    if cur is not None:
                        base = self._frag_base.get(str(hero_id))
                        gained = max(0, int(cur) - int(base or 0))
                frag_txt = "0" if gained is None else str(gained)
                try:
                    var.set(f"{appear}/{hit}/{frag_txt}")
                except tk.TclError:
                    pass

            records = snap.get("records") or []
            gold = snap.get("gold")
            if isinstance(gold, (int, float)) and self._gold_base is None:
                self._gold_base = int(gold)

            # ---- 统计卡 / 按钮状态 ----
            running = bool(snap.get("running"))
            self._gacha_running = running
            try:
                if running:
                    self.gacha_cdp_btn.configure(
                        text="停止", bg="#c0392b", activebackground="#a93226"
                    )
                else:
                    self.gacha_cdp_btn.configure(
                        text="开始招募", bg="#2f9e5f", activebackground="#26864f"
                    )
            except tk.TclError:
                pass
            try:
                all_records = snap.get("records") or []
                red_appear = stats.get("redAppear")
                if red_appear is None:
                    # 旧运行时没有这个字段，用抽到的红代替
                    reds = sum(
                        int(r.get("count") or 0)
                        for r in all_records
                        if int(r.get("quality") or 0) >= 6
                    )
                else:
                    reds = int(red_appear or 0)
                spent = 0
                if isinstance(gold, (int, float)) and self._gold_base is not None:
                    spent = max(0, self._gold_base - int(gold))
                self.gacha_stat_draws_var.set(str(int(stats.get("draws") or 0)))
                self.gacha_stat_red_var.set(str(reds))
                self.gacha_stat_cost_var.set(f"{spent:,}")
                self.gacha_stat_green_var.set(str(int(stats.get("greenSpent") or 0)))
                if running and self._gacha_start_ts:
                    secs = max(0, int(time.monotonic() - self._gacha_start_ts))
                    self.gacha_stat_time_var.set(f"{secs // 60}:{secs % 60:02d}")
            except tk.TclError:
                pass

            for part in (snap.get("action"), snap.get("stopReason")):
                part = str(part or "").strip()
                if not part:
                    continue
                if part in text:
                    continue
                text = (text + " | " + part) if text else part
            if not snap.get("ready") and snap.get("stateReason"):
                part = str(snap.get("stateReason")).strip()
                if part:
                    text = (text + " | " + part) if text else part
            if not text:
                text = "待开始"
            try:
                self.gacha_cdp_status.set(text)
            except tk.TclError:
                return
            if not snap.get("running"):
                self._gacha_running = False
                return
        try:
            self.root.after(600, self._tick_gacha_cdp)
        except tk.TclError:
            return

    def _lock_game_window(self, reason: str) -> None:
        title = (self.window_var.get() or window_title()).strip()
        try:
            width, height = self._read_game_size()
        except ValueError:
            width = int(self.config.get("game_width", 390) or 390)
            height = int(self.config.get("game_height", 844) or 844)
        self.config["game_width"] = width
        self.config["game_height"] = height
        if lock_game_window(title, width=width, height=height):
            self.append_log(
                f"已恢复并锁定游戏窗客户区 {width}x{height}（{reason}中），结束后可再拖拽缩放"
            )
        else:
            self.append_log(f"未找到游戏窗，无法恢复/锁定尺寸（{reason}）")
        try:
            from .cdp_click import cdp_available

            if cdp_available(int(getattr(self.assist.bridge, "port", default_port()))):
                self.append_log("后台点击: CDP已就绪（不抢鼠标/前台，可拖走窗口）")
            else:
                self.append_log(
                    "后台点击: CDP未就绪，将用消息点击兜底。"
                    "建议关闭游戏窗后重新「打开游戏窗口」以启用更稳的CDP"
                )
        except Exception:  # noqa: BLE001
            pass

    def _unlock_game_window_if_idle(self) -> None:
        if unlock_game_window():
            self.append_log("已解锁游戏窗，可拖拽移动/缩放")

    def stop_run(self) -> None:
        try:
            self.stop_gacha_cdp()
        except Exception:  # noqa: BLE001
            pass
        self._unlock_game_window_if_idle()

    def bind_hotkeys(self) -> None:
        if self._hotkeys_bound:
            return

        def on_stop():
            self.root.after(0, self.stop_run)

        if keyboard is None:
            self._hotkeys_bound = True
            self.append_log("当前系统不支持全局热键，用界面按钮操作即可")
            return
        hotkey = str(self.config.get("hotkey_stop") or default_stop_hotkey()).strip().lower()
        if not hotkey:
            hotkey = default_stop_hotkey()
        keyboard.add_hotkey(hotkey, on_stop)
        self._hotkeys_bound = True
        if current_instance() > 1:
            self.append_log(
                f"多开实例 {current_instance()}：端口 {default_port()}，"
                f"配置/存档目录 {data_root()}"
            )
        self.append_log(f"热键: {hotkey.upper()} 停止（含抽卡）")
        self.append_log(f"抽卡结果: {saves_dir() / 'gacha_result.json'}")

    def _finish_close(self, cleanup_done: threading.Event, deadline: float) -> None:
        """后台清理完成或到超时后销毁窗口并释放实例锁。"""
        if not cleanup_done.is_set() and time.monotonic() < deadline:
            try:
                self.root.after(50, lambda: self._finish_close(cleanup_done, deadline))
                return
            except tk.TclError:
                pass
        try:
            release_instance_lock(current_instance(), self._instance_lock)
        except Exception:  # noqa: BLE001
            pass
        self._instance_lock = None
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def on_close(self) -> None:
        if getattr(self, "_closing", False):
            return
        self._closing = True
        log_event("ui", "助手窗口关闭")
        # 先把窗口隐藏掉，点 X 立即有反应。
        # CDP/websocket 停止操作最坏会各卡几秒，不能放在 Tk UI 线程里同步做。
        try:
            self.root.withdraw()
        except tk.TclError:
            pass
        try:
            if not getattr(self, "_cmd_preset_loaded", False):
                self._save_current_slot_into_memory()
            self._persist_slots()
        except Exception:  # noqa: BLE001
            pass
        try:
            self._read_form_into_config(silent=True)
        except Exception:  # noqa: BLE001
            pass
        try:
            save_config(self.config)  # 退出时同步落盘一次，保证最后的改动不丢
        except Exception:  # noqa: BLE001
            pass
        need_click_tp_off = False
        try:
            var = getattr(self, "assist_click_tp_var", None)
            need_click_tp_off = bool(var is not None and var.get())
        except Exception:  # noqa: BLE001
            pass

        cleanup_done = threading.Event()

        def cleanup() -> None:
            try:
                recorder = getattr(self, "_cmd_recorder", None)
                if recorder is not None and recorder.recording:
                    try:
                        recorder.stop()
                    except Exception:  # noqa: BLE001
                        pass
                runner = getattr(self, "instruction_runner", None)
                if runner is not None and getattr(runner, "running", False):
                    try:
                        runner.stop()
                    except Exception:  # noqa: BLE001
                        pass
                if getattr(self, "_plank_running", False):
                    try:
                        bridge = getattr(self.assist, "bridge", None)
                        if bridge is not None:
                            bridge.eval_js(
                                "(window.__zzAssist&&window.__zzAssist.autoJumpStop"
                                "&&window.__zzAssist.autoJumpStop(),'ok')"
                            )
                    except Exception:  # noqa: BLE001
                        pass
                treasure_stop = getattr(self, "_treasure_stop", None)
                if treasure_stop is not None:
                    try:
                        treasure_stop.set()
                    except Exception:  # noqa: BLE001
                        pass
                treasure_runner = getattr(self, "_treasure_runner", None)
                if treasure_runner is not None:
                    try:
                        treasure_runner.stop()
                    except Exception:  # noqa: BLE001
                        pass
                if need_click_tp_off:
                    try:
                        self.assist.click_teleport(False)
                    except Exception:  # noqa: BLE001
                        pass
                gacha = getattr(self, "_gacha_cdp_obj", None)
                if gacha is not None:
                    try:
                        if getattr(self, "_gacha_running", False):
                            gacha.stop()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        gacha.close()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    self.assist.stop()
                except Exception:  # noqa: BLE001
                    pass
                proc = getattr(self, "_game_proc", None)
                if proc is not None and proc.poll() is None:
                    try:
                        proc.terminate()
                    except Exception:  # noqa: BLE001
                        pass
            finally:
                try:
                    keyboard.unhook_all_hotkeys()
                except Exception:  # noqa: BLE001
                    pass
                cleanup_done.set()

        threading.Thread(target=cleanup, daemon=True, name="ui-close-cleanup").start()
        # 隐藏后最多等 1.5 秒让 stopAll 发出去，超时直接销毁窗口退出
        deadline = time.monotonic() + 1.5
        try:
            self.root.after(50, lambda: self._finish_close(cleanup_done, deadline))
        except tk.TclError:
            self._finish_close(cleanup_done, deadline)

    @staticmethod
    def _guild_power_text(value: Any) -> str:
        try:
            return format(int(value), ",")
        except (TypeError, ValueError):
            return "0"

    @staticmethod
    def _guild_member_power_text(value: Any) -> str:
        try:
            return format(int(value), ",")
        except (TypeError, ValueError):
            return "0"

    @classmethod
    def _guild_team_text(cls, member: Dict[str, Any], teams=None, default: str = "未配置") -> str:
        if teams is None:
            teams = member.get("teamPowers") or []
        if not teams:
            return default
        parts = []
        for index, team in enumerate(teams):
            if not isinstance(team, dict):
                continue
            slot = team.get("slot") or (index + 1)
            parts.append("队%s %s" % (slot, cls._guild_member_power_text(team.get("power"))))
        return " / ".join(parts) or "未配置"

    @classmethod
    def _guild_group_power(cls, members: List[Dict[str, Any]]):
        power = sum(int(m.get("power") or 0) for m in members)
        return power, 0, bool(members)

    def _build_guild_panel(self, parent: ttk.Frame) -> None:
        bar = ttk.Frame(parent)
        bar.pack(fill=tk.X, pady=(0, 4))
        ttk.Label(bar, text="阵营").pack(side=tk.LEFT)
        self._guild_camp_var = tk.StringVar(value="全部")
        ttk.Combobox(
            bar, textvariable=self._guild_camp_var, values=["全部", "我方", "敌方"],
            width=6, state="readonly",
        ).pack(side=tk.LEFT, padx=(4, 10))
        self._guild_query_btn = ttk.Button(
            bar, text="查询", width=8, command=self._guild_query
        )
        self._guild_query_btn.pack(side=tk.LEFT)
        self._guild_copy_btn = ttk.Button(
            bar, text="复制结果", width=9, command=self._guild_copy
        )
        self._guild_copy_btn.pack(side=tk.LEFT, padx=(6, 0))
        self._guild_export_btn = ttk.Button(
            bar, text="全部导出", width=9, command=self._guild_export_all
        )
        self._guild_export_btn.pack(side=tk.LEFT, padx=(6, 0))

        self._guild_status = tk.StringVar(value="点「查询」读取据点成员与战力（每方 1~13 号据点）")
        ttk.Label(
            parent, textvariable=self._guild_status, foreground="#1a4d8f",
        ).pack(fill=tk.X, anchor=tk.W, pady=(0, 4))

        body = ttk.Frame(parent)
        body.pack(fill=tk.BOTH, expand=True)
        columns = ("camp", "stronghold", "count", "power", "members")
        tree = ttk.Treeview(body, columns=columns, show="headings", height=8)
        for col, text, width, anchor_side in (
            ("camp", "阵营", 60, tk.CENTER),
            ("stronghold", "据点", 70, tk.CENTER),
            ("count", "人数", 50, tk.CENTER),
            ("power", "总战力", 110, tk.E),
            ("members", "成员", 360, tk.W),
        ):
            tree.heading(col, text=text)
            tree.column(col, width=width, anchor=anchor_side, stretch=(col == "members"))
        vsb = ttk.Scrollbar(body, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)

        detail = ttk.LabelFrame(parent, text="成员明细", padding=4)
        detail.pack(fill=tk.X, pady=(6, 0))
        text = tk.Text(detail, height=8, wrap=tk.WORD, font=("Microsoft YaHei UI", 9))
        tsb = ttk.Scrollbar(detail, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=tsb.set, state=tk.DISABLED)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tsb.pack(side=tk.RIGHT, fill=tk.Y)

        self._guild_tree = tree
        self._guild_text = text
        tree.bind("<<TreeviewSelect>>", self._guild_show_detail)

    def _guild_query(self, export: bool = False) -> None:
        tree = getattr(self, "_guild_tree", None)
        if tree is None or not tree.winfo_exists():
            return
        if not self.assist.running:
            try:
                self.start_assist()
            except Exception:  # noqa: BLE001
                pass
        if not export:
            self._guild_export_pending = False
        camp = {"我方": 1, "敌方": 2}.get(self._guild_camp_var.get(), 0)
        result = self.assist.guild_intel_start(camp)
        if not result.get("ok"):
            self._guild_status.set("查询失败：%s" % (result.get("error") or "未知原因"))
            if export:
                self._guild_set_export_busy(False)
                self._guild_export_pending = False
            return
        self._guild_status.set("查询中 0/%s…" % (result.get("total") or 26))
        if not getattr(self, "_guild_polling", False):
            self._guild_polling = True
            self.root.after(300, self._guild_poll)

    def _guild_poll(self) -> None:
        tree = getattr(self, "_guild_tree", None)
        if tree is None or not tree.winfo_exists():
            self._guild_polling = False
            return
        state = self.assist.guild_intel_state()
        if not state:
            self.root.after(400, self._guild_poll)
            return
        done = int(state.get("done") or 0)
        total = int(state.get("total") or 0)
        if state.get("running"):
            self._guild_status.set("查询中 %d/%d…" % (done, total))
            self.root.after(350, self._guild_poll)
            return
        self._guild_polling = False
        self._guild_render(state.get("rows") or [])
        if getattr(self, "_guild_export_pending", False):
            self._guild_export_pending = False
            self.root.after(80, self._guild_start_export_teams)

    def _guild_render(self, rows: List[Dict[str, Any]]) -> None:
        tree = getattr(self, "_guild_tree", None)
        if tree is None:
            return
        rows = sorted(
            rows,
            key=lambda row: (int(row.get("camp") or 0), int(row.get("id") or 0)),
        )
        self._guild_rows = rows
        self._guild_teams_cache = {}
        self._guild_teams_loading = False
        self._guild_teams_key = None
        try:
            tree.delete(*tree.get_children())
        except tk.TclError:
            return
        own_count = own_power = enemy_count = enemy_power = 0
        own_unset = enemy_unset = 0
        for row in rows:
            camp = int(row.get("camp") or 0)
            label = "我方" if camp == 1 else "敌方"
            error = str(row.get("error") or "")
            members = row.get("members") or []
            if error:
                count = 0
                power_text = "0"
                summary = "查询失败：%s" % error
            else:
                count = int(row.get("count") or len(members))
                power, unset, has_real = self._guild_group_power(members)
                power_text = self._guild_power_text(power)
                if members:
                    parts = []
                    for member in members[:3]:
                        name = str(member.get("name") or member.get("id") or "?")
                        parts.append("%s(%s)" % (name, self._guild_member_power_text(member.get("power"))))
                    summary = "、".join(parts)
                    if len(members) > 3:
                        summary += " 等 %d 人" % len(members)
                else:
                    summary = "（无人驻守）"
                if camp == 1:
                    own_count += count
                    own_power += power
                    own_unset += unset
                elif camp == 2:
                    enemy_count += count
                    enemy_power += power
                    enemy_unset += unset
            tree.insert("", "end", values=(
                label,
                "%d 号" % int(row.get("id") or 0),
                count,
                power_text,
                summary,
            ))
        unset_hint = ""
        if own_unset or enemy_unset:
            unset_hint = "（%d 人未配置队伍）" % (own_unset + enemy_unset)
        self._guild_status.set(
            "我方 %d 人 / 战力 %s；敌方 %d 人 / 战力 %s%s"
            % (own_count, self._guild_power_text(own_power), enemy_count,
               self._guild_power_text(enemy_power), unset_hint)
        )
        if rows:
            first = tree.get_children()
            if first:
                tree.selection_set(first[0])

    def _guild_show_detail(self, _event=None) -> None:
        tree = getattr(self, "_guild_tree", None)
        text = getattr(self, "_guild_text", None)
        if tree is None or text is None:
            return
        selection = tree.selection()
        if not selection:
            return
        index = tree.index(selection[0])
        rows = getattr(self, "_guild_rows", [])
        if index < 0 or index >= len(rows):
            return
        row = rows[index]
        camp_id = int(row.get("camp") or 0)
        spot_id = int(row.get("id") or 0)
        camp = "我方" if camp_id == 1 else "敌方"
        members = row.get("members") or []
        cache = getattr(self, "_guild_teams_cache", {}).get((camp_id, spot_id))
        loading = bool(getattr(self, "_guild_teams_loading", False)) and getattr(
            self, "_guild_teams_key", None
        ) == (camp_id, spot_id)
        if (
            members
            and cache is None
            and not getattr(self, "_guild_teams_loading", False)
            and not getattr(self, "_guild_exporting", False)
        ):
            self._guild_start_teams(camp_id, spot_id)
            loading = True
        power, unset, has_real = self._guild_group_power(members)
        power_text = self._guild_power_text(power)
        lines = [
            "%s %d 号据点｜人数 %s｜总战力 %s"
            % (camp, int(row.get("id") or 0), row.get("count") or 0, power_text)
        ]
        error = str(row.get("error") or "")
        if error:
            lines.append("查询失败：%s" % error)
        if unset:
            lines.append("其中 %d 人未配置队伍，占位战力（100/200/300）不计入总战力。" % unset)
        for member_index, member in enumerate(members, 1):
            teams = None
            if cache is not None:
                teams = cache.get(str(member.get("id")))
            if teams is not None:
                team_default = "未配置"
            elif loading:
                team_default = "读取中…"
            elif cache is None:
                team_default = "未读取"
            else:
                team_default = "未配置"
            lines.append(
                "%2d. %s  总战力 %s  三队：%s  等级 %s  区服 %s  ID %s"
                % (
                    member_index,
                    member.get("name") or "?",
                    self._guild_member_power_text(member.get("power")),
                    self._guild_team_text(member, teams, team_default),
                    member.get("level") or 0,
                    member.get("server") or "-",
                    member.get("id") or "-",
                )
            )
        if members and cache is None and not loading:
            lines.append("分队战力未读取：点「查询」后重新选中据点。")
        text.configure(state=tk.NORMAL)
        text.delete("1.0", tk.END)
        text.insert("1.0", "\n".join(lines))
        text.configure(state=tk.DISABLED)

    def _guild_start_teams(self, camp: int, stronghold: int) -> None:
        key = (int(camp), int(stronghold))
        self._guild_teams_key = key
        self._guild_teams_loading = True
        result = self.assist.guild_teams_start(camp, stronghold)
        if not result.get("ok"):
            self._guild_teams_loading = False
            self._guild_teams_cache[key] = {}
            self._guild_status.set("分队战力：%s" % (result.get("error") or "读取失败"))
            self.root.after(50, self._guild_show_detail)
            return
        self._guild_status.set(
            "正在读取 %d 号据点分队战力 0/%s…"
            % (int(stronghold), result.get("total") or 0)
        )
        self.root.after(250, self._guild_poll_teams)

    def _guild_poll_teams(self) -> None:
        state = self.assist.guild_teams_state()
        if not state:
            self._guild_teams_loading = False
            return
        if state.get("running"):
            self._guild_status.set(
                "正在读取 %s 号据点分队战力 %d/%d…"
                % (state.get("id") or 0, state.get("done") or 0, state.get("total") or 0)
            )
            self.root.after(300, self._guild_poll_teams)
            return
        key = (int(state.get("camp") or 0), int(state.get("id") or 0))
        self._guild_teams_cache[key] = state.get("teams") or {}
        self._guild_teams_loading = False
        error = str(state.get("error") or "")
        if error:
            self._guild_status.set("分队战力读取失败：%s" % error)
        else:
            self._guild_status.set("分队战力已读取")
        self._guild_show_detail()

    def _guild_set_export_busy(self, busy: bool) -> None:
        self._guild_exporting = bool(busy)
        state = tk.DISABLED if busy else tk.NORMAL
        for name in ("_guild_query_btn", "_guild_copy_btn", "_guild_export_btn"):
            button = getattr(self, name, None)
            if button is None:
                continue
            try:
                button.configure(state=state)
            except tk.TclError:
                pass

    def _guild_export_all(self) -> None:
        """一键查询全部据点 + 每个成员的三个队战力，然后导出 TXT（可选 CSV）。"""
        if getattr(self, "_guild_exporting", False):
            return
        self._guild_set_export_busy(True)
        self._guild_export_pending = True
        self._guild_export_rows = []
        self._guild_export_index = 0
        self._guild_export_errors = []
        self._guild_export_retry = 0
        try:
            self._guild_camp_var.set("全部")
        except tk.TclError:
            pass
        self._guild_status.set("准备导出：先查询全部据点…")
        self._guild_query(export=True)

    def _guild_start_export_teams(self) -> None:
        rows = [
            row for row in getattr(self, "_guild_rows", [])
            if (row.get("members") or []) and not row.get("error")
        ]
        self._guild_export_rows = rows
        self._guild_export_index = 0
        self._guild_export_retry = 0
        if not rows:
            self._guild_finish_export()
            return
        self._guild_next_export_team()

    def _guild_next_export_team(self) -> None:
        rows = getattr(self, "_guild_export_rows", [])
        index = getattr(self, "_guild_export_index", 0)
        if index >= len(rows):
            self._guild_finish_export()
            return
        row = rows[index]
        camp = int(row.get("camp") or 0)
        spot = int(row.get("id") or 0)
        key = (camp, spot)
        cache = getattr(self, "_guild_teams_cache", {})
        if key in cache:
            self._guild_export_index = index + 1
            self._guild_export_retry = 0
            self.root.after(15, self._guild_next_export_team)
            return
        result = self.assist.guild_teams_start(camp, spot)
        if not result.get("ok"):
            error = str(result.get("error") or "读取失败")
            if "正在读取其他据点" in error and getattr(self, "_guild_export_retry", 0) < 40:
                self._guild_export_retry += 1
                self._guild_status.set("等待上一个据点读取完成…")
                self.root.after(300, self._guild_next_export_team)
                return
            self._guild_export_errors.append("%s%d号：%s" % ("我方" if camp == 1 else "敌方", spot, error))
            self._guild_export_index = index + 1
            self._guild_export_retry = 0
            self.root.after(30, self._guild_next_export_team)
            return
        self._guild_export_retry = 0
        self._guild_status.set(
            "正在读取分队 %d/%d 个据点（%s %d号）…"
            % (index + 1, len(rows), "我方" if camp == 1 else "敌方", spot)
        )
        self.root.after(250, self._guild_poll_export_team)

    def _guild_poll_export_team(self) -> None:
        state = self.assist.guild_teams_state()
        if not state:
            self._guild_export_index += 1
            self.root.after(50, self._guild_next_export_team)
            return
        if state.get("running"):
            self._guild_status.set(
                "正在读取分队 %d/%d 个据点，当前 %d/%d 人…"
                % (
                    getattr(self, "_guild_export_index", 0) + 1,
                    len(getattr(self, "_guild_export_rows", [])),
                    state.get("done") or 0,
                    state.get("total") or 0,
                )
            )
            self.root.after(300, self._guild_poll_export_team)
            return
        camp = int(state.get("camp") or 0)
        spot = int(state.get("id") or 0)
        if camp and spot:
            self._guild_teams_cache[(camp, spot)] = state.get("teams") or {}
        error = str(state.get("error") or "")
        if error:
            self._guild_export_errors.append(
                "%s%d号：%s" % ("我方" if camp == 1 else "敌方", spot, error)
            )
        self._guild_export_index += 1
        self.root.after(30, self._guild_next_export_team)

    def _guild_finish_export(self) -> None:
        self._guild_set_export_busy(False)
        try:
            self._guild_show_detail()
        except tk.TclError:
            pass
        if not getattr(self, "_guild_rows", []):
            self._guild_status.set("没有可导出的数据")
            return
        default_name = "公会战情报_%s.txt" % time.strftime("%Y%m%d_%H%M")
        path = filedialog.asksaveasfilename(
            parent=self.root,
            title="导出公会战情报",
            defaultextension=".txt",
            initialfile=default_name,
            filetypes=[
                ("文本文件（微信/QQ 可直接打开）", "*.txt"),
                ("CSV 文件", "*.csv"),
                ("所有文件", "*.*"),
            ],
        )
        if not path:
            self._guild_status.set("已取消导出（数据已缓存，可直接选中据点查看）")
            return
        try:
            members = self._guild_write_table(path)
        except OSError as exc:
            self._guild_status.set("导出失败：%s" % exc)
            messagebox.showerror("导出失败", str(exc), parent=self.root)
            return
        errors = len(getattr(self, "_guild_export_errors", []))
        text = "已导出 %d 个据点 / %d 人" % (
            len(getattr(self, "_guild_export_rows", [])), members
        )
        if errors:
            text += "；%d 个据点读取失败" % errors
        self._guild_status.set(text + "：" + path)

    def _guild_write_table(self, path: str) -> int:
        total_members = 0
        delimiter = "\t" if path.lower().endswith(".txt") else ","
        with open(path, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter=delimiter)
            writer.writerow([
                "阵营", "据点", "序号", "成员", "总战力",
                "队1战力", "队2战力", "队3战力", "等级", "区服", "ID",
            ])
            for row in getattr(self, "_guild_rows", []):
                camp = int(row.get("camp") or 0)
                label = "我方" if camp == 1 else "敌方"
                spot = int(row.get("id") or 0)
                cache = getattr(self, "_guild_teams_cache", {}).get((camp, spot)) or {}
                for index, member in enumerate(row.get("members") or [], 1):
                    teams = cache.get(str(member.get("id"))) or []
                    by_slot: Dict[int, Any] = {}
                    for team in teams:
                        if not isinstance(team, dict):
                            continue
                        try:
                            slot = int(team.get("slot") or 0)
                            by_slot[slot] = int(team.get("power") or 0)
                        except (TypeError, ValueError):
                            continue
                    writer.writerow([
                        label,
                        spot,
                        index,
                        member.get("name") or "?",
                        int(member.get("power") or 0),
                        by_slot.get(1, ""),
                        by_slot.get(2, ""),
                        by_slot.get(3, ""),
                        member.get("level") or 0,
                        member.get("server") or "",
                        member.get("id") or "",
                    ])
                    total_members += 1
            writer.writerow([])
            writer.writerow(["汇总"])
            writer.writerow(["阵营", "人数", "真实总战力", "未配置人数"])
            for camp in (1, 2):
                members = [
                    member
                    for row in getattr(self, "_guild_rows", [])
                    if int(row.get("camp") or 0) == camp
                    for member in (row.get("members") or [])
                ]
                power, unset, _ = self._guild_group_power(members)
                writer.writerow([
                    "我方" if camp == 1 else "敌方",
                    len(members),
                    power,
                    unset,
                ])
        return total_members

    def _guild_copy(self) -> None:
        rows = getattr(self, "_guild_rows", [])
        if not rows:
            self._guild_status.set("还没有查询结果")
            return
        lines: List[str] = []
        for row in rows:
            camp = "我方" if int(row.get("camp") or 0) == 1 else "敌方"
            members = row.get("members") or []
            power, unset, has_real = self._guild_group_power(members)
            power_text = "未配置" if members and not has_real else self._guild_power_text(power)
            lines.append(
                "%s %d 号据点  人数 %s  总战力 %s"
                % (camp, int(row.get("id") or 0), row.get("count") or 0, power_text)
            )
            if unset:
                lines.append("  其中 %d 人未配置队伍（占位战力不计入总战力）" % unset)
            if row.get("error"):
                lines.append("  查询失败：%s" % row.get("error"))
                continue
            cache = getattr(self, "_guild_teams_cache", {}).get(
                (int(row.get("camp") or 0), int(row.get("id") or 0))
            ) or {}
            for member in members:
                teams = cache.get(str(member.get("id")))
                lines.append(
                    "  %s  总战力 %s  三队：%s  等级 %s  区服 %s  ID %s"
                    % (
                        member.get("name") or "?",
                        self._guild_member_power_text(member.get("power")),
                        self._guild_team_text(member, teams, "未读取"),
                        member.get("level") or 0,
                        member.get("server") or "-",
                        member.get("id") or "-",
                    )
                )
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self._guild_status.set("已复制 %d 条据点记录" % len(rows))

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    AppUI().run()
