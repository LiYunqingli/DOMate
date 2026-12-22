// DOMate 后台服务：与本地服务保持 WebSocket 长连接，接收命令并调度执行。
// 职责划分：
//   - tab.* / nav.* / capture.* / script.* 由这里直接用 chrome.* API 完成；
//   - dom.* / act.* / page.info / log.* 转发给内容脚本（engine.js）执行；
//   - 每次执行前后改写目标标签页标题，让用户/操作者看到「读取中/操作中/执行中」。
'use strict';

const EXT_VERSION = '1.0.0';
const DEFAULTS = { host: '127.0.0.1', port: 8765, token: '', clientId: '' };

let socket = null;
let socketUrl = '';
let labels = {};
let clientId = '';
let connecting = false;
let reconnectTimer = null;
let heartbeatTimer = null;
let tabSyncTimer = null;

// 每个标签页最近一次 dom.outline 的索引归属：idx -> frameId。
// 索引跨 frame 全局编号，点 `click 3` 时靠这张表找到元素所在的 frame。
const idxMaps = new Map();

// frame 探测状态：tabId -> { childIds: number[], slow: boolean }
// slow=true 表示该标签页出现过卡死的 frame，之后不再整体 allFrames 探测，
// 改用后台广播让各 frame 自报家门；标签页导航时整条状态清空。
const frameState = new Map();
// 广播探测的待收集器：reqId -> { tabId, frames, timer, finish }
const frameCollectors = new Map();

// 重连节奏：
//   断线后的头 15 秒（大概率是本地服务刚重启），用 250ms 起步的快重试，
//   这样服务一端口就绪就能立刻连上，用户几乎看不到空窗；
//   超过 15 秒还连不上（服务真的关了），才退到秒级，避免一直空转耗电。
const FAST_WINDOW_MS = 15000;
const FAST_BASE_MS = 250;
const FAST_MAX_MS = 800;
const SLOW_BASE_MS = 1000;
const SLOW_MAX_MS = 5000;

let droppedAt = 0;      // 本次断线的时间戳，0 表示没断过
let attempt = 0;        // 连续失败次数，用于计算退避
let lastClose = null;   // 最近一次断开原因，供状态查询排查

// -------------------------------------------------------------------- 小工具
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function mkError(code, message, hint) {
    const err = new Error(message || code);
    err.code = code;
    if (hint) err.hint = hint;
    return err;
}

function normalizeError(err) {
    if (err && err.code) {
        return { code: err.code, message: err.message || String(err), hint: err.hint };
    }
    const text = err && err.message ? err.message : String(err);
    let code = 'E_BROWSER';
    if (/No tab with id/i.test(text)) code = 'E_NO_TAB';
    else if (/Cannot access|Missing host permission|The extensions gallery/i.test(text)) code = 'E_PERM';
    else if (/timeout|timed out/i.test(text)) code = 'E_TIMEOUT';
    return { code, message: text };
}

function browserName() {
    const ua = navigator.userAgent;
    if (/Edg\//.test(ua)) return 'Edge';
    if (/Chrome\//.test(ua)) return 'Chrome';
    if (/Firefox\//.test(ua)) return 'Firefox';
    return 'Unknown';
}

async function getSettings() {
    const stored = await chrome.storage.local.get(DEFAULTS);
    return Object.assign({}, DEFAULTS, stored);
}

// -------------------------------------------------------------------- 连接管理
function send(message) {
    if (socket && socket.readyState === WebSocket.OPEN) {
        try {
            socket.send(JSON.stringify(message));
            return true;
        } catch (e) {
            return false;
        }
    }
    return false;
}

async function connect() {
    if (connecting) return;
    if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) return;

    // 先占位再 await，避免并发的 kick() 同时开出两个连接
    connecting = true;
    let settings;
    try {
        settings = await getSettings();
    } catch (e) {
        connecting = false;
        scheduleReconnect();
        return;
    }
    clientId = settings.clientId || ('ext-' + Math.random().toString(36).slice(2, 10));
    if (!settings.clientId) await chrome.storage.local.set({ clientId });

    let query = '?kind=extension&v=' + encodeURIComponent(EXT_VERSION);
    if (settings.token) query += '&token=' + encodeURIComponent(settings.token);
    const url = 'ws://' + settings.host + ':' + settings.port + '/ws' + query;
    socketUrl = url;

    let ws;
    try {
        ws = new WebSocket(url);
    } catch (e) {
        connecting = false;
        scheduleReconnect();
        return;
    }
    socket = ws;

    ws.onopen = async () => {
        connecting = false;
        attempt = 0;
        droppedAt = 0;
        setBadge(true);
        const tabs = await allTabs();
        send({
            type: 'hello',
            clientId: clientId,
            kind: 'extension',
            version: EXT_VERSION,
            browser: browserName(),
            ua: navigator.userAgent,
            tabs: tabs
        });
        startHeartbeat();
    };

    ws.onmessage = (event) => {
        let msg;
        try {
            msg = JSON.parse(event.data);
        } catch (e) {
            return;
        }
        if (msg.type === 'welcome') {
            labels = msg.labels || labels;
            return;
        }
        if (msg.type === 'ping') {
            // 服务端主动保活：必须回一条，双方的流量都能让工作线程免于回收
            send({ type: 'pong', t: msg.t });
            return;
        }
        if (msg.type === 'command') {
            handleCommand(msg);
        }
    };

    ws.onerror = () => {
        // 交给 onclose 统一处理重连
    };

    ws.onclose = (event) => {
        if (socket === ws) socket = null;
        connecting = false;
        setBadge(false);
        stopHeartbeat();
        // 只记录「这次断线」的起点，重复失败时不要刷新它，
        // 否则快重试窗口永远不过期，服务真关了也会一直 250ms 打一次。
        if (!droppedAt) droppedAt = Date.now();
        lastClose = {
            at: Date.now(),
            code: event && event.code,
            reason: (event && event.reason) || '',
            url: socketUrl
        };
        scheduleReconnect();
    };
}

function scheduleReconnect() {
    if (reconnectTimer) return;
    const fast = droppedAt > 0 && (Date.now() - droppedAt) < FAST_WINDOW_MS;
    const base = fast ? FAST_BASE_MS : SLOW_BASE_MS;
    const ceiling = fast ? FAST_MAX_MS : SLOW_MAX_MS;
    const delay = Math.min(Math.round(base * Math.pow(1.6, attempt)), ceiling);
    attempt += 1;
    reconnectTimer = setTimeout(() => {
        reconnectTimer = null;
        connect();
    }, delay);
}

// 用户一动（切标签、切窗口、页面加载）就顺便补连一次：
// service worker 被回收后这些事件也会把它唤醒，比等 30 秒一次的闹钟快得多。
function kick() {
    if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) return;
    if (connecting) return;
    if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
    }
    attempt = 0;
    if (!droppedAt) droppedAt = Date.now();
    connect();
}

function disconnect() {
    if (socket) {
        try { socket.close(); } catch (e) { /* 忽略 */ }
        socket = null;
    }
}

function startHeartbeat() {
    stopHeartbeat();
    // 15 秒一次心跳，两个作用：
    //   1. 探测服务是否还活着；
    //   2. Chrome 116+ 规定「WS 收发消息」会重置 Service Worker 的 30 秒空闲计时，
    //      所以只要有这条心跳，工作线程就不会被回收，连接也就不会断。
    heartbeatTimer = setInterval(() => {
        if (!send({ type: 'ping', t: Date.now() })) {
            stopHeartbeat();
            scheduleReconnect();
        }
    }, 15000);
}

function stopHeartbeat() {
    if (heartbeatTimer) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
    }
}

function setBadge(online) {
    try {
        chrome.action.setBadgeText({ text: online ? 'ON' : '' });
        chrome.action.setBadgeBackgroundColor({ color: online ? '#2e9e5b' : '#c0392b' });
        chrome.action.setTitle({ title: online ? 'DOMate 已连接' : 'DOMate 未连接（点击查看设置）' });
    } catch (e) { /* 忽略 */ }
}

// -------------------------------------------------------------------- 标签页
function tabInfo(tab) {
    return {
        id: tab.id,
        index: tab.index,
        windowId: tab.windowId,
        title: tab.title || '',
        url: tab.url || '',
        active: !!tab.active,
        pinned: !!tab.pinned,
        status: tab.status || 'complete',
        groupId: tab.groupId,
        width: tab.width,
        height: tab.height
    };
}

async function allTabs() {
    const tabs = await chrome.tabs.query({});
    tabs.sort((a, b) => (a.windowId - b.windowId) || (a.index - b.index));
    return tabs.map(tabInfo);
}

function scheduleTabSync() {
    if (tabSyncTimer) clearTimeout(tabSyncTimer);
    tabSyncTimer = setTimeout(async () => {
        tabSyncTimer = null;
        if (!socket || socket.readyState !== WebSocket.OPEN) return;
        const tabs = await allTabs();
        send({ type: 'tabs', tabs: tabs });
    }, 250);
}

['onCreated', 'onRemoved', 'onMoved', 'onActivated', 'onAttached', 'onDetached', 'onReplaced']
    .forEach((name) => {
        try { chrome.tabs[name].addListener(() => scheduleTabSync()); } catch (e) { /* 忽略 */ }
    });

chrome.tabs.onRemoved.addListener((tabId) => {
    idxMaps.delete(tabId);
    frameState.delete(tabId);
    debuggerRefs.delete(tabId);
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
    // 页面或 iframe 导航后旧索引全部失效
    if (changeInfo.url || changeInfo.status === 'loading') {
        idxMaps.delete(tabId);
        frameState.delete(tabId);
    }
    if (changeInfo.url || changeInfo.title || changeInfo.status === 'complete') {
        scheduleTabSync();
    }
});

// -------------------------------------------------------------------- 命令执行
function statusKind(action) {
    if (action.indexOf('dom.') === 0 || action === 'page.info' || action.indexOf('log.') === 0) return 'read';
    if (action.indexOf('act.') === 0 || action.indexOf('nav.') === 0 || action.indexOf('capture.') === 0) return 'act';
    if (action.indexOf('script.') === 0) return 'exec';
    return null;
}

function markTitle(tabId, text) {
    if (!text || tabId == null) return;
    try {
        chrome.tabs.sendMessage(tabId, { op: '__title', mode: 'set', text: text }, () => {
            void chrome.runtime.lastError;  // 页面没有内容脚本时忽略
        });
    } catch (e) { /* 忽略 */ }
}

function clearTitle(tabId) {
    if (tabId == null) return;
    try {
        chrome.tabs.sendMessage(tabId, { op: '__title', mode: 'clear' }, () => {
            void chrome.runtime.lastError;
        });
    } catch (e) { /* 忽略 */ }
}

async function handleCommand(msg) {
    const action = msg.action;
    const tabId = msg.tabId;
    const params = msg.params || {};
    if (msg.labels) labels = msg.labels;

    const kind = statusKind(action);
    if (kind) markTitle(tabId, labels[kind]);

    let response;
    try {
        const data = await runAction(action, tabId, params);
        response = { type: 'result', id: msg.id, ok: true, data: data === undefined ? {} : data };
    } catch (err) {
        response = { type: 'result', id: msg.id, ok: false, error: normalizeError(err) };
    }

    // 让用户看到「完成/出错」再恢复原标题
    if (kind) {
        if (!response.ok && tabId != null) markTitle(tabId, labels.err);
        setTimeout(() => clearTitle(tabId), 260);
    }
    send(response);
}

async function runAction(action, tabId, params) {
    if (action.indexOf('tab.') === 0) return tabAction(action, tabId, params);
    if (action === 'frame.list') return listFrames(tabId);
    if (action === 'nav.goto') return navigate(tabId, params.url, params.wait !== false);
    if (action === 'nav.back') return stepHistory(tabId, -1 * (params.steps || 1));
    if (action === 'nav.forward') return stepHistory(tabId, params.steps || 1);
    if (action === 'nav.reload') {
        await chrome.tabs.reload(tabId, { bypassCache: !!params.hard });
        await waitComplete(tabId, 20000);
        return pickTabInfo(tabId);
    }
    if (action === 'capture.screenshot') return screenshot(tabId, params);
    if (action === 'script.inject' || action === 'script.eval') return injectScript(tabId, params);
    if (action === 'page.stop') {
        await pageStop(tabId);
        return { stopped: true };
    }
    return runInPage(tabId, action, params);
}

// -------------------------------------------------------------------- 页面侧执行
function sendToTab(tabId, message, timeout, frameId) {
    timeout = timeout || 20000;
    const target = { frameId: frameId == null ? 0 : frameId };
    return new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
            if (settled) return;
            settled = true;
            reject(mkError('E_TIMEOUT', '页面响应超时（' + timeout + 'ms）', 'timeout'));
        }, timeout);

        try {
            chrome.tabs.sendMessage(tabId, message, target, (resp) => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                const lastError = chrome.runtime.lastError;
                if (lastError) {
                    reject(mkError('E_NO_CONTENT', lastError.message || '页面无响应'));
                    return;
                }
                if (!resp) {
                    reject(mkError('E_NO_CONTENT', '页面无响应'));
                    return;
                }
                if (resp.ok) resolve(resp.data);
                else reject(mkError(
                    (resp.error && resp.error.code) || 'E_SCRIPT',
                    (resp.error && resp.error.message) || '页面执行失败',
                    resp.error && resp.error.hint
                ));
            });
        } catch (err) {
            if (settled) return;
            settled = true;
            clearTimeout(timer);
            reject(normalizeError(err));
        }
    });
}

// -------------------------------------------------------------------- frame 探测与注入
// chrome.scripting.executeScript 没有超时参数：只要目标 frame 的渲染进程卡死、
// 被原生弹窗/同步脚本堵住，或还在加载，allFrames 调用就会一直 pending。
// 旧实现让每个页面命令都先等 allFrames，单个坏 iframe 就能拖死整页所有命令
// （js / dom * / page / key 全部超时）。现在的策略：
//   1. 顶层 frame 永远单独探测并加超时，不依赖任何子 frame；
//   2. 子 frame 整体探测加超时，一旦超时就永久切到「慢页面」模式（直到标签页
//      导航），改走内容脚本自报家门：tabs.sendMessage 不带 frameId 广播，各
//      frame 通过 runtime.sendMessage 返回，后台从 sender.frameId 拿到真实 id。
//      不再重复发起会卡住的 allFrames 调用；
//   3. engine.js / content.js 逐 frame 注入同样加超时，子 frame 失败直接跳过。
const PROBE_TOP_TIMEOUT_MS = 5000;
const PROBE_ALL_TIMEOUT_MS = 1200;
const PROBE_CHILD_TIMEOUT_MS = 1200;
const INJECT_TOP_TIMEOUT_MS = 5000;
const INJECT_CHILD_TIMEOUT_MS = 1500;
const PROBE_WAIT_FRAME_TIMEOUT_MS = 1500;
const BROADCAST_WAIT_MS = 250;

function withTimeout(promise, ms, message) {
    return new Promise((resolve, reject) => {
        let settled = false;
        const timer = setTimeout(() => {
            if (settled) return;
            settled = true;
            reject(mkError('E_TIMEOUT', message || ('操作超时（' + ms + 'ms）'), 'timeout'));
        }, ms);
        Promise.resolve(promise).then(
            (value) => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                resolve(value);
            },
            (err) => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                reject(err);
            }
        );
    });
}

function frameProbeFunc() {
    const el = document.activeElement;
    let bridge = false;
    try {
        const ref = window.__DOMATE_BRIDGE__;
        bridge = !!(ref && typeof ref.alive === 'function' && ref.alive());
    } catch (e) {
        bridge = false;
    }
    return {
        url: location.href,
        title: document.title,
        bridge: bridge,
        engine: !!window.DOMateEngine,
        focus: document.hasFocus(),
        active: !!(el && el !== document.body && el !== document.documentElement)
    };
}

function toFrameEntry(result) {
    const v = (result && result.result) || {};
    return {
        frameId: result.frameId,
        url: v.url || '',
        title: v.title || '',
        bridge: !!v.bridge,
        engine: !!v.engine,
        focus: !!v.focus,
        active: !!v.active
    };
}

async function probeFrame(tabId, frameId, timeoutMs) {
    const results = await withTimeout(
        chrome.scripting.executeScript({
            target: { tabId: tabId, frameIds: [frameId] },
            func: frameProbeFunc
        }),
        timeoutMs,
        '探测 frame ' + frameId + ' 超时（' + timeoutMs + 'ms）'
    );
    const entry = (results || []).find((r) => r.frameId === frameId) || (results || [])[0];
    return entry ? toFrameEntry(entry) : null;
}

// 广播探测：消息不指定 frameId 时 Chrome 会发给标签页内所有 frame，
// 各 frame 的 content.js 收到 __who 后通过 runtime.sendMessage 回报，
// 后台从 sender.frameId 拿到真实 frameId。卡死的 frame 不回包就直接缺席，
// 不会阻塞其它 frame。
function collectFramesByBroadcast(tabId, waitMs) {
    return new Promise((resolve) => {
        const req = 'fp-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
        const frames = new Map();
        let finished = false;
        const finish = () => {
            if (finished) return;
            finished = true;
            const collector = frameCollectors.get(req);
            if (collector) clearTimeout(collector.timer);
            frameCollectors.delete(req);
            resolve(Array.from(frames.values()));
        };
        const timer = setTimeout(finish, waitMs);
        frameCollectors.set(req, { tabId: tabId, frames: frames, timer: timer, finish: finish });
        try {
            chrome.tabs.sendMessage(tabId, { op: '__who', req: req }, () => {
                void chrome.runtime.lastError;  // 部分 frame 没响应属正常
            });
        } catch (err) {
            finish();
        }
    });
}

// 探测标签页内的 frame，并给缺少内容脚本的 frame 补注入。
// 返回 [{frameId, url, title, bridge, engine, focus, active}]，顶层永远排第一。
async function ensureContent(tabId) {
    const frames = await probeFrames(tabId);

    const missing = frames.filter((f) => !f.bridge || !f.engine);
    if (missing.length) {
        const injectInto = (frame, ms) => withTimeout(
            chrome.scripting.executeScript({
                target: { tabId: tabId, frameIds: [frame.frameId] },
                files: ['engine.js', 'content.js']
            }),
            ms,
            '向 frame ' + frame.frameId + ' 注入脚本超时（' + ms + 'ms）'
        ).then(() => {
            frame.bridge = true;
            frame.engine = true;
        });

        const topMissing = missing.find((f) => f.frameId === 0);
        if (topMissing) {
            // 顶层注入失败必须报错，否则后续命令全都无从谈起
            await injectInto(topMissing, INJECT_TOP_TIMEOUT_MS);
        }
        const childMissing = missing.filter((f) => f.frameId !== 0);
        if (childMissing.length) {
            // 子 frame 并行补注入，失败/超时直接跳过，不拖累顶层
            await Promise.all(childMissing.map((f) =>
                injectInto(f, INJECT_CHILD_TIMEOUT_MS).catch(() => {})));
        }
    }
    return frames;
}

async function probeFrames(tabId) {
    let state = frameState.get(tabId);
    if (!state) {
        state = { childIds: [], slow: false };
        frameState.set(tabId, state);
    }

    // 1) 顶层单独探测，必须有结果
    let top;
    try {
        top = await probeFrame(tabId, 0, PROBE_TOP_TIMEOUT_MS);
    } catch (err) {
        const text = (err && err.message) || String(err);
        if (/No tab with id/i.test(text)) throw mkError('E_NO_TAB', '标签页已关闭');
        if (err && err.code === 'E_TIMEOUT') {
            throw mkError('E_TIMEOUT',
                '页面主框架无响应（' + PROBE_TOP_TIMEOUT_MS + 'ms 内未返回）', 'timeout');
        }
        if (/Cannot access|Missing host permission|extensions gallery|cannot be scripted/i.test(text)) {
            throw mkError('E_PERM', '无法在该页面注入脚本（chrome:// 等受限页面）：' + text, 'browser');
        }
        throw err;
    }
    if (!top) throw mkError('E_TIMEOUT', '页面主框架没有返回探测结果', 'timeout');

    // 2) 子 frame：正常页面整体探测一次（快）；慢页面只广播自报家门 + 探测缓存 id
    let children = [];
    if (state.slow) {
        children = await collectFramesByBroadcast(tabId, BROADCAST_WAIT_MS);
        if (!children.length) {
            // 广播没人回（например扩展刚重载，子 frame 还没有新内容脚本）：只探缓存过的 id
            const cached = state.childIds || [];
            if (cached.length) {
                children = (await Promise.all(cached.map((fid) =>
                    probeFrame(tabId, fid, PROBE_CHILD_TIMEOUT_MS).catch(() => null))))
                    .filter(Boolean);
            }
        }
    } else {
        try {
            const results = await withTimeout(
                chrome.scripting.executeScript({
                    target: { tabId: tabId, allFrames: true },
                    func: frameProbeFunc
                }),
                PROBE_ALL_TIMEOUT_MS,
                '探测页面全部 frame 超时（' + PROBE_ALL_TIMEOUT_MS + 'ms）'
            );
            children = (results || []).map(toFrameEntry).filter((f) => f.frameId !== 0);
            state.childIds = children.map((f) => f.frameId);
        } catch (err) {
            // 有 frame 卡死/不可注入：永久切到慢模式（该标签页导航后重置），
            // 改用广播拿仍能响应的子 frame，避免反复发起会挂住的 allFrames 调用
            state.slow = true;
            children = await collectFramesByBroadcast(tabId, BROADCAST_WAIT_MS);
        }
    }
    if (children.length) state.childIds = children.map((f) => f.frameId);

    const frames = [top];
    for (const child of children) {
        if (child.frameId !== 0) frames.push(child);
    }
    return frames;
}

async function listFrames(tabId) {
    const frames = await ensureContent(tabId);
    return {
        frames: frames.map((f) => ({
            frameId: f.frameId,
            url: f.url,
            title: f.title,
            top: f.frameId === 0,
            focus: f.focus
        })),
        count: frames.length
    };
}

// -------------------------------------------------------------------- frame 路由
function frameParam(params) {
    if (!params) return null;
    const v = params.frame;
    if (v === undefined || v === null || v === '') return null;
    return v;
}

// frame 参数：top/main/0 = 顶层；纯数字 = frameId；其它按 URL 子串匹配（优先非顶层）
function resolveFrameSpec(frames, spec) {
    if (spec === null || spec === undefined || spec === '') return 0;
    const text = String(spec).trim();
    if (!text) return 0;
    if (/^(top|main|0)$/i.test(text)) return 0;
    if (/^\d+$/.test(text)) {
        const id = Number(text);
        if (frames.some((f) => f.frameId === id)) return id;
        throw mkError('E_FRAME', '找不到 frame: ' + text + '（用 dom frames 查看可用 frame）', 'frame');
    }
    const needle = text.toLowerCase();
    const hit = frames.find((f) => f.frameId !== 0 && f.url.toLowerCase().indexOf(needle) >= 0)
        || frames.find((f) => f.url.toLowerCase().indexOf(needle) >= 0);
    if (!hit) throw mkError('E_FRAME', '没有匹配的 frame: ' + text, 'frame');
    return hit.frameId;
}

const IDX_SELECTOR_RE = /^\[data-domate-idx="(\d+)"\]$/;

function idxRefOf(selector) {
    if (!selector || selector.by !== 'css' || typeof selector.value !== 'string') return null;
    const m = IDX_SELECTOR_RE.exec(selector.value);
    return m ? m[1] : null;
}

async function resolveFrameId(tabId, action, params, frames) {
    const explicit = frameParam(params);
    if (explicit !== null) return resolveFrameSpec(frames, explicit);

    // 按键发给当前拥有焦点的 frame（焦点在 iframe 里时顶层 activeElement 只是 iframe 元素）。
    // 浏览器窗口没聚焦时 document.hasFocus() 全是 false，此时退而找最深层有 activeElement 的 frame。
    if (action === 'act.key') {
        const focused = frames.find((f) => f.focus);
        if (focused) return focused.frameId;
        let deep = 0;
        for (const f of frames) {
            if (f.active) deep = f.frameId;
        }
        return deep;
    }

    const selector = params && params.selector;
    if (!selector || !selector.value) return 0;

    const idx = idxRefOf(selector);
    if (idx !== null) {
        const map = idxMaps.get(tabId);
        if (map && map.has(idx)) {
            const fid = map.get(idx);
            try {
                const data = await sendToTab(tabId, { op: 'dom.count', params: { selector: selector } }, 5000, fid);
                if (data && Number(data.count) > 0) return fid;
            } catch (e) {
                if (e && e.code === 'E_SELECTOR') throw e;
            }
            map.delete(idx);  // 索引已失效（iframe 导航过）：删掉，走下面的重新探测
        }
    }

    // 选择器探测：顶层优先，依次找第一个匹配数足够（>= index）的 frame
    const need = selector.index ? Number(selector.index) : 1;
    for (const f of frames) {
        try {
            // 顶层给足时间；子 frame 探测超时收紧，避免一个卡死的 iframe 叠加等待
            const probeTimeout = f.frameId === 0 ? 5000 : 2500;
            const data = await sendToTab(tabId, { op: 'dom.count', params: { selector: selector } }, probeTimeout, f.frameId);
            if (data && Number(data.count) >= need) return f.frameId;
        } catch (e) {
            if (e && e.code === 'E_SELECTOR') throw e;
            // 该 frame 不可访问或超时：跳过
        }
    }
    return 0;
}

// 跨 frame 聚合 outline：索引全局连续编号，并记住每个索引属于哪个 frame
async function outlineAcrossFrames(tabId, params, frames, timeout) {
    const max = Number(params.max) > 0 ? Number(params.max) : 300;
    const all = !!params.all;
    const explicit = frameParam(params);
    const targets = explicit !== null
        ? frames.filter((f) => f.frameId === resolveFrameSpec(frames, explicit))
        : frames;
    const items = [];
    const map = new Map();
    let start = 0;
    for (const f of targets) {
        const remain = max - items.length;
        if (remain <= 0) break;
        let data;
        try {
            data = await sendToTab(tabId, {
                op: 'dom.outline',
                params: { max: remain, all: all, idxStart: start }
            }, timeout, f.frameId);
        } catch (e) {
            if (targets.length === 1) throw e;
            continue;
        }
        const list = (data && data.items) || [];
        for (const item of list) {
            items.push(Object.assign({}, item, { frameId: f.frameId, frameUrl: f.url }));
            map.set(String(item.idx), f.frameId);
        }
        start += list.length;
    }
    idxMaps.set(tabId, map);
    return { items: items, count: items.length };
}

// 批量填表：每个字段各自定位所在 frame，按 frame 分组执行
async function fillAcrossFrames(tabId, params, frames, timeout) {
    const fields = params.fields || [];
    const groups = new Map();
    for (const field of fields) {
        let fid = 0;
        try {
            fid = await resolveFrameId(tabId, 'act.fill', { selector: field.selector, frame: params.frame }, frames);
        } catch (e) {
            if (e && e.code === 'E_SELECTOR') throw e;
            fid = 0;
        }
        if (!groups.has(fid)) groups.set(fid, []);
        groups.get(fid).push(field);
    }
    let count = 0;
    const failed = [];
    let lastFrame = 0;
    for (const [fid, list] of groups) {
        const data = await sendToTab(tabId, { op: 'act.fill', params: { fields: list, submit: false } }, timeout, fid);
        count += (data && data.count) || 0;
        for (const item of (data && data.failed) || []) failed.push(item);
        lastFrame = fid;
    }
    if (params.submit) {
        try {
            await sendToTab(tabId, { op: 'act.fill', params: { fields: [], submit: true } }, timeout, lastFrame);
        } catch (e) { /* 提交失败不覆盖已填结果 */ }
    }
    return { count: count, failed: failed };
}

// 跨 frame 等待：任意 frame 命中即算出现；gone 则要求所有 frame 都没有
async function waitAcrossFrames(tabId, params, frames, timeout) {
    const total = Math.max(0.1, Number(params.timeout) || 8) * 1000;
    const interval = Math.max(50, Number(params.interval) || 150);
    const start = Date.now();
    const deadline = start + total;

    if (params.selector) {
        // 先校验选择器语法，避免非法选择器被吞成「等待超时」
        try {
            await sendToTab(tabId, { op: 'dom.count', params: { selector: params.selector } }, 5000, 0);
        } catch (e) {
            if (e && e.code === 'E_SELECTOR') throw e;
        }
    }

    while (true) {
        let hits;
        try {
            hits = await probeWait(tabId, params, frames);
        } catch (e) {
            // 探测失败（页面跳转/受限）：退回顶层引擎等待
            const clean = Object.assign({}, params);
            delete clean.frame;
            return sendToTab(tabId, { op: 'dom.wait', params: clean }, Math.max(20000, total + 2000), 0);
        }
        const matched = hits.filter((h) => h.hit);
        const ok = params.gone ? matched.length === 0 : matched.length > 0;
        if (ok) {
            const data = { found: true, elapsed: Date.now() - start };
            if (matched.length) data.frameId = matched[0].frameId;
            return data;
        }
        if (Date.now() >= deadline) return { found: false, elapsed: Date.now() - start };
        await sleep(Math.min(interval, Math.max(0, deadline - Date.now())));
    }
}

async function probeWait(tabId, params, frames) {
    const selector = params.selector || null;
    const text = params.text == null ? null : String(params.text);
    const targets = (frames && frames.length) ? frames : [{ frameId: 0 }];
    const results = await Promise.all(targets.map(async (frame) => {
        try {
            const out = await withTimeout(
                chrome.scripting.executeScript({
                    target: { tabId: tabId, frameIds: [frame.frameId] },
                    args: [selector, text],
                    func: async function (sel, needle) {
                        try {
                            if (sel) {
                                if (!window.DOMateEngine) return false;
                                const r = await window.DOMateEngine.run('dom.count', { selector: sel });
                                return !!(r && r.count > 0);
                            }
                            const body = document.body || document.documentElement;
                            const raw = body ? (body.innerText != null ? body.innerText : body.textContent) : '';
                            const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
                            return norm(raw).indexOf(norm(needle)) >= 0;
                        } catch (e) {
                            return false;
                        }
                    }
                }),
                PROBE_WAIT_FRAME_TIMEOUT_MS,
                '等待探测 frame ' + frame.frameId + ' 超时'
            );
            const entry = (out || []).find((r) => r.frameId === frame.frameId) || (out || [])[0];
            return { frameId: frame.frameId, hit: !!(entry && entry.result) };
        } catch (e) {
            return { frameId: frame.frameId, hit: false };
        }
    }));
    return results;
}

async function runInPage(tabId, action, params) {
    params = params || {};
    const frames = await ensureContent(tabId);
    const timeout = Math.max(20000, (params.timeout || 0) * 1000 + 2000);

    if (action === 'dom.outline') return outlineAcrossFrames(tabId, params, frames, timeout);
    if (action === 'act.fill') return fillAcrossFrames(tabId, params, frames, timeout);
    if (action === 'dom.wait' && frameParam(params) === null) {
        return waitAcrossFrames(tabId, params, frames, timeout);
    }

    const frameId = await resolveFrameId(tabId, action, params, frames);
    const clean = Object.assign({}, params);
    delete clean.frame;
    const data = await sendToTab(tabId, { op: action, params: clean }, timeout, frameId);
    // 点击/输入可能触发跳转，等页面稳定下来再回包，避免后续命令打到旧页面
    if ((action === 'act.click' || action === 'act.type') && params.waitNav) {
        await waitComplete(tabId, 20000);
    }
    if (data && typeof data === 'object' && !Array.isArray(data)) {
        const frame = frames.find((f) => f.frameId === frameId);
        data.frame = { frameId: frameId, url: frame ? frame.url : '' };
    }
    return data;
}

async function pageStop(tabId) {
    try {
        await sendToTab(tabId, { op: 'page.stop' }, 3000, 0);
    } catch (e) {
        await chrome.tabs.reload(tabId);
    }
}

// -------------------------------------------------------------------- 脚本注入
async function injectScript(tabId, params) {
    const source = String(params.code || '');
    if (!source.trim()) throw mkError('E_USAGE', '脚本内容为空');
    const world = params.world === 'ISOLATED' ? 'ISOLATED' : 'MAIN';
    const frames = await ensureContent(tabId);
    const frameId = resolveFrameSpec(frames, frameParam(params));

    const limitSec = Number(params.timeout) > 0 ? Number(params.timeout) : 20;
    const execTimeout = Math.max(3000, limitSec * 1000);
    const results = await withTimeout(chrome.scripting.executeScript({
        target: { tabId: tabId, frameIds: [frameId] },
        world: world,
        args: [source],
        func: function (code) {
            function ser(value) {
                const type = typeof value;
                if (value === null || value === undefined) return { type: 'null', value: null };
                if (type === 'function') return { type: type, value: '[Function]' };
                if (type !== 'object') {
                    if (type === 'bigint' || type === 'symbol') return { type: type, value: String(value) };
                    return { type: type, value: value };
                }
                if (typeof Node !== 'undefined' && value instanceof Node) {
                    return {
                        type: 'node',
                        value: value.nodeType === 1 ? value.outerHTML.slice(0, 2000) : String(value.textContent || '')
                    };
                }
                try {
                    const seen = [];
                    const json = JSON.stringify(value, (k, v) => {
                        if (typeof v === 'object' && v !== null) {
                            if (seen.indexOf(v) >= 0) return '[Circular]';
                            seen.push(v);
                            if (typeof Node !== 'undefined' && v instanceof Node) {
                                return v.nodeType === 1 ? v.outerHTML.slice(0, 500) : String(v.textContent || '');
                            }
                        }
                        if (typeof v === 'function') return '[Function]';
                        return v;
                    });
                    return { type: Array.isArray(value) ? 'array' : 'object', value: JSON.parse(json) };
                } catch (e) {
                    return { type: 'object', value: String(value) };
                }
            }

            try {
                // 间接 eval：在全局作用域执行，可访问页面变量
                const result = (0, eval)(code);
                const packed = ser(result);
                return { ok: true, value: packed.value, type: packed.type };
            } catch (e) {
                return { ok: false, error: { code: 'E_SCRIPT', message: String((e && e.message) || e) } };
            }
        }
    }), execTimeout, '页面脚本执行超时（' + execTimeout + 'ms，frame ' + frameId + ' 无响应）');

    const entry = (results || []).find((r) => r.frameId === frameId) || (results && results[0]);
    const result = entry && entry.result;
    if (!result) throw mkError('E_SCRIPT', '脚本没有返回结果');
    if (!result.ok) throw mkError(result.error.code || 'E_SCRIPT', result.error.message);
    const frame = frames.find((f) => f.frameId === frameId);
    return { value: result.value, type: result.type, frame: { frameId: frameId, url: frame ? frame.url : '' } };
}

// -------------------------------------------------------------------- 标签页动作
async function pickTabInfo(tabId) {
    const tab = await chrome.tabs.get(tabId);
    return { url: tab.url, title: tab.title, status: tab.status, tab: tabInfo(tab) };
}

async function tabAction(action, tabId, params) {
    if (action === 'tab.list') {
        return { tabs: await allTabs() };
    }

    if (action === 'tab.current') {
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (!tab) throw mkError('E_NO_TAB', '没有活动标签页');
        return { tab: tabInfo(tab) };
    }

    if (action === 'tab.new') {
        let url = params.url || 'about:blank';
        if (/^[\w.-]+\.[a-z]{2,}/i.test(url)) url = 'https://' + url;
        const createProps = {
            url: url,
            active: params.active !== false,
            pinned: !!params.pinned
        };
        const tab = await chrome.tabs.create(createProps);
        if (params.newWindow) {
            await chrome.windows.create({ tabId: tab.id });
        }
        const info = tabInfo(tab);
        if (params.active !== false) {
            try { await chrome.windows.update(tab.windowId, { focused: true }); } catch (e) { /* 忽略 */ }
        }
        return { tab: info };
    }

    if (action === 'tab.close') {
        let ids = (params.ids || []).filter((n) => typeof n === 'number');
        if (params.others) {
            const tabs = await chrome.tabs.query({});
            const keep = tabId != null ? tabId : (tabs.find((t) => t.active) || {}).id;
            ids = tabs.filter((t) => t.id !== keep).map((t) => t.id);
        } else if (params.right) {
            const target = await chrome.tabs.get(tabId);
            const tabs = await chrome.tabs.query({ windowId: target.windowId });
            ids = tabs.filter((t) => t.index > target.index).map((t) => t.id);
        } else if (!ids.length) {
            if (tabId == null) throw mkError('E_NO_TAB', '没有指定要关闭的标签页');
            ids = [tabId];
        }
        if (ids.length) await chrome.tabs.remove(ids);
        return { closed: ids, count: ids.length };
    }

    if (action === 'tab.activate') {
        const tab = await chrome.tabs.update(tabId, { active: true });
        try {
            await chrome.windows.update(tab.windowId, { focused: true });
        } catch (e) { /* 忽略 */ }
        return { tab: tabInfo(tab) };
    }

    if (action === 'tab.title') {
        const title = String(params.title || '');
        await ensureContent(tabId);
        try {
            await sendToTab(tabId, { op: '__title', mode: 'force', text: title }, 3000);
        } catch (e) { /* 受限页面改不了标题，忽略 */ }
        scheduleTabSync();
        return { title: title, tabId: tabId };
    }

    if (action === 'tab.reload') {
        await chrome.tabs.reload(tabId, { bypassCache: !!params.hard });
        const info = await waitComplete(tabId, 20000);
        return { url: info.url, title: info.title, status: info.status };
    }

    if (action === 'tab.stop') {
        await pageStop(tabId);
        return { stopped: true };
    }

    throw mkError('E_UNSUPPORTED', '不支持的标签页动作: ' + action);
}

// -------------------------------------------------------------------- 导航
async function waitComplete(tabId, timeout) {
    const start = Date.now();
    await sleep(120);  // 给 chrome 一点时间把 status 切成 loading
    while (Date.now() - start < timeout) {
        let tab = null;
        try {
            tab = await chrome.tabs.get(tabId);
        } catch (e) {
            throw mkError('E_NO_TAB', '标签页已关闭');
        }
        if (tab.status === 'complete') return tab;
        await sleep(160);
    }
    return chrome.tabs.get(tabId);
}

async function navigate(tabId, url, wait) {
    if (!url) throw mkError('E_USAGE', '缺少 url');
    if (!/^[a-z][a-z0-9+.-]*:/i.test(url)) url = 'https://' + url;
    await chrome.tabs.update(tabId, { url: url });
    const tab = wait === false ? await chrome.tabs.get(tabId) : await waitComplete(tabId, 25000);
    return { url: tab.url, title: tab.title || '', status: tab.status };
}

async function stepHistory(tabId, steps) {
    const forward = steps > 0;
    const count = Math.abs(steps);
    for (let i = 0; i < count; i++) {
        try {
            if (forward) await chrome.tabs.goForward(tabId);
            else await chrome.tabs.goBack(tabId);
        } catch (e) {
            break;
        }
        await sleep(200);
    }
    const tab = await waitComplete(tabId, 15000);
    return { url: tab.url, title: tab.title || '', status: tab.status };
}

// -------------------------------------------------------------------- 截图
// 后台静默截图：通过 CDP（chrome.debugger）的 Page.captureScreenshot 直接向
// 目标标签页的渲染进程取图。
// 和旧的 chrome.tabs.captureVisibleTab 相比：
//   - 不需要把标签页切到前台，不抢焦点，不改变当前活动标签页；
//   - 窗口最小化、被其它窗口遮挡、浏览器不是全屏都能截；
//   - 目标页在后台也可以截。
// 旧的 captureVisibleTab 只能截「某窗口当前活动标签页的可见区域」，
// 所以以前必须先激活目标标签页再切回去，会闪屏、抢焦点，窗口最小化时直接失败。
const debuggerRefs = new Map();  // tabId -> 当前持有调试会话的并发数

function errText(err) {
    return (err && err.message) ? err.message : String(err);
}

async function acquireDebugger(tabId) {
    const count = debuggerRefs.get(tabId) || 0;
    if (count > 0) {
        debuggerRefs.set(tabId, count + 1);
        return;
    }
    let attached = false;
    try {
        await chrome.debugger.attach({ tabId: tabId }, '1.3');
        attached = true;
    } catch (err) {
        if (/already attached/i.test(errText(err))) {
            // 可能是上次异常中断遗留的自家会话：先解绑再重挂一次。
            // 如果是 DevTools 或别的扩展占着，detach 会失败，下面的 attach 也会失败。
            try {
                await chrome.debugger.detach({ tabId: tabId });
                await chrome.debugger.attach({ tabId: tabId }, '1.3');
                attached = true;
            } catch (e2) {
                throw mkError('E_CAPTURE',
                    '无法后台截图：标签页正被 DevTools 或其它调试器占用，请关闭后重试（' + errText(e2) + '）');
            }
        } else {
            throw mkError('E_CAPTURE', '无法后台截图：' + errText(err));
        }
    }
    if (attached) debuggerRefs.set(tabId, 1);
}

async function releaseDebugger(tabId) {
    const count = debuggerRefs.get(tabId) || 0;
    if (count > 1) {
        debuggerRefs.set(tabId, count - 1);
        return;
    }
    debuggerRefs.delete(tabId);
    try { await chrome.debugger.detach({ tabId: tabId }); } catch (e) { /* 已断开，忽略 */ }
}

async function screenshot(tabId, params) {
    const format = params.format === 'jpeg' ? 'jpeg' : 'png';
    const quality = Math.min(100, Math.max(10, Number(params.quality) || 85));
    const tab = await chrome.tabs.get(tabId);
    if (tab.discarded) {
        throw mkError('E_CAPTURE', '标签页已被浏览器休眠，先 reload 再截图');
    }

    await acquireDebugger(tabId);
    try {
        const options = { format: format, fromSurface: true, captureBeyondViewport: false };
        if (format === 'jpeg') options.quality = quality;

        let shot;
        try {
            shot = await chrome.debugger.sendCommand({ tabId: tabId }, 'Page.captureScreenshot', options);
        } catch (err) {
            const text = errText(err);
            // 调试会话被中途断开时重试也没用，直接报清楚
            if (/not attached|detached|target closed|canceled/i.test(text)) throw err;
            // 后台标签页偶发首帧未就绪：等一下再截一次
            await sleep(120);
            shot = await chrome.debugger.sendCommand({ tabId: tabId }, 'Page.captureScreenshot', options);
        }
        if (!shot || !shot.data) throw mkError('E_CAPTURE', '插件未取到图像数据');

        // 视口尺寸取自页面布局指标；取不到再退回标签页尺寸
        let viewport = { w: tab.width, h: tab.height };
        try {
            const metrics = await chrome.debugger.sendCommand({ tabId: tabId }, 'Page.getLayoutMetrics', {});
            const vp = (metrics && (metrics.cssVisualViewport || metrics.visualViewport)) || null;
            if (vp && vp.clientWidth && vp.clientHeight) {
                viewport = { w: Math.round(vp.clientWidth), h: Math.round(vp.clientHeight) };
            }
        } catch (e) { /* 忽略，使用兜底尺寸 */ }

        return {
            image: 'data:image/' + format + ';base64,' + shot.data,
            viewport: viewport,
            format: format
        };
    } catch (err) {
        if (err && err.code) throw err;
        throw mkError('E_CAPTURE', '截图失败：' + errText(err));
    } finally {
        await releaseDebugger(tabId);
    }
}

// 调试会话被外部断开（用户取消提示条、DevTools 接管、标签页关闭）时清掉引用计数
try {
    chrome.debugger.onDetach.addListener((source) => {
        if (source && source.tabId != null) debuggerRefs.delete(source.tabId);
    });
} catch (e) { /* 忽略 */ }

// -------------------------------------------------------------------- 生命周期
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg && msg.type === 'domate-frame-probe') {
        const collector = msg.req ? frameCollectors.get(msg.req) : null;
        if (collector && sender && sender.tab && sender.tab.id === collector.tabId
            && sender.frameId != null && sender.frameId !== 0
            && !collector.frames.has(sender.frameId)) {
            const info = msg.info || {};
            collector.frames.set(sender.frameId, {
                frameId: sender.frameId,
                url: info.url || '',
                title: info.title || '',
                bridge: !!info.bridge,
                engine: !!info.engine,
                focus: !!info.focus,
                active: !!info.active
            });
        }
        return false;
    }
    if (!msg || msg.type !== 'domate-control') return false;
    if (msg.action === 'reconnect') {
        disconnect();
        droppedAt = Date.now();
        attempt = 0;
        setTimeout(kick, 50);
        sendResponse({ ok: true });
        return false;
    }
    if (msg.action === 'status') {
        sendResponse({
            ok: true,
            data: {
                connected: !!(socket && socket.readyState === WebSocket.OPEN),
                url: socketUrl,
                labels: labels,
                clientId: clientId,
                version: EXT_VERSION,
                attempts: attempt,
                lastClose: lastClose
            }
        });
        return false;
    }
    return false;
});

chrome.runtime.onStartup.addListener(() => kick());
chrome.runtime.onInstalled.addListener(() => kick());
chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;
    if (changes.host || changes.port || changes.token) {
        disconnect();
        droppedAt = Date.now();
        attempt = 0;
        setTimeout(kick, 50);
    }
});

// 事件驱动补连：普通用户操作就能把断开的连接立刻接回来
['onActivated', 'onCreated', 'onRemoved', 'onMoved'].forEach((name) => {
    try { chrome.tabs[name].addListener(() => kick()); } catch (e) { /* 忽略 */ }
});
try {
    chrome.windows.onFocusChanged.addListener(() => kick());
} catch (e) { /* 忽略 */ }
try {
    if (chrome.idle && chrome.idle.onStateChanged) {
        chrome.idle.onStateChanged.addListener((state) => {
            if (state === 'active') kick();
        });
    }
} catch (e) { /* 没申请 idle 权限时忽略 */ }

// MV3 的 service worker 会被回收，用定时任务兜底：即使没有用户操作，
// 最多 30 秒（Chrome 120+；更低版本为 1 分钟）也会被唤醒补连一次。
try {
    chrome.alarms.create('domate-keepalive', { periodInMinutes: 0.5 });
    chrome.alarms.onAlarm.addListener((alarm) => {
        if (alarm.name === 'domate-keepalive') kick();
    });
} catch (e) { /* 忽略 */ }

kick();
