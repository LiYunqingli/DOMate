# Contributing

[English](contributing.md) | [简体中文](../zh-CN/contributing.md)

Thanks for contributing to DOMate. The project aims to stay dependency-free, readable and cross-platform. Please read
this guide before opening a pull request.

## Development setup

- Python 3.8+; no third-party Python dependencies on the terminal side (standard library only).
- The page-engine test needs Node.js and `jsdom`: `npm i jsdom` (test-only, not shipped).
- Browser: Chrome / Edge 119+, load the `extension/` folder unpacked for debugging.

```bash
python main.py help --guide   # read the guide
python main.py doctor         # environment check
```

## Layout conventions

- `lib/`: CLI core and commands; feature commands live in `lib/commands/*_cmd.py`.
- `extension/`: MV3 extension; page-side DOM logic in `engine.js`, background dispatch in `background.js`.
- `logview/`, `memview/`: local web UIs, stdlib HTTP + hand-written frontend only.
- `res/lang/`: CLI language packs; `docs/zh-CN/`, `docs/en-US/`: paired docs; `extension/_locales/`: extension locales.

## Code conventions

- Write comments in Chinese (the project's primary language), explaining *why* and non-obvious constraints; do not
  restate code.
- All user-facing CLI text goes through `res/lang/<lang>.json`; every new key must be added to both `zh-CN` and `en-US`.
- Extension UI text goes through `chrome.i18n`; add new keys to both `extension/_locales/zh_CN` and `en`.
- When adding or changing a command, update `helpdoc.GROUPS`, the `cmd.*` nodes in both language packs,
  `docs/*/guide.md` and the READMEs.
- When protocol or actions change, update both `docs/zh-CN/protocol.md` and `docs/en-US/protocol.md`.
- Keep Python 3.8 compatibility; avoid syntax that requires 3.10+.
- Do not commit `logs/`, `screenshots/`, `.domate/`, `node_modules/` or `__pycache__/`.

## Tests

```bash
python tests/test_e2e.py
python tests/test_ws_read.py
python tests/test_keepalive.py
python tests/test_service.py
python tests/test_memory.py
node tests/engine_smoke.js
node tests/bg_frame_probe.js
```

None of the tests needs a real browser. Memory tests must use temporary files (`DOMATE_MEMORY_FILE`) and must never
read or write the user's real `~/.domate/memories.json`.

## Commits and PRs

- Use `type(scope): summary`, e.g. `fix(daemon): ...`, `docs: ...`, `feat(mem): ...`.
- One concern per PR; include a test or reproduction steps when behavior changes.
- In the PR description, explain what changed, why, how it was verified, and whether docs/language packs are affected.

## Translations

`README.md` (Chinese) and `README.en-US.md` (English), as well as `docs/zh-CN/` and `docs/en-US/`, should stay in
sync. When editing one, update the other too and keep terminology consistent (tab / frame / selector / memory /
function / note).
