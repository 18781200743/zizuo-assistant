"""抽卡配置常量与结果统计读写（直连接口版，不含截图模板）。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List


def project_root() -> Path:
    """与 config_store 一致：源码根目录 / 打包后 exe 旁。"""
    import sys

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


DEFAULT_GACHA: Dict[str, Any] = {
    "enabled_cards": [],
    "slot": 1,
    "max_draws": 0,
    "settle_ms": 2800,
    "match_threshold": 0.82,
    "no_hit_action": "正常抽卡",
    "use_green_gem": False,
    "use_max_button": True,
    "stop_on_hit": False,
}


def normalize_gacha(raw: Any) -> Dict[str, Any]:
    data = DEFAULT_GACHA.copy()
    if isinstance(raw, dict):
        data.update(raw)
    enabled = data.get("enabled_cards") or []
    if not isinstance(enabled, list):
        enabled = []
    data["enabled_cards"] = [str(x) for x in enabled if str(x).strip()]
    try:
        slot = int(data.get("slot", 1))
    except (TypeError, ValueError):
        slot = 1
    data["slot"] = max(1, min(10, slot))
    try:
        data["max_draws"] = max(0, int(data.get("max_draws", 0)))
    except (TypeError, ValueError):
        data["max_draws"] = 0
    try:
        data["settle_ms"] = max(0, int(data.get("settle_ms", 2800)))
    except (TypeError, ValueError):
        data["settle_ms"] = 2800
    try:
        data["match_threshold"] = float(data.get("match_threshold", 0.82))
    except (TypeError, ValueError):
        data["match_threshold"] = 0.82
    data["no_hit_action"] = "正常抽卡"
    data["use_green_gem"] = bool(data.get("use_green_gem", False))
    data["use_max_button"] = bool(data.get("use_max_button", True))
    data["stop_on_hit"] = bool(data.get("stop_on_hit", False))
    return data


def gacha_result_path() -> Path:
    path = project_root() / "saves"
    path.mkdir(parents=True, exist_ok=True)
    return path / "gacha_result.json"


def load_gacha_results() -> List[Dict[str, Any]]:
    path = gacha_result_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    if isinstance(data, list):
        return data
    return []


def append_gacha_result(session: Dict[str, Any]) -> None:
    rows = load_gacha_results()
    rows.append(session)
    gacha_result_path().write_text(
        json.dumps(rows, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def new_gacha_session(enabled_cards: List[str]) -> Dict[str, Any]:
    counts = {name: 0 for name in enabled_cards}
    return {
        "开始时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "结束时间": "",
        "目标卡": list(enabled_cards),
        "结果": {
            **counts,
            "总次数": 0,
            "目标命中次数": 0,
            "命中目标": [],
        },
    }
