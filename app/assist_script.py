"""注入游戏页的 JS 运行时（红包 / 小怪·BOSS 死亡后重进地图 / BOSS 金币）。

为什么用 JS 注入而不是找图点击：
    游戏是 Cocos Creator 的 H5 包，聊天红包、地图实体全是页面里的 JS 对象。
    直接在页面里调用游戏自己的服务函数，比截图找图快一个数量级，也不会因为窗口
    拖动/缩放而错位。

字段名的现实情况（重要）：
    这个游戏的每个业务类名、属性名在发版时都会被重新混淆成 4 位随机码
    （实测当前版本：服务注册表里的 903 个服务叫 UVLR / GWIV / OKLW / YCFT…，
    红包含义上的方法名是 CHWX / GMEZ，字段是 VTXW / FXZF / BABC），
    所以「按固定名字去游戏里找」是行不通的 —— 字段映射必须按游戏版本存。
    映射表在 app/assist_mapping.json，键是 assets/mainScripts/index.<build>.js 的哈希。

    只有两类东西是稳定的，运行时用来定位与自检：
      * 服务注册表：一个返回 new Map([["XXXX", cls.AWXW], ...]) 的工厂函数（当前 903 项）；
      * 大写下划线的常量键不会被混淆（CAN_OPEN/HAS_OPEN/OVER/INVALID、
        ACTIVITY_RED_PACKET_* 等），可以当锚点校验。

安全策略：
    * 映射先校验再用：注册表里没有该服务、或方法不存在，就明确报「需要该版本映射」，
      绝不在名字不匹配时乱调接口；
    * 红包按「编号去重 + 先查状态再领 + 两次领取之间留间隔」，不会重复提交；
    * 任何异常只停用一个功能，不影响其它功能，也不会打断游戏本身。
"""

from __future__ import annotations

RUNTIME_VERSION = 236
"""运行时代码版本：改 RUNTIME_JS 的行为时 +1。

页面里的旧运行时不会被自动覆盖（`window.__zzAssist` 已存在就直接复用），
所以只要改了注入代码或映射表结构，就必须 +1，否则窗口里跑的还是旧的。
"""

RUNTIME_JS = r"""
(() => {
  const VERSION = 236;

  // 同一页里可能还留着旧版本注入的运行时（改了代码但没关窗口），
  // 那套状态机会继续报旧错误，这里先把它停掉再重装。
  //
  // 只比版本号不够：改了运行时代码但忘了 +1 时，页面会一直留着旧代码，
  // 外层又以为「已是最新」，于是每次轮询都重发一次开关，
  // 把 BOSS/小怪 的死亡计时反复清零（表现为「BOSS 死了不刷新」）。
  // 所以再比一个内容指纹（由注入方写进 __zzAssistNextStamp）。
  const STAMP = typeof window.__zzAssistNextStamp === 'string' ? window.__zzAssistNextStamp : '';
  const previous = window.__zzAssist;
  if (previous && previous.version === VERSION && (!STAMP || previous.__stamp === STAMP)) return;
  if (previous) {
    try { if (previous.__timer) clearInterval(previous.__timer); } catch (_) { /* ignore */ }
    try { if (previous.__redTimer) clearInterval(previous.__redTimer); } catch (_) { /* ignore */ }
    try { if (previous.__reviveTimer) clearInterval(previous.__reviveTimer); } catch (_) { /* ignore */ }
    try { if (typeof previous.stopAll === 'function') previous.stopAll(); } catch (_) { /* ignore */ }
    try { delete window.__zzAssist; } catch (_) { window.__zzAssist = undefined; }
  }
  const TICK_MS = 250;        // 主循环间隔（地图/复活等）
  const RED_TICK_MS = 60;     // 兼容旧配置：真实轮询间隔由 state.red.tickMs 决定
  const RETRY_MS = 3000;      // 解析失败的重试间隔
  // 事件只负责「把包放进队列」，真正发请求仍然要遵守服务器频率：
  // 参考工具不等待回包，但服务器会返回 303005（操作太快），所以保留小间隔。
  const CLAIM_GAP_MS = 30;
  const CLAIM_MAX_INFLIGHT = 2;
  const CLAIM_QUEUE_MAX = 64;
  const CLAIM_SLOW_MS = 5000;      // 遇到 303005 后降速多久
  const CLAIM_SLOW_GAP_MS = 80;    // 降速期间两次领取的间隔
  const CLAIM_TIMEOUT_MS = 2000;   // 领取一直没回音就按失败处理，别把 pending 卡死
  const REVIVE_TICK_MS = 100;      // 复活专用检测间隔：不跟 250ms 主循环走，倒地更快发现
  // 游戏事件枚举里的稳定常量名（大写常量不会被混淆）。
  const RED_EVENT_ADD = 'ACTIVITY_RED_PACKET_ADD_PACKET';
  const RED_EVENT_OPEN = 'ACTIVITY_RED_PACKET_OPEN_LIST';
  const RED_RETRY_MAX = 8;         // 同一个包最多试 8 次（首次 + 7 次重试，约 14 秒）
  const RED_RETRY_BASE_MS = 400;   // 失败退避：400ms 起，指数增长
  const RED_RETRY_CAP_MS = 3000;   // 单次退避上限
  const RED_SCAN_MSG = 100;   // 每个频道扫满（游戏每个频道只留 100 条）：
                              // 实测聊天共 3 个频道 —— 世界 world_*、跨服 cross_*、公会 guild_*
  const RED_SEEN_MAX = 600;   // 已处理红包 id 的缓存上限，超出就丢掉已经滚出窗口的旧记录
  const RED_STORE_KEY = 'zz_red_daily';  // 今日红包数/绿钻存在页面里，刷新页面不清零

  // ---- 百氪风格实现（第二套，界面二选一） ----
  // 目标：结构尽量贴近 gua1 的 BL_APP_SETTINGS.redPacketStats（date/claimCount/diamonds），
  // 逻辑更简单：事件优先 + 50ms 轮询、单并发、固定间隔、303005 直接暂停不重试。
  const BK_TICK_MS = 50;             // 兜底轮询间隔
  const BK_CLAIM_GAP_MS = 30;        // 两次领取之间的间隔（参考工具同款）
  const BK_MAX_INFLIGHT = 2;         // 最多同时两个请求在飞，不等待回包
  const BK_CLAIM_TIMEOUT_MS = 2000;  // 领取一直没回音就按失败收尾
  const BK_SLOW_MS = 3000;           // 303005 后暂停多久
  const BK_SEEN_MAX = 600;           // 已处理红包 id 上限
  const BK_STORE_KEY = 'bk_red_packet_daily';  // {date, claimCount, diamonds}
  // 领取请求是从哪套实现发出的：切模式后迟到的回包别记到另一套统计里
  const redRequestMode = new WeakMap();

  const MAPPING = window.__zzAssistMapping || { builds: {} };

  // 微信扫码登录：游戏在手机 UA 下不会返回 wxPcLoginLink，手机登录页就把
  // “其他登录方式 → 微信”隐藏了。这里用游戏 init 接口在 os=pc 时返回的官方
  // 扫码链接补上；state 用当前 H5 的 appid，游戏换 appid 时也能跟着变。
  const WECHAT_QR_APPID = 'wx565e856587e12457';
  const WECHAT_QR_REDIRECT = 'https%3A%2F%2Fsprogram.xnxykj.cn%2Fbox%2Fh5%2Fwxpc_login_redirect';
  let wechatLoginCheckedAt = 0;
  function wechatLoginLink() {
    let appid = '';
    try {
      const cfg = window.AladinConfig || {};
      appid = (cfg.appIdConfig && cfg.appIdConfig.h5) || '';
    } catch (_) { /* ignore */ }
    return 'https://open.weixin.qq.com/connect/qrconnect?appid=' + WECHAT_QR_APPID
      + '&redirect_uri=' + WECHAT_QR_REDIRECT
      + '&response_type=code&scope=snsapi_login&state='
      + encodeURIComponent(appid || 'wx77200645d1c7f35f') + '#wechat_redirect';
  }
  function ensureWechatLogin() {
    const at = Date.now();
    if (at - wechatLoginCheckedAt < 1000) return;
    wechatLoginCheckedAt = at;
    try {
      const frames = document.querySelectorAll('iframe');
      let phone = null;
      for (let i = 0; i < frames.length; i++) {
        if (String(frames[i].src || '').indexOf('phone.html') >= 0) { phone = frames[i]; break; }
      }
      if (!phone) return;
      const doc = phone.contentDocument;
      if (!doc) return;
      const section = doc.getElementById('other-login-section');
      if (!section) return;
      const link = window.__zzWechatLoginLink || wechatLoginLink();
      if (!link) return;
      if (localStorage.getItem('wxPcLoginLink') !== link) {
        localStorage.setItem('wxPcLoginLink', link);
      }
      if (section.style.display !== 'flex') section.style.display = 'flex';
    } catch (_) { /* 登录页结构变化时忽略 */ }
  }

  const now = () => Date.now();
  const msgOf = cause => (cause && cause.message) || String(cause);
  const today = () => {
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  };

  const state = {
    ok: true,
    ready: false,
    error: '',
    missingMapping: false,
    build: '',
    message: '',
    reg: null,
    ctx: null,
    nextProbeAt: 0,
    mob: { enabled: false, seconds: 1, reason: '尚未开启' },
    boss: { enabled: false, seconds: 3, reason: '尚未开启' },
    // BOSS 掉落宝箱：每 8 秒检查当前地图，自动开箱（会消耗宝箱次数）
    chest: {
      enabled: false, intervalMs: 8000, nextAt: 0, busy: false,
      count: 0, lastAt: 0, reason: '尚未开启',
    },
    // 解锁迷雾：把地图上的 mistLayer / mistShadowLayer 临时隐藏，换图后自动重新隐藏
    fog: { enabled: false, reason: '尚未开启', hidden: [] },
    // 只让 BOSS 打我：小怪显示节点隐藏 + 小怪配置索敌改 0，BOSS 保持原样。
    // 只碰客户端显示和配置表，不改场上单位属性、不改伤害数值。
    mobOnly: {
      enabled: false, reason: '尚未开启', hidden: [], vision: [],
      zeroed: Object.create(null), mobs: 0, bosses: 0, lastBossCount: 0,
    },
    // 实验：远程攻击。临时放大英雄攻击/视野半径，默认关闭，不持久化。
    longRange: { enabled: false, reason: '尚未开启', saved: [] },
    red: {
      enabled: false, reason: '尚未开启', today: 0, date: '', claimed: 0, failed: 0,
      pending: 0, seen: Object.create(null), lastAt: 0, available: false,
      tickMs: 20, gapMs: 0, nextClaimAt: 0,
      // 当前实现：zz=本家（精确统计）/ bk=百氪风格（简化统计）
      mode: 'zz',
      // onReceive 兜底包装是否已挂（切换实现时要还原）
      receiveHooked: false,
      // 事件订阅：event=true 表示已经挂到游戏事件总线，轮询只做兜底
      event: false, eventAt: 0, eventCount: 0, eventMiss: 0,
      newCount: 0, openCount: 0, eventPackets: 0, eventClaimable: 0,
      eventQueued: 0, eventClaimed: 0,
      // 领取队列：事件只入队，pump 按服务器频率逐个发
      queue: [], pumpTimer: 0, slowUntil: 0, slowGap: 0, slowStreak: 0,
      busApi: null, subToken: '', handlers: null, owner: null,
      cacheKey: '', limitFields: null, limitReason: '',
      // 聊天签名缓存：频道列表没变化时不再重复扫 300 条
      chatSig: null, sourcesCache: null, sourcesReady: false,
      // 失败重试：id -> { tries, at }；seen[id] = -2 表示等重试
      retry: Object.create(null),
      // 正在等的领取：id -> finish(ok)。send 包装收到真实响应码后用它结算
      claims: Object.create(null),
      lastCode: 0, lastFailId: '', failReason: '', hookId: '',
      // day：今天（用于跨天清零）；green：今日领到的绿钻；greenSeen：上一次读到的绿钻余额
      day: '', green: 0, greenSeen: null, greenUntil: 0,
      // exactGreen：从领取记录里按自己的那一行精确累加；有精确数据时只显示它
      exactGreen: 0, exactCount: 0, credit: Object.create(null),
      // 正在领取的红包详情：回包没带金额时，靠它稍后从缓存里补一次
      infos: Object.create(null),
      lastAmount: 0, amountError: '',
    },
    // 百氪风格红包：独立计数/去重/队列，不和本家实现共用 today/green
    bkRed: {
      enabled: false, reason: '尚未开启', date: '', claimCount: 0, diamonds: 0,
      exact: 0, exactCount: 0, greenSeen: null,
      seen: Object.create(null), claims: Object.create(null),
      credit: Object.create(null), infos: Object.create(null),
      queue: [], pending: 0, pumpTimer: 0, lastAt: 0, nextClaimAt: 0,
      slowUntil: 0, lastCode: 0, failReason: '', failed: 0,
      event: false, eventCount: 0, eventClaimed: 0,
      handlers: null, owner: null, busApi: null, subToken: '',
      receiveHooked: false, cacheKey: '', limitFields: null, nextCacheAt: 0,
      hookId: '', lastAmount: 0, amountError: '',
    },
    gold: { today: 0, date: '' },
    // 公会情报：查询我方/敌方据点驻守成员与三队总战力。
    guildIntel: { running: false, rows: [], error: '', done: 0, total: 0, camp: 0 },
    guildTeams: { job: null },
    // 公会迷宫首领：保存最近一次查询到的首领快照。
    // 快速复活：全灭面板出现后自动复活（道具 / 广告 / 回营地），延迟可配
    revive: {
      enabled: false,
      mode: 'item',        // item=道具复活 / ad=广告复活 / camp=放弃回营地复活
      delayMs: 500,
      scanMs: 100,         // 倒地检测间隔（30-1000ms）
      memkMs: 800,         // 调 MEMK 后等它原地复活的时长（0-5000ms）
      cooldownMs: 500,     // 每次复活完成后的冷却（0-5000ms）
      count: 0,
      reason: '尚未开启',
      phase: '',
      pendingAt: 0,
      nextTryAt: 0,
      busy: false,
      savedMapId: 0,
      lastResult: '',
      returnTo: null,
      returnNextAt: 0,
    },
    // 闪现寻怪：传送到最近的怪（或指定名字/编号的怪）
    blink: { busy: false, last: '', reason: '尚未使用' },
    // 战斗参数（参考工具同款）：默认全关，开了就要自己承担风险
    combat: {
      damage: { enabled: false, value: 1, reason: '尚未开启' },
      shield: { enabled: false, value: 0, reason: '尚未开启' },
      vision: { enabled: false, value: -1, reason: '尚未开启' },
      cooldown: { enabled: false, value: 0, reason: '尚未开启' },
    },
    map: {
      sceneId: 0,
      enterBlocked: false,
      // 死亡计时：实体编号 -> 第一次发现它死亡的时间戳（参考工具同样按单位计时）
      deathSince: Object.create(null),
      // 已经计过击杀的实体（重试重进时不要重复计数）
      deadCounted: Object.create(null),
      // 本 tick 看到的怪物：实体编号 -> info，只用于界面诊断
      seen: Object.create(null),
      // 自测用：直接排队的「已死亡」事件，下一轮 tick 当作真死处理
      fakeDeaths: [],
      // 到点该重进地图的时间戳（毫秒）；0 表示没在等
      mobAt: 0, bossAt: 0,
      lastEnterAt: 0, entering: false,
      // 这次等待是谁引起的（小怪 / BOSS），只用于界面提示
      pendingKind: '', lastAction: '', lastActionAt: 0, lastBossName: '',
      kills: { mob: 0, boss: 0 },
      // BOSS 死亡后开一个结算窗口，窗口内的金币增量才算到 BOSS 头上
      settleUntil: 0, bossGold: 0,
      goldLabel: null, goldLast: null, goldNextFindAt: 0,
    },
    timer: 0,
    redTimer: 0,
    reviveTimer: 0,
  };

  /* ------------------------------------------------------------------ *
   * 一、定位游戏：版本号 → 映射 → 服务注册表
   * ------------------------------------------------------------------ */

  /** 版本号 = assets/mainScripts/index.<hash>.js 的 hash。 */
  function detectBuild() {
    const pick = text => {
      const m = String(text || '').match(/mainScripts\/index\.([0-9a-z]+)\.js/i);
      return m ? m[1] : '';
    };
    try {
      const list = performance.getEntriesByType('resource') || [];
      for (const item of list) {
        const hit = pick(item && item.name);
        if (hit) return hit;
      }
    } catch (_) { /* ignore */ }
    try { return pick(location.href) || ''; } catch (_) { return ''; }
  }

  function mapping() {
    const builds = (MAPPING && MAPPING.builds) || {};
    if (state.build && builds[state.build]) return builds[state.build];
    return null;
  }

  /** 服务注册表：形如 e("XXXX", () => new Map([["NAME", cls.AWXW], ...])) 的工厂。 */
  function registry() {
    if (state.reg) return state.reg;
    const system = window.System;
    if (!system || typeof system.entries !== 'function') {
      throw Error('游戏尚未加载完成（未找到模块表），请进入游戏主界面后重试');
    }
    for (const pair of system.entries()) {
      const exports = pair && pair[1];
      if (!exports || (typeof exports !== 'object' && typeof exports !== 'function')) continue;
      let keys = [];
      try { keys = Object.getOwnPropertyNames(exports); } catch (_) { continue; }
      if (keys.length > 12) continue;
      for (const key of keys) {
        let value;
        try { value = exports[key]; } catch (_) { continue; }
        if (typeof value !== 'function') continue;
        let source = '';
        try { source = Function.prototype.toString.call(value); } catch (_) { continue; }
        // 注册表工厂的源码里是一长串 ["名字", xxx.AWXW]
        if (source.indexOf('new Map([["') < 0) continue;
        if ((source.match(/\],\["/g) || []).length < 100) continue;
        let map = null;
        try { map = value(); } catch (_) { continue; }
        if (map && typeof map.get === 'function' && typeof map.forEach === 'function' && map.size > 100) {
          state.reg = map;
          return map;
        }
      }
    }
    throw Error('找不到游戏服务注册表（游戏结构可能大改了）');
  }

  /** 取某个类的单例：优先用映射里记录的单例访问器，找不到再按 getter 结构找。 */
  function singletonOf(cls, preferred) {
    let cursor = cls;
    let guard = 0;
    while (cursor && guard < 8) {
      guard += 1;
      let names = [];
      try { names = Object.getOwnPropertyNames(cursor); } catch (_) { names = []; }
      for (const name of names) {
        if (name === 'prototype' || name === 'length' || name === 'name') continue;
        if (preferred && name !== preferred) continue;
        let desc = null;
        try { desc = Object.getOwnPropertyDescriptor(cursor, name); } catch (_) { continue; }
        if (!desc || typeof desc.get !== 'function') continue;
        let value = null;
        try { value = desc.get.call(cls); } catch (_) { continue; }
        if (value && typeof value === 'object') return value;
      }
      try { cursor = Object.getPrototypeOf(cursor); } catch (_) { cursor = null; }
    }
    // 映射里给的名字没找到时，再退回按结构找，兼容新版换了访问器名的版本。
    if (preferred) return singletonOf(cls, '');
    return null;
  }

  function serviceClass(name) {
    const system = window.System;
    for (const pair of system.entries()) {
      const exports = pair && pair[1];
      if (!exports) continue;
      let value;
      try { value = exports[name]; } catch (_) { continue; }
      if (typeof value === 'function' && value.prototype) return value;
    }
    return null;
  }

  /** 取任意导出（事件枚举可能是对象/数组/类，不一定函数）。 */
  function serviceExport(name) {
    const system = window.System;
    for (const pair of system.entries()) {
      const exports = pair && pair[1];
      if (!exports) continue;
      let value;
      try { value = exports[name]; } catch (_) { continue; }
      if (value !== undefined && value !== null) return value;
    }
    return null;
  }

  /** 枚举对象/类上的方法（含继承链，只取函数）。 */
  function methodsOf(owner) {
    const out = new Map();
    let cursor = owner;
    let guard = 0;
    while (cursor && cursor !== Object.prototype && guard < 8) {
      guard += 1;
      let names = [];
      try { names = Object.getOwnPropertyNames(cursor); } catch (_) { names = []; }
      for (const name of names) {
        if (name === 'constructor' || out.has(name)) continue;
        let desc = null;
        try { desc = Object.getOwnPropertyDescriptor(cursor, name); } catch (_) { continue; }
        if (desc && typeof desc.value === 'function') {
          out.set(name, desc.value);
        } else if (desc && typeof desc.get === 'function') {
          try {
            const value = owner[name];
            if (typeof value === 'function') out.set(name, value);
          } catch (_) { /* ignore */ }
        }
      }
      try { cursor = Object.getPrototypeOf(cursor); } catch (_) { cursor = null; }
    }
    return out;
  }

  /** 从事件总线自己的「编号 -> 事件名」映射里找事件编号（不写死版本字段名）。 */
  function busEventId(bus, wanted) {
    if (!bus || !wanted) return 0;
    const name = String(wanted).toUpperCase();
    const maps = [];
    const addMap = (key) => {
      let map = null;
      try { map = bus[key]; } catch (_) { return; }
      if (!map || typeof map.forEach !== 'function') return;
      if (!(map instanceof Map) && typeof map.get !== 'function' && typeof map.has !== 'function') return;
      maps.push(map);
    };
    try {
      for (const key of Object.getOwnPropertyNames(bus)) addMap(key);
    } catch (_) { /* ignore */ }
    // 兼容少数把事件表挂在通用字段上的版本。
    addMap('eventTypes');
    addMap('events');
    for (const map of maps) {
      let found = 0;
      try {
        map.forEach((value, id) => {
          if (found) return;
          const label = String(value || '').toUpperCase();
          if (label === name || label.indexOf(name) >= 0) found = Number(id);
        });
      } catch (_) { /* ignore */ }
      if (found) return found;
    }
    return 0;
  }

  const hasMethod = (owner, key) => {
    if (!owner || !key) return false;
    try { return typeof owner[key] === 'function'; } catch (_) { return false; }
  };

  function resolve() {
    if (state.ctx) return state.ctx;
    if (!state.build) {
      // 页面还没加载完 / 还在登录页：这不是映射问题，别误报成「版本没映射」
      throw Error('游戏页面还没加载完成，进入游戏主界面后会自动连接');
    }
    const map = mapping();
    if (!map) {
      state.missingMapping = true;
      throw Error(
        '该游戏版本（' + state.build + '）没有字段映射：'
        + '游戏内部字段名每版都会重新随机，需要补一条映射才能启用'
      );
    }
    const reg = registry();
    const redCfg = map.redPacket || {};
    const chatCfg = map.chat || {};

    const redPacket = reg.get(redCfg.service);
    if (!redPacket || !hasMethod(redPacket, redCfg.status) || !hasMethod(redPacket, redCfg.claim)) {
      throw Error('映射里的红包服务（' + redCfg.service + '）在游戏里对不上，需要更新该版本的映射');
    }
    let chat = reg.get(chatCfg.service) || null;
    if (chat && !(chat[chatCfg.messages] && typeof chat[chatCfg.messages].forEach === 'function')) {
      chat = null;
    }

    let hub = null;
    const hubCfg = map.hub || {};
    if (hubCfg.service) {
      const cls = serviceClass(hubCfg.service);
      if (cls) hub = singletonOf(cls, hubCfg.singleton || '');
    }

    state.ctx = { map, reg, redPacket, chat, hub, redCfg, chatCfg };
    try {
      if (state.red.mode === 'bk') installBkHooks();
      else installRedHooks();
    } catch (_) { /* 钩子失败不影响轮询兜底 */ }
    return state.ctx;
  }

  /* ------------------------------------------------------------------ *
   * 二、红包：收集聊天里的红包 → 查状态 → 领取
   * ------------------------------------------------------------------ */

  /** 游戏自己维护的「可领红包」快照 + 聊天消息里挂着的红包详情。 */
  function packetSources(force) {
    const ctx = state.ctx;
    const out = [];
    const redCfg = ctx.redCfg;

    if (redCfg.claimable) {
      try {
        const newest = ctx.redPacket[redCfg.claimable];
        if (newest && typeof newest === 'object') out.push(newest);
      } catch (_) { /* 取值器可能因为没数据抛错 */ }
    }

    if (ctx.chat) {
      const groups = ctx.chat[ctx.chatCfg.messages];
      const signatures = state.red.chatSig || (state.red.chatSig = []);
      const packetsCache = state.red.chatPackets || (state.red.chatPackets = []);
      try {
        let index = 0;
        groups.forEach(list => {
          const slot = index;
          index += 1;
          if (!Array.isArray(list)) {
            signatures[slot] = null;
            packetsCache[slot] = [];
            return;
          }
          const last = list.length ? list[list.length - 1] : null;
          const previous = signatures[slot];
          if (!force && previous && previous.list === list
            && previous.len === list.length && previous.last === last) {
            const cached = packetsCache[slot];
            if (cached && cached.length) {
              for (const packet of cached) out.push(packet);
            }
            return;
          }
          signatures[slot] = { list, len: list.length, last };
          const packets = [];
          // 扫满整段（最多 100 条）：红包可能在 24 条以外，漏了就被别人抢走
          const start = Math.max(0, list.length - RED_SCAN_MSG);
          for (let i = list.length - 1; i >= start; i -= 1) {
            const message = list[i];
            const detail = message && message[ctx.chatCfg.detail];
            const info = detail && detail[ctx.chatCfg.info];
            if (info && typeof info === 'object') packets.push(info);
          }
          packetsCache[slot] = packets;
          for (const packet of packets) out.push(packet);
        });
      } catch (_) { /* 消息结构变了就直接用快照 */ }
    }
    return out;
  }

  /** 读绿钻余额：复用抽卡映射里的余额服务（AUJP.PKQL(88)），读不到返回 null。 */
  function greenBalance() {
    try {
      const map = mapping() || {};
      const g = map.gacha;
      if (!g || !g.refresh) return null;
      const system = window.System;
      const mod = system && typeof system.get === 'function' ? system.get(g.holderModule) : null;
      const holder = mod && g.holder ? mod[g.holder] : null;
      const svc = holder && holder[g.refresh.balanceService];
      const read = svc && svc[g.refresh.balance];
      if (typeof read !== 'function') return null;
      const value = Number(read.call(svc, g.refresh.greenPid || 88));
      return Number.isFinite(value) ? value : null;
    } catch (_) {
      return null;
    }
  }

  /** 每日计数落在页面 localStorage 里：页面刷新/工具重开都接着算，跨天自动归零。 */
  function loadRedDay() {
    const day = today();
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(RED_STORE_KEY) || 'null'); } catch (_) { saved = null; }
    const sameDay = saved && saved.date === day;
    state.red.day = day;
    state.red.date = day;
    state.red.today = sameDay ? Math.max(0, Number(saved.count) || 0) : 0;
    state.red.green = sameDay ? Math.max(0, Number(saved.green) || 0) : 0;
    state.red.exactGreen = sameDay ? Math.max(0, Number(saved.exactGreen) || 0) : 0;
    state.red.exactCount = sameDay ? Math.max(0, Number(saved.exactCount) || 0) : 0;
    state.red.greenSeen = greenBalance();
    saveRedDay();
    if (state.red.enabled) {
      state.red.reason = '今日已领 ' + state.red.today + ' 个红包 · ' + redGreenValue() + ' 绿钻';
    }
  }

  /** 工具那边落盘的今日统计灌回页面：页面刷新、换运行时后数字不会退回 0。 */
  function seedRedDay(data) {
    try {
      if (!data || typeof data !== 'object') return 0;
      const day = String(data.date || '');
      if (day && day !== today()) return 0;
      const mode = data.mode === 'bk' ? 'bk' : 'zz';
      // 只灌当前实现的统计，避免把另一套的数字混进来
      if (mode !== state.red.mode) return 0;
      const count = Math.max(0, Number(data.count) || 0);
      const green = Math.max(0, Number(data.green) || 0);

      if (mode === 'bk') {
        bkRollDay();
        let changed = 0;
        if (count > state.bkRed.claimCount) { state.bkRed.claimCount = count; changed = 1; }
        if (green > state.bkRed.diamonds) { state.bkRed.diamonds = green; changed = 1; }
        if (changed) bkSaveDay();
        if (state.red.enabled && state.red.mode === 'bk') {
          state.bkRed.reason = '今日已领 ' + state.bkRed.claimCount
            + ' 个红包 · ' + bkDisplayGreen() + ' 钻石';
        }
        return changed;
      }

      rollRedDay();
      let changed = 0;
      if (count > state.red.today) { state.red.today = count; changed = 1; }
      if (changed) saveRedDay();
      if (state.red.enabled && state.red.mode === 'zz') {
        state.red.reason = '今日已领 ' + state.red.today + ' 个红包 · ' + redGreenValue() + ' 绿钻';
      }
      return changed;
    } catch (_) { return 0; }
  }

  function saveRedDay() {
    try {
      localStorage.setItem(RED_STORE_KEY, JSON.stringify({
        date: state.red.day, count: state.red.today, green: state.red.green,
        exactGreen: state.red.exactGreen, exactCount: state.red.exactCount,
      }));
    } catch (_) { /* 隐私模式写不进去就只记内存 */ }
  }

  function rollRedDay() {
    if (state.red.day !== today()) loadRedDay();
  }

  /**
   * 显示用：精确金额优先。绿钻余额增量只能算兜底 —— 余额里还会混进打怪、任务、
   * 邮件等其它绿钻收入，用它当主口径会把 4 个红包显示成 227 绿钻。
   * 精确数据一个都没有时，才退回余额增量。
   */
  function redGreenValue() {
    const exactGreen = Math.max(0, Number(state.red.exactGreen) || 0);
    if (state.red.exactCount > 0) return exactGreen;
    return Math.max(0, Number(state.red.green) || 0);
  }

  /** 当前登录角色 ID，用来从红包领取记录里找自己。 */
  function redSelfRoleId() {
    try {
      for (const pair of window.System.entries()) {
        const exp = pair && pair[1];
        if (!exp) continue;
        let keys;
        try { keys = Object.getOwnPropertyNames(exp); } catch (_) { continue; }
        for (let i = 0; i < keys.length; i += 1) {
          let value;
          try { value = exp[keys[i]]; } catch (_) { continue; }
          if (!value || typeof value !== 'object') continue;
          const model = value.HBJS || value;
          if (model && model.GZZR) return String(model.GZZR);
        }
      }
    } catch (_) { /* ignore */ }
    return '';
  }

  /** 精确记一个红包：同一个包只记一次。 */
  function creditRedAmount(id, amount) {
    if (!id) return 0;
    const credit = state.red.credit || (state.red.credit = Object.create(null));
    if (credit[id]) return 0;
    const value = Number(amount);
    if (!Number.isFinite(value) || value < 0) return 0;
    credit[id] = 1;
    rollRedDay();
    state.red.exactGreen = Math.max(0, Number(state.red.exactGreen || 0) + value);
    state.red.exactCount = Math.max(0, Number(state.red.exactCount || 0) + 1);
    state.red.lastAmount = value;
    saveRedDay();
    if (state.red.enabled) {
      state.red.reason = '今日已领 ' + state.red.today + ' 个红包 · ' + redGreenValue() + ' 绿钻';
    }
    return value;
  }

  /**
   * 找红包详情里「自己的领取记录」。
   *
   * 优先用游戏自带的查找方法（映射里的 selfRow，例如 00879 的 NIRS），它在游戏内部
   * 就是拿当前角色 ID 跟记录行的玩家 ID 比，最可靠。找不到这个方法时才退回映射里的
   * 自己标记/角色 ID —— 注意 PISQ/ACHI 这类字段很多版本其实是「手气最佳」，
   * 不是自己，所以只做最后的兜底。
   */
  function selfClaimRow(info) {
    if (!info) return null;
    const svc = state.ctx && state.ctx.redPacket;
    const cfg = (state.ctx && state.ctx.redCfg) || {};
    const method = cfg.selfRow;
    if (svc && method && typeof svc[method] === 'function') {
      try {
        const row = svc[method](info);
        if (row) return row;
      } catch (_) { /* 结构变了就退回下面的通用判断 */ }
    }
    const fields = cfg.fields || {};
    const rows = info[fields.claimList || 'JWTZ'];
    if (!Array.isArray(rows) || !rows.length) return null;
    const selfId = redSelfRoleId();
    const selfKey = fields.claimSelf || 'ACHI';
    const playerKey = fields.claimPlayer || 'GZZR';
    for (let i = 0; i < rows.length; i += 1) {
      const row = rows[i];
      if (!row) continue;
      if (row[selfKey]) return row;
      if (selfId && String(row[playerKey] || '') === selfId) return row;
    }
    return null;
  }

  /** 重新扫一遍红包列表，按编号找详情模型（缓存里的旧对象没更新时用）。 */
  function freshClaimInfo(id) {
    try {
      if (!state.ctx || !state.ready) return null;
      const fields = (state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const listKey = fields.claimList || 'JWTZ';
      const list = packetSources(true);
      for (let i = 0; i < list.length; i += 1) {
        const packet = list[i];
        if (String(packetId(packet)) === String(id) && Array.isArray(packet[listKey])) {
          return packet;
        }
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  /** 按红包编号找详情模型：领取回包 → 刚领取时留的缓存 → 重新扫一遍红包列表。 */
  function claimInfoFor(id, resp) {
    try {
      const fields = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const infoKey = fields.claimInfo || 'CZGN';
      const listKey = fields.claimList || 'JWTZ';
      const fromResp = resp && resp[infoKey];
      if (fromResp && Array.isArray(fromResp[listKey])) return fromResp;
      const cached = state.red.infos && state.red.infos[id];
      if (cached && Array.isArray(cached[listKey])) return cached;
    } catch (_) { /* ignore */ }
    return freshClaimInfo(id);
  }

  /** 找到这个红包里自己那一行；对象没刷新时再强制扫一次。 */
  function claimedRowFor(id, resp) {
    const info = claimInfoFor(id, resp);
    let row = info && selfClaimRow(info);
    if (!row) {
      const fresh = freshClaimInfo(id);
      if (fresh) row = selfClaimRow(fresh);
    }
    return row;
  }

  /** 从领取详情里找自己那一行的金额，精确累加；解析不到返回 0（之后从缓存补）。 */
  function creditFromClaimResponse(request, resp) {
    try {
      const fields = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const id = String(request[fields.id || 'FDUU']);
      const row = claimedRowFor(id, resp);
      if (!row) return 0;
      const value = Number(row[fields.claimAmount || 'PHKL']);
      if (!Number.isFinite(value)) return 0;
      return creditRedAmount(id, value);
    } catch (cause) {
      state.red.amountError = '解析红包金额失败：' + msgOf(cause);
      return 0;
    }
  }

  /** 回包没带金额时，稍后从游戏缓存里再找一次；同一个包由 creditRedAmount 去重。 */
  function creditFromCache(id) {
    if (!id || (state.red.credit && state.red.credit[id])) return 0;
    try {
      const fields = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const row = claimedRowFor(id, null);
      if (!row) return 0;
      const value = Number(row[fields.claimAmount || 'PHKL']);
      if (!Number.isFinite(value)) return 0;
      return creditRedAmount(id, value);
    } catch (_) { return 0; }
  }

  /**
   * 旧版本按「余额增量」记绿钻，数字可能虚高；新版本第一次拿到精确金额时，
   * 用游戏缓存里今天的领取记录把已经领过的包重算一遍，界面立刻回到真实值。
   * （缓存里按红包时间倒序取最近 today 个，红包基本都是出现就领，误差很小。）
   */
  function reconcileRedDay() {
    try {
      if (!state.ready || state.red.today <= 0) return 0;
      rollRedDay();
      if (state.red.exactCount > 0) return 0;
      const fields = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const timeKey = fields.time || 'GJQI';
      const amountKey = fields.claimAmount || 'PHKL';
      const seen = Object.create(null);
      const rows = [];
      const list = packetSources(true);
      for (let i = 0; i < list.length; i += 1) {
        const info = list[i];
        const id = packetId(info);
        if (!id || seen[id]) continue;
        const row = selfClaimRow(info);
        if (!row) continue;
        const value = Number(row[amountKey]);
        if (!Number.isFinite(value)) continue;
        seen[id] = 1;
        rows.push({ time: Number(info[timeKey]) || 0, amount: value });
      }
      if (!rows.length) return 0;
      rows.sort((a, b) => b.time - a.time);
      const take = rows.slice(0, Math.max(1, state.red.today));
      let sum = 0;
      for (let i = 0; i < take.length; i += 1) sum += take[i].amount;
      state.red.exactGreen = sum;
      state.red.exactCount = take.length;
      // 余额口径已经不可信，清掉，避免以后精确数据缺失时又冒出虚高值。
      state.red.green = 0;
      saveRedDay();
      if (state.red.enabled) {
        state.red.reason = '今日已领 ' + state.red.today + ' 个红包 · ' + redGreenValue() + ' 绿钻';
      }
      return take.length;
    } catch (_) { return 0; }
  }

  /** 用绿钻余额的增量算「领取到多少绿钻」：只在没有精确数据时兜底。 */
  function syncRedGreen() {
    const balance = greenBalance();
    if (balance === null) return;
    if (state.red.greenSeen === null || balance < state.red.greenSeen) {
      state.red.greenSeen = balance;
      return;
    }
    const delta = balance - state.red.greenSeen;
    if (delta <= 0) return;
    state.red.greenSeen = balance;
    state.red.green = Math.max(0, Number(state.red.green || 0) + delta);
    saveRedDay();
    if (state.red.enabled) {
      state.red.reason = '今日已领 ' + state.red.today + ' 个红包 · ' + redGreenValue() + ' 绿钻';
    }
  }

  function packetId(info) {
    const key = (state.ctx && state.ctx.redCfg.fields && state.ctx.redCfg.fields.id) || '';
    if (!key) return '';
    const value = info[key];
    return value === undefined || value === null ? '' : String(value);
  }

  /** 领取失败：按指数退避重试；只有试满 RED_RETRY_MAX 次才永久跳过。 */
  function retryRed(id) {
    const retry = state.red.retry || (state.red.retry = Object.create(null));
    if (state.red.skipRetry && state.red.skipRetry[id]) {
      // 303005 是服务器限速，重试只会让限速更严重；这个包直接放掉，等后续新包。
      delete state.red.skipRetry[id];
      state.red.failed += 1;
      state.red.seen[id] = -1;
      delete retry[id];
      return;
    }
    const item = retry[id] || { tries: 0 };
    item.tries += 1;
    state.red.failed += 1;
    if (item.tries >= RED_RETRY_MAX) {
      state.red.seen[id] = -1;
      delete retry[id];
      return;
    }
    state.red.seen[id] = -2;
    const delay = Math.min(
      RED_RETRY_CAP_MS,
      Math.round(RED_RETRY_BASE_MS * Math.pow(1.8, item.tries - 1))
    );
    item.at = now() + delay;
    retry[id] = item;
  }

  /** 领取方法的返回值代表成功/失败；null = 判断不了，等 send 包装里的响应码。 */
  function claimVerdict(value) {
    if (value === true) return true;
    if (value === false || value === null || value === undefined) return null;
    // 0 既可能是成功码也可能是失败码，判断不了就交给 send 包装的真实响应码
    if (typeof value === 'number') return value === 1 ? true : (value === 0 ? null : false);
    if (typeof value === 'string') {
      if (!/^\d+$/.test(value)) return null;
      return Number(value) === 1 ? true : (Number(value) === 0 ? null : false);
    }
    if (typeof value === 'object') {
      const respCfg = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.response) || {};
      const wrap = respCfg.wrapper ? value[respCfg.wrapper] : null;
      let code = wrap && respCfg.code ? Number(wrap[respCfg.code]) : NaN;
      if (!Number.isFinite(code) && value.code !== undefined) code = Number(value.code);
      if (Number.isFinite(code)) return code === 0;
    }
    return null;
  }

  function claim(info) {
    const ctx = state.ctx;
    const fields = ctx.redCfg.fields || {};
    const id = packetId(info);
    if (!id) return;
    if (state.red.claims[id]) return;   // 同一个包已经有一个请求在飞
    state.red.infos[id] = info;         // 回包没金额时靠它之后补
    state.red.pending += 1;
    let settled = false;
    const success = () => {
      delete state.red.retry[id];
      state.red.seen[id] = 1;
      state.red.lastCode = 0;
      state.red.failReason = '';
      rollRedDay();
      state.red.claimed += 1;
      state.red.today += 1;
      state.red.date = today();
      saveRedDay();
      // 精确金额：回包解析到就直接记；没解析到就在缓存更新后再找几次。
      // creditRedAmount 按红包编号去重，多找几次不会重复累加。
      setTimeout(() => { try { creditFromCache(id); } catch (_) { /* ignore */ } }, 0);
      setTimeout(() => { try { creditFromCache(id); } catch (_) { /* ignore */ } }, 350);
      setTimeout(() => { try { creditFromCache(id); } catch (_) { /* ignore */ } }, 1200);
      setTimeout(() => {
        try { if (state.red.infos) delete state.red.infos[id]; } catch (_) { /* ignore */ }
      }, 5000);
      // 余额更新可能比 Promise 晚一点，接下来几轮都对一次余额
      state.red.greenUntil = now() + 2500;
      setTimeout(() => { try { syncRedGreen(); } catch (_) { /* ignore */ } }, 0);
      // 领取后游戏会刷新红包缓存；低频补扫一次，防止 open-list 事件缺失时漏包。
      if (state.red.event && now() >= (state.red.nextCacheAt || 0)) {
        state.red.nextCacheAt = now() + 100;
        setTimeout(() => {
          try { if (state.red.enabled) scanRedCache(); } catch (_) { /* ignore */ }
        }, 0);
      }
      state.red.reason = '今日已领 ' + state.red.today + ' 个红包 · ' + redGreenValue() + ' 绿钻';
    };
    const finish = (ok, terminal) => {
      if (settled) return;
      settled = true;
      if (state.red.claims[id] === finish) delete state.red.claims[id];
      state.red.pending = Math.max(0, state.red.pending - 1);
      if (ok) {
        success();
      } else if (terminal) {
        // 服务器明确返回失败（已领完/已领过/无效/太快）：重试只会白耗限流额度
        state.red.seen[id] = -1;
        state.red.failed += 1;
        delete state.red.retry[id];
        if (state.red.skipRetry) delete state.red.skipRetry[id];
      } else {
        retryRed(id);
      }
      schedulePump(0);
    };
    state.red.claims[id] = finish;
    try {
      // 第 4 个参数是游戏的失败回调；传空函数，避免服务器返回 303005 时内部调用 undefined 抛错
      const done = ctx.redPacket[ctx.redCfg.claim](
        id, info[fields.channel], info[fields.type], function () {}
      );
      const settleValue = value => {
        const verdict = claimVerdict(value);
        if (verdict === true) finish(true);
        else if (verdict === false) finish(false, true);
        // null：返回值看不出来，交给 send 包装里的真实响应码
      };
      if (done && typeof done.then === 'function') {
        done.then(settleValue, () => finish(false));
      } else {
        settleValue(done);
      }
      // 兜底：响应码一直没来（没走 send、页面卡住）也别把 pending 卡死
      setTimeout(() => finish(false), CLAIM_TIMEOUT_MS);
    } catch (cause) {
      state.red.reason = '领取调用失败：' + msgOf(cause);
      finish(false, true);
    }
  }

  /** 事件/轮询只负责把红包放进队列；真正发请求由 pumpClaims 按频率控制。 */
  function requestClaim(info, fromEvent, urgent) {
    if (!state.red.enabled || state.red.mode !== 'zz') return false;
    if (redAtDailyLimit()) {
      state.red.reason = '今日红包已达上限，等待次日恢复';
      return false;
    }
    const id = packetId(info);
    if (!id) return false;
    const known = state.red.seen[id];
    if (known !== undefined && known !== -2) return false;
    if (state.red.claims[id]) return false;
    const queue = state.red.queue || (state.red.queue = []);
    for (const item of queue) {
      if (item && item.id === id) return false;
    }
    if (queue.length >= CLAIM_QUEUE_MAX) return false;
    const item = { info, id, fromEvent: !!fromEvent, urgent: !!urgent, at: now() };
    // 新包事件优先插到队首：别让聊天缓存里的老包先把限流额度吃掉
    if (urgent) queue.unshift(item);
    else queue.push(item);
    if (fromEvent) state.red.eventQueued += 1;
    schedulePump(0);
    return true;
  }

  function schedulePump(ms) {
    if (state.red.pumpTimer) return;
    state.red.pumpTimer = setTimeout(() => {
      state.red.pumpTimer = 0;
      try { pumpClaims(); } catch (_) { /* ignore */ }
    }, Math.max(0, Number(ms) || 0));
  }

  /** 按「并发上限 + 请求间隔」把队列里的红包发出去；遇到 303005 自动降速。 */
  function pumpClaims() {
    if (!state.red.enabled || state.red.mode !== 'zz') return;
    const queue = state.red.queue || (state.red.queue = []);
    if (!queue.length) return;
    const slow = now() < (state.red.slowUntil || 0);
    const cap = slow ? 1 : CLAIM_MAX_INFLIGHT;
    const gap = slow
      ? Math.max(CLAIM_SLOW_GAP_MS, state.red.slowGap || 0)
      : Math.max(CLAIM_GAP_MS, state.red.gapMs || 0);
    if (state.red.pending >= cap) {
      schedulePump(20);
      return;
    }
    const nowMs = now();
    // 新包事件优先：不等上一个包的间隔，立刻发（但仍受并发上限和降速约束）
    const urgentFirst = !slow && !!(queue[0] && queue[0].urgent);
    if (!urgentFirst && nowMs < (state.red.nextClaimAt || 0)) {
      schedulePump(Math.max(5, state.red.nextClaimAt - nowMs));
      return;
    }
    while (queue.length && state.red.pending < cap) {
      const item = queue.shift();
      if (!item || !item.info) continue;
      const id = item.id || packetId(item.info);
      if (!id || state.red.claims[id]) continue;
      const known = state.red.seen[id];
      if (known !== undefined && known !== -2) continue;
      // 事件里的新包不查状态：状态缓存可能还没更新，查一次就可能错过
      if (!item.urgent) {
        let status = -1;
        try {
          status = Number(state.ctx.redPacket[state.ctx.redCfg.status](item.info));
        } catch (_) { continue; }
        const claimable = Number((state.ctx.map.statusCodes || {}).claimable);
        if (status !== claimable) {
          if (status === 2 || status === 3 || status === 4) state.red.seen[id] = status;
          continue;
        }
      }
      state.red.seen[id] = 9;
      state.red.lastAt = nowMs;
      state.red.nextClaimAt = nowMs + gap;
      if (item.fromEvent) state.red.eventClaimed += 1;
      claim(item.info);
      // 一次只发一个；下一个等 finish 或 nextClaimAt 到点再发。
      break;
    }
    if (queue.length) {
      schedulePump(Math.max(5, (state.red.nextClaimAt || 0) - now()));
    }
  }

  function pruneRedSeen(list) {
    const seen = state.red.seen;
    const keys = Object.keys(seen);
    if (keys.length <= RED_SEEN_MAX) return;
    // 只保留还留在聊天窗口里的包：丢掉的都是已经滚出窗口的老记录，
    // 不会像以前那样「全清之后把 300 条全部重查一遍」卡住新包。
    const live = Object.create(null);
    for (const info of list || []) {
      const id = packetId(info);
      if (id) live[id] = 1;
    }
    for (const id of keys) {
      if (!live[id]) delete seen[id];
    }
    if (state.red.retry) {
      for (const id of Object.keys(state.red.retry)) {
        if (!live[id]) delete state.red.retry[id];
      }
    }
    // 窗口本身超过上限时（理论上不会），再丢掉最早的一部分
    const left = Object.keys(seen);
    if (left.length > RED_SEEN_MAX) {
      for (let i = 0; i < left.length - RED_SEEN_MAX; i += 1) delete seen[left[i]];
    }
  }

  /** 按红包自身的发送时间取排序值（新的优先）；没有时间字段就保持原顺序。 */
  /** 从 onReceive 事件参数里尽量直接取出红包对象，省掉全量扫描。 */
  function redExtractFromEvent(args) {
    const cfg = state.ctx && state.ctx.redCfg;
    if (!cfg) return null;
    const fields = cfg.fields || {};
    if (!fields.id) return null;
    function looksLikePacket(obj) {
      if (!obj || typeof obj !== 'object') return false;
      if (obj[fields.id] === undefined) return false;
      return obj[fields.channel] !== undefined || obj[fields.type] !== undefined
        || obj[fields.total] !== undefined || obj[fields.expire] !== undefined;
    }
    function find(obj, depth) {
      if (!obj || typeof obj !== 'object' || depth > 3) return null;
      if (looksLikePacket(obj)) return obj;
      let keys = [];
      try { keys = Object.keys(obj); } catch (_) { return null; }
      for (const key of keys) {
        const value = obj[key];
        if (value && typeof value === 'object') {
          const hit = find(value, depth + 1);
          if (hit) return hit;
        }
      }
      return null;
    }
    for (const arg of args) {
      if (!arg || typeof arg !== 'object') continue;
      const hit = find(arg, 0);
      if (hit) return hit;
    }
    // 有些版本回调是 (id, channel, type)
    if (args.length >= 2) {
      const first = args[0];
      if ((typeof first === 'string' || typeof first === 'number') && String(first)) {
        const info = {};
        info[fields.id] = first;
        if (args[1] !== undefined) info[fields.channel] = args[1];
        if (args[2] !== undefined) info[fields.type] = args[2];
        if (args[3] !== undefined) info[fields.total] = args[3];
        if (args[4] !== undefined) info[fields.expire] = args[4];
        return info;
      }
    }
    return null;
  }

  function redTime(info, fields) {
    const key = fields && fields.time;
    if (!key) return 0;
    const value = Number(info[key]);
    return Number.isFinite(value) ? value : 0;
  }

  /** 统一挑出真正的道具红包：编号必须有，类型字段存在时必须是 1。 */
  function redValidPacket(packet) {
    if (!packet || typeof packet !== 'object') return null;
    const fields = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.fields) || {};
    if (!fields.id) return null;
    const id = packet[fields.id];
    if (id === undefined || id === null || id === '') return null;
    if (fields.type && packet[fields.type] !== undefined
      && Number(packet[fields.type]) !== 1) return null;
    return packet;
  }

  /** 事件通知 -> 红包详情。兼容参考工具的 hb_xiaoxi/hb_xiangqing 和本项目的 chat.detail/info。 */
  function redPacketFromNotification(notification) {
    if (!notification || typeof notification !== 'object') return null;
    const ctx = state.ctx;
    if (!ctx) return null;
    const chatCfg = ctx.chatCfg || {};
    const redCfg = ctx.redCfg || {};
    try {
      const detail = notification[chatCfg.detail];
      const packet = detail && detail[chatCfg.info];
      const valid = redValidPacket(packet);
      if (valid) return valid;
    } catch (_) { /* 继续找 */ }
    try {
      const detailKey = redCfg.hb_xiaoxi || redCfg.detail;
      const infoKey = redCfg.hb_xiangqing || redCfg.info;
      if (detailKey && infoKey) {
        const packet = notification[detailKey]
          && notification[detailKey][infoKey];
        const valid = redValidPacket(packet);
        if (valid) return valid;
      }
    } catch (_) { /* 继续找 */ }
    return redValidPacket(redExtractFromEvent([notification]));
  }

  /** 从 register/onReceive 源码和事件总线结构里找订阅入口、事件号、缓存字段、每日上限字段。 */
  function redEventApi(svc, bus) {
    const out = { sub: '', unsub: '', add: 0, open: 0, cache: '', limits: [] };
    const map = mapping() || {};
    const redCfg = map.redPacket || {};
    const hubCfg = map.hub || {};
    if (redCfg.subscribe) out.sub = String(redCfg.subscribe);
    if (redCfg.unsubscribe) out.unsub = String(redCfg.unsubscribe);

    const enums = hubCfg.events ? serviceExport(hubCfg.events) : null;
    function enumId(name) {
      if (!enums) return 0;
      try { if (enums[name] !== undefined) return Number(enums[name]); } catch (_) { /* ignore */ }
      try {
        for (const key of Object.keys(enums)) {
          if (String(enums[key]) === name) return Number(key);
          if (String(key).toUpperCase() === String(name).toUpperCase()) return Number(enums[key]);
        }
      } catch (_) { /* ignore */ }
      return 0;
    }

    out.add = Number(redCfg.eventAdd) || busEventId(bus, RED_EVENT_ADD) || enumId(RED_EVENT_ADD);
    out.open = Number(redCfg.eventOpen) || busEventId(bus, RED_EVENT_OPEN) || enumId(RED_EVENT_OPEN);

    let regSrc = '';
    try { regSrc = String(svc[redCfg.register] || ''); } catch (_) { /* ignore */ }
    if (!out.sub && regSrc) {
      const m = /\.([A-Za-z0-9_$]+)\(\s*[^,;]{0,120}\.ACTIVITY_RED_PACKET_ADD_PACKET/.exec(regSrc);
      if (m) out.sub = m[1];
    }

    let recvSrc = '';
    try { recvSrc = String(svc[redCfg.onReceive] || ''); } catch (_) { /* ignore */ }
    if (!out.cache) {
      const m = /this\.([A-Za-z0-9_$]+)\[/.exec(recvSrc);
      if (m) out.cache = m[1];
    }
    if (!out.limits.length && recvSrc) {
      const re = /this\.([A-Za-z0-9_$]{4})\s*!=\s*[A-Za-z0-9_$]+\.[A-Za-z0-9_$]+\.[A-Za-z0-9_$]+\)\s*return/g;
      let m;
      while ((m = re.exec(recvSrc)) && out.limits.length < 3) out.limits.push(m[1]);
    }

    const methods = methodsOf(bus);
    if (!out.sub) {
      for (const [name, fn] of methods) {
        const source = String(fn);
        if (/\.on\s*\(/.test(source) && /event type/.test(source)) {
          out.sub = name;
          break;
        }
      }
    }
    if (!out.unsub) {
      for (const [name, fn] of methods) {
        if (/\.off\s*\(/.test(String(fn))) {
          out.unsub = name;
          break;
        }
      }
    }

    if (!out.cache) {
      const detail = (state.ctx && state.ctx.chatCfg && state.ctx.chatCfg.detail) || '';
      const info = (state.ctx && state.ctx.chatCfg && state.ctx.chatCfg.info) || '';
      try {
        for (const key of Object.getOwnPropertyNames(svc)) {
          const value = svc[key];
          if (!value || typeof value !== 'object' || Array.isArray(value)) continue;
          const sample = Object.values(value)[0];
          if (sample && detail && info && sample[detail] && sample[detail][info]) {
            out.cache = key;
            break;
          }
        }
      } catch (_) { /* ignore */ }
    }
    return out;
  }

  function redAtDailyLimit() {
    const ctx = state.ctx;
    const fields = state.red.limitFields;
    if (!ctx || !fields || !fields.length) return false;
    for (const key of fields) {
      try {
        const value = Number(ctx.redPacket[key]);
        if (value === 2 || value === 3) {
          state.red.limitReason = key;
          return true;
        }
      } catch (_) { /* ignore */ }
    }
    return false;
  }

  /** 事件/缓存路径的统一领取入口：自己查状态、自己触发，不受全局轮询拖累。 */
  function claimPacketNow(info, fromEvent) {
    if (!state.red.enabled || state.red.mode !== 'zz') return false;
    const ctx = state.ctx;
    if (!ctx) return false;
    const packet = redValidPacket(info);
    if (!packet) return false;
    if (redAtDailyLimit()) {
      state.red.reason = '今日红包已达上限，等待次日恢复';
      return false;
    }
    const id = packetId(packet);
    if (!id) return false;
    const known = state.red.seen[id];
    if (known !== undefined && known !== -2) return false;
    if (state.red.claims[id]) return false;
    const claimable = (ctx.map.statusCodes || {}).claimable;
    let status = -1;
    try { status = Number(ctx.redPacket[ctx.redCfg.status](packet)); } catch (_) { return false; }
    if (status !== Number(claimable)) {
      /* 0/未知状态不缓存，等下一次事件或轮询再查 */
      if (status === 2 || status === 3 || status === 4) state.red.seen[id] = status;
      return false;
    }
    if (fromEvent) state.red.eventClaimable += 1;
    return requestClaim(packet, true);
  }

  /** 扫描游戏自己的红包通知缓存：开启、领取列表更新时补扫，避免漏掉聊天列表更新前的包。 */
  function scanRedCache() {
    const ctx = state.ctx;
    if (!ctx || !state.red.enabled || state.red.mode !== 'zz') return 0;
    const key = state.red.cacheKey;
    if (!key) return 0;
    let cache = null;
    try { cache = ctx.redPacket[key]; } catch (_) { return 0; }
    if (!cache || typeof cache !== 'object' || Array.isArray(cache)) return 0;
    let claimed = 0;
    let list = [];
    try { list = Object.values(cache); } catch (_) { return 0; }
    for (const notification of list) {
      const packet = redPacketFromNotification(notification);
      if (packet && claimPacketNow(packet)) claimed += 1;
    }
    return claimed;
  }

  /** 关闭事件订阅；保留游戏自身监听，只移除本工具挂的回调。 */
  function stopRedEvents() {
    const ctx = state.ctx;
    const api = state.red.busApi;
    if (ctx && ctx.hub && api && api.unsub
      && typeof ctx.hub[api.unsub] === 'function' && state.red.handlers) {
      for (const item of state.red.handlers) {
        try { ctx.hub[api.unsub](item.event, item.handler, state.red.owner); } catch (_) { /* ignore */ }
      }
    }
    state.red.handlers = null;
    state.red.event = false;
    state.red.subToken = '';
    // onReceive 兜底包装只属于当前实现，切走时还原，避免另一套装不上
    if (state.red.receiveHooked && ctx && ctx.redCfg && ctx.redPacket) {
      try {
        const recv = ctx.redCfg.onReceive;
        if (recv && ctx.redPacket.__zzOrigRecv) {
          ctx.redPacket[recv] = ctx.redPacket.__zzOrigRecv;
          ctx.redPacket.__zzOrigRecv = null;
        }
      } catch (_) { /* ignore */ }
    }
    state.red.receiveHooked = false;
    state.red.claims = Object.create(null);
    state.red.pending = 0;
    if (state.red.pumpTimer) {
      try { clearTimeout(state.red.pumpTimer); } catch (_) { /* ignore */ }
      state.red.pumpTimer = 0;
    }
    if (state.red.queue) state.red.queue.length = 0;
    try { stopBkEvents(); } catch (_) { /* ignore */ }
  }

  function tickRed(force) {
    if (state.red.mode === 'bk') {
      try { tickBkRed(force); } catch (cause) {
        state.bkRed.reason = '红包异常：' + msgOf(cause);
      }
      return;
    }
    rollRedDay();
    if (!state.red.enabled || !state.ready) return;
    if (state.red.greenUntil && now() < state.red.greenUntil) syncRedGreen();
    if (redAtDailyLimit()) {
      state.red.reason = '今日红包已达上限，等待次日恢复';
      return;
    }
    // 事件负责即时触发；轮询继续按设置频率兜底，不能因为事件频繁就停掉。
    // （实测 ADD_PACKET 事件大量是旧包/不可领包，单靠它会漏新包。）

    // 开启 / 领取列表更新时先补扫游戏自己的通知缓存，比聊天列表更早。
    if (force) {
      try { scanRedCache(); } catch (_) { /* ignore */ }
    }

    let list = [];
    try { list = packetSources(force); } catch (_) { return; }
    state.red.available = list.length > 0;
    if (!list.length) return;
    pruneRedSeen(list);

    const claimable = (state.ctx.map.statusCodes || {}).claimable;
    const fields = (state.ctx.redCfg && state.ctx.redCfg.fields) || {};
    const nowMs = now();
    const candidates = [];
    for (const info of list) {
      const id = packetId(info);
      if (!id) continue;
      if (fields.type && info[fields.type] !== undefined
        && Number(info[fields.type]) !== 1) continue;
      const known = state.red.seen[id];
      if (known !== undefined && known !== -2) continue;
      if (known === -2) {
        const item = state.red.retry[id];
        if (item && nowMs < item.at) continue;
      }
      let status = -1;
      try { status = state.ctx.redPacket[state.ctx.redCfg.status](info); } catch (_) { continue; }
      const code = Number(status);
      if (code !== Number(claimable)) {
        // 0 / 未知状态不缓存：红包刚进聊天时状态可能还没同步，
        // 缓存成「不可领」就永久漏了；只有 2/3/4 是确定结果。
        if (code === 2 || code === 3 || code === 4) {
          state.red.seen[id] = code;
          if (state.red.retry) delete state.red.retry[id];
        }
        continue;
      }
      candidates.push({ info, id, ts: redTime(info, fields), seq: candidates.length });
    }
    // 新包优先：刚发出来的 10 个名额都在，老包可能已经快满
    candidates.sort((a, b) => (b.ts - a.ts) || (a.seq - b.seq));

    // 先把这一轮可领的放进队列，pumpClaims 再按服务器频率发。
    for (const item of candidates) requestClaim(item.info, false);
  }

  /** 按当前间隔重启红包定时器（开启/改间隔时用）。 */
  function resetRedTimer() {
    if (state.redTimer) {
      clearInterval(state.redTimer);
      state.redTimer = 0;
    }
    const ms = state.red.mode === 'bk'
      ? BK_TICK_MS
      : Math.max(5, Math.min(50, Number(state.red.tickMs) || 20));
    state.redTimer = setInterval(() => {
      if (!state.red.enabled || !state.ready) return;
      try { tickRed(); } catch (cause) { state.red.reason = '红包异常：' + msgOf(cause); }
    }, ms);
    if (window.__zzAssist) window.__zzAssist.__redTimer = state.redTimer;
  }

  /** 复活专用定时器：可自定义检测间隔（30-1000ms），关闭复活时停掉。 */
  function resetReviveTimer() {
    if (state.reviveTimer) {
      clearInterval(state.reviveTimer);
      state.reviveTimer = 0;
    }
    if (!state.revive.enabled) {
      if (window.__zzAssist) window.__zzAssist.__reviveTimer = 0;
      return;
    }
    const ms = Math.max(30, Math.min(1000, Number(state.revive.scanMs) || REVIVE_TICK_MS));
    state.reviveTimer = setInterval(() => {
      if (!state.revive.enabled || !state.ready) return;
      try { tickRevive(); } catch (cause) { state.revive.reason = '复活异常：' + msgOf(cause); }
    }, ms);
    if (window.__zzAssist) window.__zzAssist.__reviveTimer = state.reviveTimer;
  }

  /**
   * 领取请求的 send 包装：本家和百氪风格共用，按 claims 表分发。
   * 只装一次，避免切实现时包了两层。
   */
  function ensureRedSendHook() {
    const ctx = state.ctx;
    if (!ctx || !ctx.redPacket || !ctx.redCfg) return;
    const svc = ctx.redPacket;
    const send = ctx.redCfg.send;
    if (!send || typeof svc[send] !== 'function' || svc.__zzOrigSend) return;
    const origSend = svc[send];
    svc.__zzOrigSend = origSend;
    svc[send] = function (request) {
      const promise = origSend.apply(this, arguments);
      try {
        const fields = ctx.redCfg.fields || {};
        const respCfg = ctx.redCfg.response || {};
        // 领取请求是带「红包编号/频道/类型」的请求；详情请求没有类型字段，排除掉
        if (promise && typeof promise.then === 'function'
          && request && request[fields.id] !== undefined
          && request[fields.type] !== undefined) {
          const claimId = String(request[fields.id]);
          // 发请求时记下是哪套实现，切模式后迟到的回包也不会串到另一套统计
          let sentMode = state.bkRed.claims[claimId] ? 'bk'
            : (state.red.claims[claimId] ? 'zz' : '');
          try { if (sentMode) redRequestMode.set(request, sentMode); } catch (_) { /* ignore */ }
          promise.then(resp => {
            const wrap = resp && respCfg.wrapper ? resp[respCfg.wrapper] : null;
            const code = wrap && respCfg.code ? Number(wrap[respCfg.code]) : null;
            let mode = '';
            try { mode = redRequestMode.get(request) || ''; } catch (_) { /* ignore */ }
            if (!mode) mode = state.red.mode;   // 手动领取：按当前实现记账

            // 百氪风格：只管自己的 claims 表
            if (mode === 'bk') {
              const bkFinish = state.bkRed.claims[claimId];
              if (code !== null && code !== 0) {
                if (bkFinish) {
                  state.bkRed.lastCode = code;
                  state.bkRed.failReason = '领取失败：服务器返回 ' + code;
                  if (Number(code) === 303005) {
                    state.bkRed.slowUntil = now() + BK_SLOW_MS;
                    state.bkRed.reason = '服务器提示操作太快，已暂停 '
                      + Math.round(BK_SLOW_MS / 1000) + ' 秒';
                  }
                  bkFinish(false, code);
                }
              } else if (bkFinish) {
                try { bkCreditFromResponse(request, resp); } catch (_) { /* ignore */ }
                bkFinish(true, 0);
              } else if (state.red.mode === 'bk') {
                // 已经停掉但回包才到：仍在百氪风格时才记，避免串到本家
                try { bkCreditFromResponse(request, resp); } catch (_) { /* ignore */ }
              }
              return;
            }

            // 本家实现：保留原来的精确金额 / 303005 逻辑
            const finish = state.red.claims[claimId];
            if (code !== null && code !== 0) {
              state.red.lastCode = code;
              state.red.lastFailId = claimId;
              state.red.failReason = '领取失败：服务器返回 ' + code;
              if (Number(code) === 303005) {
                const streak = Math.min(10, (state.red.slowStreak || 0) + 1);
                state.red.slowStreak = streak;
                const gap = Math.min(400, CLAIM_SLOW_GAP_MS + (streak - 1) * 60);
                state.red.slowUntil = now() + Math.min(20000, CLAIM_SLOW_MS + (streak - 1) * 2500);
                state.red.slowGap = gap;
                state.red.reason = '服务器提示操作太快，已自动降速（' + gap + 'ms，这个包不重试）';
              }
              // 服务器明确失败（已领完/已领过/无效/太快）都不重试，避免白耗限流额度
              if (finish) finish(false, true);
            } else {
              state.red.slowStreak = Math.max(0, (state.red.slowStreak || 0) - 1);
              // 已经切到百氪风格时，迟到的本家回包不要再记到本家统计里
              if (state.red.mode === 'zz') {
                creditFromClaimResponse(request, resp);
              }
              if (finish) finish(true);
            }
          }, () => {
            let mode = '';
            try { mode = redRequestMode.get(request) || ''; } catch (_) { /* ignore */ }
            if (!mode) mode = state.red.mode;
            if (mode === 'bk') {
              state.bkRed.failReason = '领取请求失败（网络）';
              if (state.bkRed.claims[claimId]) state.bkRed.claims[claimId](false, 0);
              return;
            }
            state.red.failReason = '领取请求失败（网络）';
            if (state.red.claims[claimId]) state.red.claims[claimId](false);
          });
        }
      } catch (_) { /* ignore */ }
      return promise;
    };
  }

  /**
   * 红包事件钩子：
   *   1) 优先直接订阅游戏事件总线（参考工具同款）：红包新增事件一到就领，不等轮询；
   *   2) 订阅不到时才退回「包 onReceive + 重跑 register」的兼容路径；
   *   3) 同时包 send，记下服务器返回码，判断是「已抢完」还是「请求太快」。
   */
  function installRedHooks() {
    try {
      const ctx = state.ctx;
      if (!ctx || !ctx.redPacket || !ctx.redCfg) return;
      const svc = ctx.redPacket;
      const bus = ctx.hub;
      const api = redEventApi(svc, bus);
      const token = [
        (typeof STAMP === 'string' ? STAMP : String(VERSION)),
        VERSION,
        state.build || '',
        api.sub || '', api.unsub || '', api.add || 0, api.open || 0, api.cache || '',
      ].join('|');

      // 映射/版本变化时先拆掉上一轮挂在事件总线上的回调。
      if (state.red.subToken && state.red.subToken !== token) {
        try { stopRedEvents(); } catch (_) { /* ignore */ }
      }
      state.red.busApi = api;
      state.red.cacheKey = api.cache || '';
      state.red.limitFields = api.limits && api.limits.length ? api.limits : null;

      // 拆旧运行时留下的 onReceive/send 包装。
      if (svc.__zzRedHookId && svc.__zzRedHookId !== token) {
        try {
          if (svc.__zzOrigRecv && ctx.redCfg.onReceive) {
            svc[ctx.redCfg.onReceive] = svc.__zzOrigRecv;
          }
        } catch (_) { /* ignore */ }
        try {
          if (svc.__zzOrigSend && ctx.redCfg.send) svc[ctx.redCfg.send] = svc.__zzOrigSend;
        } catch (_) { /* ignore */ }
        svc.__zzOrigRecv = null;
        svc.__zzOrigSend = null;
      }

      // send 包装只装一次，用来识别领取失败 / 统计精确金额（两套实现共用）。
      ensureRedSendHook();

      // ---- 优先：直接订阅游戏事件总线（NHJB.IZBA / KCAR.NENM ...） ----
      let subscribed = state.red.event && state.red.subToken === token;
      if (!subscribed && bus && api.sub && typeof bus[api.sub] === 'function'
        && (api.add || api.open)) {
        state.red.owner = state.red.owner || {};
        const handlers = [];
        const onNew = function (notification) {
          state.red.eventAt = now();
          state.red.eventCount += 1;
          state.red.newCount += 1;
          if (!state.red.enabled) return;
          try {
            const packet = redPacketFromNotification(notification);
            if (!packet) {
              state.red.eventMiss += 1;
              setTimeout(() => { try { tickRed(true); } catch (_) { /* ignore */ } }, 30);
              return;
            }
            state.red.eventPackets += 1;
            // 新包事件优先：聊天/状态缓存可能还没刷新，等状态再查就已经被抢完了。
            // 用聊天消息自带的发送时间（00879 是 ETHD，毫秒）判断是不是刚发出来的包；
            // 老事件仍然走状态检查，避免白白消耗服务器限流额度。
            const sentAt = Number(notification && notification.ETHD) || 0;
            const fresh = sentAt > 0 && Math.abs(Date.now() - sentAt) <= 4000;
            if (fresh) {
              state.red.eventClaimable += 1;
              if (requestClaim(packet, true, true)) return;
            }
            if (claimPacketNow(packet, true)) return;
            // 事件先到、状态/聊天还没同步时，短延迟让轮询补一次
            setTimeout(() => { try { tickRed(true); } catch (_) { /* ignore */ } }, 30);
          } catch (_) { /* ignore */ }
        };
        const onOpen = function () {
          // 注意：领取列表事件很频繁，不能拿它来抑制轮询；只用来低频补扫缓存。
          state.red.eventCount += 1;
          state.red.openCount += 1;
          if (!state.red.enabled) return;
          if (now() < (state.red.nextCacheAt || 0)) return;
          state.red.nextCacheAt = now() + 500;
          try {
            setTimeout(() => { try { scanRedCache(); } catch (_) { /* ignore */ } }, 0);
          } catch (_) { /* ignore */ }
        };
        if (api.add) {
          try {
            bus[api.sub](api.add, onNew, state.red.owner);
            handlers.push({ event: api.add, handler: onNew });
            subscribed = true;
          } catch (_) { /* 退回到 receive 包装 */ }
        }
        if (subscribed && api.open && api.open !== api.add) {
          try {
            bus[api.sub](api.open, onOpen, state.red.owner);
            handlers.push({ event: api.open, handler: onOpen });
          } catch (_) { /* 只影响领取列表补扫，不影响新包事件 */ }
        }
        state.red.handlers = handlers;
        state.red.subToken = subscribed ? token : '';
        state.red.event = subscribed;
      }

      // ---- 兜底：订阅不到时沿用原来的 onReceive + register 路径 ----
      if (!subscribed) {
        const recv = ctx.redCfg.onReceive;
        if (recv && typeof svc[recv] === 'function' && !svc.__zzOrigRecv) {
          const orig = svc[recv];
          svc.__zzOrigRecv = orig;
          svc[recv] = function () {
            const args = Array.prototype.slice.call(arguments);
            const result = orig.apply(this, arguments);
            try {
              const direct = redExtractFromEvent(args);
              if (direct && claimPacketNow(direct)) return result;
              setTimeout(() => { try { tickRed(true); } catch (_) { /* ignore */ } }, 0);
            } catch (_) { /* ignore */ }
            return result;
          };
          state.red.receiveHooked = true;

          // 事件总线可能已经保存了旧函数引用，重跑一次服务自己的注册方法。
          try {
            const register = ctx.redCfg.register;
            const onDetail = ctx.redCfg.onDetail;
            if (register && typeof svc[register] === 'function') {
              const origDetail = onDetail ? svc[onDetail] : null;
              if (onDetail) svc[onDetail] = function () {};
              try { svc[register](svc); } finally {
                if (onDetail && origDetail) svc[onDetail] = origDetail;
              }
            }
          } catch (_) { /* 注册失败仍然有轮询兜底 */ }
        }
      }

      svc.__zzRedHookId = token;
      state.red.hookId = token;
      try { resetRedTimer(); } catch (_) { /* ignore */ }
    } catch (_) { /* 钩子失败不影响轮询兜底 */ }
  }

  /* ------------------------------------------------------------------ *
   * 三·B、百氪风格红包（第二套实现）
   *
   * 和本家实现的区别：
   *   * 统计只存 {date, claimCount, diamonds}，结构对齐 gua1 的 redPacketStats；
   *   * 事件优先 + 50ms 轮询，单并发、固定 50ms 间隔；
   *   * 遇到 303005 直接暂停 3 秒，这个包不重试；
   *   * 不做指数退避、不做精确金额重算（回包有金额就记，没有就用余额增量兜底）。
   * ------------------------------------------------------------------ */

  function bkDisplayGreen() {
    return Math.max(0, Number(state.bkRed.diamonds) || 0);
  }

  function bkSaveDay() {
    try {
      localStorage.setItem(BK_STORE_KEY, JSON.stringify({
        date: state.bkRed.date || today(),
        claimCount: Math.max(0, Number(state.bkRed.claimCount) || 0),
        diamonds: Math.max(0, Math.round(bkDisplayGreen())),
      }));
    } catch (_) { /* 隐私模式写不进去就只记内存 */ }
  }

  function bkLoadDay() {
    const day = today();
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(BK_STORE_KEY) || 'null'); } catch (_) { saved = null; }
    const sameDay = saved && saved.date === day;
    state.bkRed.date = day;
    state.bkRed.claimCount = sameDay ? Math.max(0, Number(saved.claimCount) || 0) : 0;
    state.bkRed.diamonds = sameDay ? Math.max(0, Number(saved.diamonds) || 0) : 0;
    // 精确金额没有落盘，跨天/刷新后先按总额显示，后续领到回包再覆盖
    state.bkRed.exact = 0;
    state.bkRed.exactCount = 0;
    state.bkRed.greenSeen = greenBalance();
    bkSaveDay();
    if (state.red.enabled && state.red.mode === 'bk') {
      state.bkRed.reason = '今日已领 ' + state.bkRed.claimCount
        + ' 个红包 · ' + bkDisplayGreen() + ' 钻石';
    }
  }

  function bkRollDay() {
    if (state.bkRed.date !== today()) bkLoadDay();
  }

  /** 按红包编号记一次精确金额（同一个包只记一次）。 */
  function bkCredit(id, amount) {
    if (!id) return 0;
    const credit = state.bkRed.credit || (state.bkRed.credit = Object.create(null));
    if (credit[id]) return 0;
    const value = Number(amount);
    if (!Number.isFinite(value) || value < 0) return 0;
    credit[id] = 1;
    bkRollDay();
    state.bkRed.exact = Math.max(0, Number(state.bkRed.exact || 0) + value);
    state.bkRed.exactCount = Math.max(0, Number(state.bkRed.exactCount || 0) + 1);
    // 累加而不是覆盖：刷新页面后 exact 会清零，但 diamonds 里已经有今天的历史总额
    state.bkRed.diamonds = Math.max(0, Number(state.bkRed.diamonds || 0) + value);
    state.bkRed.lastAmount = value;
    bkSaveDay();
    if (state.red.enabled && state.red.mode === 'bk') {
      state.bkRed.reason = '今日已领 ' + state.bkRed.claimCount
        + ' 个红包 · ' + bkDisplayGreen() + ' 钻石';
    }
    return value;
  }

  /** 领取回包里找自己那一行的金额；找不到就等余额增量兜底。 */
  function bkClaimRow(id, resp) {
    try {
      const fields = (state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const infoKey = fields.claimInfo || 'CZGN';
      const listKey = fields.claimList || 'JWTZ';
      const fromResp = resp && resp[infoKey];
      if (fromResp && Array.isArray(fromResp[listKey])) {
        const row = selfClaimRow(fromResp);
        if (row) return row;
      }
      const cached = state.bkRed.infos && state.bkRed.infos[id];
      if (cached && Array.isArray(cached[listKey])) {
        const row = selfClaimRow(cached);
        if (row) return row;
      }
      const fresh = freshClaimInfo(id);
      return fresh ? selfClaimRow(fresh) : null;
    } catch (_) { return null; }
  }

  function bkCreditFromResponse(request, resp) {
    try {
      const fields = (state.ctx.redCfg && state.ctx.redCfg.fields) || {};
      const id = String(request[fields.id || 'FDUU']);
      const row = bkClaimRow(id, resp);
      if (!row) return 0;
      const amount = Number(row[fields.claimAmount || 'PHKL']);
      if (!Number.isFinite(amount)) return 0;
      return bkCredit(id, amount);
    } catch (_) { return 0; }
  }

  /** 没有精确金额时才用绿钻余额增量兜底（和 gua1 的“本日增加钻石”口径接近）。 */
  function bkSyncGreen() {
    if (state.bkRed.exactCount > 0) return;
    const balance = greenBalance();
    if (balance === null) return;
    if (state.bkRed.greenSeen === null || balance < state.bkRed.greenSeen) {
      state.bkRed.greenSeen = balance;
      return;
    }
    const delta = balance - state.bkRed.greenSeen;
    if (delta <= 0) return;
    state.bkRed.greenSeen = balance;
    state.bkRed.diamonds = Math.max(0, Number(state.bkRed.diamonds || 0) + delta);
    bkSaveDay();
    if (state.red.enabled && state.red.mode === 'bk') {
      state.bkRed.reason = '今日已领 ' + state.bkRed.claimCount
        + ' 个红包 · ' + bkDisplayGreen() + ' 钻石';
    }
  }

  function bkAtDailyLimit() {
    const ctx = state.ctx;
    const fields = state.bkRed.limitFields;
    if (!ctx || !fields || !fields.length) return false;
    for (const key of fields) {
      try {
        const value = Number(ctx.redPacket[key]);
        if (value === 2 || value === 3) {
          state.bkRed.reason = '今日红包已达上限，等待次日恢复';
          return true;
        }
      } catch (_) { /* ignore */ }
    }
    return false;
  }

  function bkPruneSeen(list) {
    const seen = state.bkRed.seen;
    const keys = Object.keys(seen);
    if (keys.length <= BK_SEEN_MAX) return;
    const live = Object.create(null);
    for (const info of list || []) {
      const id = packetId(info);
      if (id) live[id] = 1;
    }
    for (const id of keys) {
      if (!live[id]) delete seen[id];
    }
    const left = Object.keys(seen);
    if (left.length > BK_SEEN_MAX) {
      for (let i = 0; i < left.length - BK_SEEN_MAX; i += 1) delete seen[left[i]];
    }
  }

  /**
   * 事件直达：红包新增事件里直接发领取，不经过 setTimeout 队列。
   * 这是百氪风格“快”的关键——少一个宏任务，通常省 0–4ms。
   * 如果已有请求在飞/正在 303005 暂停，仍然退回队列，保证单并发和限速。
   */
  function bkClaimDirect(info) {
    if (!state.red.enabled || state.red.mode !== 'bk') return false;
    const packet = redValidPacket(info);
    if (!packet) return false;
    const id = packetId(packet);
    if (!id) return false;
    if (state.bkRed.seen[id] !== undefined || state.bkRed.claims[id]) return false;
    if (bkAtDailyLimit()) return false;
    // 第一个事件立刻发；后面的事件遵守 30ms 间隔和 2 并发
    if (state.bkRed.pending >= BK_MAX_INFLIGHT
      || (state.bkRed.slowUntil && now() < state.bkRed.slowUntil)
      || now() < (state.bkRed.nextClaimAt || 0)) {
      return bkRequestClaim(packet, true);
    }
    state.bkRed.pending = 1;
    state.bkRed.lastAt = now();
    state.bkRed.nextClaimAt = now() + BK_CLAIM_GAP_MS;
    bkClaim(packet);
    return true;
  }

  /** 事件/轮询只入队；真正发请求由 bkPump 按 50ms 间隔逐个发。 */
  function bkRequestClaim(info, urgent) {
    if (!state.red.enabled || state.red.mode !== 'bk') return false;
    if (bkAtDailyLimit()) return false;
    const packet = redValidPacket(info);
    if (!packet) return false;
    const id = packetId(packet);
    if (!id) return false;
    if (state.bkRed.seen[id] !== undefined) return false;
    if (state.bkRed.claims[id]) return false;
    const queue = state.bkRed.queue || (state.bkRed.queue = []);
    for (const item of queue) {
      if (item && item.id === id) return false;
    }
    if (queue.length >= 64) return false;
    const item = { id, info: packet, urgent: !!urgent, at: now() };
    if (urgent) queue.unshift(item);
    else queue.push(item);
    bkSchedulePump(0);
    return true;
  }

  function bkSchedulePump(ms) {
    if (state.bkRed.pumpTimer) return;
    state.bkRed.pumpTimer = setTimeout(() => {
      state.bkRed.pumpTimer = 0;
      try { bkPump(); } catch (_) { /* ignore */ }
    }, Math.max(0, Number(ms) || 0));
  }

  function bkPump() {
    if (!state.red.enabled || state.red.mode !== 'bk') return;
    const queue = state.bkRed.queue || (state.bkRed.queue = []);
    if (!queue.length) return;
    // 303005 暂停期间不新发；新包留在队首，暂停结束再发
    if (state.bkRed.slowUntil && now() < state.bkRed.slowUntil) {
      bkSchedulePump(state.bkRed.slowUntil - now());
      return;
    }
    if (state.bkRed.pending >= BK_MAX_INFLIGHT) {
      bkSchedulePump(20);
      return;
    }
    const nowMs = now();
    if (nowMs < (state.bkRed.nextClaimAt || 0)) {
      bkSchedulePump(Math.max(5, state.bkRed.nextClaimAt - nowMs));
      return;
    }
    while (queue.length && state.bkRed.pending < BK_MAX_INFLIGHT) {
      const item = queue.shift();
      if (!item || !item.info) continue;
      const id = item.id || packetId(item.info);
      if (!id || state.bkRed.claims[id] || state.bkRed.seen[id] !== undefined) continue;
      // 事件里的新包不查状态（状态缓存可能还没刷新）；扫描/缓存里的包先查状态
      if (!item.urgent) {
        let status = -1;
        try {
          status = Number(state.ctx.redPacket[state.ctx.redCfg.status](item.info));
        } catch (_) { continue; }
        const claimable = Number((state.ctx.map.statusCodes || {}).claimable);
        if (status !== claimable) {
          if (status === 2 || status === 3 || status === 4) state.bkRed.seen[id] = status;
          continue;
        }
      }
      state.bkRed.pending = 1;
      state.bkRed.lastAt = nowMs;
      state.bkRed.nextClaimAt = nowMs + BK_CLAIM_GAP_MS;
      bkClaim(item.info);
      break;
    }
    if (queue.length) {
      bkSchedulePump(Math.max(5, (state.bkRed.nextClaimAt || 0) - now()));
    }
  }

  function bkResponseCode(resp) {
    const cfg = (state.ctx && state.ctx.redCfg && state.ctx.redCfg.response) || {};
    let code = null;
    try {
      if (cfg.wrapper && resp && resp[cfg.wrapper]) {
        code = Number(resp[cfg.wrapper][cfg.code]);
      }
      if (!Number.isFinite(code) && resp && resp.code !== undefined) {
        code = Number(resp.code);
      }
    } catch (_) { /* ignore */ }
    return Number.isFinite(code) ? code : null;
  }

  function bkClaim(info) {
    const ctx = state.ctx;
    const fields = ctx.redCfg.fields || {};
    const id = packetId(info);
    if (!id) return;
    if (state.bkRed.claims[id]) return;
    state.bkRed.infos[id] = info;
    let settled = false;
    const finish = (ok, code) => {
      if (settled) return;
      settled = true;
      if (state.bkRed.claims[id] === finish) delete state.bkRed.claims[id];
      state.bkRed.pending = Math.max(0, state.bkRed.pending - 1);
      if (ok) {
        state.bkRed.seen[id] = 1;
        bkRollDay();
        state.bkRed.claimCount += 1;
        state.bkRed.lastCode = 0;
        state.bkRed.failReason = '';
        bkSaveDay();
        // 回包可能比余额早/晚，隔一会儿再对一次
        try { bkSyncGreen(); } catch (_) { /* ignore */ }
        setTimeout(() => { try { bkSyncGreen(); } catch (_) { /* ignore */ } }, 800);
        setTimeout(() => {
          try { if (state.bkRed.infos) delete state.bkRed.infos[id]; } catch (_) { /* ignore */ }
        }, 5000);
        state.bkRed.reason = '今日已领 ' + state.bkRed.claimCount
          + ' 个红包 · ' + bkDisplayGreen() + ' 钻石';
      } else {
        // 百氪风格不重试：失败/太快都直接放掉，等下一个新包
        state.bkRed.seen[id] = -1;
        state.bkRed.failed += 1;
        state.bkRed.lastCode = Number(code) || 0;
        state.bkRed.failReason = code
          ? '领取失败：服务器返回 ' + code
          : '领取失败';
        state.bkRed.reason = state.bkRed.failReason;
      }
      bkSchedulePump(0);
    };
    state.bkRed.claims[id] = finish;
    try {
      const done = ctx.redPacket[ctx.redCfg.claim](
        id, info[fields.channel], info[fields.type], function () {}
      );
      if (done && typeof done.then === 'function') {
        done.then(resp => {
          if (settled) return;
          const code = bkResponseCode(resp);
          if (code === null || code === 0) {
            try { bkCreditFromResponse({ [fields.id]: id }, resp); } catch (_) { /* ignore */ }
            finish(true, 0);
          } else {
            if (Number(code) === 303005) {
              state.bkRed.slowUntil = now() + BK_SLOW_MS;
              state.bkRed.reason = '服务器提示操作太快，已暂停 '
                + Math.round(BK_SLOW_MS / 1000) + ' 秒';
            }
            finish(false, code);
          }
        }, () => finish(false, 0));
      }
      // 没走 send / 返回值看不出来时的兜底
      setTimeout(() => finish(false, 0), BK_CLAIM_TIMEOUT_MS);
    } catch (cause) {
      state.bkRed.failReason = '领取调用失败：' + msgOf(cause);
      finish(false, 0);
    }
  }

  function bkScanCache() {
    const ctx = state.ctx;
    if (!ctx || !state.red.enabled || state.red.mode !== 'bk') return 0;
    const key = state.bkRed.cacheKey;
    if (!key) return 0;
    let cache = null;
    try { cache = ctx.redPacket[key]; } catch (_) { return 0; }
    if (!cache || typeof cache !== 'object' || Array.isArray(cache)) return 0;
    let claimed = 0;
    let list = [];
    try { list = Object.values(cache); } catch (_) { return 0; }
    for (const notification of list) {
      const packet = redPacketFromNotification(notification);
      if (packet && bkRequestClaim(packet, false)) claimed += 1;
    }
    return claimed;
  }

  function tickBkRed(force) {
    bkRollDay();
    if (!state.red.enabled || state.red.mode !== 'bk' || !state.ready) return;
    if (state.bkRed.slowUntil && now() < state.bkRed.slowUntil) return;
    if (bkAtDailyLimit()) return;
    if (force) {
      try { bkScanCache(); } catch (_) { /* ignore */ }
    }
    let list = [];
    try { list = packetSources(force); } catch (_) { return; }
    if (!list.length) return;
    bkPruneSeen(list);
    const fields = (state.ctx.redCfg && state.ctx.redCfg.fields) || {};
    const claimable = (state.ctx.map.statusCodes || {}).claimable;
    const candidates = [];
    for (const info of list) {
      const id = packetId(info);
      if (!id) continue;
      if (state.bkRed.seen[id] !== undefined || state.bkRed.claims[id]) continue;
      if (fields.type && info[fields.type] !== undefined
        && Number(info[fields.type]) !== 1) continue;
      let status = -1;
      try {
        status = Number(state.ctx.redPacket[state.ctx.redCfg.status](info));
      } catch (_) { continue; }
      if (status !== Number(claimable)) {
        if (status === 2 || status === 3 || status === 4) state.bkRed.seen[id] = status;
        continue;
      }
      candidates.push({ info, ts: redTime(info, fields), seq: candidates.length });
    }
    candidates.sort((a, b) => (b.ts - a.ts) || (a.seq - b.seq));
    for (const item of candidates) bkRequestClaim(item.info, false);
  }

  function stopBkEvents() {
    const ctx = state.ctx;
    const api = state.bkRed.busApi;
    if (ctx && ctx.hub && api && api.unsub
      && typeof ctx.hub[api.unsub] === 'function' && state.bkRed.handlers) {
      for (const item of state.bkRed.handlers) {
        try { ctx.hub[api.unsub](item.event, item.handler, state.bkRed.owner); } catch (_) { /* ignore */ }
      }
    }
    if (state.bkRed.receiveHooked && ctx && ctx.redCfg && ctx.redPacket) {
      try {
        const recv = ctx.redCfg.onReceive;
        if (recv && ctx.redPacket.__zzOrigRecv) {
          ctx.redPacket[recv] = ctx.redPacket.__zzOrigRecv;
          ctx.redPacket.__zzOrigRecv = null;
        }
      } catch (_) { /* ignore */ }
    }
    state.bkRed.receiveHooked = false;
    state.bkRed.handlers = null;
    state.bkRed.event = false;
    state.bkRed.subToken = '';
    if (state.bkRed.pumpTimer) {
      try { clearTimeout(state.bkRed.pumpTimer); } catch (_) { /* ignore */ }
      state.bkRed.pumpTimer = 0;
    }
    if (state.bkRed.queue) state.bkRed.queue.length = 0;
    state.bkRed.claims = Object.create(null);
    state.bkRed.pending = 0;
  }

  /** 百氪风格事件钩子：只订阅新增/领取列表，失败时退回 onReceive 包装。 */
  function installBkHooks() {
    try {
      const ctx = state.ctx;
      if (!ctx || !ctx.redPacket || !ctx.redCfg) return;
      ensureRedSendHook();
      const svc = ctx.redPacket;
      const bus = ctx.hub;
      const api = redEventApi(svc, bus);
      state.bkRed.busApi = api;
      state.bkRed.cacheKey = api.cache || '';
      state.bkRed.limitFields = api.limits && api.limits.length ? api.limits : null;
      const token = [
        (typeof STAMP === 'string' ? STAMP : String(VERSION)),
        VERSION, state.build || '',
        api.sub || '', api.unsub || '', api.add || 0, api.open || 0, api.cache || '',
      ].join('|');
      if (state.bkRed.subToken && state.bkRed.subToken !== token) {
        try { stopBkEvents(); } catch (_) { /* ignore */ }
      }
      let subscribed = state.bkRed.event && state.bkRed.subToken === token;
      if (!subscribed && bus && api.sub && typeof bus[api.sub] === 'function'
        && (api.add || api.open)) {
        state.bkRed.owner = state.bkRed.owner || {};
        const handlers = [];
        const onNew = function (notification) {
          state.bkRed.eventCount += 1;
          if (!state.red.enabled || state.red.mode !== 'bk') return;
          try {
            const packet = redPacketFromNotification(notification);
            if (packet) {
              state.bkRed.eventClaimed += 1;
              // 百氪同款：事件里直接 claim；忙/暂停时才退回队列
              if (bkClaimDirect(packet)) return;
              bkRequestClaim(packet, true);
              return;
            }
          } catch (_) { /* ignore */ }
          setTimeout(() => { try { tickBkRed(true); } catch (_) { /* ignore */ } }, 30);
        };
        const onOpen = function () {
          if (!state.red.enabled || state.red.mode !== 'bk') return;
          if (now() < (state.bkRed.nextCacheAt || 0)) return;
          state.bkRed.nextCacheAt = now() + 500;
          setTimeout(() => { try { bkScanCache(); } catch (_) { /* ignore */ } }, 0);
        };
        if (api.add) {
          try {
            bus[api.sub](api.add, onNew, state.bkRed.owner);
            handlers.push({ event: api.add, handler: onNew });
            subscribed = true;
          } catch (_) { /* 退回到 receive 包装 */ }
        }
        if (subscribed && api.open && api.open !== api.add) {
          try {
            bus[api.sub](api.open, onOpen, state.bkRed.owner);
            handlers.push({ event: api.open, handler: onOpen });
          } catch (_) { /* 只影响补扫 */ }
        }
        state.bkRed.handlers = handlers;
        state.bkRed.subToken = subscribed ? token : '';
        state.bkRed.event = subscribed;
      }
      if (!subscribed) {
        const recv = ctx.redCfg.onReceive;
        if (recv && typeof svc[recv] === 'function' && !svc.__zzOrigRecv) {
          const orig = svc[recv];
          svc.__zzOrigRecv = orig;
          svc[recv] = function () {
            const args = Array.prototype.slice.call(arguments);
            const result = orig.apply(this, arguments);
            try {
              const direct = redExtractFromEvent(args);
              if (direct && bkRequestClaim(direct, true)) return result;
              setTimeout(() => { try { tickBkRed(true); } catch (_) { /* ignore */ } }, 0);
            } catch (_) { /* ignore */ }
            return result;
          };
          state.bkRed.receiveHooked = true;
        }
        // 事件总线可能保存了旧的函数引用，重跑一次服务自己的注册方法
        try {
          const register = ctx.redCfg.register;
          const onDetail = ctx.redCfg.onDetail;
          if (register && typeof svc[register] === 'function') {
            const origDetail = onDetail ? svc[onDetail] : null;
            if (onDetail) svc[onDetail] = function () {};
            try { svc[register](svc); } finally {
              if (onDetail && origDetail) svc[onDetail] = origDetail;
            }
          }
        } catch (_) { /* 注册失败仍然有轮询兜底 */ }
      }
      state.bkRed.hookId = token;
      try { resetRedTimer(); } catch (_) { /* ignore */ }
    } catch (_) { /* 钩子失败不影响轮询兜底 */ }
  }

  /* ------------------------------------------------------------------ *
   * 四、地图：小怪 / BOSS 死亡后等待 → 重新进图 + BOSS 金币统计
   *
   * 死亡判定只用一件事：怪物的实体编号（PLTV）从单位列表里消失了。
   * 跑远的怪只会变成空节点、不会掉出列表，所以「消失」基本就等于「被击杀」；
   * 一次消失一大片则是切场景/重载地图，按场景变化处理，不算击杀。
   * ------------------------------------------------------------------ */

  const MAP_MIN_GAP_MS = 8000;    // 两次重新进图之间至少隔这么久，防抖
  const MAP_MASS_GONE = 20;      // 一次消失这么多单位，基本是重载地图，不算击杀
  const BOSS_SETTLE_MS = 20000;  // BOSS 死亡后统计金币的窗口

  function mapConfig() {
    const build = mapping();
    const cfg = build && build.map;
    if (!cfg || !cfg.unit || !cfg.enter) {
      throw Error('当前版本还没有地图字段映射，需要更新映射表');
    }
    return cfg;
  }

  /**
   * 场景上下文：完全按参考工具的做法，走「实体世界」而不是地图视图。
   *   holder(dt_fuwu)   = VKXX
   *   core(dt_shitiShijie) = VKXX.ZRRU
   *   core[manager]()  = 实体管理入口，core[manager]()[container]() = 单位容器
   * 容器用 each(index, unit) 迭代，单位自带 monster()/dead()/attribute 等。
   */
  function mapContext() {
    const cfg = mapConfig();
    const holder = window[cfg.holder];
    if (!holder) throw Error('还没进入游戏（找不到世界服务），请先进入地图');
    const state_ = holder[cfg.state];
    const active = holder[cfg.scene];
    if (!state_ || !active) throw Error('当前不在可以刷新的地图里（找不到场景状态）');
    const core = holder[cfg.core];
    if (!core) throw Error('实体世界还没就绪，请稍后再开');
    const manager = typeof core[cfg.manager] === 'function' ? core[cfg.manager]() : null;
    const units = manager && typeof manager[cfg.container] === 'function' ? manager[cfg.container]() : null;
    if (!units || typeof units[cfg.each] !== 'function') throw Error('地图单位还没加载完成，请稍后再开');
    let component = null;
    if (cfg.component) {
      try { component = window.System.get('chunks:///_virtual/' + cfg.component + '.ts')[cfg.component]; } catch (_) { component = null; }
    }
    return { cfg, holder, core, units, component, state: state_, active };
  }

  /** 当前是否在「普通地图」（没在副本/过场/加载中），对应参考的 active===normal && !changing。 */
  function mapNormal(ctx) {
    const cfg = ctx.cfg;
    if (!ctx.core || !ctx.state) return false;
    if (cfg.changing && ctx.holder[cfg.changing]) return false;
    if (ctx.holder[cfg.scene] !== ctx.state) return false;
    return true;
  }

  /* ---- 解锁迷雾：隐藏当前地图的雾层 ---- */

  function fogNodeAlive(node) {
    return !!node && (node.isValid === undefined || node.isValid);
  }

  /** 当前场景里的雾层：mistLayer / mistShadowLayer（都带 cc.TiledLayer）。 */
  function fogLayerNodes() {
    const out = [];
    try {
      const scene = window.cc && window.cc.director && window.cc.director.getScene
        ? window.cc.director.getScene() : null;
      if (!scene) return out;
      const stack = [scene];
      while (stack.length) {
        const node = stack.pop();
        if (!node) continue;
        const name = String(node.name || '');
        if (/mist|fog/i.test(name)) {
          const comps = node.components || node._components || [];
          let tiled = false;
          for (let i = 0; i < comps.length; i += 1) {
            const cls = comps[i] && comps[i].__classname__;
            if (cls === 'cc.TiledLayer') { tiled = true; break; }
          }
          if (!tiled && typeof node.getComponent === 'function' && window.cc) {
            try { tiled = !!node.getComponent(window.cc.TiledLayer); } catch (_) { tiled = false; }
          }
          if (tiled) out.push(node);
        }
        const children = node.children || [];
        for (let i = 0; i < children.length; i += 1) stack.push(children[i]);
      }
    } catch (_) { /* 场景还没加载 */ }
    return out;
  }

  function hideFogLayers() {
    if (!state.fog.enabled) return;
    const hidden = state.fog.hidden || (state.fog.hidden = []);
    const alive = [];
    for (const entry of hidden) {
      if (entry && fogNodeAlive(entry.node)) alive.push(entry);
    }
    state.fog.hidden = alive;
    for (const node of fogLayerNodes()) {
      if (!fogNodeAlive(node)) continue;
      let already = false;
      for (const entry of state.fog.hidden) {
        if (entry.node === node) { already = true; break; }
      }
      if (already) continue;
      state.fog.hidden.push({ node, active: !!node.active });
      try { node.active = false; } catch (_) { /* ignore */ }
    }
    state.fog.reason = '迷雾已解锁';
  }

  function restoreFogLayers() {
    const hidden = state.fog.hidden || [];
    for (const entry of hidden) {
      try {
        if (entry && entry.active && fogNodeAlive(entry.node)) entry.node.active = true;
      } catch (_) { /* ignore */ }
    }
    state.fog.hidden = [];
    state.fog.reason = '迷雾已恢复';
  }

  function tickFog() {
    if (state.fog.enabled) {
      hideFogLayers();
    } else if (state.fog.hidden && state.fog.hidden.length) {
      restoreFogLayers();
    }
  }

  /* ------------------------------------------------------------------ *
   * 只让 BOSS 打我：小怪隐身 + 小怪不索敌，BOSS 保留
   *
   * 只做两件事，都不改战斗数值：
   *   1) 把非 BOSS 的显示节点 active 关掉（纯客户端表现，和游戏自己隐藏尸体同一层）；
   *   2) 把非 BOSS 的怪物配置 MonsterAttribute 索敌半径改成 0（只改配置表，
   *      不写场上活体属性、不改伤害包），进图新刷的小怪就不会主动发现你。
   * BOSS 的显示和配置都不动；每次扫描都会重新确认，防止把小怪配置误当成 BOSS。
   * ------------------------------------------------------------------ */

  let mobOnlyHideAt = 0;
  let mobOnlyVisionAt = 0;

  function mobOnlyIsBoss(unit, u, matchers) {
    try {
      if (typeof unit.OSRU === 'function' && unit.OSRU()) return true;
    } catch (_) { /* 旧版本没有这个字段就按映射判断 */ }
    const tag = typeof unit[u.tag] === 'string' ? unit[u.tag] : '';
    const point = unit[u.point] || {};
    const text = (tag + ' ' + String(point.name || '') + ' ' + String(point.pointID || '')).toLowerCase();
    let maxHp = null;
    try { if (typeof unit.NXDX === 'function') maxHp = unit.NXDX(); } catch (_) { maxHp = null; }
    return unitIsBoss(unit, u, matchers, text, unit[u.template], maxHp);
  }

  /** 地图视图里的单位表现对象（.node 是 Cocos 节点，模型字段按版本映射取）。 */
  function mobOnlyViews(ctx) {
    const scene = ctx.active;
    const key = ctx.cfg.units;
    if (!scene || !key) return [];
    let list = scene[key];
    if (!Array.isArray(list) && ctx.cfg.mapView) {
      // f61cf：单位列表挂在场景地图视图 BECV.DPCR 上
      const view = scene[ctx.cfg.mapView];
      list = view && view[key];
    }
    return Array.isArray(list) ? list : [];
  }

  /** 视图对象里指向单位模型的字段：4758a 是 BSSG，00879/f61cf 是 GGZB。 */
  function mobOnlyViewModel(view) {
    if (!view) return null;
    const build = mapping() || {};
    const collect = build.collect || {};
    const key = collect.battleActor || collect.unitEntity;
    if (key && view[key]) return view[key];
    return view.GGZB || view.YQWQ || null;
  }

  /** 当前地图活着的怪：配置编号分成「小怪」「BOSS」两桶。 */
  function mobOnlyScan(ctx, matchers) {
    const u = ctx.cfg.unit;
    const mobIds = new Set();
    const bossIds = new Set();
    let mobs = 0;
    let bosses = 0;
    ctx.units[ctx.cfg.each](function (_index, unit) {
      if (!unit) return false;
      let monster = false;
      try {
        monster = typeof unit[u.monster] === 'function' && unit[u.monster]() === true;
      } catch (_) { monster = false; }
      if (!monster) return false;
      let dead = false;
      try {
        dead = u.dead && typeof unit[u.dead] === 'function' ? !!unit[u.dead]() : false;
      } catch (_) { dead = false; }
      if (dead) return false;
      const raw = unit[u.configId];
      const id = raw === undefined || raw === null ? '' : String(raw);
      if (mobOnlyIsBoss(unit, u, matchers)) {
        bosses += 1;
        if (id) bossIds.add(id);
      } else {
        mobs += 1;
        if (id) mobIds.add(id);
      }
      return false;
    });
    return { mobIds, bossIds, mobs, bosses };
  }

  function mobOnlyHideView(view) {
    const node = view && view.node;
    if (!node || node.isValid === false) return false;
    if (node.active === false) return true;
    const hidden = state.mobOnly.hidden || (state.mobOnly.hidden = []);
    for (const entry of hidden) {
      if (entry && entry.node === node) return true;
    }
    hidden.push({ node, active: true });
    try { node.active = false; } catch (_) { return false; }
    return true;
  }

  function mobOnlyRestoreViews() {
    const hidden = state.mobOnly.hidden || [];
    for (const entry of hidden) {
      try {
        if (entry && entry.active && entry.node && entry.node.isValid !== false) {
          entry.node.active = true;
        }
      } catch (_) { /* 节点已销毁就算了 */ }
    }
    state.mobOnly.hidden = [];
  }

  /** 单个节点恢复显示：同一条表现节点被回收成 BOSS/英雄时用。 */
  function mobOnlyRestoreViewNode(node) {
    const hidden = state.mobOnly.hidden || [];
    for (let i = 0; i < hidden.length; i += 1) {
      const entry = hidden[i];
      if (!entry || entry.node !== node) continue;
      try {
        if (entry.active && node && node.isValid !== false) node.active = true;
      } catch (_) { /* ignore */ }
      hidden.splice(i, 1);
      return true;
    }
    return false;
  }

  /** 还原小怪配置的索敌半径；还原失败的留到下一轮继续试。 */
  function mobOnlyVisionRestore() {
    const list = state.mobOnly.vision || [];
    state.mobOnly.vision = [];
    state.mobOnly.zeroed = Object.create(null);
    if (!list.length) return;
    // 已经被游戏自己写回去的项直接丢掉，别在关闭后每轮都重复还原
    const live = [];
    for (const entry of list) {
      try {
        if (entry.owner[entry.key] === entry.last) live.push(entry);
      } catch (_) { /* 配置对象换了就算了 */ }
    }
    if (!live.length) return;
    try {
      state.mobOnly.vision = combatRestore(live);
    } catch (_) {
      state.mobOnly.vision = live;
    }
  }

  /** 只给当前地图的小怪配置写索敌 0；BOSS 的配置（按编号）永远跳过。 */
  function mobOnlyVisionApply(scan) {
    const box = state.mobOnly;
    let cfg = null;
    let manager = null;
    let world = null;
    try {
      cfg = combatConfig();
      manager = combatManager(cfg);
      world = combatWorld(cfg);
    } catch (_) {
      return { ok: false, applied: 0 };
    }
    const rows = manager[cfg.config.table](cfg.config.monsterTable);
    if (!Array.isArray(rows)) return { ok: false, applied: 0 };

    // 之前如果按小怪处理过、后来发现同编号是 BOSS：整组还原后按最新结果重来
    let clash = false;
    for (const id of scan.bossIds) {
      if (box.zeroed[id]) { clash = true; break; }
    }
    if (clash) {
      mobOnlyVisionRestore();
    }

    const list = box.vision;
    const core = world[cfg.world.core];
    let applied = 0;
    for (const row of rows) {
      if (!row) continue;
      const raw = row[cfg.world.configId];
      if (raw === undefined || raw === null) continue;
      const id = String(raw);
      if (!scan.mobIds.has(id) || scan.bossIds.has(id) || box.zeroed[id]) continue;
      let written = 0;
      if (combatWrite(list, row, cfg.config.vision, 0)) written += 1;
      if (core && typeof core[cfg.world.monsterConfig] === 'function') {
        let conf = null;
        try { conf = core[cfg.world.monsterConfig](raw); } catch (_) { conf = null; }
        if (conf && (conf[cfg.world.configId] === undefined || conf[cfg.world.configId] === raw)) {
          if (combatWrite(list, conf, cfg.config.vision, 0)) written += 1;
        }
      }
      if (written) {
        box.zeroed[id] = 1;
        applied += written;
      }
    }
    return { ok: true, applied };
  }

  function mobOnlyStop(reason) {
    state.mobOnly.enabled = false;
    mobOnlyRestoreViews();
    mobOnlyVisionRestore();
    state.mobOnly.mobs = 0;
    state.mobOnly.bosses = 0;
    state.mobOnly.reason = reason || '已关闭';
  }

  function tickMobOnly() {
    const box = state.mobOnly;
    if (!box.enabled) {
      if (box.hidden && box.hidden.length) mobOnlyRestoreViews();
      if (box.vision && box.vision.length) mobOnlyVisionRestore();
      return;
    }
    if (now() < mobOnlyHideAt) return;
    mobOnlyHideAt = now() + 1000;

    let ctx = null;
    try { ctx = mapContext(); } catch (_) {
      box.reason = '等待进入地图（小怪会在进图后隐藏）';
      return;
    }
    if (!mapNormal(ctx)) {
      box.reason = '等待进入普通地图…';
      return;
    }
    const u = ctx.cfg.unit;
    const matchers = bossMatchers(ctx.cfg);
    let mobs = 0;
    let bosses = 0;
    for (const view of mobOnlyViews(ctx)) {
      const model = mobOnlyViewModel(view);
      if (!model) continue;
      let monster = false;
      try {
        monster = typeof model[u.monster] === 'function' && model[u.monster]() === true;
      } catch (_) { monster = false; }
      if (!monster) {
        mobOnlyRestoreViewNode(view.node);
        continue;
      }
      let dead = false;
      try {
        dead = u.dead && typeof model[u.dead] === 'function' ? !!model[u.dead]() : false;
      } catch (_) { dead = false; }
      if (dead) continue;
      if (mobOnlyIsBoss(model, u, matchers)) {
        mobOnlyRestoreViewNode(view.node);
        bosses += 1;
        continue;
      }
      mobs += 1;
      mobOnlyHideView(view);
    }
    box.mobs = mobs;
    box.bosses = bosses;

    // BOSS 数量一变就立刻重算配置：防止同编号的小怪配置被误当成 BOSS 继续压着
    const scan = mobOnlyScan(ctx, matchers);
    const bossChanged = scan.bosses !== box.lastBossCount;
    box.lastBossCount = scan.bosses;
    let info = null;
    if (now() >= mobOnlyVisionAt || bossChanged) {
      mobOnlyVisionAt = now() + 3000;
      info = mobOnlyVisionApply(scan);
    }
    box.reason = '监控中：小怪隐身 ' + mobs + ' 只'
      + (info
        ? (info.ok ? '，小怪不索敌 ' + info.applied + ' 项' : '（不索敌不可用）')
        : '')
      + '，BOSS 保留 ' + bosses + ' 只';
  }

  /* ---- 实验：远程攻击（只改客户端半径，服务端可能校验） ---- */

  function longRangeConfig() {
    const map = mapping() || {};
    return (map.combat && map.combat.longRange) || null;
  }

  function eachHeroUnit(callback) {
    try {
      const ctx = mapContext();
      ctx.units[ctx.cfg.each](function (_index, unit) {
        try {
          if (unit && Number(unit[ctx.cfg.unit.camp]) === 2) callback(unit);
        } catch (_) { /* ignore */ }
        return false;
      });
    } catch (_) { /* 还没进地图 */ }
  }

  function applyLongRange() {
    const cfg = longRangeConfig();
    if (!cfg) throw Error('当前游戏版本没有「远程攻击」实验映射');
    const fields = Array.isArray(cfg.fields) ? cfg.fields : [];
    const value = Number(cfg.value) || 5000;
    const mapCfg = mapConfig();
    const attrKey = mapCfg.unitAttr || 'LAWT';
    const saved = state.longRange.saved || (state.longRange.saved = []);
    eachHeroUnit(function (unit) {
      const attr = unit && unit[attrKey];
      if (!attr) return;
      const config = cfg.config ? attr[cfg.config] : attr;
      const targets = [attr, config].filter(Boolean);
      for (const obj of targets) {
        for (const field of fields) {
          if (obj[field] === undefined) continue;
          let already = false;
          for (const entry of saved) {
            if (entry.obj === obj && entry.field === field) { already = true; break; }
          }
          if (!already) saved.push({ obj, field, value: obj[field] });
          try { obj[field] = value; } catch (_) { /* ignore */ }
        }
      }
    });
    state.longRange.saved = saved;
    state.longRange.reason = '实验远程攻击已开启（半径 ' + value + '）';
  }

  function restoreLongRange() {
    const saved = state.longRange.saved || [];
    for (const entry of saved) {
      try { if (entry.obj) entry.obj[entry.field] = entry.value; } catch (_) { /* ignore */ }
    }
    state.longRange.saved = [];
    state.longRange.reason = '远程攻击已关闭';
  }

  function tickLongRange() {
    if (state.longRange.enabled) {
      try { applyLongRange(); } catch (_) { /* 等待进地图 */ }
    } else if (state.longRange.saved && state.longRange.saved.length) {
      restoreLongRange();
    }
  }

  /* ---- BOSS 掉落宝箱 ---- */

  let chestServiceCache = null;

  function chestConfig() {
    const build = mapping();
    if (!build || !build.chest) throw Error('当前版本还没有自动宝箱映射');
    return build.chest;
  }

  /** 自动宝箱服务：当前版本从 LTID 服务表里取 AUYX（SurpriseChest 模块）。 */
  function chestService() {
    const info = chestConfig();
    const openName = info.open || 'OUSX';
    if (chestServiceCache && typeof chestServiceCache[openName] === 'function') {
      return chestServiceCache;
    }
    const moduleName = info.registryModule || 'chunks:///_virtual/LTID.ts';
    const registryName = info.registry || 'LTID';
    const module = window.System && typeof window.System.get === 'function'
      ? window.System.get(moduleName) : null;
    const registry = module && typeof module[registryName] === 'function'
      ? module[registryName]() : null;
    const serviceName = info.service || 'AUYX';
    const service = registry && typeof registry.get === 'function'
      ? registry.get(serviceName) : null;
    if (!service || typeof service[openName] !== 'function') {
      throw Error('当前版本没有找到自动宝箱服务（' + serviceName + '）');
    }
    chestServiceCache = service;
    return service;
  }

  /** 当前地图 ID + 当前位置 ID；宝箱按「地图 + 位置」挂在服务端。 */
  function chestContext() {
    const cfg = mapConfig();
    const info = chestConfig();
    const holder = window[cfg.holder];
    const view = holder && holder[cfg.scene];
    if (!view) throw Error('还没进入地图');
    const mapId = Number(view[cfg.mapId]);
    const locHolder = info.locHolder || 'LXVH';
    const locKey = info.locId || 'VGHO';
    const loc = view[locHolder];
    const locId = Number(loc && loc[locKey]);
    if (!mapId || !locId) throw Error('当前地图位置还没就绪');
    return { mapId, locId, view };
  }

  // 已开 / 暂缓的地图宝箱只按「当前地图+位置」记账，换图自动清空
  let chestScope = '';
  const chestDone = Object.create(null);
  const chestRetry = Object.create(null);
  const chestFails = Object.create(null);

  function ensureChestScope(ctx) {
    const key = ctx.mapId + ':' + ctx.locId;
    if (key === chestScope) return;
    chestScope = key;
    chestCloseUntil = 0;
    for (const k in chestDone) delete chestDone[k];
    for (const k in chestRetry) delete chestRetry[k];
    for (const k in chestFails) delete chestFails[k];
  }

  /** 玩家当前世界坐标：优先取当前角色，其次取模板 1 的队长单位。 */
  function chestPlayerPos(view) {
    try {
      const mapCfg = mapConfig();
      const ctrlKey = mapCfg.playerCtrl || 'ZSQK';
      const posKey = mapCfg.playerPos || 'QFJJ';
      const player = view && view[ctrlKey];
      if (player && typeof player[posKey] === 'function') {
        const p = player[posKey]();
        if (p && isFinite(Number(p.x)) && isFinite(Number(p.y))) {
          return { x: Number(p.x), y: Number(p.y) };
        }
      }
    } catch (_) { /* 继续用兜底 */ }
    try {
      const ctx = mapContext();
      let found = null;
      ctx.units[ctx.cfg.each]((i, unit) => {
        if (unit && Number(unit[ctx.cfg.unit.template]) === 1) {
          found = { x: Number(unit[ctx.cfg.unit.x]), y: Number(unit[ctx.cfg.unit.y]) };
          return true;
        }
        return false;
      });
      return found;
    } catch (_) {
      return null;
    }
  }

  /** 地图对象（Tiled 坐标）→ 世界坐标，算法与游戏内 HAXV 一致；不修改原对象。 */
  function chestWorldPos(point, tiled) {
    if (!point) return null;
    const x = Number(point.x);
    const y = Number(point.y);
    if (!isFinite(x) || !isFinite(y)) return null;
    if (point.initPos) return { x, y };
    let info = {};
    try { info = chestConfig(); } catch (_) { info = {}; }
    const scaleKey = (info && info.tileScale) || 'STOR';
    const zeroKey = (info && info.tileZero) || 'ZHCQ';
    const scale = Number(tiled && tiled[scaleKey]) || 0.8333333333333334;
    const zero = Number(tiled && tiled[zeroKey]) || 0;
    return { x: (x - y) * scale, y: zero - (x + y) / 2 };
  }

  /** 找当前位置上离玩家最近、且没开过的地图宝箱；返回 {best, total, radius}。 */
  function chestPointTarget(ctx, service, info) {
    const view = ctx.view;
    const guide = view[info.guide || 'FYVD'];
    if (!guide) throw Error('宝箱指引还没就绪');
    const points = guide[info.points || 'FJHK'];
    if (!points || typeof points.get !== 'function') throw Error('宝箱数据还没就绪');
    const list = points.get(ctx.locId) || [];
    if (!list.length) return { best: null, total: 0, radius: 0 };
    const tiled = view[info.tiled || 'JRQV'] && view[info.tiled || 'JRQV'][info.tiledMap || 'BIAY'];
    const player = chestPlayerPos(view);
    if (!player || !tiled) return { best: null, total: list.length, radius: 0 };
    const openedName = info.opened || 'JTFU';
    const pointKey = info.pointId || 'PKLJ';
    const posKey = info.worldPos || 'TTPX';
    const idKey = info.interactId || 'ZSKD';
    const radius = Math.max(1, Number(info.radius) || 320);
    const ts = now();
    let best = null;
    for (let i = 0; i < list.length; i++) {
      const entry = list[i];
      const pklj = entry[pointKey];
      if (!pklj || chestDone[pklj]) continue;
      if (chestRetry[pklj] && chestRetry[pklj] > ts) continue;
      if (typeof service[openedName] === 'function' && service[openedName](ctx.mapId, pklj)) continue;
      const wp = chestWorldPos(entry[posKey], tiled);
      if (!wp) continue;
      const dist = Math.hypot(wp.x - player.x, wp.y - player.y);
      if (!best || dist < best.dist) {
        best = { pklj, zskd: entry[idKey], dist, within: dist <= radius };
      }
    }
    return { best, total: list.length, radius };
  }

  /** 服务端当前位置上仍存在的普通宝箱；BOSS 掉落的箱子通常在这里。 */
  function chestServerTarget(ctx, service, info) {
    const store = service[info.store || 'CCXU'];
    const points = store && store[info.storeName || 'SSUP'];
    if (!points) return null;
    const prefix = info.pointPrefix || 'chest';
    const openedName = info.opened || 'JTFU';
    const pointKey = info.pointId || 'PKLJ';
    const ts = now();
    const pick = (list) => {
      if (!list || !list.length) return null;
      for (let i = 0; i < list.length; i++) {
        const entry = list[i];
        if (!entry) continue;
        if (entry.visible === false) continue;
        const pid = String(entry.pointID || entry[pointKey] || '');
        if (!pid || pid.indexOf(prefix) !== 0) continue;
        if (chestDone[pid]) continue;
        if (chestRetry[pid] && chestRetry[pid] > ts) continue;
        if (typeof service[openedName] === 'function' && service[openedName](ctx.mapId, pid)) continue;
        const id = Number(pid.slice(prefix.length));
        if (!isFinite(id) || id <= 0) continue;
        return { pklj: pid, zskd: id, source: 'server' };
      }
      return null;
    };
    // 1) 服务端当前会话的地图点表（最准）
    const mapName = info.pointsMap || 'MVLO';
    const map = points[mapName];
    if (map && typeof map.get === 'function') {
      const byLoc = map.get(ctx.mapId);
      if (byLoc && typeof byLoc.get === 'function') {
        const hit = pick(byLoc.get(ctx.locId));
        if (hit) return hit;
      }
    }
    // 2) 交互状态表兜底
    const atName = info.pointsAt || 'ANAB';
    if (typeof points[atName] === 'function') {
      let list = null;
      try { list = points[atName](ctx.mapId, ctx.locId); } catch (_) { list = null; }
      const hit = pick(list);
      if (hit) return hit;
    }
    return null;
  }

  /** 服务端地图点表里指定前缀的点（带世界坐标/距离）。 */
  function chestServerPoints(ctx, service, info, prefix) {
    const store = service[info.store || 'CCXU'];
    const points = store && store[info.storeName || 'SSUP'];
    if (!points) return [];
    const mapName = info.pointsMap || 'MVLO';
    const map = points[mapName];
    if (!map || typeof map.get !== 'function') return [];
    const byLoc = map.get(ctx.mapId);
    if (!byLoc || typeof byLoc.get !== 'function') return [];
    const list = byLoc.get(ctx.locId) || [];
    const tiled = ctx.view[info.tiled || 'JRQV'] && ctx.view[info.tiled || 'JRQV'][info.tiledMap || 'BIAY'];
    const player = chestPlayerPos(ctx.view);
    const pointKey = info.pointId || 'PKLJ';
    const out = [];
    for (let i = 0; i < list.length; i++) {
      const entry = list[i];
      if (!entry) continue;
      const pid = String(entry.pointID || entry[pointKey] || '');
      if (!prefix || pid.indexOf(prefix) !== 0) continue;
      const wp = chestWorldPos(entry, tiled);
      const dist = (wp && player) ? Math.hypot(wp.x - player.x, wp.y - player.y) : null;
      out.push({ pid, entry, wp, dist });
    }
    return out;
  }

  /** 最近的“惊喜宝箱”（服务端刷的宝箱）；距离超出范围时只显示距离，不发开箱请求。 */
  function chestSurpriseTarget(ctx, service, info) {
    const prefix = info.surprisePrefix || 'SurpriseChest';
    const list = chestServerPoints(ctx, service, info, prefix);
    const radius = Math.max(1, Number(info.surpriseRadius) || 320);
    const ts = now();
    let best = null;
    for (let i = 0; i < list.length; i++) {
      const item = list[i];
      if (chestDone[item.pid]) continue;
      if (chestRetry[item.pid] && chestRetry[item.pid] > ts) continue;
      if (item.dist === null) continue;
      if (!best || item.dist < best.dist) {
        best = { pklj: item.pid, dist: item.dist, within: item.dist <= radius, radius, wp: item.wp };
      }
    }
    return best;
  }

  /** 开箱响应里的错误码：0 表示成功；取不到响应时返回 null。 */
  function chestResultCode(res) {
    if (!res || typeof res !== 'object') return null;
    let wrapKey = 'HONC';
    let codeKey = 'YEFP';
    try {
      const resp = (mapping() || {}).redPacket && mapping().redPacket.response;
      if (resp) {
        wrapKey = resp.wrapper || wrapKey;
        codeKey = resp.code || codeKey;
      }
    } catch (_) { /* 用旧默认值 */ }
    const honc = res[wrapKey];
    if (!honc || typeof honc !== 'object') return null;
    const code = Number(honc[codeKey]);
    return isFinite(code) ? code : null;
  }

  // 自动走向宝箱：用游戏自己的移动接口（默认 XJSY(角度)），每帧修正方向
  let chestWalk = null;

  function chestMoveApi(info) {
    const cfg = mapConfig();
    const holder = window[cfg.holder];
    const name = info.move || 'XJSY';
    return holder && typeof holder[name] === 'function' ? { holder, name } : null;
  }

  function chestStopWalk() {
    if (!chestWalk) return;
    chestForceStop();
  }

  /** 强制停下移动（开关关闭、全部关闭、或残留移动时用）。 */
  function chestForceStop() {
    chestWalk = null;
    try {
      const info = chestConfig();
      const api = chestMoveApi(info);
      if (api) api.holder[api.name](0);
    } catch (_) { /* ignore */ }
  }

  // 宝箱按钮 / 领取面板：直接点，不走动
  let chestFuncScanAt = 0;
  let chestFuncBusy = false;
  let chestFuncUntil = 0;
  let chestCloseUntil = 0;

  function chestFindNode(name, activeOnly) {
    const scene = window.cc && window.cc.director && window.cc.director.getScene();
    if (!scene) return null;
    const stack = [scene];
    while (stack.length) {
      const n = stack.pop();
      if (!n) continue;
      if (n.name === name && (!activeOnly || n.activeInHierarchy)) return n;
      const kids = n.children || [];
      for (let i = kids.length - 1; i >= 0; i--) stack.push(kids[i]);
    }
    return null;
  }

  function chestFindPreview(fc) {
    const node = chestFindNode(fc.preview || 'FunctionChestPreviewView', true);
    if (!node) return null;
    const method = fc.claimMethod || 'QJRN';
    const comps = node._components || [];
    for (let i = 0; i < comps.length; i++) {
      if (comps[i] && typeof comps[i][method] === 'function') return comps[i];
    }
    return null;
  }

  function chestFindButton(fc, info) {
    const view = chestFindNode(fc.buttonView || 'MapButtonView', true);
    if (!view) return null;
    const cfgInfo = info || {};
    const mapCfg = mapConfig();
    const unitKey = cfgInfo.buttonUnit || 'GNBU';
    const attrKey = (mapCfg.unit && mapCfg.unit.attribute) || 'FWJW';
    const funcKey = cfgInfo.unitFunctionId || 'QHUF';
    const prefix = fc.buttonPrefix || 'BuildingButton';
    const compName = fc.buttonComponent || 'PMKC';
    const funcId = Number(fc.functionId) || 0;
    const kids = view.children || [];
    for (let i = 0; i < kids.length; i++) {
      const n = kids[i];
      if (!n || String(n.name).indexOf(prefix) !== 0 || !n.activeInHierarchy) continue;
      let comp = null;
      const comps = n._components || [];
      for (let j = 0; j < comps.length; j++) {
        try { if (window.cc.js.getClassName(comps[j]) === compName) { comp = comps[j]; break; } } catch (_) {}
      }
      const unit = comp && comp[unitKey];
      if (!comp || !unit) continue;
      let qhuf = 0;
      try { qhuf = Number(unit[attrKey] && unit[attrKey][funcKey]) || 0; } catch (_) {}
      if (funcId && qhuf !== funcId) continue;
      const btnNode = (n.children || []).find(k => k && k.name === 'Button') || n;
      return { node: btnNode, parent: n, unit };
    }
    return null;
  }

  /** 领取后可能弹“获得奖励”页，自动把它点掉。 */
  function chestCloseRewardPopup(info) {
    const cfgInfo = info || {};
    const rewardCls = cfgInfo.rewardView || 'TEKM';
    const closeMethod = cfgInfo.rewardClose || 'LLVX';
    // 「恭喜获得」页：点蒙层空白处关闭
    const modal = chestFindNode('Modal_RewardDisplayView', true);
    if (modal) {
      const comps = modal._components || [];
      let btn = null;
      for (let i = 0; i < comps.length; i++) {
        try { if (window.cc.js.getClassName(comps[i]) === 'cc.Button') { btn = comps[i]; break; } } catch (_) {}
      }
      try { modal.emit('click', btn || modal); return true; } catch (_) { /* 继续兜底 */ }
    }
    const reward = chestFindNode('RewardDisplayView', true);
    if (reward) {
      const comps = reward._components || [];
      let comp = null;
      for (let i = 0; i < comps.length; i++) {
        try { if (window.cc.js.getClassName(comps[i]) === rewardCls) { comp = comps[i]; break; } } catch (_) {}
      }
      try {
        if (comp && typeof comp[closeMethod] === 'function') comp[closeMethod]();
        else reward.emit('click', comp || reward);
        return true;
      } catch (_) { /* 继续兜底 */ }
    }
    const popup = chestFindNode('Popup', true);
    if (!popup) return false;
    const skip = { TopView: 1, SaveArea: 1, FunctionChestPreviewView: 1 };
    const words = ['确定', '确认', '继续', '点击继续', '关闭', '好的', '知道了', '点击关闭'];
    const views = popup.children || [];
    for (let v = 0; v < views.length; v++) {
      const view = views[v];
      if (!view || !view.activeInHierarchy || skip[view.name]) continue;
      let hit = null;
      let fallback = null;
      const stack = [view];
      let guard = 0;
      while (stack.length && guard < 600) {
        guard += 1;
        const n = stack.pop();
        if (!n || n.activeInHierarchy === false) continue;
        const comps = n._components || [];
        for (let i = 0; i < comps.length; i++) {
          let cls = '';
          try { cls = window.cc.js.getClassName(comps[i]); } catch (_) { cls = ''; }
          if (cls === 'cc.Button' && !fallback) fallback = { node: n, comp: comps[i] };
          if (cls === 'cc.Label') {
            const text = String(comps[i].string || '').trim();
            if (words.indexOf(text) >= 0) { hit = n; break; }
          }
        }
        if (hit) break;
        const kids = n.children || [];
        for (let j = 0; j < kids.length; j++) stack.push(kids[j]);
      }
      let target = null;
      if (hit) {
        let p = hit;
        let btn = null;
        while (p && p !== popup) {
          const cs = p._components || [];
          for (let i = 0; i < cs.length; i++) {
            try { if (window.cc.js.getClassName(cs[i]) === 'cc.Button') { btn = cs[i]; break; } } catch (_) {}
          }
          if (btn) break;
          p = p.parent;
        }
        target = { node: (btn && btn.node) || hit, comp: btn || null };
      } else if (fallback && /Reward|Result|Award|Obtain|Chest|Tips/i.test(String(view.name))) {
        target = fallback;
      }
      if (target) {
        try { target.node.emit('click', target.comp || target.node); return true; } catch (_) { /* next */ }
      }
    }
    return false;
  }


  function tickFunctionChest(ctx, service, info) {
    const fc = info.functionChest;
    if (!fc) return false;
    const box = state.chest;
    const ts = now();
    if (chestFuncBusy && ts > chestFuncUntil) chestFuncBusy = false;
    if (ts < chestCloseUntil) {
      if (!chestFuncBusy && chestCloseRewardPopup(info)) chestCloseUntil = now() + 600;
      return true;
    }
    if (ts < chestFuncScanAt) return chestFuncBusy;
    chestFuncScanAt = ts + 350;
    if (chestFuncBusy) return true;

    const exhaustedName = info.exhausted || 'VAFR';
    const preview = chestFindPreview(fc);
    if (preview) {
      if (typeof service[exhaustedName] === 'function') {
        try {
          if (service[exhaustedName]()) { box.reason = '宝箱次数已用完'; return true; }
        } catch (_) { /* ignore */ }
      }
      // 有双倍按钮就先双倍，没有了再普通领取
      let method = fc.claimMethod || 'QJRN';
      let doubled = false;
      try {
        const dbl = preview[fc.doubleButton || 'QXRJ'];
        if (dbl && dbl.node && dbl.node.activeInHierarchy) {
          method = fc.doubleMethod || 'QVRI';
          doubled = true;
        }
      } catch (_) { doubled = false; }
      chestFuncBusy = true;
      chestFuncUntil = ts + Math.max(5000, Number(fc.claimTimeoutMs) || 20000);
      box.reason = doubled ? '正在双倍领取宝箱…' : '正在领取宝箱…';
      Promise.resolve(preview[method]()).then(() => {
        box.count += 1;
        box.lastAt = now();
        box.reason = (doubled ? '已双倍领取宝箱（' : '已领取宝箱（') + box.count + ' 次）';
        chestFuncBusy = false;
        chestCloseUntil = now() + 3500;
      }).catch((cause) => {
        chestFuncBusy = false;
        chestCloseUntil = now() + 2000;
        box.reason = '领取宝箱失败：' + msgOf(cause);
      });
      return true;
    }

    if (typeof service[exhaustedName] === 'function') {
      try {
        if (service[exhaustedName]()) { box.reason = '宝箱次数已用完'; return true; }
      } catch (_) { /* ignore */ }
    }

    const btn = chestFindButton(fc, info);
    if (btn) {
      if (ts < box.nextAt) return true;
      box.nextAt = ts + Math.max(600, Number(fc.intervalMs) || 1200);
      try {
        const comps = btn.node._components || [];
        let btnComp = null;
        for (let i = 0; i < comps.length; i++) {
          try { if (window.cc.js.getClassName(comps[i]) === 'cc.Button') { btnComp = comps[i]; break; } } catch (_) {}
        }
        btn.node.emit('click', btnComp || btn.node);
        box.reason = '发现宝箱按钮，已点击';
      } catch (cause) {
        box.reason = '点宝箱按钮失败：' + msgOf(cause);
      }
      return true;
    }
    return false;
  }

  function tickChest() {
    const box = state.chest;
    if (!box.enabled) {
      chestStopWalk();
      return;
    }
    let service, ctx, info;
    try {
      info = chestConfig();
      service = chestService();
      ctx = chestContext();
    } catch (cause) {
      chestStopWalk();
      box.reason = '等待地图：' + msgOf(cause);
      return;
    }
    ensureChestScope(ctx);

    // 0) 地图上的“宝箱”按钮 / 领取面板：优先直接点，不走动
    try {
      if (tickFunctionChest(ctx, service, info)) { chestStopWalk(); return; }
    } catch (_) { /* 不影响后面的兜底逻辑 */ }

    const openRadius = Math.max(10, Number(info.openRadius) || 45);

    // 1) 服务端刷的“惊喜宝箱”：只在已经到旁边时开，绝不移动人物
    let surprise = null;
    try { surprise = chestSurpriseTarget(ctx, service, info); } catch (_) { surprise = null; }

    if (surprise) {
      if (surprise.dist <= openRadius) {
        chestStopWalk();
        if (box.busy || now() < box.nextAt) return;
        box.nextAt = now() + Math.max(2000, Number(box.intervalMs) || 8000);
        box.busy = true;
        box.reason = '正在开宝箱（惊喜宝箱）…';
        try {
          const pending = service[info.open || 'OUSX'](ctx.mapId, ctx.locId);
          box.count += 1;
          box.lastAt = now();
          box.busy = false;
          chestRetry[surprise.pklj] = now() + 15000;
          box.reason = '已发送开宝箱请求（' + box.count + ' 次）';
          if (pending && typeof pending.then === 'function') {
            pending
              .then((res) => {
                const code = chestResultCode(res);
                if (code === null) { box.reason = '已尝试开启宝箱（' + box.count + ' 次）'; return; }
                if (code === 0) { box.reason = '已开启宝箱（' + box.count + ' 次）'; return; }
                box.reason = '开宝箱失败：错误码 ' + code;
              })
              .catch((cause) => { box.reason = '开宝箱失败：' + msgOf(cause); });
          }
        } catch (cause) {
          box.busy = false;
          box.reason = '开宝箱失败：' + msgOf(cause);
        }
        return;
      }
      chestStopWalk();
      box.reason = '惊喜宝箱距离 ' + Math.round(surprise.dist) + '（不会移动人物）';
      return;
    }

    // 2) 普通地图宝箱：已经在范围内才开（这类箱子服务端未必认，失败会显示错误码）
    chestStopWalk();
    let near = null;
    let serverTarget = null;
    try { serverTarget = chestServerTarget(ctx, service, info); } catch (_) { serverTarget = null; }
    if (!serverTarget) {
      try { near = chestPointTarget(ctx, service, info); } catch (_) { near = null; }
    }
    const target = serverTarget || (near && near.best && near.best.within ? near.best : null);

    if (!target) {
      if (near && near.best) {
        box.reason = '监控中：附近没有可开的宝箱（最近 ' + Math.round(near.best.dist) + '，范围 ' + near.radius + '）';
      } else {
        box.reason = '监控中：当前地图暂时没有宝箱';
      }
      return;
    }
    if (box.busy || now() < box.nextAt) return;
    box.nextAt = now() + Math.max(2000, Number(box.intervalMs) || 8000);
    box.busy = true;
    box.reason = '正在开宝箱（' + target.pklj + '）…';
    try {
      const pending = service[info.interact || 'NYJR'](target.zskd, ctx.mapId, ctx.locId);
      box.count += 1;
      box.lastAt = now();
      box.busy = false;
      if (target.source === 'server') chestRetry[target.pklj] = now() + 15000;
      else chestDone[target.pklj] = 1;
      box.reason = '已发送开宝箱请求（' + target.pklj + '）';
      if (pending && typeof pending.then === 'function') {
        pending
          .then((res) => {
            const code = chestResultCode(res);
            if (code === null) { box.reason = '已尝试开启宝箱（' + box.count + ' 次）'; return; }
            if (code === 0) { box.reason = '已开启宝箱（' + box.count + ' 次）'; return; }
            delete chestDone[target.pklj];
            chestFails[target.pklj] = (chestFails[target.pklj] || 0) + 1;
            if (chestFails[target.pklj] >= 3) chestDone[target.pklj] = 1;
            chestRetry[target.pklj] = now() + 60000;
            box.reason = '开宝箱失败：错误码 ' + code;
          })
          .catch((cause) => {
            delete chestDone[target.pklj];
            chestFails[target.pklj] = (chestFails[target.pklj] || 0) + 1;
            if (chestFails[target.pklj] >= 3) chestDone[target.pklj] = 1;
            chestRetry[target.pklj] = now() + 60000;
            box.reason = '开宝箱失败：' + msgOf(cause);
          });
      }
    } catch (cause) {
      box.busy = false;
      box.reason = '开宝箱失败：' + msgOf(cause);
    }
  }

  /** BOSS 关键字 / 编号：映射表给默认值，界面上填的覆盖项优先。 */
  function bossMatchers(cfg) {
    const extra = window.__zzAssistNames || {};
    const collect = (list, fallback) => {
      const out = [];
      const push = item => {
        const text = String(item === undefined || item === null ? '' : item).trim();
        if (text) out.push(text);
      };
      if (Array.isArray(list)) list.forEach(push);
      if (Array.isArray(fallback)) fallback.forEach(push);
      return out;
    };
    const keywords = collect(extra.bossKeywords || extra.boss_keywords, cfg.bossKeywords);
    const ids = collect(extra.bossIds || extra.boss_ids, cfg.bossIds);
    let minHp = Number(extra.bossHpMin || extra.boss_hp_min || cfg.bossHpMin);
    if (!Number.isFinite(minHp) || minHp <= 0) minHp = 500000;
    return { keywords, ids, minHp };
  }

  /**
   * 这只怪算不算 BOSS：
   *   1) 名字 / 刷新点 / 模板里带关键字（真 BOSS 一般叫「XX（BOSS）」）；
   *   2) 名字里没带 BOSS 的，用血量兜底：真 BOSS 血量远高于普通怪（默认 >= 50 万）。
   * 配置里不要再放「领主/魔王/君主」——会把「骷髅领主」这类普通怪误判成 BOSS。
   */
  function unitIsBoss(unit, u, matchers, text, template, maxHp) {
    try {
      if (matchers.keywords.some(word => text.indexOf(String(word).toLowerCase()) >= 0)) {
        return true;
      }
      if (matchers.ids.some(id => String(template) === String(id)
          || text.indexOf(String(id).toLowerCase()) >= 0)) {
        return true;
      }
      let hpMax = maxHp;
      if (hpMax === undefined || hpMax === null) {
        try { hpMax = typeof unit.NXDX === 'function' ? unit.NXDX() : null; } catch (_) { hpMax = null; }
      }
      hpMax = Number(hpMax);
      if (Number.isFinite(hpMax) && hpMax >= (matchers.minHp || 500000)) return true;
    } catch (_) { /* ignore */ }
    return false;
  }

  /**
   * 这个实体是不是要盯的怪。
   *
   * 和参考工具一致：只认实体世界里的怪（unit[monster]() === true），并且
   *   - unit[attribute][server] === true（QJVQ.OMRK：服务端自己刷新的单位）跳过；
   *   - core.has(unit[index], component) 为真（带服务器刷新组件 KCYO）也跳过。
   * 死亡只看 unit[dead]()（AINJ，是否已死亡），不看「从列表消失」。
   */
  function unitInfo(unit, ctx, matchers) {
    const cfg = ctx.cfg;
    const u = cfg.unit;
    if (!unit || (u.monster && typeof unit[u.monster] === 'function' && unit[u.monster]() !== true)) return null;
    const attr = u.attribute ? unit[u.attribute] : null;
    if (attr && u.server && attr[u.server] === true) return null;
    if (ctx.component && u.has && u.index && ctx.core && typeof ctx.core[u.has] === 'function'
      && ctx.core[u.has](unit[u.index], ctx.component)) return null;
    if (u.camp && cfg.camps && unit[u.camp] !== cfg.camps.monster) return null;
    const tag = typeof unit[u.tag] === 'string' ? unit[u.tag] : '';
    const point = unit[u.point] || {};
    const template = unit[u.template];
    const name = String(point.name || '');
    const text = (tag + ' ' + name + ' ' + String(point.pointID || '')).toLowerCase();
    const isBoss = unitIsBoss(unit, u, matchers, text, template);
    const entity = unit[u.entity] !== undefined && unit[u.entity] !== null ? unit[u.entity] : unit[u.id];
    if (entity === undefined || entity === null) return null;
    let dead = false;
    try { dead = u.dead && typeof unit[u.dead] === 'function' ? !!unit[u.dead]() : false; } catch (_) { dead = false; }
    return { kind: isBoss ? 'boss' : 'mob', entity, name: name || tag, dead, unit };
  }

  function mapDayRoll() {
    const date = today();
    if (state.gold.date !== date) {
      state.gold.date = date;
      state.gold.today = 0;
      state.map.bossGold = 0;
      state.map.kills.mob = 0;
      state.map.kills.boss = 0;
    }
  }

  /** 顶部 HUD 里金币数字所在的 cc.Label（找到后缓存，节点失效再找）。 */
  function findGoldLabel(cfg) {
    const cc = window.cc;
    if (!cc || !cc.director) return null;
    const root = cc.director.getScene();
    if (!root) return null;
    let host = null;
    const stack = [root];
    while (stack.length) {
      const node = stack.pop();
      if (node.name === cfg.gold.node) { host = node; break; }
      const children = node.children || [];
      for (let i = 0; i < children.length; i += 1) stack.push(children[i]);
    }
    if (!host) return null;
    const queue = [host];
    let fallback = null;
    while (queue.length) {
      const node = queue.shift();
      const components = node._components || [];
      for (const component of components) {
        let text;
        try { text = component && component.string; } catch (_) { continue; }
        if (typeof text !== 'string') continue;
        if (node.name === cfg.gold.label) return component;
        if (!fallback && text) fallback = component;
      }
      const children = node.children || [];
      for (const child of children) queue.push(child);
    }
    return fallback;
  }

  /** "1,234" / "12.3万" / "1亿" 都换算成整数。 */
  function parseAmount(text) {
    const cleaned = String(text || '').replace(/[,\s]/g, '');
    const match = cleaned.match(/([0-9]+(?:\.[0-9]+)?)([^0-9.]?)/);
    if (!match) return null;
    const base = Number(match[1]);
    if (!Number.isFinite(base)) return null;
    const unit = (match[2] || '').toLowerCase();
    let scale = 1;
    if (unit === '千' || unit === 'k') scale = 1e3;
    else if (unit === '万' || unit === 'w') scale = 1e4;
    else if (unit === '亿') scale = 1e8;
    else if (unit === 'm') scale = 1e6;
    return Math.round(base * scale);
  }

  /** 读当前 HUD 金币（不依赖 mob/boss 开关，极速快乐统计用）。 */
  function goldNow() {
    try {
      const cfg = mapConfig();
      if (!state.map.goldLabel || !state.map.goldLabel.node || !state.map.goldLabel.node.isValid) {
        state.map.goldLabel = findGoldLabel(cfg);
      }
      if (!state.map.goldLabel) return null;
      const value = parseAmount(state.map.goldLabel.string);
      if (value !== null) state.map.goldLast = value;
      return value;
    } catch (_) {
      return null;
    }
  }

  /** 只在 BOSS 结算窗口内累加金币增量。 */
  function trackGold() {
    const cfg = mapConfig();
    if (!state.map.goldLabel || !state.map.goldLabel.node || !state.map.goldLabel.node.isValid) {
      state.map.goldLabel = null;
      if (now() >= state.map.goldNextFindAt) {
        state.map.goldNextFindAt = now() + 5000;
        state.map.goldLabel = findGoldLabel(cfg);
      }
      if (!state.map.goldLabel) return;
      state.map.goldLast = null;
    }
    const value = parseAmount(state.map.goldLabel.string);
    if (value === null) return;
    const last = state.map.goldLast;
    state.map.goldLast = value;
    if (!state.map.settleUntil || now() > state.map.settleUntil) return;
    if (last === null || value <= last) return;
    const gain = value - last;
    mapDayRoll();
    state.map.bossGold += gain;
    state.gold.today += gain;
  }

  /**
   * 重新进入当前地图：调用游戏自己的「地图正常重进」。
   *
   * 这是参考工具的同一套做法（映射别名 az_dituZhengchangChongjin）：
   *   world = VKXX（dt_fuwu），enter = VKXX.XIPH，状态 = VKXX.AGDA（dt_zhuangtai），
   *   mapId = VKXX.AGDA.POMD（dt_dangqianId）。
   * VKXX.XIPH(mapId) 内部会自己发请求并把 resp.EADX 交给 FROI，成功返回 true，
   * 同时 VKXX.ZRRU（dt_shitiShijie 实体世界）会变成新对象 —— 实测 true 且引用已更换。
   *
   * 之前用 scene.CKBZ(14, …) 是错的：那是「切到另一张地图」的入口，目标就是当前地图时
   * 服务端只回 WCHC=0、不带场景数据（连续 100 秒重试也一样）。
   */
  function mapEnter(ctx) {
    try {
    const cfg = ctx.cfg;
    const world = ctx.holder;
    if (typeof world[cfg.enter] !== 'function') throw Error('游戏里没有地图重进接口，需要更新映射');
    const normal = cfg.state ? world[cfg.state] : null;
    const mapId = normal && cfg.mapId ? normal[cfg.mapId] : null;
    if (mapId === undefined || mapId === null) throw Error('拿不到当前地图编号，请先进入地图');

    state.map.entering = true;
    state.map.lastEnterAt = now();
    if (!state.map.handled) state.map.handled = Object.create(null);
    try {
      const seen = state.map.seen || {};
      for (const id of Object.keys(seen)) {
        if (seen[id] && seen[id].dead) state.map.handled[id] = true;
      }
    } catch (_) { /* ignore */ }
    state.map.seen = Object.create(null);
    const kind = state.map.pendingKind;
    const label = kind === 'boss' ? 'BOSS' : '小怪';

    return Promise.resolve(fastEnterMap(world, cfg, mapId)).then(result => {
      if (result !== true) {
        // 游戏没开始切图（多数是刚切过图的冷却）：退避重试，别 5 秒一次硬刷
        state.map.entering = false;
        state.map.pendingKind = '';
        state.map.reloadFails = (state.map.reloadFails || 0) + 1;
        const waitMs = Math.min(30000, 10000 * state.map.reloadFails);
        state.map.bossAt = now() + waitMs;
        state.map.mobAt = now() + waitMs;
        runMapReport('重进地图没生效（游戏拒绝切图），' + Math.round(waitMs / 1000)
          + ' 秒后自动重试；如一直失败可点「清除卡图」');
        return '';
      }
      state.map.reloadFails = 0;
      // 和参考工具一致：重进成功后清空这轮死亡计时；怪若还没活，下一轮会重新计时再重进
      state.map.deathSince = Object.create(null);
      state.map.enterBlocked = false;
      mapDayRoll();
      runMapReport(label + '死亡后已重新进入地图 ' + mapId);
      state.map.entering = false;
      state.map.pendingKind = '';
      return '';
    }).catch(cause => {
      state.map.entering = false;
      state.map.pendingKind = '';
      throw cause;
    });
    } catch (cause) {
      // 同步抛错（接口缺失/游戏拒绝）也必须解除 entering，不然刷新会永久停住
      state.map.entering = false;
      state.map.pendingKind = '';
      return Promise.reject(cause);
    }
  }

  function runMapReport(text) {
    state.map.lastAction = text;
    state.map.lastActionAt = now();
  }

  /**
   * 每个 tick 扫一遍实体世界的怪物（和参考工具同一套）：
   *   - 只看 unit[monster]() 为真的实体，跳过服务端自己刷新的（QJVQ.OMRK / KCYO 组件）；
   *   - 死亡 = unit[dead]()（AINJ），不是「从列表消失」；
   *   - 记录每只怪「第一次被发现死亡」的时间，死够设定秒数就重进地图；
   *   - 重进成功后清空这轮计时：如果怪还没活，下一轮会重新计时再重进一次，
   *     直到服务端把怪刷回来（参考工具就是这个行为）。
   */
  function tickMap() {
    const mobOn = !!state.mob.enabled;
    const bossOn = !!state.boss.enabled;
    if (!mobOn && !bossOn) return;
    const cfg = mapConfig();
    const ctx = mapContext();

    // 副本/过场/加载中不算；回到普通地图后重新观察
    if (!mapNormal(ctx)) {
      state.map.deathSince = Object.create(null);
      state.map.mobAt = 0;
      state.map.bossAt = 0;
      return;
    }

    const matchers = bossMatchers(cfg);
    const nowMs = now();
    const seen = Object.create(null);
    ctx.units[cfg.each](function (_index, unit) {
      let info = null;
      try { info = unitInfo(unit, ctx, matchers); } catch (_) { info = null; }
      if (info) seen[info.entity] = info;
      return false;
    });

    let bossAt = 0, mobAt = 0, bossName = '';
    for (const entity of Object.keys(seen)) {
      const info = seen[entity];
      if (!info.dead) {
        delete state.map.deathSince[entity];
        delete state.map.deadCounted[entity];
        if (state.map.handled) delete state.map.handled[entity];
        continue;
      }
      // 已经为这只怪重进过一次、但它还没活过来：别再触发刷新（否则会 9 秒一次无限重进）
      if (state.map.handled && state.map.handled[entity]) continue;
      // 每只怪只计一次击杀（重进后清空 deathSince 会重试，但不能再加一次击杀）
      if (!state.map.deadCounted[entity]) {
        state.map.deadCounted[entity] = true;
        mapDayRoll();
        if (info.kind === 'boss') { state.map.kills.boss += 1; bossName = info.name; }
        else state.map.kills.mob += 1;
      }
      if (state.map.deathSince[entity] === undefined) state.map.deathSince[entity] = nowMs;
      const seconds = Math.max(1, info.kind === 'boss' ? state.boss.seconds : state.mob.seconds);
      const due = state.map.deathSince[entity] + seconds * 1000;
      if (info.kind === 'boss') { if (!bossAt || due < bossAt) bossAt = due; if (!bossName) bossName = info.name; }
      else if (!mobAt || due < mobAt) mobAt = due;
    }
    for (const entity of Object.keys(state.map.deathSince)) if (!seen[entity]) delete state.map.deathSince[entity];
    for (const entity of Object.keys(state.map.deadCounted)) if (!seen[entity]) delete state.map.deadCounted[entity];
    state.map.seen = seen;

    // 自测：假死亡直接当「已经死了设定秒数」
    for (const info of state.map.fakeDeaths.splice(0)) {
      mapDayRoll();
      const due = nowMs - 1;   // 用「已过期」而不是 now+1：同一帧里就能触发，避免 1ms 竞态把假死丢掉
      if (info.kind === 'boss') { state.map.kills.boss += 1; bossAt = due; bossName = info.name || '自测怪'; }
      else { state.map.kills.mob += 1; mobAt = due; }
    }

    state.map.lastBossName = bossName;
    state.map.bossAt = bossAt;
    state.map.mobAt = mobAt;
    if (bossAt && bossOn) {
      state.map.settleUntil = nowMs + BOSS_SETTLE_MS;
      state.map.pendingKind = 'boss';
      state.boss.reason = 'BOSS「' + (bossName || '未知') + '」已死亡，'
        + Math.max(0, Math.ceil((bossAt - nowMs) / 1000)) + ' 秒后重进地图';
    }
    if (mobAt && mobOn && !bossAt) {
      state.map.pendingKind = state.map.pendingKind || 'mob';
      state.mob.reason = '小怪已死亡，'
        + Math.max(0, Math.ceil((mobAt - nowMs) / 1000)) + ' 秒后重进地图';
    }

    if (state.map.entering && now() - (state.map.lastEnterAt || 0) > 20000) {
      // 重进卡住（游戏没回调/被拒绝）时恢复监控，不然界面会一直停在「0 秒后重进地图」
      state.map.entering = false;
      state.map.pendingKind = '';
      state.map.bossAt = 0;
      state.map.mobAt = 0;
      runMapReport('重进地图超时，已恢复监控');
    }
    if (!state.map.entering) {
      const bossDue = bossOn && state.map.bossAt && now() >= state.map.bossAt;
      const mobDue = mobOn && state.map.mobAt && now() >= state.map.mobAt;
      if (bossDue || mobDue) {
        state.map.mobAt = 0;
        state.map.bossAt = 0;
        if (state.map.enterBlocked) {
          state.map.pendingKind = '';
        } else {
          if (!state.map.pendingKind) state.map.pendingKind = bossDue ? 'boss' : 'mob';
          void Promise.resolve().then(() => mapEnter(ctx)).catch(cause => {
            state.map.entering = false;
            state.map.pendingKind = '';
            const text = '重新进图失败：' + msgOf(cause);
            state.mob.reason = text;
            state.boss.reason = text;
            runMapReport(text);
          });
        }
      }
    }

    try { trackGold(); } catch (_) { /* 金币读不到不影响重进 */ }

    if (!state.map.entering) {
      const gold = state.map.bossGold ? '；今日 BOSS 金币 ' + state.map.bossGold : '';
      const kills = '（今日小怪 ' + state.map.kills.mob + ' / BOSS ' + state.map.kills.boss + '）';
      const blocked = state.map.enterBlocked ? '；这张地图不支持自动重进（进副本后自动恢复）' : '';
      const retry = state.map.reloadFails ? '（上次被拒，可点「清除卡图」）' : '';
      if (!state.mob.reason || state.mob.reason.indexOf('失败') < 0) {
        state.mob.reason = mobOn
          ? (state.map.mobAt
            ? '小怪已死亡，' + Math.max(0, Math.ceil((state.map.mobAt - now()) / 1000)) + ' 秒后重进地图' + retry
            : '监控中：小怪死亡后 ' + state.mob.seconds + ' 秒重进地图' + kills + blocked)
          : '已关闭';
      }
      if (!state.boss.reason || state.boss.reason.indexOf('失败') < 0) {
        state.boss.reason = bossOn
          ? (state.map.bossAt
            ? 'BOSS 已死亡，' + Math.max(0, Math.ceil((state.map.bossAt - now()) / 1000)) + ' 秒后重进地图' + gold + retry
            : '监控中：BOSS 死亡后 ' + state.boss.seconds + ' 秒重进地图' + gold + blocked)
          : '已关闭';
      }
    }
  }

  function mapStop(reason) {
    state.mob.enabled = false;
    state.boss.enabled = false;
    state.map.mobAt = 0;
    state.map.bossAt = 0;
    state.map.seen = Object.create(null);
    state.map.deathSince = Object.create(null);
    state.map.pendingKind = '';
    const text = reason || '已关闭';
    state.mob.reason = text;
    state.boss.reason = text;
  }

  /* ------------------------------------------------------------------ *
   * 六、战斗参数：英雄倍伤 / 视野（初始索敌）/ 技能冷却
   *
   * 全部照参考工具的接口实现（别名 → 4 位随机名的映射见 assist_mapping.json）：
   *   倍伤：hook 受伤结算 JPVU.prototype.BMGQ，只放大「我方英雄」打出的伤害字段；
   *   视野：改怪物配置 MonsterAttribute.PKMY（初始索敌半径），当前地图实例再写 QJVQ.NAYM；
   *   冷却：改技能冷却对象 VSWM.XAEU（毫秒）——优先写当前战斗配置，退回全局技能表。
   * 这三项和「地图刷新」互斥：参考工具同样要求先关地图刷新再改战斗参数。
   * ------------------------------------------------------------------ */

  const combat = {
    damage: {
      hook: null, context: null, seen: null, value: 1, enabled: false, reason: '',
      shieldEnabled: false, shieldValue: 0,
    },
    vision: { written: [], core: null, target: null, enabled: false, reason: '' },
    cooldown: { written: [], config: null, enabled: false, reason: '' },
  };
  let combatSyncAt = 0;

  function combatConfig() {
    const build = mapping();
    if (!build) {
      state.missingMapping = true;
      throw Error('该游戏版本还没有字段映射，需要更新映射表');
    }
    const cfg = build.combat;
    if (!cfg || !cfg.config || !cfg.damage || !cfg.cooldown) {
      throw Error('该游戏版本还没有倍伤 / 视野 / 冷却映射，需要更新映射表');
    }
    return cfg;
  }

  /** 按导出名找类：有些类所在的模块名不等于类名，直接扫模块表最稳。 */
  function combatClass(name) {
    const system = window.System;
    if (!system || typeof system.entries !== 'function') {
      throw Error('游戏还没加载完成，请进入游戏主界面后重试');
    }
    for (const pair of system.entries()) {
      const exports = pair && pair[1];
      if (!exports) continue;
      let value = null;
      try { value = exports[name]; } catch (_) { continue; }
      if (typeof value === 'function' && value.prototype) return value;
    }
    return null;
  }

  /** 配置读取器：参考工具的 az_peizhiGen + fw_tongyongDanli + az_chaPeizhi。 */
  function combatManager(cfg) {
    // 新版配置读取器：挂在服务持有者下面（如 DYCU.NFCJ），是已初始化的实例
    if (cfg.config.holder) {
      for (const pair of window.System.entries()) {
        const exports = pair && pair[1];
        if (!exports || typeof exports !== 'object') continue;
        let value = null;
        try { value = exports[cfg.config.holder]; } catch (_) { continue; }
        if (value && cfg.config.manager) {
          try { value = value[cfg.config.manager]; } catch (_) { value = null; }
        }
        if (value && typeof value[cfg.config.table] === 'function') return value;
      }
    }
    const cls = combatClass(cfg.config.module);
    if (!cls) throw Error('游戏配置模块（' + cfg.config.module + '）还没加载，请进入游戏主界面后重试');
    let manager = null;
    try { manager = cls[cfg.config.singleton]; } catch (_) { manager = null; }
    if (!manager || typeof manager[cfg.config.table] !== 'function') manager = singletonOf(cls);
    if (!manager || typeof manager[cfg.config.table] !== 'function') {
      throw Error('游戏配置读取入口还没就绪，请进入游戏场景后重试');
    }
    return manager;
  }

  function combatWorld(cfg) {
    const holder = window[cfg.world.world];
    if (holder) return holder;
    const system = window.System;
    if (!system || typeof system.entries !== 'function') throw Error('游戏还没加载完成');
    const bags = [...system.entries()]
      .map(pair => pair && pair[1] && pair[1][cfg.world.registry])
      .filter(Boolean);
    const worlds = [...new Set(bags.map(bag => bag[cfg.world.world]).filter(Boolean))];
    if (worlds.length !== 1) throw Error('当前游戏地图还没就绪，请进入地图后重试');
    return worlds[0];
  }

  /** 只认可写的数据属性（不触发 getter/setter）。 */
  function writableNumber(owner, key) {
    if (!owner || typeof owner !== 'object' || !key) return false;
    let cursor = owner;
    let guard = 0;
    while (cursor && guard < 8) {
      guard += 1;
      let desc = null;
      try { desc = Object.getOwnPropertyDescriptor(cursor, key); } catch (_) { return false; }
      if (desc) {
        return 'value' in desc && !!desc.writable && typeof desc.value === 'number' && Number.isFinite(desc.value);
      }
      try { cursor = Object.getPrototypeOf(cursor); } catch (_) { return false; }
    }
    return false;
  }

  /** 写一个数值并记住原值；同一个对象/字段只记一次，关掉时按原样还原。 */
  function combatWrite(list, owner, key, value) {
    if (!writableNumber(owner, key)) return false;
    for (const entry of list) if (entry.owner === owner && entry.key === key) return true;
    const entry = {
      owner, key, original: owner[key], last: value,
      own: Object.getOwnPropertyDescriptor(owner, key),
    };
    try { owner[key] = value; } catch (_) { return false; }
    if (owner[key] !== value) return false;
    list.push(entry);
    return true;
  }

  function combatRestore(list) {
    const left = [];
    for (const entry of list) {
      try {
        if (entry.owner[entry.key] !== entry.last) { left.push(entry); continue; }
        if (entry.own) Object.defineProperty(entry.owner, entry.key, entry.own);
        else delete entry.owner[entry.key];
        if (entry.owner[entry.key] !== entry.original) left.push(entry);
      } catch (_) { left.push(entry); }
    }
    return left;
  }

  /* ---- 倍伤 ---- */

  function damageContext(cfg) {
    const moduleName = cfg.damage.unitModule;
    const cls = combatClass(moduleName);
    if (!cls) throw Error('伤害结算模块（' + moduleName + '）还没加载，请进入游戏后重试');
    const owner = cls.prototype;
    const desc = Object.getOwnPropertyDescriptor(owner, cfg.damage.receive);
    if (!desc || typeof desc.value !== 'function' || !desc.writable || !desc.configurable) {
      throw Error('当前游戏版本不支持英雄伤害结算（入口不是可写方法）');
    }
    const world = combatWorld(cfg);
    const core = world[cfg.world.core];
    if (!core) throw Error('实体世界还没就绪，请进入地图后重试');
    const heroes = () => {
      const manager = typeof core[cfg.world.manager] === 'function' ? core[cfg.world.manager]() : null;
      if (typeof core[cfg.world.team] !== 'function' || typeof core[cfg.world.read] !== 'function'
        || !manager || typeof manager[cfg.world.members] !== 'function') {
        throw Error('当前地图还没有我方队伍');
      }
      const team = core[cfg.world.team](world[cfg.world.player]);
      if (!Number.isInteger(team) || team <= 0) throw Error('当前场景还没找到我方队伍');
      const members = manager[cfg.world.members](team);
      if (!Array.isArray(members)) throw Error('我方英雄列表格式异常');
      return members
        .map(id => core[cfg.world.read](id))
        .filter(unit => unit && typeof unit[cfg.damage.hero] === 'function' && unit[cfg.damage.hero]() === true);
    };
    heroes();
    return { owner, descriptor: desc, fields: cfg.damage, core, heroes };
  }

  function damageMultiply(box, packet) {
    const fields = box.context.fields;
    if (!packet || typeof packet !== 'object') throw Error('英雄伤害结算数据异常');
    if (box.seen.has(packet)) return;
    const attacker = packet[fields.attacker];
    if (!attacker) return;
    const hero = attacker[fields.origin];
    if (!hero || typeof hero[fields.hero] !== 'function' || hero[fields.hero]() !== true) return;
    if (box.context.heroes().indexOf(hero) < 0) return;
    const values = [];
    for (const key of fields.numbers) {
      if (!writableNumber(packet, key)) throw Error('伤害字段不可写，已停止倍伤');
      const value = packet[key] * box.value;
      if (!Number.isFinite(value)) throw Error('倍伤结果超出范围，请降低倍率');
      values.push(value);
    }
    fields.numbers.forEach((key, index) => { packet[key] = values[index]; });
    box.seen.add(packet);
  }

  /**
   * 英雄免伤：同一个伤害包里，被打的是我方英雄（KXRF）就按比例削减。
   * 只削减伤害数值，不改任何单位属性，也不碰血条以外的逻辑。
   * 判定只看「这是不是英雄」，不依赖当前队伍的实体列表——这样切图后也继续生效。
   */
  function damageShield(box, packet) {
    const fields = box.context.fields;
    if (!packet || typeof packet !== 'object') return;
    const key = fields.target || 'KXRF';
    const target = packet[key];
    if (!target) return;
    if (typeof target[fields.hero] !== 'function' || target[fields.hero]() !== true) return;
    const keep = Math.max(0, Math.min(1, 1 - (box.shieldValue || 0) / 100));
    const values = [];
    for (const name of fields.numbers) {
      if (!writableNumber(packet, name)) throw Error('伤害字段不可写，已停止免伤');
      values.push(keep <= 0 ? 0 : packet[name] * keep);
    }
    fields.numbers.forEach((name, index) => { packet[name] = values[index]; });
    if (fields.zeroField && packet[fields.zeroField] !== undefined && keep <= 0) {
      packet[fields.zeroField] = 0;
    }
  }

  /** 装伤害结算钩子（倍伤 / 免伤 共用同一个，避免重复包一层）。 */
  function ensureDamageHook(cfg) {
    const box = combat.damage;
    if (box.hook && box.hook.owner[box.hook.key] === box.hook.wrapper) return box.context;
    const context = damageContext(cfg);
    box.seen = new WeakSet();
    const wrapper = function (packet) {
      if (box.enabled) {
        try {
          damageMultiply(box, packet);
        } catch (cause) {
          box.enabled = false;
          state.combat.damage.enabled = false;
          state.combat.damage.reason = '已停止：' + msgOf(cause);
        }
      }
      if (box.shieldEnabled) {
        try {
          damageShield(box, packet);
        } catch (cause) {
          box.shieldEnabled = false;
          state.combat.shield.enabled = false;
          state.combat.shield.reason = '已停止：' + msgOf(cause);
        }
      }
      // 辅助自己出错也照常执行游戏原来的结算流程
      return Reflect.apply(context.descriptor.value, this, arguments);
    };
    Object.defineProperty(context.owner, cfg.damage.receive, { ...context.descriptor, value: wrapper });
    box.hook = { owner: context.owner, key: cfg.damage.receive, descriptor: context.descriptor, wrapper };
    box.context = context;
    return context;
  }

  function setDamage(cfg, value) {
    const box = combat.damage;
    const range = (cfg.ranges && cfg.ranges.damage) || [1, 70000];
    if (!(value >= range[0] && value <= range[1])) {
      throw Error('倍率需要在 ' + range[0] + ' - ' + range[1] + ' 之间');
    }
    const context = ensureDamageHook(cfg);
    box.value = value;
    box.enabled = true;
    return { multiplier: value, heroes: context.heroes().length };
  }

  function setShield(cfg, percent) {
    const box = combat.damage;
    if (!(percent > 0 && percent <= 100)) throw Error('免伤比例需要在 1 - 100 之间');
    const context = ensureDamageHook(cfg);
    box.shieldValue = percent;
    box.shieldEnabled = true;
    return { percent, heroes: context.heroes().length };
  }

  /** 倍伤和免伤共用同一个钩子：两个都关了才还原。 */
  function stopDamageHook() {
    const box = combat.damage;
    if (box.enabled || box.shieldEnabled) return;
    const hook = box.hook;
    if (hook && hook.owner[hook.key] === hook.wrapper) {
      try { Object.defineProperty(hook.owner, hook.key, hook.descriptor); } catch (_) { /* 外部锁定就等换页恢复 */ }
    }
    box.hook = null;
    box.context = null;
  }

  function stopDamage() {
    combat.damage.enabled = false;
    stopDamageHook();
  }

  function stopShield() {
    combat.damage.shieldEnabled = false;
    stopDamageHook();
  }

  /* ---- 视野（初始索敌半径） ---- */

  function visionRows(cfg) {
    const manager = combatManager(cfg);
    const monsters = manager[cfg.config.table](cfg.config.monsterTable);
    if (!Array.isArray(monsters)) throw Error('怪物配置表（' + cfg.config.monsterTable + '）读取失败');
    const rows = [];
    for (const row of monsters) {
      if (!row) continue;
      const value = row[cfg.config.vision];
      if (typeof value === 'number' && value >= 300 && value <= 600) rows.push(row);
    }
    if (!rows.length) throw Error('怪物配置里没找到可改的视野字段（版本可能变了）');
    return { manager, monsters, rows };
  }

  function applyVision(cfg, mode) {
    const target = mode === 0 ? 0 : ((cfg.vision && cfg.vision.expand) || 1400);
    const scan = visionRows(cfg);
    const world = combatWorld(cfg);
    const core = world[cfg.world.core];
    const list = combat.vision.written;
    const ids = new Set();
    for (const row of scan.rows) ids.add(row[cfg.world.configId]);
    let configs = 0;
    // 配置表行本身就是刷怪用的对象：直接改，进图后新刷的怪都会用 0 视野
    for (const row of scan.rows) {
      if (combatWrite(list, row, cfg.config.vision, target)) configs += 1;
    }
    if (core && typeof core[cfg.world.monsterConfig] === 'function') {
      for (const row of scan.rows) {
        const id = row[cfg.world.configId];
        let conf = null;
        try { conf = core[cfg.world.monsterConfig](id); } catch (_) { conf = null; }
        if (!conf) continue;
        if (conf[cfg.world.configId] !== undefined && conf[cfg.world.configId] !== id) continue;
        if (combatWrite(list, conf, cfg.config.vision, target)) configs += 1;
      }
    }
    // 当前地图的活怪：直接写活体属性（新版单位结构：位置.JUZL / 属性.YGSG / 阵营.SNAW）
    // 服务端会校验活体改动：默认只改配置（进图前开），不碰场上已生成的怪
    let units = 0;
    try {
      if (cfg.vision && cfg.vision.configOnly) throw Error('skip-live');
      const ctx = mapContext();
      const mcfg = ctx.cfg;
      const attrKey = mcfg.unitAttr || 'YGSG';
      const visionKey = mcfg.unitVision || 'QOGE';
      const campKey = mcfg.unitCamp || 'SNAW';
      const posKey = mcfg.unitPos || 'JUZL';
      const monsterCamp = Number(mcfg.monsterCamp || 3);
      ctx.units[ctx.cfg.each](function (_index, unit) {
        const pos = unit[posKey];
        if (!pos || Number(pos[campKey]) !== monsterCamp) return false;
        const attr = unit[attrKey];
        if (attr && combatWrite(list, attr, visionKey, target)) units += 1;
        return false;
      });
    } catch (_) { /* 不在普通地图时只改配置，进图后再生效 */ }
    if (!configs && !units) throw Error('没找到可以改的视野字段（版本可能变了）');
    combat.vision.core = core || null;
    combat.vision.target = target;
    return { target, configs, units };
  }

  /* ---- 技能冷却 ---- */

  /** 我方 10 个英雄自己的技能编号（只改这些，怪物不受影响）。 */
  function heroSkillIds(cfg) {
    const ids = new Set();
    try {
      const world = combatWorld(cfg);
      const core = world[cfg.world.core];
      const manager = core[cfg.world.manager]();
      const team = core[cfg.world.team](world[cfg.world.player]);
      const members = manager[cfg.world.members](team) || [];
      for (const id of members) {
        const unit = core[cfg.world.read](id);
        const attr = unit ? unit[cfg.world.attribute] : null;
        const list = attr && attr[cfg.world.attributeList || 'CNIS'];
        if (!Array.isArray(list)) continue;
        for (const row of list) {
          const skillKey = cfg.world.skillId || 'ZLTC';
          if (row && Number.isSafeInteger(row[skillKey])) ids.add(row[skillKey]);
        }
      }
    } catch (_) { /* 不在普通地图时返回空的，调用方会退化成全局 */ }
    return ids;
  }

  function cooldownRows(cfg) {
    const manager = combatManager(cfg);
    const skills = manager[cfg.config.table](cfg.config.skillTable);
    if (!Array.isArray(skills)) throw Error('技能配置表（' + cfg.config.skillTable + '）读取失败');
    const wanted = heroSkillIds(cfg);
    const rows = [];
    for (const row of skills) {
      if (!row) continue;
      const id = row[cfg.config.skill];
      if (!Number.isSafeInteger(id)) continue;
      // 只改我方英雄的技能；拿不到队伍时才退化成全局
      if (wanted.size && !wanted.has(id)) continue;
      const cd = row[cfg.config.cooldown];
      if (!cd || typeof cd !== 'object') continue;
      const ms = cd[cfg.config.ms];
      if (typeof ms !== 'number' || !Number.isFinite(ms)) continue;
      // 有冷却的技能都算（原来只认 40~60 秒的大招）
      if (ms < 1000) continue;
      rows.push({ id, row, cd });
    }
    if (!rows.length) throw Error('技能配置里没找到可改的冷却（版本可能变了）');
    return { manager, skills, rows, heroes: wanted.size };
  }

  /** 原生冷却读取入口（参考工具：az_lengqueDuquMokuai / az_lengqueDuquFangfa）。 */
  function cooldownLive(cfg) {
    const world = combatWorld(cfg);
    if (typeof world[cfg.cooldown.config] !== 'function') throw Error('当前战斗配置入口还没就绪');
    const config = world[cfg.cooldown.config]();
    if (!config || typeof config[cfg.cooldown.skill] !== 'function') throw Error('当前战斗技能配置还没就绪');
    return { world, config };
  }

  function applyCooldown(cfg, seconds) {
    const ms = Math.round(seconds * 1000);
    const range = (cfg.ranges && cfg.ranges.cooldown) || [0.1, 3600];
    if (!(seconds >= range[0] && seconds <= range[1])) {
      throw Error('冷却需要在 ' + range[0] + ' - ' + range[1] + ' 秒之间');
    }
    const scan = cooldownRows(cfg);
    let live = null;
    try { live = cooldownLive(cfg); } catch (_) { live = null; }
    const list = combat.cooldown.written;
    let ok = 0;
    for (const item of scan.rows) {
      let cd = item.cd;
      if (live) {
        let row = null;
        try { row = live.config[cfg.cooldown.skill](item.id); } catch (_) { row = null; }
        if (row && row[cfg.cooldown.field]) cd = row[cfg.cooldown.field];
      }
      if (cd && combatWrite(list, cd, cfg.cooldown.ms, ms)) ok += 1;
    }
    if (!ok) throw Error('技能冷却字段不可写（当前版本可能变了）');
    combat.cooldown.config = live ? live.config : null;
    return { skills: ok, ms, live: !!live };
  }

  /* ---- 对外：开关 / 快照 / 守护 ---- */

  function stopCombat(name) {
    const item = state.combat[name];
    const box = combat[name];
    if (name === 'damage') {
      stopDamage();
      item.enabled = false;
      item.reason = '已关闭';
      return;
    }
    if (name === 'shield') {
      stopShield();
      item.enabled = false;
      item.reason = '已关闭';
      return;
    }
    try { box.written = combatRestore(box.written); } catch (_) { /* 留到下一轮再试 */ }
    if (name === 'vision') box.core = null;
    else box.config = null;
    item.enabled = false;
    item.reason = box.written.length
      ? '已关闭（有 ' + box.written.length + ' 项没还原，重进游戏后会自然恢复）'
      : '已关闭';
  }

  function setCombat(name, value) {
    // 注意：实测倍伤 / 免伤 / 冷却 / 视野都会被服务端校验（弹「战斗数据与服务器不一致」），
    // 功能保留但默认关，要不要开由使用者自己决定。
    const cfg = combatConfig();
    const item = state.combat[name];
    if (name === 'vision' && state.mobOnly.enabled) {
      throw Error('请先关闭「只让 BOSS 打我」，再改视野');
    }
    // 免伤只改伤害数值，不碰单位属性，可以和地图刷新一起开
    if (name !== 'shield' && (state.mob.enabled || state.boss.enabled)) {
      throw Error('请先关闭小怪和 BOSS 地图刷新，再修改战斗参数');
    }
    const number = Number(value);
    const close = name === 'vision'
      ? (!Number.isFinite(number) || number < 0)
      : (!Number.isFinite(number) || number <= 0);
    if (close) {
      stopCombat(name);
      return { ok: true, message: '已关闭' };
    }
    if (item.enabled) stopCombat(name);

    if (name === 'damage') {
      const info = setDamage(cfg, number);
      item.enabled = true;
      item.value = number;
      item.reason = '已开启：我方英雄伤害 ×' + number + '（队伍 ' + info.heroes + ' 人）';
      return { ok: true, message: item.reason };
    }
    if (name === 'shield') {
      const info = setShield(cfg, number);
      item.enabled = true;
      item.value = number;
      item.reason = '已开启：我方英雄受到伤害 -' + number + '%（队伍 ' + info.heroes + ' 人）';
      return { ok: true, message: item.reason };
    }
    if (name === 'vision') {
      if (number !== 0 && number !== 1) throw Error('视野只有 0（不让怪发现）和 1（扩大索敌）两种');
      const info = applyVision(cfg, number);
      item.enabled = true;
      item.value = number;
      item.reason = number === 0
        ? '已开启：初始索敌 0（怪不会主动发现你）'
        : '已开启：索敌半径 ' + info.target + '（配置 ' + info.configs + ' 项 / 单位 ' + info.units + ' 只）';
      return { ok: true, message: item.reason };
    }
    const info = applyCooldown(cfg, number);
    item.enabled = true;
    item.value = number;
    item.reason = '已开启：' + info.skills + ' 个技能冷却 ' + number + ' 秒'
      + (info.live ? '（当前战斗立即生效）' : '（改的是全局技能表，下次进战斗生效）');
    return { ok: true, message: item.reason };
  }

  function combatActive() {
    // 免伤不算「会改战斗数值」的那类：它只削伤害数字，不和地图刷新冲突
    return ['damage', 'vision', 'cooldown'].some(name => state.combat[name].enabled);
  }

  function combatServerWarning() {
    try {
      const scene = window.cc && window.cc.director && window.cc.director.getScene();
      if (!scene) return false;
      let hit = false;
      (function walk(node) {
        if (hit) return;
        (node.components || node._components || []).forEach(function (comp) {
          if (hit) return;
          try {
            if (comp instanceof window.cc.Label && comp.string
              && String(comp.string).indexOf('战斗数据与服务器不一致') >= 0) hit = true;
          } catch (_) { /* ignore */ }
        });
        (node.children || []).forEach(walk);
      })(scene);
      return hit;
    } catch (_) {
      return false;
    }
  }

  function tickCombat() {
    // 战斗参数不依赖红包服务是否可用，只要有当前版本映射就能跑
    if (!mapping()) return;
    // 服务器校验弹窗：立刻还原视野等会被校验的参数，避免继续积累
    if ((state.combat.vision.enabled || state.combat.damage.enabled
      || state.combat.cooldown.enabled || state.mobOnly.enabled)
      && combatServerWarning()) {
      for (const name of ['vision', 'damage', 'cooldown']) {
        if (state.combat[name].enabled) {
          try { stopCombat(name); } catch (_) { /* ignore */ }
          state.combat[name].enabled = false;
          state.combat[name].reason = '已自动关闭：服务器提示战斗数据不一致';
        }
      }
      if (state.mobOnly.enabled) {
        try { mobOnlyStop('已自动关闭：服务器提示战斗数据不一致'); } catch (_) { /* ignore */ }
      }
    }
    if (now() < combatSyncAt) return;
    combatSyncAt = now() + 2000;

    // 关掉时有没还原成功的项，继续尝试
    for (const name of ['vision', 'cooldown']) {
      const box = combat[name];
      if (!state.combat[name].enabled && box.written.length) {
        try { box.written = combatRestore(box.written); } catch (_) { /* ignore */ }
      }
    }

    if (state.combat.damage.enabled || state.combat.shield.enabled) {
      const box = combat.damage;
      if (!box.hook || box.hook.owner[box.hook.key] !== box.hook.wrapper) {
        const text = '已停止：游戏重新加载了伤害结算入口，请重新开启';
        if (state.combat.damage.enabled) {
          stopDamage();
          state.combat.damage.enabled = false;
          state.combat.damage.reason = text;
        }
        if (state.combat.shield.enabled) {
          stopShield();
          state.combat.shield.enabled = false;
          state.combat.shield.reason = text;
        }
      }
    }

    if (state.combat.vision.enabled && combat.vision.core) {
      let alive = true;
      try {
        const cfg = combatConfig();
        alive = combatWorld(cfg)[cfg.world.core] === combat.vision.core;
      } catch (_) { alive = false; }
      if (!alive) {
        stopCombat('vision');
        state.combat.vision.reason = '已停止：地图已切换，请重新开启';
      }
    }

    if (state.combat.cooldown.enabled && combat.cooldown.config) {
      let alive = true;
      try {
        const cfg = combatConfig();
        const world = combatWorld(cfg);
        alive = typeof world[cfg.cooldown.config] === 'function'
          && world[cfg.cooldown.config]() === combat.cooldown.config;
      } catch (_) { alive = false; }
      if (!alive) {
        stopCombat('cooldown');
        state.combat.cooldown.reason = '已停止：战斗配置已刷新，请重新开启';
      }
    }
  }

  /* ------------------------------------------------------------------ *
   * 七、快速复活：全灭面板（KYUK）出现后自动复活
   *
   * 三种方式（映射见 assist_mapping.json 的 revive 段）：
   *   item = 调 yx_fuwu.RZFJ(false)，等同面板上的「复活」，消耗复活道具；
   *   ad   = 调 yx_fuwu.RZFJ(true)，等同「看广告复活」，不消耗道具；
   *   camp = 调面板的「放弃/返回」(HYHO)，回营地后英雄自动复活，
   *          再调地图重进 XIPH 回到原地图继续刷。
   * 延迟 delayMs 可配（0~10 秒），也就是「1 秒复活 / 2 秒复活」。
   * ------------------------------------------------------------------ */

  let reviveScanAt = 0;

  function reviveConfig() {
    const build = mapping();
    if (!build) {
      state.missingMapping = true;
      throw Error('该游戏版本还没有字段映射，需要更新映射表');
    }
    const cfg = build.revive;
    if (!cfg || !cfg.panel || !cfg.abandon) {
      throw Error('该游戏版本还没有快速复活映射，需要更新映射表');
    }
    return cfg;
  }

  function gameBag(cfg) {
    const system = window.System;
    if (!system || typeof system.get !== 'function') {
      throw Error('游戏还没加载完成，请进入游戏主界面后重试');
    }
    const mod = system.get(cfg.holderModule);
    const bag = mod && mod[cfg.holder];
    if (!bag) throw Error('游戏服务还没就绪，请进入游戏主界面后重试');
    return bag;
  }

  /**
   * 找当前弹出的「确认 / 确定」按钮，返回屏幕坐标（CSS 像素）。
   * 全灭面板点「放弃」后，游戏会再弹一个确认小窗；页内派发的假点击游戏不认，
   * 所以这里只算坐标，由界面用 CDP 真鼠标点一下。
   */
  function findConfirmPoint() {
    try {
      const cc = window.cc;
      const scene = cc && cc.director && typeof cc.director.getScene === 'function'
        ? cc.director.getScene() : null;
      if (!scene) return null;
      let W = 700, H = 1501.6;
      try {
        if (cc.view && typeof cc.view.getVisibleSize === 'function') {
          const vs = cc.view.getVisibleSize();
          if (vs && vs.width > 0 && vs.height > 0) { W = vs.width; H = vs.height; }
        }
      } catch (_) { /* 用默认设计分辨率 */ }
      const stack = [scene];
      let guard = 0;
      while (stack.length && guard < 6000) {
        guard += 1;
        const node = stack.pop();
        if (!node || node.activeInHierarchy === false) continue;
        const comps = node._components || [];
        for (let i = 0; i < comps.length; i += 1) {
          let cname = '';
          try { cname = (cc.js && typeof cc.js.getClassName === 'function' && cc.js.getClassName(comps[i])) || ''; } catch (_) { cname = ''; }
          if (cname !== 'cc.Label') continue;
          const text = String(comps[i].string || '').trim();
          if (text !== '确认' && text !== '确定') continue;
          const wp = node.getWorldPosition ? node.getWorldPosition() : null;
          if (!wp) continue;
          return {
            x: Math.round(wp.x / W * window.innerWidth * 10) / 10,
            y: Math.round((H - wp.y) / H * window.innerHeight * 10) / 10,
            text,
          };
        }
        const kids = node.children || [];
        for (let j = 0; j < kids.length; j += 1) stack.push(kids[j]);
      }
    } catch (_) { /* 没有就算了 */ }
    return null;
  }

  /** 全灭界面：按 cocos 类名找（KYUK），找不到再用「放弃方法 + 放弃按钮」兜底。 */
  function findDefeatPanel(cfg) {
    const cc = window.cc;
    const scene = cc && cc.director && typeof cc.director.getScene === 'function'
      ? cc.director.getScene() : null;
    if (!scene) return null;
    const stack = [scene];
    let guard = 0;
    while (stack.length && guard < 8000) {
      guard += 1;
      const node = stack.pop();
      if (!node || node.activeInHierarchy === false) continue;
      const comps = node.components || node._components || [];
      for (let i = 0; i < comps.length; i += 1) {
        const comp = comps[i];
        if (!comp) continue;
        let name = '';
        try {
          name = (cc.js && typeof cc.js.getClassName === 'function' && cc.js.getClassName(comp)) || '';
        } catch (_) { name = ''; }
        if (name && name === cfg.panel) return comp;
        if (!name && typeof comp[cfg.abandon] === 'function' && comp[cfg.abandonButton]) return comp;
      }
      const children = node.children || [];
      for (let j = 0; j < children.length; j += 1) stack.push(children[j]);
    }
    return null;
  }

  /** 调原生复活（useAd=true 就是看广告那种），带超时保护。 */
  function callNativeRevive(cfg, useAd) {
    const yx = gameBag(cfg)[cfg.heroService];
    if (!yx || typeof yx[cfg.revive] !== 'function') {
      throw Error('英雄服务里没有复活接口（' + cfg.revive + '），该版本可能改了');
    }
    return new Promise(resolve => {
      let settled = false;
      const finish = value => {
        if (settled) return;
        settled = true;
        resolve(value);
      };
      const timer = setTimeout(() => finish({ ok: false, error: '复活请求超时' }), 8000);
      try {
        yx[cfg.revive](!!useAd, function (ok, resp) {
          clearTimeout(timer);
          finish({ ok: !!ok, code: resp && resp.RUKU ? resp.RUKU.WCHC : undefined });
        });
      } catch (cause) {
        clearTimeout(timer);
        finish({ ok: false, error: msgOf(cause) });
      }
    });
  }

  /** 手动复活：点一下按钮就按免费极速流程走一遍（不依赖自动开关）。 */
  async function manualRevive() {
    const cfg = reviveConfig();
    const world = window[mapConfig().holder];
    const core = world[mapConfig().core];
    const spot = teamLeaderSpot();
    if (!spot) throw Error('读不到队伍坐标（先进入地图）');
    const box = state.revive;

    // 全灭：游戏不接受传送，只能放弃回城
    const panel = findDefeatPanel(cfg);
    if (panel) {
      box.reason = '全灭：正在放弃回城…';
      await reviveByCamp(cfg, panel);
      box.reason = '已回城复活，等地图就绪…';
      await waitWorldReady(20000);
      try { teleportNoFx(spot.x, spot.y); } catch (_) { try { teleportFire(spot.x, spot.y); } catch (_) { /* ignore */ } }
      await new Promise(r => setTimeout(r, 400));
      box.count += 1;
      box.lastResult = '手动复活（全灭回城）';
      return '全灭：已回城复活并传回原地';
    }

    const dead0 = deadHeroCount();
    if (!dead0) return '现在没有英雄倒地，不需要复活';

    // ① 先试只结束战斗（原地复活，0.1 秒，不传送）
    box.reason = '手动复活中…';
    leaveBattle();
    const tMemk = now();
    while (now() - tMemk < memkWaitMs()) {
      await new Promise(r => setTimeout(r, 40));
      if (deadHeroCount() === 0) {
        box.count += 1;
        box.lastResult = '手动复活完成（原地）';
        return '已原地复活 ' + dead0 + ' 个英雄（0.1 秒）';
      }
    }

    // ② 没起来就走营地瞬移
    const camp = campSpot(core, cfg.campTeleport);
    if (!camp) throw Error('读不到营地坐标（TCLA/CLAT）');
    leaveBattle();
    teleportNoFx(camp.x, camp.y);
    await new Promise(r => setTimeout(r, 80));
    try { teleportNoFx(spot.x, spot.y); } catch (_) { /* ignore */ }

    const t = now();
    while (now() - t < 3000) {
      await new Promise(r => setTimeout(r, 50));
      if (deadHeroCount() === 0) {
        box.count += 1;
        box.lastResult = '手动复活完成';
        return '已复活 ' + dead0 + ' 个英雄，已回到原地';
      }
    }

    // 兜底：等到真的复活再回来
    leaveBattle();
    teleportNoFx(camp.x, camp.y);
    const t2 = now();
    while (now() - t2 < 5000) {
      await new Promise(r => setTimeout(r, 80));
      if (deadHeroCount() === 0) break;
    }
    try { teleportNoFx(spot.x, spot.y); } catch (_) { /* ignore */ }
    box.count += 1;
    box.lastResult = '手动复活完成（兜底）';
    return deadHeroCount() === 0 ? '已复活并回到原地' : '复活没成功（营地坐标可能不对）';
  }

  /** 游戏自带的「立即复活」：RZFJ 发请求 + HVLS 应用服务器返回，原地把倒地英雄拉起来。
   *  只消耗绿币（映射里的 currencyId），不传送、怪不回血。 */
  function instantRevive(cfg) {
    const yx = gameBag(cfg)[cfg.heroService];
    const api = (cfg.instant && cfg.instant.api) || 'RZFJ';
    const applyName = (cfg.instant && cfg.instant.apply) || 'HVLS';
    if (!yx || typeof yx[api] !== 'function') {
      throw Error('英雄服务里没有复活接口（' + api + '），该版本可能改了');
    }
    return new Promise(resolve => {
      let settled = false;
      const finish = value => { if (!settled) { settled = true; resolve(value); } };
      const timer = setTimeout(() => finish({ ok: false, error: '复活请求超时' }), 8000);
      try {
        yx[api](false, function (ok, resp) {
          clearTimeout(timer);
          const code = resp && resp.RUKU ? resp.RUKU.WCHC : undefined;
          if (ok && resp) {
            // 和游戏面板一样：用服务器返回的战斗数据把客户端状态刷新过来
            try {
              const world = window[mapConfig().holder];
              if (world && typeof world[applyName] === 'function') world[applyName](resp.EADX);
            } catch (_) { /* ignore */ }
          }
          finish({ ok: !!ok, code });
        });
      } catch (cause) {
        clearTimeout(timer);
        finish({ ok: false, error: msgOf(cause) });
      }
    });
  }

  /** 回营地复活：点「放弃」回营地，再自动回原地图。 */
  function reviveByCamp(cfg, panel) {
    const mapCfg = mapConfig();
    const holder = window[mapCfg.holder];
    const stateObj = holder && mapCfg.state ? holder[mapCfg.state] : null;
    const mapId = stateObj && mapCfg.mapId ? stateObj[mapCfg.mapId] : null;
    if (typeof panel[cfg.abandon] !== 'function') throw Error('全灭面板没有「放弃/返回」入口');
    state.revive.savedMapId = mapId || 0;
    panel[cfg.abandon]();
    return new Promise((resolve, reject) => {
      setTimeout(() => {
        try {
          if (!state.revive.savedMapId) {
            resolve({ ok: true, how: '已放弃回营地（没记到地图编号，不自动回图）' });
            return;
          }
          if (!holder || typeof holder[mapCfg.enter] !== 'function') {
            throw Error('游戏里没有地图重进接口，无法回到地图 ' + state.revive.savedMapId);
          }
          const result = fastEnterMap(holder, mapCfg, state.revive.savedMapId);
          if (result === false) throw Error('回营地后返回地图失败（游戏返回 false）');
          resolve({ ok: true, how: '已放弃回营地复活并返回地图 ' + state.revive.savedMapId });
        } catch (cause) {
          reject(cause);
        }
      }, 2500);
    });
  }

  function reviveReset() {
    const box = state.revive;
    box.phase = '';
    box.pendingAt = 0;
    box.nextTryAt = 0;
    box.busy = false;
  }


  /** 营地坐标：游戏自己的返回点（TCLA / CLAT，返回按钮用的就是它）。 */
  function campSpot(core, cfg) {
    // 有些地图（如海底）游戏给的 CLAT 不在当前区域的坐标系里，可以在映射表里写死
    try {
      const mapCfg = mapConfig();
      const holder = window[mapCfg.holder];
      const st = holder && mapCfg.state ? holder[mapCfg.state] : null;
      const id = st ? st[mapCfg.mapId] : null;
      const table = (cfg && cfg.byMap) || {};
      const fixed = id === null || id === undefined ? null : table[String(id)];
      if (fixed && fixed.length === 2) return { x: Number(fixed[0]), y: Number(fixed[1]) };
    } catch (_) { /* 读不到就用游戏自己的 */ }
    const names = (cfg && cfg.campCoords) || ['TCLA', 'CLAT'];
    for (const name of names) {
      try {
        if (!core || typeof core[name] !== 'function') continue;
        const p = core[name]();
        if (p && Number.isFinite(p.x) && Number.isFinite(p.y)) return p;
      } catch (_) { /* 换下一个 */ }
    }
    return null;
  }

  /** 游戏传送请求：VKXX.ZAVH(x, y, true, cb)（服务端认可，不会哈希不一致）。 */
  function teleportTo(x, y) {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    const api = 'ZAVH';
    if (!world || typeof world[api] !== 'function') {
      throw Error('游戏没有传送入口（VKXX.' + api + '）');
    }
    return new Promise((resolve, reject) => {
      let done = false;
      const timer = setTimeout(() => {
        if (done) return;
        done = true;
        reject(Error('传送请求超时（游戏可能还在加载）'));
      }, 8000);
      try {
        world[api](x, y, true, function () {
          if (done) return;
          done = true;
          clearTimeout(timer);
          resolve(1);
        });
      } catch (cause) {
        if (done) return;
        done = true;
        clearTimeout(timer);
        reject(cause);
      }
    });
  }


  /** 真·瞬移：ZAVH 的 t=false 分支——不发加载动画、直接改位置，服务端请求照样会发。 */
  function teleportNoFx(x, y) {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    if (!world || typeof world.ZAVH !== 'function') throw Error('游戏没有传送入口（VKXX.ZAVH）');
    dropLoading();
    world.ZAVH(x, y, false, function () { /* 回调是同步的 */ });
  }

  /** 结束当前战斗状态（游戏自己的回城第一步，缺了它营地不会复活）。 */
  function leaveBattle() {
    try {
      const world = window[mapConfig().holder];
      if (world && typeof world.MEMK === 'function') world.MEMK();
      return true;
    } catch (_) { return false; }
  }

  /** 调 MEMK 后等原地复活的时长：界面上可自定义，0 = 不等待直接走营地。 */
  function memkWaitMs() {
    let ms = Number(state.revive.memkMs);
    if (!Number.isFinite(ms)) ms = 800;
    return Math.max(0, Math.min(5000, ms));
  }

  /** 每次复活完成后的冷却：界面上可自定义，0 = 不等待。 */
  function reviveCooldownMs(minMs) {
    let ms = Number(state.revive.cooldownMs);
    if (!Number.isFinite(ms)) ms = 500;
    ms = Math.max(0, Math.min(5000, ms));
    return Math.max(Number(minMs) || 0, ms);
  }

  /** 发传送请求但不等加载结束：服务端收到就生效，位置通常 0.1~0.3 秒就变。 */
  function teleportFire(x, y) {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    if (!world || typeof world.ZAVH !== 'function') throw Error('游戏没有传送入口（VKXX.ZAVH）');
    // 游戏在加载状态会直接忽略传送请求，先清掉
    dropLoading();
    world.ZAVH(x, y, true, function () { /* 不等它 */ });
  }

  /** 等地图真正加载完（core 就绪 + 不在加载/切图），连续 3 次才算稳。 */
  async function waitWorldReady(limitMs) {
    const began = now();
    let ok = 0;
    while (now() - began < limitMs) {
      await new Promise(r => setTimeout(r, 150));
      let ready = false;
      try {
        const mapCfg2 = mapConfig();
        const w = window[mapCfg2.holder];
        const st = w && mapCfg2.state ? w[mapCfg2.state] : null;
        const c = w && w[mapCfg2.core];
        ready = !!(c && typeof c[mapCfg2.manager] === 'function' && c[mapCfg2.manager]())
          && !(st && st.MAOP)
          && !(st && mapCfg2.changing && st[mapCfg2.changing]);
      } catch (_) { ready = false; }
      ok = ready ? ok + 1 : 0;
      if (ok >= 3) return true;
    }
    return false;
  }

  /** 快速复活日志（最近 12 条，方便排查） */
  function reviveLog(msg) {
    try {
      const box = state.revive;
      if (!box.log) box.log = [];
      let pos = null;
      try { pos = teamLeaderSpot(); } catch (_) { pos = null; }
      box.log.push({
        t: new Date().toTimeString().slice(0, 8),
        dead: (() => { try { return deadHeroCount(); } catch (_) { return -1; } })(),
        pos: pos ? [Math.round(pos.x), Math.round(pos.y)] : null,
        msg: String(msg || '').slice(0, 40),
      });
      if (box.log.length > 12) box.log.splice(0, box.log.length - 12);
    } catch (_) { /* ignore */ }
  }

  /** 隐藏重进地图时的过场加载页（UICanvas/Transition/MapTransitionView）。 */
  function hideMapTransition() {
    try {
      const cc = window.cc;
      const scene = cc && cc.director && typeof cc.director.getScene === 'function'
        ? cc.director.getScene() : null;
      if (!scene) return;
      const stack = [scene];
      let guard = 0;
      while (stack.length && guard < 5000) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        const nm = String(n.name || '');
        if (n.active && (nm === 'MapTransitionView' || nm === 'Transition')) n.active = false;
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* ignore */ }
  }

  /** 重进地图：隐藏加载页，并在新地图数据就绪时立刻返回（不等过场动画）。 */
  /** 取服务容器（模块导出里的 HQQD，里面有 OXIA 等 900 多个服务）。 */
  function servicesBag() {
    try {
      const system = window.System;
      if (!system || typeof system.entries !== 'function') return null;
      for (const pair of system.entries()) {
        const ex = pair[1];
        if (ex && typeof ex === 'object' && ex.HQQD && ex.HQQD.VKXX) return ex.HQQD;
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  /**
   * 重进地图时把过场加载页压成透明 + 动画加速：玩家只看到黑屏，看不到加载页。
   *
   * 两条红线（11-19 踩过）：
   *   1. 绝不能把 MapTransitionView / Transition 设 active=false —— 过场完成回调会被掐掉，
   *      XIPH 的 Promise 永远 pending，之后所有切图卡死，只能重开窗口。
   *   2. 必须等游戏自己的进图 Promise 结束再还原，中途还原/打断同样会卡住流程。
   * 所以这里只改两样「纯表现」的东西：节点上的 UIOpacity（透明度）、sp.Skeleton.timeScale。
   * 节点始终 active、动画始终播完、回调始终触发，只是画面上看不见。
   *
   * 实测进图总耗时 4.6 秒，其中「真在加载」的是：
   *   XIMY 地图地块图加载 1.6s + VSMO 等地块图就绪 0.6s
   * 纯动画只有 IQIP 退场 0.56s（外加开场的出场动画）。
   */
  const TRANSITION_SPEED = 4;
  let transitionOpacityClass = null;

  /** 这个版本 cc.UIOpacity 没挂到 cc 上，从预制体里已有的 UIOpacity 组件反查类。 */
  function opacityClassOf(root) {
    if (transitionOpacityClass) return transitionOpacityClass;
    try {
      const cc = window.cc;
      if (cc && cc.UIOpacity) { transitionOpacityClass = cc.UIOpacity; return transitionOpacityClass; }
    } catch (_) { /* 继续反查 */ }
    try {
      const stack = [root];
      let guard = 0;
      while (stack.length && guard < 400) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        const comps = n._components || [];
        for (let i = 0; i < comps.length; i += 1) {
          let name = '';
          try { name = window.cc.js.getClassName(comps[i]) || ''; } catch (_) { name = ''; }
          if (name === 'cc.UIOpacity') {
            transitionOpacityClass = comps[i].constructor;
            return transitionOpacityClass;
          }
        }
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  function setTransitionVisible(visible) {
    try {
      const root = transitionRootNode();
      if (!root) return false;
      const cls = opacityClassOf(root);
      if (!cls) return false;
      const op = root.getComponent(cls) || root.addComponent(cls);
      if (!op) return false;
      const target = visible ? 255 : 0;
      if (op.opacity !== target) op.opacity = target;
      return true;
    } catch (_) { return false; }
  }

  function transitionRootNode() {
    try {
      const scene = window.cc && window.cc.director && window.cc.director.getScene();
      if (!scene) return null;
      const stack = [scene];
      let guard = 0;
      while (stack.length && guard < 6000) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        if (String(n.name || '') === 'Transition') return n;
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  /** 过场预制体里的骨骼动画组件（出场/退场都是用它们播的）。 */
  function transitionSkeletons() {
    const out = [];
    try {
      const root = transitionRootNode();
      if (!root) return out;
      const stack = [root];
      let guard = 0;
      while (stack.length && guard < 3000) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        const comps = n._components || [];
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          // sp.Skeleton：有 timeScale 也有 setAnimation
          if (c && typeof c.timeScale === 'number' && typeof c.setAnimation === 'function') out.push(c);
        }
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* ignore */ }
    return out;
  }

  /** 重进地图期间隐藏加载页 + 动画加速；游戏进图 Promise 结束（动画播完）后还原。 */
  function fastTransitionWhile(running) {
    const touched = [];
    const tick = () => {
      try {
        setTransitionVisible(false);
        for (const skel of transitionSkeletons()) {
          if (skel.timeScale === TRANSITION_SPEED) continue;
          if (touched.indexOf(skel) < 0) touched.push(skel);
          skel.timeScale = TRANSITION_SPEED;
        }
      } catch (_) { /* ignore */ }
    };
    tick();
    const timer = setInterval(tick, 50);
    let stopped = false;
    const restore = () => {
      if (stopped) return;
      stopped = true;
      clearInterval(timer);
      setTimeout(() => {
        for (const skel of touched) {
          try { if (skel && skel.isValid !== false && skel.timeScale !== 1) skel.timeScale = 1; } catch (_) { /* ignore */ }
        }
        // 动画收完再把加载页恢复不透明：下次手动切图、报错弹窗照常显示
        setTransitionVisible(true);
      }, 200);
    };
    let settled = false;
    let hasPromise = false;
    try {
      if (running && typeof running.then === 'function') {
        hasPromise = true;
        running.then(() => { settled = true; restore(); }, () => { settled = true; restore(); });
      }
    } catch (_) { /* ignore */ }
    if (!hasPromise) {
      // 游戏这次没返回 Promise（或直接拒绝）：别让它一直 4 倍速，3 秒后还原
      setTimeout(restore, 3000);
      return restore;
    }
    const startedAt = now();
    const guard = () => {
      if (stopped) return;
      if (settled || now() - startedAt > 15000) { restore(); return; }
      setTimeout(guard, 500);
    };
    setTimeout(guard, 1000);
    return restore;
  }

  /** 当前地图里第一个「已解锁」的传送点编号（用于 LUSS 重载地图）。 */
  function pickTeleportPoint(mapId) {
    const rl = (mapping().map && mapping().map.reload) || {};
    try {
      const bag = servicesBag();
      const svc = bag && bag[rl.service || 'OXIA'];
      const table = svc && svc[rl.table || 'OTWF'];
      const points = table && typeof table.get === 'function' ? table.get(mapId) : null;
      let pick = 0;
      if (points && typeof points.forEach === 'function') {
        points.forEach(function (point, id) {
          if (!pick && point && point[rl.unlocked || 'KFUG'] === true) pick = Number(id);
        });
      }
      return pick;
    } catch (_) { return 0; }
  }

  /**
   * 重进地图（主世界）：XIPH(当前地图) 是空操作，改用 LUSS(当前地图, 传送点)，
   * 这个会真正触发场景重载。回调 6 秒左右返回；拿不到传送点就返回 null 交给调用方兜底。
   *
   * restore=false 时重载完直接结束（刷怪脚本下一步会自己瞬移过去，不用先飞回原位）。
   */
  function reloadByTeleport(holder, cfg, mapId, restore, timeoutMs) {
    const rl = (mapping().map && mapping().map.reload) || {};
    const api = holder[rl.api || 'LUSS'];
    const pointId = pickTeleportPoint(mapId);
    if (typeof api !== 'function' || !pointId) return Promise.resolve(null);
    let saved = null;
    if (restore) {
      try { saved = teamLeaderSpot(); } catch (_) { saved = null; }
    }
    const limit = Math.max(2000, Number(timeoutMs) || 12000);
    const loadingKey = cfg.loading || 'MAOP';
    return new Promise(resolve => {
      let finished = false;
      let restoreFx = null;
      const finish = value => {
        if (finished) return;
        finished = true;
        if (restoreFx) { try { restoreFx(); } catch (_) { /* ignore */ } restoreFx = null; }
        resolve(value);
      };
      // 加载页压透明 + 过场 4 倍速：重载本身快不了，但看起来是「瞬间」回来的
      try { restoreFx = fastTransitionWhile(null); } catch (_) { restoreFx = null; }
      try {
        api.call(holder, mapId, pointId, () => finish(true));
      } catch (_) {
        finish('noload');
        return;
      }
      const t0 = now();
      let sawLoading = false;
      const check = () => {
        if (finished) return;
        let loading = false;
        try {
          const st = holder[cfg.state];
          loading = !!(st && st[loadingKey]);
        } catch (_) { loading = false; }
        if (loading) sawLoading = true;
        // 加载标记起来又落下 = 场景已经重载完，不用等那个 6 秒回调
        if (sawLoading && !loading && now() - t0 > 800) { finish(true); return; }
        if (now() - t0 > limit) { finish(sawLoading === true); return; }
        setTimeout(check, 60);
      };
      setTimeout(check, 60);
    }).then(ok => {
      // 重载后落在传送点，把队伍分段瞬移回原来刷怪的位置
      if (ok !== true || !restore || !saved) return ok;
      return new Promise(resolve => {
        const t0 = now();
        const hop = () => {
          let here = null;
          try { here = teamLeaderSpot(); } catch (_) { here = null; }
          if (!here) {
            if (now() - t0 > 6000) { resolve(true); return; }
            setTimeout(hop, 300);
            return;
          }
          const dx = saved.x - here.x;
          const dy = saved.y - here.y;
          const dist = Math.hypot(dx, dy);
          if (dist < 380 || now() - t0 > 12000) { resolve(true); return; }
          const step = Math.min(dist, 2600);
          try {
            teleportNoFx(here.x + dx / dist * step, here.y + dy / dist * step);
          } catch (_) { /* ignore */ }
          setTimeout(hop, 260);
        };
        setTimeout(hop, 900);
      });
    });
  }

  function fastEnterMap(holder, cfg, mapId, timeoutMs) {
    const name = (cfg && cfg.enter) || 'XIPH';
    if (!holder || typeof holder[name] !== 'function') {
      throw Error('游戏里没有地图重进接口，需要更新映射');
    }
    const mapCfg = mapConfig();
    const before = holder[mapCfg.core];
    const loadingKey = (cfg && cfg.loading) || 'MAOP';
    let raw = null;
    try { raw = holder[name](mapId); } catch (cause) { throw cause; }
    // 重进期间把加载页压透明（黑屏）+ 过场动画 4 倍速，玩家看不到加载页。
    // 节点保持 active、动画照常播完，真在加载的地图资源没法跳过。
    // 注意：绝对不能像 11-19 那样把过场节点 active=false —— 会掐掉完成回调、之后再也切不了图。
    try { fastTransitionWhile(raw); } catch (_) { /* 隐藏/加速失败不影响进图 */ }
    // 旧版说明：XIPH 返回 Promise，成功 resolve true，并且 VKXX.ZRRU 会换成新对象。
    // 两个信号谁先到都算成功；Promise 明确返回 false 才算失败，且等它结束再决定，避免重复调用。
    let promiseResult = null;
    let settled = false;
    try {
      if (raw && typeof raw.then === 'function') {
        raw.then(v => { promiseResult = v === true; settled = true; },
                 () => { promiseResult = false; settled = true; });
      }
    } catch (_) { /* ignore */ }
    const limit = Math.max(3000, Number(timeoutMs) || 12000);
    return new Promise(resolve => {
      const t0 = now();
      let done = false;
      let sawLoading = false;
      const finish = value => {
        if (done) return;
        done = true;
        resolve(value);
      };
      const check = () => {
        if (done) return;
        let world = null;
        let loading = false;
        try { world = holder[mapCfg.core]; } catch (_) { world = null; }
        try {
          const st = holder[cfg.state];
          loading = !!(st && st[loadingKey]);
        } catch (_) { loading = false; }
        if (loading) sawLoading = true;
        if (world && world !== before) { finish(true); return; }
        // 加载标记起来又落下：场景已经重载完，不用再等世界对象（个别地图 ZRRU 不换）
        if (sawLoading && !loading && now() - t0 > 800) { finish(true); return; }
        if (settled) {
          if (promiseResult === true) {
            // 游戏说成功但世界对象还没换：再等到超时上限看 ZRRU
            if (now() - t0 > limit) finish(true);
            else setTimeout(check, 80);
            return;
          }
          finish(false);
          return;
        }
        if (now() - t0 > limit) { finish(false); return; }
        setTimeout(check, 80);
      };
      setTimeout(check, 80);
    });
  }

  /** 和游戏自己的「回城」一样：先调 MEMK（结束战斗状态），再传送到营地。 */
  function campTeleport(camp) {
    leaveBattle();
    reviveLog('MEMK + 瞬移营地');
    teleportNoFx(camp.x, camp.y);
    return true;
  }

  /** 隐藏传送时的「落地动画」：每个英雄脚下那个转圈特效（TransitionSprite）。 */
  function hideLanding() {
    try {
      const cc = window.cc;
      const scene = cc && cc.director && typeof cc.director.getScene === 'function'
        ? cc.director.getScene() : null;
      if (!scene) return;
      const stack = [scene];
      let guard = 0;
      while (stack.length && guard < 4000) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        if (n.active && String(n.name || '').indexOf('TransitionSprite') >= 0) n.active = false;
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* 没有就算了 */ }
  }

  /** 传送落地时游戏把英雄淡出/藏起来，把它们的颜色和显示拉回来。 */
  function forceHeroVisible() {
    try {
      const cc = window.cc;
      const scene = cc && cc.director && typeof cc.director.getScene === 'function'
        ? cc.director.getScene() : null;
      if (!scene) return;
      const stack = [scene];
      let guard = 0;
      while (stack.length && guard < 4000) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        if (/^HeroUnit/.test(String(n.name || ''))) {
          if (!n.active) n.active = true;
          try {
            const sp = n.getComponent ? n.getComponent(cc.Sprite) : null;
            if (sp && sp.color && sp.color.a !== 255) sp.color = cc.color(255, 255, 255, 255);
          } catch (_) { /* ignore */ }
          try {
            const op = n.getComponent ? n.getComponent(cc.UIOpacity) : null;
            if (op && op.opacity !== 255) op.opacity = 255;
          } catch (_) { /* ignore */ }
        }
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* ignore */ }
  }

  /** 传送的落地特效是延迟 0.5~1 秒才冒出来的，要持续按住 3 秒。 */
  function suppressLanding(ms) {
    const until = now() + (ms || 3000);
    const tick = () => {
      try { hideLanding(); } catch (_) { /* ignore */ }
      try { forceHeroVisible(); } catch (_) { /* ignore */ }
      try {
        const world = window[mapConfig().holder];
        if (world) {
          if (world.UMID) world.UMID.MAOP = false;
          const st = world[mapConfig().state];
          if (st) st.MAOP = false;
        }
      } catch (_) { /* ignore */ }
      if (now() < until) setTimeout(tick, 60);
    };
    tick();
  }

  /** 关掉传送的加载遮罩：不关的话游戏会忽略下一跳，要干等 5 秒。 */
  function dropLoading() {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    if (!world) return;
    try {
      const um = world.UMID;
      if (um) {
        um.MAOP = false;
        if (typeof um.ANIO === 'function') um.ANIO();
      }
    } catch (_) { /* 没有就算了 */ }
    try { if (world[mapCfg.state]) world[mapCfg.state].MAOP = false; } catch (_) {}
    hideLanding();
  }

  /** 当前地图里活着的怪：按到队长的距离排序。 */
  function blinkTargets() {
    const mapCfg = mapConfig();
    const ctx = mapContext();
    const core = ctx.core;
    const world = ctx.holder;
    const mgr = core[mapCfg.manager]();
    const team = core[mapCfg.team](world[mapCfg.player]);
    const ids = mgr[mapCfg.members](team) || [];
    const leader = ids.length ? core[mapCfg.read](ids[0]) : null;
    const lx = leader ? leader.ADUX : 0;
    const ly = leader ? leader.WUZI : 0;
    const out = [];
    ctx.units[ctx.cfg.each](function (_index, unit) {
      if (!unit) return false;
      const u = ctx.cfg.unit;
      if (u.monster && typeof unit[u.monster] === 'function' && unit[u.monster]() !== true) return false;
      if (u.dead && typeof unit[u.dead] === 'function' && unit[u.dead]()) return false;
      const point = unit[u.point] || {};
      out.push({
        x: unit.ADUX,
        y: unit.WUZI,
        name: String(point.name || ''),
        cfg: unit[u.id],
        d: Math.hypot(unit.ADUX - lx, unit.WUZI - ly),
      });
      return false;
    });
    out.sort((a, b) => a.d - b.d);
    return out;
  }

  /** 当前地图里活着的怪（名字/坐标/距离），按距离从近到远。 */
  let statsHelperCache = null;

  /** 找游戏的属性格式化工具：导出对象里带 GKNU（格式化数值）和 DAIC（属性名）的那个。 */
  function statsHelper() {
    if (statsHelperCache) return statsHelperCache;
    try {
      const system = window.System;
      if (!system || typeof system.entries !== 'function') return null;
      for (const pair of system.entries()) {
        const exports = pair && pair[1];
        if (!exports) continue;
        let keys = [];
        try { keys = Object.getOwnPropertyNames(exports); } catch (_) { continue; }
        for (const key of keys) {
          let value;
          try { value = exports[key]; } catch (_) { continue; }
          if (value && typeof value.GKNU === 'function' && typeof value.DAIC === 'function') {
            statsHelperCache = value;
            return value;
          }
        }
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  /** 读一只怪的属性（攻击/攻速/移速/命中/暴击…）：值来自游戏属性组件，文案用游戏自己的格式化函数。 */
  function monsterStatsOf(unit, mapCfg) {
    try {
      const cfg = mapCfg && mapCfg.monsterStats;
      const u = mapCfg && mapCfg.unit;
      if (!cfg || !u || !u.attribute) return [];
      const attr = unit[u.attribute];
      if (!attr) return [];
      const helper = statsHelper();
      const out = [];
      for (const key of Object.keys(cfg)) {
        const item = cfg[key] || {};
        const method = item.method || item;
        if (typeof attr[method] !== 'function') continue;
        let value;
        try { value = attr[method](); } catch (_) { continue; }
        if (typeof value !== 'number' || !Number.isFinite(value)) continue;
        let label = String(item.label || key);
        let text = String(value);
        const attrId = Number(item.attr);
        if (helper && attrId) {
          try {
            const found = helper.DAIC(attrId);
            if (found) label = String(found);
          } catch (_) { /* ignore */ }
          try {
            const shown = helper.GKNU(attrId, value);
            if (shown !== undefined && shown !== null && String(shown) !== '') text = String(shown);
          } catch (_) { /* ignore */ }
        }
        out.push({ key: key, label: label, value: value, text: text });
      }
      return out;
    } catch (_) {
      return [];
    }
  }

  function monsterList() {
    try {
      const mapCfg = mapConfig();
      const ctx = mapContext();
      const core = ctx.core;
      const world = ctx.holder;
      const mgr = core[mapCfg.manager]();
      const team = core[mapCfg.team](world[mapCfg.player]);
      const ids = mgr[mapCfg.members](team) || [];
      const leader = ids.length ? core[mapCfg.read](ids[0]) : null;
      const lx = leader ? leader.ADUX : 0;
      const ly = leader ? leader.WUZI : 0;
      const matchers = bossMatchers(mapCfg);
      const bossOf = (unit, maxHp) => {
        const u = ctx.cfg.unit;
        const tag = typeof unit[u.tag] === 'string' ? unit[u.tag] : '';
        const point = unit[u.point] || {};
        const text = (tag + ' ' + String(point.name || '') + ' ' + String(point.pointID || '')).toLowerCase();
        return unitIsBoss(unit, u, matchers, text, unit[u.template], maxHp);
      };
      const out = [];
      ctx.units[ctx.cfg.each](function (_index, unit) {
        if (!unit) return false;
        const u = ctx.cfg.unit;
        if (typeof unit[u.monster] === 'function' && unit[u.monster]() !== true) return false;
        if (typeof unit[u.dead] === 'function' && unit[u.dead]()) return false;
        const point = unit[u.point] || {};
        let hp = null, maxHp = null;
        try { if (typeof unit.VTGJ === 'function') hp = unit.VTGJ(); } catch (_) { hp = null; }
        try { if (typeof unit.NXDX === 'function') maxHp = unit.NXDX(); } catch (_) { maxHp = null; }
        const stats = monsterStatsOf(unit, mapCfg);
        out.push({
          x: Math.round(unit.ADUX),
          y: Math.round(unit.WUZI),
          name: String(point.name || ''),
          cfg: unit[u.id],
          boss: bossOf(unit, maxHp),
          d: Math.round(Math.hypot(unit.ADUX - lx, unit.WUZI - ly)),
          hp: Number.isFinite(hp) ? Math.round(hp) : null,
          maxHp: Number.isFinite(maxHp) ? Math.round(maxHp) : null,
          stats: stats,
        });
        return false;
      });
      // BOSS 排前面，同类按距离
      out.sort((a, b) => (b.boss - a.boss) || (a.d - b.d));
      return out;
    } catch (_) {
      return [];
    }
  }

  /**
   * 刷怪探测：只找指定名字的怪，返回最小字段（不排序、不算属性）。
   * 给「清怪」这种每 80ms 轮询一次的指令用，比 monsters() 轻很多。
   */
  function monsterProbe(name) {
    const empty = { found: false, error: false, name: '', x: 0, y: 0, hp: null, px: null, py: null };
    try {
      const mapCfg = mapConfig();
      const ctx = mapContext();
      const u = ctx.cfg.unit;
      const want = String(name || '');
      if (!want) return empty;
      let exact = null, partial = null;
      ctx.units[ctx.cfg.each](function (_index, unit) {
        if (!unit) return false;
        if (typeof unit[u.monster] === 'function' && unit[u.monster]() !== true) return false;
        const point = unit[u.point] || {};
        const label = String(point.name || '');
        if (!label) return false;
        const hit = label === want;
        if (!hit && label.indexOf(want) < 0) return false;
        let hp = null;
        try { if (typeof unit.VTGJ === 'function') hp = unit.VTGJ(); } catch (_) { hp = null; }
        const row = {
          name: label,
          x: Math.round(Number(unit[u.x]) || 0),
          y: Math.round(Number(unit[u.y]) || 0),
          hp: Number.isFinite(hp) ? Math.round(hp) : null,
        };
        if (hit) { exact = row; return true; }
        if (!partial) partial = row;
        return false;
      });
      const row = exact || partial;
      let p = null;
      try { p = teamLeaderSpot(); } catch (_) { p = null; }
      return {
        found: !!row,
        error: false,
        name: row ? row.name : '',
        x: row ? row.x : 0,
        y: row ? row.y : 0,
        hp: row ? row.hp : null,
        px: p ? Math.round(p.x) : null,
        py: p ? Math.round(p.y) : null,
      };
    } catch (_) {
      return {
        found: false, error: true, name: '', x: 0, y: 0,
        hp: null, px: null, py: null,
      };
    }
  }

  /**
   * 数一下当前地图活着的怪（不算属性、不排序），重进地图后等怪用。
   */
  function monsterCount() {
    try {
      const mapCfg = mapConfig();
      const ctx = mapContext();
      const u = ctx.cfg.unit;
      let n = 0;
      ctx.units[ctx.cfg.each](function (_index, unit) {
        if (!unit) return false;
        if (typeof unit[u.monster] === 'function' && unit[u.monster]() !== true) return false;
        if (typeof unit[u.dead] === 'function' && unit[u.dead]()) return false;
        n += 1;
        return false;
      });
      return n;
    } catch (_) {
      return -1;
    }
  }

  /* ---- 日常任务（任务面板 UI） ---- */

  /** 在场景里按名字找节点（浅层守卫，够用）。 */
  function findNodeByName(name) {
    try {
      const scene = window.cc && window.cc.director && window.cc.director.getScene();
      if (!scene) return null;
      let hit = null;
      const stack = [scene];
      let guard = 0;
      while (stack.length && guard < 8000) {
        guard += 1;
        const n = stack.pop();
        if (!n) continue;
        if (String(n.name || '') === name) return n;
        const kids = n.children || [];
        for (let i = 0; i < kids.length; i += 1) stack.push(kids[i]);
      }
    } catch (_) { /* ignore */ }
    return null;
  }

  function restoreCombatData() {
    let rows = 0;
    let units = 0;
    try {
      // 1) 怪物配置视野恢复成 350
      const mgr = muteConfigManager();
      if (mgr && typeof mgr.JGCA === 'function') {
        const list = mgr.JGCA('MonsterAttribute') || [];
        for (const row of list) {
          if (row && row.PKMY === 0) { row.PKMY = 350; rows += 1; }
        }
      }
    } catch (_) { /* ignore */ }
    try {
      // 2) 场上活怪视野恢复成 350
      const core = window.GCOA && window.GCOA.VZZY;
      if (core) {
        const unitsList = core.LSLA().ICUU();
        unitsList.VSJG(function (_i, unit) {
          const pos = unit.JUZL;
          if (!pos || Number(pos.SNAW) !== 3) return false;
          const attr = unit.YGSG;
          if (attr && attr.QOGE === 0) { attr.QOGE = 350; units += 1; }
          return false;
        });
      }
    } catch (_) { /* ignore */ }
    try { restoreAllMonsters(); } catch (_) { /* ignore */ }
    try {
      for (const name of ['vision', 'damage', 'cooldown']) {
        if (state.combat[name].enabled) stopCombat(name);
        state.combat[name].enabled = false;
        state.combat[name].reason = '已关闭';
      }
    } catch (_) { /* ignore */ }
    return { ok: true, rows: rows, units: units };
  }

  // ---------------- 无怪开图：临时清空世界刷怪表 ----------------
  const muteAuto = { removed: null, last: '', error: '' };

  function muteConfigManager() {
    for (const pair of window.System.entries()) {
      const ex = pair && pair[1];
      if (!ex || typeof ex !== 'object') continue;
      let value = null;
      try { value = ex.DYCU && ex.DYCU.NFCJ; } catch (_) { value = null; }
      if (value && typeof value.JGCA === 'function') return value;
    }
    return null;
  }

  function muteAllMonsters() {
    try {
      const mgr = muteConfigManager();
      if (!mgr) return { ok: false, error: '配置模块还没加载' };
      const rows = mgr.JGCA('WorldMonsterUnit');
      if (!Array.isArray(rows)) return { ok: false, error: '刷怪表读取失败' };
      if (muteAuto.removed && muteAuto.removed.length) {
        return { ok: true, message: '刷怪已经是清空状态（' + muteAuto.removed.length + ' 条）' };
      }
      muteAuto.removed = rows.splice(0, rows.length);
      muteAuto.last = '已清空刷怪表，共 ' + muteAuto.removed.length + ' 条';
      return { ok: true, message: muteAuto.last };
    } catch (cause) {
      muteAuto.error = msgOf(cause);
      return { ok: false, error: muteAuto.error };
    }
  }

  function restoreAllMonsters() {
    try {
      const mgr = muteConfigManager();
      if (!mgr) return { ok: false, error: '配置模块还没加载' };
      const rows = mgr.JGCA('WorldMonsterUnit');
      if (!Array.isArray(rows)) return { ok: false, error: '刷怪表读取失败' };
      const removed = muteAuto.removed || [];
      if (!removed.length) return { ok: true, message: '没有需要恢复的刷怪' };
      rows.push.apply(rows, removed);
      muteAuto.removed = null;
      muteAuto.last = '已恢复刷怪表';
      return { ok: true, message: muteAuto.last };
    } catch (cause) {
      muteAuto.error = msgOf(cause);
      return { ok: false, error: muteAuto.error };
    }
  }

  function muteState() {
    let count = 0;
    try {
      const mgr = muteConfigManager();
      const rows = mgr ? mgr.JGCA('WorldMonsterUnit') : null;
      count = Array.isArray(rows) ? rows.length : 0;
    } catch (_) { count = 0; }
    return {
      muted: !!(muteAuto.removed && muteAuto.removed.length),
      removedCount: muteAuto.removed ? muteAuto.removed.length : 0,
      currentRows: count,
      last: muteAuto.last,
      error: muteAuto.error,
    };
  }

  // ---------------- 超值基金（按参考脚本接口） ----------------
  const FUND_TYPES = [4002, 4004, 4005, 4006, 4007, 4008, 3932, 3935, 4015, 4016, 4018, 4135];
  const fundAuto = { last: '', error: '', claimed: 0, log: [] };




  // ---------------- 黑市（只买免费） ----------------






  /** 黑市没有服务接口时的兜底：只在界面上点「免费」商品，钻石标价一律跳过。 */


  // ---------------- 杀戮尖塔扫荡 ----------------















  // ---------------- 荣耀竞技场 ----------------






  /** 读取游戏顶部飘字（服务器报错会出现在这里，比如「操作频率过快」）。 */







  /** 荣耀竞技场结算页组件：带原生 QTEF/KNIJ 的返回/关闭方法。 */

  /** MapTransitionView 是游戏切图/战斗过场；过场中发挑战会被服务器判“操作频率过快”。 */


  /** 竞技场主界面的控制组件（带 FDBS + YTQU）。名字被混淆过，按结构找。 */



  /** 用游戏自带的「自动挑战」：先选目标，再交给游戏控制每场节奏。 */




  /** 任务面板整表：读取日常/周常/成就/公会四条线的任务与状态。 */

  /** 日常任务按类型调度：先领已完成，再处理无需战斗的类型（62 广告）。 */



  /** 立刻重进当前地图（刷怪用），成功返回 true。 */
  function reloadMapNow(opts) {
    try {
      const mapCfg = mapConfig();
      const holder = window[mapCfg.holder];
      const st = holder && mapCfg.state ? holder[mapCfg.state] : null;
      const mapId = st && mapCfg.mapId ? st[mapCfg.mapId] : null;
      if (!mapId) return Promise.resolve(false);
      // XIPH 重建当前地图实例（ZRRU 换新对象即成功）。
      // 注意：LUSS 只是「传送到已解锁传送点」，不会重刷怪，别拿它当刷新用。
      try { window.__zzReloadPath = 'xiph'; } catch (_) { /* ignore */ }
      return fastEnterMap(holder, mapCfg, mapId, opts && opts.timeoutMs);
    } catch (_) {
      return Promise.resolve(false);
    }
  }

  /**
   * 取坐标：装一个一次性点击监听，把点到的屏幕位置换算成世界坐标。
   * 结果写进 window.__zzPick = {x, y, screen:[sx,sy]}。
   */
  function pickCoord() {
    try {
      if (window.__zzPickOff) { try { window.__zzPickOff(); } catch (_) {} }
      window.__zzPick = null;
      window.__zzPickArmedAt = Date.now();
      const canvas = window.cc && window.cc.game && window.cc.game.canvas;
      if (!canvas) return { ok: false, error: '找不到画布' };
      const handler = function (ev) {
        try {
          // 游戏地图用的是 GameMapCamera/Camera（透视相机），screenToWorld 在这版不可靠，
          // 但 worldToScreen 是准的 → 用「世界→屏幕」反推仿射变换，再求逆。
          const scene = window.cc.director.getScene();
          let cam = null;
          try {
            const camNode = window.cc.find('Root/GameScene/GameMapCamera/Camera', scene);
            if (camNode) cam = camNode.getComponent(window.cc.Camera);
          } catch (_) { cam = null; }
          if (!cam) {
            (function walk(n, d) {
              if (!n || cam || d > 10) return;
              const c = n.getComponent && n.getComponent(window.cc.Camera);
              if (c && c.projection === 1) cam = c;
              (n.children || []).forEach(k => walk(k, d + 1));
            })(scene, 0);
          }
          let baseX = 0, baseY = 0;
          try {
            const mv = window.cc.find('Root/GameScene/GameMapCanvas/MapView', scene);
            if (mv) {
              const bp = mv.getWorldPosition();
              baseX = bp.x; baseY = bp.y;
            }
          } catch (_) { baseX = 0; baseY = 0; }

          const rect = canvas.getBoundingClientRect();
          const vp = window.cc.view.getVisibleSizeInPixel();
          const sx = (ev.clientX - rect.left) * vp.width / rect.width;
          const sy = vp.height - (ev.clientY - rect.top) * vp.height / rect.height;
          let wx = null, wy = null;
          if (cam) {
            try {
              const cp = cam.node.getWorldPosition();
              // 相机中心（游戏世界坐标，已经是 ADUX/WUZI 那套）
              const cx = cp.x - baseX, cy = cp.y - baseY;
              const toScreen = (gx, gy) => {
                const s = cam.worldToScreen(new window.cc.Vec3(gx + baseX, gy + baseY, 0));
                return [s.x, s.y];
              };
              const p0 = toScreen(cx, cy);
              const p1 = toScreen(cx + 1000, cy);
              const p2 = toScreen(cx, cy + 1000);
              // 屏幕 = M * 世界（每 1000 单位的屏幕增量）
              const m00 = (p1[0] - p0[0]) / 1000, m01 = (p2[0] - p0[0]) / 1000;
              const m10 = (p1[1] - p0[1]) / 1000, m11 = (p2[1] - p0[1]) / 1000;
              const det = m00 * m11 - m01 * m10;
              if (Math.abs(det) > 1e-9) {
                const dx = sx - p0[0], dy = sy - p0[1];
                wx = Math.round(cx + (m11 * dx - m01 * dy) / det);
                wy = Math.round(cy + (-m10 * dx + m00 * dy) / det);
              }
            } catch (_) { wx = null; wy = null; }
          }
          if (wx === null || wy === null) {
            // 兜底：老的 screenToWorld
            try {
              if (cam && typeof cam.screenToWorld === 'function') {
                const w = cam.screenToWorld(new window.cc.Vec3(sx, sy, 0));
                if (w) { wx = Math.round(w.x - baseX); wy = Math.round(w.y - baseY); }
              }
            } catch (_) { /* ignore */ }
          }
          window.__zzPick = { x: wx, y: wy, at: Date.now(), screen: [Math.round(sx), Math.round(sy)],
            client: [Math.round(ev.clientX), Math.round(ev.clientY)] };
        } catch (e) {
          window.__zzPick = { error: String((e && e.message) || e) };
        }
        try { window.__zzPickOff(); } catch (_) {}
      };
      canvas.addEventListener('pointerdown', handler, { once: true });
      window.__zzPickOff = function () { canvas.removeEventListener('pointerdown', handler); window.__zzPickOff = null; };
      return { ok: true };
    } catch (cause) {
      return { ok: false, error: msgOf(cause) };
    }
  }

  /**
   * 鼠标瞬移：点地图任意位置，换算成地图坐标后直接调用游戏闪现。
   * 换算方式与 pickCoord 一致：用 GameMapCamera 的 worldToScreen 反推仿射矩阵。
   */
  function clickTeleport(on) {
    try {
      if (window.__zzClickTpOff) { try { window.__zzClickTpOff(); } catch (_) {} }
      if (window.__zzPickOff) { try { window.__zzPickOff(); } catch (_) {} }
      window.__zzClickTp = { on: !!on, last: null, error: '', count: 0 };
      if (!on) return { ok: true, on: false };
      const canvas = window.cc && window.cc.game && window.cc.game.canvas;
      if (!canvas) return { ok: false, error: '找不到画布' };
      const handler = function (ev) {
        try {
          if (!window.__zzClickTp || !window.__zzClickTp.on) return;
          const scene = window.cc.director.getScene();
          let cam = null;
          try {
            const camNode = window.cc.find('Root/GameScene/GameMapCamera/Camera', scene);
            if (camNode) cam = camNode.getComponent(window.cc.Camera);
          } catch (_) { cam = null; }
          if (!cam) {
            (function walk(n, d) {
              if (!n || cam || d > 10) return;
              const c = n.getComponent && n.getComponent(window.cc.Camera);
              if (c && c.projection === 1) cam = c;
              (n.children || []).forEach(k => walk(k, d + 1));
            })(scene, 0);
          }
          let baseX = 0, baseY = 0;
          try {
            const mv = window.cc.find('Root/GameScene/GameMapCanvas/MapView', scene);
            if (mv) {
              const bp = mv.getWorldPosition();
              baseX = bp.x; baseY = bp.y;
            }
          } catch (_) { baseX = 0; baseY = 0; }
          const rect = canvas.getBoundingClientRect();
          if (!rect.width || !rect.height) return;
          const cy = ev.clientY - rect.top;
          const cx = ev.clientX - rect.left;
          // 避开顶部 HUD 和底部摇杆/按钮区
          if (cy < rect.height * 0.12 || cy > rect.height * 0.84) return;
          const vp = window.cc.view.getVisibleSizeInPixel();
          const sx = cx * vp.width / rect.width;
          const sy = vp.height - cy * vp.height / rect.height;
          let wx = null, wy = null;
          if (cam) {
            try {
              const cp = cam.node.getWorldPosition();
              const gx0 = cp.x - baseX, gy0 = cp.y - baseY;
              const toScreen = (gx, gy) => {
                const sc = cam.worldToScreen(new window.cc.Vec3(gx + baseX, gy + baseY, 0));
                return [sc.x, sc.y];
              };
              const p0 = toScreen(gx0, gy0);
              const p1 = toScreen(gx0 + 1000, gy0);
              const p2 = toScreen(gx0, gy0 + 1000);
              const m00 = (p1[0] - p0[0]) / 1000, m01 = (p2[0] - p0[0]) / 1000;
              const m10 = (p1[1] - p0[1]) / 1000, m11 = (p2[1] - p0[1]) / 1000;
              const det = m00 * m11 - m01 * m10;
              if (Math.abs(det) > 1e-9) {
                const dx = sx - p0[0], dy = sy - p0[1];
                wx = Math.round(gx0 + (m11 * dx - m01 * dy) / det);
                wy = Math.round(gy0 + (-m10 * dx + m00 * dy) / det);
              }
            } catch (_) { wx = null; wy = null; }
          }
          if (wx === null || wy === null) {
            try {
              if (cam && typeof cam.screenToWorld === 'function') {
                const w = cam.screenToWorld(new window.cc.Vec3(sx, sy, 0));
                if (w) { wx = Math.round(w.x - baseX); wy = Math.round(w.y - baseY); }
              }
            } catch (_) { /* ignore */ }
          }
          if (wx === null || wy === null) {
            window.__zzClickTp.error = '坐标换算失败';
            return;
          }
          window.__zzClickTp.last = { x: wx, y: wy, client: [Math.round(ev.clientX), Math.round(ev.clientY)] };
          window.__zzClickTp.count += 1;
          try {
            const p = blinkToCoords(wx, wy, 'instant');
            if (p && typeof p.catch === 'function') {
              p.catch(function (e) { window.__zzClickTp.error = msgOf(e); });
            }
          } catch (e) {
            window.__zzClickTp.error = msgOf(e);
          }
        } catch (e) {
          try { window.__zzClickTp.error = String((e && e.message) || e); } catch (_) {}
        }
      };
      canvas.addEventListener('pointerdown', handler, true);
      window.__zzClickTpOff = function () {
        try { canvas.removeEventListener('pointerdown', handler, true); } catch (_) {}
        window.__zzClickTpOff = null;
        if (window.__zzClickTp) window.__zzClickTp.on = false;
      };
      return { ok: true, on: true };
    } catch (cause) {
      return { ok: false, error: msgOf(cause) };
    }
  }

  /** 公会迷宫：配置（按当前游戏版本的字段名）。 */



  /** 从战斗内核里遍历当前单位，找配置编号等于首领编号的怪物。 */

  /** 读取首领血量/抗性/命中，并尽量补上全部属性名称和单位。 */

  /** 读取公会迷宫主界面的难度/层数（不需要进首领战斗）。 */

  /**
   * 查询公会迷宫当前首领（只读）。必须在首领战斗里执行；
   * 不在战斗时返回上次查到的快照，方便对照。
   */

  /** 公会情报：配置（按当前游戏版本的字段名）。 */

  /** 依次读取候选字段，函数型 getter 会调用；空值继续下一个。 */

  /** 从据点回包里取驻守成员数组。 */

  /** 单条驻守成员：名字、战力、等级、区服。 */


  /** 点弹窗里的「传送并追踪」。 */
  function clickTeleportTrack() {
    try {
      const scene = window.cc.director.getScene();
      let hit = null;
      (function walk(n, d) {
        if (!n || hit || d > 25) return;
        (n._components || []).forEach(c => {
          let cls = '';
          try { cls = window.cc.js.getClassName(c) || ''; } catch (_) { cls = ''; }
          if (cls === 'cc.Label' && String(c.string || '').indexOf('传送并追踪') >= 0) hit = n;
        });
        (n.children || []).forEach(k => walk(k, d + 1));
      })(scene, 0);
      if (!hit) return { ok: false, error: '没有「传送并追踪」按钮' };
      let p = hit;
      for (let i = 0; i < 6 && p; i += 1) {
        let clicked = false;
        (p._components || []).forEach(c => {
          let cls = '';
          try { cls = window.cc.js.getClassName(c) || ''; } catch (_) { cls = ''; }
          if (cls === 'UXXM') {
            try { c._onTouchBegan({}); c._onTouchEnded({}); } catch (_) { /* ignore */ }
            p.emit('click');
            clicked = true;
          }
        });
        if (clicked) return { ok: true };
        p = p.parent;
      }
      return { ok: false, error: '没找到可点的按钮' };
    } catch (cause) {
      return { ok: false, error: msgOf(cause) };
    }
  }

  /** 调游戏自己的分享入口（任务「分享游戏1次」用）。 */

  /** 兼容旧调用：只领当前页签。 */

  /** 直接飞到/闪到指定坐标。mode = instant（瞬移）| fly（飞过去，播过场）。 */
  function blinkToCoords(x, y, mode) {
    const box = state.blink;
    if (box.busy) throw Error('上一次闪现还没结束');
    const fly = mode === 'fly';
    box.busy = true;
    const began = now();
    box.reason = (fly ? '正在飞过去…' : '正在闪现…');
    Promise.resolve()
      .then(async () => {
        if (fly) {
          await teleportTo(x, y);
          box.last = '已到达（' + ((now() - began) / 1000).toFixed(1) + ' 秒）';
        } else {
          teleportNoFx(x, y);
          let arrived = false;
          const deadline = now() + 4000;
          while (now() < deadline) {
            await new Promise(r => setTimeout(r, 60));
            let p = null;
            try { p = teamLeaderSpot(); } catch (_) { p = null; }
            if (p && Math.abs(p.x - x) < 260 && Math.abs(p.y - y) < 260) { arrived = true; break; }
          }
          box.last = arrived
            ? '已闪现到 (' + Math.round(x) + ',' + Math.round(y) + ')'
            : '闪现没到位（可以再点一次）';
        }
        box.reason = box.last;
      })
      .catch(cause => {
        box.reason = '移动失败：' + msgOf(cause);
      })
      .then(() => { box.busy = false; });
    return { ok: true, message: fly ? '正在飞过去' : '正在闪现' };
  }

  /** 闪现到最近的怪；filter 为空=最近，否则按名字包含 / 编号相等。 */
  function doBlink(filter) {
    const box = state.blink;
    if (box.busy) throw Error('上一次闪现还没结束');
    const targets = blinkTargets();
    if (!targets.length) throw Error('当前地图没找到活着的怪');
    const text = String(filter === undefined || filter === null ? '' : filter).trim();
    let pick = null;
    if (text) {
      pick = targets.find(t => t.name.indexOf(text) >= 0 || String(t.cfg) === text);
      if (!pick) throw Error('没找到名字/编号是「' + text + '」的活怪');
    } else {
      pick = targets[0];
    }
    box.busy = true;
    box.reason = '正在闪现到 ' + (pick.name || pick.cfg) + '…';
    const began = now();
    Promise.resolve()
      .then(async () => {
        // 不等游戏的传送加载动画：发请求 → 位置 0.1~0.3 秒就变，落地特效一直按住
        teleportNoFx(pick.x, pick.y);
        suppressLanding(1500);
        let arrived = false;
        const deadline = now() + 8000;
        while (now() < deadline) {
          await new Promise(r => setTimeout(r, 80));
          hideLanding();
          dropLoading();
          let p = null;
          try { p = teamLeaderSpot(); } catch (_) { p = null; }
          if (p && Math.abs(p.x - pick.x) < 260 && Math.abs(p.y - pick.y) < 260) { arrived = true; break; }
          if (now() - began > 700 && !arrived && !box.__retried) {
            box.__retried = true;
            try { teleportFire(pick.x, pick.y); } catch (_) { /* ignore */ }
          }
        }
        box.__retried = false;
        hideLanding();
        const cost = ((now() - began) / 1000).toFixed(1);
        box.last = arrived
          ? '已闪现到 ' + (pick.name || pick.cfg) + '（' + cost + ' 秒）'
          : '闪现没到位（' + cost + ' 秒，可以再点一次）';
        box.reason = box.last;
      })
      .catch(cause => {
        box.reason = '闪现失败：' + msgOf(cause);
      })
      .then(() => { box.busy = false; });
    return { ok: true, message: '正在闪现到 ' + (pick.name || pick.cfg) };
  }

  function teamLeaderSpot() {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    const core = world[mapCfg.core];
    const mgr = core[mapCfg.manager]();
    const team = core[mapCfg.team](world[mapCfg.player]);
    const ids = mgr[mapCfg.members](team) || [];
    const unit = ids.length ? core[mapCfg.read](ids[0]) : null;
    if (!unit) return null;
    return { x: unit.ADUX, y: unit.WUZI };
  }


  /** 原地复活：调用游戏重生系统 LBUD，把所有倒地英雄拉起来（不移动、不花资源）。 */
  function localReviveAll(cfg) {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    const core = world[mapCfg.core];
    if (!core || typeof core.UDWZ !== 'function') throw Error('实体世界还没就绪');
    const noyr = core.UDWZ() && core.UDWZ().NOYR;
    if (!noyr || typeof noyr.LBUD !== 'function') throw Error('重生系统还没就绪');
    const opts = (cfg && cfg.opts) || { CTXT: true };
    return noyr.LBUD(world[mapCfg.player], null, opts) || 0;
  }

  /** 数一下当前队伍里倒地的英雄。 */
  function deadHeroCount() {
    const mapCfg = mapConfig();
    const world = window[mapCfg.holder];
    const core = world[mapCfg.core];
    const mgr = core[mapCfg.manager]();
    const team = core[mapCfg.team](world[mapCfg.player]);
    const ids = mgr[mapCfg.members](team) || [];
    let dead = 0;
    for (const id of ids) {
      const unit = core[mapCfg.read](id);
      if (unit && mapCfg.unit.dead && typeof unit[mapCfg.unit.dead] === 'function' && unit[mapCfg.unit.dead]()) {
        dead += 1;
      }
    }
    return dead;
  }

  let reviveLocalAt = 0;

  function tickRevive() {
    const box = state.revive;
    if (!box.enabled) return;
    if (!mapping()) return;

    // 客户端原地复活（LBUD）已被服务端哈希校验抓到，永久停用
    if (box.mode === 'local') {
      box.reason = '「原地复活」会被服务端判为数据不一致，已停用；请用「传送回营地复活」';
      return;
    }
    // 上一轮复活成功但没传回原位：继续补传，别把人留在营地
    if (box.returnTo && now() < box.returnTo.until) {
      let p = null;
      try { p = teamLeaderSpot(); } catch (_) { p = null; }
      if (p && Math.abs(p.x - box.returnTo.x) < 320 && Math.abs(p.y - box.returnTo.y) < 320) {
        box.returnTo = null;
        box.reason = '已回到刚才的位置';
      } else if (!box.busy) {
        if (now() >= (box.returnNextAt || 0)) {
          box.returnNextAt = now() + 1500;
          try {
            teleportFire(box.returnTo.x, box.returnTo.y);
            box.reason = '正在传回刚才的位置…';
          } catch (_) { /* ignore */ }
        }
        return;
      }
    } else if (box.returnTo) {
      box.returnTo = null;
    }

    const nowMs = now();
    if (box.busy) {
      // 复活流程进行中：全灭面板的「放弃」会弹确认小窗，这里持续把确认按钮坐标交出去
      if (nowMs >= (box.confirmScanAt || 0)) {
        box.confirmScanAt = nowMs + 500;
        try { box.confirmAt = findConfirmPoint(); } catch (_) { box.confirmAt = null; }
      }
      return;
    }
    box.confirmAt = null;
    box.confirmScanAt = 0;
    if (nowMs < box.nextTryAt) return;
    // 专用定时器按用户设置的间隔驱动；这里再节流一次，主循环 tick 重复调用时不会狂扫场景
    const scanGap = Math.max(30, Math.min(1000, Number(box.scanMs) || REVIVE_TICK_MS));
    if (nowMs < reviveScanAt) return;
    reviveScanAt = nowMs + Math.max(20, scanGap - 10);

    let cfg = null;
    let panel = null;
    let quickDead = 0;
    try {
      cfg = reviveConfig();
      // 先便宜地数一下自己队伍倒了几个人（只遍历队伍单位）
      try { quickDead = deadHeroCount(); } catch (_) { quickDead = 0; }
      // 自己队伍没人倒地时，不必每 100ms 遍历整个场景找全灭面板：
      // 有人倒地才查；另外每 800ms 兜底查一次（防止倒地单位暂时读不到）。
      const panelDue = nowMs >= (box.panelScanAt || 0);
      if (quickDead > 0 || panelDue) {
        if (panelDue) box.panelScanAt = nowMs + 800;
        try { panel = findDefeatPanel(cfg); } catch (_) { panel = null; }
      }
    } catch (cause) {
      box.reason = '复活未就绪：' + msgOf(cause);
      return;
    }
    box.deadCount = quickDead;

    if (!panel) {
      // 没有全灭面板时：传送/道具/广告这几种也按「有英雄倒地」触发
      const dead = (box.mode === 'instant' || box.mode === 'tp'
        || box.mode === 'item' || box.mode === 'ad') ? quickDead : 0;
      box.deadCount = dead;
      if (!dead) {
        if (box.phase === 'waiting') {
          reviveReset();
          box.reason = box.mode === 'instant'
            ? '监控中：英雄倒地就原地立即复活（20 绿币/次，怪不回血）'
            : box.mode === 'tp'
            ? '监控中：英雄倒地就传营地复活，约 0.3 秒回原位（全灭约 11 秒）'
            : '监控中：英雄倒地或全灭后 ' + (box.delayMs / 1000) + ' 秒自动复活';
        }
        return;
      }
    }

    // 全灭面板点「放弃」后会弹确认小窗：把「确认」按钮的坐标交给界面去点
    try {
      box.confirmAt = panel ? findConfirmPoint() : null;
    } catch (_) { box.confirmAt = null; }

    if (!box.pendingAt) {
      // 传送复活是服务端瞬发的，不需要等；立即复活留 0.5 秒把同一波倒地的合在一起
      box.pendingAt = nowMs + (box.mode === 'tp' ? 0 : box.mode === 'instant' ? 500 : box.delayMs);
      box.phase = 'waiting';
      const deadNow = box.deadCount || 0;
      box.reason = (panel ? '检测到全灭' : '检测到 ' + deadNow + ' 个英雄倒地')
        + '，' + (box.delayMs / 1000) + ' 秒后复活…';
      // tp 模式没有等待时间：不 return，同一轮直接开复活，少等一个主循环
      if (box.pendingAt > nowMs) return;
    }
    if (nowMs < box.pendingAt) return;

    // 立即复活：游戏自带的服务器复活，原地起来，怪不回血（消耗绿币）
    if (box.mode === 'instant') {
      if (box.busy) return;
      box.busy = true;
      box.pendingAt = 0;
      box.phase = 'instant';
      const price = Number((cfg.instant && cfg.instant.price) || 20);
      const currencyId = (cfg.instant && cfg.instant.currencyId) || 0;
      instantRevive(cfg)
        .then(res => {
          if (res.ok) {
            box.count += 1;
            let left = null;
            try { left = gameBag(cfg).AUJP.PKQL(currencyId); } catch (_) { left = null; }
            box.lastResult = '立即复活（原地，-' + price + ' 绿'
              + (left === null ? '' : '，剩 ' + left) + '）';
            box.reason = box.lastResult + ' · 今日 ' + box.count + ' 次';
            box.returnTo = null;
            box.nextTryAt = now() + reviveCooldownMs(500);

            // 防烧钱：刚复活又秒死，说明队伍打不过，连续 3 次就停 10 秒
            const gap = now() - (box.lastAt || 0);
            box.lastAt = now();
            box.rapid = gap < 5000 ? (box.rapid || 0) + 1 : 0;
            if (box.rapid >= 3) {
              box.rapid = 0;
              box.nextTryAt = now() + 10000;
              box.reason = '连续秒死，暂停 10 秒（不然绿币一直掉，换个图或升级再来）';
            }
          } else {
            box.reason = '立即复活失败：' + (res.error || ('错误码 ' + res.code))
              + '（绿币不够就换成「传送回营地复活」）';
            box.nextTryAt = now() + 3000;
          }
        })
        .catch(cause => {
          box.reason = '立即复活失败：' + msgOf(cause);
          box.nextTryAt = now() + 3000;
        })
        .then(() => { box.busy = false; box.phase = ''; });
      return;
    }

    // 传送回营地复活：传到营地（TCLA/CLAT）→ 等复活 → 传回原位
    if (box.mode === 'tp') {
      if (box.busy) return;
      box.busy = true;
      box.pendingAt = 0;
      box.phase = 'tp';
      const reviveCfg = mapping().revive || {};
      const began = now();

      // 全灭（失败面板已弹）时游戏不接受传送：位置不动、还会卡在加载。
      // 这种情况只能点面板的「放弃」回城复活（免费），回城后再自动回图。
      if (panel) {
        let spot = null;
        try { spot = teamLeaderSpot(); } catch (_) { spot = null; }
        const began2 = now();
        Promise.resolve()
          .then(() => reviveByCamp(cfg, panel))
          .then(async info => {
            if (spot) {
              box.reason = '已回城复活，等地图就绪…';
              await waitWorldReady(20000);
              box.reason = '已回城复活，正在传回原地…';
              for (let attempt = 0; attempt < 2; attempt += 1) {
                try { dropLoading(); } catch (_) { /* ignore */ }
                try { teleportFire(spot.x, spot.y); } catch (_) { break; }
                let arrived = false;
                const t = now();
                while (now() - t < 4000) {
                  await new Promise(r => setTimeout(r, 100));
                  let p = null;
                  try { p = teamLeaderSpot(); } catch (_) { p = null; }
                  if (p && Math.abs(p.x - spot.x) < 300 && Math.abs(p.y - spot.y) < 300) { arrived = true; break; }
                }
                if (arrived) break;
                await waitWorldReady(6000);
              }
              try { dropLoading(); } catch (_) { /* ignore */ }
              suppressLanding(3500);
            }
            box.count += 1;
            const cost = ((now() - began2) / 1000).toFixed(1);
            box.lastResult = '全灭回城复活完成（' + cost + ' 秒）';
            box.reason = box.lastResult + ' · 今日 ' + box.count + ' 次';
          })
          .catch(cause => {
            box.reason = '全灭回城失败：' + msgOf(cause);
          })
          .then(() => {
            box.busy = false;
            box.phase = '';
            box.nextTryAt = now() + 4000;
          });
        return;
      }

      let spot = null;
      Promise.resolve()
        .then(async () => {
          spot = teamLeaderSpot();
          if (!spot) throw Error('读不到队伍坐标');
          const core = window[mapConfig().holder][mapConfig().core];
          const camp = campSpot(core, reviveCfg.campTeleport);
          if (!camp) throw Error('读不到营地坐标（TCLA/CLAT）');

          const near2 = (p, t) => !!p && !!t
            && Math.abs(p.x - t.x) < 320 && Math.abs(p.y - t.y) < 320;

          // 第一跳：传营地。
          // 注意：海底这类图「人已经在营地」时再传营地会被当成传送门，会飞到别处
          const atCamp = near2(teamLeaderSpot(), camp);
          let revived = false;

          // ① 最快：只调 MEMK（结束战斗）——游戏会原地把倒地的英雄拉起来，
          //    不传送、不碰怪，实测 0.1 秒。
          reviveLog('开始：dead=' + (() => { try { return deadHeroCount(); } catch (_) { return -1; } })());
          box.reason = '正在复活…';
          leaveBattle();
          const tMemk = now();
          while (now() - tMemk < memkWaitMs()) {
            await new Promise(r => setTimeout(r, 40));
            let left = 1;
            try { left = deadHeroCount(); } catch (_) { left = 1; }
            if (left === 0) { revived = true; break; }
          }
          if (revived) reviveLog('MEMK 原地复活');

          if (!revived && !atCamp) {
            // ① 极速模式：传营地 → 80ms → 立刻传回（服务端按顺序处理，位置瞬间回来）
            reviveLog('开始：dead=' + (() => { try { return deadHeroCount(); } catch (_) { return -1; } })());
            box.reason = '快速复活中…';
            campTeleport(camp);
            await new Promise(r => setTimeout(r, 80));
            try { teleportNoFx(spot.x, spot.y); } catch (_) { /* ignore */ }
            const tFast = now();
            while (now() - tFast < 420) {
              await new Promise(r => setTimeout(r, 40));
              let left = 1;
              try { left = deadHeroCount(); } catch (_) { left = 1; }
              if (left === 0) { revived = true; break; }
            }
            if (revived) reviveLog('极速复活成功');
          }

          if (!revived) {
            // ② 稳妥模式：等真的复活了再回来（最多 10 秒）
            box.reason = '正在传送到营地…';
            campTeleport(camp);
            const t1 = now();
            while (now() - t1 < 10000) {
              await new Promise(r => setTimeout(r, 50));
              let left = 1;
              try { left = deadHeroCount(); } catch (_) { left = 1; }
              if (left === 0) { revived = true; break; }
              hideLanding();
            }
            if (!revived) {
              reviveLog('等复活超时');
              dropLoading();
              throw Error('到营地后英雄没有复活（这张图的复活点可能和其它图不一样）');
            }
            reviveLog('已复活');
          }

          // 第二跳：回原地，最多重试 8 秒
          box.reason = '已复活，正在回原地…';
          let back = false;
          // MEMK 原地复活时队伍根本没离开，已经在原地就不要再发传送：
          // 服务端会把传送目标夹到最近的可行走点，多发一次反而会把角色挪动几十个单位。
          let here0 = null;
          try { here0 = teamLeaderSpot(); } catch (_) { here0 = null; }
          if (near2(here0, spot)) {
            back = true;
            box.returnTo = null;
          } else {
            box.returnTo = { x: spot.x, y: spot.y, until: now() + 20000 };
            const t2 = now();
            while (now() - t2 < 8000) {
              let here = null;
              try { here = teamLeaderSpot(); } catch (_) { here = null; }
              if (near2(here, spot)) { back = true; break; }
              try { teleportNoFx(spot.x, spot.y); } catch (_) { teleportFire(spot.x, spot.y); }
              const t3 = now();
              while (now() - t3 < 600) {
                await new Promise(r => setTimeout(r, 40));
                let p = null;
                try { p = teamLeaderSpot(); } catch (_) { p = null; }
                if (near2(p, spot)) { back = true; break; }
              }
              if (back) break;
              // 瞬移没动就退回带加载的传送
              try { teleportFire(spot.x, spot.y); } catch (_) { /* ignore */ }
              const t4 = now();
              while (now() - t4 < 1200) {
                await new Promise(r => setTimeout(r, 100));
                let p = null;
                try { p = teamLeaderSpot(); } catch (_) { p = null; }
                if (near2(p, spot)) { back = true; break; }
              }
              if (back) break;
              await new Promise(r => setTimeout(r, 200));
            }
            if (back) box.returnTo = null;
          }
          dropLoading();
          suppressLanding(3500);
          reviveLog(back ? '已回到原地' : '回原地失败，转补传');

          box.count += 1;
          const cost = ((now() - began) / 1000).toFixed(1);
          box.lastResult = back
            ? '快速复活完成（' + cost + ' 秒）'
            : '已复活，正在补传回原地（' + cost + ' 秒）';
          box.reason = box.lastResult + ' · 今日 ' + box.count + ' 次';
        })
        .catch(cause => {
          // 没复活成功也别把人扔在营地/奇怪的位置，先传回原来的地方
          try { if (spot) teleportFire(spot.x, spot.y); } catch (_) { /* ignore */ }
          box.reason = '传送复活失败：' + msgOf(cause);
        })
        .then(() => {
          box.busy = false;
          box.phase = '';
          box.nextTryAt = now() + reviveCooldownMs(0);
        });
      return;
    }

    // 免费回营地：和参考脚本一样，面板一出现就点「返回」，队伍回营地复活
    if (box.mode === 'free') {
      try {
        if (typeof panel[cfg.abandon] !== 'function') throw Error('全灭面板没有返回入口');
        panel[cfg.abandon]();
        box.count += 1;
        box.lastResult = '已回营地复活（免费）';
        box.reason = box.lastResult + ' · 今日 ' + box.count + ' 次';
      } catch (cause) {
        box.reason = '回营地失败：' + msgOf(cause);
      }
      box.pendingAt = 0;
      box.phase = '';
      box.nextTryAt = now() + reviveCooldownMs(0);
      state.map.deathSince = Object.create(null);
      return;
    }

    box.busy = true;
    box.phase = 'acting';
    box.reason = '正在复活…';

    Promise.resolve()
      .then(() => callNativeRevive(cfg, box.mode === 'ad'))
      .then(result => {
        // 道具不够时自动改试广告复活（不花道具）
        if (!result.ok && box.mode !== 'ad') {
          return callNativeRevive(cfg, true).then(ad => {
            if (ad.ok) ad.viaAd = true;
            return ad;
          });
        }
        return result;
      })
      .then(result => {
        if (result.ok) {
          box.count += 1;
          const how = (box.mode === 'ad' || result.viaAd) ? '看广告复活' : '道具复活';
          box.lastResult = how;
          box.reason = '已' + how + '成功（今日 ' + box.count + ' 次）';
          box.pendingAt = 0;
          box.phase = '';
          box.nextTryAt = now() + reviveCooldownMs(0);
          state.map.deathSince = Object.create(null);
        } else {
          box.reason = '复活没成功：' + (result.error || (box.mode === 'ad'
            ? '广告复活没成功（可能没有可用广告）'
            : '道具不足或当前不让复活，可以改成「广告复活」或「回营地复活」'));
          box.pendingAt = 0;
          box.phase = '';
          box.nextTryAt = now() + 5000;
        }
      })
      .catch(cause => {
        box.reason = '复活失败：' + msgOf(cause);
        box.pendingAt = 0;
        box.phase = '';
        box.nextTryAt = now() + 5000;
      })
      .then(() => { box.busy = false; });
  }

  function tick() {
    probe();
    // 红包领取由 RED_TICK_MS 的专用定时器跑；这里只负责跨天清零
    try { rollRedDay(); } catch (_) { /* ignore */ }

    // 地图同理：红包不可用时，打怪重进地图照样能跑。
    try { tickMap(); } catch (cause) {
      const text = msgOf(cause);
      // 重进地图的加载窗口里实体世界会短暂不可用，这不算失败，别把状态刷成报错
      if (!state.map.entering) {
        if (state.mob.enabled) state.mob.reason = text;
        if (state.boss.enabled) state.boss.reason = text;
      }
    }
    // 不依赖 mob/boss 开关，始终把 HUD 金币读出来；极速快乐用它算本轮收益
    try { trackGold(); } catch (_) { /* 不在地图/没映射时忽略 */ }
    // 战斗参数：只做「会话是否还有效」的守护，不改数值
    try { tickCombat(); } catch (_) { /* 守护失败不影响其它功能 */ }
    // 快速复活：独立跑，不依赖红包/地图刷新
    try { tickRevive(); } catch (cause) { state.revive.reason = '复活异常：' + msgOf(cause); }
    // 自动宝箱：点宝箱按钮 + 双倍/领取 + 关奖励页
    try { tickChest(); } catch (cause) { state.chest.reason = '宝箱异常：' + msgOf(cause); }
    // 解锁迷雾：地图换图后重新隐藏雾层
    try { tickFog(); } catch (_) { /* ignore */ }
    // 只让 BOSS 打我：换图后重新隐藏小怪、补写小怪配置
    try { tickMobOnly(); } catch (_) { /* ignore */ }
    // 实验远程攻击：换图/新英雄后重新放大半径
    try { tickLongRange(); } catch (_) { /* ignore */ }
    // 未登录时给手机登录页补上「微信扫码登录」入口
    try { ensureWechatLogin(); } catch (_) { /* 登录页结构变化时忽略 */ }
  }

  /* ------------------------------------------------------------------ *
   * 五、状态与对外接口
   * ------------------------------------------------------------------ */

  function probe() {
    if (now() < state.nextProbeAt) return;
    state.nextProbeAt = now() + RETRY_MS;
    state.build = state.build || detectBuild();
    state.ctx = null;
    try {
      resolve();
      state.ready = true;
      state.error = '';
      state.missingMapping = false;
      state.message = '辅助已连接（' + (state.build || '未知版本') + '）';
    } catch (cause) {
      state.ready = false;
      state.error = msgOf(cause);
      // 只有「已经识别到版本」且确实缺映射，才算版本问题；
      // 还没进游戏（build 未知）时只是没加载完，不能把按钮全置灰。
      state.missingMapping = !!state.build && /字段映射|映射/.test(state.error);
    }
  }

  /** 英雄列表：拥有的（带品质）+ 未拥有的（从名字表补），名字取「·」后面的短名。 */
  function heroList() {
    try {
      const MAPPINGALL = (MAPPING && MAPPING.builds) || {};
      let g = (mapping() || {}).gacha;
      if (!g) {
        const key = Object.keys(MAPPINGALL)[0];
        g = key ? MAPPINGALL[key].gacha : null;
      }
      if (!g || !g.hero || !g.holderModule) return [];
      const system = window.System;
      const mod = system && typeof system.get === 'function' ? system.get(g.holderModule) : null;
      const holder = mod && mod[g.holder];
      const svc = holder && holder[g.hero.service];
      const t = svc && svc[g.hero.model];
      const owned = t && t[g.hero.list];
      let i18n = {};
      try {
        const m2 = system.get(g.hero.i18nModule);
        i18n = (m2 && m2[g.hero.i18nExport]) || {};
      } catch (_) { i18n = {}; }
      const prefix = g.hero.namePrefix || 'hero_name_';
      const shortOf = full => {
        const parts = String(full || '').split(/[·・－\-]/);
        return String(parts[parts.length - 1] || full || '').trim();
      };
      const qualityOf = id => {
        try {
          const e = owned && owned.get ? owned.get(id) : null;
          return e ? Number(e[g.hero.quality]) || 0 : 0;
        } catch (_) { return 0; }
      };
      const out = [];
      const seen = Object.create(null);
      if (owned && typeof owned.forEach === 'function') {
        owned.forEach(function (_entry, id) {
          const hid = Number(id);
          if (!Number.isSafeInteger(hid) || hid <= 0) return;
          const full = String(i18n[prefix + hid] || '');
          seen[hid] = true;
          out.push({ id: hid, name: shortOf(full) || String(hid), quality: qualityOf(hid), owned: true });
        });
      }
      // 未拥有的英雄：从名字表里补（皮肤编号一般 7 位以上，排除掉）
      try {
        for (const key of Object.keys(i18n)) {
          if (key.indexOf(prefix) !== 0) continue;
          const hid = Number(key.slice(prefix.length));
          if (!Number.isSafeInteger(hid) || hid <= 0 || seen[hid]) continue;
          if (String(hid).length > 6) continue;
          const full = String(i18n[key] || '');
          if (!full) continue;
          out.push({ id: hid, name: shortOf(full), quality: 0, owned: false });
        }
      } catch (_) { /* ignore */ }
      out.sort((a, b) => (b.owned - a.owned) || (b.quality - a.quality) || (a.id - b.id));
      return out;
    } catch (_) {
      return [];
    }
  }

  function snapshot() {
    try { rollRedDay(); } catch (_) { /* ignore */ }
    const red = state.red;
    const bk = state.bkRed;
    const isBk = red.mode === 'bk';
    return {
      ok: true,
      ready: state.ready,
      error: state.error,
      missingMapping: state.missingMapping,
      build: state.build,
      message: state.message,
      mob: { enabled: state.mob.enabled, seconds: state.mob.seconds, reason: state.mob.reason },
      boss: { enabled: state.boss.enabled, seconds: state.boss.seconds, reason: state.boss.reason },
      chest: {
        enabled: state.chest.enabled,
        intervalMs: state.chest.intervalMs,
        busy: state.chest.busy,
        count: state.chest.count,
        lastAt: state.chest.lastAt,
        reason: state.chest.reason,
      },
      fog: {
        enabled: state.fog.enabled,
        reason: state.fog.reason,
        hidden: state.fog.hidden ? state.fog.hidden.length : 0,
      },
      mobOnly: {
        enabled: state.mobOnly.enabled,
        reason: state.mobOnly.reason,
        hidden: state.mobOnly.hidden ? state.mobOnly.hidden.length : 0,
        vision: state.mobOnly.vision ? state.mobOnly.vision.length : 0,
        mobs: state.mobOnly.mobs || 0,
        bosses: state.mobOnly.bosses || 0,
      },
      longRange: {
        enabled: state.longRange.enabled,
        reason: state.longRange.reason,
        saved: state.longRange.saved ? state.longRange.saved.length : 0,
      },
      redPacket: {
        // zz = 本家（精确统计）/ bk = 百氪风格（claimCount + diamonds）
        mode: red.mode,
        enabled: red.enabled,
        available: isBk ? (bk.queue.length > 0 || bk.pending > 0) : red.available,
        reason: isBk ? bk.reason : red.reason,
        today: isBk ? bk.claimCount : red.today,
        date: isBk ? bk.date : red.date,
        claimed: isBk ? bk.claimCount : red.claimed,
        failed: isBk ? bk.failed : red.failed,
        pending: isBk ? bk.pending : red.pending,
        green: isBk ? bkDisplayGreen() : redGreenValue(),
        greenBalance: isBk ? bk.diamonds : (red.green || 0),
        greenExact: isBk ? bk.exact : (red.exactGreen || 0),
        greenExactCount: isBk ? bk.exactCount : (red.exactCount || 0),
        lastAmount: isBk ? (bk.lastAmount || 0) : (red.lastAmount || 0),
        amountError: isBk ? (bk.amountError || '') : (red.amountError || ''),
        hooked: isBk ? !!bk.hookId : !!red.hookId,
        event: isBk ? !!bk.event : !!red.event,
        eventCount: isBk ? (bk.eventCount || 0) : (red.eventCount || 0),
        newCount: isBk ? (bk.eventCount || 0) : (red.newCount || 0),
        openCount: isBk ? 0 : (red.openCount || 0),
        eventPackets: isBk ? 0 : (red.eventPackets || 0),
        eventClaimable: isBk ? (bk.eventClaimed || 0) : (red.eventClaimable || 0),
        eventQueued: isBk ? (bk.queue.length || 0) : (red.eventQueued || 0),
        eventClaimed: isBk ? (bk.eventClaimed || 0) : (red.eventClaimed || 0),
        queue: isBk ? (bk.queue ? bk.queue.length : 0) : (red.queue ? red.queue.length : 0),
        slow: isBk
          ? !!(bk.slowUntil && now() < bk.slowUntil)
          : !!(red.slowUntil && now() < red.slowUntil),
        retry: isBk ? 0 : (red.retry ? Object.keys(red.retry).length : 0),
        lastCode: isBk ? (bk.lastCode || 0) : (red.lastCode || 0),
        failReason: isBk ? (bk.failReason || '') : (red.failReason || ''),
      },
      gold: { today: state.gold.today, date: state.gold.date },
      revive: {
        log: (state.revive.log || []).slice(-8),
        enabled: state.revive.enabled,
        mode: state.revive.mode,
        delayMs: state.revive.delayMs,
        scanMs: state.revive.scanMs || 100,
        memkMs: Number.isFinite(Number(state.revive.memkMs)) ? Number(state.revive.memkMs) : 800,
        cooldownMs: Number.isFinite(Number(state.revive.cooldownMs)) ? Number(state.revive.cooldownMs) : 500,
        count: state.revive.count,
        reason: state.revive.reason,
        lastResult: state.revive.lastResult,
        confirmAt: state.revive.confirmAt || null,
      },
      blink: {
        busy: state.blink.busy,
        last: state.blink.last,
        reason: state.blink.reason,
      },
      combat: {
        damage: {
          enabled: state.combat.damage.enabled,
          value: state.combat.damage.value,
          reason: state.combat.damage.reason,
        },
        shield: {
          enabled: state.combat.shield.enabled,
          value: state.combat.shield.value,
          reason: state.combat.shield.reason,
        },
        vision: {
          enabled: state.combat.vision.enabled,
          value: state.combat.vision.value,
          reason: state.combat.vision.reason,
        },
        cooldown: {
          enabled: state.combat.cooldown.enabled,
          value: state.combat.cooldown.value,
          reason: state.combat.cooldown.reason,
        },
      },
      map: {
        sceneId: state.map.sceneId,
        units: Object.keys(state.map.seen).length,
        kills: { mob: state.map.kills.mob, boss: state.map.kills.boss },
        bossGold: state.map.bossGold,
        gold: Number.isFinite(state.map.goldLast) ? state.map.goldLast : null,
        entering: state.map.entering,
        blocked: state.map.enterBlocked,
        lastAction: state.map.lastAction,
      },
    };
  }

  const unsupported = label => ({
    ok: false,
    message: '「' + label + '」还没接入当前版本（红包已经可用，其它功能正在做）',
  });

  function stopAllFeatures() {
    try { plankStop('已关闭'); } catch (_) { /* ignore */ }
    try { set('stopAll'); } catch (_) { /* ignore */ }
    return { ok: true, message: '已全部关闭' };
  }

  function set(feature, value) {
    probe();
    if (feature === 'stopAll') {
      state.red.enabled = false;
      state.bkRed.enabled = false;
      try { stopRedEvents(); } catch (_) { /* ignore */ }
      state.red.reason = '已关闭';
      state.bkRed.reason = '已关闭';
      mapStop('已关闭');
      for (const name of ['damage', 'shield', 'vision', 'cooldown']) {
        try { stopCombat(name); } catch (_) { /* 单项失败不影响其它 */ }
      }
      state.revive.enabled = false;
      state.revive.reason = '已关闭';
      reviveReset();
      resetReviveTimer();
      state.chest.enabled = false;
      state.chest.busy = false;
      state.chest.nextAt = 0;
      state.chest.reason = '已关闭';
      chestForceStop();
      state.fog.enabled = false;
      try { restoreFogLayers(); } catch (_) { /* ignore */ }
      state.fog.reason = '已关闭';
      state.longRange.enabled = false;
      try { restoreLongRange(); } catch (_) { /* ignore */ }
      state.longRange.reason = '已关闭';
      try { mobOnlyStop('已关闭'); } catch (_) { /* ignore */ }
      return { ok: true, message: '已全部关闭（战斗数值已恢复）' };
    }

    if (feature === 'longRange') {
      const enabled = !!value;
      state.longRange.enabled = enabled;
      if (enabled) {
        try {
          applyLongRange();
        } catch (cause) {
          state.longRange.enabled = false;
          state.longRange.reason = '开启失败：' + msgOf(cause);
          return { ok: false, message: state.longRange.reason };
        }
        return {
          ok: true,
          message: '实验远程攻击已尝试开启；如果出现「战斗数据不一致」请立刻关闭',
        };
      }
      restoreLongRange();
      return { ok: true, message: '远程攻击已关闭' };
    }

    if (feature === 'mobOnly') {
      const enabled = !!value;
      if (!enabled) {
        mobOnlyStop('已关闭');
        return { ok: true, message: '已关闭：小怪恢复显示和索敌' };
      }
      // 和「视野修改」互斥，避免两边抢同一个配置字段
      if (state.combat.vision.enabled) {
        try { stopCombat('vision'); } catch (_) { /* ignore */ }
      }
      if (state.mobOnly.enabled) {
        try { tickMobOnly(); } catch (_) { /* ignore */ }
        return { ok: true, message: '「只让 BOSS 打我」已在运行' };
      }
      state.mobOnly.enabled = true;
      state.mobOnly.hidden = [];
      state.mobOnly.vision = [];
      state.mobOnly.zeroed = Object.create(null);
      state.mobOnly.mobs = 0;
      state.mobOnly.bosses = 0;
      state.mobOnly.reason = '正在开启…';
      mobOnlyHideAt = 0;
      mobOnlyVisionAt = 0;
      try { tickMobOnly(); } catch (_) { /* 进图后自动补上 */ }
      return {
        ok: true,
        message: '已开启：小怪隐身+不索敌，BOSS 保持原样'
          + (state.mobOnly.reason ? '（' + state.mobOnly.reason + '）' : ''),
      };
    }

    if (feature === 'fog') {
      const enabled = !!value;
      state.fog.enabled = enabled;
      if (enabled) {
        hideFogLayers();
        state.fog.reason = '迷雾已解锁';
        return { ok: true, message: '已解锁迷雾' };
      }
      restoreFogLayers();
      state.fog.reason = '迷雾已恢复';
      return { ok: true, message: '已恢复迷雾' };
    }

    if (feature === 'redConfig') {
      const cfg = value || {};
      const mode = cfg.mode === 'bk' ? 'bk' : 'zz';
      const changed = mode !== state.red.mode;
      const wasEnabled = state.red.enabled;
      state.red.mode = mode;
      state.red.tickMs = Math.max(5, Math.min(50, Number(cfg.tickMs) || 20));
      state.red.gapMs = Math.max(0, Math.min(500, Number(cfg.gapMs) || 0));
      state.bkRed.enabled = wasEnabled && mode === 'bk';
      if (mode === 'bk') {
        // 切到百氪风格时先读一次当天缓存（跨天/页面刷新后不会显示昨天的数）
        try { bkLoadDay(); } catch (_) { /* ignore */ }
      }
      if (changed) {
        // 切换实现：先拆掉旧的事件/队列，再按新模式重新挂
        try { stopRedEvents(); } catch (_) { /* ignore */ }
        try { resetRedTimer(); } catch (_) { /* ignore */ }
        if (wasEnabled) {
          if (mode === 'bk') {
            state.bkRed.reason = '百氪风格监控中（50ms 轮询）';
            try { bkLoadDay(); } catch (_) { /* ignore */ }
            try { installBkHooks(); } catch (_) { /* ignore */ }
            setTimeout(() => {
              if (!state.red.enabled || state.red.mode !== 'bk') return;
              try { bkScanCache(); } catch (_) { /* ignore */ }
              try { tickBkRed(true); } catch (_) { /* ignore */ }
            }, 0);
          } else {
            state.red.reason = '监控中';
            try { installRedHooks(); } catch (_) { /* ignore */ }
            setTimeout(() => {
              if (!state.red.enabled || state.red.mode !== 'zz') return;
              try { scanRedCache(); } catch (_) { /* ignore */ }
              try { tickRed(true); } catch (_) { /* ignore */ }
            }, 0);
          }
        }
      } else {
        resetRedTimer();
      }
      const label = mode === 'bk' ? '百氪风格' : '本家';
      return {
        ok: true,
        message: '红包实现：' + label
          + (mode === 'bk' ? '（50ms 轮询）' : '（' + state.red.tickMs + 'ms 轮询）')
          + (wasEnabled && changed ? '，已重新挂载' : ''),
      };
    }

    if (feature === 'clearStuck') {
      // 切图标记卡住时，游戏会静默忽略所有传送/回城（标记名按版本来）
      const mapCfg = mapConfig() || {};
      const buildCfg = mapping() || {};
      const cs = buildCfg.clearStuck || mapCfg.clearStuck || {};
      const flags = Array.isArray(cs.flags) && cs.flags.length ? cs.flags : ['XXNL', 'FZJB'];
      const loadingHolder = cs.loadingHolder || 'HOFK';
      const loadingField = cs.loadingField || mapCfg.loading || 'MAOP';
      let w = null;
      try { w = window[mapCfg.holder]; } catch (_) { w = null; }
      if (!w) return { ok: false, message: '还没进入游戏（找不到世界服务）' };
      let before = {};
      try {
        before = { loading: !!(w[loadingHolder] && w[loadingHolder][loadingField]) };
        flags.forEach((name) => { if (w[name]) before[name] = true; });
      } catch (_) { before = {}; }
      flags.forEach((name) => { try { w[name] = false; } catch (_) { /* ignore */ } });
      try { if (w[loadingHolder]) w[loadingHolder][loadingField] = false; } catch (_) { /* ignore */ }
      try {
        const st = mapCfg.state ? w[mapCfg.state] : null;
        if (st && loadingField && st[loadingField] !== undefined) st[loadingField] = false;
      } catch (_) { /* ignore */ }
      return {
        ok: true,
        message: '已清除卡住的切图标记（清除前：' + flags[0] + '=' + (before[flags[0]] ? '卡住' : '正常')
          + '，加载中=' + (before.loading ? '是' : '否') + '）',
      };
    }

    if (feature === 'teleportNow') {
      // 立即发一次游戏瞬移请求（不等待落地动画），由调用方自己轮询位置/分段跳。
      const raw = value && typeof value === 'object' ? value : {};
      const x = Number(raw.x) || 0;
      const y = Number(raw.y) || 0;
      try {
        teleportNoFx(x, y);
        return { ok: true, message: '已发送瞬移请求' };
      } catch (cause) {
        return { ok: false, message: msgOf(cause) };
      }
    }

    if (feature === 'blinkTo') {
      const raw = value && typeof value === 'object' ? value : {};
      try {
        return blinkToCoords(Number(raw.x) || 0, Number(raw.y) || 0, raw.mode === 'fly' ? 'fly' : 'instant');
      } catch (cause) {
        return { ok: false, message: msgOf(cause) };
      }
    }

    if (feature === 'blink') {
      try {
        return doBlink(value);
      } catch (cause) {
        state.blink.reason = '闪现失败：' + msgOf(cause);
        return { ok: false, message: msgOf(cause) };
      }
    }

    if (feature === 'reviveNow') {
      const box = state.revive;
      if (box.busy) return { ok: false, message: '上一次复活还没结束' };
      box.busy = true;
      box.reason = '手动复活中…';
      Promise.resolve()
        .then(() => manualRevive())
        .then(msg => { box.reason = String(msg || '复活完成'); })
        .catch(cause => { box.reason = '手动复活失败：' + msgOf(cause); })
        .then(() => { box.busy = false; });
      return { ok: true, message: '开始手动复活' };
    }

    if (feature === 'revive') {
      // value = 0 关闭；{ mode: 'item'|'ad'|'camp', delay: 秒 }
      const raw = value && typeof value === 'object' ? value : {};
      const off = value === 0 || value === false || value === null || value === undefined;
      if (off) {
        state.revive.enabled = false;
        state.revive.reason = '已关闭';
        reviveReset();
        resetReviveTimer();
        return { ok: true, message: '快速复活已关闭' };
      }
      const box = state.revive;
      const mode = ['instant', 'local', 'item', 'ad', 'free', 'tp'].indexOf(raw.mode) >= 0 ? raw.mode : 'item';
      let seconds = Number(raw.delay);
      if (!Number.isFinite(seconds) || seconds < 0) seconds = 0.5;
      seconds = Math.min(10, seconds);
      let scanMs = Number(raw.scanMs);
      if (!Number.isFinite(scanMs)) scanMs = Number(box.scanMs) || 100;
      scanMs = Math.max(30, Math.min(1000, Math.round(scanMs)));
      let memkMs = Number(raw.memkMs);
      if (!Number.isFinite(memkMs)) memkMs = Number.isFinite(Number(box.memkMs)) ? Number(box.memkMs) : 800;
      memkMs = Math.max(0, Math.min(5000, Math.round(memkMs)));
      let cooldownMs = Number(raw.cooldownMs);
      if (!Number.isFinite(cooldownMs)) {
        cooldownMs = Number.isFinite(Number(box.cooldownMs)) ? Number(box.cooldownMs) : 500;
      }
      cooldownMs = Math.max(0, Math.min(5000, Math.round(cooldownMs)));
      const timingOnly = box.enabled && box.mode === mode && box.delayMs === Math.round(seconds * 1000);
      // 同样避免「每次轮询都重发」把正在进行的复活流程重置
      if (timingOnly && box.scanMs === scanMs && box.memkMs === memkMs
        && box.cooldownMs === cooldownMs) {
        return { ok: true, message: '快速复活已在运行（无需重复开启）' };
      }
      if (mode === 'item' || mode === 'ad') {
        try {
          const cfg = reviveConfig();
          const yx = gameBag(cfg)[cfg.heroService];
          if (!yx || typeof yx[cfg.revive] !== 'function') {
            throw Error('英雄服务里没有复活接口（' + cfg.revive + '），该版本可能改了');
          }
        } catch (cause) {
          box.enabled = false;
          box.reason = '未开启：' + msgOf(cause);
          return { ok: false, message: msgOf(cause) };
        }
      }
      box.enabled = true;
      box.mode = mode;
      box.delayMs = Math.round(seconds * 1000);
      box.scanMs = scanMs;
      box.memkMs = memkMs;
      box.cooldownMs = cooldownMs;
      if (!timingOnly) {
        box.pendingAt = 0;
        box.phase = '';
        box.nextTryAt = 0;
      }
      box.reason = '监控中：' + (
        mode === 'local' ? '英雄倒地就立刻原地复活'
          : mode === 'instant' ? '英雄倒地就原地立即复活（每次 20 绿币）'
          : '全灭后 ' + seconds + ' 秒自动' + (
        mode === 'tp' ? '传送回营地复活'
          : mode === 'free' ? '免费回营地复活'
          : (mode === 'ad' ? '看广告复活' : '用道具复活')));
      const label = mode === 'local' ? '原地秒复活'
        : mode === 'instant' ? '立即复活（原地）'
        : mode === 'tp' ? '传送回营地复活'
        : mode === 'free' ? '免费回营地复活'
        : (mode === 'ad' ? '广告复活' : '道具复活');
      resetReviveTimer();
      return {
        ok: true,
        message: '快速复活已开启（' + label + '，检测 ' + scanMs + 'ms，MEMK 等待 ' + memkMs
          + 'ms，冷却 ' + cooldownMs + 'ms）',
      };
    }

    if (feature === 'damage' || feature === 'shield' || feature === 'vision' || feature === 'cooldown') {
      const label = { damage: '英雄倍伤', shield: '英雄免伤', vision: '视野修改', cooldown: '技能冷却' }[feature];
      try {
        return setCombat(feature, value);
      } catch (cause) {
        const text = msgOf(cause);
        try { stopCombat(feature); } catch (_) { /* ignore */ }
        state.combat[feature].reason = '未开启：' + text;
        return { ok: false, message: '[' + label + '] ' + text };
      }
    }

    if (feature === 'mob' || feature === 'boss') {
      const target = feature === 'mob' ? state.mob : state.boss;
      const label = feature === 'mob' ? '小怪' : 'BOSS';
      const seconds = Number(value) || 0;
      if (!seconds) {
        target.enabled = false;
        target.reason = '已关闭';
        state.map.mobAt = feature === 'mob' ? 0 : state.map.mobAt;
        state.map.bossAt = feature === 'boss' ? 0 : state.map.bossAt;
        return { ok: true, message: '已关闭' };
      }
      // 重复下发同样的等待秒数（例如助手每次轮询补状态）不能清掉死亡计时，
      // 否则 BOSS 一死、倒计时刚走一半又被重置，永远等不到重进地图。
      if (target.enabled && Number(target.seconds) === seconds && !state.map.enterBlocked) {
        return { ok: true, message: label + '死亡后等待已是 ' + seconds + ' 秒（无需重复开启）' };
      }
      // 参考工具同样要求：改过战斗数值就先别开地图刷新（重进会把配置冲掉、数值也可能错乱）
      if (combatActive()) {
        target.enabled = false;
        target.reason = '未开启：请先关闭技能冷却、英雄伤害和视野修改';
        return { ok: false, message: '请先关闭技能冷却、英雄伤害和视野修改，再开启地图刷新' };
      }
      let ctx = null;
      try {
        ctx = mapContext();
      } catch (cause) {
        target.enabled = false;
        target.reason = '未开启：' + msgOf(cause);
        return { ok: false, message: msgOf(cause) };
      }
      target.enabled = true;
      target.seconds = seconds;
      target.reason = '监控中：' + label + '死亡后 ' + seconds + ' 秒重进地图';
      state.map.sceneId = ctx.state[ctx.cfg.sceneId];
      state.map.seen = Object.create(null);
      state.map.deathSince = Object.create(null);
      // 手动再开一次 = 允许再试一次重进
      state.map.enterBlocked = false;
      return { ok: true, message: label + '死亡后等待已开启：' + seconds + ' 秒后重进当前地图' };
    }

    if (feature === 'chest') {
      const cfg = value && typeof value === 'object' ? value : { enabled: !!value };
      const enabled = !!cfg.enabled;
      if (enabled) {
        try {
          chestService();
        } catch (cause) {
          state.chest.enabled = false;
          state.chest.reason = '未开启：' + msgOf(cause);
          return { ok: false, message: msgOf(cause) };
        }
      }
      state.chest.enabled = enabled;
      state.chest.intervalMs = Math.max(2000, Math.min(60000, Number(cfg.intervalMs) || state.chest.intervalMs || 8000));
      state.chest.nextAt = 0;
      state.chest.busy = false;
      chestForceStop();
      state.chest.reason = enabled
        ? '监控中：自动开宝箱（双倍优先）'
        : '已关闭';
      return {
        ok: true,
        message: enabled ? '自动宝箱已开启' : '自动宝箱已关闭',
      };
    }

    if (feature === 'redPacket') {
      if (!state.ready) {
        return { ok: false, message: state.error || '辅助未就绪' };
      }
      const enabled = !!value;
      state.red.enabled = enabled;
      state.bkRed.enabled = enabled && state.red.mode === 'bk';
      if (enabled) {
        if (state.red.mode === 'bk') {
          try { bkLoadDay(); } catch (_) { /* ignore */ }
          try { installBkHooks(); } catch (_) { /* ignore */ }
          // 百氪风格：开启时补扫缓存 + 立即扫一轮
          setTimeout(() => {
            if (!state.red.enabled || state.red.mode !== 'bk') return;
            try { bkScanCache(); } catch (_) { /* ignore */ }
            try { tickBkRed(true); } catch (_) { /* ignore */ }
          }, 0);
        } else {
          try { installRedHooks(); } catch (_) { /* ignore */ }
          rollRedDay();
          state.red.greenSeen = greenBalance();
          // 老版本按余额增量算出来的数可能虚高，开启时用领取记录重算一次今天
          try { reconcileRedDay(); } catch (_) { /* ignore */ }
          // 参考工具开启时会补领缓存里的红包；这里异步做，避免卡住开关。
          setTimeout(() => {
            if (!state.red.enabled || state.red.mode !== 'zz') return;
            try { scanRedCache(); } catch (_) { /* ignore */ }
            try { reconcileRedDay(); } catch (_) { /* ignore */ }
            try { tickRed(true); } catch (_) { /* ignore */ }
          }, 0);
        }
      } else {
        try { stopRedEvents(); } catch (_) { /* ignore */ }
        state.red.greenUntil = 0;
      }
      state.red.reason = enabled
        ? (state.red.mode === 'bk' ? '百氪风格监控中（50ms 轮询）' : '监控中')
        : '已关闭';
      return {
        ok: true,
        message: enabled
          ? (state.red.mode === 'bk'
            ? '快速抢红包已开启（百氪风格，今日 ' + state.bkRed.claimCount + ' 个 / '
              + bkDisplayGreen() + ' 钻石）'
            : '快速抢红包已开启（今日 ' + state.red.today + ' 个 / '
              + redGreenValue() + ' 绿钻）')
          : '快速抢红包已关闭',
      };
    }

    return { ok: false, message: '未知功能：' + String(feature) };
  }

  function diagnose() {
    state.build = state.build || detectBuild();
    const out = {
      build: state.build,
      version: VERSION,
      mappingFound: !!mapping(),
      mappingBuilds: Object.keys((MAPPING && MAPPING.builds) || {}),
      error: '',
      registry: 0,
      redPacket: null,
      chat: null,
      hub: false,
      packet: null,
    };
    try {
      const ctx = resolve();
      out.registry = ctx.reg.size;
      out.redPacket = {
        service: ctx.redCfg.service,
        methods: Object.getOwnPropertyNames(Object.getPrototypeOf(ctx.redPacket)).slice(0, 24),
      };
      out.hub = !!ctx.hub;
      out.redBus = {
        event: !!state.red.event,
        eventCount: state.red.eventCount || 0,
        newCount: state.red.newCount || 0,
        openCount: state.red.openCount || 0,
        eventPackets: state.red.eventPackets || 0,
        eventClaimable: state.red.eventClaimable || 0,
        eventQueued: state.red.eventQueued || 0,
        eventClaimed: state.red.eventClaimed || 0,
        queue: state.red.queue ? state.red.queue.length : 0,
        slow: !!(state.red.slowUntil && now() < state.red.slowUntil),
        subToken: state.red.subToken ? 'ok' : '',
        api: state.red.busApi ? {
          sub: state.red.busApi.sub,
          unsub: state.red.busApi.unsub,
          add: state.red.busApi.add,
          open: state.red.busApi.open,
          cache: state.red.busApi.cache,
          limits: state.red.busApi.limits,
        } : null,
        limitReason: state.red.limitReason || '',
      };
      out.packet = {
        wchk: ctx.redPacket.WCHK,
        ba: ctx.redPacket.BAEA,
        item: ctx.redPacket.NDSP,
        today: state.red.today,
      };
      if (ctx.chat) {
        let channels = 0;
        let messages = 0;
        let withPacket = 0;
        try {
          ctx.chat[ctx.chatCfg.messages].forEach(list => {
            channels += 1;
            if (!Array.isArray(list)) return;
            messages += list.length;
            for (const message of list) {
              const detail = message && message[ctx.chatCfg.detail];
              if (detail && detail[ctx.chatCfg.info]) withPacket += 1;
            }
          });
        } catch (cause) {
          out.chat = { error: msgOf(cause) };
        }
        out.chat = out.chat || { channels, messages, withPacket };
      }
    } catch (cause) {
      out.error = msgOf(cause);
    }
    try {
      const ctx = mapContext();
      const camps = {};
      const tags = {};
      const bosses = [];
      const matchers = bossMatchers(ctx.cfg);
      let total = 0;
      ctx.units[ctx.cfg.each](function (_index, unit) {
        total += 1;
        let info = null;
        try { info = unitInfo(unit, ctx, matchers); } catch (_) { info = null; }
        const camp = String(unit[ctx.cfg.unit.camp]);
        const tag = String(unit[ctx.cfg.unit.tag]);
        camps[camp] = (camps[camp] || 0) + 1;
        tags[camp + ':' + tag] = (tags[camp + ':' + tag] || 0) + 1;
        if (info && info.kind === 'boss' && bosses.length < 8) bosses.push(info.name);
        return false;
      });
      out.map = {
        sceneId: ctx.state[ctx.cfg.sceneId],
        sceneType: ctx.state[ctx.cfg.sceneType || 'ISAV'],
        units: total,
        monsters: Object.keys(state.map.seen).length,
        camps,
        tags,
        bosses,
        kills: state.map.kills,
        bossGold: state.map.bossGold,
        gold: state.map.goldLast,
        mobSeconds: state.mob.seconds,
        bossSeconds: state.boss.seconds,
      };
    } catch (cause) {
      out.map = { error: msgOf(cause) };
    }
    try {
      const cfg = combatConfig();
      const manager = combatManager(cfg);
      const monsters = manager[cfg.config.table](cfg.config.monsterTable);
      const skills = manager[cfg.config.table](cfg.config.skillTable);
      let visionRows = 0;
      let cooldownRows = 0;
      if (Array.isArray(monsters)) monsters.forEach(row => {
        if (row && (row[cfg.config.vision] === 350 || row[cfg.config.vision] === 500)) visionRows += 1;
      });
      if (Array.isArray(skills)) skills.forEach(row => {
        if (!row || !Number.isSafeInteger(row[cfg.config.skill])) return;
        const cd = row[cfg.config.cooldown];
        const ms = cd && cd[cfg.config.ms];
        if (typeof ms === 'number' && ms >= 40000 && ms <= 60000) cooldownRows += 1;
      });
      let damage = '';
      try {
        damage = damageContext(cfg).heroes().length + ' 个我方英雄';
      } catch (cause) {
        damage = msgOf(cause);
      }
      out.combat = {
        visionRows,
        cooldownRows,
        damage,
        enabled: {
          damage: state.combat.damage.enabled,
          vision: state.combat.vision.enabled,
          cooldown: state.combat.cooldown.enabled,
        },
      };
    } catch (cause) {
      out.combat = { error: msgOf(cause) };
    }
    try {
      const cfg = reviveConfig();
      const bag = gameBag(cfg);
      const yx = bag[cfg.heroService];
      out.revive = {
        panel: cfg.panel,
        panelFound: !!findDefeatPanel(cfg),
        reviveMethod: !!(yx && typeof yx[cfg.revive] === 'function'),
        abandonMethod: true,
      };
    } catch (cause) {
      out.revive = { error: msgOf(cause) };
    }
    return out;
  }

  // ---------- 秘境探宝（BuildPlank）自动跳 ----------
  const plankJump = {
    running: false, done: false, stop: false, view: null,
    jumps: 0, power: 0, last: '', error: '', failType: null,
    timer: 0, maxJumps: 500, empty: 0, probe: [],
  };

  function plankFindView() {
    try {
      const cc = window.cc;
      if (!cc || !cc.director || !cc.director.getScene) return null;
      const scene = cc.director.getScene();
      if (!scene) return null;
      const stack = [scene];
      while (stack.length) {
        const node = stack.pop();
        if (!node) continue;
        const comps = node.components || node._components || [];
        for (let i = 0; i < comps.length; i += 1) {
          const c = comps[i];
          if (!c) continue;
          if (typeof c.HFSI === 'function' && 'BHQS' in c && 'TLZS' in c && c.NERB) {
            if (node.activeInHierarchy) return c;
          }
        }
        const children = node.children || [];
        for (let i = 0; i < children.length; i += 1) stack.push(children[i]);
      }
      return null;
    } catch (_) { return null; }
  }

  function plankFailType(view) {
    try {
      if (!view || !view.TLZS || typeof view.TLZS.VXKA !== 'function') return null;
      const cc = window.cc;
      if (!cc || !cc.Vec3) return null;
      const far = new cc.Vec3(1e9, 1e9, 0);
      const r = view.TLZS.VXKA(far);
      return r && r.resultType !== undefined ? r.resultType : null;
    } catch (_) { return null; }
  }

  function plankChoose(view) {
    try {
      if (!view || !view.BHQS || !view.TLZS) return 0;
      const items = view.BHQS.UCLH || [];
      const max = Math.min(items.length, Number(view.BHQS.DTAG) || items.length);
      let bestPower = 0;
      let bestScore = -Infinity;
      const probe = [];
      for (let i = 1; i <= max; i += 1) {
        const item = items[i - 1];
        if (!item || !item.NSBI) continue;
        const pos = item.NSBI.worldPosition;
        if (!pos) continue;
        const r = view.TLZS.VXKA(pos);
        if (!r || r.beyond === -1 || r.resultType === undefined) {
          probe.push({ power: i, type: r && r.resultType, beyond: r && r.beyond });
          continue;
        }
        probe.push({ power: i, type: r.resultType, beyond: r.beyond });
        if (plankJump.failType !== null && r.resultType === plankJump.failType) continue;
        let score = 0;
        try {
          if (r.resultItem && typeof r.resultItem.MGTV === 'function') {
            const center = r.resultItem.MGTV();
            const dx = pos.x - center.x;
            const dy = pos.y - center.y;
            score = -(dx * dx + dy * dy);
          }
        } catch (_) { score = 0; }
        if (score > bestScore) { bestScore = score; bestPower = i; }
      }
      plankJump.probe = probe;
      return bestPower;
    } catch (_) { return 0; }
  }

  function plankStop(reason) {
    plankJump.running = false;
    plankJump.stop = false;
    plankJump.done = true;
    if (reason) plankJump.last = String(reason);
    if (plankJump.timer) { clearTimeout(plankJump.timer); plankJump.timer = 0; }
  }

  function plankFail(reason) {
    plankJump.error = String(reason || '自动跳失败');
    plankJump.last = plankJump.error;
    plankStop(plankJump.last);
  }

  function plankTick() {
    plankJump.timer = 0;
    if (!plankJump.running) return;
    if (plankJump.stop) return plankStop('已停止');
    let view = plankJump.view;
    if (!view || !view.isValid) { view = plankFindView(); plankJump.view = view; }
    if (!view) return plankFail('请先进入秘境探宝');
    if (view.VJMK) return plankStop('本局结束');
    if (!view.BHQS || !view.TLZS) {
      plankJump.timer = setTimeout(plankTick, 150);
      return;
    }
    if (view.SKBB) {
      plankJump.timer = setTimeout(plankTick, 100);
      return;
    }
    if (plankJump.jumps >= plankJump.maxJumps) return plankStop('达到最大跳数');
    if (plankJump.failType === null) {
      plankJump.failType = plankFailType(view);
      if (plankJump.failType === null) {
        plankJump.timer = setTimeout(plankTick, 150);
        return;
      }
    }
    if (view.TLZS.BVWD) {
      plankJump.timer = setTimeout(plankTick, 100);
      return;
    }
    if (!view.BHQS.UCLH || !view.BHQS.UCLH.length) {
      plankJump.timer = setTimeout(plankTick, 120);
      return;
    }
    const power = plankChoose(view);
    if (!power) {
      plankJump.empty += 1;
      if (plankJump.empty < 60) {
        plankJump.timer = setTimeout(plankTick, 150);
        return;
      }
      return plankFail('找不到能落地的力度');
    }
    plankJump.empty = 0;
    plankJump.power = power;
    plankJump.jumps += 1;
    plankJump.last = '第 ' + plankJump.jumps + ' 跳（力度 ' + power + '）';
    const before = view.TLZS;
    const startedAt = now();
    try {
      view.MFZL = power;
      view.SKBB = false;
      view.HFSI();
    } catch (cause) {
      plankFail('起跳失败：' + msgOf(cause));
      return;
    }
    (function afterJump() {
      if (!plankJump.running) return;
      if (plankJump.stop) return plankStop('已停止');
      if (view.VJMK) return plankStop('本局结束');
      const elapsed = now() - startedAt;
      if (elapsed < 300) { plankJump.timer = setTimeout(afterJump, 80); return; }
      if (view.SKBB && elapsed < 6000) { plankJump.timer = setTimeout(afterJump, 80); return; }
      if (view.TLZS === before && elapsed < 6000) { plankJump.timer = setTimeout(afterJump, 100); return; }
      if (view.TLZS === before) return plankFail('跳跃没有完成');
      plankJump.timer = setTimeout(plankTick, 180);
    })();
  }

  function plankStart(opts) {
    if (plankJump.running) return { ok: true, message: '已经在自动跳' };
    const view = plankFindView();
    if (!view || !view.BHQS || !view.TLZS) {
      return { ok: false, message: '请先进入秘境探宝，并等界面加载完' };
    }
    if (view.VJMK) {
      return { ok: false, message: '本局已结束，请重新进入秘境探宝' };
    }
    plankJump.view = view;
    plankJump.running = true;
    plankJump.stop = false;
    plankJump.done = false;
    plankJump.error = '';
    plankJump.jumps = 0;
    plankJump.power = 0;
    plankJump.last = '';
    plankJump.failType = null;
    plankJump.empty = 0;
    plankJump.probe = [];
    plankJump.maxJumps = Math.max(1, Number(opts && opts.maxJumps) || 500);
    plankTick();
    return { ok: true, message: '开始自动跳' };
  }

  function plankState() {
    return {
      running: plankJump.running,
      done: plankJump.done,
      jumps: plankJump.jumps,
      power: plankJump.power,
      last: plankJump.last,
      error: plankJump.error,
      probe: plankJump.probe || [],
    };
  }

  // ---------- 农场（收菜 / 种菜 / 偷菜 / 施肥 / 照料） ----------




































  /** 公会情报：配置（按当前游戏版本的字段名）。 */
  function guildConfig() {
    // 运行时刚注入时 state.build 可能还没填，先现场识别一次。
    state.build = state.build || detectBuild();
    const map = mapping();
    return (map && map.guild) || null;
  }

  /** 依次读取候选字段，函数型 getter 会调用；空值继续下一个。 */
  function guildValue(obj, names, fallback) {
    const list = Array.isArray(names) ? names : [names];
    for (const name of list) {
      if (!name) continue;
      let value = null;
      try { value = obj ? obj[name] : null; } catch (_) { value = null; }
      if (typeof value === 'function') {
        try { value = value.call(obj); } catch (_) { value = null; }
      }
      if (value !== null && value !== undefined && String(value).trim() !== '') return value;
    }
    return fallback;
  }

  /** 从据点回包里取驻守成员数组。 */
  function guildMemberList(cfg, raw) {
    if (!raw || typeof raw !== 'object') return [];
    const keys = Array.isArray(cfg.member) ? cfg.member : [cfg.member];
    for (const key of keys) {
      if (!key) continue;
      let value = null;
      try { value = raw[key]; } catch (_) { value = null; }
      if (typeof value === 'function') {
        try { value = value.call(raw); } catch (_) { value = null; }
      }
      if (Array.isArray(value)) return value;
    }
    try {
      for (const key of Object.keys(raw)) {
        const value = raw[key];
        if (Array.isArray(value) && value.length && value[0] && typeof value[0] === 'object') return value;
      }
    } catch (_) { /* ignore */ }
    return [];
  }

  /** 单条驻守成员：名字、战力、等级、区服。 */
  function guildParseMember(cfg, member) {
    const m = member && typeof member === 'object' ? member : {};
    const player = guildValue(m, [cfg.playerA, cfg.playerB], null) || m;
    const power = Number(guildValue(m, [cfg.powerB, cfg.powerA], 0));
    return {
      id: String(guildValue(player, [cfg.idB, cfg.idA], '')),
      name: String(guildValue(player, [cfg.nameB, cfg.nameA, cfg.nameC, cfg.nameD], guildValue(m, [cfg.nameE], ''))),
      power: Number.isFinite(power) && power > 0 ? Math.trunc(power) : 0,
      level: Number(guildValue(player, [cfg.level], 0)) || 0,
      server: String(guildValue(player, [cfg.server], '')),
      teams: Number(guildValue(m, [cfg.teams], 0)) || 0,
    };
  }

  /** 取配置里的字段名列表；配置缺失时退回到单个语义字段。 */
  function guildFieldList(cfg, key, fallback) {
    const value = cfg ? cfg[key] : null;
    if (Array.isArray(value)) return value.filter(Boolean);
    if (value) return [value];
    const list = Array.isArray(fallback) ? fallback : [fallback];
    return list.filter(Boolean);
  }

  /** 从对象里尽量取出玩家 ID（兼容模型字段和原始回包字段）。 */
  function guildPlayerIdOf(obj, idKeys, playerKeys, guard) {
    if (!obj || typeof obj !== 'object') return '';
    const seen = guard || new Set();
    if (seen.has(obj)) return '';
    seen.add(obj);
    for (const key of idKeys) {
      let value = null;
      try { value = obj[key]; } catch (_) { value = null; }
      if (value !== null && value !== undefined) {
        const text = String(value).trim();
        if (/^\d{4,20}$/.test(text)) return text;
      }
    }
    for (const key of playerKeys) {
      let value = null;
      try { value = obj[key]; } catch (_) { value = null; }
      if (value && typeof value === 'object') {
        const id = guildPlayerIdOf(value, idKeys, playerKeys, seen);
        if (id) return id;
      }
    }
    return '';
  }

  /**
   * 从公会战状态里收集每个玩家可能存在的真实战力。
   * 据点回包对未配置防守队的人只给 100 占位值，战场状态里可能带着玩家真实战力。
   */
  function guildRealPowers(service, cfg) {
    const powers = new Map();
    if (!service || typeof service !== 'object' || !cfg || !cfg.battleState) return powers;
    const root = service[cfg.battleState] || service;
    const idKeys = guildFieldList(cfg, 'playerIds', [cfg.idA, cfg.idB]);
    const playerKeys = guildFieldList(cfg, 'playerModels', [cfg.playerA, cfg.playerB]);
    const powerKeys = guildFieldList(cfg, 'powerFields', [cfg.powerA, cfg.powerB, cfg.teamPower]);
    if (!idKeys.length || !powerKeys.length) return powers;
    const stack = [{ value: root, depth: 0 }];
    const seen = new Set();
    let guard = 0;
    while (stack.length && guard < 120000) {
      guard += 1;
      const entry = stack.pop();
      const obj = entry.value;
      const depth = entry.depth || 0;
      if (!obj || typeof obj !== 'object' || seen.has(obj)) continue;
      seen.add(obj);
      if (obj instanceof Map || obj instanceof Set) {
        try {
          obj.forEach(value => {
            if (value && typeof value === 'object') stack.push({ value: value, depth: depth + 1 });
          });
        } catch (_) { /* ignore */ }
        continue;
      }
      let power = 0;
      for (const key of powerKeys) {
        let value = null;
        try { value = obj[key]; } catch (_) { value = null; }
        const number = Number(value);
        if (Number.isFinite(number) && number > power) power = number;
      }
      if (power > 300) {
        const id = guildPlayerIdOf(obj, idKeys, playerKeys);
        if (id && power > (powers.get(id) || 0)) powers.set(id, Math.trunc(power));
      }
      if (depth >= 8) continue;
      let keys = [];
      try { keys = Object.getOwnPropertyNames(obj); } catch (_) { continue; }
      for (const key of keys) {
        if (key === 'constructor') continue;
        let value = null;
        try { value = obj[key]; } catch (_) { continue; }
        if (value && typeof value === 'object') stack.push({ value: value, depth: depth + 1 });
      }
    }
    return powers;
  }

  function guildParseStronghold(cfg, camp, id, raw, realPowers) {
    const members = guildMemberList(cfg, raw).map(item => guildParseMember(cfg, item))
      .filter(item => item.id || item.name);
    if (camp === 2 && realPowers && realPowers.size) {
      for (const member of members) {
        const real = member.id ? realPowers.get(member.id) : 0;
        // 只在据点给的是 100/200/300 占位值时才替换，避免改掉已配置队伍的战力。
        if (real && member.power <= 300 && real > member.power) {
          member.power = Math.trunc(real);
          member.realPower = Math.trunc(real);
        }
      }
    }
    const total = members.reduce((sum, item) => sum + (item.power || 0), 0);
    return { camp: camp, id: id, count: members.length, totalPower: total, members: members, error: '' };
  }

  /** 在所有模块里找共享服务容器，再取公会战服务。 */
  function guildFindService(cfg) {
    const bagName = cfg.bag;
    const serviceName = cfg.service;
    let pairs = [];
    try { pairs = [...System.entries()]; } catch (_) { pairs = []; }
    for (const pair of pairs) {
      const exports = pair[1];
      if (!exports) continue;
      const bags = [
        exports,
        exports[bagName],
        exports.IZBA,
        exports.IZBA && exports.IZBA[bagName],
      ];
      for (const bag of bags) {
        if (!bag || typeof bag !== 'object') continue;
        let service = null;
        try { service = bag[serviceName]; } catch (_) { service = null; }
        if (service && typeof service === 'object') return service;
      }
    }
    return null;
  }

  /**
   * 开始查询公会据点。camp：0=我方+敌方，1=我方，2=敌方；每方 1~13 号据点。
   * 查询是异步的，用 guildIntelState() 轮询进度和结果。
   */
  function guildIntelStart(camp) {
    const cfg = guildConfig();
    if (!cfg || !cfg.query) return { ok: false, error: '当前游戏版本没有公会情报映射' };
    const current = state.guildIntel;
    if (current && current.running) return { ok: true, running: true, total: current.total, done: current.done };
    const service = guildFindService(cfg);
    if (!service || typeof service[cfg.query] !== 'function') {
      return { ok: false, error: '公会战服务还没加载，请先在游戏里打开一次公会/公会战界面' };
    }
    const realPowers = guildRealPowers(service, cfg);
    const camps = camp === 1 || camp === 2 ? [camp] : [1, 2];
    const job = {
      running: true, rows: [], error: '', done: 0, total: camps.length * 13,
      camp: camp || 0, startedAt: now(), finishedAt: 0,
    };
    state.guildIntel = job;
    let campIndex = 0;
    let stronghold = 1;
    const step = function () {
      if (campIndex >= camps.length) {
        job.running = false;
        job.finishedAt = now();
        return;
      }
      const campId = camps[campIndex];
      const strongholdId = stronghold;
      let pending;
      try {
        pending = service[cfg.query](campId, strongholdId);
      } catch (cause) {
        job.rows.push({
          camp: campId, id: strongholdId, count: 0, totalPower: 0, members: [],
          error: msgOf(cause),
        });
        advance();
        return;
      }
      Promise.resolve(pending).then(function (raw) {
        try {
          job.rows.push(guildParseStronghold(cfg, campId, strongholdId, raw, realPowers));
        } catch (cause) {
          job.rows.push({
            camp: campId, id: strongholdId, count: 0, totalPower: 0, members: [],
            error: msgOf(cause),
          });
        }
        advance();
      }, function (cause) {
        job.rows.push({
          camp: campId, id: strongholdId, count: 0, totalPower: 0, members: [],
          error: msgOf(cause),
        });
        advance();
      });
      function advance() {
        job.done += 1;
        stronghold += 1;
        if (stronghold > 13) {
          stronghold = 1;
          campIndex += 1;
        }
        setTimeout(step, 120);
      }
    };
    setTimeout(step, 30);
    return { ok: true, total: job.total };
  }

  function guildIntelState() {
    const job = state.guildIntel || { running: false, rows: [], error: '', done: 0, total: 0 };
    return {
      running: !!job.running,
      rows: job.rows || [],
      error: job.error || '',
      done: job.done || 0,
      total: job.total || 0,
      camp: job.camp || 0,
      startedAt: job.startedAt || 0,
      finishedAt: job.finishedAt || 0,
    };
  }

  /** 读取一个据点里每个成员的三个队战力（KBJA 成员详情，逐个查）。 */
  function guildTeamsStart(camp, stronghold) {
    const cfg = guildConfig();
    if (!cfg || !cfg.memberDetail) {
      return { ok: false, error: '当前游戏版本没有成员详情映射' };
    }
    const intel = state.guildIntel || {};
    const rows = intel.rows || [];
    const campId = Number(camp) || 0;
    const spotId = Number(stronghold) || 0;
    const row = rows.find(function (item) {
      return Number(item.camp) === campId && Number(item.id) === spotId;
    });
    if (!row) return { ok: false, error: '请先查询这个据点' };
    const members = (row.members || []).filter(function (item) { return item && item.id; });
    if (!members.length) return { ok: false, error: '这个据点没有成员' };
    const service = guildFindService(cfg);
    if (!service || typeof service[cfg.memberDetail] !== 'function') {
      return { ok: false, error: '公会战服务还没加载，请先打开一次公会战界面' };
    }
    state.guildTeams = state.guildTeams || { job: null };
    const running = state.guildTeams.job;
    if (running && running.running) {
      if (running.camp === campId && running.id === spotId) {
        return { ok: true, running: true, total: running.total, done: running.done };
      }
      return { ok: false, error: '正在读取其他据点的队伍，请稍等' };
    }

    const job = {
      running: true, camp: campId, id: spotId, done: 0, total: members.length,
      teams: {}, error: '', startedAt: now(),
    };
    state.guildTeams.job = job;
    let index = 0;
    const step = function () {
      if (index >= members.length) {
        job.running = false;
        return;
      }
      const member = members[index];
      index += 1;
      let pending;
      try {
        pending = service[cfg.memberDetail](campId, spotId, member.id, true);
      } catch (cause) {
        job.error = msgOf(cause);
        advance();
        return;
      }
      Promise.resolve(pending).then(function (detail) {
        try {
          const list = detail && detail[cfg.teamList];
          if (Array.isArray(list)) {
            const teams = list.map(function (team, i) {
              const slot = Number(team[cfg.teamSlot]) || (i + 1);
              const power = Number(team[cfg.teamPower]);
              return {
                slot: slot,
                power: Number.isFinite(power) && power > 0 ? Math.trunc(power) : 0,
              };
            }).sort(function (a, b) { return a.slot - b.slot; });
            job.teams[member.id] = teams;
          }
        } catch (_) { /* 单个成员失败不影响其他成员 */ }
        advance();
      }, function (cause) {
        job.error = msgOf(cause);
        advance();
      });
      function advance() {
        job.done += 1;
        setTimeout(step, 80);
      }
    };
    setTimeout(step, 30);
    return { ok: true, total: job.total };
  }

  function guildTeamsState() {
    const box = state.guildTeams || {};
    const job = box.job || null;
    if (!job) return { running: false, camp: 0, id: 0, done: 0, total: 0, teams: {}, error: '' };
    return {
      running: !!job.running,
      camp: job.camp || 0,
      id: job.id || 0,
      done: job.done || 0,
      total: job.total || 0,
      teams: job.teams || {},
      error: job.error || '',
    };
  }

  window.__zzAssist = {
    version: VERSION,
    __stamp: STAMP,
    snapshot,
    heroes: heroList,
    monsters: monsterList,
    monsterProbe,
    monsterCount,
    muteAllMonsters,
    restoreAllMonsters,
    muteState,
    restoreCombatData,
    guildIntelStart,
    guildIntelState,
    guildTeamsStart,
    guildTeamsState,
    stopAll: stopAllFeatures,
    reloadMapNow,
    goldNow,
    pickCoord,
    clickTeleport,
    clickTeleportTrack,
    autoJumpStart: plankStart,
    autoJumpState: plankState,
    autoJumpStop: () => plankStop('已停止'),
    seedDaily: seedRedDay,
    set,
    diagnose,
    // 外部（Python 通过 CDP）直接推进红包扫描：页面定时器被浏览器节流时靠这个兜底。
    // CDP 的 Runtime.evaluate 不走页面定时器，窗口最小化也照常执行。
    __redTick: () => {
      try { tickRed(); } catch (cause) { state.red.reason = '红包异常：' + msgOf(cause); }
      return state.red.enabled ? 1 : 0;
    },
    refresh: () => { state.nextProbeAt = 0; probe(); },
    // 只给自测用：直接塞一次「刚死亡」事件，下一轮扫描就按真实死亡走
    // 「等待 N 秒 → 重进地图」。不碰游戏数据，可以在任何场景里验证整条链路。
    // 自测用：算「确认」按钮的屏幕坐标（不点）
    __findConfirm: () => findConfirmPoint(),
    __fakeDeath: kind => {
      const info = { kind: kind === 'boss' ? 'boss' : 'mob', name: '自测假怪', dead: true };
      state.map.fakeDeaths.push(info);
      return 'fake_' + kind + '_' + now();
    },
  };

  try { loadRedDay(); } catch (_) { /* ignore */ }
  try { bkLoadDay(); } catch (_) { /* ignore */ }
  state.timer = setInterval(() => {
    try { tick(); } catch (_) { /* 定时器里绝不抛出 */ }
  }, TICK_MS);
  // 红包专用定时器：间隔可在界面上改，默认 20ms；开启时才有开销
  resetRedTimer();
  // 复活专用定时器：开启复活后才真正跑，100ms 一次
  resetReviveTimer();
  // 留给下一次注入：新运行时先 clearInterval 掉旧定时器，不然两套一起跑
  window.__zzAssist.__timer = state.timer;
  window.__zzAssist.__redTimer = state.redTimer;
  window.__zzAssist.__reviveTimer = state.reviveTimer;
})();
"""





