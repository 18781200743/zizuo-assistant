"""配置读写。"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from .gacha_store import DEFAULT_GACHA, normalize_gacha
from .instance import (
    base_root,
    current_instance,
    data_root,
    default_port,
    default_stop_hotkey,
    saves_dir,
    window_title,
)


# 极速快乐·快乐刷金 可选怪物（和 instruction_library.FAST_GOLD_ROUTE 对应）
FAST_GOLD_MONSTERS = [
    "树精长老",
    "巨型蜘蛛",
    "岩石巨像",
    "火焰石像",
    "疯牛魔王",
    "剧毒蝎王",
    "独眼食人魔",
    "树精领主",
]

# 旧默认 BOSS 关键字（含「领主/魔王/君主」，会误判普通怪）；用于自动迁移
_LEGACY_BOSS_KEYWORDS = ["BOSS", "Boss", "boss", "首领", "魔王", "君主", "领主", "大魔王"]

DEFAULT_ASSIST: Dict[str, Any] = {
    # 小怪 / BOSS 死亡后各等多少秒再重进地图
    "mob_seconds": 1,
    "boss_seconds": 3,
    # 红包领取频道（world=世界 / cross=跨服 / guild=公会），默认全选
    "red_channels": ["world", "cross", "guild"],
    # 红包领取随机间隔：1-10 / 10-50 / 50-100 / 100-200，默认 100-200
    "red_gap": "100-200",
    # 极速快乐·快乐刷金 勾选的怪物（默认全选）
    "fast_gold_monsters": FAST_GOLD_MONSTERS.copy(),
    # 极速快乐·每小时金币上限：达到后休息到下一个整点自动继续（0 = 不限）
    "fast_gold_cap_enabled": True,
    "fast_gold_cap": 12000,
    # 极速快乐·刷肉：一行一个「怪物名,x,y」（x,y 可省略），和刷金一样瞬移→清怪
    "fast_meat_route": "",
    # 定时开始：从点「开始」算，多少分钟后才真正开始（0 = 立即）
    "fast_start_delay_minutes": 0,
    # 极速快乐·定时停止（分钟，0 = 不启用）
    "fast_timer_minutes": 0,
    # 定时关机（从点开始算，分钟，0 = 不启用；和定时停止相互独立）
    "fast_shutdown_minutes": 0,
    # 旧版：定时到点后关闭电脑（保留兼容，不再使用）
    "fast_timer_shutdown": False,
    # 自动宝箱：每 8 秒检查当前地图的 BOSS 掉落宝箱并自动开箱
    "chest_enabled": False,
    # 自动领奖：出现「获得奖励」这类弹框时自动点掉（只点弹框自己的按钮）
    "auto_reward_enabled": False,
    # 解锁迷雾：隐藏当前地图的雾层（客户端显示，不改服务器数据）
    "fog_enabled": False,
    # 开关状态：重启工具后自动恢复（以前重启就变「已关闭」）
    "mob_enabled": False,
    "boss_enabled": False,
    # 界面启动时没有游戏窗就自动开一个（关掉后仍可手动点「打开游戏窗口」）
    "auto_open_window": False,
    # 游戏窗 CDP 调试端口，与 game_window 里的 --remote-debugging-port 保持一致
    "cdp_port": 9229,
    # 战斗参数（参考工具同款，默认关闭）：
    #   damage_value   倍伤倍率（1 = 不改）
    #   vision_mode    视野：-1 关闭 / 0 不让怪发现 / 1 扩大索敌
    #   cooldown_seconds 技能冷却（秒）
    "damage_value": 2,
    "vision_mode": -1,
    "cooldown_seconds": 3,
    # 快速复活：mode = item 道具 / ad 广告 / tp 传送回营地；delay 秒
    "revive_mode": "tp",
    "revive_delay": 0.5,
    # 快速复活检测间隔（毫秒，30-1000）：越小发现倒地越快，CPU 略高
    "revive_scan_ms": 100,
    # 调 MEMK 后等它原地复活的时长（毫秒，0-5000）：0 = 不等待直接走营地
    "revive_memk_ms": 800,
    # 每次复活完成后的冷却（毫秒，0-5000）：期间新倒地先不处理，避免连发
    "revive_cooldown_ms": 500,
    # 自动复活开关：重启助手后按这里恢复（之前重启一律被关掉）
    "revive_enabled": False,
    # BOSS 判定：怪物名包含这些关键字；也可以直接用怪物编号
    # 注意：不要放「领主/魔王/君主」这类词——「骷髅领主」这种普通怪会被误判成 BOSS。
    # 名字里没带 BOSS 的真 BOSS，运行时会用「血量 >= 50 万」兜底识别。
    "boss_keywords": ["BOSS", "Boss", "boss", "首领", "精英", "elite", "精英怪", "头目"],
    "boss_ids": [],
    # 字段名覆盖：游戏改名后在这里填 {"redClaim": "新的方法名"} 即可，不用改代码
    "names": {},
}

DEFAULT_CONFIG: Dict[str, Any] = {
    "hotkey_start": "f8",
    "hotkey_stop": "f9",
    "hotkey_capture_point": "f7",
    "hotkey_record": "f6",
    "match_threshold": 0.85,
    "click_delay_ms": 300,
    "loop_interval_ms": 800,
    "target_window_title": "小太阳",
    "game_url": "https://mprogram.boomegg.cn/box/game/wx77200645d1c7f35f/h5?appid=wx77200645d1c7f35f&game_platform=h5",
    "game_width": 390,
    "game_height": 844,
    # 游戏窗后端：auto=先 WebView2，9229 起不来自动切 Edge；edge/chrome=直接用浏览器窗口
    "game_window_backend": "auto",
    # 打开游戏的方式：ask=每次问 / builtin=内置游戏窗口 / browser=系统浏览器
    "game_open_mode": "ask",
    "selected_slot": 1,
    "loop_playback": False,
    "tasks": [],
    "gacha": DEFAULT_GACHA.copy(),
    "assist": DEFAULT_ASSIST.copy(),
}


def normalize_assist(value: Any) -> Dict[str, Any]:
    """辅助配置容错：缺项补默认值，类型不对就丢弃该项。"""
    data = DEFAULT_ASSIST.copy()
    if isinstance(value, dict):
        for key, default in DEFAULT_ASSIST.items():
            if key not in value:
                continue
            item = value[key]
            if key in ("mob_enabled", "boss_enabled", "revive_enabled", "chest_enabled",
                       "auto_reward_enabled",
                       "fog_enabled", "fast_gold_cap_enabled",
                       "fast_timer_shutdown"):
                data[key] = bool(item)
            elif key in ("mob_seconds", "boss_seconds"):
                try:
                    seconds = float(item)
                except (TypeError, ValueError):
                    continue
                data[key] = max(0, min(600, seconds))
            elif key == "damage_value":
                try:
                    data[key] = max(1.0, min(70000.0, float(item)))
                except (TypeError, ValueError):
                    continue
            elif key == "cooldown_seconds":
                try:
                    data[key] = max(0.1, min(3600.0, float(item)))
                except (TypeError, ValueError):
                    continue
            elif key == "revive_delay":
                try:
                    data[key] = max(0.0, min(10.0, float(item)))
                except (TypeError, ValueError):
                    continue
            elif key == "revive_scan_ms":
                try:
                    data[key] = max(30, min(1000, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "revive_memk_ms":
                try:
                    data[key] = max(0, min(5000, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "revive_cooldown_ms":
                try:
                    data[key] = max(0, min(5000, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "blink_target":
                if isinstance(item, str):
                    data[key] = item.strip()[:40]
            elif key == "revive_mode":
                text = str(item or "").strip().lower()
                # 旧的「放弃回城 / 回营地并飞回 / 原地立即」统一迁成免费、更快的「传送回营地」
                if text in ("camp", "free", "instant", "campfly"):
                    text = "tp"
                if text in ("tp", "item", "ad"):
                    data[key] = text
            elif key == "vision_mode":
                try:
                    data[key] = int(item)
                except (TypeError, ValueError):
                    continue
                if data[key] not in (-1, 0, 1):
                    data[key] = -1
            elif key == "cdp_port":
                try:
                    data[key] = int(item)
                except (TypeError, ValueError):
                    continue
            elif key in ("boss_keywords", "boss_ids"):
                if isinstance(item, list):
                    data[key] = [x for x in item if isinstance(x, (str, int))]
            elif key == "names":
                if isinstance(item, dict):
                    data[key] = {str(k): str(v) for k, v in item.items() if isinstance(v, str)}
            elif key == "red_gap":
                text = str(item or "").strip()
                data[key] = text if text in ("1-10", "10-50", "50-100", "100-200") else "100-200"
            elif key == "red_channels":
                if isinstance(item, list):
                    picked = []
                    for name in item:
                        text = str(name or "").strip().lower()
                        if text in ("world", "cross", "guild") and text not in picked:
                            picked.append(text)
                    data[key] = picked
            elif key == "fast_gold_monsters":
                if isinstance(item, list):
                    picked: List[str] = []
                    for name in item:
                        text = str(name or "").strip()
                        if text in FAST_GOLD_MONSTERS and text not in picked:
                            picked.append(text)
                    data[key] = picked
            elif key == "fast_gold_cap":
                try:
                    data[key] = max(0, min(100000000, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "fast_timer_minutes":
                try:
                    data[key] = max(0, min(72 * 60, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "fast_shutdown_minutes":
                try:
                    data[key] = max(0, min(72 * 60, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "fast_start_delay_minutes":
                try:
                    data[key] = max(0, min(72 * 60, int(round(float(item)))))
                except (TypeError, ValueError):
                    continue
            elif key == "fast_meat_route":
                if isinstance(item, str):
                    data[key] = item.strip()[:8000]
            elif key == "auto_open_window":
                data[key] = bool(item)
    # 旧默认把「领主/魔王/君主」当 BOSS 关键字，会把「骷髅领主」这类普通怪误判；
    # 没改过这一项的用户自动换成新默认（改过的保留自定义）。
    stored_keywords = data.get("boss_keywords")
    if isinstance(stored_keywords, list):
        cleaned = [str(x).strip() for x in stored_keywords if str(x).strip()]
        if cleaned == _LEGACY_BOSS_KEYWORDS:
            data["boss_keywords"] = list(DEFAULT_ASSIST["boss_keywords"])
    return data


def project_root() -> Path:
    """源码目录；PyInstaller 打包后为 exe 所在目录。

    macOS 的 .app 放在 /Applications 下是不可写的，配置改放到
    ~/Library/Application Support/Zizuo助手。
    """
    return base_root()


def config_path() -> Path:
    return data_root() / "config.json"


def _seed_instance_config() -> None:
    """首次启动多开实例：从实例 1 复制配置/自定义脚本，并分配独立端口标题热键。"""
    number = current_instance()
    if number <= 1:
        return
    source = base_root() / "config.json"
    raw: Any = None
    if source.exists():
        try:
            loaded = json.loads(source.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = copy.deepcopy(loaded)
        except (OSError, ValueError):
            raw = None
    if raw is None:
        raw = copy.deepcopy(DEFAULT_CONFIG)
    assist = raw.get("assist")
    if not isinstance(assist, dict):
        assist = {}
    assist["cdp_port"] = default_port(number)
    raw["assist"] = assist
    raw["target_window_title"] = window_title(number)
    raw["hotkey_stop"] = default_stop_hotkey(number)
    save_config(raw)

    # 首次创建实例时把自定义运行命令/指令也复制一份，方便直接用；
    # 浏览器登录态/存档不复制（第二个账号需要单独登录）。
    src_saves = base_root() / "saves"
    dst_saves = saves_dir(number)
    for name in ("commands_slots.json", "instructions_user.json", "instructions_overrides.json"):
        src = src_saves / name
        dst = dst_saves / name
        if src.exists() and not dst.exists():
            try:
                shutil.copy2(src, dst)
            except OSError:
                pass


def load_config() -> Dict[str, Any]:
    path = config_path()
    if not path.exists():
        if current_instance() > 1:
            _seed_instance_config()
        if not path.exists():
            save_config(DEFAULT_CONFIG.copy())
            return DEFAULT_CONFIG.copy()
    data = json.loads(path.read_text(encoding="utf-8"))
    merged = DEFAULT_CONFIG.copy()
    merged.update(data)
    # 旧版游戏窗口标题已从「Zizuo游戏窗」改为「小太阳」，自动迁移
    if str(merged.get("target_window_title") or "").strip() in (
        "Zizuo游戏窗", "Zizuo游戏窗口",
    ):
        merged["target_window_title"] = "小太阳"
    if current_instance() > 1:
        # 多开实例固定用各自的窗口标题，避免按标题找错窗口
        merged["target_window_title"] = window_title()
    if not isinstance(merged.get("tasks"), list):
        merged["tasks"] = []
    try:
        slot = int(merged.get("selected_slot", 1))
    except (TypeError, ValueError):
        slot = 1
    merged["selected_slot"] = max(1, min(10, slot))
    merged["gacha"] = normalize_gacha(merged.get("gacha"))
    merged["assist"] = normalize_assist(merged.get("assist"))
    raw_assist = data.get("assist") if isinstance(data, dict) else None
    if current_instance() > 1 and not (
        isinstance(raw_assist, dict) and "cdp_port" in raw_assist
    ):
        merged["assist"]["cdp_port"] = default_port()
    return merged


def save_config(data: Dict[str, Any]) -> None:
    config_path().write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def new_task(
    name: str,
    mode: str = "template",
    image: str = "",
    x: int = 0,
    y: int = 0,
    enabled: bool = True,
    steps: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    return {
        "name": name,
        "enabled": enabled,
        "mode": mode,  # template | point | record
        "image": image,
        "x": x,
        "y": y,
        "offset_x": 0,
        "offset_y": 0,
        "clicks": 1,
        "steps": steps or [],
    }


def list_tasks(config: Dict[str, Any]) -> List[Dict[str, Any]]:
    return list(config.get("tasks") or [])
