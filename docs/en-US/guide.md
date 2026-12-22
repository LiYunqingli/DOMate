# DOMate Guide

## 1. What it is

A terminal tool that drives your browser. A Python CLI talks to a Chrome/Edge extension over a local
WebSocket; the extension executes DOM reads, clicks, typing and script injection inside the page.

Design goals: one command per action, human-readable output by default, `--json` for machines,
stable error codes instead of free-form messages.

## 2. Install

Terminal: Python 3.8+, no third-party packages.

```
python main.py doctor
```

Both `daemon` and `browser` should be green. If the local service is not running, any command
auto-starts it in the background (detached; closing the terminal does not kill it). Logs: logs/domate.log.

Browser: open chrome://extensions, enable Developer mode, "Load unpacked", pick the `extension` folder.
The badge shows ON when connected.

### About reconnects

The extension talks to the local service over a WebSocket. It can only drop for two reasons: the
service process exited, or the browser reclaimed the extension's service worker. Both are handled,
so you should not notice them:

| Mechanism | What it does |
| --- | --- |
| Two-way keepalive (15s) | The service pings, the extension answers. Since Chrome 116, WebSocket traffic resets the service worker's 30-second idle timer, so the worker is never reclaimed while the heartbeat runs |
| Fast reconnect | Retries from 250ms, at most every 800ms, for 15 seconds — the socket reattaches as soon as the port reopens. Only after that does it back off to 1–5s |
| Command-side grace | A command that lands in the gap waits up to `command.connect_wait` (3.5s) instead of failing immediately. Normally never triggered |
| Event-driven reconnect | Switching tabs or windows, creating/closing tabs also triggers a reconnect attempt |

```
python main.py up            # ensure the service is up and wait for the extension
python main.py up --force    # restart the service first (after config changes)
```

`up` prints the elapsed time and returns almost instantly when everything is already connected.

## 3. Core concepts

### Selected tab

Most commands act on the selected tab; if none is selected, the active tab is used.

```
python main.py tab list
python main.py tab use 2        # by seq
python main.py tab use 120      # by tab id
python main.py tab use github   # by title/url fragment
python main.py dom text "css=h1" --tab 1   # one-off override
```

Selection is stored in ~/.domate/state.json. Tab ids change after a browser restart, so the tool
falls back to the active tab when the stored id no longer exists.

### Status title

While a command runs, the target tab title is prefixed with [Reading] / [Acting] / [Running]
(localized), then restored. Disable with `tab.status_title=false`.

### Selectors and indexes

```
#app .btn          CSS (default)
css=#app .btn      explicit CSS
text=Sign in       text match
xpath=//button[1]  XPath
3                  index from dom outline
```

Start with `dom outline`: it numbers links, buttons and inputs and tags them with `data-domate-idx`.
Then `click 3` clicks the third one — the shortest path for an AI agent.
Use `--index 2` to pick a specific match, or suffix `#btn@2`.

### Frames and --frame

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

### Memory and shortcuts

Long-term memories are stored per site (domain; scheme, path and `www.` are normalized away):

- `note`: site knowledge such as page layout, stable selectors and caveats.
- `shortcut`: replayable DOMate command steps (one command per line, without `python main.py`), with `{{variable}}` placeholders.

**Check memory before operating a site:**

```
python main.py mem recall https://example.com/orders   # URL / domain / keyword recall, bumps usage stats
python main.py mem recall                              # no argument: uses the selected tab URL
python main.py mem show <id>                           # full content and steps
```

`tab list` and `page` also hint how many memories exist for the current site; `mem recall` ranks by site match and keyword hits. On a miss it reminds you to save one after the task.

**Always save reusable memory before finishing (do not wait to be asked):**

Ask yourself whether what you learned will be needed next time. If any of these is true, run `mem add` immediately (or `mem update` an existing entry):

- A flow of 2+ steps worked (login, open course, search, submit form, export) -> save a `shortcut` with `{{param}}` placeholders; **save after the first success, do not wait for a second run**.
- You found stable selectors, URL patterns, wait conditions or pitfalls -> save a `note`; if it belongs to an existing shortcut, update that shortcut.
- The user says "next time / every time / remember / flow / help me open..." -> must save.
- A recalled memory went stale and you fixed it -> must `mem update`.
- Skip only pure one-off reads/lookups, temporary pages, unverified attempts, and secrets (passwords/tokens/cookies; use `{{pass}}` placeholders for login params).

Mention `Saved memory <id>: site / title` in your final reply.

**Create, update, delete:**

```
python main.py mem add --site example.com --title "Orders layout" \
  --content "Order table is #orders; export button text=Export" --tags orders,selectors

python main.py mem add --site example.com --title "Login flow" --steps @steps.txt
# steps.txt, one command per line:
#   type css=#user {{user}}
#   type css=#pass {{pass}}
#   click text=Sign in
#   dom wait "css=.user-info"

python main.py mem update <id> --content "New note"    # also --title/--site/--type/--tags/--steps
python main.py mem update <id> --disable               # hidden from recall
python main.py mem delete <id>
python main.py mem list --all                          # includes disabled (hidden by default)
```

**Run a shortcut:**

```
python main.py mem run <id> --dry-run                         # expand steps without executing
python main.py mem run <id> --var user=alice --var pass=xxx   # replaces {{user}} / {{pass}}
python main.py mem run <id> --continue                        # keep going after a failed step
```

**Parameterized shortcuts** (e.g. "Open course"):

```
python main.py mem add --site mooc1.chaoxing.com --title "Open course" \
  --steps '["goto https://mooc1.chaoxing.com/course/{{course_id}}"]'

python main.py mem run "Open course" --var course_id=123456
python main.py mem run "Open course" --var "course_name=Advanced Math I"
```

`{{name}}` placeholders are detected from the steps automatically and listed by `mem recall` / `mem show`.
Each value is substituted as a single argument, so values with spaces stay intact (add quotes in the step if the argument itself needs quoting).

Steps execute in-process through the normal command handlers using the selected tab and outer global options
(`--tab`, `--frame`, ...). It stops at the first failure by default; `--json` returns per-step `data` / `error` / duration.
Control commands (`mem`, `service`, `stop`, `serve`, `config`) are blocked inside shortcuts.

**Web manager:**

```
python main.py mem serve --open        # http://127.0.0.1:8900/ by default, local only
```

The page supports stats cards, keyword search, filters by site/type/tag, detail view, create, edit, enable/disable,
delete and JSON export.

**Do not store one-off actions.** Memories live in `~/.domate/memories.json` by default (override with
`memory.file` in `config.json`); use `mem export` / `mem import` to back up or migrate.

## 4. Workflows

Read an unfamiliar page:

```
python main.py page
python main.py dom tree --depth 3
python main.py dom outline
python main.py dom text "css=h1"
```

Fill a form:

```
python main.py type "css=#username" "admin"
python main.py type "css=#password" "@pwd.txt"
python main.py click "text=Sign in" --wait-nav
python main.py page
```

Wait for async rendering:

```
python main.py click "text=Search"
python main.py dom wait "css=.result-row" --timeout 15
python main.py dom wait "css=.loading" --gone
```

Extract data:

```
python main.py js "Array.from(document.querySelectorAll('.price')).map(e => e.innerText)"
```

Debug "click did nothing":

```
python main.py events --limit 20
python main.py console
python main.py dom info "css=#submit"
python main.py shot debug.png
```

## 5. Command map

```
service   serve / stop / status / doctor / config / version / help
autostart service install|uninstall|status|start|stop|restart
tabs      tab list|use|current|new|close|activate|title|reload|stop
read      dom tree|outline|html|text|find|attr|count|info|wait|frames
interact  click type key hover scroll select check uncheck focus fill
script    js / eval
page      page goto back forward reload shot console events
memory    mem recall|list|show|add|update|delete|run|serve|export|import|path
logs      log serve|stats|tail|path|clear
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

It shows KPIs (volume, failure rate, P50/P95/P99, events per minute), a stacked
timeline by level, level and category splits, a latency histogram, command ranking
(failure rate + P95), a weekday × hour heatmap, HTTP status codes, a live log stream,
a paged event table, failures, silent gaps, clients, tabs and the slowest calls.
Filter by level / category / keyword / time range / polling / failures, and export
the current selection as CSV. New lines arrive over SSE; the page reconnects by itself.

Rotation is controlled by `server.log_max_mb` (8 MB) and `server.log_keep` (3);
`dashboard.window` caps how many events stay in memory (30000 by default).

## 7. Configuration

```
language             zh-CN / en-US
server.port          8765 by default
server.token         when set, the extension must use the same token
server.auto_start    auto-spawn the service
server.log_level     debug / info / warn / error
server.log_json      structured log path, logs/domate.jsonl
server.log_max_mb    rotate after this size
dashboard.port       dashboard port, 8899 by default
dashboard.window     events kept in memory
memory.file          memory file path, ~/.domate/memories.json by default
memory.web_host      memory web manager listen address, 127.0.0.1 by default
memory.web_port      memory web manager port, 8900 by default
command.timeout      default timeout in seconds
command.retry        retries on timeout (set 0 for mutating commands)
tab.status_title     toggle the title prefix
security.allow_js    disable js/eval when false
security.allow_nav   disable goto/back/forward when false
```

```
python main.py config set server.port 8790
python main.py config get language
python main.py config reset
```

Change the port in the extension options too.

## 8. Troubleshooting

E_NO_BROWSER  extension not connected — start the service, then click Reconnect in the popup.
E_DAEMON_DOWN service down — run doctor, check the port.
E_PORT        port in use — serve --port 8790.
E_ELEMENT     element missing or invisible — check with dom find, or use --force.
E_TIMEOUT     page stuck — raise --timeout or run tab stop.
E_PERM        restricted page (chrome://) — cannot be scripted.
E_MEMORY      invalid memory file/fields or shortcut steps — read the message; `mem path` locates the file.
E_MEMORY_NOT_FOUND  no memory for that ID/title — use `mem list --all`.
E_MEMORY_EXISTS     same title already exists on this site — use `mem update <id>`.

## 9. Limitations

- Synthetic events (isTrusted=false); strict anti-bot pages may reject them.
- Screenshots run silently in the background via CDP: no tab switching, no focus stealing, and they work while the window is minimized. They cover the visible viewport only (no full-page capture). Chrome shows a "started debugging this browser" infobar; tabs with DevTools open cannot be captured.
- No network interception.
- Use one browser instance at a time.
- Sandboxed iframes without `allow-same-origin` may reject injection; fenced frames are unsupported. If a frame is not listed by `dom frames`, it cannot be controlled.
- Hung or unresponsive iframes are skipped automatically: frame probing and script injection are bounded by timeouts, so a stuck iframe never blocks top-frame commands; reload the page if needed.
