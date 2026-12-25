# 贡献指南

[简体中文](contributing.md) | [English](../en-US/contributing.md)

感谢参与 DOMate。项目目标是零依赖、可读、跨平台，提交前请先读这份指南。

## 开发环境

- Python 3.8+，终端侧不允许引入第三方 Python 依赖（标准库实现）。
- 测试页面引擎需要 Node.js 与 `jsdom`：`npm i jsdom`（仅测试用，不随项目发布）。
- 浏览器：Chrome / Edge 119+，加载 `extension/` 目录调试。

```bash
python main.py help --guide   # 看使用文档
python main.py doctor         # 环境自检
```

## 目录约定

- `lib/`：CLI 核心与命令实现；命令按功能放在 `lib/commands/*_cmd.py`。
- `extension/`：MV3 插件；页面侧 DOM 逻辑在 `engine.js`，后台调度在 `background.js`。
- `logview/`、`memview/`：本地 Web 界面，只用标准库 HTTP + 手写前端。
- `res/lang/`：终端语言包；`docs/zh-CN/`、`docs/en-US/`：成对的文档；`extension/_locales/`：插件语言包。

## 代码规范

- 注释用中文，只写「为什么」和不明显的约束；不要复述代码本身。
- 所有面向用户的终端文案走 `res/lang/<lang>.json`，新增键必须同时补 `zh-CN` 与 `en-US`。
- 插件界面的文案走 `chrome.i18n`，新增键同时补 `extension/_locales/zh_CN` 与 `en`。
- 新增或修改命令时同步更新 `helpdoc.GROUPS`、语言包里的 `cmd.*` 节点、`docs/*/guide.md` 与 README。
- 协议或动作变化时同步更新 `docs/zh-CN/protocol.md` 与 `docs/en-US/protocol.md`。
- Python 保持 3.8 兼容，不要用只有 3.10+ 才有的语法。
- 不提交 `logs/`、`screenshots/`、`.domate/`、`node_modules/` 和 `__pycache__/`。

## 测试

```bash
python tests/test_e2e.py
python tests/test_ws_read.py
python tests/test_keepalive.py
python tests/test_service.py
python tests/test_memory.py
node tests/engine_smoke.js
node tests/bg_frame_probe.js
```

全部测试都不需要真实浏览器。涉及记忆系统的测试必须使用临时文件（`DOMATE_MEMORY_FILE`），
不能读写用户真实的 `~/.domate/memories.json`。

## 提交与 PR

- 提交信息沿用 `type(scope): 简述`，例如 `fix(daemon): ...`、`docs: ...`、`feat(mem): ...`。
- 一个 PR 只做一件事；修改行为时附上对应测试或复现步骤。
- PR 描述里说明：改了什么、为什么、如何验证、是否影响文档/语言包。

## 文档翻译

`README.md`（中文）与 `README.en-US.md`（英文）、`docs/zh-CN/` 与 `docs/en-US/` 应保持内容同步；
修改一份时请同步另一份，术语保持一致（tab / frame / selector / memory / function / note）。
