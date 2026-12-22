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
- 限制：无 `allow-same-origin` 的沙箱 iframe 可能无法注入；fenced frame 不支持；`dom frames` 里列不出来的 frame 无法操作。

# 注意

1. 如非必要尽量避免使用截图，优先读取网页结构/抓取页面的图片元素
