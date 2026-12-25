# DOMate Protocol

The protocol between the terminal and the browser extension is small: one persistent WebSocket plus JSON messages.
This document is enough to implement your own client (for example a Node/Python script driving the browser directly).

## 1. Transport

| Channel | Endpoint | Purpose |
| --- | --- | --- |
| WebSocket | `ws://127.0.0.1:8765/ws?kind=extension&v=1.0.0` | extension's main channel |
| HTTP long-poll | `POST /register` → `GET /poll?cid=...&timeout=25` → `POST /result` | fallback channel (scripts/debug) |
| HTTP RPC | `POST /rpc` | CLI sends a command and waits for the result |
| Health | `GET /health`, `/status`, `/tabs` | service status and tab snapshot |

Authentication: when `server.token` in `config.json` is non-empty, HTTP requests must send the `X-DOMate-Token` header.
WebSocket constructors in browsers cannot set custom headers, so the token goes in the query string (`&token=xxx`).

## 2. WebSocket messages

### 2.1 Client → server: hello

The first message after connecting must be `hello`:

```json
{
  "type": "hello",
  "clientId": "ext-ab12cd34",
  "kind": "extension",
  "version": "1.0.0",
  "browser": "Chrome",
  "tabs": [
    { "id": 101, "index": 0, "windowId": 1, "title": "Home",
      "url": "https://example.com/", "active": true, "pinned": false, "status": "complete" }
  ]
}
```

### 2.2 Server → client: welcome

```json
{
  "type": "welcome",
  "clientId": "ext-ab12cd34",
  "labels": { "read": "Reading", "act": "Acting", "exec": "Running", "ok": "Done", "err": "Failed" },
  "server": { "version": "1.0.0", "port": 8765 }
}
```

`labels` are the tab title status texts, chosen by the terminal language. Clients must not hardcode them.

### 2.3 Server → client: command

```json
{
  "type": "command",
  "id": "c1a2b3c4d5e6",
  "action": "act.click",
  "tabId": 101,
  "params": { "selector": { "by": "text", "value": "Sign in", "index": null } },
  "labels": { "read": "Reading", "act": "Acting", "exec": "Running" },
  "timeout": 30
}
```

### 2.4 Client → server: result

Success:

```json
{ "type": "result", "id": "c1a2b3c4d5e6", "ok": true, "data": { "tag": "button", "text": "Sign in" } }
```

Failure:

```json
{ "type": "result", "id": "c1a2b3c4d5e6", "ok": false,
  "error": { "code": "E_ELEMENT", "message": "Element is not visible", "hint": "selector" } }
```

### 2.5 Other messages

| Message | Direction | Notes |
| --- | --- | --- |
| `{"type":"tabs","tabs":[...]}` | client → server | full tab snapshot, replaces the server copy |
| `{"type":"tab_update","tab":{...}}` | client → server | single tab update |
| `{"type":"tab_removed","tabId":101}` | client → server | tab closed |
| `{"type":"ping","t":123}` | both | heartbeat; reply `{"type":"pong","t":123}` |
| `{"type":"pong","t":123}` | both | heartbeat reply; receiving it marks the link alive |

When no message arrives for `server.keepalive_seconds` (default 15s), the server sends a ping: both a WebSocket
protocol ping and a JSON ping. The protocol ping probes liveness; the JSON ping keeps traffic flowing in the browser —
since Chrome 116, WebSocket traffic in a service worker resets its 30-second idle timer, so this heartbeat is also
what keeps the extension from being reclaimed.

**Liveness is "how long since any byte arrived", not "how many read timeouts".** A read timeout only means the round
had no message: a throttled MV3 service worker may deliver pong tens of seconds late while TCP stays up. The default
threshold is `max(keepalive_seconds × 4, 30)` seconds (about 60s), overridable with `server.silence_seconds`.
Only a link that truly receives nothing (sleep wake-up, network switch, NAT timeout) is dropped.

Clients should reconnect quickly: 250ms initial, 800ms cap, for 15 seconds, then back off to seconds. When dispatching
a command with no client connected, the server waits `command.connect_wait` (default 3.5s) before returning
`E_NO_BROWSER`, covering that reconnect gap.

## 3. Selector shape

The CLI parses selector expressions into one shape, so the browser side never parses the four input syntaxes:

```json
{ "by": "css|text|xpath", "value": "#app .btn", "index": 2 }
```

`index` null means the first match; 2 means the second match (1-based).

Page-side actions accept an optional `params.frame`: `"top"` / `"0"` selects the top frame, a pure number is a
frameId, any other string matches a frame URL substring (non-top frames preferred). When omitted the extension decides:
selector actions go to the first matching frame, `act.key` goes to the focused frame, everything else defaults to the
top frame. Results include `frame: { frameId, url }`.

## 4. Actions

### Tabs (handled by the background service worker)

| action | params | returns |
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

### Navigation / screenshot

| action | params | returns |
| --- | --- | --- |
| `nav.goto` | `url, wait` | `{url, title, status}` |
| `nav.back` / `nav.forward` | `steps` | `{url, title, status}` |
| `nav.reload` | `hard` | `{url, title, status}` |
| `page.stop` | — (tabId) | `{stopped}` |
| `capture.screenshot` | `format(png/jpeg), quality` | `{image:"data:image/png;base64,...", viewport}` (background CDP, no tab switch/focus steal) |

### Script

| action | params | returns |
| --- | --- | --- |
| `script.inject` | `code, world(MAIN/ISOLATED), frame, timeout` | `{value, type, frame}` |
| `script.eval` | same as `script.inject`, plus `wrap` | `{value, type, frame}` |

### Page reads (handled by the content script engine)

| action | params | returns |
| --- | --- | --- |
| `dom.tree` | `selector, depth, maxNodes` | `{text, count, truncated}` |
| `dom.outline` | `max, all, frame` | `{items:[{idx,tag,type,text,rect,frameId,frameUrl,...}], count}` (indexes are global across frames) |
| `dom.html` | `selector` | `{html, length}` |
| `dom.text` | `selector` | `{text, length}` |
| `dom.attr` | `selector, name` | `{name, value, exists}` |
| `dom.find` | `selector, limit` | `{items:[...], count}` |
| `dom.count` | `selector` | `{count}` |
| `dom.info` | `selector` | `{tag, id, classes, rect, styles, attrs, ...}` |
| `dom.wait` | `selector, text, gone, timeout` | `{found, elapsed}` |
| `page.info` | — | `{url, title, viewport, scroll, links, forms, ...}` |
| `log.console` | `limit, clear` | `{entries:[{level,text,t}], total}` |
| `log.events` | `limit, clear` | `{entries:[{t,type,target,value}], total}` |

### Interaction

| action | params | returns |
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

## 5. Error codes

| code | meaning | CLI exit code |
| --- | --- | --- |
| `E_NO_BROWSER` | no client available | 4 |
| `E_BROWSER_GONE` | connection dropped while sending | 4 |
| `E_NO_TAB` | tab not found | 1 |
| `E_ELEMENT` | element missing / invisible | 1 |
| `E_SELECTOR` | invalid selector syntax | 2 |
| `E_TIMEOUT` | timed out | 3 |
| `E_SCRIPT` | page script threw | 1 |
| `E_PERM` | no permission (restricted page) | 5 |
| `E_CAPTURE` | screenshot failed | 1 |
| `E_FRAME` | requested frame not found | 1 |
| `E_NO_CONTENT` | page did not respond / content script missing | 1 |
| `E_ENGINE` | page engine not loaded | 1 |
| `E_DISABLED` | disabled by configuration | 5 |
| `E_UNSUPPORTED` | unsupported action | 1 |
| `E_PROTOCOL` | WebSocket handshake/message error | 2 |
| `E_REQUEST` | malformed request body | 2 |
| `E_INTERNAL` | internal server error | 1 |

Memory and function errors (`E_MEMORY*`, `E_FN*`) are produced on the CLI side and do not cross the browser protocol.

## 6. Minimal client (Python example)

```python
import json, asyncio, websockets  # illustration only; this project ships its own zero-dependency server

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
            # pretend to execute and echo back
            await ws.send(json.dumps({
                "type": "result", "id": msg["id"], "ok": True,
                "data": {"action": msg["action"], "tabId": msg["tabId"]}
            }))

asyncio.run(main())
```

Once connected, `python main.py tab list --json` in the terminal will see this client.
