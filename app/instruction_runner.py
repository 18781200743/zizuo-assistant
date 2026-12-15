"""运行命令：把「指令脚本」逐行发给游戏页执行。

指令语言和 game_storage_sync 的「自定义指令」一致，一行一条，例如：
    传送(3,2) / 移动(上,3) / 移动(15.0,1.5) / 采集(活动) / 回城()

支持：
    移动(方向或角度,秒) / 等待(秒) / 点击(X%,Y%) / 滚轮(方向,量[,X%,Y%])
    传送(章节,地图[,大陆]) / 回城() / 采集(物品) / 停止()
只做执行核心（单脚本）：跳转(槽位) 需要多槽位，暂不支持。
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .instruction_library import ScriptError, parse_script
from .commands_store import SLOT_COUNT

# 和 game_storage_sync 一致：方向名对应的角度（0=上，顺时针）
DIRECTION_ANGLES: Dict[str, float] = {
    "上": 0.0,
    "右上": 45.0,
    "右": 90.0,
    "右下": 135.0,
    "下": 180.0,
    "左下": 225.0,
    "左": 270.0,
    "左上": 315.0,
}

# 采集按“掉落物品名”匹配（和参考工具一致）。
# 注意：这里写的是背包物品名，不是地图上的资源点名。
COLLECT_KEYWORDS = {
    "木材": ("木材", "木头", "木"),
    "矿石": ("蓝矿石", "红矿石", "矿石", "矿"),
    "蓝矿石": ("蓝矿石", "蓝矿"),
    "红矿石": ("红矿石", "红矿"),
    "彩矿": ("彩矿", "矿石"),
    "宝石": ("宝石",),
    "幸运草": ("幸运草",),
    "训练石": ("训练石",),
    "肉块": ("肉块", "肉"),
    "活动": ("*",),
}

# 采集(活动) 只看“不是日常资源”的掉落，和参考工具的判断一致。
DAILY_DROP_WORDS = ("宝石", "训练石", "幸运草", "彩矿", "矿石", "木材", "肉块", "金币", "钻石")

# 参考工具：英雄停止采集/打怪 5 秒后收口；这里最多等 15 秒，避免脚本卡住。
COLLECT_IDLE_MS = 5000
COLLECT_MAX_WAIT = 15.0
# 允许把“上一条移动步骤里已经开始、刚结算完”的采集算进来。
COLLECT_LOOKBACK_MS = 15000
# 采集瞬移：一次最多处理多少个、整体超时、先传到物品旁边多远、每次等待多久
COLLECT_TELEPORT_TOTAL = 300.0
COLLECT_TELEPORT_MAX = 20
COLLECT_APPROACH = 110
COLLECT_WAIT = 15.0
COLLECT_BOSS_RADIUS = 500
# 刚传送到新地图时，活动物可能还没加载出来；没找到就先等一会儿再扫。
COLLECT_SCAN_WAIT = 8.0


def _config_path() -> Path:
    return Path(__file__).resolve().parent / "automation_config.json"


def load_automation_config() -> Dict[str, Any]:
    try:
        return json.loads(_config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _js(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def with_current_build(mapping: Dict[str, Any], build: Optional[str] = None) -> Dict[str, Any]:
    """确定当前使用哪个 build 的映射；没有对应 build 就明确报“未适配”。"""
    data = dict(mapping or {})
    builds = data.get("builds") or {}
    if build:
        if build not in builds:
            raise ScriptError(
                "游戏版本 %s 未适配运行命令（映射里没有这个 build），请先更新字段映射" % build
            )
        data["current"] = build
    elif "current" not in data:
        if not builds:
            raise ScriptError("没有可用的游戏版本映射")
        data["current"] = sorted(builds.keys())[0]
    return data


# ------------------------------------------------------------------ 注入的输入层

JS_INSTALL = r"""
(function () {
  if (window.__zzCmd && window.__zzCmd.v === 3) return 'ok';
  var find = function (x, y) {
    try { return document.elementFromPoint(x, y) || document.body || document.documentElement; }
    catch (e) { return document.body || document.documentElement; }
  };
  var make = function (type, x, y, buttons) {
    var opts = {
      bubbles: true, cancelable: true, composed: true, view: window,
      clientX: x, clientY: y, screenX: x, screenY: y,
      pointerId: 1, pointerType: 'mouse', isPrimary: true,
      button: 0, buttons: buttons, detail: 1
    };
    try {
      if (type.indexOf('pointer') === 0) return new PointerEvent(type, opts);
      if (type.indexOf('wheel') === 0) return new WheelEvent(type, opts);
      if (type.indexOf('touch') === 0) {
        var touch = new Touch({ identifier: 1, target: find(x, y), clientX: x, clientY: y,
          pageX: x, pageY: y, screenX: x, screenY: y, radiusX: 1, radiusY: 1, force: 1 });
        var list = type === 'touchend' ? [] : [touch];
        return new TouchEvent(type, { bubbles: true, cancelable: true, composed: true,
          touches: list, targetTouches: list, changedTouches: [touch] });
      }
      return new MouseEvent(type, opts);
    } catch (e) { return null; }
  };
  var fire = function (el, type, x, y, buttons) {
    var ev = make(type, x, y, buttons);
    if (ev) { try { el.dispatchEvent(ev); } catch (e) { /* ignore */ } }
  };
  var el = null;
  window.__zzCmd = {
    v: 3,
    click: function (x, y) {
      var t = find(x, y);
      fire(t, 'pointerdown', x, y, 1); fire(t, 'mousedown', x, y, 1);
      fire(t, 'pointerup', x, y, 0); fire(t, 'mouseup', x, y, 0);
      fire(t, 'click', x, y, 0);
      return 'ok';
    },
    wheel: function (dx, dy, x, y) {
      var t = find(x, y);
      var ev = make('wheel', x, y, 0);
      if (ev) {
        try {
          Object.defineProperty(ev, 'deltaX', { value: dx });
          Object.defineProperty(ev, 'deltaY', { value: dy });
        } catch (e) { /* ignore */ }
        try { t.dispatchEvent(ev); } catch (e) { /* ignore */ }
      }
      return 'ok';
    },
    down: function (x, y) {
      el = find(x, y);
      fire(el, 'pointerdown', x, y, 1); fire(el, 'mousedown', x, y, 1);
      return 'ok';
    },
    move: function (x, y) {
      var t = el || find(x, y);
      fire(t, 'pointermove', x, y, 1); fire(t, 'mousemove', x, y, 1);
      return 'ok';
    },
    up: function (x, y) {
      var t = el || find(x, y);
      fire(t, 'pointerup', x, y, 0); fire(t, 'mouseup', x, y, 0);
      el = null;
      return 'ok';
    },
    size: function () { return { w: window.innerWidth, h: window.innerHeight }; }
  };
  return 'ok';
})()
"""


def _js_home(mapping: Dict[str, Any]) -> str:
    """回城：和 exe 一样调用游戏原生地图传送回主城（默认 1,1）。"""
    return r"""
(function () {
  try {
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var mc = b.map || {};
    var world = window[mc.holder || 'VKXX'];
    if (!world) return 'ERR 游戏还没进地图';
    var api = mc.teleport || 'LUSS';
    if (typeof world[api] !== 'function') return 'ERR 游戏没有传送入口（' + api + '）';
    var rn = b.runtimeNames || {};
    var leave = rn.MEMK || 'MEMK';
    try { if (typeof world[leave] === 'function') world[leave](); } catch (e) { /* 没有就算了 */ }
    window.__zzHome = { done: false, at: Date.now(), map: 1 };
    world[api](1, 1, function () { window.__zzHome.done = true; });
    return 'ok 1,1';
  } catch (e) { return 'ERR ' + ((e && e.message) || e); }
})()
""" % _js(mapping)


def _js_home_camp(mapping: Dict[str, Any]) -> str:
    """旧版回城：传送到本图营地坐标（读取 TCLA/CLAT 或新版本名）。"""
    return r"""
(function () {
  try {
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var rev = b.revive || {};
    var ct = rev.campTeleport || {};
    var names = ct.campCoords || ['TCLA', 'CLAT'];
    var world = window[(b.map || {}).holder || 'VKXX'];
    var core = world && world[(b.map || {}).core || 'ZRRU'];
    if (!world || !core) return 'ERR 游戏还没进地图';
    var spot = null;
    for (var i = 0; i < names.length; i += 1) {
      try {
        var fn = core[names[i]];
        if (typeof fn === 'function') {
          var p = fn.call(core);
          if (p && isFinite(p.x) && isFinite(p.y)) { spot = p; break; }
        }
      } catch (e) { /* 换下一个 */ }
    }
    if (!spot) return 'ERR 读不到营地坐标';
    var rn = b.runtimeNames || {};
    var leave = rn.MEMK || 'MEMK';
    try { if (typeof world[leave] === 'function') world[leave](); } catch (e) { /* 没有就算了 */ }
    var api = ct.api || rn.ZAVH || 'ZAVH';
    if (typeof world[api] !== 'function') return 'ERR 游戏没有传送入口（' + api + '）';
    window.__zzHome = { done: false, at: Date.now() };
    world[api](spot.x, spot.y, true, function () { window.__zzHome.done = true; });
    return 'ok ' + Math.round(spot.x) + ',' + Math.round(spot.y);
  } catch (e) { return 'ERR ' + ((e && e.message) || e); }
})()
""" % _js(mapping)


def _js_home_state(mapping: Dict[str, Any]) -> str:
    return r"""
(function () {
  try {
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var mc = b.map || {};
    var world = window[mc.holder || 'VKXX'];
    var st = world && world[mc.state || 'AGDA'];
    return JSON.stringify({
      done: !!(window.__zzHome && window.__zzHome.done),
      loading: !!(st && st[mc.loading || 'MAOP']),
      map: String(st ? st[mc.mapId || 'POMD'] : '')
    });
  } catch (e) { return '{}'; }
})()
""" % _js(mapping)


def _js_enter_map(mapping: Dict[str, Any], map_id: int, teleport_id: int) -> str:
    """传送：走游戏原生传送接口（VKXX.LUSS(地图, 传送点, 回调)），能落到指定传送点。"""
    return r"""
(function () {
  try {
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var mc = b.map || {};
    var world = window[mc.holder || 'VKXX'];
    if (!world) return 'ERR 游戏还没进地图';
    var api = world[mc.teleport || 'LUSS'];
    if (typeof api !== 'function') return 'ERR 游戏没有传送入口';
    window.__zzTp = { done: false, at: Date.now(), map: %d, point: %d };
    api.call(world, %d, %d, function () { window.__zzTp.done = true; });
    return 'ok';
  } catch (e) { return 'ERR ' + ((e && e.message) || e); }
})()
""" % (_js(mapping), int(map_id), int(teleport_id), int(map_id), int(teleport_id))


def _js_teleport_panel(name_prefix: str) -> str:
    """面板点击式传送：点左边地区页签（按名字）。"""
    return r"""
(function () {
  try {
    var cc = window.cc;
    var scene = cc.director.getScene();
    var root = null;
    (function walk(n, d) {
      if (!n || root || d > 30) return;
      if (String(n.name || '') === 'TeleportSelectView') { root = n; return; }
      (n.children || []).forEach(function (k) { walk(k, d + 1); });
    })(scene, 0);
    if (!root) return 'ERR 请先打开游戏里的传送面板';
    var want = %s;
    var labels = function (node) {
      var out = [];
      (function l(x) {
        (x._components || []).forEach(function (c) {
          var cls = ''; try { cls = cc.js.getClassName(c) || ''; } catch (e) { cls = ''; }
          if (cls === 'cc.Label' && x.activeInHierarchy) out.push(String(c.string || ''));
        });
        (x.children || []).forEach(l);
      })(node);
      return out.join('|');
    };
    var hit = null;
    (function walk2(n) {
      if (hit) return;
      var nm = String(n.name || '');
      if (nm.indexOf('TeleportTypePageItemView') === 0 && labels(n).indexOf(want) >= 0) hit = n;
      (n.children || []).forEach(walk2);
    })(root);
    if (!hit) return 'ERR 面板里没找到「' + want + '」';
    var btn = null; try { btn = hit.getComponent(cc.Button); } catch (e) { btn = null; }
    if (btn && btn.clickEvents && btn.clickEvents.length) {
      var ev = btn.clickEvents[0];
      var target = ev.target || hit;
      var comp = null;
      try { comp = ev.component ? target.getComponent(ev.component) : null; } catch (e) { comp = null; }
      if (!comp) comp = target;
      var fn = comp && ev.handler ? comp[ev.handler] : null;
      if (typeof fn === 'function') { fn.call(comp, ev.customEventData || null); return 'ok'; }
    }
    return 'ERR 地区页签点不动';
  } catch (e) { return 'ERR ' + ((e && e.message) || e); }
})()
""" % _js(name_prefix)


def _js_teleport_panel_item(name_part: str) -> str:
    """点右边地图条目（按名字）。"""
    return r"""
(function () {
  try {
    var cc = window.cc;
    var scene = cc.director.getScene();
    var root = null;
    (function walk(n, d) {
      if (!n || root || d > 30) return;
      if (String(n.name || '') === 'TeleportSelectView') { root = n; return; }
      (n.children || []).forEach(function (k) { walk(k, d + 1); });
    })(scene, 0);
    if (!root) return 'ERR 传送面板不见了';
    var want = %s;
    var labels = function (node) {
      var out = [];
      (function l(x) {
        (x._components || []).forEach(function (c) {
          var cls = ''; try { cls = cc.js.getClassName(c) || ''; } catch (e) { cls = ''; }
          if (cls === 'cc.Label' && x.activeInHierarchy) out.push(String(c.string || ''));
        });
        (x.children || []).forEach(l);
      })(node);
      return out.join('|');
    };
    var hit = null;
    (function walk2(n) {
      if (hit) return;
      if (String(n.name || '') === 'TeleportSelectItemView' && labels(n).indexOf(want) >= 0) hit = n;
      (n.children || []).forEach(walk2);
    })(root);
    if (!hit) return 'ERR 没找到地图「' + want + '」';
    var btn = null; try { btn = hit.getComponent(cc.Button); } catch (e) { btn = null; }
    if (btn && btn.clickEvents && btn.clickEvents.length) {
      var ev = btn.clickEvents[0];
      var target = ev.target || hit;
      var comp = null;
      try { comp = ev.component ? target.getComponent(ev.component) : null; } catch (e) { comp = null; }
      if (!comp) comp = target;
      var fn = comp && ev.handler ? comp[ev.handler] : null;
      if (typeof fn === 'function') { fn.call(comp, ev.customEventData || null); return 'ok'; }
    }
    return 'ERR 条目点不动';
  } catch (e) { return 'ERR ' + ((e && e.message) || e); }
})()
""" % _js(name_part)


def _js_collect_watch(mapping: Dict[str, Any]) -> str:
    """在采集事件分发器上挂一个只读监听，记录游戏自己采到的掉落。

    和 game_storage_sync 一样：采集指令不寻路、不瞬移，只等游戏自己采集；
    这里额外把事件缓存下来，方便“移动 → 采集”这种脚本把移动途中采到的算进来。
    """
    return r"""
(function () {
  try {
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var mc = b.map || {};
    var ct = b.collect || {};
    var world = window[mc.holder || 'VKXX'];
    var core = world && world[mc.core || 'ZRRU'];
    if (!core) return 'ERR 游戏还没进地图';
    var q = core[ct.queue || 'YHST'];
    var holder = q && typeof q === 'function' ? q.call(core) : null;
    var bus = holder && holder[ct.dispatch || 'KCQB'];
    var entry = ct.entry || 'PZQH';
    if (!bus || typeof bus[entry] !== 'function') return 'ERR 采集事件还没就绪';
    var WATCH_VERSION = 3;
    if (bus.__zzCollectHooked === true && bus.__zzCollectWatchVersion === WATCH_VERSION) return 'ok';

    var gen = ct.serviceGen || 'DYCU';
    var services = null;
    try {
      var pairs = [...System.entries()];
      for (var i = 0; i < pairs.length; i += 1) {
        var ex = pairs[i][1];
        var bag = ex && ex[gen];
        if (bag && bag[mc.holder || 'GCOA'] === world) { services = bag; break; }
      }
    } catch (e) { services = null; }
    var itemModule = services && services[ct.itemModule || 'AHWN'];
    var parse = itemModule && itemModule[ct.dropParse || 'TEHJ'];
    var attrKey = ct.attribute || 'TKWM';
    var dropKey = ct.drops || 'SZSN';
    var nameKey = ct.itemName || 'FKAZ';
    var countKey = ct.itemCount || 'SSYS';

    var log = window.__zzCollectLog = window.__zzCollectLog || [];
    if (typeof window.__zzCollectConsumed !== 'number') window.__zzCollectConsumed = 0;
    function text(v) { return v == null ? '' : String(v); }
    function readDrops(unit) {
      var out = [];
      try {
        var attr = unit && unit[attrKey];
        var base = attr && attr[dropKey];
        if (!base || typeof base.length !== 'number') return out;
        for (var i = 0; i < base.length; i += 1) {
          var raw = base[i], item = raw;
          try { if (parse) item = parse(raw); } catch (e) { item = raw; }
          var name = '';
          try { if (item && typeof item[nameKey] === 'function') name = text(item[nameKey]()); } catch (e) {}
          if (!name) continue;
          var count = 0;
          try { if (item && typeof item[countKey] === 'function') count = Number(item[countKey]()) || 0; } catch (e) {}
          out.push({ name: name, count: count });
        }
      } catch (e) {}
      return out;
    }
    function mergeDrops(oldDrops, newDrops) {
      var out = [], seen = {};
      (oldDrops || []).concat(newDrops || []).forEach(function (drop) {
        if (!drop || !drop.name) return;
        var key = drop.name;
        if (seen[key] !== undefined) {
          if ((Number(drop.count) || 0) > 0) out[seen[key]].count = Number(drop.count) || 0;
          return;
        }
        seen[key] = out.length;
        out.push({ name: String(drop.name), count: Number(drop.count) || 0 });
      });
      return out;
    }
    function record(kind, unit, hero, extraDrops) {
      if (!unit) return;
      var id = 0, type = 0, x = 0, y = 0;
      try { id = Number(unit[ct.entityId || 'CXKW']) || 0; } catch (e) {}
      try { var attr = unit[attrKey]; type = Number(attr && attr[ct.collectType || 'GKIJ']) || 0; } catch (e) {}
      try { x = Math.round(Number(unit[mc.unit && mc.unit.x ? mc.unit.x : 'MKCS']) || 0); } catch (e) {}
      try { y = Math.round(Number(unit[mc.unit && mc.unit.y ? mc.unit.y : 'FYYQ']) || 0); } catch (e) {}
      var drops = mergeDrops(readDrops(unit), extraDrops || []);
      var now = Date.now();
      for (var i = log.length - 1; i >= 0 && i >= log.length - 8; i -= 1) {
        var old = log[i];
        if (old && old.id === id && old.x === x && old.y === y && now - old.t < 8000) {
          old.t = now;
          old.kind = kind;
          old.type = type || old.type;
          old.hero = old.hero || !!hero;
          old.drops = mergeDrops(old.drops, drops);
          return;
        }
      }
      log.push({ t: now, kind: kind, id: id, type: type, x: x, y: y, hero: !!hero, drops: drops });
      if (log.length > 80) log.shift();
    }
    function readExtraDrops(unit, count) {
      var out = [];
      try {
        if (count == null || !isFinite(Number(count))) return out;
        var map = world[mc.scene || 'STDU'];
        var cache = map && map[ct.rewardCache || 'ICXC'];
        var fn = cache && cache[ct.extraDrops || 'GUNK'];
        if (typeof fn !== 'function') return out;
        var type = 0;
        try { type = unit[ct.unitType || 'QNMZ']; } catch (e) {}
        var extra = fn.call(cache, unit, type, Number(count));
        if (!extra || typeof extra.length !== 'number') return out;
        for (var i = 0; i < extra.length; i += 1) {
          var raw = extra[i];
          try { if (raw && raw[ct.extraItem || 'GMMR'] != null) raw = raw[ct.extraItem || 'GMMR']; } catch (e) {}
          var item = raw;
          try { if (parse) item = parse(raw); } catch (e) { item = raw; }
          var name = '';
          try { if (item && typeof item[nameKey] === 'function') name = text(item[nameKey]()); } catch (e) {}
          if (!name) continue;
          var n = 0;
          try { if (item && typeof item[countKey] === 'function') n = Number(item[countKey]()) || 0; } catch (e) {}
          out.push({ name: name, count: n });
        }
      } catch (e) {}
      return out;
    }
    function recordAction() {
      var now = Date.now();
      var last = log.length ? log[log.length - 1] : null;
      if (last && last.kind === 'battle' && now - last.t < 1000) {
        last.t = now;
        return;
      }
      log.push({ t: now, kind: 'battle', id: 0, type: 0, x: 0, y: 0, hero: true, drops: [] });
      if (log.length > 80) log.shift();
    }
    function wrapBus(name, handler) {
      var current = bus[name];
      var original = current && current.__zzCollectOriginal ? current.__zzCollectOriginal : current;
      if (typeof original !== 'function') return;
      var wrapper = function () {
        try { handler(arguments); } catch (e) {}
        return original.apply(this, arguments);
      };
      wrapper.__zzCollectOriginal = original;
      try {
        Object.defineProperty(bus, name, {
          configurable: true, writable: true, value: wrapper, enumerable: false
        });
      } catch (e) {
        try { bus[name] = wrapper; } catch (e2) {}
      }
    }

    var actors = window.__zzCollectActors = window.__zzCollectActors || {};
    wrapBus(entry, function (args) {
      var event = args[0] || {};
      var payload = event[ct.eventContent || 'AWDY'] || {};
      var unit = payload[ct.eventTarget || 'YALQ'];
      var collector = payload[ct.eventCollector || 'WTEB'];
      var isCollect = false;
      try {
        isCollect = unit && typeof unit[ct.isCollect || 'FFCO'] === 'function'
          ? !!unit[ct.isCollect || 'FFCO']() : false;
      } catch (e) {}
      if (!isCollect) return;
      var hero = false;
      try {
        hero = collector && typeof collector[ct.isHero || 'GYQR'] === 'function'
          ? !!collector[ct.isHero || 'GYQR']() : false;
      } catch (e) {}
      var id = '';
      try { id = String(unit[ct.entityId || 'CXKW'] || ''); } catch (e) {}
      if (hero && id) actors[id] = Date.now();
      record('start', unit, hero);
    });

    wrapBus(ct.done || 'IPDY', function (args) {
      var event = args[0] || {};
      var unit = null;
      try {
        var map = world[mc.scene || 'STDU'];
        var table = map && map[ct.unitTable || 'LTDS'];
        var row = table && table.call(map, event[ct.eventUnitId || 'MCTA']);
        unit = row && row[ct.unitEntity || 'BSSG'];
      } catch (e) {}
      if (!unit) return;
      var isCollect = false;
      try {
        isCollect = typeof unit[ct.isCollect || 'FFCO'] === 'function'
          ? !!unit[ct.isCollect || 'FFCO']() : false;
      } catch (e) {}
      if (!isCollect) return;
      var id = '';
      try { id = String(unit[ct.entityId || 'CXKW'] || ''); } catch (e) {}
      var hero = !!(id && actors[id] && Date.now() - actors[id] < 30000);
      if (id) delete actors[id];
      record('done', unit, hero, readExtraDrops(unit, event[ct.completionCount || 'OXCG']));
    });
    wrapBus(ct.battle || 'PYRD', function (args) {
      var event = args[0] || {};
      var payload = event[ct.eventContent || 'AWDY'] || {};
      var actor = payload[ct.battleActor || 'BSSG'];
      var owner = payload[ct.battleOwner || 'YPTT'];
      var target = payload[ct.battleTarget || 'EPUO'];
      function hero(unit) {
        try {
          return unit && typeof unit[ct.isHero || 'GYQR'] === 'function' && !!unit[ct.isHero || 'GYQR']();
        } catch (e) { return false; }
      }
      var monster = false;
      try {
        monster = target && typeof target[ct.isMonster || 'FYSR'] === 'function'
          ? !!target[ct.isMonster || 'FYSR']() : false;
      } catch (e) {}
      if (monster && (hero(actor) || hero(owner))) recordAction();
    });

    bus.__zzCollectHooked = true;
    bus.__zzCollectWatchVersion = WATCH_VERSION;
    return 'ok';
  } catch (e) { return 'ERR ' + ((e && e.message) || e); }
})()
""" % _js(mapping)


def _boss_words(mapping: Dict[str, Any]) -> List[str]:
    build = (mapping.get("builds") or {}).get(mapping.get("current") or "", {})
    words = build.get("bossKeywords")
    if not isinstance(words, list):
        words = []
    words = [str(word) for word in words if str(word).strip()]
    if not words:
        words = ["BOSS", "Boss", "boss", "首领", "魔王", "君主", "领主", "大魔王"]
    return words


def _js_collect_target(
    mapping: Dict[str, Any],
    words: List[str],
    skip: List[List[float]],
    activity: bool = False,
    daily_words: Optional[List[str]] = None,
) -> str:
    """找出当前地图上「可见、可采集、附近没有 BOSS」的最近采集物（用节点 local position）。"""
    if daily_words is None:
        daily_words = list(DAILY_DROP_WORDS)
    return r"""
(function(){
  try{
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var mc = b.map || {};
    var ct = b.collect || {};
    var holder = window[mc.holder || 'LNRV'];
    var scene = window.cc && window.cc.director && window.cc.director.getScene();
    if(!holder || !scene) return JSON.stringify({error:'no game'});
    var view = holder[mc.scene || 'WCPY'];
    var pCtrl = mc.playerCtrl || 'ZSQK';
    var pPos = mc.playerPos || 'QFJJ';
    var player = view && view[pCtrl] && typeof view[pCtrl][pPos] === 'function' ? view[pCtrl][pPos]() : null;
    var unitTag = (mc.unit && mc.unit.tag) || 'ZWSH';
    var unitPoint = (mc.unit && mc.unit.point) || 'VIXF';
    var unitId = (mc.unit && mc.unit.id) || 'GPVD';
    var unitPosFn = mc.unitPosMethod || 'QFJJ';
    var actorList = ct.actorList || 'UDUU';
    var tiledMapKey = (b.chest && b.chest.tiledMap) || 'BIAY';
    var core = holder[mc.core || 'CYBM'];
    var mgr = core && typeof core[mc.manager || 'IVCD'] === 'function' ? core[mc.manager || 'IVCD']() : null;
    var units = mgr && typeof mgr[mc.container || 'NNOO'] === 'function' ? mgr[mc.container || 'NNOO']() : null;
    if(!player || !units) return JSON.stringify({error:'no units'});
    var layer = null;
    (function w(n){ if(n.name === 'unitLayer') layer = n; var ks = n.children || []; for(var i=0;i<ks.length;i++) w(ks[i]); })(scene);
    if(!layer) return JSON.stringify({error:'no layer'});
    var nodes = [];
    var ks = layer.children || [];
    for(var i=0;i<ks.length;i++){
      var n = ks[i];
      if(n && n.activeInHierarchy && /^(MaterialUnit|StaticUnit)/.test(String(n.name || ''))) nodes.push(n);
    }
    var words = %s;
    var skip = %s;
    var bossWords = %s;    var activityOnly = %s;
    var dailyWords = %s;
    var gen = ct.serviceGen || 'DYCU';
    var services = null;
    try {
      var pairs = [...System.entries()];
      for (var i = 0; i < pairs.length; i += 1) {
        var ex = pairs[i][1];
        var bag = ex && ex[gen];
        if (bag && bag[mc.holder || 'GCOA'] === holder) { services = bag; break; }
      }
    } catch (e) { services = null; }
    var itemModule = services && services[ct.itemModule || 'AHWN'];
    var parse = itemModule && itemModule[ct.dropParse || 'TEHJ'];
    var attrKey = ct.attribute || 'TKWM';
    var dropKey = ct.drops || 'SZSN';
    var nameKey = ct.itemName || 'FKAZ';
    function dropNames(u) {
      var out = [];
      try {
        var attr = u[attrKey];
        var base = attr && attr[dropKey];
        if (!base || typeof base.length !== 'number') return out;
        for (var i = 0; i < base.length; i += 1) {
          var raw = base[i], item = raw;
          try { if (parse) item = parse(raw); } catch (e) { item = raw; }
          var nm = '';
          try { if (item && typeof item[nameKey] === 'function') nm = String(item[nameKey]()); } catch (e) {}
          if (nm) out.push(nm);
        }
      } catch (e) {}
      return out;
    }
    function skipped(x, y){
      for(var i=0;i<skip.length;i++){ if(Math.abs(skip[i][0]-x) < 3 && Math.abs(skip[i][1]-y) < 3) return true; }
      var done = window.__zzCollectDone || [];
      for(var j=0;j<done.length;j++){ if(Math.abs(done[j][0]-x) < 3 && Math.abs(done[j][1]-y) < 3) return true; }
      return false;
    }
    var all = [];
    units[mc.each || 'FPHD'](function(i, u){ if(u) all.push(u); return false; });
    function bossNear(x, y){
      for(var i=0;i<all.length;i++){
        var u = all[i];
        if(!u) continue;
        if(String(u[unitTag] || '') !== 'Monster') continue;
        var name = String((u[unitPoint] && u[unitPoint].name) || '');
        var hit = false;
        for(var j=0;j<bossWords.length;j++){ if(name.indexOf(bossWords[j]) >= 0){ hit = true; break; } }
        if(!hit) continue;
        var q = null; try{ q = typeof u[unitPosFn] === 'function' ? u[unitPosFn]() : null; }catch(e){ q = null; }
        if(!q || !isFinite(q.x) || !isFinite(q.y)) q = { x: Number(u.ADUX), y: Number(u.WUZI) };
        if(!q || !isFinite(q.x) || !isFinite(q.y)) continue;
        if(Math.hypot(q.x - x, q.y - y) <= %d) return true;
      }
      return false;
    }
    var best = null;
    var bossSkip = 0;
    units[mc.each || 'FPHD'](function(i, u){
      if(!u) return false;
      var isC = false; try{ isC = typeof u[ct.isCollect || 'RSUX'] === 'function' && !!u[ct.isCollect || 'RSUX'](); }catch(e){}
      if(!isC) return false;
      var isH = false; try{ isH = typeof u[ct.isHero || 'JOJN'] === 'function' && !!u[ct.isHero || 'JOJN'](); }catch(e){}
      if(isH) return false;
      var q = null; try{ q = typeof u[unitPosFn] === 'function' ? u[unitPosFn]() : null; }catch(e){ q = null; }
      if(!q || !isFinite(q.x) || !isFinite(q.y)) q = { x: Number(u.ADUX), y: Number(u.WUZI) };
      if(!q || !isFinite(q.x) || !isFinite(q.y)) return false;
      if(skipped(q.x, q.y)) return false;
      var name = String((u[unitPoint] && u[unitPoint].name) || '');
      var dropList = dropNames(u);
      var names = [name].concat(dropList);
      if(activityOnly){
        // 采集(活动)：只看“掉落物品名”里有没有非日常资源，避免把地图点名字算进去。
        var hasActivity = false;
        for(var z=0;z<dropList.length;z++){
          var isDaily = false;
          for(var d=0;d<dailyWords.length;d++){
            if(String(dropList[z]).indexOf(dailyWords[d]) >= 0){ isDaily = true; break; }
          }
          if(!isDaily){ hasActivity = true; break; }
        }
        if(!hasActivity) return false;
      } else if(words.indexOf('*') < 0){
        var ok = false;
        for(var w=0;w<words.length;w++){
          for(var z2=0;z2<names.length;z2++){ if(String(names[z2]).indexOf(words[w]) >= 0){ ok = true; break; } }
          if(ok) break;
        }
        if(!ok) return false;
      }
      var node = null;
      for(var j=0;j<nodes.length;j++){
        var p = nodes[j].position;
        if(Math.abs(p.x - q.x) < 2 && Math.abs(p.y - q.y) < 2){ node = nodes[j]; break; }
      }
      // 服务端下发为“可采集”的单位就直接用它的坐标；有些活动物品没有可见节点。
      if(bossNear(q.x, q.y)){ bossSkip += 1; return false; }
      var d = Math.hypot(q.x - player.x, q.y - player.y);
      if(!best || d < best.d) best = { x:q.x, y:q.y, d:d, name:name, pid:(u[unitPoint] && u[unitPoint].pointID) || '', node:node?String(node.name || ''):'', hasNode:!!node, eid:Number(u[unitId]) || 0 };
      return false;
    });
    // 活动物通常对应静态点位表里的一条“XX初始点位”记录，用坐标反查活动名（如“希腊神殿”）。
    var group = '';
    if(best && activityOnly){
      try{
        var mapView = view && view[mc.mapView || 'KBCW'];
        var B = mapView && mapView[tiledMapKey];
        var arr = B && B[actorList] && B[actorList].objects;
        if(arr){
          for(var gi=0; gi<arr.length; gi++){
            var po = arr[gi];
            if(!po) continue;
            if(String(po.pointID || '').indexOf('server') !== 0) continue;
            var pn = String(po.name || '');
            if(pn.indexOf('初始点位') < 0) continue;
            if(Math.abs(Number(po.x) - best.x) < 5 && Math.abs(Number(po.y) - best.y) < 5){
              group = pn.split('初始点位')[0];
              break;
            }
          }
        }
      }catch(e){ group = ''; }
    }
    return JSON.stringify({ player:{x:player.x,y:player.y}, best:best, group:group, bossSkip:bossSkip, nodes:nodes.length });
  }catch(e){ return JSON.stringify({error:String((e && e.stack) || e)}); }
})()
""" % (
        _js(mapping),
        json.dumps(words, ensure_ascii=False),
        json.dumps(skip),
        json.dumps(_boss_words(mapping), ensure_ascii=False),
        "true" if activity else "false",
        json.dumps(list(daily_words), ensure_ascii=False),
        COLLECT_BOSS_RADIUS,
    )


def _js_collect_alive(x: float, y: float) -> str:
    return r"""
(function(){
  try{
    var scene = window.cc && window.cc.director && window.cc.director.getScene();
    if(!scene) return 1;
    var layer = null;
    (function w(n){ if(n.name === 'unitLayer') layer = n; var ks = n.children || []; for(var i=0;i<ks.length;i++) w(ks[i]); })(scene);
    if(!layer) return 1;
    var ks = layer.children || [];
    for(var i=0;i<ks.length;i++){
      var n = ks[i];
      if(!n || !n.activeInHierarchy) continue;
      if(!/^(MaterialUnit|StaticUnit)/.test(String(n.name || ''))) continue;
      var p = n.position;
      if(Math.abs(p.x - %s) < 3 && Math.abs(p.y - %s) < 3) return 1;
    }
    return 0;
  }catch(e){ return 1; }
})()
""" % (float(x), float(y))


def _js_activity_static(mapping: Dict[str, Any], section: int, group: str) -> str:
    """从地图静态点位表里取出当前活动/当前地图的全部初始点位。"""
    return r"""
(function(){
  try{
    var m = %s;
    var b = (m.builds || {})[m.current] || {};
    var mc = b.map || {};
    var ct = b.collect || {};
    var holder = window[mc.holder || 'LNRV'];
    var scene = holder && holder[mc.scene || 'WCPY'];
    var view = scene && scene[mc.mapView || 'KBCW'];
    var tiledMapKey = (b.chest && b.chest.tiledMap) || 'BIAY';
    var actorList = ct.actorList || 'UDUU';
    var pCtrl = mc.playerCtrl || 'ZSQK';
    var pPos = mc.playerPos || 'QFJJ';
    var B = view && view[tiledMapKey];
    var arr = B && B[actorList] && B[actorList].objects;
    if(!arr) return JSON.stringify({error:'no point table'});
    var section = %d;
    var group = %s;
    var player = null;
    try{ player = scene[pCtrl][pPos](); }catch(e){ player = null; }
    var out = [];
    for(var i=0;i<arr.length;i++){
      var o = arr[i];
      if(!o) continue;
      var pid = String(o.pointID || '');
      if(pid.indexOf('server') !== 0) continue;
      var name = String(o.name || '');
      if(name.indexOf('初始点位') < 0) continue;
      if(section > 0 && name.indexOf('地图' + section + '-') < 0) continue;
      if(group && name.indexOf(group) < 0) continue;
      var x = Number(o.x), y = Number(o.y);
      if(!isFinite(x) || !isFinite(y)) continue;
      var d = player ? Math.hypot(x - player.x, y - player.y) : 0;
      out.push({ x:x, y:y, name:name, pid:pid, area:Number(o.areaID) || 0, d:d });
    }
    out.sort(function(a,b){ return a.d - b.d; });
    return JSON.stringify({ group:group, section:section, points:out });
  }catch(e){ return JSON.stringify({error:String((e && e.stack) || e)}); }
})()
""" % (
        _js(mapping),
        int(section),
        json.dumps(str(group or ""), ensure_ascii=False),
    )


def _collect_matches(keyword: str, drops: Any) -> bool:
    """按背包掉落名判断是否采到目标。"""
    names = []
    if isinstance(drops, list):
        for drop in drops:
            if not isinstance(drop, dict):
                continue
            name = str(drop.get("name") or "").strip()
            if name:
                names.append(name)
    if not names:
        return False
    if keyword == "活动":
        return any(
            not any(word in name for word in DAILY_DROP_WORDS)
            for name in names
        )
    words = [str(word).lower() for word in COLLECT_KEYWORDS.get(keyword, (keyword,))]
    return any(any(word in name.lower() for word in words) for name in names)


class InstructionRunner:
    """单次执行的指令运行器（和参考工具一样：跑完就停，不做无限循环）。"""

    def __init__(
        self,
        bridge_provider: Callable[[], Any],
        log: Optional[Callable[[str], None]] = None,
        on_step: Optional[Callable[[int, int, str], None]] = None,
        on_finished: Optional[Callable[[bool, str], None]] = None,
        on_slot: Optional[Callable[[int], None]] = None,
    ) -> None:
        self._bridge_provider = bridge_provider
        self._log = log or (lambda _msg: None)
        self._on_step = on_step or (lambda _i, _n, _text: None)
        self._on_finished = on_finished or (lambda _ok, _msg: None)
        self._on_slot = on_slot or (lambda _no: None)
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._mapping: Dict[str, Any] = {}
        self.running = False
        self.last_ok = False
        self.last_message = ""
        self.title = ""
        self.record_coords = False
        self.recorded_coords: List[Dict[str, Any]] = []
        # 极速快乐统计：本轮成功采到的木材数量（UI 读取）
        self.fast_wood = 0
        # 极速快乐·刷肉：按掉落名「肉块」累计（UI 读取）
        self.fast_meat = 0
        self._meat_seen_t = 0
        # 默认按“当前位置最近的活动物”采集；全地图静态点排查需显式开启
        self.full_map_collect = False

    # ------------------------------------------------------------ 对外

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    def start(
        self,
        title: str,
        content: str,
        mapping: Optional[Dict[str, Any]] = None,
        build: Optional[str] = None,
        slots: Optional[Dict[int, str]] = None,
        start_slot: int = 1,
        silent_slot: bool = False,
    ) -> None:
        if self.running:
            raise RuntimeError("上一条指令还在跑，先点「停止」")

        raw_slots: Dict[int, str] = {}
        if slots:
            for key, value in slots.items():
                try:
                    no = int(key)
                except (TypeError, ValueError):
                    continue
                if 1 <= no <= SLOT_COUNT:
                    raw_slots[no] = str(value or "")
        if not raw_slots:
            raw_slots = {1: content}

        parsed: Dict[int, List[Dict[str, Any]]] = {}
        for no, text in raw_slots.items():
            try:
                steps = parse_script(text)
            except ScriptError as exc:
                raise ScriptError("槽位 %d：%s" % (no, exc)) from exc
            if steps:
                parsed[no] = steps
        if not parsed:
            raise ScriptError("所有槽位都是空的")
        if start_slot not in parsed:
            raise ScriptError("槽位 %d 是空的" % start_slot)

        resolved = with_current_build(mapping or {}, build)
        self._stop.clear()
        self.title = title
        self.recorded_coords = []
        self.running = True
        self._thread = threading.Thread(
            target=self._run,
            args=(title, parsed, resolved, int(start_slot), bool(silent_slot)),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            bridge = self._bridge_provider()
            bridge.eval_js("(window.__zzCmd && window.__zzCmd.up && window.__zzCmd.up(0,0));'ok'")
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------ 执行

    def _log_line(self, text: str) -> None:
        self._log(text)

    def _eval(self, js: str) -> Any:
        bridge = self._bridge_provider()
        if bridge is None:
            raise RuntimeError("还没连上游戏窗口")
        return bridge.eval_js(js)

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, float(seconds))
        while not self._stop.is_set():
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(0.1, left))
        raise _Stopped()

    def reset_meat_watch(self) -> None:
        """从当前时间开始统计肉块，之前拾取的不算。"""
        self._meat_seen_t = int(time.time() * 1000)

    def drain_meat_drops(self) -> int:
        """把新的「肉块」掉落加进 fast_meat，返回累计值。

        采集监听会把游戏自己拾取的掉落记进 window.__zzCollectLog（按掉落名），
        这里只读新增事件，避免重复累加。
        """
        try:
            raw = str(self._eval("JSON.stringify(window.__zzCollectLog||[])") or "[]")
            events = json.loads(raw)
        except Exception:  # noqa: BLE001
            return self.fast_meat
        if not isinstance(events, list):
            return self.fast_meat
        added = 0
        seen = int(self._meat_seen_t or 0)
        newest = seen
        for ev in events:
            if not isinstance(ev, dict):
                continue
            try:
                t = int(ev.get("t") or 0)
            except (TypeError, ValueError):
                t = 0
            if t <= seen:
                continue
            if t > newest:
                newest = t
            for drop in ev.get("drops") or []:
                if not isinstance(drop, dict):
                    continue
                name = str(drop.get("name") or "")
                if "肉" not in name:
                    continue
                try:
                    count = int(drop.get("count") or 1)
                except (TypeError, ValueError):
                    count = 1
                added += max(1, count)
        self._meat_seen_t = newest
        self.fast_meat += added
        return self.fast_meat

    def _run(
        self,
        title: str,
        slots_steps: Dict[int, List[Dict[str, Any]]],
        mapping: Dict[str, Any],
        start_slot: int,
        silent_slot: bool = False,
    ) -> None:
        ok = False
        message = "已完成"
        self._mapping = mapping
        slot = int(start_slot)
        steps = slots_steps.get(slot) or []
        jumps = 0
        try:
            self._log_line(
                "▶ 运行指令：%s（槽位 %d，%d 步）" % (title, slot, len(steps))
            )
            self._collect_watch_error = ""
            self._last_teleport_section = 0
            self._activity_group = ""
            self._eval(JS_INSTALL)
            try:
                watch = str(self._eval(_js_collect_watch(mapping)) or "")
                self._collect_watch_ok = watch == "ok"
                # 本次脚本开始前的采集事件不算，移动途中新采的才算。
                self._eval(
                    "window.__zzCollectConsumed=Date.now();window.__zzCollectDone=[];window.__zzCoordReported=[];'ok'"
                )
            except Exception:  # noqa: BLE001
                self._collect_watch_ok = False

            if not silent_slot:
                self._on_slot(slot)
            index = 0
            while True:
                if self._stop.is_set():
                    raise _Stopped()
                if index >= len(steps):
                    break
                step = steps[index]
                index += 1
                name = step["name"]
                args = step["args"]
                self._on_step(index, len(steps), step["raw"])
                self._log_line(
                    "  [槽位%d %d/%d] %s" % (slot, index, len(steps), step["raw"])
                )
                self._ensure_collect_watch()
                try:
                    self._exec(name, args, mapping)
                except _JumpTo as jump:
                    jumps += 1
                    if jumps > 100000:
                        raise RuntimeError("跳转次数超过 100000 次，可能有死循环")
                    # 0 = 循环/重跑当前槽位；否则跳到指定槽位
                    target = int(jump.slot) or slot
                    target_steps = slots_steps.get(target) or []
                    if not target_steps:
                        raise RuntimeError("槽位 %d 是空的" % target)
                    slot = target
                    steps = target_steps
                    index = 0
                    if not silent_slot:
                        self._on_slot(slot)
                    self._log_line("    ↪ 跳转 → 槽位 %d（%d 步）" % (slot, len(steps)))
            ok = True
            message = "指令已跑完"
        except _Stopped:
            message = "已停止"
        except Exception as exc:  # noqa: BLE001
            message = str(exc) or exc.__class__.__name__
            self._log_line("✖ " + message)
        finally:
            try:
                self._eval("(window.__zzCmd && window.__zzCmd.up && window.__zzCmd.up(0,0));'ok'")
            except Exception:  # noqa: BLE001
                pass
            with self._lock:
                self.running = False
            self.last_ok = bool(ok)
            self.last_message = str(message or "")
            self._log_line(("✔ " if ok else "■ ") + message)
            self._on_finished(ok, message)

    # ------------------------------------------------------------ 指令

    def _exec(self, name: str, args: List[str], mapping: Dict[str, Any]) -> None:
        if name in ("等待", "延时", "wait"):
            if len(args) != 1:
                raise RuntimeError("等待指令需要一个秒数，例如「等待(2)」")
            seconds = self._number(args, 0, "等待秒数")
            if seconds < 0:
                raise RuntimeError("等待秒数必须是大于或等于 0 的数字")
            if getattr(self, "record_coords", False):
                pos = self._player_xy()
                if pos is not None:
                    self.recorded_coords.append(
                        {"x": pos[0], "y": pos[1], "keyword": "活动"}
                    )
            self._sleep(seconds)
            return
        if name in ("停止", "结束", "stop"):
            if args:
                raise RuntimeError("停止指令不接收参数，请使用「停止()」")
            raise _Stopped()
        if name in ("点击", "单击", "click"):
            if len(args) != 2:
                raise RuntimeError("点击指令需要 X、Y 百分比，例如「点击(39.00,16.00)」")
            self._click(self._number(args, 0, "X"), self._number(args, 1, "Y"))
            return
        if name in ("滚轮", "wheel"):
            self._wheel(args)
            return
        if name in ("移动", "move"):
            self._move(args)
            return
        if name in ("回城", "home"):
            if args:
                raise RuntimeError("回城指令不接收参数，请使用「回城()」")
            self._home(mapping)
            return
        if name in ("传送", "teleport"):
            if len(args) not in (2, 3):
                raise RuntimeError("传送指令需要章节和地图，可选大陆，例如「传送(1,2)」或「传送(1,2,0)」")
            self._teleport(args, mapping)
            return
        if name in ("跳转", "jump"):
            if len(args) != 1:
                raise RuntimeError("跳转指令需要一个槽位编号，例如「跳转(2)」")
            try:
                slot_no = int(round(float(str(args[0]).strip())))
            except (TypeError, ValueError) as exc:
                raise RuntimeError("跳转的槽位编号必须是数字") from exc
            if slot_no < 1 or slot_no > SLOT_COUNT:
                raise RuntimeError("跳转的槽位编号必须是 1-%d" % SLOT_COUNT)
            raise _JumpTo(slot_no)
        if name in ("循环", "重跑", "loop", "restart"):
            if args:
                raise RuntimeError("循环指令不接收参数，请使用「循环()」")
            raise _JumpTo(0)
        if name in ("跳一跳", "自动跳", "jumpjump"):
            if args:
                raise RuntimeError("跳一跳指令不接收参数，请使用「跳一跳()」")
            self._auto_jump()
            return
        if name in ("采集", "collect"):
            if len(args) != 1 or not str(args[0]).strip() or len(str(args[0])) > 40:
                raise RuntimeError("采集指令需要一个物品名称或「活动」，例如「采集(红矿石)」或「采集(活动)」")
            self._collect(args)
            return
        if name in ("开宝箱", "开箱", "chest"):
            count = 1
            if args:
                count = int(round(self._number(args, 0, "宝箱数量")))
            self._open_chests(count)
            return
        if name in ("瞬移", "闪现", "飞到", "tp"):
            if len(args) != 2:
                raise RuntimeError("瞬移指令需要 X、Y 坐标，例如「瞬移(-6321,-4043)」")
            x = self._number(args, 0, "X 坐标")
            y = self._number(args, 1, "Y 坐标")
            self._log_line("    瞬移到坐标 (%d,%d)…" % (int(x), int(y)))
            if self._teleport_to(x, y):
                self._log_line("    已到达 (%d,%d)" % (int(x), int(y)))
            else:
                self._log_line("    瞬移没到位（目标可能不可达）")
            return
        if name in ("清怪", "打怪", "击杀", "kill"):
            if len(args) not in (1, 2):
                raise RuntimeError("清怪指令需要怪物名，可选超时秒数，例如「清怪(树精长老)」")
            timeout = 40.0
            if len(args) == 2:
                timeout = self._number(args, 1, "超时秒数")
            self._kill_monster(str(args[0]).strip(), timeout)
            return
        if name in ("刷新地图", "重进地图", "换图", "reload", "refreshmap"):
            if args:
                raise RuntimeError("刷新地图指令不接收参数，请使用「刷新地图()」")
            self._reload_map()
            return
        if name in ("当前位置", "我在哪", "whereami", "pos"):
            pos = self._player_xy()
            if pos is None:
                self._log_line("    读不到当前位置")
            else:
                self._log_line("    当前位置：(%.0f,%.0f)" % (pos[0], pos[1]))
            return
        if name in ("取坐标", "坐标", "查坐标", "where"):
            self._report_collect_coords(args)
            return
        if name in ("采集坐标", "坐标采集", "采集坐标点", "collecthere"):
            if len(args) not in (2, 3):
                raise RuntimeError("采集坐标需要 X、Y 坐标，可选物品名，例如「采集坐标(-6321,-4043)」")
            x = self._number(args, 0, "X 坐标")
            y = self._number(args, 1, "Y 坐标")
            keyword = str(args[2]).strip() if len(args) >= 3 else "活动"
            self._collect_at(x, y, keyword)
            return
        if name in ("跳转", "jump"):
            self._jump(args)
            return
        raise RuntimeError("不认识的指令：%s" % name)

    # ---- 基础指令

    @staticmethod
    def _number(args: List[str], index: int, label: str) -> float:
        if index >= len(args) or str(args[index]).strip() == "":
            raise RuntimeError("%s 缺少参数" % label)
        try:
            value = float(str(args[index]).strip())
        except ValueError as exc:
            raise RuntimeError("%s 不是数字：%s" % (label, args[index])) from exc
        if not math.isfinite(value):
            raise RuntimeError("%s 不是有效数字：%s" % (label, args[index]))
        return value

    @staticmethod
    def _angle(value: Any) -> float:
        text = str(value).strip()
        if text in DIRECTION_ANGLES:
            return DIRECTION_ANGLES[text]
        if text.endswith("度"):
            text = text[:-1].strip()
        try:
            angle = float(text)
        except ValueError as exc:
            raise RuntimeError(
                "移动方向必须是八方向名称或角度数值，例如「右上」或「15.0」"
            ) from exc
        if not math.isfinite(angle):
            raise RuntimeError("移动方向的角度不是有效数字：%s" % value)
        return angle % 360.0

    @staticmethod
    def _percent(value: float, label: str) -> float:
        if not math.isfinite(value) or value < 0 or value > 100:
            raise RuntimeError("%s 必须是 0 到 100 之间的视口百分比" % label)
        return value

    def _viewport(self) -> Dict[str, float]:
        try:
            raw = self._eval("JSON.stringify({w: innerWidth, h: innerHeight})")
            data = json.loads(raw) if isinstance(raw, str) else (raw or {})
            w = float(data.get("w") or 0)
            h = float(data.get("h") or 0)
            if w > 0 and h > 0:
                return {"w": w, "h": h}
        except Exception:  # noqa: BLE001
            pass
        return {"w": 372.0, "h": 798.0}

    def _point(self, x: float, y: float, view: Optional[Dict[str, float]] = None) -> tuple:
        """指令里的坐标是视口百分比（0~100），和 game_storage_sync 一致。"""
        view = view or self._viewport()
        px = self._percent(float(x), "X") / 100.0 * view["w"]
        py = self._percent(float(y), "Y") / 100.0 * view["h"]
        return px, py

    def _click(self, x: float, y: float) -> None:
        """真鼠标点击：走 CDP Input（游戏只认可信事件，DOM 派发点不动按钮）。"""
        cx, cy = self._point(x, y)
        self._cdp_click(cx, cy)
        self._sleep(0.15)

    def _cdp(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        bridge = self._bridge_provider()
        if bridge is None:
            raise RuntimeError("还没连上游戏窗口")
        call = getattr(bridge, "_call", None)
        if call is None:
            raise RuntimeError("当前连接不支持 CDP 输入")
        return call(method, params)

    def _cdp_click(self, x: float, y: float) -> None:
        self._cdp("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y, "button": "none", "buttons": 0})
        self._cdp(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "buttons": 1, "clickCount": 1},
        )
        self._sleep(0.05)
        self._cdp(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "buttons": 0, "clickCount": 1},
        )

    def _cdp_wheel(self, dx: float, dy: float, x: float, y: float) -> None:
        self._cdp(
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel", "x": x, "y": y,
                "deltaX": dx, "deltaY": dy, "button": "none", "buttons": 0,
            },
        )

    def _wheel(self, args: List[str]) -> None:
        """滚轮(上|下|左|右, 视口百分比[, X%, Y%])，和 game_storage_sync 一致。"""
        if len(args) not in (2, 4):
            raise RuntimeError("滚轮指令格式为「滚轮(下,25.00)」或「滚轮(下,25.00,27.00,28.00)」")
        direction = str(args[0]).strip()
        if direction not in ("上", "下", "左", "右"):
            raise RuntimeError("滚轮方向必须是「上」、「下」、「左」或「右」")
        amount = self._number(args, 1, "滚轮总滚动量")
        if amount <= 0:
            raise RuntimeError("滚轮总滚动量必须是大于 0 的数字")
        view = self._viewport()
        if len(args) == 4:
            x, y = self._point(
                self._number(args, 2, "滚轮 X"), self._number(args, 3, "滚轮 Y"), view
            )
        else:
            x, y = view["w"] / 2.0, view["h"] / 2.0
        if direction in ("上", "下"):
            dx = 0.0
            dy = (-1.0 if direction == "上" else 1.0) * amount / 100.0 * view["h"]
        else:
            dx = (-1.0 if direction == "左" else 1.0) * amount / 100.0 * view["w"]
            dy = 0.0
        self._cdp_wheel(dx, dy, float(x), float(y))
        self._sleep(0.2)

    def _move(self, args: List[str]) -> None:
        """移动(方向或角度, 秒)：按住虚拟摇杆走指定方向，和 exe 一样走 CDP 原生输入。"""
        if len(args) != 2:
            raise RuntimeError("移动指令需要方向和持续秒数，例如「移动(右上,6.5)」")
        angle = self._angle(args[0])
        seconds = self._number(args, 1, "移动秒数")
        if seconds < 0.1:
            raise RuntimeError("移动拖动时间必须是大于或等于 0.1 秒的数字")
        rad = math.radians(angle)
        dx = math.sin(rad)
        dy = -math.cos(rad)
        cfg = load_automation_config()
        center = cfg.get("movement_center") or {"x": 50.0, "y": 78.0}
        radius_pct = float(cfg.get("movement_radius") or 8.0)
        view = self._viewport()
        cx = view["w"] * float(center.get("x") or 50.0) / 100.0
        cy = view["h"] * float(center.get("y") or 78.0) / 100.0
        radius = min(view["w"], view["h"]) * radius_pct / 100.0
        tx = cx + radius * dx
        ty = cy + radius * dy
        self._cdp(
            "Input.dispatchMouseEvent",
            {"type": "mouseMoved", "x": cx, "y": cy, "button": "none", "buttons": 0},
        )
        self._cdp(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": cx, "y": cy, "button": "left", "buttons": 1, "clickCount": 1},
        )
        self._sleep(0.05)
        try:
            end = time.monotonic() + max(0.1, seconds)
            while time.monotonic() < end:
                if self._stop.is_set():
                    raise _Stopped()
                self._cdp(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseMoved", "x": tx, "y": ty, "button": "left", "buttons": 1},
                )
                time.sleep(0.08)
        finally:
            try:
                self._cdp(
                    "Input.dispatchMouseEvent",
                    {"type": "mouseReleased", "x": tx, "y": ty, "button": "left", "buttons": 0, "clickCount": 1},
                )
            except Exception:  # noqa: BLE001
                pass
        self._sleep(0.2)

    def _auto_jump(self) -> None:
        """秘境探宝（BuildPlank）：自动选力度并连续跳。"""
        started = self._eval(
            "(function(){try{var a=window.__zzAssist;"
            "if(!a||!a.autoJumpStart)return JSON.stringify({ok:false,message:'运行时还没注入'});"
            "return JSON.stringify(a.autoJumpStart({}));}"
            "catch(e){return JSON.stringify({ok:false,message:String((e&&e.message)||e)})}})()"
        )
        try:
            result = json.loads(str(started))
        except (TypeError, ValueError):
            result = {"ok": False, "message": str(started)}
        if not result.get("ok"):
            raise RuntimeError("跳一跳启动失败：%s" % (result.get("message") or "未知原因"))
        self._log_line("    开始自动跳（秘境探宝）")
        last = ""
        while True:
            if self._stop.is_set():
                try:
                    self._eval("window.__zzAssist&&window.__zzAssist.autoJumpStop&&window.__zzAssist.autoJumpStop()")
                except Exception:  # noqa: BLE001
                    pass
                raise _Stopped()
            raw = self._eval(
                "(function(){try{var a=window.__zzAssist;"
                "return a&&a.autoJumpState?JSON.stringify(a.autoJumpState()):'{}';}"
                "catch(e){return '{}'}})()"
            )
            try:
                state_ = json.loads(str(raw))
            except (TypeError, ValueError):
                state_ = {}
            if state_.get("error"):
                raise RuntimeError("跳一跳失败：%s" % state_.get("error"))
            if not state_.get("running"):
                self._log_line("    自动跳结束：%s" % (state_.get("last") or "完成"))
                return
            line = str(state_.get("last") or "")
            if line and line != last:
                last = line
                self._log_line("    %s" % line)
            time.sleep(0.5)

    # ---- 地图指令

    def _home(self, mapping: Dict[str, Any]) -> None:
        before = self._home_state(mapping).get("map")
        result = self._eval(_js_home(mapping))
        if str(result).startswith("ERR"):
            self._log_line("    %s，改走营地传送" % str(result)[4:])
            result = self._eval(_js_home_camp(mapping))
            if str(result).startswith("ERR"):
                raise RuntimeError("回城失败：%s" % str(result)[4:])
        else:
            self._log_line("    回城 → 主城（%s）" % str(result)[3:])
        if self._wait_home(mapping, before, 8.0):
            return
        self._log_line("    主城传送没反应，改走营地传送")
        result = self._eval(_js_home_camp(mapping))
        if str(result).startswith("ERR"):
            raise RuntimeError("回城失败：%s" % str(result)[4:])
        self._wait_home(mapping, before, 4.0)

    def _home_state(self, mapping: Dict[str, Any]) -> Dict[str, Any]:
        try:
            return json.loads(str(self._eval(_js_home_state(mapping)) or "{}"))
        except ValueError:
            return {}

    def _wait_home(self, mapping: Dict[str, Any], before: Any, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.5, timeout)
        while time.monotonic() < deadline:
            if self._stop.is_set():
                raise _Stopped()
            state = self._home_state(mapping)
            if state.get("done") and not state.get("loading"):
                return True
            after = str(state.get("map") or "")
            if before and after and after != str(before) and not state.get("loading"):
                return True
            time.sleep(0.3)
        return False

    def _teleport(self, args: List[str], mapping: Dict[str, Any]) -> None:
        if len(args) < 2:
            raise RuntimeError("传送指令需要章节和地图，可选大陆，例如「传送(1,2)」或「传送(1,2,0)」")
        try:
            chapter = int(round(float(str(args[0]).strip())))
            section = int(round(float(str(args[1]).strip())))
        except ValueError as exc:
            raise RuntimeError("传送 的章节/地图必须是数字") from exc
        if chapter < 1 or section < 1:
            raise RuntimeError("传送的章节和地图必须是大于或等于 1 的整数")
        self._last_teleport_section = int(section)
        continent = 1
        if len(args) > 2 and str(args[2]).strip() != "":
            try:
                continent = int(round(float(str(args[2]).strip())))
            except ValueError as exc:
                raise RuntimeError("传送 的大陆必须是数字") from exc
            if continent < 0:
                raise RuntimeError("传送的大陆必须是大于或等于 0 的整数")
        cfg = load_automation_config()
        table = cfg.get("teleport_mappings") or {}
        exact = "%d.%d.%d" % (chapter, section, continent)
        candidates = [(exact, table[exact])] if exact in table else []
        if not candidates:
            # 省略/未收录的大陆：退回同一章/地图的传送点，按编号顺序试。
            candidates = [
                (k, v) for k, v in table.items()
                if k.startswith("%d.%d." % (chapter, section))
            ]
            candidates.sort(key=lambda kv: kv[0])
        if not candidates:
            raise RuntimeError("地图 %d-%d 还没收录传送点" % (chapter, section))
        key, spot = candidates[0]
        map_id = int(spot.get("map_id"))
        teleport_id = int(spot.get("teleport_id") or 0)
        self._log_line("    传送 → %s（地图 %d，传送点 %d）" % (spot.get("name") or "", map_id, teleport_id))
        state_js = (
            "(function(){try{var m=%s;var b=(m.builds||{})[m.current]||{};var mc=b.map||{};"
            "var w=window[mc.holder||'VKXX'];var st=w[mc.state||'AGDA']||{};"
            "return JSON.stringify({map:String(st[mc.mapId||'POMD']),loading:!!st[mc.loading||'MAOP'],"
            "done:!!(window.__zzTp&&window.__zzTp.done)})}catch(e){return '{}'}})()" % _js(mapping)
        )

        def _state() -> Dict[str, Any]:
            try:
                return json.loads(str(self._eval(state_js) or "{}"))
            except ValueError:
                return {}

        before = _state()
        before_map = str(before.get("map") or "")

        def _send(mid: int, tid: int) -> None:
            result = self._eval(_js_enter_map(mapping, mid, tid))
            if str(result).startswith("ERR"):
                raise RuntimeError("传送失败：%s" % str(result)[4:])

        # 表里同一章/地图可能有多个大陆的传送点；未解锁的点游戏会静默拒绝，
        # 所以按顺序一个个试，哪个能切图就用哪个（不再依赖解锁字段，字段会随版本变）。
        spots = [
            (int(v.get("map_id")), int(v.get("teleport_id") or 0), str(v.get("name") or ""))
            for _k, v in candidates
        ]
        same_map = bool(before_map) and any(str(mid) == before_map for mid, _tid, _n in spots)
        # 面板点击式传送（传送面板开着时优先用这个，不依赖会变的 map_id/point_id）
        try:
            chapter_no = int(float(str(args[0]).strip()))
            section_no = int(float(str(args[1]).strip()))
        except (TypeError, ValueError):
            chapter_no, section_no = 0, 0
        spot_name = str(candidates[0][1].get("name") or "")
        area_name, _, map_name = spot_name.partition("-")
        if area_name and map_name:
            ret = str(self._eval(_js_teleport_panel(area_name)) or "")
            if ret == "ok" or ret.startswith("ok"):
                self._log_line("    已点地区「%s」，等地图列表…" % area_name)
                self._sleep(0.8)
                ret2 = str(self._eval(_js_teleport_panel_item(map_name)) or "")
                if ret2.startswith("ok"):
                    self._log_line("    已点地图，等加载…")
                    deadline = time.monotonic() + (6.0 if same_map else 25.0)
                    since_click = time.monotonic()
                    while time.monotonic() < deadline:
                        if self._stop.is_set():
                            raise _Stopped()
                        time.sleep(0.5)
                        st = _state()
                        if not st.get("loading") and str(st.get("map")) != before_map:
                            self._log_line("    传送完成（地图 %s）" % st.get("map"))
                            self._sleep(0.8)
                            return
                        # 同图传送：地图 id 不会变，点完条目后等一会儿就按已重定位处理
                        if same_map and time.monotonic() - since_click >= 2.5:
                            self._log_line("    已点目标地图（同图重定位），继续")
                            self._sleep(0.8)
                            return
                    self._log_line("    面板点了，但地图没变，改走接口传送")
                else:
                    self._log_line("    %s" % ret2)
            else:
                self._log_line("    %s，改走接口传送" % ret)

        started = False
        for spot_i, (mid, tid, spot_name) in enumerate(spots):
            if self._stop.is_set():
                raise _Stopped()
            self._log_line("    传送 → %s（地图 %d，传送点 %d）" % (spot_name, mid, tid))
            for attempt in range(2):
                _send(mid, tid)
                start_deadline = time.monotonic() + 4.0
                while time.monotonic() < start_deadline:
                    if self._stop.is_set():
                        raise _Stopped()
                    time.sleep(0.3)
                    state = _state()
                    if state.get("loading") or state.get("done") or str(state.get("map")) != before_map:
                        started = True
                        break
                if started:
                    map_id, teleport_id = mid, tid
                    break
                if attempt == 0:
                    self._log_line("    这个点没反应，再发一次")
                    time.sleep(1.5)
            if started:
                break
            self._log_line("    这个传送点不可用（可能未解锁），换下一个")
            time.sleep(1.0)
        if not started:
            raise RuntimeError("传送失败：这一章所有传送点都没反应（可能都没解锁）")

        deadline = time.monotonic() + 35.0
        landed = False
        while time.monotonic() < deadline:
            if self._stop.is_set():
                raise _Stopped()
            time.sleep(0.5)
            state = _state()
            if not state.get("loading") and (str(state.get("map")) == str(map_id) or state.get("done")):
                landed = True
                break
        if not landed:
            raise RuntimeError("传送失败：地图加载超时（地图 %d）" % map_id)
        time.sleep(0.8)

    def _jump(self, args: List[str]) -> None:
        """跳转需要多脚本槽位；当前只做执行核心（单脚本），直接给出明确提示。"""
        raise RuntimeError("单脚本模式不支持「跳转」（需要多脚本槽位）")

    def _ensure_collect_watch(self) -> None:
        """确保当前地图的采集事件监听已挂上（切图后自动重挂）。

        每步都重发一遍太浪费（一步一次 eval，刷怪脚本一秒好几步），
        挂上之后用 _collect_watch_ok 记着；重进地图时再清掉重挂。
        """
        if getattr(self, "_collect_watch_ok", False):
            return
        try:
            result = str(self._eval(_js_collect_watch(self._mapping)) or "")
            if result == "ok":
                self._collect_watch_ok = True
            elif result.startswith("ERR") and result != getattr(self, "_collect_watch_error", ""):
                self._collect_watch_error = result
                self._log_line("    采集监听未就绪：%s" % result[4:])
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            if msg != getattr(self, "_collect_watch_error", ""):
                self._collect_watch_error = msg
                self._log_line("    采集监听未就绪：%s" % msg)

    def _mark_collect_done(self, x: float, y: float) -> None:
        """记住已经采过的点，后续采集步骤不再重复瞬移过去。"""
        try:
            self._eval(
                "(function(){try{var a=window.__zzCollectDone||(window.__zzCollectDone=[]);"
                "a.push([%s,%s]);if(a.length>200)a.shift();return a.length}catch(e){return -1}})()"
                % (float(x), float(y))
            )
        except Exception:  # noqa: BLE001
            pass

    def _collect_one(
        self,
        keyword: str,
        x: float,
        y: float,
        has_node: bool,
        eid: int,
        px: float,
        stand: float,
    ) -> bool:
        """采一个点：确认拿到 done 才返回 True；不明不白不往下走。"""

        def wait(seconds: float) -> tuple:
            since = int(time.time() * 1000)
            return self._wait_collect(
                keyword, since, seconds, x, y, check_alive=has_node, eid=eid
            )

        def try_exact() -> bool:
            if not self._teleport_to(x, y):
                return False
            done, started = wait(2.5)
            if done:
                return True
            if not started:
                return False
            # 已经开始采集，等它结算；结束后还没 done 就重点一次。
            done, _started = wait(COLLECT_WAIT)
            if done:
                return True
            if not self._teleport_to(x, y):
                return False
            done, started = wait(2.5)
            if done:
                return True
            if not started:
                return False
            done, _started = wait(COLLECT_WAIT)
            return done

        # 1) 直接瞬移到物品上
        if try_exact():
            return True
        # 2) 没开始采集：瞬移到旁边走一步，让采集 AI 进入范围
        side = 1.0 if px >= x else -1.0
        ax = x + side * stand
        ay = y
        if not self._teleport_to(ax, ay):
            return False
        self._sleep(0.3)
        angle = math.degrees(math.atan2(y - ay, x - ax))
        self._walk_angle(angle, 0.6)
        done, started = wait(2.5)
        if done:
            return True
        if not started:
            return False
        done, _started = wait(COLLECT_WAIT)
        if done:
            return True
        # 采集开始了但没结算，回到物品上再确认一次
        if not self._teleport_to(x, y):
            return False
        done, started = wait(2.5)
        if done:
            return True
        if not started:
            return False
        done, _started = wait(COLLECT_WAIT)
        return done

    def _mark_coord_reported(self, x: float, y: float) -> None:
        """记住取坐标已经报过的点，连续取坐标不会重复给同一个。"""
        try:
            self._eval(
                "(function(){try{var a=window.__zzCoordReported||(window.__zzCoordReported=[]);"
                "a.push([%s,%s]);if(a.length>300)a.shift();return a.length}catch(e){return -1}})()"
                % (float(x), float(y))
            )
        except Exception:  # noqa: BLE001
            pass

    def _report_collect_coords(self, args: List[str]) -> None:
        """列出当前地图可采集物的坐标，方便写成「瞬移(x,y)」。"""
        keyword = str(args[0]).strip() if args else "活动"
        full = len(args) >= 2 and str(args[1]).strip().lower() in ("全部", "all", "*")
        mapping = self._mapping or {}
        words = [str(word) for word in COLLECT_KEYWORDS.get(keyword, (keyword,))]
        if not words:
            words = [keyword]
        pos = self._player_xy()
        if pos is not None:
            self._log_line("    当前位置：(%.0f,%.0f)" % (pos[0], pos[1]))
        saved = ""
        try:
            saved = str(self._eval("JSON.stringify(window.__zzCollectDone||[])") or "[]")
            self._eval("window.__zzCollectDone=[];'ok'")
        except Exception:  # noqa: BLE001
            saved = ""
        rows: List[tuple] = []
        skip: List[List[float]] = []
        # 上次取坐标已经报过的点不再重复报，连续取坐标会依次给下一个点
        try:
            for item in json.loads(
                str(self._eval("JSON.stringify(window.__zzCoordReported||[])") or "[]")
            ):
                if isinstance(item, list) and len(item) >= 2:
                    skip.append([float(item[0]), float(item[1])])
        except (TypeError, ValueError):
            pass
        try:
            for _ in range(12):
                try:
                    raw = str(
                        self._eval(
                            _js_collect_target(
                                mapping,
                                words,
                                skip,
                                activity=(keyword == "活动"),
                            )
                        )
                        or "{}"
                    )
                    info = json.loads(raw) if raw.startswith("{") else {}
                except (TypeError, ValueError):
                    info = {}
                if info.get("error"):
                    self._log_line("    取坐标失败：%s" % info.get("error"))
                    return
                best = info.get("best")
                if not isinstance(best, dict):
                    break
                x = float(best.get("x") or 0)
                y = float(best.get("y") or 0)
                name = str(best.get("name") or "").strip() or "活动物"
                pid = str(best.get("pid") or "")
                dist = float(best.get("d") or 0)
                eid = int(best.get("eid") or 0)
                rows.append((x, y, name, pid, dist, eid))
                skip.append([x, y])
        finally:
            if saved.startswith("["):
                try:
                    self._eval("window.__zzCollectDone=%s;'ok'" % saved)
                except Exception:  # noqa: BLE001
                    pass
        group = str(getattr(self, "_activity_group", "") or "")
        if keyword == "活动" and not group:
            try:
                probe = json.loads(
                    str(
                        self._eval(
                            _js_collect_target(mapping, words, [], activity=True)
                        )
                        or "{}"
                    )
                )
                group = str(probe.get("group") or "")
                if group:
                    self._activity_group = group
            except (TypeError, ValueError):
                group = ""
        section = int(getattr(self, "_last_teleport_section", 0) or 0)
        static_rows: List[tuple] = []
        if keyword == "活动" and group:
            try:
                raw = str(
                    self._eval(_js_activity_static(mapping, section, group)) or "{}"
                )
                static_info = json.loads(raw) if raw.startswith("{") else {}
            except (TypeError, ValueError):
                static_info = {}
            pts = static_info.get("points") if isinstance(static_info, dict) else None
            if isinstance(pts, list) and pts:
                static_rows = [
                    (
                        float(pt.get("x") or 0),
                        float(pt.get("y") or 0),
                        str(pt.get("name") or ""),
                    )
                    for pt in pts
                    if isinstance(pt, dict)
                ]
        if not full:
            # 默认只输出一条：附近最近的活动物坐标
            if rows:
                self._log_line("瞬移(%d,%d)" % (int(rows[0][0]), int(rows[0][1])))
                self._mark_coord_reported(rows[0][0], rows[0][1])
            elif static_rows:
                self._log_line(
                    "采集坐标(%d,%d)"
                    % (int(static_rows[0][0]), int(static_rows[0][1]))
                )
                self._mark_coord_reported(static_rows[0][0], static_rows[0][1])
            else:
                self._log_line("    附近没找到「%s」采集物" % keyword)
            return
        if rows:
            self._log_line("    「%s」采集物坐标（从近到远）：" % keyword)
            for i, (x, y, name, pid, dist, eid) in enumerate(rows, 1):
                extra = pid or ("ID %d" % eid)
                self._log_line(
                    "      %d. (%d,%d)  %s  %s  距离 %.0f"
                    % (i, int(x), int(y), name, extra, dist)
                )
        else:
            self._log_line("    附近没找到「%s」采集物" % keyword)
        if static_rows:
            self._log_line(
                "    「%s」静态点位（地图%d，共 %d 个）："
                % (group, section, len(static_rows))
            )
            self._log_line("    可直接复制：")
            for sx, sy, _sname in static_rows:
                self._log_line("采集坐标(%d,%d)" % (int(sx), int(sy)))
        if rows:
            self._log_line("瞬移(%d,%d)" % (int(rows[0][0]), int(rows[0][1])))

    def _open_chests(self, count: int) -> None:
        """开宝箱(数量)：借用运行时的自动宝箱，最多等数量完成。"""
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 1
        snapshot_js = "JSON.stringify(window.__zzAssist?window.__zzAssist.snapshot():null)"
        try:
            snap = json.loads(str(self._eval(snapshot_js) or "null"))
        except (TypeError, ValueError):
            snap = None
        if not isinstance(snap, dict):
            self._log_line("    开宝箱：自动宝箱还没就绪")
            return
        before = int((snap.get("chest") or {}).get("count") or 0)
        try:
            res = json.loads(
                str(
                    self._eval(
                        "JSON.stringify(window.__zzAssist.set('chest',{enabled:true,intervalMs:2000}))"
                    )
                    or "{}"
                )
            )
        except (TypeError, ValueError):
            res = {}
        if not res.get("ok"):
            self._log_line(
                "    开宝箱失败：%s" % (res.get("message") or "未知原因")
            )
            return
        self._log_line("    开宝箱：等 %d 个…" % count)
        deadline = time.monotonic() + max(15.0, count * 10.0)
        opened = 0
        try:
            while not self._stop.is_set() and time.monotonic() < deadline:
                self._sleep(0.5)
                try:
                    snap = json.loads(str(self._eval(snapshot_js) or "null"))
                except (TypeError, ValueError):
                    snap = None
                if not isinstance(snap, dict):
                    continue
                now = int((snap.get("chest") or {}).get("count") or 0)
                opened = now - before
                if opened >= count:
                    break
        finally:
            try:
                self._eval(
                    "(function(){try{return JSON.stringify(window.__zzAssist.set('chest',false))}catch(e){return ''}})()"
                )
            except Exception:  # noqa: BLE001
                pass
        self._log_line("    开宝箱：%d/%d" % (opened, count))

    def _collect_at(self, x: float, y: float, keyword: str) -> bool:
        """瞬移到指定坐标，只采坐标附近最近的一个目标。"""
        self._ensure_collect_watch()
        mapping = self._mapping or {}
        words = [str(word) for word in COLLECT_KEYWORDS.get(keyword, (keyword,))]
        if not words:
            words = [keyword]
        self._log_line("    瞬移到坐标 (%d,%d)，采集「%s」…" % (int(x), int(y), keyword))
        if not self._teleport_to(x, y):
            self._log_line("    瞬移没到位（目标可能不可达）")
            return False
        best = None
        info = {}
        for _ in range(10):
            try:
                raw = str(
                    self._eval(
                        _js_collect_target(
                            mapping, words, [], activity=(keyword == "活动")
                        )
                    )
                    or "{}"
                )
                info = json.loads(raw) if raw.startswith("{") else {}
            except (TypeError, ValueError):
                info = {}
            if isinstance(info.get("best"), dict):
                best = info["best"]
                break
            self._sleep(0.4)
        if not isinstance(best, dict):
            self._log_line("    坐标附近没找到「%s」采集物" % keyword)
            return False
        try:
            dist = float(best.get("d") or 0)
        except (TypeError, ValueError):
            dist = 0.0
        if dist > 350:
            self._log_line("    最近的采集物离坐标还有 %.0f，先不采" % dist)
            return False
        bx = float(best.get("x") or 0)
        by = float(best.get("y") or 0)
        name = str(best.get("name") or keyword)
        has_node = bool(best.get("hasNode", True))
        eid = int(best.get("eid") or 0)
        player = info.get("player") or {}
        try:
            px = float(player.get("x") or x)
        except (TypeError, ValueError):
            px = float(x)
        if self._collect_one(keyword, bx, by, has_node, eid, px, 30.0):
            if keyword in ("木材", "木头", "木"):
                self.fast_wood += 1
            self._mark_collect_done(bx, by)
            self._log_line("      采到了：%s" % name)
            return True
        self._log_line("      这个坐标没确认采到")
        return False

    def _collect(self, args: List[str]) -> None:
        """采集（瞬移版）：瞬移到可见采集物旁边，轻走触发采集，再下一个。"""
        keyword = str(args[0]).strip() if args else "活动"
        self._ensure_collect_watch()
        mapping = self._mapping or {}
        words = [str(word) for word in COLLECT_KEYWORDS.get(keyword, (keyword,))]
        if not words:
            words = [keyword]
        if getattr(self, "record_coords", False):
            pos = self._player_xy()
            if pos is None:
                self._log_line("    记录坐标失败：读不到人物位置")
                return
            self.recorded_coords.append(
                {"x": pos[0], "y": pos[1], "keyword": keyword}
            )
            self._log_line(
                "    记录坐标 (%d,%d)，不采集"
                % (int(pos[0]), int(pos[1]))
            )
            return
        self._log_line("    瞬移采集「%s」…" % keyword)

        skip: List[List[float]] = []
        collected = 0
        collect_cfg = (
            (mapping.get("builds") or {}).get(mapping.get("current") or "", {}).get("collect")
            or {}
        )
        try:
            stand = float(collect_cfg.get("standOffset") or 30)
        except (TypeError, ValueError):
            stand = 30.0
        stand = max(20.0, min(60.0, stand))
        deadline = time.monotonic() + COLLECT_TELEPORT_TOTAL

        # 活动采集：先从地图静态点位表里找出这个活动在当前地图的全部初始点位，
        # 逐点瞬移排查，避免只在人物附近找而漏点。
        is_activity = keyword == "活动"
        group = ""
        if is_activity:
            stored_group = str(getattr(self, "_activity_group", "") or "")
            if stored_group:
                group = stored_group
            else:
                probe: Dict[str, Any] = {}
                try:
                    probe = json.loads(
                        str(
                            self._eval(
                                _js_collect_target(mapping, words, [], activity=True)
                            )
                            or "{}"
                        )
                    )
                except (TypeError, ValueError):
                    probe = {}
                group = str(probe.get("group") or "")
                if group:
                    self._activity_group = group
        section = int(getattr(self, "_last_teleport_section", 0) or 0)
        if is_activity and group and section > 0 and getattr(self, "full_map_collect", False):
            try:
                raw = str(
                    self._eval(_js_activity_static(mapping, section, group)) or "{}"
                )
                static_info = json.loads(raw) if raw.startswith("{") else {}
            except (TypeError, ValueError):
                static_info = {}
            points = static_info.get("points") if isinstance(static_info, dict) else None
            if isinstance(points, list) and points:
                self._log_line(
                    "    全地图排查「%s」地图%d：%d 个点位"
                    % (group, section, len(points))
                )
                done = set()
                try:
                    for item in json.loads(
                        str(self._eval("JSON.stringify(window.__zzCollectDone||[])") or "[]")
                    ):
                        if isinstance(item, list) and len(item) >= 2:
                            done.add((round(float(item[0])), round(float(item[1]))))
                except (TypeError, ValueError):
                    pass
                for pt in points:
                    if (
                        self._stop.is_set()
                        or collected >= COLLECT_TELEPORT_MAX
                        or time.monotonic() >= deadline
                    ):
                        break
                    try:
                        sx = float(pt.get("x") or 0)
                        sy = float(pt.get("y") or 0)
                    except (TypeError, ValueError):
                        continue
                    key = (round(sx), round(sy))
                    if key in done:
                        continue
                    if self._collect_at(sx, sy, keyword):
                        collected += 1
                        done.add(key)
                self._log_line(
                    "    已按规定点位采集 %d 个「%s」" % (collected, keyword)
                )
                return

        max_collect = (
            1 if getattr(self, "record_coords", False) else COLLECT_TELEPORT_MAX
        )
        while (
            not self._stop.is_set()
            and time.monotonic() < deadline
            and collected < max_collect
        ):
            info = {}
            scan_deadline = time.monotonic() + COLLECT_SCAN_WAIT
            while not self._stop.is_set():
                try:
                    raw = str(
                        self._eval(
                            _js_collect_target(
                                mapping,
                                words,
                                skip,
                                activity=(keyword == "活动"),
                            )
                        )
                        or "{}"
                    )
                    info = json.loads(raw) if raw.startswith("{") else {}
                except (TypeError, ValueError):
                    info = {}
                if isinstance(info.get("best"), dict):
                    break
                if time.monotonic() >= scan_deadline:
                    break
                self._sleep(0.4)
            if info.get("error"):
                self._log_line("    采集查询失败：%s" % info.get("error"))
                break
            best = info.get("best")
            if not isinstance(best, dict):
                if int(info.get("bossSkip") or 0) > 0:
                    self._log_line("    附近有 BOSS，先跳过采集")
                else:
                    self._log_line("    这里没找到「%s」采集物，继续下一步" % keyword)
                break
            x = float(best.get("x") or 0)
            y = float(best.get("y") or 0)
            name = str(best.get("name") or keyword)
            has_node = bool(best.get("hasNode", True))
            player = info.get("player") or {}
            try:
                px = float(player.get("x") or x)
            except (TypeError, ValueError):
                px = x
            self._log_line("    → 瞬移到 %s（%d,%d）" % (name, int(x), int(y)))
            eid = int(best.get("eid") or 0)
            if self._collect_one(keyword, x, y, has_node, eid, px, stand):
                collected += 1
                if keyword in ("木材", "木头", "木"):
                    self.fast_wood += 1
                skip.append([x, y])
                self._mark_collect_done(x, y)
                self._log_line("      采到了：%s" % name)
                continue
            self._log_line("      这个点没确认采到，换下一个")
            skip.append([x, y])

        try:
            self._eval("window.__zzCollectConsumed=Date.now();'ok'")
        except Exception:  # noqa: BLE001
            pass
        if collected:
            self._log_line("    已瞬移采集 %d 个「%s」" % (collected, keyword))
        else:
            self._log_line("    没有可瞬移采集的「%s」（附近没有就继续）" % keyword)

    def _player_xy(self) -> Optional[tuple]:
        mapping = self._mapping or {}
        build = (mapping.get("builds") or {}).get(mapping.get("current") or "", {})
        mc = build.get("map") or {}
        holder = str(mc.get("holder") or "LNRV")
        scene = str(mc.get("scene") or "WCPY")
        # 视图里的玩家控制器 + 取坐标方法（游戏每版会重命名，不能写死）
        ctrl = str(mc.get("playerCtrl") or "ZSQK")
        pos_fn = str(mc.get("playerPos") or "QFJJ")
        expr = (
            "(function(){try{var w=window[%s];var v=w&&w[%s];var c=v&&v[%s];"
            "if(!c||typeof c[%s]!=='function')return '';"
            "var p=c[%s]();"
            "if(!p||!isFinite(p.x)||!isFinite(p.y))return '';"
            "return JSON.stringify({x:Number(p.x),y:Number(p.y)});}catch(e){return ''}})()"
            % (json.dumps(holder), json.dumps(scene), json.dumps(ctrl),
               json.dumps(pos_fn), json.dumps(pos_fn))
        )
        try:
            raw = str(self._eval(expr) or "")
            info = json.loads(raw) if raw.startswith("{") else {}
        except Exception:  # noqa: BLE001
            return None
        if "x" not in info or "y" not in info:
            return None
        return float(info["x"]), float(info["y"])

    def _teleport_now(self, x: float, y: float) -> Optional[bool]:
        """发一次原生瞬移请求；运行时不支持这个入口时返回 None。"""
        try:
            raw = str(
                self._eval(
                    "(function(){try{return JSON.stringify(window.__zzAssist.set('teleportNow',"
                    "{x:%s,y:%s}));}catch(e){return JSON.stringify({ok:false,message:String(e)})}})()"
                    % (float(x), float(y))
                )
                or "{}"
            )
        except Exception:  # noqa: BLE001
            # 页面刚刷新/正忙时 CDP 偶发超时：当本次瞬移没发出去，不要让整条脚本停掉
            return False
        try:
            info = json.loads(raw) if raw.startswith("{") else {}
        except (TypeError, ValueError):
            return None
        if info.get("ok"):
            return True
        msg = str(info.get("message") or "")
        if "不认识" in msg or "unknown" in msg.lower():
            return None
        return False

    def _teleport_to(self, x: float, y: float) -> bool:
        """瞬移到目标；距离太远时自动分段跳，直到真正到达附近。"""
        tx, ty = float(x), float(y)
        arrive = 280.0
        supported = True
        stalled = 0
        last = self._player_xy()
        if last is not None and math.hypot(last[0] - tx, last[1] - ty) <= arrive:
            # 已经在目标附近就别再发传送请求：服务端会「夹点」，反而把位置推偏
            return True
        hop_deadline = time.monotonic() + 12.0
        # 1) 原生瞬移 + 自己轮询位置：单次跳不到就继续跳同一目标，逐步靠近。
        for _hop in range(80):
            if self._stop.is_set():
                raise _Stopped()
            if time.monotonic() >= hop_deadline:
                break
            sent = self._teleport_now(tx, ty)
            if sent is None:
                supported = False
                break
            if not sent:
                break
            pos = last
            moved = False
            # 游戏是同步改位置的：先立刻查一次，没变再 40ms 一次地等，别一上来就睡 80ms
            for _ in range(16):
                pos = self._player_xy()
                if pos is not None:
                    if math.hypot(pos[0] - tx, pos[1] - ty) <= arrive:
                        return True
                    if last is not None and (
                        abs(pos[0] - last[0]) > 8 or abs(pos[1] - last[1]) > 8
                    ):
                        moved = True
                        break
                self._sleep(0.04)
            if pos is None:
                stalled += 1
                if stalled >= 3:
                    break
                continue
            if last is not None:
                step = math.hypot(pos[0] - last[0], pos[1] - last[1])
                stalled = stalled + 1 if step < 12 else 0
            last = pos
            if stalled >= 4:
                break
            if not moved and math.hypot(pos[0] - tx, pos[1] - ty) > arrive:
                # 跳了但位置没动：多半被服务端拒绝，交给调用方（清怪会自己再发起）
                break
        # 2) 兼容旧运行时：teleportNow 不认识时才用旧的 blinkTo。
        #    新运行时上再走一遍 blinkTo 会白等好几秒（busy 一直不清），别要。
        if not supported:
            try:
                raw = str(
                    self._eval(
                        "(function(){try{return JSON.stringify(window.__zzAssist.set('blinkTo',"
                        "{x:%s,y:%s,mode:'instant'}));}catch(e){return JSON.stringify({ok:false,message:String(e)})}})()"
                        % (tx, ty)
                    )
                    or "{}"
                )
                info = json.loads(raw) if raw.startswith("{") else {}
            except Exception:  # noqa: BLE001
                return False
            if not info.get("ok"):
                return False
            for _ in range(15):
                if self._stop.is_set():
                    raise _Stopped()
                try:
                    busy = self._eval(
                        "(function(){try{var s=window.__zzAssist&&window.__zzAssist.snapshot();"
                        "return s&&s.blink&&s.blink.busy?1:0}catch(e){return 0}})()"
                    )
                except Exception:  # noqa: BLE001
                    busy = 0
                if not busy:
                    break
                self._sleep(0.08)
        pos = self._player_xy()
        if pos is None:
            return supported
        return math.hypot(pos[0] - tx, pos[1] - ty) <= arrive + 120

    def _find_monster(self, name: str) -> Optional[Dict[str, Any]]:
        """从运行时怪物列表里按名字找一只活着的怪（先精确，再包含）。"""
        try:
            raw = str(
                self._eval(
                    "JSON.stringify(window.__zzAssist && window.__zzAssist.monsters"
                    " ? window.__zzAssist.monsters() : [])"
                )
                or "[]"
            )
            rows = json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(rows, list):
            return None
        partial = None
        for row in rows:
            if not isinstance(row, dict):
                continue
            label = str(row.get("name") or "")
            if label == name:
                return row
            if partial is None and name and name in label:
                partial = row
        return partial

    def _monster_probe(self, name: str) -> Optional[Dict[str, Any]]:
        """一次 eval 同时拿到目标怪的血量/坐标和自己的坐标（运行时 233+）。

        比 monsters() 轻很多：不排序、不算属性，正是「清怪」每 80ms 轮询要的东西。
        运行时不支持时返回 None，调用方退回旧逻辑。
        """
        try:
            raw = str(
                self._eval(
                    "(function(){try{var a=window.__zzAssist;"
                    "if(!a||typeof a.monsterProbe!=='function')return '';"
                    "return JSON.stringify(a.monsterProbe(%s));}catch(e){return ''}})()"
                    % json.dumps(name)
                )
                or ""
            )
            if not raw.startswith("{"):
                return None
            info = json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
        return info if isinstance(info, dict) else None

    def _living_monster_count(self) -> int:
        """当前地图活着的怪数量；运行时读不到时返回 -1。"""
        try:
            raw = str(
                self._eval(
                    "(function(){try{var a=window.__zzAssist;"
                    "if(a&&typeof a.monsterCount==='function')"
                    "return String(a.monsterCount());"
                    "if(!a||typeof a.monsters!=='function')return '-1';"
                    "return String((a.monsters()||[]).length);}catch(e){return '-1'}})()"
                )
                or "-1"
            )
            return int(float(raw))
        except Exception:  # noqa: BLE001
            return -1

    def _kill_monster(self, name: str, timeout: float = 40.0) -> bool:
        """闪现打一只怪：瞬移到它旁边，死（或 HP 归零）就立刻返回。"""
        self._log_line("    闪现打「%s」…" % name)
        deadline = time.monotonic() + max(5.0, float(timeout))
        probe = self._monster_probe(name)
        if probe is None or probe.get("error"):
            return self._kill_monster_legacy(name, deadline)
        # 0.45 秒内等它刷出来：刷新地图后怪通常瞬间出现，已经死了的不要傻等
        seen = False
        for _ in range(4):
            if self._stop.is_set():
                raise _Stopped()
            if probe.get("found"):
                seen = True
                break
            self._sleep(0.15)
            probe = self._monster_probe(name)
            if probe is None or probe.get("error"):
                return self._kill_monster_legacy(name, deadline)
        if not seen:
            self._log_line("    没找到「%s」（可能已经死了）" % name)
            return False
        last_teleport = 0.0
        while not self._stop.is_set() and time.monotonic() < deadline:
            if probe is None or probe.get("error"):
                return self._kill_monster_legacy(name, deadline)
            if not probe.get("found"):
                self._log_line("    「%s」已死亡，下一只" % name)
                return True
            # 死亡动画期间 dead 标记可能还没翻转，但 HP 已经归零；
            # 先按 HP 判断，别等动画播完才飞下一只。
            hp = probe.get("hp")
            try:
                hp = None if hp is None else float(hp)
            except (TypeError, ValueError):
                hp = None
            if hp is not None and hp <= 0:
                self._log_line("    「%s」HP 归零，下一只" % name)
                return True
            try:
                tx = float(probe.get("x") or 0)
                ty = float(probe.get("y") or 0)
            except (TypeError, ValueError):
                tx = ty = 0.0
            px, py = probe.get("px"), probe.get("py")
            dist = None
            if px is not None and py is not None and (tx or ty):
                try:
                    dist = math.hypot(float(px) - tx, float(py) - ty)
                except (TypeError, ValueError):
                    dist = None
            # 第一次只在真的离得远时才跳；之后怪跑远了才补跳，别每轮都跳
            first = last_teleport == 0.0
            too_far = dist is None or dist > (300.0 if first else 600.0)
            if (tx or ty) and too_far and time.monotonic() - last_teleport > 0.7:
                self._teleport_to(tx, ty)
                last_teleport = time.monotonic()
            self._sleep(0.08)
            probe = self._monster_probe(name)
        self._log_line("    「%s」超时未死，先打下一只" % name)
        return False

    def _kill_monster_legacy(self, name: str, deadline: float) -> bool:
        """旧运行时（没有 monsterProbe）的兜底：每轮取整份怪物列表 + 自己坐标。"""
        target = None
        # 只等 0.6 秒：刷新地图后怪应该很快出现；已经死了的怪不要傻等
        for _ in range(3):
            if self._stop.is_set():
                raise _Stopped()
            target = self._find_monster(name)
            if target:
                break
            self._sleep(0.2)
        if not target:
            self._log_line("    没找到「%s」（可能已经死了）" % name)
            return False
        last_teleport = 0.0
        while not self._stop.is_set() and time.monotonic() < deadline:
            found = self._find_monster(name)
            if not found:
                self._log_line("    「%s」已死亡，下一只" % name)
                return True
            # 死亡动画期间 unit[dead] 可能还没翻转，但 HP 已经归零；
            # 先按 HP 判断，别等动画播完才飞下一只。
            hp = found.get("hp")
            try:
                hp = None if hp is None else float(hp)
            except (TypeError, ValueError):
                hp = None
            if hp is not None and hp <= 0:
                self._log_line("    「%s」HP 归零，下一只" % name)
                return True
            try:
                tx = float(found.get("x") or 0)
                ty = float(found.get("y") or 0)
            except (TypeError, ValueError):
                tx = ty = 0.0
            pos = self._player_xy()
            dist = None
            if pos is not None and (tx or ty):
                dist = math.hypot(pos[0] - tx, pos[1] - ty)
            # 第一次、或怪跑远了才重新瞬移；不要每 150ms 跳一次
            if (last_teleport == 0.0 or (dist is not None and dist > 600)) \
                    and time.monotonic() - last_teleport > 1.0 and (tx or ty):
                self._teleport_to(tx, ty)
                last_teleport = time.monotonic()
            self._sleep(0.15)
        self._log_line("    「%s」超时未死，先打下一只" % name)
        return False

    def _reload_map(self, timeout: float = 20.0) -> bool:
        """重进当前地图（等同 BOSS 刷新那种地图刷新），让怪重新加载。"""
        self._log_line("    刷新地图（重进当前地图）…")
        began = time.monotonic()
        start_js = (
            "window.__zzReloadPath='';window.__zzReloadResult=null;"
            "(function(){try{"
            "var a=window.__zzAssist;"
            "if(!a||typeof a.reloadMapNow!=='function'){"
            "window.__zzReloadResult='missing';return;}"
            "a.reloadMapNow({restore:false,timeoutMs:9000}).then(function(r){"
            "window.__zzReloadResult=(r?'ok':'fail')+'|'+(window.__zzReloadPath||'');"
            "},function(e){window.__zzReloadResult='err:'+((e&&e.message)||e)});"
            "}catch(e){window.__zzReloadResult='err:'+((e&&e.message)||e)}})();"
            "'started'"
        )
        last_result = ""
        for attempt in range(3):
            if self._stop.is_set():
                raise _Stopped()
            try:
                self._eval(start_js)
            except Exception as exc:  # noqa: BLE001
                self._log_line("    刷新地图失败：%s" % exc)
                return False
            deadline = time.monotonic() + max(6.0, float(timeout))
            result = ""
            while not self._stop.is_set() and time.monotonic() < deadline:
                try:
                    result = str(self._eval("window.__zzReloadResult || ''") or "")
                except Exception:  # noqa: BLE001
                    result = ""
                if result:
                    break
                self._sleep(0.08)
            last_result = result
            state, _, path = result.partition("|")
            path_name = {"luss": "LUSS 重载", "xiph": "XIPH 重建"}.get(path, path or "重进地图")
            if state == "ok":
                # 新地图的采集总线换了，采集监听需要重挂
                self._collect_watch_ok = False
                self._log_line("    地图已刷新（%s，%.1f 秒），等待怪物重新加载…"
                               % (path_name, time.monotonic() - began))
                # 等到至少看见一只活怪再继续，避免刚重进图就空跑
                for _ in range(40):
                    if self._stop.is_set():
                        raise _Stopped()
                    if self._living_monster_count() > 0:
                        break
                    self._sleep(0.1)
                self._log_line("    怪物已刷新（共 %.1f 秒）" % (time.monotonic() - began))
                return True
            if state == "missing":
                self._log_line("    当前运行时没有刷新地图入口")
                return False
            # 游戏有时回调失败但地图其实已经重载了：看到活怪就当成功
            if self._living_monster_count() > 0:
                self._collect_watch_ok = False
                self._log_line("    地图已刷新（%.1f 秒）" % (time.monotonic() - began))
                return True
            if attempt < 2 and (state or attempt == 0):
                # 游戏拒绝（回调 false）就立刻重试；超时只再试一次，别死等
                self._log_line(
                    "    刷新地图未生效（%s），250ms 后重试…" % (state or "超时")
                )
                self._sleep(0.25)
                continue
            break
        if last_result.startswith("err"):
            self._log_line("    刷新地图失败：%s" % last_result[4:])
        elif not last_result:
            self._log_line("    刷新地图超时")
        else:
            self._log_line("    刷新地图未生效（%s）" % last_result.partition("|")[0])
        return False

    def _walk_angle(self, degrees: float, seconds: float) -> None:
        mapping = self._mapping or {}
        build = (mapping.get("builds") or {}).get(mapping.get("current") or "", {})
        holder = ((build.get("map") or {}).get("holder") or "LNRV")
        try:
            self._eval(
                "(function(){try{return String(window[%s].XJSY(%s))}catch(e){return 'ERR'}})()"
                % (json.dumps(holder), float(degrees))
            )
            self._sleep(seconds)
        finally:
            try:
                self._eval(
                    "(function(){try{window[%s].XJSY(0);return 'ok'}catch(e){return 'ERR'}})()"
                    % json.dumps(holder)
                )
            except Exception:  # noqa: BLE001
                pass

    def _wait_collect(
        self,
        keyword: str,
        since: int,
        seconds: float,
        x: float,
        y: float,
        check_alive: bool = True,
        eid: int = 0,
    ) -> tuple:
        """等待采集结算。返回 (是否完成, 是否已经看到开始采集)。"""
        started = False
        end = time.monotonic() + max(0.2, float(seconds))
        while not self._stop.is_set() and time.monotonic() < end:
            try:
                raw = str(self._eval("JSON.stringify((window.__zzCollectLog||[]).slice(-80))") or "[]")
                events = json.loads(raw) if raw.startswith("[") else []
            except (TypeError, ValueError):
                events = []
            for event in events:
                if not isinstance(event, dict):
                    continue
                if int(event.get("t") or 0) < since:
                    continue
                if not event.get("hero"):
                    continue
                same_unit = bool(eid) and int(event.get("id") or 0) == int(eid)
                if not same_unit and not _collect_matches(keyword, event.get("drops") or []):
                    continue
                started = True
                # 必须等到结算完成（done）；start 只是开始采集，提前走会中断采集。
                if event.get("kind") == "done":
                    return True, True
            # 注意：节点消失/切图不能当成采集完成，必须等到 done 事件。
            self._sleep(0.2)
        return False, started

class _Stopped(Exception):
    """内部用：用户点了停止。"""


class _JumpTo(Exception):
    """内部用：跳转到另一个槽位。"""

    def __init__(self, slot: int) -> None:
        super().__init__()
        self.slot = int(slot)
