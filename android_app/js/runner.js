(function(){try{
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
      fire(t, 'touchstart', x, y, 1);
      fire(t, 'pointerup', x, y, 0); fire(t, 'mouseup', x, y, 0);
      fire(t, 'touchend', x, y, 0);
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
      fire(el, 'touchstart', x, y, 1);
      return 'ok';
    },
    move: function (x, y) {
      var t = el || find(x, y);
      fire(t, 'pointermove', x, y, 1); fire(t, 'mousemove', x, y, 1);
      fire(t, 'touchmove', x, y, 1);
      return 'ok';
    },
    up: function (x, y) {
      var t = el || find(x, y);
      fire(t, 'pointerup', x, y, 0); fire(t, 'mouseup', x, y, 0);
      fire(t, 'touchend', x, y, 0);
      el = null;
      return 'ok';
    },
    size: function () { return { w: window.innerWidth, h: window.innerHeight }; }
  };
  return 'ok';
})()
}catch(e){}})();

// 直接驱动游戏自带的摇杆组件（不依赖游戏认不认合成鼠标/触摸事件）
(function () {
  if (window.__zzJoy && window.__zzJoy.v === 1) return;
  var findJoy = function () {
    try {
      var cc = window.cc;
      var scene = cc && cc.director && cc.director.getScene();
      if (!scene) return null;
      var op = null;
      (function w(n) {
        if (String(n.name) === 'OperationView') op = n;
        var kids = n.children || [];
        for (var i = 0; i < kids.length; i++) w(kids[i]);
      })(scene);
      if (!op) return null;
      var cs = op._components || [];
      for (var i = 0; i < cs.length; i++) {
        try {
          var p = Object.getOwnPropertyNames(Object.getPrototypeOf(cs[i]) || {});
          if (p.indexOf('KWOL') >= 0 && p.indexOf('RDXM') >= 0) return cs[i];
        } catch (e) { /* next */ }
      }
    } catch (e) { /* ignore */ }
    return null;
  };
  window.__zzJoy = {
    v: 1,
    move: function (vx, vy) {
      var joy = findJoy();
      if (!joy) return 'ERR no joystick';
      try {
        joy.PAYU = true;
        joy.KRHH = true;
        joy.KWOL(new window.cc.Vec2(vx, vy));
        return 'ok';
      } catch (e) { return 'ERR ' + ((e && e.message) || e); }
    },
    stop: function () {
      var joy = findJoy();
      if (joy) { try { joy.RDXM(null); } catch (e) { /* ignore */ } }
      try { if (window.LNRV && typeof window.LNRV.XJSY === 'function') window.LNRV.XJSY(0); } catch (e) { /* ignore */ }
      return 'ok';
    }
  };
})();

(function () {
  if (window.__zzRun && window.__zzRun.v === 6) return;    
  var ANGLES = {
    "上": 0, "右上": 45, "右": 90, "右下": 135,
    "下": 180, "左下": 225, "左": 270, "左上": 315
  };
  var state = { running: false, stop: false, step: 0, total: 0, text: "", error: "", name: "", slot: 1, done: null, recordCoords: false, recordedCoords: [], result: "", fastWood: 0, fastMeat: 0, meatSeen: 0, fastMeatTrack: false, fastGold: 0, fastHourGold: 0, fastHourKey: "", fastGoldLast: null, capEnabled: false, cap: 0, capReached: false, capTimer: null };
  var COLLECT_KEYWORDS = {
    "木材": ["木材", "木头", "木"],
    "矿石": ["蓝矿石", "红矿石", "矿石", "矿"],
    "蓝矿石": ["蓝矿石", "蓝矿"],
    "红矿石": ["红矿石", "红矿"],
    "彩矿": ["彩矿", "矿石"],
    "宝石": ["宝石"],
    "幸运草": ["幸运草"],
    "训练石": ["训练石"],
    "肉块": ["肉块", "肉"],
    "活动": ["*"]
  };
  var DAILY_DROP_WORDS = ["宝石", "训练石", "幸运草", "彩矿", "矿石", "木材", "肉块", "金币", "钻石"];
  var COLLECT_IDLE_MS = 5000;
  var COLLECT_MAX_WAIT_MS = 15000;
  var COLLECT_LOOKBACK_MS = 15000;

  function mapCfg() {
    var m = window.__zzRun.MAPPING || { builds: {} };
    var b = (m.builds || {})[m.current] || {};
    return { m: m, b: b, mc: b.map || {} };
  }

  function evalJs(code) {
    // 用 Function 在当前页面执行（和执行器同一环境）
    try { return (0, eval)(code); } catch (e) { return "ERR " + ((e && e.message) || e); }
  }

  function sleep(ms) {
    return new Promise(function (res, rej) {
      var t0 = Date.now();
      (function tick() {
        if (state.stop) return rej(new Error("STOP"));
        if (Date.now() - t0 >= ms) return res();
        setTimeout(tick, 50);
      })();
    });
  }

  function parseAll(content) {
    var lines = String(content || "").replace(/\r\n?/g, "\n").split("\n");
    var steps = [];
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].replace(/（/g, "(").replace(/）/g, ")").replace(/，/g, ",").trim();
      if (!line || line.charAt(0) === "#") continue;
      var m = /^([^()\s]+)\s*\((.*)\)\s*$/.exec(line);
      if (!m) throw new Error("第 " + (i + 1) + " 行不是「指令(参数)」格式：" + line);
      var body = m[2].trim();
      var args = body ? body.split(",").map(function (s) { return s.trim(); }) : [];
      steps.push({ name: m[1], args: args, raw: line });
    }
    return steps;
  }

  function parseSlots(payload) {
    var slots = {};
    var start = 1;
    if (payload && typeof payload === "object" && payload.slots) {
      Object.keys(payload.slots).forEach(function (key) {
        var no = Number(key);
        if (!isFinite(no) || no < 1 || no > 99) return;
        var steps = parseAll(payload.slots[key] || "");
        if (steps.length) slots[Math.round(no)] = steps;
      });
      start = Math.round(Number(payload.start) || 1);
    } else {
      var steps = parseAll(String(payload || ""));
      if (steps.length) slots[1] = steps;
    }
    return { slots: slots, start: start };
  }

  function num(args, i, label) {
    if (i >= args.length || !String(args[i]).trim()) throw new Error(label + " 缺少参数");
    var v = Number(args[i]);
    if (!isFinite(v)) throw new Error(label + " 不是数字：" + args[i]);
    return v;
  }

  function angle(value) {
    var text = String(value || "").trim();
    if (Object.prototype.hasOwnProperty.call(ANGLES, text)) return ANGLES[text];
    if (text.slice(-1) === "度") text = text.slice(0, -1).trim();
    var n = Number(text);
    if (!isFinite(n)) throw new Error("移动方向必须是八方向名称或角度数值，例如「右上」或「15.0」");
    return ((n % 360) + 360) % 360;
  }

  function pct(value, label) {
    var n = Number(value);
    if (!isFinite(n) || n < 0 || n > 100) throw new Error(label + " 必须是 0 到 100 之间的视口百分比");
    return n;
  }

  function viewSize() {
    var s = window.__zzCmd && window.__zzCmd.size ? window.__zzCmd.size() : null;
    return { w: s && s.w ? s.w : innerWidth, h: s && s.h ? s.h : innerHeight };
  }

  // ---------- 各指令 ----------
  function cmdWait(args) {
    var secs = num(args, 0, "等待秒数");
    if (secs < 0) throw new Error("等待秒数必须是大于或等于 0 的数字");
    if (state.recordCoords) {
      var p = playerPos();
      if (p) state.recordedCoords.push({ x: p.x, y: p.y, keyword: "活动" });
    }
    return sleep(secs * 1000);
  }

  function cmdClick(args) {
    var x = pct(num(args, 0, "点击 X"), "点击 X");
    var y = pct(num(args, 1, "点击 Y"), "点击 Y");
    var s = viewSize();
    var res = evalJs("(function(){try{return String(window.__zzCmd&&window.__zzCmd.click?window.__zzCmd.click(" +
      (x / 100 * s.w) + "," + (y / 100 * s.h) + "):'no')}catch(e){return 'ERR '+e.message}})()");
    if (res && String(res).indexOf("ERR") === 0) throw new Error(String(res));
    return sleep(120);
  }

  function cmdWheel(args) {
    if (args.length !== 2 && args.length !== 4) {
      throw new Error("滚轮指令格式为「滚轮(下,25.00)」或「滚轮(下,25.00,27.00,28.00)」");
    }
    var dir = String(args[0] || "").trim();
    if (["上", "下", "左", "右"].indexOf(dir) < 0) {
      throw new Error("滚轮方向必须是「上」、「下」、「左」或「右」");
    }
    var amount = num(args, 1, "滚轮总滚动量");
    if (!(amount > 0)) throw new Error("滚轮总滚动量必须是大于 0 的数字");
    var s = viewSize();
    var x = s.w / 2, y = s.h / 2;
    if (args.length === 4) {
      x = pct(num(args, 2, "滚轮 X"), "滚轮 X") / 100 * s.w;
      y = pct(num(args, 3, "滚轮 Y"), "滚轮 Y") / 100 * s.h;
    }
    var dx = 0, dy = 0;
    if (dir === "上" || dir === "下") dy = (dir === "上" ? -1 : 1) * amount / 100 * s.h;
    else dx = (dir === "左" ? -1 : 1) * amount / 100 * s.w;
    evalJs("(function(){try{window.__zzCmd.wheel(" + dx + "," + dy + "," + x + "," + y + ")}catch(e){}})()");
    return sleep(120);
  }

  function cmdMove(args) {
    if (!args.length) throw new Error("移动指令需要方向和持续秒数，例如「移动(右上,6.5)」");
    var a = angle(args[0]);
    var secs = args.length > 1 ? num(args, 1, "移动秒数") : 1.0;
    if (secs < 0.1) throw new Error("移动拖动时间必须是大于或等于 0.1 秒的数字");
    var rad = a * Math.PI / 180;
    // 摇杆向量用 Cocos 的 y 向上：上=0 -> (0,1)，右=90 -> (1,0)
    var vx = Math.sin(rad);
    var vy = Math.cos(rad);
    // 旧版合成事件用 DOM 坐标（y 向下）
    var dx = Math.sin(rad), dy = -Math.cos(rad);
    var cfg = window.__zzRun.MOVE || {};
    var cx = cfg.cx === undefined ? 50 : cfg.cx;
    var cy = cfg.cy === undefined ? 78 : cfg.cy;
    var r = cfg.r === undefined ? 8 : cfg.r;
    var down = "(function(){try{var s=window.__zzCmd.size();var cx=s.w*" + cx + "/100,cy=s.h*" + cy + "/100;" +
      "var rr=Math.min(s.w,s.h)*" + r + "/100;window.__zzCmd.down(cx+rr*" + dx + ",cy+rr*" + dy + ");return 'ok'}catch(e){return 'ERR '+e.message}})()";
    var move = "(function(){try{var s=window.__zzCmd.size();var cx=s.w*" + cx + "/100,cy=s.h*" + cy + "/100;" +
      "var rr=Math.min(s.w,s.h)*" + r + "/100;window.__zzCmd.move(cx+rr*" + dx + ",cy+rr*" + dy + ");return 'ok'}catch(e){return 'ERR '+e.message}})()";

    // 优先直接驱动游戏摇杆组件；不行再退回旧的合成鼠标/触摸拖拽
    var first = evalJs("(function(){try{return window.__zzJoy?window.__zzJoy.move(" + vx + "," + vy + "):'ERR no joy'}catch(e){return 'ERR '+((e&&e.message)||e)}})()");
    var useJoy = !(first && String(first).indexOf("ERR") === 0);
    if (!useJoy) {
      var res = evalJs(down);
      if (String(res).indexOf("ERR") === 0) throw new Error(String(res));
    }
    var t0 = Date.now();
    return new Promise(function (resolve, reject) {
      (function tick() {
        if (state.stop) {
          if (useJoy) evalJs("(function(){try{window.__zzJoy&&window.__zzJoy.stop()}catch(e){}})()");
          else evalJs("(function(){try{window.__zzCmd.up()}catch(e){}})()");
          return reject(new Error("STOP"));
        }
        if (Date.now() - t0 >= secs * 1000) {
          if (useJoy) evalJs("(function(){try{window.__zzJoy&&window.__zzJoy.stop()}catch(e){}})()");
          else evalJs("(function(){try{window.__zzCmd.up()}catch(e){}})()");
          return resolve();
        }
        if (useJoy) {
          // 持续重新按住，避免被自动战斗或其它输入覆盖
          evalJs("(function(){try{window.__zzJoy&&window.__zzJoy.move(" + vx + "," + vy + ")}catch(e){}})()");
        } else {
          evalJs(move);
        }
        setTimeout(tick, useJoy ? 150 : 80);
      })();
    });
  }

  function cmdHome() {
    var cfg = mapCfg();
    var b = cfg.b || {};
    var rev = b.revive || {};
    var ct = rev.campTeleport || {};
    var rn = b.runtimeNames || {};
    var names = ct.campCoords || ["TCLA", "CLAT"];
    var holder = cfg.mc.holder || "VKXX";
    var core = cfg.mc.core || "ZRRU";
    var api = ct.api || rn.ZAVH || "ZAVH";
    var leave = rn.MEMK || "MEMK";
    // 优先和 exe 一样走主城地图传送 1,1；不行再退回营地坐标。
    try {
      var world = window[holder];
      var mapApi = cfg.mc.teleport || "LJCS";
      if (world && typeof world[mapApi] === "function") {
        world[mapApi](1, 1, function () {});
        return sleep(1200);
      }
    } catch (e) { /* fall through */ }
    var code = "(function(){try{var world=window['" + holder + "'];var core=world&&world['" + core + "'];" +
      "if(!world||!core)return 'ERR 游戏还没进地图';var spot=null;" +
      "var names=" + JSON.stringify(names) + ";" +
      "for(var i=0;i<names.length;i++){try{var fn=core[names[i]];if(typeof fn==='function'){var p=fn.call(core);" +
      "if(p&&isFinite(p.x)&&isFinite(p.y)){spot=p;break;}}}catch(e){}}" +
      "if(!spot)return 'ERR 读不到营地坐标';" +
      "try{if(typeof world['" + leave + "']==='function')world['" + leave + "']()}catch(e){}" +
      "if(typeof world['" + api + "']!=='function')return 'ERR 游戏没有传送入口（" + api + "）';" +
      "world['" + api + "'](spot.x,spot.y,true,function(){});return 'ok'}catch(e){return 'ERR '+e.message}})()";
    var res = evalJs(code);
    if (String(res).indexOf("ERR") === 0) throw new Error(String(res));
    return sleep(800);
  }

  function cmdTeleport(args) {
    if (args.length < 2) throw new Error("传送指令需要章节和地图，可选大陆，例如「传送(1,2)」或「传送(1,2,1)」");
    var chapter = Math.round(num(args, 0, "章节"));
    var section = Math.round(num(args, 1, "地图"));
    if (chapter < 1 || section < 1) throw new Error("传送的章节和地图必须是大于或等于 1 的整数");
    var continent = args.length > 2 && String(args[2]).trim() !== "" ? Math.round(num(args, 2, "大陆")) : 1;
    if (continent < 0) throw new Error("传送的大陆必须是大于或等于 0 的整数");
    var table = window.ZZ_TELEPORT || {};
    var prefix = chapter + "." + section + ".";
    var keys = Object.keys(table).filter(function (k) { return k.indexOf(prefix) === 0; }).sort();
    if (!keys.length) throw new Error("地图 " + chapter + "-" + section + " 还没收录传送点");
    var exact = prefix + continent;
    var pick = table[exact] || table[keys[0]];
    if (!pick) throw new Error("地图 " + chapter + "-" + section + " 传送点数据缺失");
    var cfg = mapCfg();
    var world = (cfg.mc.holder || "VKXX");
    var api = (cfg.mc.teleport || "LUSS");
    var code = "(function(){try{var w=window['" + world + "'];if(!w)return 'ERR 游戏还没进地图';" +
      "var f=w['" + api + "'];if(typeof f!=='function')return 'ERR 游戏没有传送入口';" +
      "f.call(w," + Number(pick.map_id) + "," + Number(pick.teleport_id || 0) +
      ",function(){});return 'ok'}catch(e){return 'ERR '+e.message}})()";
    var res = evalJs(code);
    if (String(res).indexOf("ERR") === 0) throw new Error(String(res));
    return sleep(900);
  }

  function cmdAutoJump(args) {
    if (args && args.length) throw new Error("跳一跳指令不接收参数，请使用「跳一跳()」");
    var res = evalJs(
      "(function(){try{var a=window.__zzAssist;" +
      "if(!a||!a.autoJumpStart)return JSON.stringify({ok:false,message:'运行时还没注入'});" +
      "return JSON.stringify(a.autoJumpStart({}));}" +
      "catch(e){return JSON.stringify({ok:false,message:String((e&&e.message)||e)})}})()"
    );
    var started = null;
    try { started = JSON.parse(res); } catch (e) { started = null; }
    if (!started || !started.ok) {
      throw new Error((started && started.message) || "跳一跳启动失败");
    }
    return new Promise(function (resolve, reject) {
      (function poll() {
        if (state.stop) {
          evalJs("window.__zzAssist&&window.__zzAssist.autoJumpStop&&window.__zzAssist.autoJumpStop()");
          return reject(new Error("STOP"));
        }
        var raw = evalJs(
          "(function(){try{var a=window.__zzAssist;" +
          "return a&&a.autoJumpState?JSON.stringify(a.autoJumpState()):'{}';}" +
          "catch(e){return '{}'}})()"
        );
        var st = null;
        try { st = JSON.parse(raw); } catch (e) { st = null; }
        if (!st) return setTimeout(poll, 500);
        if (st.error) return reject(new Error(st.error));
        if (!st.running) return resolve();
        setTimeout(poll, 500);
      })();
    });
  }

  function installCollectWatch() {
    try {
      var cfg = mapCfg(), b = cfg.b || {}, mc = cfg.mc || {}, ct = b.collect || {};
      var world = window[mc.holder || "VKXX"];
      var core = world && world[mc.core || "ZRRU"];
      if (!core) return "ERR 游戏还没进地图";
      var q = core[ct.queue || "YHST"];
      var holder = q && typeof q === "function" ? q.call(core) : null;
      var bus = holder && holder[ct.dispatch || "KCQB"];
      var entry = ct.entry || "PZQH";
      if (!bus || typeof bus[entry] !== "function") return "ERR 采集事件还没就绪";
      var WATCH_VERSION = 3;
      if (bus.__zzCollectHooked === true && bus.__zzCollectWatchVersion === WATCH_VERSION) return "ok";

      var gen = ct.serviceGen || "DYCU";
      var services = null;
      try {
        var pairs = [...System.entries()];
        for (var i = 0; i < pairs.length; i += 1) {
          var ex = pairs[i][1], bag = ex && ex[gen];
          if (bag && bag[mc.holder || "GCOA"] === world) { services = bag; break; }
        }
      } catch (e) { services = null; }
      var itemModule = services && services[ct.itemModule || "AHWN"];
      var parse = itemModule && itemModule[ct.dropParse || "TEHJ"];
      var attrKey = ct.attribute || "TKWM";
      var dropKey = ct.drops || "SZSN";
      var nameKey = ct.itemName || "FKAZ";
      var countKey = ct.itemCount || "SSYS";

      var log = window.__zzCollectLog = window.__zzCollectLog || [];
      if (typeof window.__zzCollectConsumed !== "number") window.__zzCollectConsumed = 0;
      function text(v) { return v == null ? "" : String(v); }
      function readDrops(unit) {
        var out = [];
        try {
          var attr = unit && unit[attrKey];
          var base = attr && attr[dropKey];
          if (!base || typeof base.length !== "number") return out;
          for (var i = 0; i < base.length; i += 1) {
            var raw = base[i], item = raw;
            try { if (parse) item = parse(raw); } catch (e) { item = raw; }
            var name = "";
            try { if (item && typeof item[nameKey] === "function") name = text(item[nameKey]()); } catch (e) {}
            if (!name) continue;
            var count = 0;
            try { if (item && typeof item[countKey] === "function") count = Number(item[countKey]()) || 0; } catch (e) {}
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
        try { id = Number(unit[ct.entityId || "CXKW"]) || 0; } catch (e) {}
        try { var attr = unit[attrKey]; type = Number(attr && attr[ct.collectType || "GKIJ"]) || 0; } catch (e) {}
        try { x = Math.round(Number(unit[mc.unit && mc.unit.x ? mc.unit.x : "MKCS"]) || 0); } catch (e) {}
        try { y = Math.round(Number(unit[mc.unit && mc.unit.y ? mc.unit.y : "FYYQ"]) || 0); } catch (e) {}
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
          var map = world[mc.scene || "STDU"];
          var cache = map && map[ct.rewardCache || "ICXC"];
          var fn = cache && cache[ct.extraDrops || "GUNK"];
          if (typeof fn !== "function") return out;
          var type = 0;
          try { type = unit[ct.unitType || "QNMZ"]; } catch (e) {}
          var extra = fn.call(cache, unit, type, Number(count));
          if (!extra || typeof extra.length !== "number") return out;
          for (var i = 0; i < extra.length; i += 1) {
            var raw = extra[i];
            try { if (raw && raw[ct.extraItem || "GMMR"] != null) raw = raw[ct.extraItem || "GMMR"]; } catch (e) {}
            var item = raw;
            try { if (parse) item = parse(raw); } catch (e) { item = raw; }
            var name = "";
            try { if (item && typeof item[nameKey] === "function") name = text(item[nameKey]()); } catch (e) {}
            if (!name) continue;
            var n = 0;
            try { if (item && typeof item[countKey] === "function") n = Number(item[countKey]()) || 0; } catch (e) {}
            out.push({ name: name, count: n });
          }
        } catch (e) {}
        return out;
      }
      function recordAction() {
        var now = Date.now();
        var last = log.length ? log[log.length - 1] : null;
        if (last && last.kind === "battle" && now - last.t < 1000) {
          last.t = now;
          return;
        }
        log.push({ t: now, kind: "battle", id: 0, type: 0, x: 0, y: 0, hero: true, drops: [] });
        if (log.length > 80) log.shift();
      }
      function wrapBus(name, handler) {
        var current = bus[name];
        var original = current && current.__zzCollectOriginal ? current.__zzCollectOriginal : current;
        if (typeof original !== "function") return;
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
        var payload = event[ct.eventContent || "AWDY"] || {};
        var unit = payload[ct.eventTarget || "YALQ"];
        var collector = payload[ct.eventCollector || "WTEB"];
        var isCollect = false;
        try {
          isCollect = unit && typeof unit[ct.isCollect || "FFCO"] === "function"
            ? !!unit[ct.isCollect || "FFCO"]() : false;
        } catch (e) {}
        if (!isCollect) return;
        var hero = false;
        try {
          hero = collector && typeof collector[ct.isHero || "GYQR"] === "function"
            ? !!collector[ct.isHero || "GYQR"]() : false;
        } catch (e) {}
        var id = "";
        try { id = String(unit[ct.entityId || "CXKW"] || ""); } catch (e) {}
        if (hero && id) actors[id] = Date.now();
        record("start", unit, hero);
      });

      wrapBus(ct.done || "IPDY", function (args) {
        var event = args[0] || {};
        var unit = null;
        try {
          var map = world[mc.scene || "STDU"];
          var table = map && map[ct.unitTable || "LTDS"];
          var row = table && table.call(map, event[ct.eventUnitId || "MCTA"]);
          unit = row && row[ct.unitEntity || "BSSG"];
        } catch (e) {}
        if (!unit) return;
        var isCollect = false;
        try {
          isCollect = typeof unit[ct.isCollect || "FFCO"] === "function"
            ? !!unit[ct.isCollect || "FFCO"]() : false;
        } catch (e) {}
        if (!isCollect) return;
        var id = "";
        try { id = String(unit[ct.entityId || "CXKW"] || ""); } catch (e) {}
        var hero = !!(id && actors[id] && Date.now() - actors[id] < 30000);
        if (id) delete actors[id];
        record("done", unit, hero, readExtraDrops(unit, event[ct.completionCount || "OXCG"]));
      });
      wrapBus(ct.battle || "PYRD", function (args) {
        var event = args[0] || {};
        var payload = event[ct.eventContent || "AWDY"] || {};
        var actor = payload[ct.battleActor || "BSSG"];
        var owner = payload[ct.battleOwner || "YPTT"];
        var target = payload[ct.battleTarget || "EPUO"];
        function hero(unit) {
          try {
            return unit && typeof unit[ct.isHero || "GYQR"] === "function" && !!unit[ct.isHero || "GYQR"]();
          } catch (e) { return false; }
        }
        var monster = false;
        try {
          monster = target && typeof target[ct.isMonster || "FYSR"] === "function"
            ? !!target[ct.isMonster || "FYSR"]() : false;
        } catch (e) {}
        if (monster && (hero(actor) || hero(owner))) recordAction();
      });

      bus.__zzCollectHooked = true;
      bus.__zzCollectWatchVersion = WATCH_VERSION;
      return "ok";
    } catch (e) { return "ERR " + ((e && e.message) || e); }
  }

  function ensureCollectWatch() {
    try {
      var result = installCollectWatch();
      if (typeof result === "string" && result.indexOf("ERR") === 0 && result !== state.collectWatchError) {
        state.collectWatchError = result;
      }
      return result;
    } catch (e) {
      return "ERR " + ((e && e.message) || e);
    }
  }

  function collectMatches(keyword, drops) {
    var names = [];
    (drops || []).forEach(function (drop) {
      var name = drop && drop.name ? String(drop.name).trim() : "";
      if (name) names.push(name);
    });
    if (!names.length) return false;
    if (keyword === "活动") {
      return names.some(function (name) {
        return !DAILY_DROP_WORDS.some(function (word) { return name.indexOf(word) >= 0; });
      });
    }
    var words = COLLECT_KEYWORDS[keyword] || [keyword];
    var keys = words.map(function (word) { return String(word).toLowerCase(); });
    return names.some(function (name) {
      var lower = name.toLowerCase();
      return keys.some(function (word) { return lower.indexOf(word) >= 0; });
    });
  }

  function playerPos() {
    var raw = evalJs("(function(){try{var m=window.__zzRun.MAPPING||{builds:{}};var builds=m.builds||{};var cur=m.current||Object.keys(builds)[0]||'';var b=builds[cur]||{};var mc=b.map||{};var w=window[mc.holder||'LNRV'];var v=w&&w[mc.scene||'WCPY'];var ctrl=mc.playerCtrl||'ZSQK';var posFn=mc.playerPos||'QFJJ';var c=v&&v[ctrl];var p=c&&typeof c[posFn]==='function'?c[posFn]():null;if(!p)return '';return JSON.stringify({x:Number(p.x),y:Number(p.y)})}catch(e){return ''}})()");
    try { return JSON.parse(raw); } catch (e) { return null; }
  }

  function assistSnapshot() {
    var raw = evalJs("(function(){try{var a=window.__zzAssist;return a&&a.snapshot?JSON.stringify(a.snapshot()):''}catch(e){return ''}})()");
    try { return JSON.parse(raw); } catch (e) { return null; }
  }

  function hourKeyNow() {
    var d = new Date();
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate())
      + " " + p(d.getHours());
  }

  /**
   * 金币上限必须放在游戏页里跑：快刷时工具页被切到后台，
   * 工具页的定时器可能被系统节流/暂停，靠它计数会漏掉上限。
   */
  function checkFastCap() {
    if (!state.running || !state.capEnabled || !(state.cap > 0)) return;
    var snap = assistSnapshot();
    var gold = snap && snap.map ? Number(snap.map.gold) : NaN;
    if (!isFinite(gold)) return;
    var hk = hourKeyNow();
    if (state.fastHourKey !== hk) {
      state.fastHourKey = hk;
      state.fastHourGold = 0;
      state.fastGoldLast = null;
    }
    if (state.fastGoldLast === null || !isFinite(Number(state.fastGoldLast))) {
      state.fastGoldLast = gold;
      return;
    }
    if (gold > state.fastGoldLast) {
      var gain = gold - state.fastGoldLast;
      state.fastGold += gain;
      state.fastHourGold += gain;
    }
    state.fastGoldLast = gold;
    if (state.fastHourGold >= state.cap) {
      state.capReached = true;
      state.error = "CAP";
      state.text = "本小时金币已达上限";
      state.running = false;
      state.stop = true;
      if (state.capTimer) {
        clearInterval(state.capTimer);
        state.capTimer = null;
      }
    }
  }

  function assistMonsters() {
    var raw = evalJs("(function(){try{var a=window.__zzAssist;return a&&a.monsters?JSON.stringify(a.monsters()):'[]'}catch(e){return '[]'}})()");
    try {
      var list = JSON.parse(raw);
      return Array.isArray(list) ? list : [];
    } catch (e) { return []; }
  }

  function findMonster(name) {
    var list = assistMonsters();
    var partial = null;
    for (var i = 0; i < list.length; i += 1) {
      var row = list[i];
      if (!row || typeof row !== "object") continue;
      var label = String(row.name || "");
      if (label === name) return row;
      if (!partial && name && label.indexOf(name) >= 0) partial = row;
    }
    return partial;
  }

  function distTo(pos, x, y) {
    if (!pos) return Infinity;
    var dx = Number(pos.x) - Number(x);
    var dy = Number(pos.y) - Number(y);
    return Math.sqrt(dx * dx + dy * dy);
  }

  async function gotoCoord(x, y) {
    var deadline = Date.now() + 12000;
    var stalled = 0;
    var last = playerPos();
    while (Date.now() < deadline) {
      if (state.stop) throw new Error("STOP");
      if (last && distTo(last, x, y) <= 280) return true;
      var raw = evalJs(
        "(function(){try{var a=window.__zzAssist;if(a&&a.set&&typeof a.set==='function')" +
        "return JSON.stringify(a.set('teleportNow',{x:" + Number(x) + ",y:" + Number(y) + "}));" +
        "return JSON.stringify({ok:false,message:'no teleportNow'})}catch(e){return JSON.stringify({ok:false,message:String(e)})}})()"
      );
      var info = null;
      try { info = JSON.parse(raw); } catch (e) { info = null; }
      if (!info || !info.ok) {
        evalJs(
          "(function(){try{window.__zzAssist&&window.__zzAssist.set&&window.__zzAssist.set('blinkTo'," +
          "{x:" + Number(x) + ",y:" + Number(y) + ",mode:'instant'});}catch(e){}})()"
        );
        await sleep(300);
        return distTo(playerPos(), x, y) <= 320;
      }
      // 游戏同步改位置：先立刻查，没变再 40ms 一次地等，别一上来就睡 220ms
      var moved = false;
      var pos = last;
      for (var k = 0; k < 8; k += 1) {
        pos = playerPos();
        if (distTo(pos, x, y) <= 280) return true;
        if (last && pos && distTo(pos, last.x, last.y) > 8) { moved = true; break; }
        await sleep(40);
      }
      if (!pos) { stalled += 1; } else if (last && distTo(pos, last.x, last.y) < 12) { stalled += 1; } else { stalled = 0; }
      last = pos || last;
      if (stalled >= 4) break;
      if (!moved) break;
    }
    return false;
  }

  async function waitCollectDone(keyword, since) {
    ensureCollectWatch();
    var deadline = Date.now() + COLLECT_MAX_WAIT_MS;
    while (Date.now() < deadline) {
      if (state.stop) throw new Error("STOP");
      var events = window.__zzCollectLog || [];
      for (var i = 0; i < events.length; i += 1) {
        var ev = events[i];
        if (!ev || !ev.hero) continue;
        if ((Number(ev.t) || 0) < since) continue;
        if (ev.kind !== "done") continue;
        if (collectMatches(keyword, ev.drops || [])) {
          return { ok: true, drops: ev.drops || [] };
        }
      }
      await sleep(250);
    }
    return { ok: false, drops: [] };
  }

  async function cmdCollectCoord(args) {
    var x = num(args, 0, "X 坐标");
    var y = num(args, 1, "Y 坐标");
    var keyword = args.length > 2 && String(args[2] || "").trim()
      ? String(args[2]).trim() : "活动";
    ensureCollectWatch();
    state.text = "瞬移到坐标 (" + Math.round(x) + "," + Math.round(y) + ")…";
    var ok = await gotoCoord(x, y);
    if (!ok) {
      state.text = "瞬移没到位（目标可能不可达）";
      return;
    }
    var since = Date.now();
    var result = await waitCollectDone(keyword, since);
    if (result.ok) {
      if (keyword === "木材" || keyword === "木头" || keyword === "木") state.fastWood += 1;
      if (keyword === "肉块" || keyword === "肉") state.fastMeat += 1;
      var names = [];
      (result.drops || []).slice(0, 4).forEach(function (drop) {
        if (!drop || !drop.name) return;
        var count = Number(drop.count) || 0;
        names.push(count > 0 ? String(drop.name) + "×" + count : String(drop.name));
      });
      state.text = "采到了：" + (names.join("、") || keyword);
    } else {
      state.text = "这个坐标没确认采到";
    }
    state.result = state.text;
  }

  async function cmdTeleport(args) {
    var x = num(args, 0, "X 坐标");
    var y = num(args, 1, "Y 坐标");
    state.text = "瞬移到 (" + Math.round(x) + "," + Math.round(y) + ")…";
    var ok = await gotoCoord(x, y);
    state.text = ok
      ? "已到达 (" + Math.round(x) + "," + Math.round(y) + ")"
      : "瞬移没到位（目标可能不可达）";
    state.result = state.text;
  }

  function cmdPos() {
    var p = playerPos();
    if (!p) { state.text = "读不到当前位置"; return; }
    state.text = "当前位置：(" + Math.round(p.x) + "," + Math.round(p.y) + ")";
    state.result = state.text;
  }

  function cmdGetCoord() {
    var p = playerPos();
    if (!p) { state.text = "读不到当前位置"; return; }
    state.text = "瞬移(" + Math.round(p.x) + "," + Math.round(p.y) + ")";
    state.result = state.text;
  }

  async function cmdOpenChest(args) {
    var count = args.length ? Math.max(1, Math.round(num(args, 0, "宝箱数量"))) : 1;
    var snap = assistSnapshot();
    if (!snap) { state.text = "自动宝箱还没就绪"; return; }
    var before = Number((snap.chest || {}).count) || 0;
    var raw = evalJs(
      "(function(){try{return JSON.stringify(window.__zzAssist.set('chest',{enabled:true,intervalMs:2000}))}" +
      "catch(e){return JSON.stringify({ok:false,message:String(e)})}})()"
    );
    var res = null;
    try { res = JSON.parse(raw); } catch (e) { res = null; }
    if (!res || !res.ok) {
      state.text = "开宝箱失败：" + ((res && res.message) || "未知原因");
      return;
    }
    var deadline = Date.now() + Math.max(15000, count * 10000);
    var opened = 0;
    try {
      while (Date.now() < deadline) {
        if (state.stop) throw new Error("STOP");
        await sleep(500);
        snap = assistSnapshot();
        if (!snap) continue;
        opened = (Number((snap.chest || {}).count) || 0) - before;
        if (opened >= count) break;
      }
    } finally {
      evalJs("(function(){try{window.__zzAssist.set('chest',false)}catch(e){}})()");
    }
    state.text = "开宝箱：" + opened + "/" + count;
    state.result = state.text;
  }

  async function cmdCollect(args) {
    var keyword = args && String(args[0] || "").trim() ? String(args[0]).trim() : "活动";
    ensureCollectWatch();
    if (state.recordCoords) {
      var p = playerPos();
      state.recordedCoords.push({ x: p ? p.x : 0, y: p ? p.y : 0, keyword: keyword });
      state.text = "记录坐标 (" + Math.round(p ? p.x : 0) + "," + Math.round(p ? p.y : 0) + ")，不采集";
      return;
    }
    state.text = "等游戏自己采集「" + keyword + "」…";

    var now = Date.now();
    var consumed = 0;
    try { consumed = Number(window.__zzCollectConsumed) || 0; } catch (e) {}
    var since = Math.max(consumed, now - COLLECT_LOOKBACK_MS);
    var deadline = now + COLLECT_MAX_WAIT_MS;
    var lastAction = now;
    var seen = Object.create(null);
    var matched = null;

    while (Date.now() < deadline) {
      if (state.stop) throw new Error("STOP");
      var events = window.__zzCollectLog || [];
      var doneMatched = false;
      for (var i = 0; i < events.length; i += 1) {
        var ev = events[i];
        if (!ev || typeof ev !== "object") continue;
        var t = Number(ev.t) || 0;
        if (t < since) continue;
        var key = t + ":" + ev.kind + ":" + ev.id + ":" + ev.x + ":" + ev.y;
        if (seen[key]) continue;
        seen[key] = 1;
        if (ev.hero) lastAction = Math.max(lastAction, t);
        if (collectMatches(keyword, ev.drops || [])) {
          matched = ev;
          if (ev.kind === "done") { doneMatched = true; break; }
        }
      }
      if (doneMatched) break;
      if (Date.now() - lastAction >= COLLECT_IDLE_MS) break;
      await sleep(300);
    }

    try { window.__zzCollectConsumed = Date.now(); } catch (e) {}
    if (matched) {
      if (keyword === "木材" || keyword === "木头" || keyword === "木") state.fastWood += 1;
      if (keyword === "肉块" || keyword === "肉") state.fastMeat += 1;
      var names = [];
      (matched.drops || []).slice(0, 4).forEach(function (drop) {
        if (!drop || !drop.name) return;
        var count = Number(drop.count) || 0;
        names.push(count > 0 ? String(drop.name) + "×" + count : String(drop.name));
      });
      state.text = "采到了：" + (names.join("、") || keyword);
    } else {
      state.text = "没有等到「" + keyword + "」采集（附近没有就继续）";
    }
    state.result = state.text;
  }

  function collectTarget(words, skip) {
    try {
      var m = window.__zzRun.MAPPING || { builds: {} };
      var b = (m.builds || {})[m.current] || {};
      var mc = b.map || {};
      var ct = b.collect || {};
      var holder = window[mc.holder || "LNRV"];
      var view = holder && holder[mc.scene || "WCPY"];
      var pCtrl = mc.playerCtrl || "ZSQK";
      var pPos = mc.playerPos || "QFJJ";
      var unitPoint = (mc.unit && mc.unit.point) || "VIXF";
      var unitPosFn = mc.unitPosMethod || "QFJJ";
      var player = view && view[pCtrl] && typeof view[pCtrl][pPos] === "function"
        ? view[pCtrl][pPos]() : null;
      var core = holder && holder[mc.core || "CYBM"];
      var mgr = core && typeof core[mc.manager || "IVCD"] === "function"
        ? core[mc.manager || "IVCD"]() : null;
      var units = mgr && typeof mgr[mc.container || "NNOO"] === "function"
        ? mgr[mc.container || "NNOO"]() : null;
      if (!player || !units) return null;
      var bosses = [];
      try {
        var allMonsters = window.__zzAssist && window.__zzAssist.monsters
          ? window.__zzAssist.monsters() : [];
        (allMonsters || []).forEach(function (m) {
          if (m && m.boss) bosses.push(m);
        });
      } catch (e) { bosses = []; }
      var services = null;
      try {
        var pairs = Array.from(System.entries());
        for (var i = 0; i < pairs.length; i += 1) {
          var ex = pairs[i][1];
          var bag = ex && ex[ct.serviceGen || "DYCU"];
          if (bag && bag[mc.holder || "GCOA"] === holder) { services = bag; break; }
        }
      } catch (e) { services = null; }
      var itemModule = services && services[ct.itemModule || "AHWN"];
      var parse = itemModule && itemModule[ct.dropParse || "TEHJ"];
      var attrKey = ct.attribute || "TKWM";
      var dropKey = ct.drops || "SZSN";
      var nameKey = ct.itemName || "FKAZ";
      function dropNames(u) {
        var out = [];
        try {
          var attr = u[attrKey];
          var base = attr && attr[dropKey];
          if (!base || typeof base.length !== "number") return out;
          for (var j = 0; j < base.length; j += 1) {
            var raw = base[j], item = raw;
            try { if (parse) item = parse(raw); } catch (e) { item = raw; }
            var nm = "";
            try {
              if (item && typeof item[nameKey] === "function") nm = String(item[nameKey]());
            } catch (e) { nm = ""; }
            if (nm) out.push(nm);
          }
        } catch (e) { /* ignore */ }
        return out;
      }
      var skipped = function (x, y) {
        for (var i = 0; i < (skip || []).length; i += 1) {
          if (Math.abs(skip[i][0] - x) < 3 && Math.abs(skip[i][1] - y) < 3) return true;
        }
        return false;
      };
      var best = null;
      units[mc.each || "FPHD"](function (_i, u) {
        if (!u) return false;
        var isC = false;
        try {
          isC = typeof u[ct.isCollect || "RSUX"] === "function" && !!u[ct.isCollect || "RSUX"]();
        } catch (e) { isC = false; }
        if (!isC) return false;
        var isH = false;
        try {
          isH = typeof u[ct.isHero || "JOJN"] === "function" && !!u[ct.isHero || "JOJN"]();
        } catch (e) { isH = false; }
        if (isH) return false;
        var q = null;
        try { q = typeof u[unitPosFn] === "function" ? u[unitPosFn]() : null; } catch (e) { q = null; }
        if (!q || !isFinite(q.x) || !isFinite(q.y)) q = { x: Number(u.ADUX), y: Number(u.WUZI) };
        if (!q || !isFinite(q.x) || !isFinite(q.y)) return false;
        if (skipped(q.x, q.y)) return false;
        for (var bi = 0; bi < bosses.length; bi += 1) {
          var bm = bosses[bi];
          if (Math.hypot(Number(bm.x) - q.x, Number(bm.y) - q.y) <= 500) return false;
        }
        var name = String((u[unitPoint] && u[unitPoint].name) || "");
        var names = [name].concat(dropNames(u));
        var ok = false;
        for (var w = 0; w < words.length; w += 1) {
          for (var z = 0; z < names.length; z += 1) {
            if (String(names[z]).indexOf(words[w]) >= 0) { ok = true; break; }
          }
          if (ok) break;
        }
        if (!ok) return false;
        var d = Math.hypot(q.x - player.x, q.y - player.y);
        if (!best || d < best.d) best = { x: q.x, y: q.y, d: d, name: name };
        return false;
      });
      return best;
    } catch (e) {
      return null;
    }
  }

  async function cmdCollectTeleport(args) {
    var keyword = args && String(args[0] || "").trim() ? String(args[0]).trim() : "木材";
    var words = COLLECT_KEYWORDS[keyword] || [keyword];
    var max = 20;
    var count = 0;
    var skip = [];
    var deadline = Date.now() + 300000;
    while (Date.now() < deadline && count < max) {
      if (state.stop) throw new Error("STOP");
      var target = collectTarget(words, skip);
      if (!target) {
        state.text = "附近没找到「" + keyword + "」采集物";
        break;
      }
      state.text = "瞬移采集「" + keyword + "」：" + (target.name || "") + "…";
      var ok = await gotoCoord(target.x, target.y);
      if (!ok) {
        skip.push([target.x, target.y]);
        continue;
      }
      var since = Date.now();
      var result = await waitCollectDone(keyword, since);
      skip.push([target.x, target.y]);
      if (result.ok) {
        count += 1;
        state.fastWood += 1;
        if (keyword === "肉块" || keyword === "肉") state.fastMeat += 1;
        state.text = "采到了：" + keyword + "（本轮 " + count + " 个）";
      }
    }
    state.text = "刷木本轮完成：" + count + " 个";
    state.result = state.text;
  }

  function assistProbe(name) {
    var raw = evalJs(
      "(function(){try{var a=window.__zzAssist;" +
      "if(!a||typeof a.monsterProbe!=='function')return '';" +
      "return JSON.stringify(a.monsterProbe(" + JSON.stringify(String(name)) + "));" +
      "}catch(e){return ''}})()"
    );
    if (!raw || String(raw).charAt(0) !== "{") return null;
    try {
      var info = JSON.parse(raw);
      return info && typeof info === "object" ? info : null;
    } catch (e) { return null; }
  }

  function assistMonsterCount() {
    var raw = evalJs(
      "(function(){try{var a=window.__zzAssist;" +
      "if(a&&typeof a.monsterCount==='function')return String(a.monsterCount());" +
      "if(!a||typeof a.monsters!=='function')return '-1';" +
      "return String((a.monsters()||[]).length);}catch(e){return '-1'}})()"
    );
    var n = parseInt(raw, 10);
    return isFinite(n) ? n : -1;
  }

  function drainMeat() {
    if (!state.fastMeatTrack) return;
    var events = window.__zzCollectLog || [];
    var seen = Number(state.meatSeen || 0);
    var newest = seen;
    var added = 0;
    for (var i = 0; i < events.length; i += 1) {
      var ev = events[i];
      if (!ev) continue;
      var t = Number(ev.t) || 0;
      if (t <= seen) continue;
      if (t > newest) newest = t;
      var drops = ev.drops || [];
      for (var j = 0; j < drops.length; j += 1) {
        var drop = drops[j];
        if (!drop) continue;
        var name = String(drop.name || "");
        if (name.indexOf("肉") < 0) continue;
        var count = Number(drop.count) || 1;
        added += Math.max(1, count);
      }
    }
    state.meatSeen = newest;
    state.fastMeat += added;
  }

  async function cmdKill(args) {
    var name = String((args && args[0]) || "").trim();
    if (!name) throw new Error("清怪指令需要怪物名，例如「清怪(树精长老)」");
    var timeout = args.length > 1 ? num(args, 1, "超时秒数") : 40;
    timeout = Math.max(5, Math.min(600, timeout));
    state.text = "闪现打「" + name + "」…";
    var deadline = Date.now() + timeout * 1000;
    var info = assistProbe(name);
    var legacy = !info || !!info.error;
    var target = null;
    if (legacy) {
      // 只等 0.6 秒：刷新地图后怪应该很快出现；已经死了的怪不要傻等
      for (var i = 0; i < 3; i += 1) {
        if (state.stop) throw new Error("STOP");
        target = findMonster(name);
        if (target) break;
        await sleep(200);
      }
      if (!target) {
        state.text = "没找到「" + name + "」（可能已经死了）";
        state.result = state.text;
        return;
      }
    } else {
      var seen = false;
      for (var j = 0; j < 4; j += 1) {
        if (state.stop) throw new Error("STOP");
        if (info && info.found) { seen = true; break; }
        await sleep(150);
        info = assistProbe(name);
        if (!info || info.error) { legacy = true; break; }
      }
      if (!legacy && !seen) {
        state.text = "没找到「" + name + "」（可能已经死了）";
        state.result = state.text;
        return;
      }
    }
    var lastTp = 0;
    while (Date.now() < deadline) {
      if (state.stop) throw new Error("STOP");
      if (legacy) {
        var found = findMonster(name);
        if (!found) {
          state.text = "「" + name + "」已死亡，下一只";
          state.result = state.text;
          return;
        }
        info = { found: true, x: found.x, y: found.y, hp: found.hp, px: null, py: null };
        var p = playerPos();
        if (p) { info.px = p.x; info.py = p.y; }
      } else {
        info = assistProbe(name);
        if (!info || info.error) { legacy = true; continue; }
        if (!info.found) {
          state.text = "「" + name + "」已死亡，下一只";
          state.result = state.text;
          return;
        }
      }
      // 死亡动画期间 dead 标记可能还没翻转，但 HP 已经归零
      if (info.hp !== null && info.hp !== undefined && Number(info.hp) <= 0) {
        state.text = "「" + name + "」HP 归零，下一只";
        state.result = state.text;
        return;
      }
      var tx = Number(info.x) || 0;
      var ty = Number(info.y) || 0;
      var pos = null;
      if (info.px !== null && info.px !== undefined
          && info.py !== null && info.py !== undefined) {
        pos = { x: Number(info.px), y: Number(info.py) };
      } else {
        pos = playerPos();
      }
      var dist = pos ? distTo(pos, tx, ty) : Infinity;
      var firstTp = lastTp === 0;
      var tooFar = dist > (firstTp ? 300 : 600);
      if (tooFar && Date.now() - lastTp > 700 && (tx || ty)) {
        await gotoCoord(tx, ty);
        lastTp = Date.now();
      }
      await sleep(legacy ? 150 : 80);
    }
    state.text = "「" + name + "」超时未死，先打下一只";
    state.result = state.text;
  }

  async function cmdReloadMap(args) {
    if (args && args.length) throw new Error("刷新地图指令不接收参数，请使用「刷新地图()」");
    state.text = "刷新地图（重进当前地图）…";
    var startJs =
      "window.__zzReloadPath='';window.__zzReloadResult=null;" +
      "(function(){try{var a=window.__zzAssist;" +
      "if(!a||typeof a.reloadMapNow!=='function'){window.__zzReloadResult='missing';return;}" +
      "a.reloadMapNow({restore:false,timeoutMs:9000}).then(function(r){" +
      "window.__zzReloadResult=(r?'ok':'fail')+'|'+(window.__zzReloadPath||'');}," +
      "function(e){window.__zzReloadResult='err:'+((e&&e.message)||e)});" +
      "}catch(e){window.__zzReloadResult='err:'+((e&&e.message)||e)}})();'started'";
    var lastResult = "";
    for (var attempt = 0; attempt < 3; attempt += 1) {
      if (state.stop) throw new Error("STOP");
      evalJs(startJs);
      var deadline = Date.now() + 20000;
      var result = "";
      while (Date.now() < deadline) {
        if (state.stop) throw new Error("STOP");
        result = String(evalJs("window.__zzReloadResult||''") || "");
        if (result) break;
        await sleep(100);
      }
      lastResult = result;
      var parts = String(result || "").split("|");
      var stateWord = parts[0] || "";
      var pathWord = parts[1] || "";
      var pathText = pathWord === "luss" ? "（LUSS）" : pathWord === "xiph" ? "（XIPH）" : "";
      if (stateWord === "ok") {
        state.text = "地图已刷新" + pathText + "，等待怪物重新加载…";
        for (var i = 0; i < 40; i += 1) {
          if (state.stop) throw new Error("STOP");
          if (assistMonsterCount() > 0) break;
          await sleep(100);
        }
        state.text = "地图刷新完成" + pathText;
        state.result = state.text;
        return;
      }
      if (stateWord === "missing") {
        state.text = "当前运行时没有刷新地图入口";
        state.result = state.text;
        return;
      }
      // 游戏有时回调失败但地图其实已经重载了：看到活怪就当成功
      if (assistMonsterCount() > 0) {
        state.text = "地图刷新完成";
        state.result = state.text;
        return;
      }
      if (attempt < 2 && (stateWord || attempt === 0)) {
        // 游戏拒绝（回调 false）就立刻重试；超时只再试一次
        state.text = "刷新地图未生效（" + (stateWord || "超时") + "），250ms 后重试…";
        await sleep(250);
        continue;
      }
      break;
    }
    if (lastResult && lastResult.indexOf("err") === 0) {
      state.text = "刷新地图失败：" + lastResult.slice(4);
    } else if (!lastResult) {
      state.text = "刷新地图超时";
    } else {
      state.text = "刷新地图未生效（" + lastResult + "）";
    }
    state.result = state.text;
  }

  async function runOne(step) {
    var n = step.name;
    if (n === "等待" || n === "延时" || n === "wait") return cmdWait(step.args);
    if (n === "停止" || n === "结束" || n === "stop") throw new Error("STOP");
    if (n === "点击" || n === "单击" || n === "click") return cmdClick(step.args);
    if (n === "滚轮" || n === "wheel") return cmdWheel(step.args);
    if (n === "移动" || n === "move") return cmdMove(step.args);
    if (n === "回城" || n === "home") return cmdHome();
    if (n === "传送" || n === "teleport") return cmdTeleport(step.args);
    if (n === "跳一跳" || n === "自动跳" || n === "jumpjump") return cmdAutoJump(step.args);
    if (n === "采集" || n === "collect") return cmdCollect(step.args);
    if (n === "刷木" || n === "采集瞬移" || n === "collecttp") return cmdCollectTeleport(step.args);
    if (n === "采集坐标" || n === "坐标采集" || n === "collecthere") return cmdCollectCoord(step.args);
    if (n === "取坐标" || n === "坐标" || n === "查坐标") return cmdGetCoord(step.args);
    if (n === "瞬移" || n === "闪现" || n === "tp") return cmdTeleport(step.args);
    if (n === "当前位置" || n === "我在哪" || n === "pos") return cmdPos(step.args);
    if (n === "开宝箱" || n === "开箱" || n === "chest") return cmdOpenChest(step.args);
    if (n === "清怪" || n === "打怪" || n === "击杀" || n === "kill") return cmdKill(step.args);
    if (n === "刷新地图" || n === "重进地图" || n === "换图" || n === "reload" || n === "refreshmap") {
      return cmdReloadMap(step.args);
    }
    if (n === "循环" || n === "重跑" || n === "loop" || n === "restart") {
      var loop = new Error("LOOP");
      loop.__loop = true;
      throw loop;
    }
    if (n === "跳转" || n === "jump") {
      var no = Number(step.args && step.args[0]);
      if (!isFinite(no) || no < 1) throw new Error("跳转的槽位编号必须是数字");
      var jump = new Error("JUMP");
      jump.__jump = Math.round(no);
      throw jump;
    }
    throw new Error("不认识的指令：" + n);
  }

  function snapshot() {
    try { drainMeat(); } catch (e) { /* ignore */ }
    return {
      running: state.running, step: state.step, total: state.total,
      text: state.text, error: state.error, name: state.name, slot: state.slot,
      recordedCoords: state.recordedCoords || [], result: state.result || "",
      fastWood: state.fastWood || 0,
      fastMeat: state.fastMeat || 0,
      fastGold: state.fastGold || 0,
      fastHourGold: state.fastHourGold || 0,
      capReached: !!state.capReached,
      cap: state.cap || 0
    };
  }

  function stop() {
    state.stop = true;
    state.running = false;
    if (state.capTimer) { clearInterval(state.capTimer); state.capTimer = null; }
    try { evalJs("(function(){try{window.__zzCmd.up()}catch(e){}})()"); } catch (e) { /* ignore */ }
  }

  function start(payload) {
    if (state.running) return { ok: false, message: "上一条还在跑" };
    var parsed;
    try { parsed = parseSlots(payload); } catch (e) {
      return { ok: false, message: (e && e.message) || String(e) };
    }
    var slots = parsed.slots;
    var slot = parsed.start;
    if (!slots[slot]) return { ok: false, message: "槽位 " + slot + " 是空的" };

    state.running = true;
    state.stop = false;
    state.error = "";
    state.slot = slot;
    state.step = 0;
    state.total = slots[slot].length;
    state.text = "";
    state.result = "";
    state.collectWatchError = "";
    state.recordCoords = !!(payload && typeof payload === 'object' && payload.recordCoords);
    state.recordedCoords = [];
    if (state.capTimer) { clearInterval(state.capTimer); state.capTimer = null; }
    state.capReached = false;
    state.fastGold = 0;
    state.fastGoldLast = null;
    if (payload && typeof payload === "object" && payload.fast) {
      state.fastWood = 0;
      state.fastMeat = 0;
      state.meatSeen = Date.now();
      state.fastMeatTrack = !!payload.meat;
      state.capEnabled = !!payload.capEnabled;
      state.cap = Number(payload.cap) || 0;
      state.fastHourGold = Number(payload.hourGold) || 0;
      state.fastHourKey = String(payload.hourKey || hourKeyNow());
      if (state.capEnabled && state.cap > 0) {
        state.capTimer = setInterval(checkFastCap, 1000);
      }
    } else {
      state.capEnabled = false;
      state.cap = 0;
      state.fastHourGold = 0;
      state.fastHourKey = hourKeyNow();
    }
    try { installCollectWatch(); window.__zzCollectConsumed = Date.now(); } catch (e) {}
    state.done = (async function () {
      try {
        var steps = slots[slot];
        var k = 0;
        var jumps = 0;
        while (true) {
          if (state.stop) throw new Error("STOP");
          if (k >= steps.length) break;
          state.step = k + 1;
          state.total = steps.length;
          state.text = steps[k].raw;
          ensureCollectWatch();
          try {
            await runOne(steps[k]);
          } catch (e) {
            if (e && e.__loop) {
              jumps += 1;
              if (jumps > 100000) throw new Error("循环次数超过 100000 次，可能有死循环");
              k = 0;
              state.step = 0;
              state.total = steps.length;
              state.text = "循环 → 当前槽位";
              continue;
            }
            if (e && e.__jump) {
              jumps += 1;
              if (jumps > 100000) throw new Error("跳转次数超过 100000 次，可能有死循环");
              var target = Number(e.__jump);
              if (!slots[target]) throw new Error("槽位 " + target + " 是空的");
              slot = target;
              steps = slots[slot];
              k = 0;
              state.slot = slot;
              state.total = steps.length;
              state.step = 0;
              state.text = "跳转 → 槽位 " + slot;
              continue;
            }
            throw e;
          }
          k += 1;
        }
        state.running = false;
        return { ok: true, message: "指令已跑完" };
      } catch (e) {
        state.running = false;
        var msg = (e && e.message) || String(e);
        if (msg === "STOP") return { ok: false, message: "已停止" };
        state.error = msg;
        return { ok: false, message: msg };
      }
    })();
    state.done.catch(function () {});
    state.done.then(function () {
      if (state.capTimer) { clearInterval(state.capTimer); state.capTimer = null; }
    }, function () {
      if (state.capTimer) { clearInterval(state.capTimer); state.capTimer = null; }
    });
    return { ok: true, message: "已开始" };
  }

  function run(content) {
    var result = start(content);
    if (!result.ok) return Promise.reject(new Error(result.message));
    return state.done;
  }

  var recordState = null;
  var recordLastT = 0;

  function recordPct(x, y) {
    return [
      Math.round(x / Math.max(1, window.innerWidth) * 10000) / 100,
      Math.round(y / Math.max(1, window.innerHeight) * 10000) / 100
    ];
  }

  function recordToLines(events) {
    var lines = [];
    (events || []).forEach(function (ev) {
      if (!ev || typeof ev !== "object") return;
      var t = Number(ev.t) || 0;
      if (recordLastT && t > recordLastT) {
        var delay = (t - recordLastT) / 1000;
        if (delay >= 0.05) lines.push("等待(" + delay.toFixed(2) + ")");
      }
      if (t) recordLastT = t;
      if (ev.kind === "click") {
        lines.push("点击(" + Number(ev.x || 0).toFixed(2) + "," + Number(ev.y || 0).toFixed(2) + ")");
      } else if (ev.kind === "move") {
        lines.push("移动(" + Number(ev.angle || 0).toFixed(1) + "," + Number(ev.seconds || 0).toFixed(2) + ")");
      }
    });
    return lines;
  }

  function recordStart() {
    if (recordState) return { ok: true };
    var rec = { events: [], down: null };
    recordState = rec;
    recordLastT = 0;
    function push(ev) { ev.t = Date.now(); rec.events.push(ev); }
    function onDown(e) {
      if (e.isTrusted === false) return;
      if (e.button !== undefined && e.button !== 0) return;
      var p = recordPct(e.clientX, e.clientY);
      rec.down = { x: p[0], y: p[1], angle: null, segT: Date.now(), moved: false };
    }
    function onMove(e) {
      var d = rec.down;
      if (!d) return;
      var p = recordPct(e.clientX, e.clientY);
      var total = Math.hypot(p[0] - d.x, p[1] - d.y);
      if (total > 0.6) d.moved = true;
      if (!d.moved) return;
      var angle = Math.atan2(p[0] - d.x, -(p[1] - d.y)) * 180 / Math.PI;
      angle = Math.round(((angle + 360) % 360) * 10) / 10;
      if (d.angle === null) {
        d.angle = angle;
        d.segT = Date.now();
        return;
      }
      var diff = Math.abs((((angle - d.angle + 180) % 360) + 360) % 360 - 180);
      var duration = (Date.now() - d.segT) / 1000;
      if (diff > 22 && duration >= 0.1) {
        push({ kind: "move", angle: d.angle, seconds: Math.round(duration * 100) / 100 });
        d.angle = angle;
        d.segT = Date.now();
      }
    }
    function onUp(e) {
      var d = rec.down;
      rec.down = null;
      if (!d) return;
      var p = recordPct(e.clientX, e.clientY);
      if (d.moved && d.angle !== null) {
        var duration = (Date.now() - d.segT) / 1000;
        if (duration >= 0.1) {
          push({ kind: "move", angle: d.angle, seconds: Math.round(duration * 100) / 100 });
          return;
        }
      }
      push({ kind: "click", x: p[0], y: p[1] });
    }
    rec.listeners = [
      ["pointerdown", onDown],
      ["pointermove", onMove],
      ["pointerup", onUp],
      ["pointercancel", onUp]
    ];
    rec.listeners.forEach(function (pair) { document.addEventListener(pair[0], pair[1], true); });
    rec.remove = function () {
      rec.listeners.forEach(function (pair) { document.removeEventListener(pair[0], pair[1], true); });
      recordState = null;
    };
    return { ok: true };
  }

  function recordPoll() {
    if (!recordState) return { lines: [] };
    return { lines: recordToLines(recordState.events.splice(0)) };
  }

  function recordStop() {
    if (!recordState) return { lines: [] };
    var rec = recordState;
    var events = rec.events.splice(0);
    rec.remove();
    return { lines: recordToLines(events) };
  }

  window.__zzRun = {
    v: 6, MAPPING: window.__zzRunMapping || { builds: {} },
    MOVE: window.__zzRunMove || {}, snapshot: snapshot,
    start: start, run: run, stop: stop,
    recordStart: recordStart, recordPoll: recordPoll, recordStop: recordStop
  };
})();
