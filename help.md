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

# 记忆功能（操作前必查，一次性操作不存）

按站点保存长期记忆：`note` 是站点知识（页面结构、稳定选择器、注意事项），`shortcut` 是可回放的命令步骤。

1. 调用浏览器工具操作某个网站前，先用 `python.exe main.py mem recall <url或域名>` 查历史记忆；已 `tab use` 选中标签页时可省略参数直接 `python.exe main.py mem recall`。
2. 命中后先 `python.exe main.py mem show <id>` 看详情；如果是快捷操作，直接 `python.exe main.py mem run <id>`（有变量时加 `--var KEY=VALUE`，先 `--dry-run` 可演练）。
3. 一次性操作、一次性查询、临时页面不要创建记忆；只有确认稳定可复用的站点知识或重复流程才 `mem add`。
4. 创建：
   - 站点知识：`python.exe main.py mem add --site example.com --title "订单页结构" --content "表格在 #orders，导出按钮 text=导出" --tags 订单,选择器`
   - 快捷操作：`python.exe main.py mem add --site example.com --title "登录流程" --steps @steps.txt`
   - `--steps` 每行一条 DOMate 命令（不含 `python main.py`），支持变量 `{{user}}`；同一站点标题不能重名。
5. 修改/启停/删除：`mem update <id> --content ... / --steps ... / --disable / --enable`、`mem delete <id>`；查看全部用 `mem list --all`。
6. 可视化网页：`python.exe main.py mem serve --open`（默认 http://127.0.0.1:8900/，可筛选、搜索、新建、编辑、删除）；记忆文件在 `~/.domate/memories.json`。

# 注意

1. 如非必要尽量避免使用截图，优先读取网页结构/抓取页面的图片元素
