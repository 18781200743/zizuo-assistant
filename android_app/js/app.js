/* 紫作助手 · 安卓版（HBuilder 5+ App）
 * 首页 → 打开游戏 / 功能页；游戏在独立 webview，本页通过 evalJS（+ plus.storage 兜底）通信。
 */
(function () {
  var GAME_URL = "https://mprogram.boomegg.cn/box/game/wx77200645d1c7f35f/h5?appid=wx77200645d1c7f35f&game_platform=h5";
  var POLL_MS = 800;

  var game = null;
  var injected = false;
  var injecting = false;
  var state = null;
  var emptyPolls = 0;
  var pollTimer = null;
  var pickTimer = null;
  var picked = null;
  var lastConfirm = 0;
  var build = "";
  var injectTries = 0;
  var floatView = null;
  var runnerSource = "";
  var runnerLoading = false;
  var runnerCallbacks = [];
  var revivePendingUntil = 0;
  var reviveFlashTimer = null;
  var clickTpOn = false;
  var rpcSeq = 0;

  // 屏幕常亮：挂机时不让手机自动息屏/锁屏。
  // 需要 manifest.json 里声明 Android 唤醒锁权限（正式打包才生效）。
  function keepAwake(on) {
    try {
      if (window.plus && plus.device && plus.device.setWakelock) {
        plus.device.setWakelock(on !== false);
      }
    } catch (e) { /* 基座/没权限时忽略 */ }
    // 第二层保险：新版 WebView 的屏幕唤醒锁（不支持就忽略）
    try {
      if (on !== false) {
        if (navigator.wakeLock && !window.__zzScreenLock) {
          navigator.wakeLock.request("screen").then(function (lock) {
            window.__zzScreenLock = lock;
            lock.addEventListener("release", function () { window.__zzScreenLock = null; });
          }).catch(function () {});
        }
      } else if (window.__zzScreenLock) {
        window.__zzScreenLock.release();
        window.__zzScreenLock = null;
      }
    } catch (e) { /* ignore */ }
  }

  function $(id) { return document.getElementById(id); }

  // 复制文本：优先用页面剪贴板，失败再退回 5+ 的剪贴板接口
  function copyText(text) {
    try {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.left = "-9999px";
      ta.style.top = "0";
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      var ok = document.execCommand("copy");
      document.body.removeChild(ta);
      if (ok) return true;
    } catch (e) { /* ignore */ }
    try {
      if (window.plus && plus.navigator && plus.navigator.setClipboard) {
        plus.navigator.setClipboard(text);
        return true;
      }
    } catch (e) { /* ignore */ }
    return false;
  }

  function showPage(id) {
    ["pageHome", "pageFunc", "list"].forEach(function (p) {
      var el = $(p);
      if (el) el.classList.toggle("active", p === id);
    });
  }

  function evalGame(code) {
    if (!game) return "";
    try {
      var r = game.evalJS(code);
      return r === null || r === undefined ? "" : String(r);
    } catch (e) {
      return "";
    }
  }

  function withAccess(name, next) {
    if (typeof next === "function") next();
  }

  function unquote(s) {
    if (!s) return "";
    s = String(s).trim();
    if (s.length >= 2 && s.charAt(0) === '"' && s.charAt(s.length - 1) === '"') {
      try { return JSON.parse(s); } catch (e) { return s.slice(1, -1); }
    }
    return s;
  }

  function setStatus(text, kind) {
    var el = $("status");
    if (el) {
      el.className = "status" + (kind ? " " + kind : "");
      el.textContent = text;
    }
    var home = $("homeStatus");
    if (home) home.textContent = text;
  }

  function setInfo(text) {
    var el = $("info");
    if (el) el.textContent = text;
  }

  // ---------- 打开 / 关闭游戏 ----------
  function openGame() {
    if (!game) {
      try {
        var oldGame = plus.webview.getWebviewById("zz_game");
        if (oldGame) oldGame.close();
      } catch (e) { /* ignore */ }
      game = plus.webview.create(GAME_URL, "zz_game", {
        top: "0px", bottom: "0px", left: "0px", right: "0px",
        bounce: "none", scalable: false
      });
      game.addEventListener("loaded", function () {
        // 游戏页重新加载后，之前注入的抽卡运行时也会没掉
        injected = false;
        injecting = false;
        gachaReady = false;
        gachaRunning = false;
        gachaSession = false;
        gachaEpoch += 1;
        if (gachaPollTimer) { clearTimeout(gachaPollTimer); gachaPollTimer = null; }
        gachaDebug = window.__zzGachaDebug = { loadedAt: Date.now() };
        setTimeout(inject, 600);
      }, false);
      setTimeout(inject, 2000);
    }
    try { game.setStyle({ zindex: 10 }); } catch (e) { /* ignore */ }
    lowerLaunch();
    game.show();
    showFloat();
    keepAwake(true);
    $("homeState").textContent = "已打开";
    setStatus("正在连接游戏…");
  }

  function floatStyle() {
    var sw = window.innerWidth || screen.width || 360;
    var size = 44;
    // 固定在右上角（状态栏下方、更多按钮上方），不再拖动
    return {
      top: "24px", left: String(Math.max(0, sw - size - 8)) + "px",
      width: size + "px", height: size + "px",
      background: "transparent", zindex: 999, bounce: "none", scalable: false
    };
  }

  function ensureFloat() {
    if (floatView) return floatView;
    // 清掉可能残留的旧悬浮窗，避免出现两个助手球
    try {
      var all = plus.webview.all() || [];
      for (var i = 0; i < all.length; i++) {
        var w = all[i];
        if (w && String(w.id || "") === "zz_float") {
          try { w.close(); } catch (e) { /* ignore */ }
        }
      }
    } catch (e) { /* ignore */ }
    try {
      floatView = plus.webview.create("float.html", "zz_float", floatStyle());
      try { floatView.setStyle(floatStyle()); } catch (e) { /* ignore */ }
    } catch (e) {
      floatView = null;
    }
    return floatView;
  }

  function showFloat() {
    var f = ensureFloat();
    if (f) {
      try { f.setStyle(floatStyle()); } catch (e) { /* ignore */ }
      try { f.show(); } catch (e) { /* ignore */ }
    }
  }

  function hideFloat() {
    if (floatView) {
      try { floatView.hide(); } catch (e) { /* ignore */ }
    }
    try {
      var f2 = plus.webview.getWebviewById("zz_float");
      if (f2) f2.hide();
    } catch (e) { /* ignore */ }
  }

  function cleanupStaleWebviews() {
    // HBuilderX 热重载/重复运行时，旧的悬浮球和游戏 webview 可能还留在原生层，
    // 会出现两个「助手」按钮，旧的挡住新的导致点不动。
    try {
      var all = plus.webview.all() || [];
      for (var i = 0; i < all.length; i++) {
        var w = all[i];
        var id = String((w && w.id) || "");
        if (id === "zz_float" || id === "zz_game") {
          try { w.close(); } catch (e) { /* ignore */ }
        }
      }
    } catch (e) { /* ignore */ }
    floatView = null;
    game = null;
    injected = false;
    injecting = false;
  }

  function lowerLaunch() {
    // 游戏显示时把主界面压到游戏下面，否则点「助手」后主界面会一直盖住游戏
    try {
      var launch = plus.webview.getLaunchWebview();
      if (launch) launch.setStyle({ zindex: 1 });
    } catch (e) { /* ignore */ }
  }

  function raiseLaunch() {
    try {
      var launch = plus.webview.getLaunchWebview();
      if (launch) {
        launch.setStyle({ zindex: 20 });
        launch.show();
      }
    } catch (e) { /* ignore */ }
  }

  // 运行命令组件放在 js/runner.js；启动时读进来，注入游戏 webview 里执行。
  function loadRunnerSource(done) {
    if (done) runnerCallbacks.push(done);
    if (runnerSource) {
      var ready = runnerCallbacks;
      runnerCallbacks = [];
      ready.forEach(function (fn) { try { fn(); } catch (e) { /* ignore */ } });
      return;
    }
    if (runnerLoading) return;
    runnerLoading = true;
    var finish = function () {
      runnerLoading = false;
      if (runnerSource && injected) injectRunner();
      var list = runnerCallbacks;
      runnerCallbacks = [];
      list.forEach(function (fn) { try { fn(); } catch (e) { /* ignore */ } });
    };
    try {
      var xhr = new XMLHttpRequest();
      xhr.open("GET", "js/runner.js", true);
      xhr.onreadystatechange = function () {
        if (xhr.readyState !== 4) return;
        if (xhr.status === 200 || xhr.status === 0) runnerSource = xhr.responseText || "";
        finish();
      };
      xhr.send();
    } catch (e) {
      finish();
    }
  }

  function currentRunMapping() {
    var source = window.ZZ_MAPPING || { builds: {} };
    var builds = source.builds || {};
    var name = build && builds[build] ? build : "";
    return { builds: builds, current: name };
  }

  function injectRunner() {
    if (!game || !injected || !runnerSource) return;
    var code = "(function(){try{" +
      "window.__zzRunMapping=" + JSON.stringify(currentRunMapping()) + ";" +
      "window.__zzRunMove={cx:50,cy:78,r:8};" +
      "window.ZZ_TELEPORT=" + JSON.stringify(window.ZZ_TELEPORT || {}) + ";" +
      runnerSource +
      "}catch(e){}})()";
    evalGame(code);
  }

  // 游戏里点悬浮球 → 弹出辅助面板
  window.zzOpenAssist = function () {
    // 先收掉悬浮球，否则它会盖在面板上吃掉点击
    hideFloat();
    try {
      // 先把游戏 webview 藏起来，保证点击落在面板上（不藏会点不动）
      if (game) game.hide();
      hideFloat();
      raiseLaunch();
    } catch (e) { /* ignore */ }
    hideFloat();
    showPage("pageFunc");
  };

  // 面板里的「返回」→ 回到游戏
  function backToGame() {
    if (game) {
      try { game.setStyle({ zindex: 10 }); } catch (e) { /* ignore */ }
      lowerLaunch();
      try { game.show(); } catch (e) { /* ignore */ }
      showFloat();
      return true;
    }
    return false;
  }

  function backToApp() {
    if (game) game.hide();
    hideFloat();
    raiseLaunch();
  }

  // ---------- 注入 + 轮询 ----------
  function detectBuild() {
    return unquote(evalGame(
      "(()=>{try{for(const r of performance.getEntriesByType('resource')){" +
      "const m=/mainScripts\\/index\\.([0-9a-z]+)\\.js/i.exec(r.name);if(m)return m[1];}}catch(e){}" +
      "return (window.__zzAssist&&window.__zzAssist.build)||'';})()"
    ));
  }

  function translateRuntime(js, b) {
    // runtime.js 和 PC RUNTIME_JS 一样用旧基线名，每个 build 都按 runtimeNames 翻译。
    var table = (window.ZZ_RENAMES && window.ZZ_RENAMES[b]) || {};
    Object.keys(table).sort(function (a, c) { return c.length - a.length; }).forEach(function (oldName) {
      var newName = table[oldName];
      if (!newName || newName === oldName) return;
      js = js.replace(new RegExp("\\b" + oldName + "\\b", "g"), newName);
    });
    return js;
  }

  function inject() {
    if (!game || injected || injecting) return;
    injecting = true;
    var b = detectBuild();
    if (!b) {
      // evalJS 拿不到返回值时，用 plus.storage 让游戏页自己把版本号写回来
      evalGame(
        "try{var m=(performance.getEntriesByType('resource').map(function(r){return r.name}).join('|'))" +
        ".match(/mainScripts\\/index\\.([0-9a-z]+)\\.js/);" +
        "plus.storage.setItem('zz_build',m?m[1]:'')}catch(e){}"
      );
      setTimeout(function () {
        var sb = "";
        try { sb = plus.storage.getItem("zz_build") || ""; } catch (e) { sb = ""; }
        injecting = false;
        if (sb) {
          doInject(sb);
          return;
        }
        injectTries += 1;
        if (injectTries >= 3) {
          // 实在读不到版本号：直接用映射里最新的版本先注入，
          // 运行时自己还会再检测一次真实版本。
          var allBuilds = (window.ZZ_MAPPING || {}).builds || {};
          var keys = Object.keys(allBuilds);
          if (keys.length) {
            // 按 note 里的日期取最新版本（对象 key 顺序对纯数字名字不稳定）
            keys.sort(function (a, c) {
              return String((allBuilds[a] || {}).note || "")
                .localeCompare(String((allBuilds[c] || {}).note || ""));
            });
            var latest = keys[keys.length - 1];
            setStatus("读不到游戏版本，先按最新版本注入（" + latest + "）…");
            doInject(latest);
            return;
          }
        }
        setStatus("等待游戏加载（进入登录/主界面后自动连接）… 第 " + injectTries + " 次");
        setTimeout(inject, 1800);
      }, 500);
      return;
    }
    injecting = false;
    doInject(b);
  }

  function doInject(b) {
    if (injected) return;
    if (!(window.ZZ_MAPPING && window.ZZ_MAPPING.builds && window.ZZ_MAPPING.builds[b])) {
      setStatus("游戏版本 " + b + " 未适配，请先更新字段映射", "error");
      return;
    }
    build = b;
    var js = translateRuntime(window.ZZ_RUNTIME || "", b);
    var mappingJson = JSON.stringify(window.ZZ_MAPPING || { builds: {} });
    var code =
      "try{window.__zzAssist&&(clearInterval(window.__zzAssist.__timer),clearInterval(window.__zzAssist.__redTimer));}catch(e){}" +
      "delete window.__zzAssist;" +
      "window.__zzAssistMapping=" + mappingJson + ";" +
      "window.__zzAssistStamp='android-app';" +
      "window.__zzAssistNextStamp='android-app';" +
      "window.__zzRpcHandle=" + String(handleGameRpc) + ";" +
      js;
    evalGame(code);
    // 兜底通道：让游戏页把状态写进 plus.storage（如果 plus 在远程页可用）
    evalGame(
      "(function(){try{if(window.__zzBridge)return;window.__zzBridge=1;" +
      "setInterval(function(){try{window.plus&&plus.storage.setItem('zz_state',JSON.stringify(window.__zzAssist.snapshot()));}catch(e){}" +
      "try{if(window.plus){var c=plus.storage.getItem('zz_cmd');if(c){var o=JSON.parse(c);" +
      "if(o&&o.at>(window.__zzCmdAt||0)){window.__zzCmdAt=o.at;window.__zzAssist.set(o.feature,o.value);}}}}catch(e){}" +
      "try{if(window.plus){var q=plus.storage.getItem('zz_rpc');if(q){var req=JSON.parse(q);" +
      "if(req&&req.id&&req.id!==window.__zzRpcId){window.__zzRpcId=req.id;" +
      "var out=window.__zzRpcHandle?window.__zzRpcHandle(req):{id:req.id,ok:false,error:'RPC未安装'};" +
      "plus.storage.setItem('zz_rpc_res',JSON.stringify(out));}}}}catch(e){}" +
      "},500);}catch(e){}})()"
    );
    injected = true;
    injectRunner();
    setStatus("已注入 · " + b + "，等待数据…", "ok");
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(poll, POLL_MS);
    setTimeout(poll, 500);
  }

  function poll() {
    if (!game || !injected) return;
    var raw = unquote(evalGame(
      "JSON.stringify(window.__zzAssist&&window.__zzAssist.snapshot?window.__zzAssist.snapshot():null)"
    ));
    if (!raw || raw === "null") {
      // 兜底：读 plus.storage 里游戏页写的数据
      try { raw = (plus.storage.getItem("zz_state") || ""); } catch (e) { raw = ""; }
      if (!raw || raw === "null") {
        emptyPolls += 1;
        if (emptyPolls === 5) setStatus("读不到游戏状态（evalJS 没返回，页面可能还没进主界面）", "bad");
        return;
      }
    }
    emptyPolls = 0;
    try { state = JSON.parse(raw); } catch (e) { return; }
    render();
  }

  function render() {
    if (!state) return;
    var ok = !!state.ready;
    setStatus(
      ok
        ? "已连接 · " + (state.build || build) + " · 红包 " + ((state.redPacket && state.redPacket.today) || 0) + " 个 / " + ((state.redPacket && state.redPacket.green) || 0) + " 绿钻"
        : "未就绪：" + (state.error || "等待进入游戏主界面"),
      ok ? "ok" : "bad"
    );

    var red = state.redPacket || {};
    var redStatusEl = $("redStatus");
    if (redStatusEl) {
      var redParts = [];
      if (red.today) redParts.push("今日已领 " + red.today + " 个红包 · " + (red.green || 0) + " 绿钻");
      if (red.reason) redParts.push(red.reason);
      redStatusEl.textContent = redParts.join(" · ") || "尚未开启";
    }
    var rv = state.revive || {};
    var mob = state.mob || {};
    var boss = state.boss || {};

    setOn("fRed", red.enabled, "开启");
    var reviveBtn = $("fRevive");
    if (reviveBtn && Date.now() >= revivePendingUntil) {
      reviveBtn.classList.toggle("on", !!rv.enabled);
      reviveBtn.textContent = rv.enabled ? "关闭" : "快速复活";
    }
    setOn("fMob", mob.enabled, "开启");
    setOn("fBoss", boss.enabled, "开启");
    var chest = state.chest || {};
    setOn("fChest", chest.enabled, "开启");
    var chestStatusEl = $("chestStatus");
    if (chestStatusEl) chestStatusEl.textContent = chest.reason || "尚未开启";
    var fog = state.fog || {};
    var fogBtn = $("fFog");
    if (fogBtn) {
      fogBtn.classList.toggle("on", !!fog.enabled);
      fogBtn.textContent = fog.enabled ? "恢复迷雾" : "解锁迷雾";
    }
    var combat = state.combat || {};
    setOn("fDmg", (combat.damage || {}).enabled, "开启");
    setOn("fShield", (combat.shield || {}).enabled, "开启");
    setOn("fCd", (combat.cooldown || {}).enabled, "开启");
    setOn("fVision", (combat.vision || {}).enabled, "应用");

    var bits = [];
    if (red.reason) bits.push("红包：" + red.reason);
    if (rv.reason) bits.push("复活：" + rv.reason);
    if (picked) bits.push("坐标：(" + picked[0] + ", " + picked[1] + ")");
    if (bits.length) setInfo(bits.join("　"));

    // 全灭确认框自动点（直接调面板的确定）
    var conf = rv.confirmAt;
    if (conf && conf.x && Date.now() - lastConfirm > 1500) {
      lastConfirm = Date.now();
      var cp = ((window.ZZ_MAPPING || {}).builds || {})[build] || {};
      cp = cp.confirmPopup || {};
      var cpCls = String(cp.className || "IHCJ").replace(/[^A-Za-z0-9_]/g, "");
      var cpFn = String(cp.confirmMethod || "SOET").replace(/[^A-Za-z0-9_]/g, "");
      evalGame("(()=>{try{const cc=window.cc;if(!cc||!cc.director)return '0';" +
        "const n=cc.find('Root/UIScene/UICanvas/Popup/ConfirmPopup', cc.director.getScene());if(!n)return '0';" +
        "for(const c of (n._components||[])){let cls='';try{cls=cc.js.getClassName(c)}catch(e){}" +
        "if(cls==='" + cpCls + "'){try{c['" + cpFn + "']();return '1'}catch(e){return '0'}}}return '0'}catch(e){return '0'}})()");
    }
  }

  function flashRevive(text) {
    var el = $("reviveInfo");
    if (!el) return;
    el.textContent = text;
    if (reviveFlashTimer) clearTimeout(reviveFlashTimer);
    reviveFlashTimer = setTimeout(function () { el.textContent = ""; }, 1600);
  }

  function setOn(id, on, label) {
    var el = $(id);
    if (!el) return;
    el.classList.toggle("on", !!on);
    el.textContent = label + (on ? " · 开" : "");
  }

  // ---------- 指令 ----------
  function send(feature, value) {
    var code = "JSON.stringify(window.__zzAssist&&window.__zzAssist.set?window.__zzAssist.set(" +
      JSON.stringify(feature) + "," + JSON.stringify(value) + "):{ok:false,message:'运行时未就绪'})";
    var raw = unquote(evalGame(code));
    try {
      plus.storage.setItem("zz_cmd", JSON.stringify({ feature: feature, value: value, at: Date.now() }));
    } catch (e) { /* ignore */ }
    var msg = "";
    try { msg = (JSON.parse(raw) || {}).message || ""; } catch (e) { msg = ""; }
    if (msg) setInfo(msg);
    return msg;
  }

  var GACHA_HEROES = [
    [84007, "敖丙", 6], [84008, "雅丽娜", 6], [84013, "乌瑟尔", 6], [84016, "卡卡西", 6],
    [84017, "达斯坦", 6], [84018, "杜康", 6], [85001, "李白", 6], [85002, "玛法里奥", 6],
    [82005, "莱特宁", 5], [83003, "王昭君", 5], [83027, "史矛革", 5], [83030, "卡尔", 5],
    [83031, "吉尔", 5], [84003, "亚瑟", 5], [84005, "缘壹", 5], [84009, "拉斐尔", 5],
    [84011, "谢必安", 5], [84014, "莉娜", 5], [84019, "甘道夫", 5]
  ];
  var gachaReady = false;
  var gachaRunning = false;
  var gachaSession = false;
  var gachaStartTs = 0;
  var gachaGoldBase = null;
  var gachaFragBase = null;
  var gachaCounters = {};
  var gachaPollTimer = null;
  var gachaPollBusy = false;
  var gachaEpoch = 0;
  var gachaStarting = false;
  var gachaTurbo = false;
  var gachaDebug = window.__zzGachaDebug = window.__zzGachaDebug || {};
  var GACHA_CHECK_KEY = "zz_gacha_checked";

  function gachaCheckedIds() {
    var ids = [];
    var boxes = document.querySelectorAll(".gHero");
    for (var i = 0; i < boxes.length; i++) {
      if (boxes[i].checked) ids.push(String(boxes[i].value));
    }
    return ids;
  }

  function gachaHeroIds() {
    return GACHA_HEROES.map(function (row) { return String(row[0]); });
  }

  function updateGachaCount() {
    var el = $("gCount");
    if (el) el.textContent = "最大倍数招募（已选 " + gachaCheckedIds().length + "）";
  }

  function saveGachaChecked() {
    try { localStorage.setItem(GACHA_CHECK_KEY, JSON.stringify(gachaCheckedIds())); } catch (e) { /* ignore */ }
    updateGachaCount();
  }

  function loadGachaChecked() {
    try {
      var arr = JSON.parse(localStorage.getItem(GACHA_CHECK_KEY) || "[]");
      return Array.isArray(arr) ? arr.map(String) : [];
    } catch (e) { return []; }
  }

  function setHeroCounters() {
    var cells = document.querySelectorAll("#gHeroes .hero");
    for (var i = 0; i < cells.length; i++) {
      var id = String(cells[i].getAttribute("data-id") || "");
      var cnt = cells[i].querySelector(".cnt");
      if (cnt) cnt.textContent = gachaCounters[id] || "0/0/0";
    }
  }

  function buildHeroList() {
    var box = $("gHeroes");
    if (!box) return;
    var checked = loadGachaChecked();
    box.innerHTML = "";
    GACHA_HEROES.forEach(function (row) {
      var id = String(row[0]);
      var item = document.createElement("label");
      item.className = "hero " + (row[2] >= 6 ? "red" : "gold");
      item.setAttribute("data-id", id);
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = id;
      cb.className = "gHero";
      cb.checked = checked.indexOf(id) >= 0;
      cb.onchange = saveGachaChecked;
      var name = document.createElement("span");
      name.className = "nm";
      name.textContent = row[1];
      var cnt = document.createElement("span");
      cnt.className = "cnt";
      cnt.textContent = gachaCounters[id] || "0/0/0";
      item.appendChild(cb);
      item.appendChild(name);
      item.appendChild(cnt);
      box.appendChild(item);
    });
    updateGachaCount();
  }

  function setAllGacha(value) {
    var boxes = document.querySelectorAll(".gHero");
    for (var i = 0; i < boxes.length; i++) boxes[i].checked = !!value;
    saveGachaChecked();
  }

  function reloadGachaHeroes() {
    gachaCounters = {};
    buildHeroList();
    setHeroCounters();
  }

  var gachaInjecting = false;
  var gachaWaiters = [];

  function finishGacha(ok, reason) {
    gachaInjecting = false;
    if (!ok) {
      gachaReady = false;
      setInfo(reason === "先点「打开游戏」" ? reason
        : "抽卡运行时注入失败" + (reason ? "：" + reason : "") + "，请重新打开游戏");
    }
    var list = gachaWaiters;
    gachaWaiters = [];
    list.forEach(function (fn) { try { fn(ok); } catch (e) { /* ignore */ } });
  }

  function ensureGacha(cb) {
    if (gachaReady) {
      if (cb) cb(true);
      return true;
    }
    if (cb) gachaWaiters.push(cb);
    if (gachaInjecting) return false;
    if (!game) {
      finishGacha(false, "先点「打开游戏」");
      return false;
    }
    var js = translateRuntime(window.ZZ_GACHA_RUNTIME || "", build);
    if (!js) {
      finishGacha(false, "抽卡运行时空了");
      return false;
    }
    var mapping = JSON.stringify(window.ZZ_MAPPING || { builds: {} });
    gachaInjecting = true;
    var tries = 0;
    // 游戏页可能还没加载完/刚切回来，注入会失败；多试几次，每次都重新注入
    (function attempt() {
      tries += 1;
      evalGame("delete window.__zzGacha;window.__zzGachaErr='';window.__zzGachaMapping=" + mapping + ";" +
        "try{(0,eval)(" + JSON.stringify(js) + ");}catch(e){window.__zzGachaErr=String((e&&e.message)||e)}");
      gameRpcJson("gachaReady", {}, function (res) {
        if (res && res.ok) {
          gachaReady = true;
          finishGacha(true, "");
          return;
        }
        if (tries < 8 && game) {
          setTimeout(attempt, 400);
          return;
        }
        finishGacha(false, (res && res.error) || "请先打开游戏并等状态变成「已连接」");
      });
    })();
    return false;
  }

  function gachaFormatCost(value) {
    var n = Math.max(0, Math.round(Number(value) || 0));
    return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  }

  function gachaFormatTime(secs) {
    secs = Math.max(0, Math.floor(secs || 0));
    var m = Math.floor(secs / 60);
    var s = secs % 60;
    return m + ":" + (s < 10 ? "0" + s : String(s));
  }

  function setGachaButton(running) {
    var btn = $("gStart");
    if (!btn) return;
    btn.textContent = running ? "停止" : "开始招募";
    btn.classList.toggle("stop", !!running);
  }

  function setGachaHint(text) {
    var el = $("gHint");
    if (el) el.textContent = text || "打开酒馆/招募界面，再点「开始招募」";
  }

  function resetGachaView() {
    gachaEpoch += 1;
    gachaSession = false;
    gachaStartTs = 0;
    gachaGoldBase = null;
    gachaFragBase = null;
    gachaCounters = {};
    ["gDraws", "gRed", "gCost", "gGreenStat"].forEach(function (id) {
      var el = $(id);
      if (el) el.textContent = "0";
    });
    var t = $("gTime");
    if (t) t.textContent = "0:00";
    setHeroCounters();
  }

  function clearGachaStats() {
    if (gachaRunning) {
      setGachaHint("先点「停止」再清空");
      return;
    }
    resetGachaView();
    setGachaHint("统计已清空");
  }

  function startGachaPoll() {
    gachaDebug.schedAt = Date.now();
    if (gachaPollTimer) clearTimeout(gachaPollTimer);
    gachaPollTimer = setTimeout(gachaPollOnce, 700);
  }

  function gachaPollOnce() {
    gachaPollTimer = null;
    gachaDebug.pollN = (gachaDebug.pollN || 0) + 1;
    gachaDebug.pollAt = Date.now();
    if (!gachaReady) return;
    if (gachaPollBusy) {
      gachaDebug.busySkip = (gachaDebug.busySkip || 0) + 1;
      gachaPollTimer = setTimeout(gachaPollOnce, 500);
      return;
    }
    gachaPollBusy = true;
    var epoch = gachaEpoch;
    gameRpcJson("gachaStats", { ids: gachaHeroIds() }, function (snap, error) {
      gachaPollBusy = false;
      gachaDebug.busy = false;
      gachaDebug.err = error || "";
      gachaDebug.resAt = Date.now();
      gachaDebug.resRunning = snap ? !!snap.running : null;
      gachaDebug.resDraws = snap && snap.stats ? (Number(snap.stats.draws) || 0) : null;
      gachaDebug.epochOk = epoch === gachaEpoch;
      if (epoch === gachaEpoch) {
        try { if (snap) renderGacha(snap); } catch (e) { gachaDebug.renderErr = String((e && e.message) || e); }
      }
      // 响应超时/游戏卡顿时不要停掉轮询，否则抽卡还在跑、统计却永远不动
      if (gachaRunning && !gachaPollTimer) startGachaPoll();
    }, 15000);
  }

  function renderGacha(snap) {
    if (!snap) return;
    var st = snap.stats || {};
    if (snap.running && !gachaSession) {
      gachaSession = true;
      if (!gachaStartTs) gachaStartTs = Date.now();
    }
    var wasRunning = gachaRunning;
    gachaRunning = !!snap.running;
    if (wasRunning && !gachaRunning) gachaEpoch += 1;
    gachaDebug.run = gachaRunning;
    gachaDebug.draws = st && st.draws !== undefined ? Number(st.draws) || 0 : null;

    if (gachaSession) {
      if (gachaGoldBase === null && typeof snap.gold === "number" && isFinite(snap.gold)) {
        gachaGoldBase = snap.gold;
      }
      var frags = snap.fragments;
      if (gachaFragBase === null && frags && typeof frags === "object" && Object.keys(frags).length) {
        gachaFragBase = {};
        Object.keys(frags).forEach(function (k) {
          gachaFragBase[String(k)] = Number(frags[k]) || 0;
        });
      }
      var counters = snap.counters || {};
      GACHA_HEROES.forEach(function (row) {
        var id = String(row[0]);
        var info = counters[id] || counters[row[0]] || {};
        var appear = Number(info.appear) || 0;
        var hit = Number(info.hit) || 0;
        var frag = 0;
        if (gachaFragBase && frags && frags[id] !== undefined && gachaFragBase[id] !== undefined) {
          frag = Math.max(0, (Number(frags[id]) || 0) - (Number(gachaFragBase[id]) || 0));
        }
        gachaCounters[id] = appear + "/" + hit + "/" + frag;
      });
      setHeroCounters();

      var draws = Number(st.draws) || 0;
      var reds;
      if (st.redAppear === undefined || st.redAppear === null) {
        reds = 0;
        (snap.records || []).forEach(function (r) {
          if (Number(r && r.quality) >= 6) reds += Number(r.count) || 0;
        });
      } else {
        reds = Number(st.redAppear) || 0;
      }
      var greens = Number(st.greenSpent) || 0;
      var cost = 0;
      if (gachaGoldBase !== null && typeof snap.gold === "number" && isFinite(snap.gold)) {
        cost = Math.max(0, gachaGoldBase - snap.gold);
      }
      var gd = $("gDraws"); if (gd) gd.textContent = String(draws);
      var gr = $("gRed"); if (gr) gr.textContent = String(reds);
      var gc = $("gCost"); if (gc) gc.textContent = gachaFormatCost(cost);
      var gg = $("gGreenStat"); if (gg) gg.textContent = String(greens);
      if (gachaRunning && gachaStartTs) {
        var gt = $("gTime");
        if (gt) gt.textContent = gachaFormatTime((Date.now() - gachaStartTs) / 1000);
      }
    }

    setGachaButton(gachaRunning);
    if (!gachaSession && !gachaRunning) {
      setGachaHint("打开酒馆/招募界面，再点「开始招募」");
    } else {
      var parts = [];
      if (snap.action) parts.push(String(snap.action));
      if (snap.stopReason && String(snap.stopReason) !== String(snap.action || "")) {
        parts.push(String(snap.stopReason));
      }
      if (!snap.ready && snap.stateReason) parts.push(String(snap.stateReason));
      if (parts.length) setGachaHint(parts.join(" | "));
      else if (!gachaRunning) setGachaHint("已停止");
    }

    if (gachaRunning) {
      if (!gachaPollTimer && !gachaPollBusy) startGachaPoll();
    } else if (gachaPollTimer) {
      clearTimeout(gachaPollTimer);
      gachaPollTimer = null;
    }
    gachaDebug.renderedAt = Date.now();
  }

  function gachaStats() {
    if (!gachaReady) {
      ensureGacha(function (ok) { if (ok) gachaStats(); });
      return;
    }
    var epoch = gachaEpoch;
    gachaDebug.manualAt = Date.now();
    gameRpcJson("gachaStats", { ids: gachaHeroIds() }, function (snap, error) {
      gachaDebug.manualErr = error || "";
      if (epoch === gachaEpoch) {
        try { renderGacha(snap); } catch (e) { gachaDebug.renderErr = String((e && e.message) || e); }
      }
    }, 15000);
  }

  function syncGachaTurboButton() {
    var el = $("gTurbo");
    if (!el) return;
    el.classList.toggle("on", gachaTurbo);
    el.textContent = gachaTurbo ? "极速：开" : "极速模式";
  }

  function loadGachaTurbo() {
    try {
      gachaTurbo = localStorage.getItem("zz_gacha_turbo") === "1";
      var saved = parseInt(localStorage.getItem("zz_gacha_delay") || "", 10);
      var delayEl = $("gDelay");
      if (delayEl) {
        if (isFinite(saved) && saved > 0) delayEl.value = String(saved);
        delayEl.min = gachaTurbo ? "20" : "300";
      }
    } catch (e) { /* ignore */ }
    syncGachaTurboButton();
  }

  function toggleGachaTurbo() {
    gachaTurbo = !gachaTurbo;
    var delayEl = $("gDelay");
    var delay = delayEl ? parseInt(delayEl.value || "0", 10) : 0;
    if (gachaTurbo && (!isFinite(delay) || delay <= 0 || delay > 300)) {
      delay = 50;
      if (delayEl) delayEl.value = "50";
    }
    if (delayEl) delayEl.min = gachaTurbo ? "20" : "300";
    try {
      localStorage.setItem("zz_gacha_turbo", gachaTurbo ? "1" : "0");
      localStorage.setItem("zz_gacha_delay", String(delay || (gachaTurbo ? 50 : 1200)));
    } catch (e) { /* ignore */ }
    syncGachaTurboButton();
    if ($("gHint")) {
      $("gHint").textContent = gachaTurbo
        ? "极速模式已开：约 " + (delay || 50) + "ms/次，注意风控"
        : "极速模式已关闭";
    }
  }

  function startGachaRun() {
    if (gachaRunning) {
      gachaEpoch += 1;
      gameRpcJson("gachaStop", {}, function () {
        gachaRunning = false;
        setGachaButton(false);
        setGachaHint("已停止");
        if (gachaPollTimer) {
          clearTimeout(gachaPollTimer);
          gachaPollTimer = null;
        }
      });
      return;
    }
    if (gachaStarting) return;
    if (!game) { setGachaHint("先点「打开游戏」"); return; }
    var targets = gachaCheckedIds();
    if (!targets.length) { setGachaHint("先勾选要保留的英雄"); return; }
    var delay = numVal("gDelay", gachaTurbo ? 50 : 1200);
    delay = gachaTurbo ? Math.max(20, delay) : Math.max(300, delay);
    try {
      localStorage.setItem("zz_gacha_turbo", gachaTurbo ? "1" : "0");
      localStorage.setItem("zz_gacha_delay", String(delay));
    } catch (e) { /* ignore */ }
    var opts = {
      targets: targets, keepQuality: 0,
      maxDraws: numVal("gMax", 0), delayMs: delay, turbo: gachaTurbo,
      refresh: false, maxGreen: numVal("gGreen", 0),
      maxBet: true, alwaysAbandon: true
    };
    saveGachaChecked();
    gachaStarting = true;
    setGachaHint("正在启动…");
    ensureGacha(function (ok) {
      if (!ok) { gachaStarting = false; return; }
      gameRpcJson("gachaStart", { opts: opts }, function (res, error) {
        gachaStarting = false;
        if (error || !res || !res.ok) {
          setGachaHint("开始失败：" + (error || (res && res.message) || "未知原因"));
          setGachaButton(false);
          return;
        }
        gachaEpoch += 1;
        gachaSession = true;
        gachaStartTs = Date.now();
        gachaGoldBase = (typeof res.gold === "number" && isFinite(res.gold)) ? res.gold : null;
        gachaFragBase = null;
        if (res.fragments && typeof res.fragments === "object" && Object.keys(res.fragments).length) {
          gachaFragBase = {};
          Object.keys(res.fragments).forEach(function (k) {
            gachaFragBase[String(k)] = Number(res.fragments[k]) || 0;
          });
        }
        gachaCounters = {};
        gachaRunning = true;
        setGachaButton(true);
        renderGacha(res);
        setGachaHint("已开始，读取招募面板…");
        startGachaPoll();
      });
    });
  }

  function numVal(id, fallback) {
    var el = $(id);
    var v = el ? Number(el.value) : NaN;
    if (!isFinite(v) || v < 0) return fallback;
    return v;
  }

  function toggleCombat(feature, onValue, offValue) {
    var item = (state && state.combat && state.combat[feature]) || null;
    var on = !!(item && item.enabled);
    send(feature, on ? offValue : onValue);
    setTimeout(poll, 200);
  }

  function toggle(feature) {
    var cur = state && state[feature] ? !!state[feature].enabled : false;
    send(feature, cur ? 0 : (feature === "boss" ? 3 : 1));
  }

  function startPick() {
    if (!game) { setInfo("先点「打开游戏」"); return; }
    setInfo("到游戏画面上点一下要记录的位置…");
    send("pickCoord", 1);
    if (pickTimer) clearInterval(pickTimer);
    var began = Date.now();
    var busy = false;
    pickTimer = setInterval(function () {
      if (busy) return;
      busy = true;
      gameRpcJson("pickState", {}, function (p, error) {
        busy = false;
        if (error) return;
        if (p && p.at && p.at >= began) {
          clearInterval(pickTimer);
          pickTimer = null;
          if (p.canceled) { setInfo("已取消"); return; }
          picked = [p.x, p.y];
          var text = "坐标 (" + p.x + ", " + p.y + ")";
          setInfo(text + "  已复制");
          copyText(String(p.x) + "," + String(p.y));
          return;
        }
        if (Date.now() - began > 60000) { clearInterval(pickTimer); pickTimer = null; }
      });
    }, 500);
  }

  function flyToPicked() {
    if (!picked) { setInfo("先点「取坐标」，再到画面上点一下"); return; }
    send("blinkTo", { x: picked[0], y: picked[1], mode: "instant" });
    setInfo("正在瞬移到 (" + picked[0] + ", " + picked[1] + ")…");
  }

  function copyText(text) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text);
        return;
      }
    } catch (e) { /* ignore */ }
    try {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
    } catch (e) { /* ignore */ }
  }

  // ---------- 怪物列表（PC 同款：刷新 -> 选中 -> 闪现） ----------
  var monsterRows = [];
  var selectedMonster = -1;

  function refreshMonsterList(retry) {
    gameRpcJson("monsters", {},
      function (all, error) {
        if (error || !all) {
          $("blinkInfo").textContent = "寻怪读取失败：" + (error || "无返回");
          return;
        }
        var filter = ($("blinkFilter") || {}).value || "all";
        var items = all.slice();
        if (filter === "boss") {
          items = items.filter(function (m) { return !!m.boss; });
        } else if (filter === "small") {
          items = items.filter(function (m) { return !m.boss; });
        }
        if (!items.length && !all.length && !retry) {
          $("blinkInfo").textContent = "正在读取附近怪物…";
          setTimeout(function () { refreshMonsterList(true); }, 600);
          return;
        }
        monsterRows = items;
        selectedMonster = -1;
        renderMonsterList();
        if (items.length) {
          var bossN = items.filter(function (m) { return !!m.boss; }).length;
          $("blinkInfo").textContent = "共 " + items.length + " 只"
            + (bossN ? "（BOSS " + bossN + " 只）" : "") + "，点一只选中再点「闪现」";
          return;
        }
        if (all.length) {
          // 读到了怪，只是被筛选条件滤掉：把名字列出来，别让人以为是没刷出来
          var names = all.slice(0, 12).map(function (m) {
            return (m.boss ? "★" : "") + (m.name || "怪");
          }).join("、");
          $("blinkInfo").textContent = filter === "boss"
            ? "全部里有 " + all.length + " 只怪，但都没被识别成 BOSS：" + names
            : "全部里有 " + all.length + " 只怪，筛选后为空：" + names;
          return;
        }
        gameRpcJson("probe", {},
          function (info, probeErr) {
            if (probeErr || !info) {
              $("blinkInfo").textContent = "寻怪读取失败：" + (probeErr || "无返回");
            } else if (info.error) {
              $("blinkInfo").textContent = "寻怪读取失败：" + info.error + "（等进入地图后再刷新）";
            } else if (!info.units) {
              $("blinkInfo").textContent = "地图单位还没加载，等进入地图后再刷新";
            } else if (!info.monsters) {
              if (info.dead) {
                $("blinkInfo").textContent = "附近没有活怪，已死亡 " + info.dead + " 只"
                  + ((info.deadNames || []).length ? "（" + info.deadNames.join("、") + "）" : "")
                  + "，等刷新后再试";
              } else {
                $("blinkInfo").textContent = "有 " + info.units + " 个单位，但都不是可寻路怪物（NPC/玩家/假人），去野外地图再刷新";
              }
            } else {
              $("blinkInfo").textContent = "有 " + info.monsters + " 只怪但列表为空，稍后再刷新"
                + ((info.names || []).length ? "（" + info.names.join("、") + "）" : "");
            }
          }
        );
      }
    );
  }

  function renderMonsterList() {
    var box = $("monsterList");
    if (!box) return;
    box.innerHTML = "";
    monsterRows.slice(0, 120).forEach(function (m, index) {
      var row = document.createElement("div");
      row.className = "item" + (m.boss ? " boss" : "") + (index === selectedMonster ? " sel" : "");
      var left = document.createElement("div");
      var hp = (m.hp !== null && m.maxHp) ? " · 血 " + fmtNum(m.hp) + "/" + fmtNum(m.maxHp) : "";
      var stats = (m.stats || []).map(function (s) {
        var label = s && (s.label || s.key);
        var text = s && (s.text !== undefined && s.text !== null ? s.text : s.value);
        return label ? (label + " " + text) : "";
      }).filter(function (x) { return !!x; }).join(" · ");
      left.innerHTML = '<div class="name">' + (m.boss ? "★ " : "") + escapeHtml(m.name || "怪") + "</div>" +
        '<div class="meta">' + Math.round(m.d || 0) + " 米" + hp + "</div>" +
        (stats ? '<div class="stats">' + escapeHtml(stats) + "</div>" : "");
      row.appendChild(left);
      row.onclick = function () {
        selectedMonster = index;
        renderMonsterList();
        $("blinkInfo").textContent = "已选中：" + (m.name || "怪") + "，点「闪现」";
      };
      box.appendChild(row);
    });
  }

  function blinkSelected() {
    if (selectedMonster < 0 || !monsterRows[selectedMonster]) {
      $("blinkInfo").textContent = "先点「刷新怪物」，再选中一只";
      return;
    }
    var m = monsterRows[selectedMonster];
    var mode = ($("blinkMode") || {}).value || "instant";
    send("blinkTo", { x: m.x, y: m.y, mode: mode });
    $("blinkInfo").textContent = (mode === "fly" ? "正在飞过去：" : "正在瞬移：") + (m.name || "怪");
  }

  function fmtNum(n) {
    n = Number(n) || 0;
    if (n >= 100000000) return (n / 100000000).toFixed(1) + "亿";
    if (n >= 10000) return (n / 10000).toFixed(1) + "万";
    return String(n);
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  // ---------- 绑定 ----------
  // ---------- 公会情报 / 公会迷宫 / 鼠标瞬移 ----------

  function gameJson(code) {
    var raw = unquote(evalGame(code));
    try { return JSON.parse(raw); } catch (e) { return null; }
  }

  // 远程游戏页的 evalJS 在 HBuilder 里拿不到返回值，改用 plus.storage 做请求/响应。
  // 游戏页只执行白名单动作，不使用 eval。
  function gameRpc(action, params, cb, timeoutMs) {
    var id = "r" + (++rpcSeq) + "_" + Date.now();
    var timer = null;
    var done = false;
    function finish(value, error) {
      if (done) return;
      done = true;
      if (timer) clearInterval(timer);
      cb(value, error || "");
    }
    try {
      plus.storage.setItem("zz_rpc", JSON.stringify({
        id: id, action: String(action), params: params || {}, at: Date.now()
      }));
    } catch (e) {
      finish(null, "存储不可用");
      return;
    }
    var tries = 0;
    var maxTries = Math.max(10, Math.ceil((Number(timeoutMs) || 5000) / 200));
    timer = setInterval(function () {
      tries += 1;
      var raw = null;
      try { raw = plus.storage.getItem("zz_rpc_res"); } catch (e) { raw = null; }
      if (raw) {
        var out = null;
        try { out = JSON.parse(raw); } catch (e) { out = null; }
        if (out && out.id === id) {
          try { plus.storage.removeItem("zz_rpc_res"); } catch (e) { /* ignore */ }
          if (out.ok) finish(out.value, "");
          else finish(null, out.error || "执行失败");
          return;
        }
      }
      if (tries >= maxTries) finish(null, "等待游戏响应超时");
    }, 200);
  }

  function gameRpcJson(action, params, cb, timeoutMs) {
    gameRpc(action, params, function (value, error) {
      if (error) { cb(null, error); return; }
      if (typeof value === "string") {
        try { cb(JSON.parse(value), ""); } catch (e) { cb(null, "返回格式异常"); }
      } else {
        cb(value, "");
      }
    }, timeoutMs);
  }

  // 注入到游戏页执行的白名单动作；必须自包含
  function handleGameRpc(req) {
    var out = { id: req && req.id, ok: false, value: null, error: "" };
    try {
      var a = window.__zzAssist;
      if (!a) throw new Error("运行时未注入");
      var p = (req && req.params) || {};
      var action = req && req.action;
      if (action === "monsters") {
        out.value = JSON.stringify(a.monsters());
      } else if (action === "snapshot") {
        out.value = JSON.stringify(a.snapshot());
      } else if (action === "clickTeleport") {
        out.value = JSON.stringify(a.clickTeleport(!!p.on));
      } else if (action === "plankStart") {
        out.value = JSON.stringify(a.autoJumpStart({}));
      } else if (action === "plankState") {
        out.value = JSON.stringify(a.autoJumpState());
      } else if (action === "plankStop") {
        if (a.autoJumpStop) a.autoJumpStop();
        out.value = JSON.stringify({ ok: true });
      } else if (action === "pickState") {
        out.value = JSON.stringify(window.__zzPick || null);
      } else if (action === "gachaReady") {
        out.value = JSON.stringify({
          ok: !!(window.__zzGacha && window.__zzGacha.start),
          version: (window.__zzGacha && window.__zzGacha.version) || 0,
          error: String(window.__zzGachaErr || "")
        });
      } else if (action === "gachaStats") {
        var gs = window.__zzGacha ? window.__zzGacha.snapshot() : null;
        if (gs) {
          var wantIds = Array.isArray(p.ids) ? p.ids : null;
          if (wantIds && gs.fragments) {
            var keepFrag = {};
            wantIds.forEach(function (id) {
              if (gs.fragments[id] !== undefined) keepFrag[id] = gs.fragments[id];
            });
            gs.fragments = keepFrag;
          }
          if (wantIds && gs.counters) {
            var keepCnt = {};
            wantIds.forEach(function (id) {
              if (gs.counters[id] !== undefined) keepCnt[id] = gs.counters[id];
            });
            gs.counters = keepCnt;
          }
          gs.candidates = [];
          if (gs.records) {
            gs.records = gs.records.map(function (r) {
              return { quality: r && r.quality, count: r && r.count };
            });
          }
        }
        out.value = JSON.stringify(gs);
      } else if (action === "gachaStart") {
        if (!window.__zzGacha || typeof window.__zzGacha.start !== "function") throw new Error("抽卡运行时未就绪");
        out.value = JSON.stringify(window.__zzGacha.start(p.opts || {}));
      } else if (action === "gachaStop") {
        if (window.__zzGacha && typeof window.__zzGacha.stop === "function") window.__zzGacha.stop();
        out.value = JSON.stringify({ ok: true });
      } else if (action === "runStart") {
        if (!window.__zzRun || typeof window.__zzRun.start !== "function") throw new Error("运行命令组件还没注入");
        out.value = JSON.stringify(window.__zzRun.start(p.payload || {}));
      } else if (action === "runStatus") {
        if (!window.__zzRun || typeof window.__zzRun.snapshot !== "function") throw new Error("运行命令组件还没注入");
        out.value = JSON.stringify(window.__zzRun.snapshot());
      } else if (action === "runStop") {
        if (window.__zzRun && typeof window.__zzRun.stop === "function") window.__zzRun.stop();
        out.value = JSON.stringify({ ok: true });
      } else if (action === "probe") {
        var probe;
        try {
          if (a && typeof a.monsterDiag === "function") {
            // 新运行时：按当前 build 的映射扫一遍，出错原因/死亡数量都能带回来
            probe = a.monsterDiag();
          } else {
            var G = window.GCOA;
            if (!G) probe = { error: "NO_GCOA" };
            else if (!G.QESF || !G.STDU) probe = { error: "NO_MAP" };
            else if (!G.VZZY) probe = { error: "NO_CORE" };
            else {
              var mg = G.VZZY.LSLA && G.VZZY.LSLA();
              var un = mg && mg.ICUU && mg.ICUU();
              if (!un || typeof un.VSJG !== "function") probe = { error: "NO_UNITS" };
              else {
                var n = 0, m = 0, names = [];
                un.VSJG(function (i, u) {
                  n += 1;
                  var isM = typeof u.FYSR === "function" ? u.FYSR() : true;
                  var dead = typeof u.KHGB === "function" ? u.KHGB() : false;
                  if (isM && !dead) {
                    m += 1;
                    if (names.length < 3) names.push((u.GUJG && u.GUJG.name) || ("cfg" + u.CXKW));
                  }
                });
                probe = { units: n, monsters: m, names: names };
              }
            }
          }
        } catch (cause) {
          probe = { error: String((cause && cause.message) || cause) };
        }
        out.value = JSON.stringify(probe);
      } else if (action === "treasureScan") {
        out.value = window.__zzTreasure
          ? window.__zzTreasure.scan()
          : JSON.stringify({ ok: false, error: "藏宝图运行时未注入" });
      } else if (action === "treasureProcess") {
        out.value = JSON.stringify({
          ret: window.__zzTreasure ? window.__zzTreasure.process(String(p.instanceId || "")) : "missing"
        });
      } else if (action === "treasureStatus") {
        out.value = window.__zzTreasure
          ? window.__zzTreasure.status()
          : JSON.stringify({ busy: false, phase: "error", error: "藏宝图运行时未注入", result: null });
      } else {
        throw new Error("未知操作");
      }
      out.ok = true;
    } catch (e) {
      out.error = String((e && e.message) || e);
    }
    return out;
  }

  function pctText(value) {
    var n = Number(value);
    return isFinite(n) ? n.toFixed(2) + "%" : "-";
  }

  // ---------- 极速快乐（快乐刷金 / 刷木） ----------
  var FAST_ROUTE = [
    ["树精长老", -2511, 3901],
    ["巨型蜘蛛", -5478, 4667],
    ["岩石巨像", -8677, 1828],
    ["火焰石像", -13571, 1372],
    ["疯牛魔王", -13422, -408],
    ["剧毒蝎王", -10645, -2546],
    ["独眼食人魔", -2815, 282],
    ["树精领主", -5897, -1790]
  ];
  var FAST_DEFAULT_NAMES = FAST_ROUTE.map(function (item) { return item[0]; });
  var FAST_SELECT_KEY = "zz_fast_monsters";
  var FAST_DAILY_KEY = "zz_fast_daily";
  var FAST_MODE_KEY = "zz_fast_mode";
  var FAST_MEAT_KEY = "zz_fast_meat_route";
  var fastSelected = loadFastSelected();
  var fastMonstersOpen = false;
  var fastRunning = false;
  var fastMode = "gold";
  var fastTimer = null;
  var fastGoldEarned = 0;
  var fastGoldLast = null;
  var fastWoodBase = 0;
  var fastWoodLast = 0;
  var fastMeatBase = 0;
  var fastMeatLast = 0;
  var fastDaily = loadFastDaily();
  var fastSaveAt = 0;
  var fastPollErrors = 0;
  var FAST_CAP_KEY = "zz_fast_cap";
  var FAST_TIMER_KEY = "zz_fast_timer";
  var fastResting = false;
  var fastRestartAt = 0;
  var fastStopAt = 0;
  var fastRestTimer = null;
  var fastElapsed = 0;
  var fastActiveAt = 0;

  function hourText() {
    var d = new Date();
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return todayText() + " " + p(d.getHours());
  }

  function fastActiveSeconds() {
    return fastElapsed + (fastActiveAt ? (Date.now() - fastActiveAt) / 1000 : 0);
  }

  function loadFastLimit() {
    var out = { capEnabled: true, cap: 12000, timerMinutes: 0 };
    try {
      var obj = JSON.parse(localStorage.getItem(FAST_CAP_KEY) || "null");
      if (obj && typeof obj === "object") {
        out.capEnabled = obj.enabled !== false;
        var cap = Number(obj.cap);
        if (isFinite(cap)) out.cap = Math.max(0, Math.min(100000000, Math.round(cap)));
      }
    } catch (e) { /* ignore */ }
    try {
      var t = Number(localStorage.getItem(FAST_TIMER_KEY));
      if (isFinite(t)) out.timerMinutes = Math.max(0, Math.min(4320, Math.round(t)));
    } catch (e) { /* ignore */ }
    return out;
  }

  function saveFastLimit(value) {
    try {
      localStorage.setItem(FAST_CAP_KEY, JSON.stringify({
        enabled: !!value.capEnabled,
        cap: Math.max(0, Math.min(100000000, Math.round(Number(value.cap) || 0)))
      }));
      localStorage.setItem(FAST_TIMER_KEY, String(
        Math.max(0, Math.min(4320, Math.round(Number(value.timerMinutes) || 0)))
      ));
    } catch (e) { /* ignore */ }
  }

  function currentFastLimit() {
    var enabled = true, cap = 12000, minutes = 0;
    var on = $("fastCapOn");
    if (on) enabled = !!on.checked;
    var c = $("fastCap");
    if (c) {
      var n = parseInt(c.value, 10);
      if (isFinite(n)) cap = n;
    }
    var h = $("fastTimerH");
    var m = $("fastTimerM");
    if (h && m) {
      var hh = parseInt(h.value, 10) || 0;
      var mm = parseInt(m.value, 10) || 0;
      minutes = hh * 60 + mm;
    }
    return {
      capEnabled: enabled,
      cap: Math.max(0, Math.min(100000000, cap)),
      timerMinutes: Math.max(0, Math.min(4320, minutes))
    };
  }

  function loadFastLimitToUi() {
    var value = loadFastLimit();
    if ($("fastCapOn")) $("fastCapOn").checked = !!value.capEnabled;
    if ($("fastCap")) $("fastCap").value = String(value.cap);
    if ($("fastTimerH")) $("fastTimerH").value = String(Math.floor(value.timerMinutes / 60));
    if ($("fastTimerM")) $("fastTimerM").value = String(value.timerMinutes % 60);
  }

  function onFastLimitChange() {
    var value = currentFastLimit();
    saveFastLimit(value);
    if ($("fastCap")) $("fastCap").value = String(value.cap);
    if ($("fastTimerH")) $("fastTimerH").value = String(Math.floor(value.timerMinutes / 60));
    if ($("fastTimerM")) $("fastTimerM").value = String(value.timerMinutes % 60);
  }

  function todayText() {
    var d = new Date();
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate());
  }

  function loadFastSelected() {
    try {
      var raw = localStorage.getItem(FAST_SELECT_KEY);
      if (!raw) return FAST_DEFAULT_NAMES.slice();
      var arr = JSON.parse(raw);
      if (!Array.isArray(arr)) return FAST_DEFAULT_NAMES.slice();
      var out = [];
      FAST_ROUTE.forEach(function (item) {
        if (arr.indexOf(item[0]) >= 0) out.push(item[0]);
      });
      return out;
    } catch (e) {
      return FAST_DEFAULT_NAMES.slice();
    }
  }

  function saveFastSelected() {
    try { localStorage.setItem(FAST_SELECT_KEY, JSON.stringify(fastSelected)); } catch (e) { /* ignore */ }
  }

  function loadFastDaily() {
    var today = todayText();
    var hour = hourText();
    try {
      var obj = JSON.parse(localStorage.getItem(FAST_DAILY_KEY) || "null");
      if (!obj || obj.date !== today) {
        return { date: today, gold: 0, wood: 0, meat: 0, hourKey: hour, hourGold: 0 };
      }
      var hourGold = 0;
      if (String(obj.hourKey || "") === hour) {
        hourGold = Math.max(0, Number(obj.hourGold) || 0);
      }
      return {
        date: today,
        gold: Math.max(0, Number(obj.gold) || 0),
        wood: Math.max(0, Number(obj.wood) || 0),
        meat: Math.max(0, Number(obj.meat) || 0),
        hourKey: hour,
        hourGold: hourGold
      };
    } catch (e) {
      return { date: today, gold: 0, wood: 0, meat: 0, hourKey: hour, hourGold: 0 };
    }
  }

  function saveFastDaily() {
    try { localStorage.setItem(FAST_DAILY_KEY, JSON.stringify(fastDaily)); } catch (e) { /* ignore */ }
  }

  function fmtAmount(value) {
    var n = Number(value) || 0;
    if (Math.abs(n) >= 100000000) return (n / 100000000).toFixed(2) + "亿";
    if (Math.abs(n) >= 10000) return (n / 10000).toFixed(2) + "万";
    return String(Math.round(n));
  }

  function renderFastMonsters() {
    var box = $("fastMonsterList");
    if (!box) return;
    box.innerHTML = "";
    FAST_ROUTE.forEach(function (item) {
      var name = item[0];
      var label = document.createElement("label");
      label.className = "fast-check";
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = fastSelected.indexOf(name) >= 0;
      cb.disabled = fastRunning || fastResting;
      cb.onchange = function () {
        if (cb.checked) {
          if (fastSelected.indexOf(name) < 0) fastSelected.push(name);
        } else {
          fastSelected = fastSelected.filter(function (n) { return n !== name; });
        }
        saveFastSelected();
        renderFastPickLabel();
      };
      var text = document.createElement("span");
      text.textContent = name;
      label.appendChild(cb);
      label.appendChild(text);
      box.appendChild(label);
    });
    box.classList.toggle("open", !!fastMonstersOpen);
  }

  function renderFastPickLabel() {
    var el = $("fastPickLabel");
    if (!el) return;
    var mode = ($("fastMode") && $("fastMode").value) || "gold";
    if (mode === "wood") {
      el.textContent = "刷木";
    } else if (mode === "meat") {
      el.textContent = "刷肉点位 " + fastMeatRouteLines().length + " 个";
    } else {
      el.textContent = "已选 " + fastSelected.length + " 只";
    }
  }

  function fastMeatRouteText() {
    var el = $("fastMeatRoute");
    var text = el ? String(el.value || "") : "";
    if (!text) {
      try { text = localStorage.getItem(FAST_MEAT_KEY) || ""; } catch (e) { /* ignore */ }
    }
    return text;
  }

  function saveFastMeatRoute() {
    var el = $("fastMeatRoute");
    if (!el) return;
    try { localStorage.setItem(FAST_MEAT_KEY, String(el.value || "")); } catch (e) { /* ignore */ }
  }

  function fastMeatRouteLines() {
    var text = fastMeatRouteText().replace(/，/g, ",").replace(/、/g, ",");
    return text.split(/\r?\n/).map(function (line) {
      return String(line || "").trim();
    }).filter(function (line) {
      return line && line.charAt(0) !== "#";
    });
  }

  function uiFastMode() {
    var el = $("fastMode");
    var value = el ? String(el.value || "") : "gold";
    return value === "meat" ? "meat" : value === "wood" ? "wood" : "gold";
  }

  function onFastModeChange() {
    var mode = uiFastMode();
    try { localStorage.setItem(FAST_MODE_KEY, mode); } catch (e) { /* ignore */ }
    var pick = $("fastPick");
    if (pick) {
      pick.disabled = mode !== "gold";
      pick.style.display = mode === "gold" ? "" : "none";
      if (pick.parentNode) pick.parentNode.classList.toggle("solo", mode !== "gold");
    }
    var countLabel = $("fastPickLabel");
    if (countLabel) countLabel.style.display = mode === "wood" ? "none" : "";
    var route = $("fastMeatRoute");
    if (route) {
      route.classList.toggle("open", mode === "meat");
      if (mode === "meat" && !String(route.value || "")) {
        try { route.value = localStorage.getItem(FAST_MEAT_KEY) || ""; } catch (e) { /* ignore */ }
      }
    }
    var capBox = $("fastCapBox");
    if (capBox) capBox.style.display = mode === "gold" ? "" : "none";
    if (mode !== "gold") {
      fastMonstersOpen = false;
      var box = $("fastMonsterList");
      if (box) box.classList.remove("open");
    }
    renderFastPickLabel();
    updateFastStats(0, 0, 0);
  }

  function loadFastMode() {
    var el = $("fastMode");
    if (!el) return;
    try {
      var mode = localStorage.getItem(FAST_MODE_KEY);
      if (mode === "wood" || mode === "gold") el.value = mode;
    } catch (e) { /* ignore */ }
    onFastModeChange();
  }

  function fastStatus(text) {
    var el = $("fastStatus");
    if (el) el.textContent = String(text || "");
  }

  function fastButton(running) {
    var btn = $("fastStart");
    if (!btn) return;
    btn.textContent = running ? "停止" : "开始";
    btn.classList.toggle("on", !!running);
  }

  function updateFastStats(gold, wood, meat) {
    var mode = (fastRunning || fastResting) ? fastMode : uiFastMode();
    var unit = mode === "wood" ? "木头" : mode === "meat" ? "肉块" : "金币";
    var sessionValue = mode === "wood"
      ? (Number(wood) || 0)
      : mode === "meat" ? (Number(meat) || 0) : (Number(gold) || 0);
    var todayValue = mode === "wood"
      ? (Number(fastDaily.wood) || 0)
      : mode === "meat" ? (Number(fastDaily.meat) || 0) : (Number(fastDaily.gold) || 0);
    var session = $("fastSession");
    if (session) {
      session.textContent = "本轮" + unit + " +" + Math.round(sessionValue);
    }
    var today = $("fastToday");
    if (today) {
      today.textContent = "今日" + unit + " +" + Math.round(todayValue);
    }
    var rate = $("fastRate");
    if (!rate) return;
    var elapsed = fastActiveSeconds();
    if (!fastActiveAt || elapsed < 10) {
      rate.textContent = "效率：计算中…（至少跑 10 秒）";
      return;
    }
    var value = sessionValue * 3600 / elapsed;
    rate.textContent = "效率：约 "
      + (mode === "gold" ? fmtAmount(Math.round(value)) : Math.round(value))
      + " " + unit + "/小时";
  }

  function buildFastScript(mode) {
    if (mode === "wood") {
      return "# 极速快乐·刷木\n刷木(木材)\n循环()";
    }
    if (mode === "meat") {
      var route = fastMeatRouteLines();
      if (!route.length) return "";
      var out = [
        "# 极速快乐·刷肉",
        "# 瞬移到刷新点 → 清怪 → 等肉块自动拾取；最后刷新地图再循环"
      ];
      route.forEach(function (line) {
        var parts = line.split(",");
        var name = "";
        var x = null;
        var y = null;
        if (parts.length >= 3) {
          name = String(parts[0] || "").trim();
          x = Number(parts[1]);
          y = Number(parts[2]);
          if (!isFinite(x) || !isFinite(y)) { x = null; y = null; }
        } else if (parts.length === 2) {
          var first = Number(parts[0]);
          var second = Number(parts[1]);
          if (isFinite(first) && isFinite(second)) {
            x = first;
            y = second;
          } else {
            name = String(parts[0] || "").trim();
          }
        } else if (parts.length === 1) {
          name = String(parts[0] || "").trim();
        }
        if (x !== null && y !== null) {
          out.push("瞬移(" + Math.round(x) + "," + Math.round(y) + ")");
        }
        if (name) {
          out.push("清怪(" + name + ")");
          out.push("等待(0.5)");
        } else if (x !== null && y !== null) {
          out.push("等待(1)");
        }
      });
      out.push("刷新地图()");
      out.push("循环()");
      return out.join("\n");
    }
    var lines = [
      "# 极速快乐·快乐刷金",
      "# 只打勾选的怪；打死立刻下一只，最后刷新地图再循环"
    ];
    FAST_ROUTE.forEach(function (item) {
      if (fastSelected.indexOf(item[0]) < 0) return;
      lines.push("瞬移(" + item[1] + "," + item[2] + ")");
      lines.push("清怪(" + item[0] + ")");
    });
    if (fastSelected.length === 0) return "";
    lines.push("刷新地图()");
    lines.push("循环()");
    return lines.join("\n");
  }

  function startFast(auto) {
    if (auto !== true) {
      if (fastRunning || fastResting) {
        stopFast();
        return;
      }
      onFastLimitChange();
    }
    if (!game) { fastStatus("先打开游戏"); return; }
    if (!injected) { fastStatus("游戏还没连上，等状态变成已注入再试"); return; }
    if (!build) { fastStatus("还没识别到游戏版本，请先进游戏主界面"); return; }
    var modeValue = $("fastMode") ? String($("fastMode").value || "") : "gold";
    var mode = modeValue === "meat" ? "meat" : modeValue === "wood" ? "wood" : "gold";
    fastMode = mode;
    if (mode === "gold" && fastSelected.length === 0) {
      fastStatus("先点「选择怪物」勾选至少一只怪");
      return;
    }
    if (mode === "meat") {
      saveFastMeatRoute();
      if (!fastMeatRouteLines().length) {
        fastStatus("先在「刷肉路线」里填怪物名（一行一个）");
        return;
      }
    }
    var content = buildFastScript(mode);
    if (!content) { fastStatus("没有可运行的脚本"); return; }
    var limit = loadFastLimit();
    var runDaily = loadFastDaily();
    var payload = {
      slots: { 1: content }, start: 1, fast: true, meat: mode === "meat",
      // 上限在游戏页里也要有：工具页切后台后定时器可能被系统暂停
      capEnabled: limit.capEnabled, cap: limit.cap,
      hourGold: Number(runDaily.hourGold) || 0,
      hourKey: String(runDaily.hourKey || hourText())
    };
    if (auto !== true) {
      var earlyDaily = loadFastDaily();
      if (mode === "gold" && limit.capEnabled && limit.cap > 0
          && (Number(earlyDaily.hourGold) || 0) >= limit.cap) {
        // 这个小时已经刷够了：直接休息，等下一个整点
        fastDaily = earlyDaily;
        fastRunning = false;
        fastResting = true;
        fastRestartAt = nextHourTs();
        fastElapsed = 0;
        fastActiveAt = 0;
        fastGoldEarned = 0;
        fastGoldLast = null;
        fastWoodBase = 0;
        fastWoodLast = 0;
        fastMeatBase = 0;
        fastMeatLast = 0;
        fastStopAt = limit.timerMinutes > 0
          ? Date.now() + limit.timerMinutes * 60000 : 0;
        fastButton(true);
        renderFastMonsters();
        updateFastStats(0, 0, 0);
        fastRestStatus(limit.cap);
        if (fastRestTimer) clearTimeout(fastRestTimer);
        fastRestTimer = setTimeout(fastRestPoll, 1000);
        return;
      }
    }

    fastRunning = true;
    fastResting = false;
    fastRestartAt = 0;
    fastPollErrors = 0;
    if (auto === true) {
      fastActiveAt = Date.now();
      fastDaily = runDaily;
      if (mode === "meat") { fastMeatBase = 0; fastMeatLast = 0; }
    } else {
      fastElapsed = 0;
      fastActiveAt = Date.now();
      fastGoldEarned = 0;
      fastGoldLast = null;
      fastWoodBase = 0;
      fastWoodLast = 0;
      fastMeatBase = 0;
      fastMeatLast = 0;
      fastSaveAt = 0;
      fastDaily = loadFastDaily();
      fastStopAt = limit.timerMinutes > 0 ? Date.now() + limit.timerMinutes * 60000 : 0;
      if (limit.timerMinutes > 0) {
        fastStatus("已设定 " + limit.timerMinutes + " 分钟后停止");
      }
    }
    if (fastRestTimer) { clearTimeout(fastRestTimer); fastRestTimer = null; }
    fastButton(true);
    fastStatus("正在启动…");
    renderFastMonsters();
    updateFastStats(fastGoldEarned, Math.max(0, fastWoodLast - fastWoodBase),
                    Math.max(0, fastMeatLast - fastMeatBase));
    if (fastTimer) { clearTimeout(fastTimer); fastTimer = null; }
    // 和运行命令一样：把游戏切到前台，否则隐藏的 webview 里瞬移/采集可能不生效
    if (game) backToGame();
    loadRunnerSource(function () {
      injectRunner();
      setTimeout(function () {
        gameRpcJson("runStart", { payload: payload }, function (res, err) {
          if (!fastRunning) return;
          if (err || !res || !res.ok) {
            fastRunning = false;
            if (auto === true) {
              fastResting = true;
              fastRestartAt = Date.now() + 30000;
              fastButton(true);
              fastStatus("自动继续失败，" + ((res && res.message) || err || "未知错误") + "；30 秒后重试");
              if (fastRestTimer) clearTimeout(fastRestTimer);
              fastRestTimer = setTimeout(fastRestPoll, 1000);
            } else {
              fastButton(false);
              fastStatus((res && res.message) || err || "启动失败");
            }
            renderFastMonsters();
            return;
          }
          fastStatus("运行中…");
          fastPoll();
        }, 6000);
      }, 400);
    });
  }

  function stopFast() {
    if (!fastRunning && !fastResting) return;
    if (fastResting) {
      fastElapsed = fastActiveSeconds();
      fastActiveAt = 0;
    }
    fastRunning = false;
    fastResting = false;
    fastRestartAt = 0;
    fastStopAt = 0;
    if (fastTimer) { clearTimeout(fastTimer); fastTimer = null; }
    if (fastRestTimer) { clearTimeout(fastRestTimer); fastRestTimer = null; }
    gameRpcJson("runStop", {}, function () { /* ignore */ });
    fastButton(false);
    fastStatus("已停止");
    renderFastMonsters();
    saveFastDaily();
  }

  function nextHourTs() {
    var d = new Date();
    return new Date(
      d.getFullYear(), d.getMonth(), d.getDate(), d.getHours() + 1, 0, 2, 0
    ).getTime();
  }

  function fastRestStatus(cap) {
    var left = Math.max(0, Math.round((fastRestartAt - Date.now()) / 1000));
    fastStatus(
      "本小时已达上限 " + fmtAmount(cap) + " 金币，休息中；"
      + Math.floor(left / 60) + " 分 " + (left % 60) + " 秒后自动继续（点停止可取消）"
    );
  }

  function enterFastRest(cap) {
    fastElapsed = fastActiveSeconds();
    fastActiveAt = 0;
    fastRunning = false;
    fastResting = true;
    fastRestartAt = nextHourTs();
    if (fastTimer) { clearTimeout(fastTimer); fastTimer = null; }
    gameRpcJson("runStop", {}, function () { /* ignore */ });
    fastButton(true);
    renderFastMonsters();
    saveFastDaily();
    fastRestStatus(cap);
    if (fastRestTimer) clearTimeout(fastRestTimer);
    fastRestTimer = setTimeout(fastRestPoll, 1000);
  }

  function fastRestPoll() {
    if (!fastResting) return;
    if (fastStopAt && Date.now() >= fastStopAt) {
      stopFast();
      fastStatus("定时到点，已停止");
      return;
    }
    if (Date.now() >= fastRestartAt) {
      if (fastRestTimer) { clearTimeout(fastRestTimer); fastRestTimer = null; }
      fastResting = false;
      startFast(true);
      return;
    }
    fastRestStatus(Number((loadFastLimit() || {}).cap) || 0);
    fastRestTimer = setTimeout(fastRestPoll, 1000);
  }

  function fastPoll() {
    if (!fastRunning) return;
    if (fastStopAt && Date.now() >= fastStopAt) {
      stopFast();
      fastStatus("定时到点，已停止");
      return;
    }
    gameRpcJson("runStatus", {}, function (st, err) {
      if (!fastRunning) return;
      if (err || !st) {
        fastPollErrors += 1;
        if (fastPollErrors >= 5) {
          fastRunning = false;
          fastButton(false);
          fastStatus("已断开，已停止");
          renderFastMonsters();
          saveFastDaily();
          return;
        }
        fastTimer = setTimeout(fastPoll, 800);
        return;
      }
      fastPollErrors = 0;
      var today = todayText();
      var hourKey = hourText();
      if (!fastDaily || fastDaily.date !== today) {
        fastDaily = { date: today, gold: 0, wood: 0, meat: 0, hourKey: hourKey, hourGold: 0 };
      } else if (String(fastDaily.hourKey || "") !== hourKey) {
        fastDaily.hourKey = hourKey;
        fastDaily.hourGold = 0;
      }
      var gold = state && state.map ? Number(state.map.gold) : NaN;
      if (isFinite(gold)) {
        if (fastGoldLast === null) fastGoldLast = gold;
        else if (gold > fastGoldLast) {
          var gain = gold - fastGoldLast;
          fastGoldEarned += gain;
          fastDaily.gold += gain;
          fastDaily.hourGold = (Number(fastDaily.hourGold) || 0) + gain;
          fastGoldLast = gold;
        } else {
          fastGoldLast = gold;
        }
      }
      var wood = Number(st.fastWood) || 0;
      if (wood > fastWoodLast) {
        fastDaily.wood += wood - fastWoodLast;
        fastWoodLast = wood;
      }
      var woodEarned = Math.max(0, wood - fastWoodBase);
      var meat = Number(st.fastMeat) || 0;
      if (meat > fastMeatLast) {
        fastDaily.meat = (Number(fastDaily.meat) || 0) + (meat - fastMeatLast);
        fastMeatLast = meat;
      }
      var meatEarned = Math.max(0, meat - fastMeatBase);
      // 游戏页里的运行时也在记同一份金币；工具页被切后台时以它为准，避免漏计数
      if (st.fastGold !== undefined) {
        fastGoldEarned = Math.max(fastGoldEarned, Number(st.fastGold) || 0);
      }
      if (st.fastHourGold !== undefined) {
        fastDaily.hourGold = Math.max(
          Number(fastDaily.hourGold) || 0, Number(st.fastHourGold) || 0
        );
      }
      updateFastStats(fastGoldEarned, woodEarned, meatEarned);
      if (Date.now() - fastSaveAt >= 5000) {
        fastSaveAt = Date.now();
        saveFastDaily();
      }
      var limit = loadFastLimit();
      if (st.capReached) {
        fastDaily.hourGold = Math.max(
          Number(fastDaily.hourGold) || 0, Number(st.fastHourGold) || 0, limit.cap
        );
        saveFastDaily();
        enterFastRest(limit.cap);
        return;
      }
      if (!st.running) {
        fastRunning = false;
        fastButton(false);
        fastStatus(st.error ? ("已停止：" + st.error) : "已停止");
        renderFastMonsters();
        saveFastDaily();
        return;
      }
      var modeLabel = fastMode === "meat" ? "刷肉" : fastMode === "wood" ? "刷木" : "快乐刷金";
      var statusText = "运行中：" + modeLabel;
      var capOn = fastMode === "gold" && limit.capEnabled && limit.cap > 0;
      if (capOn) {
        statusText += " · 本小时 " + fmtAmount(Number(fastDaily.hourGold) || 0)
          + "/" + fmtAmount(limit.cap) + " 金币";
      }
      if (fastMode === "meat") {
        statusText += " · 肉块 " + fmtAmount(Number(fastDaily.meat) || 0);
      } else if (fastMode === "wood") {
        statusText += " · 木头 " + fmtAmount(Number(fastDaily.wood) || 0);
      }
      if (fastStopAt) {
        var left = Math.max(0, Math.round((fastStopAt - Date.now()) / 1000));
        statusText += " · 定时剩 " + Math.floor(left / 60) + ":"
          + (left % 60 < 10 ? "0" : "") + (left % 60);
      }
      fastStatus(statusText);
      if (capOn && (Number(fastDaily.hourGold) || 0) >= limit.cap) {
        enterFastRest(limit.cap);
        return;
      }
      fastTimer = setTimeout(fastPoll, 500);
    }, 4000);
  }

  function showFeature(key) {
    var features = [
      ["fast", "fastPanel", "playFast"],
      ["plank", "plankPanel", "playPlank"],
      ["treasure", "treasurePanel", "playTreasure"]
    ];
    features.forEach(function (item) {
      var name = item[0];
      var panel = $(item[1]);
      var button = $(item[2]);
      if (panel) panel.classList.toggle("open", name === key);
      if (button) button.classList.toggle("sel", name === key);
      if (panel && name === key) {
        setTimeout(function () {
          try { panel.scrollIntoView({ behavior: "smooth", block: "start" }); } catch (e) {
            try { panel.scrollIntoView(); } catch (e2) { /* ignore */ }
          }
        }, 80);
      }
    });
  }

  var plankRunning = false;
  var plankTimer = null;

  // ---------- 藏宝图 ----------
  var treasureRunning = false;
  var treasureStopFlag = false;

  function treasureStatus(text) {
    var el = $("treasureStatus");
    if (el) el.textContent = String(text || "");
  }

  function treasureLog(text) {
    var el = $("treasureLog");
    if (!el) return;
    var line = document.createElement("div");
    line.textContent = String(text || "");
    el.appendChild(line);
    while (el.childNodes.length > 400) el.removeChild(el.firstChild);
    el.scrollTop = el.scrollHeight;
  }

  // 和 PC 的 app/treasure_script.py 同一套归一化：去富文本标签 / 「线索：」前缀 / 空白，全角转半角
  function treasureNormalize(text) {
    var value = String(text == null ? "" : text);
    try { value = value.normalize("NFKC"); } catch (e) { /* ignore */ }
    value = value.replace(/<[^>]*>/g, "");
    value = value.replace(/^\s*线索\s*[:：]\s*/, "");
    value = value.replace(/\s+/g, "");
    return value.trim();
  }

  function treasureRoutes() {
    var data = window.ZZ_TREASURE || {};
    return Array.isArray(data.routes) ? data.routes : [];
  }

  function treasureMatch(clue) {
    var hay = treasureNormalize(clue);
    if (!hay) return null;
    var best = null;
    treasureRoutes().forEach(function (route) {
      var kw = treasureNormalize(route && route.keyword);
      if (!kw) return;
      if (hay.indexOf(kw) >= 0 || kw.indexOf(hay) >= 0) {
        if (!best || kw.length > treasureNormalize(best.keyword).length) best = route;
      }
    });
    return best;
  }

  function treasureInject() {
    var data = window.ZZ_TREASURE || {};
    if (!data.runtime) return false;
    evalGame("try{delete window.__zzTreasure}catch(e){};" + data.runtime);
    return true;
  }

  function treasureScan(cb) {
    gameRpcJson("treasureScan", {}, function (data, error) {
      if (error) { cb({ ok: false, error: error }); return; }
      cb(data || { ok: false, error: "无返回" });
    });
  }

  function treasureFinish(text) {
    treasureRunning = false;
    treasureStatus(text);
    treasureLog(text);
  }

  function treasureRunRoute(content, cb) {
    var payload = { slots: { 1: String(content || "") }, start: 1 };
    if (!payload.slots[1].trim()) { cb(false, "路线是空的"); return; }
    backToGame();
    loadRunnerSource(function () {
      injectRunner();
      setTimeout(function () {
        gameRpcJson("runStart", { payload: payload }, function (result, error) {
          if (error || !result || !result.ok) {
            cb(false, (result && result.message) || error || "启动失败");
            return;
          }
          var deadline = Date.now() + 180000;
          var poll = function () {
            if (treasureStopFlag) { gameRpcJson("runStop", {}); cb(false, "已停止"); return; }
            if (Date.now() > deadline) { gameRpcJson("runStop", {}); cb(false, "路线超时"); return; }
            gameRpcJson("runStatus", {}, function (st, err) {
              if (err || !st) { setTimeout(poll, 800); return; }
              if (st.running) { setTimeout(poll, 600); return; }
              if (st.error) { cb(false, st.error); return; }
              cb(true, "ok");
            });
          };
          setTimeout(poll, 600);
        });
      }, 400);
    });
  }

  function treasureRun() {
    if (treasureRunning) return;
    if (!game || !injected) { treasureStatus("先打开游戏并等连接成功"); return; }
    if (!build || !(window.ZZ_MAPPING && window.ZZ_MAPPING.builds && window.ZZ_MAPPING.builds[build])) {
      treasureStatus("游戏版本 " + (build || "未知") + " 未适配，请先更新映射");
      return;
    }
    treasureRunning = true;
    treasureStopFlag = false;
    treasureLog("开始找藏宝图…");
    treasureStatus("读取藏宝图…");
    if (!treasureInject()) { treasureFinish("藏宝图运行时缺失"); return; }
    treasureScan(function (data) {
      if (treasureStopFlag) { treasureFinish("已停止"); return; }
      if (!data.ok) { treasureLog("读取失败：" + (data.error || "")); treasureFinish("读取失败"); return; }
      var items = data.items || [];
      if (!items.length) { treasureLog("背包里没有可用的藏宝图。"); treasureFinish("没有可用藏宝图"); return; }
      if (!treasureRoutes().length) { treasureLog("没有藏宝图路线数据"); treasureFinish("缺少路线数据"); return; }
      var index = 0;
      var claimed = 0;
      var next = function () {
        if (treasureStopFlag || index >= items.length) {
          treasureFinish(treasureStopFlag ? "已停止" : "完成，共领取 " + claimed + " 张");
          return;
        }
        var item = items[index];
        index += 1;
        treasureStatus("[" + index + "/" + items.length + "] " + (item.clue || item.instanceId));
        var route = treasureMatch(item.clue);
        if (!route) {
          treasureLog("[" + index + "/" + items.length + "] 没有匹配到路线：" + (item.clue || "") + "，跳过");
          next();
          return;
        }
        treasureLog("[" + index + "/" + items.length + "] 线索：" + item.clue);
        treasureLog("    匹配路线：" + route.keyword);
        treasureRunRoute(route.content, function (ok, text) {
          if (treasureStopFlag) { treasureFinish("已停止"); return; }
          if (!ok) { treasureLog("    路线执行失败：" + text); next(); return; }
          treasureLog("    路线完成，正在开启藏宝图…");
          treasureStatus("开启藏宝图…");
          gameRpcJson("treasureProcess", { instanceId: item.instanceId }, function (res) {
            var ret = (res && res.ret) || "missing";
            if (ret !== "ok") { treasureLog("    原生开启未启动：" + ret); next(); return; }
            var deadline = Date.now() + 60000;
            var poll = function () {
              if (treasureStopFlag) { treasureFinish("已停止"); return; }
              if (Date.now() > deadline) { treasureLog("    开启/领取超时"); next(); return; }
              gameRpcJson("treasureStatus", {}, function (st) {
                st = st || {};
                if (st.busy || (st.phase !== "done" && st.phase !== "error")) { setTimeout(poll, 500); return; }
                if (st.phase === "error") { treasureLog("    开启/领取失败：" + (st.error || "未知错误")); next(); return; }
                var result = st.result || {};
                if (result.status === "exhausted") { treasureLog("    今日藏宝图次数已用完，停止。"); treasureFinish("次数已用完"); return; }
                claimed += 1;
                treasureLog("    已领取：" + (item.clue || item.instanceId));
                next();
              });
            };
            setTimeout(poll, 400);
          });
        });
      };
      next();
    });
  }

  function treasureRead() {
    if (treasureRunning) return;
    treasureLog("读取背包藏宝图线索…");
    treasureStatus("正在读取…");
    if (!treasureInject()) { treasureStatus("藏宝图运行时缺失"); return; }
    treasureScan(function (data) {
      if (!data.ok) { treasureLog("读取失败：" + (data.error || "")); treasureStatus("读取失败"); return; }
      var items = data.items || [];
      if (!items.length) { treasureLog("背包里没有可用的藏宝图。"); treasureStatus("没有可用藏宝图"); return; }
      treasureLog("找到 " + items.length + " 张可用藏宝图" + (data.exhausted ? "（今日次数已用完）" : "") + "：");
      items.forEach(function (item, i) {
        treasureLog("[" + (i + 1) + "] " + (item.clue || "(无线索)") +
          "\n    位置：" + (item.position || "-") + " 实例：" + item.instanceId);
      });
      treasureStatus("共 " + items.length + " 张可用藏宝图");
    });
  }

  function treasureStopRun() {
    if (!treasureRunning) { treasureStatus("没有在跑"); return; }
    treasureStopFlag = true;
    treasureStatus("正在停止…");
    gameRpcJson("runStop", {});
  }

  function plankSetStatus(text) {
    var el = $("plankStatus");
    if (el) el.textContent = String(text || "");
  }

  function plankReset() {
    plankRunning = false;
    if (plankTimer) {
      clearTimeout(plankTimer);
      plankTimer = null;
    }
    var btn = $("plankRun");
    if (btn) btn.textContent = "开始自动跳";
  }

  function plankPoll() {
    if (!plankRunning) return;
    gameRpcJson("plankState", {}, function (st, err) {
      if (err || !st) {
        plankSetStatus("读取状态失败：" + (err || "无返回"));
        plankTimer = setTimeout(plankPoll, 800);
        return;
      }
      if (st.error) {
        plankSetStatus("失败：" + st.error);
        plankReset();
        return;
      }
      if (!st.running) {
        plankSetStatus("已结束：" + (st.last || "完成"));
        plankReset();
        return;
      }
      var jumps = Number(st.jumps || 0);
      plankSetStatus("自动跳中：已跳 " + jumps + " 次" + (st.last ? " · " + st.last : ""));
      plankTimer = setTimeout(plankPoll, 500);
    });
  }

  function togglePlank() {
    if (plankRunning) {
      gameRpcJson("plankStop", {}, function () { /* ignore */ });
      plankSetStatus("已停止");
      plankReset();
      return;
    }
    gameRpcJson("plankStart", {}, function (result, error) {
      if (error || !result) {
        plankSetStatus("启动失败：" + (error || "游戏没有返回"));
        return;
      }
      if (!result.ok) {
        plankSetStatus(result.message || "启动失败");
        return;
      }
      plankRunning = true;
      var btn = $("plankRun");
      if (btn) btn.textContent = "停止";
      plankSetStatus("自动跳中…");
      plankPoll();
    });
  }


  function setClickTp(on, retried) {
    clickTpOn = !!on;
    var check = $("blinkClickTp");
    if (check) check.checked = clickTpOn;

    gameRpcJson("clickTeleport", { on: clickTpOn }, function (res, error) {
      if (error || !res) {
        if (!retried) {
          $("blinkInfo").textContent = "正在连接游戏，稍后自动重试…";
          if (!injected) {
            try { inject(); } catch (e) { /* ignore */ }
          }
          setTimeout(function () { setClickTp(clickTpOn, true); }, 1200);
          return;
        }
        if (check) check.checked = clickTpOn;
        $("blinkInfo").textContent = clickTpOn
          ? "鼠标瞬移：已请求开启（游戏暂未返回结果），再点一次可关闭"
          : "鼠标瞬移：已请求关闭";
        return;
      }
      if (!res.ok) {
        clickTpOn = false;
        if (check) check.checked = false;
        $("blinkInfo").textContent = "鼠标瞬移开启失败：" + (res.error || "未知原因");
        return;
      }
      if (check) check.checked = clickTpOn;
      $("blinkInfo").textContent = clickTpOn
        ? "鼠标瞬移已开启：在游戏画面上点哪里就瞬移到哪里"
        : "鼠标瞬移已关闭";
    });
  }

  function bind() {
    $("btnOpen").onclick = function () { openGame(); };
    $("btnFunc").onclick = function () { backToApp(); showPage("pageFunc"); };
    var sponsorBtn = $("btnSponsor");
    var sponsorMask = $("sponsorMask");
    if (sponsorBtn && sponsorMask) {
      sponsorBtn.onclick = function () { sponsorMask.classList.add("active"); };
    }
    if (sponsorMask) {
      sponsorMask.onclick = function (e) {
        if (e.target === sponsorMask) sponsorMask.classList.remove("active");
      };
    }
    var sponsorClose = $("sponsorClose");
    if (sponsorClose) {
      sponsorClose.onclick = function () {
        var mask = $("sponsorMask");
        if (mask) mask.classList.remove("active");
      };
    }
    var qqEl = $("homeQQ");
    if (qqEl) {
      qqEl.onclick = function () {
        if (!copyText("1090324996")) return;
        qqEl.textContent = "QQ群：1090324996（已复制）";
        setTimeout(function () { qqEl.textContent = "QQ群：1090324996（点击复制）"; }, 1500);
      };
    }
    $("btnBackHome").onclick = function () {
      if (backToGame()) return;
      showPage("pageHome");
    };
    var RED_GAP_KEY = "zz_red_gap";
    var redGapEl = $("redGap");
    function currentRedGap() {
      var el = $("redGap");
      var v = el ? String(el.value) : "100-200";
      return (v === "1-10" || v === "10-50" || v === "50-100" || v === "100-200") ? v : "100-200";
    }
    if (redGapEl) {
      try {
        var savedRedGap = localStorage.getItem(RED_GAP_KEY);
        if (savedRedGap === "1-10" || savedRedGap === "10-50" || savedRedGap === "50-100" || savedRedGap === "100-200") {
          redGapEl.value = savedRedGap;
        }
      } catch (e) { /* ignore */ }
      redGapEl.onchange = function () {
        var v = currentRedGap();
        try { localStorage.setItem(RED_GAP_KEY, v); } catch (e) { /* ignore */ }
        send("redGap", v);
      };
    }
    var RED_CH_KEY = "zz_red_channels";
    var RED_CH_BOXES = [["redChWorld", "world"], ["redChCross", "cross"], ["redChGuild", "guild"]];
    function currentRedChannels() {
      var out = [];
      for (var i = 0; i < RED_CH_BOXES.length; i += 1) {
        var el = $(RED_CH_BOXES[i][0]);
        if (el && el.checked) out.push(RED_CH_BOXES[i][1]);
      }
      return out;
    }
    function saveRedChannels() {
      try { localStorage.setItem(RED_CH_KEY, JSON.stringify(currentRedChannels())); } catch (e) { /* ignore */ }
    }
    try {
      var savedRedCh = JSON.parse(localStorage.getItem(RED_CH_KEY) || "null");
      if (Array.isArray(savedRedCh)) {
        for (var ci = 0; ci < RED_CH_BOXES.length; ci += 1) {
          var cel = $(RED_CH_BOXES[ci][0]);
          if (cel) cel.checked = savedRedCh.indexOf(RED_CH_BOXES[ci][1]) >= 0;
        }
      }
    } catch (e) { /* ignore */ }
    for (var cj = 0; cj < RED_CH_BOXES.length; cj += 1) {
      (function (id) {
        var el = $(id);
        if (el) el.onchange = function () {
          saveRedChannels();
          send("redChannels", currentRedChannels());
        };
      })(RED_CH_BOXES[cj][0]);
    }
    $("fRed").onclick = function () {
      withAccess("地图 / 红包", function () {
        send("redGap", currentRedGap());
        send("redChannels", currentRedChannels());
        toggle("redPacket");
      });
    };
    function readReviveTiming() {
      function num(id, def, min, max) {
        var el = $(id);
        var v = def;
        try { v = parseInt(el && el.value, 10); } catch (e) { v = def; }
        if (!isFinite(v)) v = def;
        v = Math.max(min, Math.min(max, v));
        if (el) el.value = String(v);
        return v;
      }
      return {
        scanMs: num("reviveScanMs", 100, 30, 1000),
        memkMs: num("reviveMemkMs", 800, 0, 5000),
        cooldownMs: num("reviveCooldownMs", 500, 0, 5000)
      };
    }
    function saveReviveTiming(t) {
      try {
        localStorage.setItem("zz_revive_scan_ms", String(t.scanMs));
        localStorage.setItem("zz_revive_memk_ms", String(t.memkMs));
        localStorage.setItem("zz_revive_cooldown_ms", String(t.cooldownMs));
      } catch (e) { /* ignore */ }
    }
    function applyReviveTiming() {
      var t = readReviveTiming();
      saveReviveTiming(t);
      if (state && state.revive && state.revive.enabled) {
        send("revive", {
          mode: "tp", delay: 0,
          scanMs: t.scanMs, memkMs: t.memkMs, cooldownMs: t.cooldownMs
        });
        flashRevive("已应用");
      }
      return t;
    }
    try {
      var savedScan = localStorage.getItem("zz_revive_scan_ms");
      var savedMemk = localStorage.getItem("zz_revive_memk_ms");
      var savedCooldown = localStorage.getItem("zz_revive_cooldown_ms");
      if (savedScan !== null && $("reviveScanMs")) $("reviveScanMs").value = savedScan;
      if (savedMemk !== null && $("reviveMemkMs")) $("reviveMemkMs").value = savedMemk;
      if (savedCooldown !== null && $("reviveCooldownMs")) $("reviveCooldownMs").value = savedCooldown;
    } catch (e) { /* ignore */ }
    ["reviveScanMs", "reviveMemkMs", "reviveCooldownMs"].forEach(function (id) {
      var el = $(id);
      if (el) el.onchange = function () { applyReviveTiming(); };
    });
    $("fRevive").onclick = function () {
      withAccess("复活 / 闪现", function () {
        var on = !!(state && state.revive && state.revive.enabled);
        revivePendingUntil = Date.now() + 1500;
        var timing = readReviveTiming();
        saveReviveTiming(timing);
        send("revive", on ? 0 : {
          mode: "tp", delay: 0,
          scanMs: timing.scanMs, memkMs: timing.memkMs, cooldownMs: timing.cooldownMs
        });
        var btn = $("fRevive");
        if (btn) {
          btn.classList.toggle("on", !on);
          btn.textContent = on ? "快速复活" : "关闭";
        }
        flashRevive(on ? "关闭成功" : "开启成功");
      });
    };
    $("fReviveNow").onclick = function () {
      withAccess("复活 / 闪现", function () {
        send("reviveNow", 1);
        flashRevive("手动复活成功");
      });
    };
    $("fMob").onclick = function () { toggle("mob"); };
    $("fBoss").onclick = function () { toggle("boss"); };
    var chestBtn = $("fChest");
    if (chestBtn) chestBtn.onclick = function () {
      withAccess("地图 / 红包", function () { toggle("chest"); });
    };
    var refreshMonstersBtn = $("fRefreshMonsters");
    if (refreshMonstersBtn) refreshMonstersBtn.onclick = function () {
      withAccess("复活 / 闪现", refreshMonsterList);
    };
    var blinkGoBtn = $("fBlinkGo");
    if (blinkGoBtn) blinkGoBtn.onclick = function () {
      withAccess("复活 / 闪现", blinkSelected);
    };
    var blinkFilter = $("blinkFilter");
    if (blinkFilter) blinkFilter.onchange = refreshMonsterList;
    var clickTpCheck = $("blinkClickTp");
    if (clickTpCheck) clickTpCheck.onchange = function () { setClickTp(!!clickTpCheck.checked); };
    var playPlankBtn = $("playPlank");
    if (playPlankBtn) playPlankBtn.onclick = function () {
      withAccess("跳一跳", function () { showFeature("plank"); });
    };
    var playFastBtn = $("playFast");
    if (playFastBtn) playFastBtn.onclick = function () {
      withAccess("极速快乐", function () { showFeature("fast"); });
    };
    var playTreasureBtn = $("playTreasure");
    if (playTreasureBtn) playTreasureBtn.onclick = function () {
      withAccess("藏宝图", function () { showFeature("treasure"); });
    };
    var treasureReadBtn = $("treasureRead");
    if (treasureReadBtn) treasureReadBtn.onclick = function () { withAccess("藏宝图", treasureRead); };
    var treasureRunBtn = $("treasureRun");
    if (treasureRunBtn) treasureRunBtn.onclick = function () { withAccess("藏宝图", treasureRun); };
    var treasureStopBtn = $("treasureStop");
    if (treasureStopBtn) treasureStopBtn.onclick = function () { withAccess("藏宝图", treasureStopRun); };
    var fastStartBtn = $("fastStart");
    if (fastStartBtn) fastStartBtn.onclick = function () {
      withAccess("极速快乐", startFast);
    };
    var fastPickBtn = $("fastPick");
    if (fastPickBtn) fastPickBtn.onclick = function () {
      if ($("fastMode") && $("fastMode").value === "wood") return;
      fastMonstersOpen = !fastMonstersOpen;
      var box = $("fastMonsterList");
      if (box) box.classList.toggle("open", fastMonstersOpen);
    };
    var fastModeEl = $("fastMode");
    if (fastModeEl) fastModeEl.onchange = onFastModeChange;
    var meatRouteEl = $("fastMeatRoute");
    if (meatRouteEl) {
      meatRouteEl.onchange = saveFastMeatRoute;
      meatRouteEl.onblur = saveFastMeatRoute;
    }
    loadFastLimitToUi();
    ["fastCapOn", "fastCap", "fastTimerH", "fastTimerM"].forEach(function (id) {
      var el = $(id);
      if (!el) return;
      el.onchange = onFastLimitChange;
      if (el.type !== "checkbox") el.onblur = onFastLimitChange;
      if (el.type === "checkbox") el.onclick = onFastLimitChange;
    });
    renderFastMonsters();
    renderFastPickLabel();
    loadFastMode();
    updateFastStats(0, 0, 0);
    var plankRunBtn = $("plankRun");
    if (plankRunBtn) plankRunBtn.onclick = function () {
      withAccess("跳一跳", togglePlank);
    };
    var homeVer = $("homeVer");
    if (homeVer) {
      var rv = (String(window.ZZ_RUNTIME || "").match(/const VERSION = (\d+);/) || [])[1] || "";
      homeVer.textContent = "脚本版本 " + (window.ZZ_APP_VERSION || "—")
        + (rv ? (" · 运行时 " + rv) : "");
    }

    $("fMob").onclick = function () {
      withAccess("地图 / 红包", function () {
        var on = !!(state && state.mob && state.mob.enabled);
        send("mob", on ? 0 : numVal("mobSec", 1));
      });
    };
    $("fBoss").onclick = function () {
      withAccess("地图 / 红包", function () {
        var on = !!(state && state.boss && state.boss.enabled);
        send("boss", on ? 0 : numVal("bossSec", 3));
      });
    };
    var reBtn = $("btnReconnect");
    if (reBtn) reBtn.onclick = function () {
      injected = false;
      injectTries = 0;
      setStatus("正在重新连接游戏窗口…");
      inject();
    };

    var stopBtn = $("btnStopAll");
    if (stopBtn) stopBtn.onclick = function () {
      try {
        evalGame("(window.__zzAssist&&window.__zzAssist.autoJumpStop" +
          "&&window.__zzAssist.autoJumpStop(),'ok')");
      } catch (e) { /* ignore */ }
      plankReset();
      plankSetStatus("已停止");
      if (fastRunning || fastResting) stopFast();
      evalGame("(window.__zzAssist&&window.__zzAssist.stopAll&&window.__zzAssist.stopAll(),'ok')");
      setStatus("已全部关闭");
      render();
    };

    var dmgBtn = $("fDmg");
    if (dmgBtn) dmgBtn.onclick = function () { toggleCombat("damage", numVal("dmgVal", 2), 0); };
    var shieldBtn = $("fShield");
    if (shieldBtn) shieldBtn.onclick = function () { toggleCombat("shield", numVal("shieldVal", 100), 0); };
    var cdBtn = $("fCd");
    if (cdBtn) cdBtn.onclick = function () { toggleCombat("cooldown", numVal("cdVal", 3), 0); };
    var visionBtn = $("fVision");
    if (visionBtn) visionBtn.onclick = function () {
      var sel = $("visionVal");
      var mode = sel ? Number(sel.value) : 0;
      send("vision", mode);
      setTimeout(poll, 200);
    };

    buildHeroList();
    // 兜底看门狗：请求回调万一丢了，也能把统计轮询重新拉起来
    setInterval(function () {
      if (gachaRunning && !gachaPollTimer && !gachaPollBusy) startGachaPoll();
    }, 3000);

    var gStart = $("gStart");
    if (gStart) gStart.onclick = startGachaRun;
    var gTurbo = $("gTurbo");
    if (gTurbo) gTurbo.onclick = toggleGachaTurbo;
    loadGachaTurbo();

    var gClear = $("gClear");
    if (gClear) gClear.onclick = clearGachaStats;

    var gAll = $("gAll");
    if (gAll) gAll.onclick = function () { setAllGacha(true); };

    var gNone = $("gNone");
    if (gNone) gNone.onclick = function () { setAllGacha(false); };

    var gReload = $("gReload");
    if (gReload) gReload.onclick = reloadGachaHeroes;

    // ---------- 运行命令 ----------
    var cmdText = $("cmdText");
    var cmdInfo = $("cmdInfo");
    var cmdTimer = null;
    var CMD_KEY = "zz_cmd_text";
    var CMD_SLOT_KEY = "zz_cmd_slots_v1";
    var CMD_SLOT_COUNT = 10;
    var CMD_DEFAULT = "# 运行命令：一行一条，# 开头是注释\n" +
      "# 点击(50.00,50.00)\n# 等待(1)\n# 移动(上,2)\n" +
      "# 不回城也能直接传送：传送(章节,地图)，例如 传送(1,2)\n";

    function cmdStatus(text) {
      if (cmdInfo) cmdInfo.textContent = text;
      setInfo(text);
    }

    function cmdSlotTitle(content) {
      var lines = String(content || "").split(/\r?\n/);
      for (var i = 0; i < lines.length; i += 1) {
        var line = lines[i].trim();
        if (line.charAt(0) === "#") {
          var text = line.replace(/^#+/, "").replace(/^-+/, "").trim();
          if (text) return text;
        } else if (line) break;
      }
      return "";
    }

    function cmdSlotLabel(slot, index) {
      var content = String((slot && slot.content) || "");
      var title = String((slot && slot.title) || "").trim() || cmdSlotTitle(content) || "未命名";
      if (!content.trim()) {
        return String((slot && slot.title) || "").trim()
          ? "槽位 " + (index + 1) + " · " + title + " · 空"
          : "槽位 " + (index + 1) + " · 空";
      }
      var lines = content.split(/\r?\n/).filter(function (line) {
        var t = line.trim();
        return t && t.charAt(0) !== "#";
      }).length;
      return "槽位 " + (index + 1) + " · " + title + " [" + lines + "步]";
    }

    function loadCmdSlots() {
      var slots = [];
      for (var i = 0; i < CMD_SLOT_COUNT; i += 1) slots.push({ title: "", content: "" });
      var data = null;
      try { data = JSON.parse(localStorage.getItem(CMD_SLOT_KEY) || "null"); } catch (e) { data = null; }
      if (data && data.slots && data.slots.length) {
        for (var j = 0; j < CMD_SLOT_COUNT && j < data.slots.length; j += 1) {
          var row = data.slots[j] || {};
          slots[j] = {
            title: String(row.title || ""),
            content: String(row.content || "")
          };
        }
        var active = Math.round(Number(data.active) || 1);
        return { slots: slots, active: Math.min(Math.max(active, 1), CMD_SLOT_COUNT) };
      }
      var legacy = "";
      try { legacy = localStorage.getItem(CMD_KEY) || ""; } catch (e) { legacy = ""; }
      slots[0] = { title: cmdSlotTitle(legacy), content: legacy || CMD_DEFAULT };
      return { slots: slots, active: 1 };
    }

    var cmdSlotData = loadCmdSlots();
    var cmdSlots = cmdSlotData.slots;
    var cmdActive = cmdSlotData.active - 1;
    var cmdSave = $("cmdSave");
    var cmdNew = $("cmdNew");
    var cmdRename = $("cmdRename");
    var cmdClear = $("cmdClear");

    function saveCmdSlots() {
      try {
        localStorage.setItem(CMD_SLOT_KEY, JSON.stringify({
          active: cmdActive + 1,
          slots: cmdSlots
        }));
      } catch (e) { /* ignore */ }
    }

    function refreshCmdSlots(selectOnly) {
      if (!cmdText) return;
      if (!selectOnly) {
        cmdText.value = String((cmdSlots[cmdActive] && cmdSlots[cmdActive].content) || "");
      }
    }

    function saveEditorToSlot() {
      if (!cmdText) return;
      var content = cmdText.value;
      var oldTitle = String((cmdSlots[cmdActive] && cmdSlots[cmdActive].title) || "");
      cmdSlots[cmdActive] = {
        title: oldTitle || cmdSlotTitle(content),
        content: content
      };
      try { localStorage.setItem(CMD_KEY, content); } catch (e) { /* ignore */ }
    }

    var CMD_CATEGORY_NAMES = { 1: "采集", 2: "日常", 3: "其他", 4: "刷怪", 5: "刷怪" };
    var cmdCategory = $("cmdCategory");
    var cmdPreset = $("cmdPreset");
    var cmdPresets = [];
    var cmdVisiblePresets = [];
    var cmdCategoryId = 0;
    var cmdPresetLoaded = false;

    function cmdCategoryName(id) {
      return CMD_CATEGORY_NAMES[id] || ("分类" + id);
    }

    function buildCmdPresets() {
      cmdPresets = [];
      (window.ZZ_SYNC_PRESETS || []).forEach(function (it) {
        cmdPresets.push({
          title: it.title || "未命名指令",
          content: it.content || "",
          category: Number(it.category) || 3
        });
      });
      (window.ZZ_INSTRUCTIONS || []).forEach(function (it) {
        cmdPresets.push({
          title: it.title || "未命名指令",
          content: it.content || "",
          category: Number(it.category) || 3
        });
      });
    }

    function refreshCmdCategoryOptions() {
      if (!cmdCategory) return;
      var ids = [0];
      cmdPresets.forEach(function (it) {
        var cid = Number(it.category) || 3;
        if (ids.indexOf(cid) < 0) ids.push(cid);
      });
      if (ids.indexOf(-1) < 0) ids.push(-1);
      ids.sort(function (a, b) {
        if (a === 0) return -1;
        if (b === 0) return 1;
        if (a === -1) return 1;
        if (b === -1) return -1;
        return a - b;
      });
      cmdCategory.innerHTML = "";
      ids.forEach(function (id) {
        var op = document.createElement("option");
        op.value = String(id);
        op.textContent = id === 0 ? "全部" : (id === -1 ? "我的" : cmdCategoryName(id));
        cmdCategory.appendChild(op);
      });
      cmdCategory.value = String(cmdCategoryId);
    }

    function refreshCmdPresetOptions() {
      if (!cmdPreset) return;
      cmdVisiblePresets = [];
      cmdPreset.innerHTML = "";
      if (cmdCategoryId === -1) {
        cmdSlots.forEach(function (slot, index) {
          var label = cmdSlotLabel(slot, index);
          cmdVisiblePresets.push({
            slotIndex: index,
            title: label,
            content: String((slot && slot.content) || "")
          });
          var op = document.createElement("option");
          op.value = String(index);
          op.textContent = label;
          cmdPreset.appendChild(op);
        });
        cmdPreset.value = String(cmdActive);
        return;
      }
      cmdPresets.forEach(function (it) {
        if (!String(it.content || "").trim()) return;
        var cid = Number(it.category) || 3;
        if (cmdCategoryId && cid !== cmdCategoryId) return;
        var idx = cmdVisiblePresets.length;
        cmdVisiblePresets.push(it);
        var op = document.createElement("option");
        op.value = String(idx);
        op.textContent = it.title || "未命名指令";
        cmdPreset.appendChild(op);
      });
      cmdPreset.value = "";
    }

    function selectCmdSlot(index) {
      cmdActive = Math.min(Math.max(Number(index) || 0, 0), CMD_SLOT_COUNT - 1);
      refreshCmdSlots();
      saveCmdSlots();
      refreshCmdPresetOptions();
      cmdStatus("当前：" + cmdSlotLabel(cmdSlots[cmdActive], cmdActive));
    }

    if (cmdText) {
      cmdText.oninput = function () {
        cmdPresetLoaded = false;
        saveEditorToSlot();
        saveCmdSlots();
        if (cmdCategoryId === -1) {
          try {
            cmdPreset.options[cmdActive].textContent = cmdSlotLabel(cmdSlots[cmdActive], cmdActive);
          } catch (e) { /* ignore */ }
        }
      };
    }

    if (cmdCategory) {
      cmdCategory.onchange = function () {
        cmdCategoryId = Number(cmdCategory.value);
        if (isNaN(cmdCategoryId)) cmdCategoryId = 0;
        refreshCmdPresetOptions();
      };
    }

    if (cmdSave) {
      cmdSave.onclick = function () {
        cmdPresetLoaded = false;
        saveEditorToSlot();
        saveCmdSlots();
        refreshCmdPresetOptions();
        cmdStatus("已保存：" + cmdSlotLabel(cmdSlots[cmdActive], cmdActive));
      };
    }
    if (cmdNew) {
      cmdNew.onclick = function () {
        var empty = -1;
        for (var i = 0; i < cmdSlots.length; i += 1) {
          if (!String(cmdSlots[i].content || "").trim()) { empty = i; break; }
        }
        if (empty < 0) { cmdStatus("10 个槽位都满了，先清空一个"); return; }
        var name = window.prompt("新脚本名称", "未命名");
        if (name === null) return;
        if (!cmdPresetLoaded) saveEditorToSlot();
        cmdPresetLoaded = false;
        cmdSlots[empty] = { title: String(name || "").trim() || "未命名", content: "" };
        cmdActive = empty;
        cmdCategoryId = -1;
        refreshCmdCategoryOptions();
        refreshCmdSlots();
        refreshCmdPresetOptions();
        saveCmdSlots();
        cmdStatus("已新建：槽位 " + (empty + 1));
      };
    }
    if (cmdRename) {
      cmdRename.onclick = function () {
        var current = String((cmdSlots[cmdActive] && cmdSlots[cmdActive].title) || "");
        var name = window.prompt("重命名槽位 " + (cmdActive + 1), current);
        if (name === null) return;
        name = String(name).trim();
        if (!name) return;
        cmdSlots[cmdActive].title = name;
        saveCmdSlots();
        refreshCmdPresetOptions();
        cmdStatus("已重命名：" + name);
      };
    }
    if (cmdClear) {
      cmdClear.onclick = function () {
        if (!window.confirm("清空 " + cmdSlotLabel(cmdSlots[cmdActive], cmdActive) + "？")) return;
        cmdPresetLoaded = false;
        cmdSlots[cmdActive] = {
          title: String((cmdSlots[cmdActive] && cmdSlots[cmdActive].title) || ""),
          content: ""
        };
        refreshCmdSlots();
        saveCmdSlots();
        refreshCmdPresetOptions();
        cmdStatus("已清空：槽位 " + (cmdActive + 1));
      };
    }
    if (cmdPreset) {
      cmdPreset.onchange = function () {
        if (!cmdPreset.value) return;
        var item = cmdVisiblePresets[Number(cmdPreset.value)];
        if (!item) return;
        if (item.slotIndex !== undefined) {
          if (Number(item.slotIndex) !== cmdActive) {
            if (!cmdPresetLoaded) saveEditorToSlot();
            cmdPresetLoaded = false;
            selectCmdSlot(item.slotIndex);
          }
          return;
        }
        if (!cmdText) return;
        cmdText.value = String(item.content || "");
        cmdPresetLoaded = true;
        cmdStatus("已载入：" + item.title + "（点保存写入当前槽位）");
      };
    }

    buildCmdPresets();
    refreshCmdCategoryOptions();
    refreshCmdSlots();
    refreshCmdPresetOptions();

    var cmdConvertMode = false;
    var cmdConvertSource = "";

    function coordText(value) {
      var n = Number(value);
      if (!isFinite(n)) n = 0;
      return String(Math.round(n));
    }

    function convertToCoords(content, records) {
      var lines = String(content || "").split(/\r?\n/);
      var out = [];
      var index = 0;
      lines.forEach(function (raw) {
        var line = raw.trim();
        if (!line) { out.push(raw); return; }
        if (line.charAt(0) === "#" || line.indexOf("//") === 0) { out.push(raw); return; }
        if (/^移动\s*[（(]/.test(line)) return;
        if (/^采集\s*[（(]/.test(line)) {
          var m = /^采集\s*[（(](.*?)[）)]/.exec(line);
          var keyword = (m && m[1] ? m[1].trim() : "活动") || "活动";
          if (index < records.length) {
            var rec = records[index++] || {};
            out.push(keyword && keyword !== "活动"
              ? "采集坐标(" + coordText(rec.x) + "," + coordText(rec.y) + "," + keyword + ")"
              : "采集坐标(" + coordText(rec.x) + "," + coordText(rec.y) + ")");
          } else {
            out.push(raw);
          }
          return;
        }
        if (/^等待\s*[（(]/.test(line)) {
          if (index < records.length) {
            var waitRec = records[index++] || {};
            out.push("采集坐标(" + coordText(waitRec.x) + "," + coordText(waitRec.y) + ")");
          } else {
            out.push(raw);
          }
          return;
        }
        out.push(raw);
      });
      return out.join("\n").trim();
    }

    function saveConvertedCoords(records, source) {
      cmdConvertMode = false;
      if (!records || !records.length) {
        cmdStatus("没有记录到采集坐标，未转换");
        return;
      }
      var converted = convertToCoords(source, records);
      if (!converted) { cmdStatus("转换失败：脚本为空"); return; }
      var defaultSlot = 0;
      for (var i = 0; i < cmdSlots.length; i += 1) {
        if (i !== cmdActive && !String((cmdSlots[i] && cmdSlots[i].content) || "").trim()) {
          defaultSlot = i;
          break;
        }
      }
      var slotText = window.prompt(
        "保存坐标版到槽位（1-" + CMD_SLOT_COUNT + "）", String(defaultSlot + 1)
      );
      if (slotText === null) { cmdStatus("已取消保存（转换结果未保存）"); return; }
      var slotNo = Math.round(Number(slotText));
      if (!isFinite(slotNo) || slotNo < 1 || slotNo > CMD_SLOT_COUNT) {
        cmdStatus("槽位编号无效，未保存");
        return;
      }
      var index = slotNo - 1;
      if (index === cmdActive || String((cmdSlots[index] && cmdSlots[index].content) || "").trim()) {
        if (!window.confirm("槽位 " + slotNo + " 已有脚本，确定覆盖吗？")) return;
      }
      var title = cmdSlotTitle(source) || "坐标版";
      if (title.indexOf("（坐标版）") < 0) title += "（坐标版）";
      var name = window.prompt("脚本名称", title);
      if (name === null) { cmdStatus("已取消保存"); return; }
      name = String(name || "").trim() || title;
      cmdSlots[index] = { title: name, content: converted };
      cmdActive = index;
      cmdPresetLoaded = false;
      cmdCategoryId = -1;
      refreshCmdCategoryOptions();
      refreshCmdSlots();
      refreshCmdPresetOptions();
      saveCmdSlots();
      cmdStatus("已保存为槽位 " + slotNo + "：" + name);
    }

    function startCmd(record) {
      if (!game) { cmdStatus("先打开游戏"); return; }
      if (!injected) { cmdStatus("游戏还没连上，等状态变成已注入再试"); return; }
      if (!build || !(window.ZZ_MAPPING && window.ZZ_MAPPING.builds && window.ZZ_MAPPING.builds[build])) {
        cmdStatus("游戏版本 " + (build || "未知") + " 未适配运行命令，请先更新映射");
        return;
      }
      saveEditorToSlot();
      cmdPresetLoaded = false;
      saveCmdSlots();
      var payload = { slots: {}, start: cmdActive + 1, recordCoords: !!record };
      cmdSlots.forEach(function (slot, index) {
        var text = String((slot && slot.content) || "");
        if (text.trim()) payload.slots[index + 1] = text;
      });
      var content = cmdText ? cmdText.value : "";
      if (!content.trim()) { cmdStatus("先写点指令"); return; }
      if (!payload.slots[payload.start]) { cmdStatus("当前槽位是空的"); return; }
      cmdConvertMode = !!record;
      cmdConvertSource = content;
      if (!runnerSource) {
        cmdStatus("正在准备运行命令组件…");
        loadRunnerSource(function () {
          if (runnerSource) startCmd(record);
          else cmdStatus("运行命令组件加载失败");
        });
        return;
      }
      try { localStorage.setItem(CMD_KEY, content); } catch (e) { /* ignore */ }
      // 运行命令时把游戏切到前台，否则模拟触摸/传送在隐藏的 webview 里可能不生效
      if (game) backToGame();
      loadRunnerSource(function () {
        injectRunner();
        setTimeout(function () {
          gameRpcJson("runStart", { payload: payload }, function (result, error) {
            if (error || !result || !result.ok) {
              cmdStatus((result && result.message) || error || "启动失败");
              return;
            }
            cmdStatus("运行中…");
            cmdPoll();
          });
        }, 400);
      });
    }

    function cmdPoll() {
      if (cmdTimer) { clearTimeout(cmdTimer); cmdTimer = null; }
      gameRpcJson("runStatus", {}, function (st, error) {
        if (error || !st) {
          cmdTimer = setTimeout(cmdPoll, 900);
          return;
        }
        if (st.running) {
          cmdStatus(st.text || st.name || "运行中…");
          cmdTimer = setTimeout(cmdPoll, 700);
          return;
        }
        if (st.error) cmdStatus("运行结束：" + st.error);
        else cmdStatus(st.result || "运行结束");
        if (cmdConvertMode) {
          if (st.error) {
            cmdConvertMode = false;
            cmdStatus("运行结束：" + st.error);
          } else {
            saveConvertedCoords(st.recordedCoords || [], cmdConvertSource);
          }
        }
      });
    }

    var cmdRun = $("cmdRun");
    if (cmdRun) cmdRun.onclick = function () { startCmd(false); };
    var cmdConvert = $("cmdConvert");
    if (cmdConvert) cmdConvert.onclick = function () { startCmd(true); };
    var cmdStop = $("cmdStop");
    if (cmdStop) cmdStop.onclick = function () {
      gameRpcJson("runStop", {}, function () { /* ignore */ });
      if (cmdTimer) { clearTimeout(cmdTimer); cmdTimer = null; }
      cmdStatus("已停止");
    };

    var cats = [
      ["catMap", "secMap"],
      ["catRevive", "secRevive"],
      ["catGacha", "secGacha"],
      ["catCmd", "secCmd"],
      ["catPlay", "secPlay"]
    ];
    cats.forEach(function (pair) {
      var btn = $(pair[0]);
      var sec = $(pair[1]);
      if (!btn || !sec) return;
      btn.onclick = function () {
        var run = function () {
          var willOpen = !sec.classList.contains("open");
          cats.forEach(function (p2) {
            var b2 = $(p2[0]);
            var s2 = $(p2[1]);
            if (s2) s2.classList.remove("open");
            if (b2) b2.classList.remove("sel");
          });
          if (pair[0] !== "catPlay") {
          }
          if (willOpen) {
            sec.classList.add("open");
            btn.classList.add("sel");
            if (pair[0] === "catGacha") gachaStats();
            if (pair[0] === "catPlay") showFeature("fast");
          }
        };
        if (pair[0] === "catMap") withAccess("地图 / 红包", run);
        else if (pair[0] === "catRevive") withAccess("复活 / 闪现", run);
        else run();
      };
    });
    $("fClear").onclick = function () {
      withAccess("复活 / 闪现", function () { send("clearStuck", 1); flashRevive("清除成功"); });
    };
    var fogBtn = $("fFog");
    if (fogBtn) fogBtn.onclick = function () {
      withAccess("复活 / 闪现", function () {
        var on = !!(state && state.fog && state.fog.enabled);
        send("fog", !on);
        fogBtn.classList.toggle("on", !on);
        fogBtn.textContent = on ? "解锁迷雾" : "恢复迷雾";
        flashRevive(on ? "迷雾已恢复" : "迷雾已解锁");
      });
    };
    $("btnListBack").onclick = function () { showPage("pageFunc"); };
    var listRefreshBtn = $("btnListRefresh");
    if (listRefreshBtn) listRefreshBtn.onclick = refreshMonsterList;

    plus.key.addEventListener("backbutton", function () {
      if ($("list").classList.contains("active")) { showPage("pageFunc"); return; }
      if (backToGame()) return;
      if ($("pageFunc").classList.contains("active")) { showPage("pageHome"); return; }
      plus.runtime.quit();
    });
  }

  function plusready() {
    try { plus.screen.lockOrientation("portrait-primary"); } catch (e) { /* ignore */ }
    // 挂机时保持屏幕常亮，并定时补一次（部分系统会自己清掉唤醒锁）
    keepAwake(true);
    setInterval(function () { if (!document.hidden) keepAwake(true); }, 30000);
    document.addEventListener("resume", function () { keepAwake(true); }, false);
    document.addEventListener("pause", function () { keepAwake(false); }, false);
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden) keepAwake(true);
    }, false);
    cleanupStaleWebviews();
    loadRunnerSource();
    bind();
    showPage("pageHome");
  }

  if (window.plus) plusready();
  else document.addEventListener("plusready", plusready, false);
})();
