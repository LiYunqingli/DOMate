# DOMate

[English](README.en-US.md) | [简体中文](README.md) · [Guide](docs/en-US/guide.md) · [Protocol](docs/en-US/protocol.md)

[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](#installation)

An AI-friendly tool that drives your browser from the terminal: a Python CLI plus a Chrome/Edge extension talking
over a local WebSocket. Read page structure, click buttons, fill forms and inject JS from the command line —
human-readable output by default, `--json` for scripts and AI agents.

```
terminal (python main.py) ──HTTP──▶ local service 127.0.0.1:8765 ──WebSocket──▶ extension ──▶ page
```

## Contents

- [Features](#features)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Connection keepalive](#connection-keepalive)
- [Logs and dashboard](#logs-and-dashboard)
- [Selectors](#selectors)
- [Output and exit codes](#output-and-exit-codes)
- [Configuration](#configuration)
- [Project layout](#project-layout)
- [Tests](#tests)
- [Known limitations](#known-limitations)
- [Contributing](#contributing)
- [License](#license)

## Features

- **Tab management**: list, select, create, close, activate, rename, reload; match by ID, index or title fragment.
- **Status title**: optionally prefix the target tab title with `[Reading] xxx` / `[Acting] xxx` / `[Running] xxx` and
  restore it afterwards; controlled by `tab.status_title`.
- **Page reads**: compact DOM tree, interactive element outline (with indexes), HTML, text, attributes, geometry, page overview.
- **Interaction**: click (double/right/force), type (works with React/Vue controlled inputs), key combos, hover, scroll,
  select, check/uncheck, bulk fill.
- **Cross-origin iframes**: content scripts are injected into every frame (cross-origin iframes, `srcdoc`,
  `about:blank`). `dom outline` numbers elements across frames, selector commands auto-detect the frame, or pass
  `--frame <frameId|url-fragment>` explicitly; `dom frames` lists all frames.
- **Script injection**: runs in the main world, can access page globals, returns JSON-serializable values.
- **Observability**: every HTTP request, command dispatch (including retries), connection lifecycle event and CLI call
  is a structured event with a live log dashboard; page console output and user events are captured; background
  screenshots via CDP.
- **Site memory**: per-site `fn` memories (named functions with params/returns signature and structured `ops` body,
  called via `mem call --arg name=value` returning JSON plus a step trace) and `note` memories (layout, selectors,
  pitfalls). Recall before acting with `mem recall <url|domain>`, save reusable flows when done; `mem serve` provides
  a web manager.
- **i18n**: CLI text, help and built-in guides in `zh-CN` / `en-US`; extension popup, options and tooltips localized via
  `chrome.i18n`.
- **Zero third-party dependencies**: Python side uses only the standard library (including a minimal WebSocket server);
  works on Windows, Linux and macOS.

## Installation

### 1. Terminal side

Python 3.8+, no pip install needed.

```bash
python main.py status
```

### 2. Browser side

1. Open `chrome://extensions` in Chrome/Edge and enable Developer mode.
2. Click "Load unpacked" and pick the `extension` folder of this repository.
3. Pin the extension to the toolbar; its popup shows connection status.

> Requires Chrome/Edge 119+ (cross-origin iframe injection uses `match_origin_as_fallback`; MV3 WebSocket keepalive
> needs 116+). For `file://` pages, enable "Allow access to file URLs" in the extension details.

### 3. Verify

```bash
python main.py up           # ensure the service is up and wait for the extension (optional warm-up)
python main.py doctor       # environment check: daemon / browser should both be ✔
python main.py tab list
```

### 4. Run as a background service (recommended)

Any command auto-starts a detached service process when none is running. Registering a system service starts it at
login so no command has to trigger it:

```bash
python main.py service install      # register + start now
python main.py service status       # registration / running / extension connected
python main.py service stop         # stop it
python main.py service uninstall    # disable autostart and remove the definition
```

| Platform | Mechanism | Location |
| --- | --- | --- |
| Windows | VBS in the Startup folder (silently runs `pythonw`) | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DOMate.vbs` |
| Linux | systemd user unit, `Restart=always` | `~/.config/systemd/user/domate.service` |
| macOS | launchd user agent, `KeepAlive` | `~/Library/LaunchAgents/com.domate.bridge.plist` |

`service install --dry-run` prints what it would do without touching the system. On Linux, run
`loginctl enable-linger $USER` if the service should survive logout.

## Quick start

```bash
python main.py tab list                     # list open pages
python main.py tab use 2                    # select page #2 as the default target
python main.py dom outline                  # list interactive elements with indexes (across frames)
python main.py click 3                      # click element #3
python main.py dom frames                   # list all frames (cross-origin iframes included)
python main.py click "css=.pay-btn" --frame "checkout"   # operate inside a specific iframe
python main.py dom tree --depth 4           # inspect structure
python main.py type "css=#q" "DOMate" --submit
python main.py js "document.title"
python main.py shot out/page.png

# Memory: recall before acting, save stable flows as functions (JSON ops), call them with mem call
python main.py mem recall https://example.com/orders
python main.py mem show example.com/search_order
python main.py mem call example.com/search_order --arg kw=phone --arg page=2 --json
python main.py mem call example.com/search_order --arg kw=phone --dry-run
python main.py mem add --site example.com --fn @search_order.json
python main.py mem add --site example.com --title "Orders layout" --doc "Table is #orders; export button text=Export"
python main.py mem serve --open
```

`python main.py help` prints the command overview, `python main.py help click` a single command's details,
`python main.py help --guide` the full guide. See also [docs/en-US/guide.md](docs/en-US/guide.md).

## Connection keepalive

The extension talks to the local service over one WebSocket. It can only drop when the service process exits or the
browser reclaims the extension's worker — both are handled:

- **Two-way keepalive every 15s**: server sends ping, extension answers pong. Since Chrome 116 WebSocket traffic resets
  the worker's 30s idle timer, so it is never reclaimed while heartbeats flow.
- **Fast reconnect**: retries from 250ms, at most every 800ms, for 15s; reattaches as soon as the service is back,
  then backs off to 1–5s.
- **Command-side grace**: a command landing in the gap waits up to `command.connect_wait` (default 3.5s) instead of
  failing immediately.
- **Event-driven reconnect**: switching tabs/windows or creating/closing tabs triggers a reconnect attempt.
- Use `python main.py up` to warm up; `python main.py status` shows reconnect count and last disconnect time.

## Logs and dashboard

Every event is written twice: `logs/domate.jsonl` (structured, one JSON per line) and `logs/domate.log` (human readable).
Common fields: `ts / t / lv / cat / ev / src / pid`; per category:

| Category | Events | Key fields |
| --- | --- | --- |
| `net` | `http` | method / path / status / bytes / dur_ms / poll |
| `cmd` | `rpc`, `dispatch` | action / ok / dur_ms / code / tab / tab_title / cid / retry |
| `ws` | `connect`, `disconnect`, `silent`… | cid / kind / tabs / error |
| `cli` | `invoke` | argv / exit / dur_ms / cwd |
| `sys` | `listen`, `stop`, `bind_failed`… | msg |

One command spans `cli/invoke` → `net/http` → `cmd/rpc` → `cmd/dispatch`; use `--q <action>` to follow the whole chain.

```bash
python main.py log serve --open     # live dashboard (read-only, does not need the service running)
python main.py log stats --since 1h # terminal KPI / categories / command ranking / recent failures
python main.py log tail -f --cat cmd
python main.py log path
python main.py log clear            # archive (rename, never delete)
```

The dashboard covers KPIs (failure rate, P50/P95/P99, 60s rate), stacked level timeline, level/category splits,
latency histogram, command ranking, weekday × hour heatmap, HTTP status codes, live stream, paged event table,
failures, silent gaps, clients/tabs stats, slowest commands; filter by level/category/keyword/time range/polling/
failures and export CSV. New lines arrive via SSE. Logs rotate after `server.log_max_mb`; the in-memory window is
`dashboard.window`.

## Selectors

| Form | Meaning |
| --- | --- |
| `#app .btn` / `css=#app .btn` | CSS selector (default) |
| `text=Sign in` | text match, exact first then contains |
| `xpath=//button[1]` | XPath |
| `3` | element index from `dom outline` |

Use `--index 2` for the second match, or write `#btn@2`.

## Output and exit codes

Every command supports `--json`:

```bash
$ python main.py dom text "css=h1" --json
{
  "ok": true,
  "data": { "text": "Example title", "length": 13 }
}
```

| Exit code | Meaning |
| --- | --- |
| 0 | success |
| 1 | element missing / empty result / runtime error |
| 2 | bad arguments / service not running / config or memory error |
| 3 | timeout |
| 4 | extension not connected |
| 5 | disabled by config / permission denied |

## Configuration

`config.json` at the repository root; the full key reference is in
[docs/en-US/guide.md#7-configuration](docs/en-US/guide.md#7-configuration). Common keys:

```json
{
    "language": "en-US",
    "server": { "host": "127.0.0.1", "port": 8765, "token": "", "auto_start": true,
                "keepalive_seconds": 15, "silence_seconds": 0 },
    "command": { "timeout": 30, "retry": 1, "default_wait": 8, "connect_wait": 3.5 },
    "tab": { "status_title": false },
    "security": { "allow_js": true, "allow_nav": true, "allow_file": true },
    "memory": { "file": "~/.domate/memories.json", "web_host": "127.0.0.1", "web_port": 8900 }
}
```

- `server.token`: when set, both RPC and WebSocket must carry the same token (set it in extension options) so other
  local programs cannot drive your browser.
- `memory.file`: memory store path, defaults to `~/.domate/memories.json`; `memory.web_port` is the `mem serve` port.
- `server.keepalive_seconds`: keepalive interval; must stay below 30s to prevent worker reclamation.
- `server.silence_seconds`: drop the link after this many seconds without any byte from the extension; 0 = auto
  (4× keepalive, at least 30s).
- `command.connect_wait`: reconnect grace period; set 0 to fail instantly when the extension is offline.
- `security.allow_js/allow_nav/allow_file`: set false to disable script injection, navigation and `@file` arguments.
- `tab.status_title`: off in the shipped config; enable to show command status in the tab title.

Use `python main.py config set <key> <value>` / `config get` / `config list` / `config reset` to edit safely.

## Project layout

```
main.py                 entry point
config.json             configuration
lib/
  cli.py                argument parsing and dispatch
  config.py             config read/write and defaults
  context.py            command execution context
  errors.py             error codes and localized messages
  i18n.py               language pack loader
  output.py             terminal output (color/table/JSON)
  selector.py           selector syntax parser
  ws.py                 minimal WebSocket server
  daemon.py             HTTP + WebSocket local service
  hub.py                client registry / command routing / result waiting
  rpc.py                CLI-side RPC and auto-spawn
  service.py            autostart service registration (Startup VBS / systemd / launchd)
  logbook.py            structured logging (JSONL + text mirror + rotation)
  helpdoc.py            help renderer
  memory.py             site memory store (v2 fn/note), site normalization, recall, stats
  interp.py             function-memory interpreter (ops validation, params/returns, vars, trace)
  commands/             command implementations by area
    tab_cmd.py          tabs
    dom_cmd.py          DOM reads
    act_cmd.py          interaction
    script_cmd.py       script injection
    page_cmd.py         navigation/screenshot/logs
    mem_cmd.py          memory recall/CRUD/call/web entry
    log_cmd.py          log dashboard/stats/tail/archive
    service_cmd.py      background service registration and control
    sys_cmd.py          service/config/doctor/help
    shared.py           shared command helpers
  store.py              local state (selected tab)
logview/                log dashboard (stdlib HTTP + SSE + hand-written frontend)
  parser.py             JSONL/text parsing, incremental tail, aggregation
  server.py             dashboard server and API
  web/                  single-page frontend (index.html / app.css / app.js)
memview/                memory web manager (stdlib HTTP + hand-written frontend)
  server.py             static page + REST API (list/filter/CRUD/export)
  web/                  single-page frontend (index.html / app.css / app.js)
extension/              browser extension (MV3)
  manifest.json         extension manifest
  background.js         long connection, tab dispatch, script injection, screenshot
  engine.js             page-side DOM engine (reads and synthetic events)
  content.js            message bridge, title status, log capture
  pagehook.js           main-world console hook
  _locales/             extension UI locales (zh_CN / en)
  popup.html / popup.js         connection status popup
  options.html / options.js     connection settings page
res/lang/               CLI language packs zh-CN / en-US
docs/                   guides and protocol docs (zh-CN / en-US)
help.md                 instructions for AI assistants
tests/                  e2e and unit tests (with a mock browser)
```

## Tests

```bash
# 1) End-to-end: real service + real CLI subprocess + mock browser, 32 behaviors
#    (routing, index resolution, timeout, error codes, title text, long-poll channel)
python tests/test_e2e.py

# 2) Page engine: real DOM via jsdom, all read and interaction actions (30 checks)
npm i jsdom            # test-only dependency
node tests/engine_smoke.js

# 3) WebSocket read layer: reentrant read timeout, half/merged packets, ping priority, peer close (9 checks)
python tests/test_ws_read.py

# 4) Keepalive and liveness: no false drops on idle, dead links reclaimed (10 checks, ~30s)
python tests/test_keepalive.py

# 5) Background service: three-platform registration plans, single instance, dry-run (31 checks)
python tests/test_service.py

# 6) Memory system: function store, ops interpreter, CLI, web API, isolated temp files (121 checks)
python tests/test_memory.py

# 7) Extension frame probing: a stuck iframe must not block top-frame commands (14 checks)
node tests/bg_frame_probe.js
```

None of the seven suites needs a real browser. The memory suite uses temp files and never touches your real
`~/.domate/memories.json`.

## Known limitations

- **Synthetic events**: clicks/typing use `dispatchEvent`, `isTrusted=false`. Strict anti-bot sites (banks, some login
  pages) may reject them; real CDP input is planned.
- **Silent background screenshots**: CDP `Page.captureScreenshot` via `chrome.debugger`; no tab switching, no focus
  stealing, works minimized; viewport only (no full-page capture). Chrome shows a "started debugging this browser"
  infobar; tabs with DevTools open conflict and need DevTools closed first.
- **Restricted pages**: `chrome://`, extension stores and similar pages reject script injection.
- **Some frames not injectable**: sandboxed iframes without `allow-same-origin` may reject injection; fenced frames are
  unsupported; frames missing from `dom frames` cannot be controlled. Hung/unresponsive iframes are skipped
  automatically (probing and injection are timeout-bounded) and never block top-frame commands.
- **Single browser instance**: tabs are keyed by tab ID, which may collide across browser instances; connect one.

## Docs

- Guide: [简体中文](docs/zh-CN/guide.md) · [English](docs/en-US/guide.md)
- Protocol: [简体中文](docs/zh-CN/protocol.md) · [English](docs/en-US/protocol.md)
- Contributing: [简体中文](docs/zh-CN/contributing.md) · [English](docs/en-US/contributing.md)
- Changelog: [CHANGELOG.md](CHANGELOG.md)

## Contributing

Issues and pull requests are welcome. Read the [contributing guide](docs/en-US/contributing.md) first and make sure
the relevant tests pass.

## License

[MIT](LICENSE)
