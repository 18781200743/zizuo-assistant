"""百炼营地官方活动接口（api.greentool.net）。

数据来自微信小程序「百炼营地」的官方接口，不是参考脚本的私有后端。
目前封装读取配置/签到/抽奖/记录，以及从官方社区页自动发现活动 key。
调用前请确认 key 和 unionid 属于当前账号。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

API_BASE = "https://api.greentool.net"
DEFAULT_APP_ID = "wx1040580e77dcdf6a"
DEFAULT_CORPID = "ww6c1be46ac3f1fceb"
DEFAULT_LINK_SOURCE = "小程序：其他"


class CampOfficialError(RuntimeError):
    pass


class CampOfficial:
    def __init__(
        self,
        unionid: str,
        key: str,
        app_id: str = DEFAULT_APP_ID,
        corpid: str = DEFAULT_CORPID,
        link_source: str = DEFAULT_LINK_SOURCE,
        team_id: int = 0,
        timeout: float = 10.0,
    ) -> None:
        self.unionid = str(unionid or "").strip()
        self.key = str(key or "").strip()
        self.app_id = str(app_id or DEFAULT_APP_ID).strip()
        self.corpid = str(corpid or DEFAULT_CORPID).strip()
        self.link_source = str(link_source or DEFAULT_LINK_SOURCE)
        self.team_id = int(team_id or 0)
        self.timeout = float(timeout)

    def _base(self) -> Dict[str, Any]:
        return {
            "corpid": self.corpid,
            "app_id": self.app_id,
            "key": self.key,
            "unionid": self.unionid,
        }

    def _request(
        self,
        path: str,
        body: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        req = urllib.request.Request(
            API_BASE + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers=headers or {},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:
                pass
            raise CampOfficialError("HTTP %s：%s" % (exc.code, detail[:200])) from exc
        except Exception as exc:  # noqa: BLE001
            raise CampOfficialError("请求失败：%s" % exc) from exc
        try:
            data = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            raise CampOfficialError("返回不是 JSON：%s" % text[:200]) from exc
        if not isinstance(data, dict):
            raise CampOfficialError("返回格式不对")
        return data

    def _post(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.unionid:
            raise CampOfficialError("缺少 unionid，请先在百炼营地设置里填写")
        if not self.key:
            raise CampOfficialError("缺少活动 key")
        body = self._base()
        body.update(payload or {})
        return self._request(path, body, {
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
        })

    def _post_mini(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """小程序社区接口：只需要 unionid，不需要活动 key。"""
        if not self.unionid:
            raise CampOfficialError("缺少 unionid，请先在百炼营地设置里填写")
        body = dict(payload or {})
        body.setdefault("unionid", self.unionid)
        return self._request(path, body, {
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
            "X-Mini-Appid": self.app_id,
            "X-Mini-Corpid": self.corpid,
        })

    # ---- 官方接口 ----
    def discover_activity_keys(self, plate_id: int = 166) -> List[Dict[str, str]]:
        """从官方社区页找出当前挂出来的活动 key。

        社区页的 icon_list/activity_list 里会有形如
        `pages/Activity/activityPlatter/index.html?key=xxxx` 的入口。
        """
        response = self._post_mini(
            "/miniprogram/v1/mini/plate/details",
            {"id": int(plate_id)},
        )
        if response.get("code") not in (0, "0"):
            raise CampOfficialError(
                str(response.get("msg") or "官方社区页没有返回活动列表")
            )
        data = response.get("data")
        if not isinstance(data, dict):
            raise CampOfficialError("官方社区页返回格式不对")
        found: List[Dict[str, str]] = []
        for field in ("icon_list", "activity_list"):
            items = data.get(field)
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                key = str(item.get("key") or "").strip()
                url = str(item.get("url") or "")
                if not key and url:
                    try:
                        query = urllib.parse.parse_qs(
                            urllib.parse.urlparse(url).query
                        )
                    except Exception:  # noqa: BLE001
                        query = {}
                    values = query.get("key") or []
                    if values:
                        key = str(values[0]).strip()
                if not key:
                    continue
                found.append({
                    "key": key,
                    "title": str(item.get("title") or ""),
                    "url": url,
                })
        result: List[Dict[str, str]] = []
        seen = set()
        for item in found:
            if item["key"] in seen:
                continue
            seen.add(item["key"])
            result.append(item)
        return result

    def fetch_conf(self) -> Dict[str, Any]:
        return self._post("/assortment/get/conf", {
            "link_source": self.link_source,
            "team_id": self.team_id,
        })

    def sign(self) -> Dict[str, Any]:
        return self._post("/assortment/create/sign", {"sign_type": 0})

    def lottery(self) -> Dict[str, Any]:
        return self._post("/assortment/user/lottery", {})

    def sign_calendar(self) -> Dict[str, Any]:
        return self._post("/assortment/get/sign/calendar", {})

    def records(self, page_no: int = 1, page_size: int = 1000) -> Dict[str, Any]:
        return self._post("/assortment/get/user/record/list", {
            "page_no": int(page_no),
            "page_size": int(page_size),
        })


def parse_conf(response: Dict[str, Any]) -> Dict[str, Any]:
    """把官方配置整理成页面好用的结构。"""
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, dict):
        raise CampOfficialError(str((response or {}).get("msg") or "没有返回活动配置"))
    modules: Dict[int, Dict[str, Any]] = {}
    for item in data.get("module_list") or []:
        if not isinstance(item, dict):
            continue
        try:
            config = json.loads(item.get("module_json") or "{}")
        except Exception:
            config = {}
        modules[int(item.get("module_type") or 0)] = {
            "config": config,
            "rewards": item.get("reward_lottery_list") or item.get("reward_sign_list") or [],
        }
    lottery = modules.get(1, {})
    sign = modules.get(2, {})
    lottery_cfg = lottery.get("config") or {}
    sign_cfg = sign.get("config") or {}
    return {
        "id": data.get("id") or 0,
        "title": str(data.get("title") or ""),
        "start_at": str(data.get("start_at") or ""),
        "end_at": str(data.get("end_at") or ""),
        "bg_img": str(data.get("bg_img") or ""),
        "rule_content": str(data.get("rule_content") or ""),
        "lottery_remaining": lottery_cfg.get("user_lottery_num"),
        "sign_count": sign_cfg.get("sign_count"),
        "activity_date": sign_cfg.get("activity_date"),
        "lottery_rewards": lottery.get("rewards") or [],
        "sign_rewards": sign.get("rewards") or [],
        "raw": data,
    }
