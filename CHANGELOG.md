# Changelog

本文件记录 DOMate 的主要变更，格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)。

## [Unreleased]

### 文档
- 补齐英文版使用指南与通讯协议（`docs/en-US/protocol.md`），中英文档结构对齐。
- 重写 README，补充语言切换、目录、完整的配置项与项目结构说明，新增英文版 `README.en-US.md`。
- 新增中英文贡献指南与更新记录；清理 `help.md` 中的本机绝对路径。

### 国际化
- 插件界面接入 `chrome.i18n`（`extension/_locales/zh_CN` / `en`），弹窗、设置页与工具栏提示支持中英文。
- 终端文案补齐 `mem show` 参数的可选/默认值标签，移除已废弃的快捷操作提示键。

### 修复与清理
- 修正代码中过时或错误的注释（判死倍率、模块说明、残留外文词等），删除未使用的辅助函数与变量。
- 修正文档中与服务注册实现不一致的平台说明（Windows 使用「启动」文件夹 VBS）。

## [1.0.0] - 2026-11-24

### 新增
- 终端 CLI（Python 标准库，零第三方依赖）与 Chrome/Edge MV3 插件。
- 标签页管理、DOM 读取、合成事件交互、脚本注入、后台 CDP 截图。
- 跨域 iframe 支持：全局索引、自动定位、`dom frames` 与 `--frame`。
- 双向保活、快速重连、命令宽限与 `up` 预热。
- 结构化日志与实时日志看板（`log serve` / `log stats`）。
- 站点记忆系统（函数记忆 `fn` + 站点知识 `note`）、`mem call` 操作解释器与记忆管理网页。
- 终端多语言（`zh-CN` / `en-US`）与语言包驱动的帮助文档。
- 开机自启服务注册（Startup VBS / systemd user / launchd）。
