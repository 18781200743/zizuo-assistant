"""找藏宝图：读取背包藏宝图线索，并调用游戏原生藏宝图任务接口开启 / 领取。"""

from __future__ import annotations

import json
import os
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

SUPPORTED_BUILD = "65117"

RUNTIME_JS = r"""
(function () {
  if (window.__zzTreasure && window.__zzTreasure.build === '65117') return 'ok';
  var state = {
    build: '65117', busy: false, phase: 'idle', error: '', result: null, log: []
  };
  function msg(e) { return String((e && e.message) || e || '未知错误'); }
  function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }
  function text(v) { return v == null ? '' : String(v); }
  // 游戏的藏宝图任务表是 Map，键是数字（1、2…），界面传过来的是字符串 "1"，
  // Map.get("1") 查不到 - 所以所有接口统一用数字优先的键。
  function idKey(instanceId) {
    var n = Number(instanceId);
    return Number.isFinite(n) && n > 0 ? n : instanceId;
  }
  function taskOf(model, instanceId) {
    var task = null;
    try { task = model.ZWHN(idKey(instanceId)); } catch (e) { task = null; }
    if (!task) { try { task = model.ZWHN(instanceId); } catch (e) { task = null; } }
    if (!task) { try { task = model.ZWHN(text(instanceId)); } catch (e) { task = null; } }
    return task || null;
  }
  function plain(v) {
    return text(v).replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
  }
  function buildNow() {
    try {
      for (var i = 0; i < performance.getEntriesByType('resource').length; i++) {
        var m = /mainScripts\/index\.([0-9a-z]+)\.js/i.exec(performance.getEntriesByType('resource')[i].name);
        if (m) return m[1];
      }
    } catch (e) {}
    return (window.__zzAssist && window.__zzAssist.build) || '';
  }
  function registry() {
    var system = window.System;
    if (!system || typeof system.entries !== 'function') throw Error('游戏尚未加载完成，请进入游戏主界面');
    var found = null;
    var entries = system.entries();
    for (var pair of entries) {
      var ex = pair && pair[1];
      if (!ex || (typeof ex !== 'object' && typeof ex !== 'function')) continue;
      var keys = [];
      try { keys = Object.getOwnPropertyNames(ex); } catch (e) { continue; }
      if (keys.length > 12) continue;
      for (var k = 0; k < keys.length; k++) {
        var v;
        try { v = ex[keys[k]]; } catch (e) { continue; }
        if (typeof v !== 'function') continue;
        var src = '';
        try { src = Function.prototype.toString.call(v); } catch (e) { continue; }
        if (src.indexOf('new Map([["') < 0) continue;
        var map = null;
        try { map = v(); } catch (e) { continue; }
        if (map && typeof map.get === 'function' && typeof map.forEach === 'function' && map.size > 100) {
          found = map;
          break;
        }
      }
      if (found) break;
    }
    if (!found) throw Error('找不到游戏服务注册表');
    return found;
  }
  function services() {
    var reg = registry();
    var treasure = reg.get('LAQU');
    var bag = reg.get('MEVN');
    var map = window.KHZR || reg.get('KHZR');
    if (!treasure || !bag || !map) {
      throw Error('当前游戏版本缺少藏宝图服务，请更新映射');
    }
    return { reg: reg, treasure: treasure, bag: bag, map: map };
  }
  function currentBuildOk() {
    var b = buildNow();
    if (b && b !== '65117') throw Error('当前游戏版本 ' + b + ' 未适配找藏宝图，请更新映射');
  }
  function scanItems() {
    currentBuildOk();
    var s = services();
    var list = [];
    if (typeof s.bag.HLMP !== 'function') throw Error('当前背包服务不可用');
    var raw = s.bag.HLMP() || [];
    for (var i = 0; i < raw.length; i++) {
      var it = raw[i];
      if (!it || typeof it.DDZR !== 'function' || typeof it.HDWD !== 'function'
        || typeof it.UEIL !== 'function' || typeof it.GRXM !== 'function') continue;
      var quantity = 0, expired = false;
      try { quantity = Number(it.EFCP()); } catch (e) {}
      try { expired = it.ZAYI() === true; } catch (e) {}
      if (!(quantity > 0) || expired) continue;
      var instanceId = text(it.DDZR());
      var clue = plain(it.UEIL());
      var position = plain(it.GRXM());
      var unitId = 0;
      try { unitId = Number(it.JOIV || it.EDIX || 0); } catch (e) {}
      var task = null;
      try { task = taskOf(s.treasure.CBAF, instanceId); } catch (e) { task = null; }
      var status = null, completed = false;
      if (task) {
        try { status = Number(task.EUGA); } catch (e) {}
        try { completed = task.OMOQ() === true; } catch (e) {}
      }
      list.push({
        instanceId: instanceId,
        configId: text(it.HDWD()),
        clue: clue,
        position: position,
        unitId: unitId,
        quantity: quantity,
        taskStatus: status,
        completed: completed
      });
    }
    var exhausted = false;
    try { exhausted = s.treasure.CBAF.GQJS() === true; } catch (e) {}
    return JSON.stringify({ ok: true, items: list, exhausted: exhausted });
  }
  function mapIdentity() {
    var s = services();
    var mapService = s.map;
    if (!mapService || !mapService.JQJG) throw Error('当前地图模型尚未就绪，请进入游戏主界面');
    var map = mapService.JQJG;
    var world = Number(map.HPMZ);
    var mapId = Number(map.XMYL);
    var areaId = 0;
    try {
      if (map.JDAO != null) areaId = Number(map.JDAO.ACFV);
    } catch (e) {}
    if (!areaId) {
      try { areaId = Number(map.ACFV || 0); } catch (e) {}
    }
    if (!(world > 0 && mapId > 0 && areaId > 0)) {
      throw Error('地图/区域编号还没就绪（' + world + '/' + mapId + '/' + areaId + '）');
    }
    return { world: world, mapId: mapId, areaId: areaId };
  }
  async function waitMapReady(timeoutMs) {
    var deadline = Date.now() + (timeoutMs || 10000);
    while (true) {
      var s = services();
      var mapService = s.map;
      var stateObj = mapService && mapService.AFOG;
      var map = mapService && mapService.JQJG;
      var loading = !!(stateObj && stateObj.FJSO === true);
      var blocked = false;
      try {
        if (mapService && typeof mapService.LWYO === 'function') {
          blocked = mapService.LWYO() !== false;
        }
      } catch (e) { blocked = false; }
      if (map && !loading && !blocked) {
        try { return mapIdentity(); } catch (e) {}
      }
      if (Date.now() >= deadline) throw Error('等待地图加载超时，请确认游戏在正确地图');
      await sleep(100);
    }
  }
  async function waitTask(instanceId, predicate, timeoutMs, label) {
    var deadline = Date.now() + (timeoutMs || 10000);
    while (true) {
      var s = services();
      var task = null;
      try { task = taskOf(s.treasure.CBAF, instanceId); } catch (e) { task = null; }
      if (task && predicate(task)) return task;
      if (Date.now() >= deadline) {
        var st = task ? task.EUGA : '未加载';
        throw Error((label || '藏宝图任务') + ' 10 秒内未就绪（实例 ' + instanceId + '，状态 ' + st + '）');
      }
      await sleep(100);
    }
  }
  function findUnitId(instanceId) {
    var s = services();
    var raw = s.bag.HLMP() || [];
    for (var i = 0; i < raw.length; i++) {
      var it = raw[i];
      if (it && typeof it.DDZR === 'function' && text(it.DDZR()) === text(instanceId)) {
        try { return Number(it.JOIV || 0); } catch (e) {}
      }
    }
    return 0;
  }
  async function processOne(instanceId) {
    currentBuildOk();
    var s = services();
    var svc = s.treasure;
    var model = svc.CBAF;
    if (!model || typeof model.ZWHN !== 'function') throw Error('藏宝图任务模型未就绪');
    var identity = await waitMapReady(10000);
    var task = taskOf(model, instanceId);
    if (!task) {
      var unitId = findUnitId(instanceId);
      if (!(unitId > 0)) throw Error('读不到藏宝图单位编号，实例 ' + instanceId);
      if (typeof svc.ZHAD !== 'function') throw Error('当前版本缺少加载藏宝图任务接口');
      var removed = [];
      var loaded = await svc.ZHAD(identity.mapId, identity.areaId, [unitId], removed);
      if (loaded !== true) throw Error('游戏未确认加载藏宝图任务');
      task = await waitTask(instanceId, function (t) { return !!t; }, 10000, '加载藏宝图任务');
    }
    try { if (model.GQJS() === true) return { status: 'exhausted' }; } catch (e) {}
    if (!task.OMOQ()) {
      var status = Number(task.EUGA);
      if (status === 1) {
        if (typeof svc.SUKB !== 'function') throw Error('当前版本缺少开启藏宝图第一步接口');
        var a = await svc.SUKB(task.DQJA, idKey(instanceId));
        if (a !== true) throw Error('游戏未确认开启藏宝图第一步');
        task = await waitTask(
          instanceId,
          function (t) { return t.OMOQ() || Number(t.EUGA) !== 1; },
          10000, '开启藏宝图第一步'
        );
      }
      if (!task.OMOQ()) {
        if (typeof svc.FAJN !== 'function') throw Error('当前版本缺少开启藏宝图第二步接口');
        var b = await svc.FAJN(task.DQJA, idKey(instanceId));
        if (b !== true) throw Error('游戏未确认开启藏宝图第二步');
        task = await waitTask(instanceId, function (t) { return t.OMOQ() === true; }, 10000, '完成藏宝图');
      }
    }
    if (!task.OMOQ()) throw Error('藏宝图任务尚未完成，无法领取');
    try { if (model.GQJS() === true) return { status: 'exhausted' }; } catch (e) {}
    if (typeof svc.OIQN !== 'function') throw Error('当前版本缺少领取藏宝图接口');
    var claimed = await svc.OIQN(idKey(instanceId));
    if (claimed !== true) throw Error('游戏未确认领取藏宝图奖励');
    await sleep(600);
    return { status: 'claimed', instanceId: text(instanceId) };
  }
  window.__zzTreasure = {
    build: '65117',
    scan: function () {
      try { return scanItems(); }
      catch (e) { return JSON.stringify({ ok: false, error: msg(e) }); }
    },
    mapInfo: function () {
      try { return JSON.stringify({ ok: true, map: mapIdentity() }); }
      catch (e) { return JSON.stringify({ ok: false, error: msg(e) }); }
    },
    process: function (instanceId) {
      if (state.busy) return 'busy';
      state.busy = true; state.phase = 'opening'; state.error = ''; state.result = null;
      Promise.resolve().then(function () { return processOne(String(instanceId)); })
        .then(function (res) {
          state.result = res || { status: 'claimed' };
          state.phase = 'done';
        })
        .catch(function (e) {
          state.error = msg(e);
          state.phase = 'error';
        })
        .finally(function () { state.busy = false; });
      return 'ok';
    },
    status: function () {
      return JSON.stringify({
        busy: state.busy, phase: state.phase, error: state.error, result: state.result
      });
    }
  };
  return 'ok';
})()
"""


def _normalize(text: str) -> str:
    """线索匹配归一化：去富文本标签 / 前缀 / 空白，全角转半角。"""
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = re.sub(r"<[^>]*>", "", value)
    value = re.sub(r"^\s*线索\s*[:：]\s*", "", value)
    value = re.sub(r"\s+", "", value)
    return value.strip()


def load_routes() -> List[Dict[str, Any]]:
    candidates = [Path(__file__).resolve().parent / "treasure_routes.json"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "app" / "treasure_routes.json")
    data: Any = None
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    if data is None:
        return []
    rows = data.get("instructions") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        keyword = _normalize(str(row.get("clue_keyword") or ""))
        content = str(row.get("instruction_content") or "").strip()
        if keyword and content:
            out.append({"keyword": _normalize(str(row.get("clue_keyword") or "")),
                        "raw_keyword": str(row.get("clue_keyword") or ""), "content": content})
    return out


def match_route(routes: List[Dict[str, Any]], clue: str) -> Optional[Dict[str, Any]]:
    """线索文本 → 藏宝图路线（最长关键字优先）。"""
    hay = _normalize(clue)
    if not hay:
        return None
    best: Optional[Dict[str, Any]] = None
    for route in routes:
        kw = route.get("keyword") or ""
        if not kw:
            continue
        if kw in hay or (hay and hay in kw):
            if best is None or len(kw) > len(best.get("keyword") or ""):
                best = route
    return best
