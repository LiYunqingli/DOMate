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

记忆按站点保存长期信息：`note` 存站点知识（页面结构、稳定选择器、URL 规律、等待条件、踩过的坑），`shortcut` 存可回放的操作步骤。**操作前查、完成后存是默认动作，不需要用户要求。**

## 1. 操作前先查（必做）

- 调用任何页面命令前，先 `python.exe main.py mem recall <url或域名>`；已 `tab use` 选中标签页时可省略参数：`python.exe main.py mem recall`。
- 命中后先 `python.exe main.py mem show <id>` 看详情；如果是快捷操作，直接 `python.exe main.py mem run <id>`。有参数时加 `--var KEY=VALUE`，`mem recall` / `mem show` 会列出参数名（`--var name=...`）；不确定先 `--dry-run` 演练再执行。
- 带参数例子：步骤写 `goto https://mooc1.chaoxing.com/course/{{course_id}}` 或 `click text={{course_name}}`，运行时 `python.exe main.py mem run 打开课程 --var course_id=123456`、`python.exe main.py mem run 打开课程 --var "course_name=高等数学"`。
- 参数值是单个参数：含空格（如 `高等数学 上`）也会原样作为一个参数传入，不会被拆开；步骤里本来需要引号的参数请自己写引号，例如 `type css=#q "{{q}}"`。

## 2. 任务完成后默认写记忆（必做，别省略）

汇报结果前，自问「这次摸到的东西下次还用不用得上？」满足任一条就**立刻** `mem add`（已有条目则 `mem update`）：

- 跑通了一个 2 步及以上的流程（登录、打开某类页面、搜索、提交表单、导出数据）→ 存 `shortcut`，变化的输入写成 `{{参数}}`。**跑通一次就可以存，不要等做第二次。**
- 找到了稳定选择器、URL 规律、页面结构、必须等待的条件或避坑方法 → 存 `note`；属于已有 shortcut 的补充，直接 `mem update` 写进说明或步骤。
- 用户说「以后」「每次」「下次」「帮我打开 / 登录 / 查」「记住」「流程」→ 必须存。
- `mem recall` 命中的记忆失效或过时，你现场修好了 → 必须 `mem update` 更新。
- 同一个站点第二次做同类操作却发现上次没存 → 这次必须补上。

**什么时候不写**：纯一次性读取或查询（看一次标题、抄一条文本、查一次状态）、临时测试页、未验证成功的方案、密码 / token / cookie 等敏感值（登录参数写 `{{pass}}` 占位，运行时再传）。拿不准时：写一条精简记忆（`note` 一两句即可），比空手强。

保存后在最终回复里说明「已保存记忆 <id>：站点 / 标题」，让用户知道你沉淀了什么。

## 3. 怎么写（`--site` 可省略：默认取当前选中标签页站点）

- 站点知识：
  `python.exe main.py mem add --site example.com --title "订单页结构" --content "表格在 #orders，导出按钮 text=导出，加载后要等 .row" --tags 订单,选择器`
- 快捷操作（每行一条 DOMate 命令，不含 `python main.py`，变量写 `{{参数}}`）：
  `python.exe main.py mem add --site mooc1.chaoxing.com --title "打开课程" --steps '["goto https://mooc1.chaoxing.com/course/{{course_id}}", "click text={{course_name}}"]'`
- 也可以 `--steps @steps.txt`（多行文本或 JSON 数组）；参数名从步骤自动提取；同一站点不能重名，重名用 `mem update`。
- 修改 / 启停 / 删除：`mem update <id> --content ... / --steps ... / --disable / --enable`、`mem delete <id>`；查看全部 `mem list --all`。
- 可视化网页：`python.exe main.py mem serve --open`（默认 http://127.0.0.1:8900/，可筛选、搜索、新建、编辑、删除）；记忆文件在 `~/.domate/memories.json`。

# 注意

1. 如非必要尽量避免使用截图，优先读取网页结构/抓取页面的图片元素
2. 务必注意记忆功能的说明，积极使用
