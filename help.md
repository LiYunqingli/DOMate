# 环境

python.exe 所在目录: D:\APP\Python313\python.exe
main.py 所在目录: D:\Program\repository\DOMate\main.py

# 启动前准备

开始使用前第一步就是执行python main.py service install 注册安装服务。

# 启动前了解工具用法

执行 python main.py help 查看工具帮助信息

# 启动完成

根据用户要求完成对应任务

# 跨域 iframe 支持

页面内的跨域 iframe（含 srcdoc / about:blank）已统一支持，无需额外配置：

- `python main.py dom frames`：列出页面内全部 frame（frameId、URL、标题、是否顶层、是否持有焦点）。
- `python main.py dom outline`：跨 frame 聚合可交互元素，索引全局连续编号；直接 `python main.py click <索引>` 即可，不用关心元素在哪个 frame。
- 需要显式指定时，任意命令都可加全局参数 `--frame <frameId | URL片段 | top | 0>`：
  - `python main.py dom text "css=h1" --frame 7`
  - `python main.py click "css=.pay-btn" --frame "checkout"`
  - `python main.py js "document.title" --frame top`
- 不传 `--frame` 时自动定位：带选择器的动作交给第一个匹配的 frame；按键（`key`）交给当前持有焦点的 frame；其它默认顶层。
- 限制：无 `allow-same-origin` 的沙箱 iframe 可能无法注入；fenced frame 不支持；`dom frames` 里列不出来的 frame 无法操作；卡死/无响应的 iframe 会被跳过，不影响顶层页面命令。

# 记忆功能（每次站点任务都要执行）

记忆按站点保存长期信息，分两类：

- `fn` 函数记忆：站点上的一个可调用函数。有函数名（`site/name`）、`params` 参数签名、`returns` 返回值声明、`ops` 结构化操作体（一组 `{op: ...}` 调用）。用 `mem call` 调用，拿回 JSON 结果。
- `note` 站点知识：纯文字（页面结构、稳定选择器、URL 规律、等待条件、踩坑）。不能执行。

**操作前查、完成后存是默认动作，不需要用户要求。**

## 1. 操作前先查（必做）

- 调用任何页面命令前，先 `python.exe main.py mem recall <url或域名>`；已 `tab use` 选中标签页时可省略参数：`python.exe main.py mem recall`。
- 命中 `fn`：`mem recall` / `mem show` 会给出签名，如 `search_order(kw: string, page?: int = 1) → {count: int}`。直接调用：
  `python.exe main.py mem call <site>/<name> --arg kw=手机 --arg page=2 --json`
  参数名就是签名里的名字；值会按类型转换；不确定先 `--dry-run` 看展开后的调用计划；`--args '{"kw":"手机"}'` 一次传多个。
- 命中 `note`：`python.exe main.py mem show <id>` 读正文。
- `mem call` 失败时 `--json` 返回 `error`（带 `step` / `op`）和 `data.steps`（已执行步骤），按报错修记忆或换参数重试。

## 2. 任务完成后默认写记忆（必做，别省略）

汇报结果前，自问「这次摸到的东西下次还用不用得上？」满足任一条就**立刻** `mem add`（已有条目则 `mem update`）：

- 跑通了一个 2 步及以上的流程（登录、打开某类页面、搜索、提交表单、导出数据）→ 存 `fn`：把变化的值声明成 `params`，操作体写成 `ops`。**跑通一次就可以存，不要等做第二次。**
- 找到了稳定选择器、URL 规律、页面结构、必须等待的条件或避坑方法 → 存 `note`；属于已有 fn 的补充，直接 `mem update` 写进说明（`--doc`）或改进 `ops`。
- 用户说「以后」「每次」「下次」「帮我打开 / 登录 / 查」「记住」「流程」→ 必须存。
- `mem recall` 命中的记忆失效或过时，你现场修好了 → 必须 `mem update`（改 `--fn @new.json` 或 `--doc`）。
- 同一个站点第二次做同类操作却发现上次没存 → 这次必须补上。

**什么时候不写**：纯一次性读取或查询、临时测试页、未验证成功的方案、密码 / token / cookie 等敏感值（登录密码做成参数，调用时再传）。拿不准时：写一条精简 `note`（一两句即可），比空手强。

保存后在最终回复里说明「已保存记忆 <id>：站点 / 标题」。

## 3. 怎么写

### 函数记忆（fn）—— 写一个 JSON 文件，再 `--fn @file.json`

```json
{
  "name": "open_course",
  "title": "打开课程",
  "doc": "进入指定课程页并等待标题出现",
  "params": [
    {
      "name": "course_id",
      "type": "string",
      "required": true,
      "desc": "课程 ID"
    },
    { "name": "course_name", "type": "string", "required": true }
  ],
  "returns": { "opened": "bool", "title": "string" },
  "ops": [
    {
      "op": "goto",
      "url": "https://mooc1.chaoxing.com/course/${args.course_id}"
    },
    { "op": "click", "target": { "text": "${args.course_name}" } },
    {
      "op": "expect",
      "target": { "css": ".course-title" },
      "timeout": 8,
      "as": "t"
    },
    { "op": "text", "target": { "css": ".course-title" }, "as": "title" },
    { "op": "return", "value": { "opened": true, "title": "${steps.title}" } }
  ]
}
```

```
python.exe main.py mem add --site mooc1.chaoxing.com --fn @open_course.json
python.exe main.py mem call mooc1.chaoxing.com/open_course --arg course_id=123456 --arg course_name=高等数学 --json
python.exe main.py mem call open_course --arg course_id=123456 --arg course_name=高等数学 --dry-run
```

ops 规则（保存时校验，写错会直接报 E_FN 并指出第几步哪个字段）：

- 每个 op 是 `{"op": "名称", 具名字段...}`，字段名不要自造，按下面的表来。
- target 元素用对象：`{"css": "#id"}`、`{"text": "登录"}`、`{"xpath": "//button"}`、`{"index": 3}`，可加 `"index": 2` 取第 2 个；也接受 `"css=#id@2"` 字符串。
- 变量：`${args.参数名}`（调用参数）、`${vars.变量名}`（`set` / `each` 写入）、`${steps.名字}`（某 op 加 `"as": "名字"` 绑定的主结果），支持 `${steps.名字.字段}`。整串是变量时保留原类型（int/list/object），嵌在字符串里做插值。
- 数据流：给 op 加 `"as": "名字"` 绑定该步结果；`{"op":"return","value":{...}}` 返回最终对象（声明了 `returns` 会校验字段和类型）。没写 return 结果是 `null`。
- 等待：`expect` 等待并断言（超时报 E_FN_EXPECT 中止），`wait` 只等不报错（绑定 bool）。
- 组合：`set`（写局部变量）、`if`（`when` / `then` / `else`）、`each`（`items` / `do` / `var` / `collect` / `as`，`return` 不能写在 each 里）、`call`（`fn` / `args` 调另一个函数，不能递归，深度上限 8）。
- 可用 op（字段必填加粗）：

| op                      | 字段                                                 | 绑定结果       |
| ----------------------- | ---------------------------------------------------- | -------------- |
| goto                    | **url**, wait                                        | 导航结果       |
| back / forward / reload | steps / steps / hard                                 | 导航结果       |
| click                   | **target**, double, right, force, wait_nav           | 执行摘要       |
| type                    | **target**, **text**, clear, submit, delay           | 执行摘要       |
| key                     | **keys**                                             | 执行摘要       |
| hover / focus           | **target**                                           | 执行摘要       |
| scroll                  | target, by, top, bottom, smooth                      | 执行摘要       |
| select                  | **target**, value, label, option_index               | {value,label}  |
| check / uncheck         | **target**                                           | 执行摘要       |
| fill                    | **fields**（{选择器:值} 或 [{target,text}]）         | 执行摘要       |
| text / html             | **target**                                           | 字符串         |
| attr                    | **target**, **name**                                 | 字符串或 null  |
| count                   | **target**                                           | int            |
| find                    | **target**, limit                                    | 元素列表       |
| info                    | **target**                                           | 详情对象       |
| wait / expect           | target 或 text, gone, timeout（expect 还可 message） | bool / true    |
| eval / js               | **code**, isolated(js)                               | JS 返回值      |
| set                     | **name**, **value**                                  | value          |
| if                      | **when**, **then**, else                             | null           |
| each                    | **items**, **do**, var, index, collect, as           | 次数或结果列表 |
| call                    | **fn**, args                                         | 被调函数返回值 |
| return                  | **value**                                            | value          |

- 也可以 `--ops @ops.json` 只给操作数组，配合 `--name` / `--params` / `--returns` / `--doc` / `--tags`；`--fn` 的 JSON 里也能带 `title` / `tags` / `params` / `returns`。
- 修改：`mem update <site/name> --fn @new.json` 整体替换，或 `--ops @ops.json` / `--doc "..."` / `--params ...` / `--disable`。

### 站点知识（note）

`python.exe main.py mem add --site example.com --title "订单页结构" --doc "表格在 #orders，导出按钮 text=导出" --tags 订单,选择器`

### 管理

- 修改 / 启停 / 删除：`mem update <ref> --doc ... / --fn @f.json / --disable / --enable`、`mem delete <ref>`；查看全部 `mem list --all`；看详情 `mem show <site/name>`。
- `ref` 可以写 `site/name`、函数名（同名唯一时）、ID（可前缀）或标题。
- 可视化网页：`python.exe main.py mem serve --open`（默认 http://127.0.0.1:8900/，可筛选、搜索、新建、编辑、删除）；记忆文件在 `~/.domate/memories.json`。

# 注意

1. 如非必要尽量避免使用截图，优先读取网页结构/抓取页面的图片元素
2. 务必注意记忆功能的说明，积极使用。优先使用函数记忆
