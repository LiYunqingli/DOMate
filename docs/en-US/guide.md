# DOMate Guide

## 1. What it solves

The browser is the interface an AI can reach most easily, but letting a model drive a page needs three things done right:
knowing what is on the page, clicking accurately, and knowing whether the action took effect.
DOMate turns these into stable commands: read (`dom *`), interact (`click`/`type`/...), verify (`page`/`console`/`events`/`shot`).

Design stance: a terminal tool built for AI:
- one command per action, exit when done;
- human-readable table/text by default, `--json` for structured output;
- stable error codes (`E_ELEMENT`, `E_TIMEOUT`, `E_NO_BROWSER`, ...) instead of guessing from messages.

## 2. Install and start

Terminal: Python 3.8+, no third-party packages.

```
python main.py doctor
```

Both `daemon` and `browser` should be ✔. If the local service is not running, the first command auto-starts it in the
background (detached; closing the terminal does not kill it). Logs go to `logs/domate.log`.

To keep it running for good, register it as a system service:

```
python main.py service install     # register + start now
python main.py service status
```

After that it starts at login and commands only connect. Preview first with `python main.py service install --dry-run`.

| Platform | Mechanism | Location |
| --- | --- | --- |
| Windows | VBS in the Startup folder (silently runs `pythonw`, no console window) | `%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DOMate.vbs` |
| Linux | systemd user unit, `Restart=always` | `~/.config/systemd/user/domate.service` |
| macOS | launchd user agent, `KeepAlive` | `~/Library/LaunchAgents/com.domate.bridge.plist` |

`service install --dry-run` only prints what it would do. On Linux, run `loginctl enable-linger $USER` if the service
should survive logout.

### How the connection really works

Commands are one process per call, but **not** one connection per call:

```
command process ──HTTP (short)──▶ resident service ──WebSocket (long)──▶ extension
```

- The command process only sends the action, prints the result and exits.
- The resident service is an **independent process**; the extension keeps a WebSocket connected to it.
- A second command does not need a new handshake unless the service itself exited.

If it looks like every command reconnects, run `python main.py status`: a changing `pid` means the service keeps
restarting; check `logs/domate.log` for port conflicts or crashes.

Browser side: open `chrome://extensions`, enable Developer mode, choose "Load unpacked", pick the `extension` folder.
The badge shows ON when connected. Chrome/Edge 119+ is required.

### About reconnects

The extension talks to the local service over a WebSocket. It can only drop for two reasons: the service process
exited, or the browser reclaimed the extension's service worker. Both are handled, so you should not notice them:

| Mechanism | What it does |
| --- | --- |
| Two-way keepalive (15s) | The service pings, the extension answers. Since Chrome 116, WebSocket traffic resets the service worker's 30-second idle timer, so the worker is never reclaimed while the heartbeat runs |
| No false drops on idle | Liveness looks at "how long since any byte arrived" (default 60s), not "how many read timeouts". A throttled extension with a late pong is not cut off |
| Fast reconnect | Retries from 250ms, at most every 800ms, for 15 seconds — the socket reattaches as soon as the port reopens. Only after that does it back off to 1–5s |
| Command-side grace | A command that lands in the gap waits up to `command.connect_wait` (3.5s) instead of failing immediately. Normally never triggered |
| Event-driven reconnect | Switching tabs or windows, creating/closing tabs also triggers a reconnect attempt |

To remove even that small wait, warm up before batch work:

```
python main.py up            # ensure the service is up and wait for the extension
python main.py up --force    # restart the service first (after config changes)
```

`up` prints the elapsed time and returns almost instantly when everything is already connected.

## 3. Core concepts

### 1. Tabs and "selected"

Most commands act on the selected tab; if none is selected, the active tab is used.

```
python main.py tab list
python main.py tab use 2        # by seq
python main.py tab use 120      # by tab id
python main.py tab use github   # by title/url fragment
```

One-off override with `--tab`:

```
python main.py dom text "css=h1" --tab 1
```

Selection is stored in `~/.domate/state.json`. Tab ids change after a browser restart, so the tool falls back to the
active tab when the stored id no longer exists.

### 2. Status title

While a command runs, the target tab title is prefixed with `[Reading]` / `[Acting]` / `[Running]` (localized),
then restored. Disable with `tab.status_title=false`.

### 3. Selectors and indexes

Four forms:

```
#app .btn                 CSS (default)
css=#app .btn             explicit CSS
text=Sign in              text match (exact first, then contains)
xpath=//button[1]         XPath
3                         index from dom outline
```

Start with `dom outline`: it numbers links, buttons and inputs and tags them with `data-domate-idx`.
Then `click 3` clicks the third one — the shortest path for an AI agent.

Use `--index 2` (or suffix `#btn@2`) to pick a specific match:

```
python main.py click "css=.item" --index 2
```

### 4. iframes and --frame

Content scripts are injected into every frame (cross-origin iframes and `srcdoc` / `about:blank` included).
Usually you do not need to think about frames:

- `dom outline` numbers elements across all frames (the table shows a frame column); `click 3` lands in the right frame.
- Selector commands auto-detect the frame: top page first, then each iframe in order.
- `dom wait` polls every frame: any hit counts as found; `--gone` requires no frame to match.
- `act.key` goes to the frame that currently holds focus.

To target a frame explicitly:

```
python main.py dom frames                            # list frames (frameId / URL / title)
python main.py click "css=.pay-btn" --frame 12       # by frameId
python main.py dom text "css=h1" --frame "checkout"  # by URL fragment
python main.py js "document.title" --frame top       # top frame
```

`--frame` is a global option accepted by every command.

### 5. Memory: site functions and notes

Long-term memories are stored per site (domain; scheme, path and `www.` are normalized away), in two kinds:

- `fn`: a callable function on the site. It has a name (unique per site), a params/returns signature and a structured
  `ops` body. Calling it validates/defaults args, returns JSON and a per-step trace.
- `note`: plain site knowledge (page layout, stable selectors, URL patterns, wait conditions, pitfalls). Read-only.

**Check memory before operating a site:**

```
python main.py mem recall https://example.com/orders   # URL / domain / keyword recall; functions show their signature
python main.py mem recall                              # no argument: uses the selected tab URL
python main.py mem show example.com/search_order       # signature, params, returns, ops
```

**Call a function:**

```
python main.py mem call example.com/search_order --arg kw=phone --arg page=2 --json
python main.py mem call example.com/search_order --arg kw=phone --dry-run   # expand plan only
python main.py mem call example.com/search_order --args '{"kw":"phone"}'    # pass several args at once
```

- Values are coerced to the declared `params` types (`string/int/number/bool/list/object/any`); missing required args
  or type mismatches fail fast (exit code 2).
- `--json` returns `result` / `trace` / `elapsed_ms`; failures return `error` (with `step` and `op`) plus `data.steps`.
- Uses the selected tab and `--tab` / `--frame` as usual.

**Define a function** (write a JSON file, pass `--fn @file.json`):

```json
{
  "name": "search_order",
  "title": "Search orders",
  "doc": "Search orders by keyword and return the row count",
  "params": [
    {"name": "kw", "type": "string", "required": true, "desc": "keyword"},
    {"name": "page", "type": "int", "default": 1}
  ],
  "returns": {"count": "int", "url": "string"},
  "ops": [
    {"op": "goto", "url": "https://example.com/orders?page=${args.page}"},
    {"op": "type", "target": {"css": "#q"}, "text": "${args.kw}"},
    {"op": "click", "target": {"text": "Search"}},
    {"op": "expect", "target": {"css": ".result-row"}, "timeout": 8},
    {"op": "count", "target": {"css": ".result-row"}, "as": "rows"},
    {"op": "eval", "code": "location.href", "as": "url"},
    {"op": "return", "value": {"count": "${steps.rows}", "url": "${steps.url}"}}
  ]
}
```

```
python main.py mem add --site example.com --fn @search_order.json
python main.py mem add --site example.com --name open_course --params @params.json --ops @ops.json
python main.py mem update example.com/search_order --fn @search_order_v2.json
```

**ops syntax**

- Each element is one operation call: `{"op": "name", named fields...}`; saving validates op names, required fields and
  undeclared arg references.
- Targets are objects: `{"css": "#id"}`, `{"text": "Sign in"}`, `{"xpath": "//button"}`, `{"index": 3}`, with optional
  `"index": n` (a string such as `"css=#id@2"` also works). Use `--frame` or an op's `"frame"` field for iframes.
- Variables: `${args.name}` call args, `${vars.name}` local vars (`set` / `each`), `${steps.name}` a step result bound
  with `"as"`, with dotted access like `${steps.row.text}`. A whole-string expression keeps its type; embedded
  expressions interpolate as strings.
- Data flow: add `"as": "name"` to any op to bind its primary result for later use / `return`.
- `return` ends the function (`{"op":"return","value": ...}`); declared `returns` are checked for keys and types.
  No `return` yields `null`.

| op | purpose | fields (required in bold) | bound value |
| --- | --- | --- | --- |
| `goto` | open URL | **url**, wait | nav result {url, title} |
| `back` / `forward` / `reload` | history / refresh | steps / steps / hard | nav result |
| `click` | click | **target**, double, right, force, wait_nav | summary |
| `type` | type text | **target**, **text**, clear, submit, delay | summary |
| `key` | press keys | **keys** (e.g. `Enter`, `Ctrl+A`) | summary |
| `hover` / `focus` | hover / focus | **target** | summary |
| `scroll` | scroll | target, by, top, bottom, smooth | summary |
| `select` | choose option | **target**, value, label, option_index | {value, label} |
| `check` / `uncheck` | check / uncheck | **target** | summary |
| `fill` | bulk fill | **fields**: {selector: value} or [{target, text}] | summary |
| `text` / `html` | read text / HTML | **target** | string |
| `attr` | read attribute | **target**, **name** | string or null |
| `count` | count matches | **target** | int |
| `find` | list matches | **target**, limit | item list |
| `info` | element details | **target** | object |
| `wait` | wait for element/text (or gone) | target or text, gone, timeout | bool (timeout is not fatal) |
| `expect` | like wait, but fails with E_FN_EXPECT | target or text, gone, timeout, message | true |
| `eval` / `js` | evaluate / inject script | **code**, isolated(js) | JS value |
| `set` | set local var | **name**, **value** | value |
| `if` | branch | **when**, **then**[ops], else[ops] | null |
| `each` | loop over list | **items**, **do**[ops], var, index, collect | count, or collected list |
| `call` | call another function | **fn**, args | callee return value |
| `return` | finish with value | **value** | value |

Limits: `call` rejects recursion (E_FN_CALL) and caps depth at 8; `return` is not allowed inside `each`; control commands
(`mem`, `service`, ...) are not in the op set — functions only drive the page.

**Always save reusable memory before finishing (do not wait to be asked):**

Ask yourself whether what you learned will be needed next time. If any of these is true, run `mem add` immediately
(or `mem update` an existing entry):

- A flow of 2+ steps worked (login, open course, search, submit form, export) -> save an `fn` with varying inputs
  declared as `params`; **save after the first success, do not wait for a second run**.
- You found stable selectors, URL patterns, wait conditions or pitfalls -> save a `note`; if it belongs to an existing
  function, `mem update` it.
- The user says "next time / every time / remember / flow / help me open..." -> must save.
- A recalled memory went stale and you fixed it -> must `mem update`.
- Skip only pure one-off reads/lookups, temporary pages, unverified attempts, and secrets (make passwords params and
  pass them at call time).

Mention `Saved memory <id>: site / title` in your final reply.

**Notes (site knowledge) CRUD:**

```
python main.py mem add --site example.com --title "Orders layout" \
  --doc "Order table is #orders; export button text=Export" --tags orders,selectors
python main.py mem update <id> --doc "New note"        # also --title/--site/--tags/--fn/--ops...
python main.py mem update <id> --disable               # hidden from recall
python main.py mem delete <id>
python main.py mem list --all                          # includes disabled (hidden by default)
```

**Web manager:**

```
python main.py mem serve --open        # http://127.0.0.1:8900/ by default, local only
```

The page supports stats cards, keyword search, filters by site/type/tag, signature and ops view, create/edit
(JSON for params, returns, ops), enable/disable, delete and JSON export.

**Do not store one-off actions.** Memories live in `~/.domate/memories.json` by default (override with `memory.file`
in `config.json`; a legacy v1 file is backed up as `.v1.bak.json` and discarded on first read); use `mem export` /
`mem import` to back up or migrate.

## 4. Workflows

### A. Read an unfamiliar page

```
python main.py page                       # url, title, viewport, element counts
python main.py dom tree --depth 3         # structure skeleton
python main.py dom outline                # interactive elements
python main.py dom text "css=h1"          # key copy
```

### B. Fill a form and submit

```
python main.py dom outline                       # find input indexes
python main.py type "css=#username" "admin"
python main.py type "css=#password" "@pwd.txt"   # keep secrets out of shell history
python main.py click "text=Sign in" --wait-nav
python main.py page                              # confirm navigation
```

Or fill several fields at once:

```
python main.py fill "css=#username=admin" "css=#email=a@b.com"
```

### C. Wait for async rendering

```
python main.py click "text=Search"
python main.py dom wait "css=.result-row" --timeout 15
python main.py dom text "css=.result-row:first-child"
```

Wait for something to disappear:

```
python main.py dom wait "css=.loading" --gone --timeout 20
```

### D. Extract data

```
python main.py js "Array.from(document.querySelectorAll('.price')).map(e => e.innerText)"
python main.py js @extract.js > data.json
```

JS return values are serialized automatically: DOM nodes become outerHTML, cycles are marked, functions become [Function].

### E. Debug "the click did nothing"

```
python main.py events --limit 20     # did the click/typing actually happen?
python main.py console               # any page errors?
python main.py dom info "css=#submit"  # is the element covered/disabled?
python main.py shot debug.png        # confirm visually
```

If the element is invisible or covered, `click` refuses to run; add `--force` to click anyway.

### F. Save a stable flow as a function and reuse it

```
python main.py mem recall example.com                       # check for an existing function
# write search_order.json (see the sample in section 3.5), then:
python main.py mem add --site example.com --fn @search_order.json
python main.py mem call example.com/search_order --arg kw=phone --dry-run
python main.py mem call example.com/search_order --arg kw=phone --json
```

Do not save one-off actions; only keep site knowledge or flows you will reuse.

## 5. Command map

Service and config

```
up / serve / stop / status / doctor / config / version / help
```

Background service (auto-start, start/stop, status)

```
service install / service uninstall / service status / service start / service stop / service restart
```

Tabs

```
tab list / tab use / tab current / tab new / tab close
tab activate / tab title / tab reload / tab stop
```

Read

```
dom tree      structure tree, --depth / --max
dom outline   interactive elements + indexes
dom html      element HTML
dom text      visible text
dom find      match list (index/rect/visibility)
dom attr      single attribute
dom count     match count
dom info      detailed info
dom wait      wait until present/gone (across frames)
dom frames    list every frame (cross-origin iframes included)
```

Interact

```
click         --double / --right / --force / --wait-nav / --index
type          --append / --submit / --delay
key           Enter, Ctrl+A, Ctrl+Shift+Enter
hover / scroll / select / check / uncheck / focus / fill
```

Script

```
js     inject and evaluate (main world)
eval   same as js, for "get one value"
```

Page

```
page / goto / back / forward / reload / shot / console / events
```

Memory

```
mem recall     recall by URL / domain / keyword (functions show signature)
mem list       list memories, --site / --type fn|note / --tag / --q / --all
mem show       show one memory (signature, params, returns, ops / body)
mem add        create: --fn @file.json or --ops/--name/--params/--returns; note uses --doc
mem update     edit fields or --enable / --disable; --fn replaces the definition
mem delete     delete a memory
mem call       call a function: --arg name=value / --args JSON / --dry-run / --json
mem serve      start the web manager (8900 by default, --open opens a browser)
mem export     export JSON; mem import imports; mem path shows the file location
```

Logs

```
log serve      open the live dashboard (--open, --port)
log stats      terminal KPI, categories, command ranking, recent failures
log tail       -n lines / -f follow / --level / --cat / --q
log path       log file paths, sizes, rotated files
log clear      archive (rename, never delete), -y skips confirmation
```

## 6. Logs and the dashboard

Every event is written twice:

```
logs/domate.jsonl   structured, one JSON per line — the dashboard reads this
logs/domate.log     human-readable text — for tail / grep
```

Common fields: `ts / t / lv / cat / ev / src / pid`. Per category:

```
cat=net   method path status bytes dur_ms poll remote       HTTP requests
cat=cmd   action ok dur_ms code tab tab_title cid retry     command dispatch, one per attempt
cat=ws    cid kind tabs error                              connection lifecycle
cat=cli   argv exit ok dur_ms cwd                          terminal invocations
cat=sys   msg                                              start, stop, bind failures
```

A single command produces `cli/invoke` → `net/http` → `cmd/rpc` → `cmd/dispatch`,
so you can follow one action end to end with `--q <action>` or the command ranking panel.

The dashboard is read-only and does not need the service running:

```
python main.py log serve --open
```

It shows KPIs (volume, failure rate, P50/P95/P99, events per minute), a stacked timeline by level, level and category
splits, a latency histogram, command ranking (failure rate + P95), a weekday × hour heatmap, HTTP status codes, a live
log stream, a paged event table, failures, silent gaps, clients, tabs and the slowest calls. Filter by level / category
/ keyword / time range / polling / failures, and export the current selection as CSV. New lines arrive over SSE; the
page reconnects by itself.

Rotation is controlled by `server.log_max_mb` (8 MB) and `server.log_keep` (3); `dashboard.window` caps how many events
stay in memory (30000 by default).

## 7. Configuration

```
language                  terminal language: zh-CN / en-US
server.host               listen address, 127.0.0.1 by default
server.port               service port, 8765 by default
server.token              when set, the extension must use the same token
server.auto_start         auto-spawn the service
server.poll_timeout       long-poll timeout in seconds (25)
server.idle_exit_minutes  exit after N idle minutes, 0 = never
server.keepalive_seconds  server keepalive interval (15), keep below 30
server.silence_seconds    drop the link after N seconds without any byte, 0 = auto
server.log_level          debug / info / warn / error
server.log_file           text log path, logs/domate.log
server.log_json           structured log path, logs/domate.jsonl
server.log_max_mb         rotate after this size
server.log_keep           rotated files to keep
dashboard.host            dashboard listen address, 127.0.0.1
dashboard.port            dashboard port, 8899 by default
dashboard.window          events kept in memory
command.timeout           default timeout in seconds
command.retry             retries on timeout (read-only commands; 0 for writes)
command.default_wait      default dom wait timeout in seconds
command.connect_wait      extension reconnect grace period in seconds
tab.status_title          toggle the title prefix
tab.title_flash_ms        how long the status title stays after a command
tab.default_width/height  default new-window size
output.color              auto / always / never
output.format             default output format (text)
output.max_text           max characters printed at once
output.max_nodes          default dom tree node limit
security.allow_js         disable js/eval when false
security.allow_nav        disable goto/back/forward when false
security.allow_file       disable @file arguments when false
screenshot.dir            default screenshot directory
memory.file               memory file path, ~/.domate/memories.json by default
memory.web_host           memory web manager listen address, 127.0.0.1 by default
memory.web_port           memory web manager port, 8900 by default
```

```
python main.py config set server.port 8790
python main.py config get language
python main.py config reset
```

Change the port in the extension options too.

## 8. Troubleshooting

```
E_NO_BROWSER  extension not connected — check the badge; run `serve`, then click Reconnect in the popup
E_DAEMON_DOWN service down — run doctor, check the port
E_PORT        port in use — serve --port 8790, or edit config.json
E_ELEMENT     element missing or invisible — check with dom find, or use --force
E_TIMEOUT     page stuck — raise --timeout or run tab stop
E_PERM        restricted page (chrome://) — cannot be scripted
E_MEMORY      invalid memory file/fields/function definition — read the message; `mem path` locates the file
E_MEMORY_NOT_FOUND  no memory for that ID/name/title — use `mem list --all`
E_MEMORY_EXISTS     same title or function name already exists on this site — use `mem update <ref>`
E_FN          invalid function definition or return value mismatch
E_FN_ARGS     missing/unknown/mistyped call args (exit code 2) — see `mem show <ref>` for the signature
E_FN_VAR      ${...} variable not defined at runtime
E_FN_EXPECT   expect assertion timed out
E_FN_CALL     recursive call or call depth exceeded
E_CAPTURE     screenshot failed (DevTools attached, tab discarded, ...)
E_CONFIG / E_LANG  invalid config.json or language pack
E_SELECTOR / E_FRAME  bad selector syntax or frame not found
Garbled text  console is not UTF-8; main.py forces UTF-8 — try Windows Terminal
"Inject script failed" popup  expected on restricted pages
```

One-shot environment check: `python main.py doctor --json`.

For details on the connection: `python main.py status` shows reconnect count and, when the extension is offline, the
last disconnect time — telling you whether the service restarted or the browser reclaimed the worker. The server log
`logs/domate.log` records every `ws connected / ws disconnected`.

## 9. Limitations

- Synthetic events (`isTrusted=false`); strict anti-bot pages (banks, some logins) may reject them — these need a real
  input channel.
- Screenshots run silently in the background via CDP: no tab switching, no focus stealing, works while minimized, and
  covers the visible viewport only (no full-page capture). Chrome shows a "started debugging this browser" infobar;
  tabs with DevTools open cannot be captured.
- No network interception or proxying; use `js` with `fetch` for API data.
- Use one browser instance at a time.
- Sandboxed iframes without `allow-same-origin` may reject injection; fenced frames are unsupported. If a frame is not
  listed by `dom frames`, it cannot be controlled.
- Hung or unresponsive iframes are skipped automatically: frame probing and script injection are bounded by timeouts,
  so a stuck iframe never blocks top-frame commands; reload the page if needed.
