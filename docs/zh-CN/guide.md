# DOMate 使用指南

## 一、它解决什么问题

浏览器是 AI 最容易「够到」的界面，但让模型直接操作页面有三件事必须做对：
一要知道页面上有什么，二要能点得准，三要知道操作有没有生效。
DOMate 把这三件事拆成稳定的命令：读取（dom *）、交互（click/type/...）、验证（page/console/events/shot）。

设计取向是「给 AI 用的终端工具」：
- 每条命令一个动作，执行完就退出；
- 默认输出人能读的表格/文本，加 --json 输出结构化结果；
- 失败有稳定错误码（E_ELEMENT、E_TIMEOUT、E_NO_BROWSER 等），不用去猜文案。

## 二、安装与启动

终端侧只需要 Python 3.8+，不装任何第三方包。

```
python main.py doctor
```

看到 daemon 与 browser 都是 ✔ 就绪。第一次跑命令时如果服务没起，工具会自动在后台拉起
（进程脱离终端，关掉命令行也不会断），日志在 logs/domate.log。

想让它真正「一直在后台」，装成系统级自启服务：

```
python main.py service install     # 注册 + 立即启动
python main.py service status
```

之后登录就自动起来，命令只管连。先看它要做什么：`python main.py service install --dry-run`。

### 连接的真相

命令是「一条一个进程」，但**不是**「一条一次连接」：

```
命令进程 ──HTTP(短连接)──▶ 常驻服务 ──WebSocket(长连接)──▶ 插件
```

- 命令进程只做两件事：把动作发出去、把结果打出来，然后退出；
- 常驻服务是**独立进程**，命令退出它还在，插件和它之间的 WebSocket 一直挂着；
- 所以第二个命令不需要重新握手，除非服务本身退出过（被关掉、机器重启、装服务前忘了起）。

如果观察到「每条命令都在连」，先看 `python main.py status`：`服务` 那行的 pid 变了就是服务在反复重启，
再看 `logs/domate.log` 里有没有端口冲突或异常退出。

浏览器侧：chrome://extensions → 开发者模式 → 加载已解压的扩展程序 → 选 extension 目录。
插件图标显示 ON 表示已连上本地服务。

### 关于「重连」

插件和服务之间是一条本地 WebSocket。会断的只有两种情况：服务进程退出，或者浏览器把插件的
后台线程回收了。这两种都已经处理掉了，正常情况下你感知不到：

| 机制 | 作用 |
| --- | --- |
| 双向保活（15 秒） | 服务端定时发 ping、插件回 pong。Chrome 116+ 规定 WebSocket 收发消息会重置后台线程的 30 秒空闲计时，所以只要心跳不断，后台线程就不会被回收，连接也就不会断 |
| 空闲不误杀 | 判死看的是「多久没收到任何字节」（默认 60 秒），不是「读了几次超时」。插件被浏览器节流、pong 晚到几十秒时，连接不会被服务端切断 |
| 快速重连 | 真断了，从 250ms 开始重试，最多 800ms 一次，持续 15 秒；服务一端口就绪就能连上。超过 15 秒（服务确实关了）才退到秒级，最长 5 秒 |
| 命令侧宽限 | 命令恰好落在断线空窗里不会立刻失败，会最多等 3.5 秒把重连接住（`command.connect_wait`）。正常情况下一次都不触发 |
| 事件补连 | 切标签、切窗口、新建/关闭标签页都会顺便补连一次，比等定时器快得多 |

想连这一小段等待也省掉，可以在批量操作前预热一次：

```
python main.py up            # 确保服务在跑，并等到插件连上
python main.py up --force    # 改过 config.json 后重启服务再等
```

`up` 会打印耗时；服务已经就绪时几乎立即返回。日常单条命令不需要它。

如果要让服务长期常驻（比如当作后台能力给别的程序调用），用 `service install` 托管：
Windows 写「启动」文件夹的 VBS（登录时用 pythonw 静默启动），Linux 写 systemd user unit，
macOS 写 launchd LaunchAgent。不过即使不做，任何一条命令都会自动把服务拉起来，只是那条命令要多花零点几秒。

## 三、核心概念

### 1. 标签页与「选中」

几乎所有命令都作用于「当前选中的标签页」。没选中时默认用浏览器当前活动标签页。

```
python main.py tab list
python main.py tab use 2        # 按列表序号
python main.py tab use 120      # 按标签页 ID
python main.py tab use github   # 按标题/地址片段
```

单条命令想临时换目标，用 --tab：

```
python main.py dom text "css=h1" --tab 1
```

选中的标签页记在 ~/.domate/state.json，浏览器重启后 ID 会变，工具会自动回落到活动标签页。

### 2. 状态标题

命令执行时，目标标签页的标题会被临时加上前缀：读取类显示 [读取中]，交互类显示 [操作中]，
脚本类显示 [执行中]，结束后恢复原标题。这样即使同时开着多个页面，也能一眼看出工具在操作哪个。
可以在 config.json 里用 tab.status_title=false 关掉。

### 3. 选择器与索引

四种写法任选：

```
#app .btn                 CSS（默认）
css=#app .btn             显式 CSS
text=登录                  文本匹配
xpath=//button[1]         XPath
3                         索引（来自 dom outline）
```

具体选哪一个，建议先用 `dom outline`：

```
python main.py dom outline
```

它会把链接、按钮、输入框、可点击区域编号列出来，并在页面上打上 data-domate-idx 标记。
此后 `python main.py click 3` 就是点第 3 个，不用再拼选择器——这是给 AI 用的最短路径。

需要在一组匹配里挑具体某个时，用 --index：

```
python main.py click "css=.item" --index 2
```

### 4. iframe 与 --frame

插件会把内容脚本注入页面里的每一个 frame（含跨域 iframe、`srcdoc` / `about:blank`）。
大多数情况下不需要关心 frame 的存在：

- `dom outline` 跨所有 frame 统一编号，索引表里带 `frame` 列，`click 3` 会直接落到元素所在的 frame。
- 带选择器的命令自动定位：顶层优先，顶层没有再去各个 iframe 里找。
- `dom wait` 跨 frame 轮询：任意 frame 命中即算出现，`--gone` 要求所有 frame 都没有。
- `act.key` 自动发给当前持有焦点的 frame。

需要明确指定或排查时：

```
python main.py dom frames                          # 列出所有 frame（frameId / URL / 标题）
python main.py click "css=.pay-btn" --frame 12     # 按 frameId
python main.py dom text "css=h1" --frame "checkout"  # 按 URL 片段
python main.py js "document.title" --frame top     # 顶层
```

所有命令都接受全局参数 `--frame`；不传时按上面的规则自动定位。

### 5. 记忆：站点函数与站点知识

按网站（域名，自动忽略协议、路径和 www.）保存长期记忆，跨会话复用，分两类：

- `fn` **函数记忆**：站点上的一个可调用函数。有函数名（`site/name` 唯一）、参数/返回值签名、结构化操作体（`ops`）。
  调用时按签名校验参数、补默认值，返回 JSON 结果，并带每步 trace 便于排错。
- `note` **站点知识**：纯文字说明（页面结构、稳定选择器、URL 规律、等待条件、踩坑）。不能执行，只供阅读。

**操作某网站前先查：**

```
python main.py mem recall https://example.com/orders   # 按 URL / 域名 / 关键词召回，函数会列出签名
python main.py mem recall                              # 省略参数时用当前选中标签页地址
python main.py mem show example.com/search_order       # 看签名、参数、返回值、操作体
```

**调用函数：**

```
python main.py mem call example.com/search_order --arg kw=手机 --arg page=2 --json
python main.py mem call example.com/search_order --arg kw=手机 --dry-run   # 只展开调用计划
python main.py mem call example.com/search_order --args '{"kw":"手机"}'    # 一次传多个参数
```

- 参数按 `params` 声明的类型转换（`string/int/number/bool/list/object/any`），缺必填参数或类型不符直接报错（退出码 2）。
- `--json` 输出 `result` / `trace` / `elapsed_ms`；失败时输出 `error`（带 `step` 与 `op`）和 `data.steps`（已执行步骤）。
- 默认沿用当前选中标签页与 `--tab` / `--frame`。

**定义一个函数**（写 JSON 文件，`--fn @file.json`）：

```json
{
  "name": "search_order",
  "title": "搜索订单",
  "doc": "在订单页按关键词搜索并返回行数",
  "params": [
    {"name": "kw", "type": "string", "required": true, "desc": "关键词"},
    {"name": "page", "type": "int", "default": 1}
  ],
  "returns": {"count": "int", "url": "string"},
  "ops": [
    {"op": "goto", "url": "https://example.com/orders?page=${args.page}"},
    {"op": "type", "target": {"css": "#q"}, "text": "${args.kw}"},
    {"op": "click", "target": {"text": "查询"}},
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

**ops 语法**

- 每个元素是一次操作调用：`{"op": "名称", 具名字段...}`；保存时校验操作名、必填字段、未声明参数引用。
- 目标元素用对象：`{"css": "#id"}`、`{"text": "登录"}`、`{"xpath": "//button"}`、`{"index": 3}`，可加 `"index": 2`
  选第 n 个（也接受 `"css=#id@2"` 这样的字符串简写）。`--frame` 或 op 的 `"frame"` 字段可指定 iframe。
- 变量：`${args.名称}` 调用参数、`${vars.名称}` 局部变量（`set` / `each` 写入）、`${steps.名称}` 某步 `as` 绑定的结果，
  可继续取字段 `${steps.row.text}`。整串就是一个表达式时保留原始类型（int/list/object…），嵌在字符串里做插值。
- 数据流：给任意 op 加 `"as": "名字"`，把该步的主结果绑定下来供后续 / `return` 引用。
- `return` 返回最终结果；声明了 `returns` 会校验字段存在与类型。没写 `return` 结果为 `null`。

| op | 作用 | 字段（必填加粗） | 绑定结果 |
| --- | --- | --- | --- |
| `goto` | 打开网址 | **url**, wait | 导航结果 {url, title} |
| `back` / `forward` / `reload` | 后退 / 前进 / 刷新 | steps / steps / hard | 导航结果 |
| `click` | 点击 | **target**, double, right, force, wait_nav | 执行摘要 |
| `type` | 输入文本 | **target**, **text**, clear, submit, delay | 执行摘要 |
| `key` | 按键 | **keys**（如 `Enter`、`Ctrl+A`） | 执行摘要 |
| `hover` / `focus` | 悬停 / 聚焦 | **target** | 执行摘要 |
| `scroll` | 滚动 | target, by, top, bottom, smooth | 执行摘要 |
| `select` | 下拉选择 | **target**, value, label, option_index | {value, label} |
| `check` / `uncheck` | 勾选 / 取消 | **target** | 执行摘要 |
| `fill` | 批量填表 | **fields**：{选择器: 值} 或 [{target, text}] | 执行摘要 |
| `text` / `html` | 读文本 / HTML | **target** | 字符串 |
| `attr` | 读属性 | **target**, **name** | 字符串或 null |
| `count` | 统计匹配数 | **target** | int |
| `find` | 找元素列表 | **target**, limit | 元素列表 |
| `info` | 元素详情 | **target** | 详情对象 |
| `wait` | 等元素/文本出现或消失 | target 或 text, gone, timeout | bool（超时不报错） |
| `expect` | 同 wait，但超时报 E_FN_EXPECT 中止 | target 或 text, gone, timeout, message | true |
| `eval` / `js` | 页面脚本求值 / 注入 | **code**, isolated(js) | JS 返回值 |
| `set` | 写局部变量 | **name**, **value** | value |
| `if` | 条件分支 | **when**, **then**[ops], else[ops] | null |
| `each` | 遍历列表 | **items**, **do**[ops], var, index, collect | 次数；给了 collect 则结果列表 |
| `call` | 调用另一个函数 | **fn**, args | 被调函数返回值 |
| `return` | 结束并返回 | **value** | value |

约束：`call` 不能循环调用（同一函数出现在调用栈上直接报 E_FN_CALL），最大深度 8；`return` 不能写在 `each` 的子步骤里；
`mem` / `service` 这类控制命令不在操作集里，函数只能驱动页面。

**任务完成后必须沉淀记忆（不要等用户要求）：**

汇报结果前自问「这次摸到的东西下次还用不用得上」，满足任一条就立刻 `mem add`（已有条目用 `mem update`）：

- 跑通 2 步及以上的流程（登录、打开课程、搜索、提交表单、导出）→ 存 `fn`，把变化的输入声明成 `params`；**跑通一次就存，不用等第二次**。
- 摸清稳定选择器、URL 规律、等待条件或坑 → 存 `note`；属于已有函数的补充直接 `mem update`。
- 用户说「以后 / 每次 / 下次 / 记住 / 流程 / 帮我打开…」→ 必须存。
- `recall` 命中的记忆过时但被你修好 → 必须 `mem update`。
- 不写的情况：纯一次性读取/查询、临时页面、未验证方案、密码 / token / cookie 等敏感值（登录密码做成参数，调用时再传）。

保存后在最终回复里说明「已保存记忆 <id>：站点 / 标题」。

**站点知识（note）的增改删：**

```
python main.py mem add --site example.com --title "订单页结构" \
  --doc "订单表格在 #orders，导出按钮 text=导出" --tags 订单,选择器
python main.py mem update <id> --doc "新说明"          # 也可改 --title/--site/--tags/--fn/--ops...
python main.py mem update <id> --disable               # 禁用后 recall 不再返回
python main.py mem delete <id>
python main.py mem list --all                          # 列出全部（默认隐藏已禁用）
```

**可视化网页：**

```
python main.py mem serve --open        # 默认 http://127.0.0.1:8900/，仅监听本机
```

页面支持统计卡、关键词搜索、按站点/类型/标签筛选、查看函数签名与操作体、新建/编辑（JSON 编辑参数、返回值、操作体）、启用/禁用、删除、导出 JSON。

**注意：** 一次性操作不要创建记忆。记忆数据默认存 `~/.domate/memories.json`（旧版 v1 文件首次读取时会备份为 `.v1.bak.json` 并弃用），
可用 `config.json` 的 `memory.file` 修改；可用 `mem export` / `mem import` 备份迁移。

## 四、典型工作流

### 场景 A：读懂一个陌生页面

```
python main.py page                       # 地址、标题、视口、元素统计
python main.py dom tree --depth 3         # 结构骨架
python main.py dom outline                # 能点的东西
python main.py dom text "css=h1"          # 关键文案
```

### 场景 B：填表并提交

```
python main.py dom outline                       # 找到输入框索引
python main.py type "css=#username" "admin"
python main.py type "css=#password" "@pwd.txt"   # 密码放文件，不进 shell 历史
python main.py click "text=登录" --wait-nav
python main.py page                              # 确认跳转
```

或者一次填多个字段：

```
python main.py fill "css=#username=admin" "css=#email=a@b.com"
```

### 场景 C：等异步渲染

单页应用常见「点完之后列表才出来」：

```
python main.py click "text=查询"
python main.py dom wait "css=.result-row" --timeout 15
python main.py dom text "css=.result-row:first-child"
```

反向等待（等 loading 消失）：

```
python main.py dom wait "css=.loading" --gone --timeout 20
```

### 场景 D：抓数据

```
python main.py js "Array.from(document.querySelectorAll('.price')).map(e => e.innerText)"
python main.py js @extract.js > data.json
```

js 的返回值会自动做序列化：DOM 节点转成 outerHTML，循环引用标记出来，函数变成 [Function]。

### 场景 E：排查「点了没反应」

```
python main.py events --limit 20     # 看点击/输入是否真的发生了
python main.py console               # 看页面有没有报错
python main.py dom info "css=#submit"  # 看元素是否被遮挡/禁用
python main.py shot debug.png        # 截图确认
```

如果元素不可见或被遮挡，`click` 会拒绝执行；确认要强制点，加 --force。

### 场景 F：把稳定流程存成函数并复用

```
python main.py mem recall example.com                       # 先查有没有现成函数
# 把流程写成 search_order.json（见「三、5. 记忆」的示例），然后：
python main.py mem add --site example.com --fn @search_order.json
python main.py mem call example.com/search_order --arg kw=手机 --dry-run
python main.py mem call example.com/search_order --arg kw=手机 --json
```

一次性操作不要保存；只把反复要用的站点知识或流程沉淀下来。

## 五、命令速查

服务与配置

```
up / serve / stop / status / doctor / config / version / help
```

后台服务（开机自启、启停、状态）

```
service install / service uninstall / service status / service start / service stop / service restart
```

标签页

```
tab list / tab use / tab current / tab new / tab close
tab activate / tab title / tab reload / tab stop
```

读取

```
dom tree      结构树，--depth 控层数，--max 控节点数
dom outline   可交互元素 + 索引
dom html      元素 HTML
dom text      可见文本
dom find      匹配列表（序号/位置/可见性）
dom attr      单个属性
dom count     匹配数量
dom info      详细信息
dom wait      等待出现/消失（跨 frame）
dom frames    列出页面内所有 frame（含跨域 iframe）
```

交互

```
click         --double / --right / --force / --wait-nav / --index
type          --append / --submit / --delay
key           Enter、Ctrl+A、Ctrl+Shift+Enter
hover / scroll / select / check / uncheck / focus / fill
```

脚本

```
js     注入并求值（主世界）
eval   同 js，面向「取一个值」
```

页面

```
page / goto / back / forward / reload / shot / console / events
```

记忆

```
mem recall     按 URL / 域名 / 关键词召回站点记忆（函数列出签名）
mem list       列出记忆，--site / --type fn|note / --tag / --q / --all
mem show       查看单条详情（签名、参数、返回值、ops / 正文）
mem add        创建记忆：--fn @file.json 或 --ops/--name/--params/--returns；note 用 --doc
mem update     修改字段或 --enable / --disable，--fn 可整体替换函数定义
mem delete     删除记忆
mem call       调用函数：--arg 名称=值 / --args JSON / --dry-run / --json
mem serve      启动可视化管理网页（默认 8900，--open 自动开浏览器）
mem export     导出 JSON；mem import 导入；mem path 查看记忆文件位置
```

日志

```
log serve     打开实时看板（--open 自动开浏览器，--port 换端口）
log stats     终端看 KPI、分类、命令排行、最近失败
log tail      -n 条数 / -f 跟踪 / --level / --cat / --q
log path      日志文件路径、大小、轮转档
log clear     归档（重命名，不删除），-y 跳过确认
```

## 六、日志与看板

每条事件会同时写两份文件：

```
logs/domate.jsonl   结构化事件，一行一个 JSON，看板的数据源
logs/domate.log     人类可读文本，tail / grep 用
```

JSONL 里固定带 `ts / t / lv / cat / ev / src / pid`，其余字段按事件类型补：

```
cat=net   method path status bytes dur_ms poll remote       HTTP 请求
cat=cmd   action ok dur_ms code tab tab_title cid retry     命令分发（含每次重试）
cat=ws    cid kind tabs error                               连接生命周期
cat=cli   argv exit ok dur_ms cwd                           终端调用
cat=sys   msg                                              启动、退出、绑定失败
```

一条命令从 CLI 到浏览器再回来，会产生 `cli/invoke` → `net/http` → `cmd/rpc` →
`cmd/dispatch` 几条事件，用 `--q <action>` 或看板的「命令排行」串起来看。

看板本身是只读的，不需要服务在跑：

```
python main.py log serve --open
```

页面能力：KPI（总量/失败率/P50-P95-P99/近 60 秒速率）、按级别堆叠的时间线、
级别与分类分布、耗时直方图、命令排行（失败率 + P95）、星期 × 小时热力图、
HTTP 状态码、实时日志流、可加载更多的全量事件表、失败明细、静默期、客户端与
标签页统计、最慢命令；支持按级别/分类/关键字/时间范围/是否含轮询/只看失败筛选，
可导出当前筛选结果为 CSV。新日志通过 SSE 推送，断线自动重连。

日志轮转由 `server.log_max_mb`（默认 8MB）与 `server.log_keep`（默认 3 份）控制；
`dashboard.window` 决定内存里保留多少条事件（默认 30000），日志再大页面也不卡。

## 七、配置

config.json 常用项：

```
language                终端语言 zh-CN / en-US
server.host             服务监听地址，默认 127.0.0.1
server.port             服务端口，默认 8765
server.token            访问令牌，非空时插件需填同样的值
server.auto_start       命令执行时是否自动拉起服务
server.poll_timeout     长轮询超时（秒），默认 25
server.idle_exit_minutes 空闲多少分钟后自动退出，0 = 永不退出
server.keepalive_seconds 服务端保活间隔（秒），默认 15，应小于 30
server.silence_seconds  多久收不到任何字节判定连接僵死，0 = 自动
server.log_level        日志级别 debug / info / warn / error
server.log_file         文本日志路径，默认 logs/domate.log
server.log_json         结构化日志路径，默认 logs/domate.jsonl
server.log_max_mb       单个日志文件超过多少 MB 轮转
server.log_keep         轮转保留几份旧档
dashboard.host          日志看板监听地址，默认 127.0.0.1
dashboard.port          看板端口，默认 8899
dashboard.window        看板内存窗口条数
command.timeout         默认命令超时（秒）
command.retry           超时重试次数（读命令幂等，写命令默认 0）
command.default_wait    dom wait 的默认等待秒数
command.connect_wait    插件重连宽限期（秒）
tab.status_title        是否在标题栏显示「读取中/操作中/执行中」
tab.title_flash_ms      操作结束后状态标题停留时间（毫秒）
tab.default_width/height 新建窗口默认尺寸
output.color            颜色 auto / always / never
output.format           默认输出格式，默认 text
output.max_text         终端单次输出的文本上限
output.max_nodes        dom tree 默认节点上限
security.allow_js       false 时禁用 js/eval
security.allow_nav      false 时禁用 goto/back/forward
security.allow_file     false 时禁止 @文件 参数读取
screenshot.dir          截图默认保存目录
memory.file             记忆文件路径，默认 ~/.domate/memories.json
memory.web_host         记忆管理网页监听地址，默认 127.0.0.1
memory.web_port         记忆管理网页端口，默认 8900
```

改配置用命令，避免手抖改坏 JSON：

```
python main.py config set server.port 8790
python main.py config get language
python main.py config reset
```

换端口后插件设置页的端口要同步改。

## 八、排错

E_NO_BROWSER    插件没连上。看插件图标是否 ON；先 `python main.py serve` 再点插件「重新连接」。
E_DAEMON_DOWN   服务没起来。`python main.py doctor` 看端口是否被占。
E_PORT          端口冲突。`python main.py serve --port 8790`，或改 config.json。
E_ELEMENT       元素不存在或不可见。用 `dom find` 确认，必要时 --force。
E_TIMEOUT       页面卡住。放大 `--timeout`，或 `tab stop` 中断加载。
E_PERM          chrome:// 等受限页面，插件无权注入。
E_MEMORY        记忆文件损坏、字段或函数定义不合法；看错误信息修正，`mem path` 可定位文件。
E_MEMORY_NOT_FOUND  找不到对应 ID/名称/标题的记忆；用 `mem list --all` 查可用 ID。
E_MEMORY_EXISTS 同一站点已有同名记忆；改用 `mem update <id>` 修改。
E_FN            函数定义或返回值不符合声明。
E_FN_ARGS       缺少、未知或类型不符的调用参数（退出码 2）；`mem show <ref>` 看签名。
E_FN_VAR        运行时引用了未定义的 ${...} 变量。
E_FN_EXPECT     expect 断言超时。
E_FN_CALL       递归调用或调用深度超过 8。
E_CAPTURE       截图失败：页面被 DevTools 占用、标签页休眠等。
E_CONFIG / E_LANG  config.json 或语言包有误，检查文件内容。
E_SELECTOR / E_FRAME  选择器语法错误或找不到指定 frame。
中文乱码        控制台编码不是 UTF-8；main.py 已强制 UTF-8，若仍异常请换 Windows Terminal。
插件报「无法在该页面注入脚本」  正常限制，换个普通网页即可。

自检命令一次性看全：`python main.py doctor --json`。

连接状态想看细一点：`python main.py status` 会给出重连次数；插件离线时还会显示上次断开的时间，
可以据此判断是服务重启过还是浏览器回收了插件的后台线程。服务端日志 `logs/domate.log` 里
每次 `ws connected / ws disconnected` 都有记录。

## 九、限制

- 合成的鼠标/键盘事件 isTrusted=false，强风控站点（银行、部分登录）可能拒绝；这类需要真实输入通道。
- 截图在后台静默执行（CDP），不切标签页、不抢焦点，窗口最小化也能截；只有可视区域，没有整页截图。Chrome 会显示「开始调试此浏览器」提示条，开着 DevTools 的标签页无法截图。
- 不做网络抓包，也不代理流量；需要接口数据请用 js 调 fetch 或走其它工具。
- 同一时刻建议只连一个浏览器实例。
- 无 `allow-same-origin` 的沙箱 iframe 可能无法注入，fenced frame 不支持；`dom frames` 里列不出来的 frame 操作不了。
- 卡死或无响应的 iframe 会被自动跳过：frame 探测与脚本注入都有超时，不会因为个别 iframe 拖住顶层命令；必要时 reload 页面恢复。
