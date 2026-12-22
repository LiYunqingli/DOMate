// background.js frame 探测回归测试：模拟 Chrome API，验证某个 iframe 卡死时
// allFrames 注入永远不返回，也不会拖死顶层页面命令。
// 运行：node tests/bg_frame_probe.js
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const BG_PATH = path.resolve(__dirname, '..', 'extension', 'background.js');
const SOURCE = fs.readFileSync(BG_PATH, 'utf8');

const TAB_ID = 999;
const TAB_URL = 'https://mooc1.chaoxing.com/mooc-ans/mooc2/work/dowork?workId=59715789';
const TAB_TITLE = '作业24';

function makeBackground(opts) {
    const options = Object.assign({ hangAllFrames: true, childResponds: true }, opts || {});
    const executeCalls = [];
    const listeners = {
        tabs: {},
        runtime: [],
        storage: [],
        windows: [],
        alarms: [],
        debugger: []
    };
    const pending = {};
    const sent = [];
    let seq = 0;

    function probeValue(frameId) {
        if (frameId === 0) {
            return {
                url: TAB_URL,
                title: TAB_TITLE,
                bridge: true,
                engine: true,
                focus: true,
                active: false
            };
        }
        return {
            url: 'https://mooc1.chaoxing.com/mooc-ans/ueditor/dialogs/attachment',
            title: 'UEditor',
            bridge: true,
            engine: true,
            focus: false,
            active: false
        };
    }

    class FakeWebSocket {
        constructor(url) {
            this.url = url;
            this.readyState = 0;
            this.sent = [];
            FakeWebSocket.last = this;
        }
        send(data) {
            this.sent.push(data);
            sent.push(data);
            let msg;
            try { msg = JSON.parse(data); } catch (e) { return; }
            if (msg.type === 'result' && pending[msg.id]) {
                const resolve = pending[msg.id];
                delete pending[msg.id];
                resolve(msg);
            }
        }
        close() { this.readyState = 3; }
    }
    FakeWebSocket.CONNECTING = 0;
    FakeWebSocket.OPEN = 1;
    FakeWebSocket.CLOSING = 2;
    FakeWebSocket.CLOSED = 3;

    function addListener(group, name) {
        return (fn) => {
            if (!listeners[group][name]) listeners[group][name] = [];
            listeners[group][name].push(fn);
        };
    }
    function tabsEvent(name) {
        return { addListener: (fn) => addListener('tabs', name)(fn) };
    }

    const chrome = {
        storage: {
            local: {
                get: () => Promise.resolve({ host: '127.0.0.1', port: 8765, token: '', clientId: 'ext-test' }),
                set: () => Promise.resolve()
            },
            onChanged: { addListener: (fn) => listeners.storage.push(fn) }
        },
        action: {
            setBadgeText: () => {},
            setBadgeBackgroundColor: () => {},
            setTitle: () => {}
        },
        tabs: {
            query: () => Promise.resolve([{
                id: TAB_ID, index: 0, windowId: 1, title: TAB_TITLE, url: TAB_URL,
                active: true, pinned: false, status: 'complete', groupId: -1, width: 1280, height: 800
            }]),
            get: (id) => Promise.resolve({
                id: id, index: 0, windowId: 1, title: TAB_TITLE, url: TAB_URL,
                active: true, pinned: false, status: 'complete', groupId: -1, width: 1280, height: 800
            }),
            sendMessage: (tabId, message, optionsOrCb, maybeCb) => {
                const cb = typeof optionsOrCb === 'function' ? optionsOrCb : maybeCb;
                if (message && message.op === '__who') {
                    if (options.childResponds) {
                        setTimeout(() => {
                            for (const fn of listeners.runtime) {
                                fn(
                                    { type: 'domate-frame-probe', req: message.req, info: probeValue(7) },
                                    { tab: { id: tabId }, frameId: 7 },
                                    () => {}
                                );
                            }
                        }, 5);
                    }
                    if (cb) setTimeout(() => cb(undefined), 8);
                    return;
                }
                if (message && message.op === '__title') {
                    if (cb) cb({ ok: true, data: {} });
                    return;
                }
                if (cb) {
                    setTimeout(() => {
                        if (message && message.op === 'dom.text') {
                            cb({ ok: true, data: { text: '作答文本', length: 4 } });
                        } else {
                            cb({ ok: true, data: {} });
                        }
                    }, 5);
                }
            },
            onCreated: tabsEvent('onCreated'),
            onRemoved: tabsEvent('onRemoved'),
            onMoved: tabsEvent('onMoved'),
            onActivated: tabsEvent('onActivated'),
            onAttached: tabsEvent('onAttached'),
            onDetached: tabsEvent('onDetached'),
            onReplaced: tabsEvent('onReplaced'),
            onUpdated: tabsEvent('onUpdated')
        },
        windows: {
            update: () => Promise.resolve(),
            onFocusChanged: { addListener: (fn) => listeners.windows.push(fn) }
        },
        runtime: {
            lastError: null,
            onMessage: { addListener: (fn) => listeners.runtime.push(fn) },
            onStartup: { addListener: () => {} },
            onInstalled: { addListener: () => {} }
        },
        alarms: {
            create: () => {},
            onAlarm: { addListener: (fn) => listeners.alarms.push(fn) }
        },
        debugger: {
            attach: () => Promise.resolve(),
            detach: () => Promise.resolve(),
            sendCommand: () => Promise.resolve({}),
            onDetach: { addListener: (fn) => listeners.debugger.push(fn) }
        },
        scripting: {
            executeScript: (injection) => {
                executeCalls.push(injection);
                const target = injection.target || {};
                if (target.allFrames) {
                    if (options.hangAllFrames) return new Promise(() => {});
                    return Promise.resolve([
                        { frameId: 0, result: probeValue(0) },
                        { frameId: 7, result: probeValue(7) }
                    ]);
                }
                const ids = target.frameIds || [];
                if (injection.files) {
                    return Promise.resolve(ids.map((id) => ({ frameId: id })));
                }
                if (injection.func && !('args' in injection)) {
                    return Promise.resolve(ids.map((id) => ({ frameId: id, result: probeValue(id) })));
                }
                // js 执行 / dom.wait 探测
                if ('args' in injection) {
                    if (injection.args.length === 1) {
                        return Promise.resolve(ids.map((id) => ({
                            frameId: id,
                            result: { ok: true, value: TAB_TITLE, type: 'string' }
                        })));
                    }
                    return Promise.resolve(ids.map((id) => ({ frameId: id, result: true })));
                }
                return Promise.resolve(ids.map((id) => ({ frameId: id })));
            }
        }
    };

    const context = {
        chrome: chrome,
        WebSocket: FakeWebSocket,
        navigator: { userAgent: 'Mozilla/5.0 Chrome/131.0.0.0 Safari/537.36' },
        console: console,
        setTimeout: setTimeout,
        clearTimeout: clearTimeout,
        setInterval: setInterval,
        clearInterval: clearInterval,
        Promise: Promise,
        Date: Date,
        Math: Math,
        JSON: JSON,
        Object: Object,
        Array: Array,
        Map: Map,
        Number: Number,
        String: String,
        Error: Error,
        RegExp: RegExp
    };
    vm.createContext(context);
    vm.runInContext(SOURCE, context, { filename: 'background.js' });

    function connect() {
        return new Promise((resolve) => {
            const deadline = Date.now() + 1000;
            (function waitWs() {
                const ws = FakeWebSocket.last;
                if (ws) {
                    ws.readyState = 1;
                    Promise.resolve(ws.onopen()).then(() => resolve(ws));
                    return;
                }
                if (Date.now() > deadline) throw new Error('fake WebSocket not created');
                setTimeout(waitWs, 5);
            })();
        });
    }

    function command(action, params) {
        return new Promise((resolve, reject) => {
            const id = 'cmd-' + (++seq);
            pending[id] = resolve;
            const ws = FakeWebSocket.last;
            setTimeout(() => {
                ws.onmessage({
                    data: JSON.stringify({
                        type: 'command',
                        id: id,
                        action: action,
                        tabId: TAB_ID,
                        params: params || {}
                    })
                });
            }, 1);
            setTimeout(() => {
                if (pending[id]) {
                    delete pending[id];
                    reject(new Error('command ' + action + ' did not finish in 15s'));
                }
            }, 15000);
        });
    }

    return {
        connect: connect,
        command: command,
        executeCalls: executeCalls,
        sent: sent
    };
}

function check(cond, name, detail) {
    if (!cond) {
        console.error('FAIL  ' + name + (detail ? '  ' + JSON.stringify(detail) : ''));
        process.exitCode = 1;
        return;
    }
    console.log('PASS  ' + name);
}

(async () => {
    // 场景 1：页面里某个 iframe 卡死，allFrames 探测永远不 resolve
    const bg = makeBackground({ hangAllFrames: true, childResponds: true });
    await bg.connect();

    let t0 = Date.now();
    let res = await bg.command('script.inject', { code: 'document.title', world: 'MAIN' });
    let elapsed = Date.now() - t0;
    check(res.ok === true && res.data && res.data.value === TAB_TITLE,
        'allFrames 卡死时 js 仍能拿到顶层结果', res);
    check(elapsed < 3000, 'js 在探测超时上限内返回（' + elapsed + 'ms）');
    const probeCalls = bg.executeCalls.filter((c) => !c.target.frameIds && c.target.allFrames);
    check(probeCalls.length === 1, '首次命令只尝试一次 allFrames 探测');
    const jsCalls = bg.executeCalls.filter((c) => c.target.frameIds && c.target.frameIds[0] === 0 && c.world === 'MAIN');
    check(jsCalls.length === 1, 'js 实际只在顶层 frame 0 执行');

    // 场景 2：慢模式下不再整体探测，改用广播；frame 7 通过广播自报家门
    t0 = Date.now();
    res = await bg.command('frame.list', {});
    elapsed = Date.now() - t0;
    check(res.ok === true && res.data.count === 2 && res.data.frames[0].top === true,
        '慢模式下 broadcast 仍能发现可响应的子 frame', res);
    check(res.data.frames.some((f) => f.frameId === 7),
        '包括 UEditor iframe（frameId 7）', res.data.frames);
    check(elapsed < 800, '慢模式命令不再等 allFrames（' + elapsed + 'ms）');
    const allFramesProbeCount = bg.executeCalls
        .filter((c) => !c.target.frameIds && c.target.allFrames).length;
    check(allFramesProbeCount === 1, '慢模式下没有再次触发 allFrames 探测');

    // 场景 3：dom.text 走 content script 通道，同样不受影响
    t0 = Date.now();
    res = await bg.command('dom.text', {});
    elapsed = Date.now() - t0;
    check(res.ok === true && res.data.text === '作答文本', 'dom.text 正常返回', res);
    check(elapsed < 800, 'dom.text 不等待卡死 iframe（' + elapsed + 'ms）');

    // 场景 4：所有 iframe 都不回包（彻底卡死的页面）
    const bg2 = makeBackground({ hangAllFrames: true, childResponds: false });
    await bg2.connect();
    t0 = Date.now();
    res = await bg2.command('script.inject', { code: '1+1', world: 'MAIN' });
    elapsed = Date.now() - t0;
    check(res.ok === true && res.data.value === TAB_TITLE,
        '所有 iframe 都无响应时顶层 js 依然成功', res);
    check(elapsed < 3000, '无子 frame 响应也在超时上限内返回（' + elapsed + 'ms）');
    res = await bg2.command('frame.list', {});
    check(res.ok === true && res.data.count === 1 && res.data.frames[0].frameId === 0,
        '无响应的子 frame 被跳过，只列出顶层', res.data);

    // 场景 5：正常页面，allFrames 正常返回
    const bg3 = makeBackground({ hangAllFrames: false, childResponds: false });
    await bg3.connect();
    t0 = Date.now();
    res = await bg3.command('frame.list', {});
    elapsed = Date.now() - t0;
    check(res.ok === true && res.data.count === 2 && elapsed < 500,
        '正常页面 allFrames 探测直接列出全部 frame（' + elapsed + 'ms）', res.data);

    console.log(process.exitCode ? 'FRAME PROBE TESTS FAILED' : 'FRAME PROBE TESTS OK');
    process.exit(process.exitCode || 0);
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
