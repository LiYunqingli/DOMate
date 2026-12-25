# DOMate 通讯协议

终端与浏览器插件之间的协议很小：一条 WebSocket 长连接 + JSON 消息。
自己写客户端（比如用 Node/Python 直接驱动浏览器）时照着这份文档实现即可。

## 1. 传输

| 通道 | 端点 | 用途 |
| --- | --- | --- |
| WebSocket | `ws://127.0.0.1:8765/ws?kind=extension&v=1.0.0` | 插件主通道 |
| HTTP 长轮询 | `POST /register` → `GET /poll?cid=...&timeout=25` → `POST /result` | 备用通道（脚本/调试） |
| HTTP RPC | `POST /rpc` | 终端把命令交给服务并同步等结果 |

鉴权：`config.json` 的 `server.token` 非空时，HTTP 请求需带 `X-DOMate-Token` 头；
WebSocket 因为浏览器构造器不支持自定义头，改用查询参数 `&token=xxx`。

## 2. WebSocket 消息

### 2.1 客户端 → 服务：握手

连接建立后第一条消息必须是 `hello`：

```json
{
  "type": "hello",
  "clientId": "ext-ab12cd34",
  "kind": "extension",
  "version": "1.0.0",
  "browser": "Chrome",
  "tabs": [
    { "id": 101, "index": 0, "windowId": 1, "title": "首页",
      "url": "https://example.com/", "active": true, "pinned": false, "status": "complete" }
  ]
}
```

### 2.2 服务 → 客户端：欢迎

```json
{
  "type": "welcome",
  "clientId": "ext-ab12cd34",
  "labels": { "read": "读取中", "act": "操作中", "exec": "执行中", "ok": "完成", "err": "出错" },
  "server": { "version": "1.0.0", "port": 8765 }
}
```

`labels` 是标题栏状态文案，由终端语言决定，客户端不要硬编码。

### 2.3 服务 → 客户端：命令

```json
{
  "type": "command",
  "id": "c1a2b3c4d5e6",
  "action": "act.click",
  "tabId": 101,
  "params": { "selector": { "by": "text", "value": "登录", "index": null } },
  "labels": { "read": "读取中", "act": "操作中", "exec": "执行中" },
  "timeout": 30
}
```

### 2.4 客户端 → 服务：结果

成功：

```json
{ "type": "result", "id": "c1a2b3c4d5e6", "ok": true, "data": { "tag": "button", "text": "登录" } }
```

失败：

```json
{ "type": "result", "id": "c1a2b3c4d5e6", "ok": false,
  "error": { "code": "E_ELEMENT", "message": "元素不可见", "hint": "selector" } }
```

### 2.5 其它消息

| 消息 | 方向 | 说明 |
| --- | --- | --- |
| `{"type":"tabs","tabs":[...]}` | 客户端 → 服务 | 全量标签页快照，服务端整体替换 |
| `{"type":"tab_update","tab":{...}}` | 客户端 → 服务 | 单个标签页更新 |
| `{"type":"tab_removed","tabId":101}` | 客户端 → 服务 | 标签页关闭 |
| `{"type":"ping","t":123}` | 双向 | 心跳，收到后回 `{"type":"pong","t":123}` |
| `{"type":"pong","t":123}` | 双向 | 心跳应答，收到即视为链路存活 |

服务端每 `server.keepalive_seconds`（默认 15 秒）没读到消息就主动发一次 ping：既发 WebSocket
协议层 ping，也发一条 JSON ping。协议层 ping 用于探活，JSON ping 用于让浏览器侧的消息流
保持活跃——Chrome 116 起，Service Worker 里的 WebSocket 收发消息会重置 30 秒空闲计时，
所以这条心跳同时也是「防止插件被浏览器回收」的保活信号。

**判死依据是「多久没收到任何字节」，不是「多少次读超时」。** 读超时只说明这一轮没消息：
MV3 的 Service Worker 被浏览器节流时 pong 可能晚到几十秒，而 TCP 一直是通的。默认阈值是
`max(keepalive_seconds × 4, 30)` 秒（约 60 秒），可用 `server.silence_seconds` 覆盖。
只有真正收不到任何字节（休眠唤醒、换网、NAT 超时这类僵死连接）才会被断开。

客户端断线后应尽快重连：建议 250ms 起步、上限 800ms、持续 15 秒，之后退到秒级。
服务端在派发命令时如果没有任何客户端，会等 `command.connect_wait`（默认 3.5 秒）
再返回 `E_NO_BROWSER`，用于覆盖这段重连空窗。

## 3. 选择器结构

CLI 把选择器表达式解析成统一结构后下发，浏览器端不需要理解四种语法：

```json
{ "by": "css|text|xpath", "value": "#app .btn", "index": 2 }
```

`index` 为 null 表示取第一个，2 表示取第 2 个匹配（1 起）。

页面侧动作都支持可选的 `params.frame`：`"top"` / `"0"` 表示顶层，纯数字表示 frameId，
其它字符串按 frame URL 子串匹配（优先非顶层）。不传时由插件自动定位：
带选择器的动作发给第一个匹配的 frame，`act.key` 发给持有焦点的 frame，其余默认顶层。
结果对象里会附带 `frame: { frameId, url }`。

## 4. 动作一览

### 标签页（由后台 service worker 处理）

| action | params | 返回 |
| --- | --- | --- |
| `tab.list` | — | `{tabs:[...]}` |
| `tab.current` | — | `{tab:{...}}` |
| `tab.new` | `url, active, pinned, newWindow` | `{tab}` |
| `tab.close` | `ids[], others, right` | `{closed:[], count}` |
| `tab.activate` | — (tabId) | `{tab}` |
| `tab.title` | `title` | `{title, tabId}` |
| `tab.reload` | `hard` | `{url, title, status}` |
| `tab.stop` | — | `{stopped}` |
| `frame.list` | — (tabId) | `{frames:[{frameId,url,title,top,focus}], count}` |

### 导航 / 截图

| action | params | 返回 |
| --- | --- | --- |
| `nav.goto` | `url, wait` | `{url, title, status}` |
| `nav.back` / `nav.forward` | `steps` | `{url, title, status}` |
| `nav.reload` | `hard` | `{url, title, status}` |
| `capture.screenshot` | `format(png/jpeg), quality` | `{image:"data:image/png;base64,...", viewport}`（后台静默，不切标签页/不抢焦点） |

### 脚本

| action | params | 返回 |
| --- | --- | --- |
| `script.inject` | `code, world(MAIN/ISOLATED), frame, timeout` | `{value, type, frame}` |
| `script.eval` | 同 `script.inject`，额外支持 `wrap` | `{value, type, frame}` |

### 页面读取（由内容脚本引擎处理）

| action | params | 返回 |
| --- | --- | --- |
| `dom.tree` | `selector, depth, maxNodes` | `{text, count, truncated}` |
| `dom.outline` | `max, all, frame` | `{items:[{idx,tag,type,text,rect,frameId,frameUrl,...}], count}`（索引跨 frame 连续编号） |
| `dom.html` | `selector` | `{html, length}` |
| `dom.text` | `selector` | `{text, length}` |
| `dom.attr` | `selector, name` | `{name, value, exists}` |
| `dom.find` | `selector, limit` | `{items:[...], count}` |
| `dom.count` | `selector` | `{count}` |
| `dom.info` | `selector` | `{tag, id, classes, rect, styles, attrs, ...}` |
| `dom.wait` | `selector, text, gone, timeout` | `{found, elapsed}` |
| `page.info` | — | `{url, title, viewport, scroll, links, forms, ...}` |
| `page.stop` | — (tabId) | `{stopped}`（由后台直接调用 `chrome.tabs`） |
| `log.console` | `limit, clear` | `{entries:[{level,text,t}], total}` |
| `log.events` | `limit, clear` | `{entries:[{t,type,target,value}], total}` |

### 交互

| action | params | 返回 |
| --- | --- | --- |
| `act.click` | `selector, double, right, force, waitNav` | `{tag, text, navigated, url}` |
| `act.type` | `selector, text, clear, submit, delay` | `{tag, value}` |
| `act.key` | `keys` | `{key, target}` |
| `act.hover` | `selector` | `{tag, text}` |
| `act.scroll` | `selector, by, top, bottom, smooth` | `{scrollY, height}` |
| `act.select` | `selector, value, label, optIndex` | `{value, text}` |
| `act.check` | `selector, checked` | `{checked}` |
| `act.focus` | `selector` | `{tag, active}` |
| `act.fill` | `fields:[{selector,text}]` | `{count, failed[]}` |

## 5. 错误码

| code | 含义 | 终端退出码 |
| --- | --- | --- |
| `E_NO_BROWSER` | 没有可用客户端 | 4 |
| `E_BROWSER_GONE` | 发送时连接已断开 | 4 |
| `E_NO_TAB` | 标签页不存在 | 1 |
| `E_ELEMENT` | 元素不存在/不可见 | 1 |
| `E_SELECTOR` | 选择器语法错误 | 2 |
| `E_TIMEOUT` | 超时 | 3 |
| `E_SCRIPT` | 页面脚本抛错 | 1 |
| `E_PERM` | 无权限（受限页面） | 5 |
| `E_CAPTURE` | 截图失败 | 1 |
| `E_FRAME` | 找不到指定的 frame | 1 |
| `E_NO_CONTENT` | 页面无响应或内容脚本未注入 | 1 |
| `E_ENGINE` | 页面引擎未加载 | 1 |
| `E_DISABLED` | 配置禁用 | 5 |
| `E_UNSUPPORTED` | 不支持的动作 | 1 |
| `E_PROTOCOL` | WebSocket 握手/消息格式错误 | 2 |
| `E_REQUEST` | 请求体格式错误 | 2 |
| `E_INTERNAL` | 服务端内部错误 | 1 |

记忆与函数相关错误（`E_MEMORY*`、`E_FN*`）由 CLI 侧直接返回，不经过浏览器协议。

## 6. 写一个最小客户端（Python 示例）

```python
import json, asyncio, websockets  # 仅示例，本项目自带零依赖实现

async def main():
    async with websockets.connect("ws://127.0.0.1:8765/ws") as ws:
        await ws.send(json.dumps({
            "type": "hello", "clientId": "my-client", "kind": "extension",
            "version": "0.1", "tabs": []
        }))
        print(await ws.recv())            # welcome
        while True:
            msg = json.loads(await ws.recv())
            if msg["type"] != "command":
                continue
            # 假装执行，直接回显
            await ws.send(json.dumps({
                "type": "result", "id": msg["id"], "ok": True,
                "data": {"action": msg["action"], "tabId": msg["tabId"]}
            }))

asyncio.run(main())
```

连上后终端就能跑 `python main.py tab list --json` 看到这个客户端。
