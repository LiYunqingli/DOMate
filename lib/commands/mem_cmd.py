# -*- coding: utf-8 -*-
"""记忆类命令：站点记忆与快捷操作的查询、增删改、回放和可视化入口。"""

import contextlib
import io
import json
import os
import re
import shlex
import sys
import time

from .. import helpdoc
from ..config import ROOT
from ..errors import DomateError
from ..memory import (MemoryStore, memory_path, normalize_site, normalize_steps,
                      fmt_time, site_of_url)
from ..output import Console
from . import shared

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_BLOCKED_ROOT = {"mem", "service", "stop", "serve", "config"}


# -------------------------------------------------------------------- 公共
def _store(ctx):
    return MemoryStore(memory_path(ctx.config))


def _current_site(ctx):
    url = ctx.state.get("tab_url") or ""
    if not url:
        return ""
    try:
        return normalize_site(url)
    except DomateError:
        return ""


def _need_site(ctx):
    site = _current_site(ctx)
    if not site:
        raise DomateError(
            "E_USAGE",
            message="缺少 --site，且当前没有已选中的标签页",
            hint="用 --site example.com 指定网站，或先 tab use 选中标签页",
        )
    return site


def _parse_tags(raw):
    if raw is None:
        return None
    return [t.strip() for t in re.split(r"[,，]", str(raw)) if t.strip()]


def _parse_steps_arg(ctx, raw):
    """--steps 支持：内联 JSON 数组、@文件（JSON 或多行文本）、内联多行文本。"""
    if raw is None:
        return None
    text = ctx.read_file_arg(raw) if str(raw).startswith("@") else str(raw)
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[:1] in "[{":
        try:
            value = json.loads(stripped)
        except ValueError as exc:
            raise DomateError("E_USAGE", message="steps JSON 解析失败：%s" % exc, hint="mem")
        return normalize_steps(value)
    return normalize_steps(text)


def _detail_lines(ctx, item, detailed=False):
    """记忆的文本展示行（供 recall / show 共用）。"""
    lines = []
    tags = item.get("tags") or []
    meta = [
        item.get("id"),
        item.get("site") or "-",
        item.get("type") or "-",
    ]
    if not item.get("enabled", True):
        meta.append(ctx.text("msg.memory_disabled"))
    if tags:
        meta.append(" ".join("#" + t for t in tags))
    lines.append("  ".join(str(m) for m in meta) + "  |  " + (item.get("title") or ""))
    content = (item.get("content") or "").strip()
    if content:
        if detailed:
            for line in content.splitlines():
                lines.append("    " + line)
        else:
            one = " / ".join(l.strip() for l in content.splitlines() if l.strip())
            lines.append("    " + shared.clip(one, 140))
    steps = item.get("steps") or []
    if steps:
        if detailed:
            for i, step in enumerate(steps, 1):
                lines.append("    %d. %s" % (i, step))
        else:
            preview = " → ".join(steps[:3])
            more = " …(+%d)" % (len(steps) - 3) if len(steps) > 3 else ""
            lines.append("    " + ctx.text("field.steps") + ": " + shared.clip(preview + more, 140))
    params = item.get("params") or []
    if params:
        spec = " ".join("--var %s=..." % name for name in params)
        lines.append("    " + ctx.text("msg.memory_params_line", params=spec))
    if detailed:
        lines.append("    " + ctx.text("field.uses") + ": %d   " % int(item.get("use_count") or 0) +
                     ctx.text("field.updated") + ": " + fmt_time(item.get("updated_at")))
    return lines


# -------------------------------------------------------------------- recall
def cmd_mem_recall(ctx):
    query = ctx.opt("query")
    if not query:
        query = ctx.state.get("tab_url") or ""
        if not query:
            raise DomateError("E_USAGE", message="缺少查询内容，且当前没有已选中的标签页", hint="mem")
    limit = int(ctx.opt("limit", 10) or 10)
    store = _store(ctx)
    hits = store.recall(query, limit=limit)
    items = [item for item, _ in hits]
    pay = {
        "query": query,
        "site": site_of_url(query) or None,
        "items": items,
        "count": len(items),
    }
    if not items:
        pay["tip"] = ctx.text("msg.memory_add_tip")
    if ctx.emit(pay):
        return 0
    if not items:
        ctx.out.warn(ctx.text("msg.memory_none", query=query))
        ctx.out.write(ctx.out.paint(ctx.text("msg.memory_add_tip"), "gray"))
        return 0
    ctx.out.title(ctx.text("msg.memory_recall_title", count=len(items), query=query))
    for item in items:
        ctx.out.write("\n".join(_detail_lines(ctx, item, detailed=False)))
        ctx.out.write("")
    ctx.out.write(ctx.out.paint(ctx.text("msg.memory_recall_hint"), "gray"))
    return 0


# -------------------------------------------------------------------- list
def cmd_mem_list(ctx):
    store = _store(ctx)
    items = store.list(
        site=ctx.opt("site"),
        kind=ctx.opt("type"),
        tag=ctx.opt("tag"),
        query=ctx.opt("q"),
        include_disabled=bool(ctx.opt("all", False)),
    )
    pay = {"items": items, "count": len(items), "file": store.path}
    if ctx.emit(pay):
        return 0
    if not items:
        ctx.out.warn(ctx.text("msg.memory_empty") if not store.memories
                     else ctx.text("msg.memory_filter_none"))
        return 0
    rows = []
    for item in items:
        flags = []
        if not item.get("enabled", True):
            flags.append(ctx.text("msg.memory_disabled"))
        rows.append([
            item.get("id"),
            shared.clip(item.get("site") or "-", 24),
            item.get("type"),
            shared.clip(item.get("title") or "-", 36),
            shared.clip(",".join(item.get("tags") or []) or "-", 24),
            item.get("use_count", 0),
            fmt_time(item.get("updated_at")),
            ",".join(flags),
        ])
    ctx.out.table(
        [ctx.text("field.id"), ctx.text("field.site"), ctx.text("field.mem_type"),
         ctx.text("field.title"), ctx.text("field.tags"), ctx.text("field.uses"),
         ctx.text("field.updated"), ctx.text("field.state")],
        rows,
        align=["left", "left", "left", "left", "left", "right", "left", "left"],
    )
    ctx.out.write("")
    ctx.out.info(ctx.text("msg.memory_list_hint", count=len(items), path=store.path))
    return 0


# -------------------------------------------------------------------- show
def cmd_mem_show(ctx):
    store = _store(ctx)
    item = store.get(ctx.need(ctx.opt("ref")))
    if ctx.emit({"memory": item}):
        return 0
    ctx.out.title("domate mem  %s  %s" % (item["id"], item["title"]))
    ctx.out.kv([
        (ctx.text("field.site"), item.get("site")),
        (ctx.text("field.mem_type"), item.get("type")),
        (ctx.text("field.state"), ctx.text("msg.memory_enabled") if item.get("enabled", True)
         else ctx.text("msg.memory_disabled")),
        (ctx.text("field.tags"), ", ".join(item.get("tags") or []) or "-"),
        (ctx.text("field.created"), fmt_time(item.get("created_at"))),
        (ctx.text("field.updated"), fmt_time(item.get("updated_at"))),
        (ctx.text("field.last_used"), fmt_time(item.get("last_used_at"))),
        (ctx.text("field.uses"), "%d" % int(item.get("use_count") or 0)),
    ])
    content = (item.get("content") or "").strip()
    if content:
        ctx.out.write("")
        ctx.out.write(ctx.out.paint(ctx.text("field.content") + ":", "bold"))
        for line in content.splitlines():
            ctx.out.write("  " + line)
    steps = item.get("steps") or []
    if steps:
        ctx.out.write("")
        ctx.out.write(ctx.out.paint(ctx.text("field.steps") + ":", "bold"))
        for i, step in enumerate(steps, 1):
            ctx.out.write("  %d. %s" % (i, step))
    params = item.get("params") or []
    if params:
        ctx.out.write("")
        ctx.out.info(ctx.text("msg.memory_params_line",
                              params=" ".join("--var %s=..." % name for name in params)))
    ctx.out.write("")
    if item.get("type") == "shortcut":
        ctx.out.info(ctx.text("msg.memory_show_hint_run", id=item["id"]))
    return 0


# -------------------------------------------------------------------- add / update / delete
def cmd_mem_add(ctx):
    store = _store(ctx)
    site = ctx.opt("site") or _need_site(ctx)
    title = ctx.need(ctx.opt("title"))
    steps = _parse_steps_arg(ctx, ctx.opt("steps"))
    content = ctx.opt("content")
    if content is not None:
        content = ctx.read_file_arg(content)
    kind = ctx.opt("type")
    if kind is None:
        kind = "shortcut" if steps else "note"
    item = store.add(
        site, title, kind=kind,
        content=content or "",
        tags=_parse_tags(ctx.opt("tags")),
        steps=steps,
    )
    if ctx.emit({"memory": item}):
        return 0
    ctx.out.ok(ctx.text("msg.memory_created", id=item["id"], site=item["site"], title=item["title"]))
    return 0


def cmd_mem_update(ctx):
    store = _store(ctx)
    ref = ctx.need(ctx.opt("ref"))
    changes = {}
    if ctx.opt("site") is not None:
        changes["site"] = ctx.opt("site")
    if ctx.opt("title") is not None:
        changes["title"] = ctx.opt("title")
    if ctx.opt("type") is not None:
        changes["type"] = ctx.opt("type")
    if ctx.opt("content") is not None:
        changes["content"] = ctx.read_file_arg(ctx.opt("content"))
    if ctx.opt("tags") is not None:
        changes["tags"] = _parse_tags(ctx.opt("tags"))
    if ctx.opt("steps") is not None:
        changes["steps"] = _parse_steps_arg(ctx, ctx.opt("steps"))
    if ctx.opt("enable", False):
        changes["enabled"] = True
    if ctx.opt("disable", False):
        changes["enabled"] = False
    if not changes:
        raise DomateError("E_USAGE", message="没有指定要修改的内容（--title/--content/--steps/...）", hint="mem")
    item = store.update(ref, **changes)
    if ctx.emit({"memory": item}):
        return 0
    ctx.out.ok(ctx.text("msg.memory_updated", id=item["id"], title=item["title"]))
    return 0


def cmd_mem_delete(ctx):
    store = _store(ctx)
    item = store.delete(ctx.need(ctx.opt("ref")))
    if ctx.emit({"deleted": item}):
        return 0
    ctx.out.ok(ctx.text("msg.memory_deleted", id=item["id"], site=item["site"], title=item["title"]))
    return 0


# -------------------------------------------------------------------- run
def _parse_vars(raw_list):
    out = {}
    for raw in raw_list or []:
        text = str(raw)
        if "=" not in text:
            raise DomateError("E_USAGE", message="--var 格式应为 KEY=VALUE：%s" % text, hint="mem")
        key, value = text.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            raise DomateError("E_USAGE", message="变量名不合法：%s" % key, hint="mem")
        out[key] = value
    return out


def _expand_vars(line, variables, strict=True, source=None):
    display_line = source if source is not None else line

    def repl(match):
        name = match.group(1)
        if name in variables:
            return str(variables[name])
        if strict:
            raise DomateError(
                "E_USAGE",
                message="步骤缺少变量 %s：%s" % (name, display_line),
                hint="运行时用 --var %s=值 传入" % name,
            )
        return match.group(0)
    return _VAR_RE.sub(repl, line)


def _expand_args(raw, variables, strict=True):
    """先按 shell 规则切词，再逐参数替换 {{var}}：参数值含空格也仍是单个参数。"""
    try:
        tokens = shlex.split(raw, posix=True)
    except ValueError as exc:
        raise DomateError("E_USAGE", message="步骤命令解析失败：%s (%s)" % (raw, exc), hint="mem")
    return [_expand_vars(tok, variables, strict=strict, source=raw) for tok in tokens]


def _argv_text(argv):
    return " ".join(tok if not re.search(r"\s", tok) else shlex.quote(tok) for tok in argv)


def _step_argv(ctx, argv):
    argv = list(argv)
    if not argv:
        raise DomateError("E_USAGE", message="步骤命令为空", hint="mem")
    root = argv[0]
    if root in _BLOCKED_ROOT:
        raise DomateError("E_USAGE", message="快捷操作里不能调用 %s 命令" % root, hint="mem")
    # 继承外层 --tab / --frame，步骤里自己写了则不覆盖
    for flag in ("tab", "frame"):
        value = ctx.opt(flag)
        if value not in (None, "") and flag not in argv and \
                not any(tok.startswith("--%s=" % flag) for tok in argv):
            argv += ["--%s" % flag, str(value)]
    return argv


def _run_step(ctx, parser, step_ctx_parsers, argv, line):
    """在本地进程里执行一条步骤命令，返回 (ok, data, error, dur_ms)。"""
    started = time.time()
    try:
        argv = _step_argv(ctx, argv)
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                ns = parser.parse_args(argv)
        except SystemExit:
            raise DomateError("E_USAGE", message="步骤命令参数错误：%s" % line, hint="mem")
        handler = getattr(ns, "handler", None)
        if handler is None:
            raise DomateError("E_USAGE", message="步骤不是可执行命令：%s" % line, hint="mem")
        # 每步都用捕获式 json 上下文：命令内部 ctx.emit 的结构化结果被收集，不打印
        buffer = io.StringIO()
        capture = Console(color="never", json_mode=True,
                          max_text=ctx.config.get("output.max_text", 4000), stream=buffer)
        try:
            ns.json = True
        except Exception:
            pass
        step_ctx = ctx.spawn(ns, capture)
        step_ctx.parsers = step_ctx_parsers
        code = int(handler(step_ctx) or 0)
        raw = buffer.getvalue().strip()
        payload = None
        if raw:
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = None
        data = payload.get("data") if isinstance(payload, dict) else None
        if code == 0:
            return True, data, None, round((time.time() - started) * 1000, 1)
        err = {"code": "E_STEP", "message": "步骤退出码 %d" % code}
        return False, data, err, round((time.time() - started) * 1000, 1)
    except DomateError as exc:
        err = {"code": exc.code, "message": exc.message(ctx.i18n)}
        hint = exc.hint_text(ctx.i18n)
        if hint:
            err["hint"] = hint
        return False, None, err, round((time.time() - started) * 1000, 1)
    except Exception as exc:  # noqa: BLE001 - 单步异常不能拖垮整个快捷操作
        return False, None, {"code": "E_INTERNAL", "message": str(exc)}, \
            round((time.time() - started) * 1000, 1)


def cmd_mem_run(ctx):
    store = _store(ctx)
    item = store.resolve(ctx.need(ctx.opt("ref")))
    if item.get("type") != "shortcut":
        raise DomateError("E_MEMORY", message="%s 不是快捷操作（type=%s），用 mem show %s 查看内容"
                          % (item["id"], item.get("type"), item["id"]))
    steps = item.get("steps") or []
    if not steps:
        raise DomateError("E_MEMORY", message="快捷操作没有步骤：%s" % item["id"])
    variables = _parse_vars(ctx.opt("var"))
    dry_run = bool(ctx.opt("dry_run", False))
    total = len(steps)

    if dry_run:
        planned = []
        for i, step in enumerate(steps, 1):
            expanded = _argv_text(_expand_args(step, variables, strict=False))
            planned.append({"index": i, "cmd": expanded})
        result = {
            "memory": {"id": item["id"], "site": item["site"], "title": item["title"]},
            "dry_run": True,
            "total": total,
            "steps": planned,
        }
        if ctx.emit(result):
            return 0
        ctx.out.title(ctx.text("msg.memory_run_dry_title", id=item["id"], title=item["title"]))
        for row in planned:
            ctx.out.write("  %d. %s" % (row["index"], row["cmd"]))
        return 0

    from .. import cli as cli_mod
    parser, _common = cli_mod.build_parser(ctx.i18n)

    started = time.time()
    results = []
    passed = 0
    failed = 0
    stop_on_error = not bool(ctx.opt("cont", False))
    first_error = None
    if not ctx.json_mode:
        ctx.out.title(ctx.text("msg.memory_run_title", id=item["id"], title=item["title"]))
    for i, raw_step in enumerate(steps, 1):
        try:
            argv = _expand_args(raw_step, variables, strict=True)
            line = _argv_text(argv)
        except DomateError as exc:
            entry = {"index": i, "cmd": raw_step, "ok": False,
                     "error": {"code": exc.code, "message": exc.message(ctx.i18n)}}
            results.append(entry)
            failed += 1
            if first_error is None:
                first_error = entry["error"]
            if not ctx.json_mode:
                ctx.out.write("  %s %d/%d %s" % (ctx.out.paint("✘", "red"), i, total, raw_step))
                ctx.out.error(exc.message(ctx.i18n), exc.hint_text(ctx.i18n))
            if stop_on_error:
                break
            continue
        ok, data, err, dur = _run_step(ctx, parser, ctx.parsers, argv, line)
        entry = {"index": i, "cmd": line, "ok": bool(ok), "dur_ms": dur}
        if data is not None:
            entry["data"] = data
        if err:
            entry["error"] = err
        results.append(entry)
        if ok:
            passed += 1
            if not ctx.json_mode:
                ctx.out.write("  %s %d/%d %s  %s" % (
                    ctx.out.paint("✔", "green"), i, total,
                    shared.clip(line, 90), ctx.out.paint("%sms" % dur, "gray")))
        else:
            failed += 1
            if first_error is None:
                first_error = err
            if not ctx.json_mode:
                ctx.out.write("  %s %d/%d %s" % (ctx.out.paint("✘", "red"), i, total, line))
                msg = (err or {}).get("message") or "执行失败"
                ctx.out.error(ctx.text("msg.memory_run_failed", index=i, cmd=line, error=msg))
            if stop_on_error:
                break

    elapsed = round((time.time() - started) * 1000, 1)
    overall = failed == 0
    result = {
        "memory": {"id": item["id"], "site": item["site"], "title": item["title"]},
        "ok": overall,
        "total": total,
        "passed": passed,
        "failed": failed,
        "elapsed_ms": elapsed,
        "steps": results,
    }
    try:
        store.touch(item["id"])
    except Exception:
        pass

    if ctx.json_mode:
        if overall:
            ctx.emit(result)
            return 0
        ctx.out.json_out({"ok": False, "error": first_error or {"code": "E_STEP", "message": "执行失败"},
                          "data": result})
        return 1

    if overall:
        ctx.out.ok(ctx.text("msg.memory_run_summary", passed=passed, total=total, ms=elapsed))
    else:
        ctx.out.warn(ctx.text("msg.memory_run_summary_fail", passed=passed, total=total, ms=elapsed))
    return 0 if overall else 1


# -------------------------------------------------------------------- serve / export / import / path
def cmd_mem_serve(ctx):
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from memview import server as memserver
    port = ctx.opt("port") or ctx.config.get("memory.web_port", 8900)
    host = ctx.opt("host") or ctx.config.get("memory.web_host", "127.0.0.1")
    try:
        return memserver.serve(ctx.config, host=host, port=int(port),
                               open_browser=bool(ctx.opt("open")))
    except SystemExit as exc:
        ctx.out.error(str(exc))
        return 2


def cmd_mem_export(ctx):
    store = _store(ctx)
    payload = store.export_data()
    path = ctx.opt("path")
    if path:
        path = os.path.abspath(os.path.expanduser(path))
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
        result = {"path": path, "count": len(payload["memories"])}
        if ctx.emit(result):
            return 0
        ctx.out.ok(ctx.text("msg.memory_exported", count=result["count"], path=path))
        return 0
    ctx.out.write(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def cmd_mem_import(ctx):
    store = _store(ctx)
    path = os.path.abspath(os.path.expanduser(ctx.need(ctx.opt("path"))))
    try:
        with open(path, "r", encoding="utf-8") as fp:
            payload = json.load(fp)
    except (IOError, OSError) as exc:
        raise DomateError("E_FILE", message="读取导入文件失败：%s" % exc)
    except ValueError as exc:
        raise DomateError("E_MEMORY", message="导入文件不是合法 JSON：%s" % exc)
    result = store.import_data(payload, replace=bool(ctx.opt("replace", False)))
    result["path"] = path
    if ctx.emit(result):
        return 0
    ctx.out.ok(ctx.text("msg.memory_imported", created=result["imported"], skipped=result["skipped"]))
    return 0


def cmd_mem_path(ctx):
    store = _store(ctx)
    exists = os.path.isfile(store.path)
    data = {
        "path": store.path,
        "exists": exists,
        "count": len(store.memories),
        "updated_at": store.data.get("updated_at") or None,
    }
    if ctx.emit(data):
        return 0
    ctx.out.title(ctx.text("msg.memory_path_title"))
    ctx.out.kv([
        (ctx.text("field.path"), store.path),
        (ctx.text("field.memories"), "%d" % data["count"]),
        (ctx.text("field.updated"), fmt_time(data["updated_at"])),
    ])
    ctx.out.write("")
    ctx.out.write(ctx.out.paint(ctx.text("msg.memory_open_hint"), "gray"))
    return 0


# -------------------------------------------------------------------- 注册
def register(subparsers, common):
    i18n = common["i18n"]
    global_parser = common["global"]

    parser = subparsers.add_parser(
        "mem", parents=[global_parser],
        help=i18n.t("cmd.mem.brief"), description=i18n.t("cmd.mem.desc"))
    sub = parser.add_subparsers(dest="mem_action", metavar="<操作>")
    parser.set_defaults(handler=lambda ctx: helpdoc.print_command(ctx, "mem"))

    p = sub.add_parser("recall", parents=[global_parser],
                       help=i18n.t("cmd.mem_recall.brief"),
                       description=i18n.t("cmd.mem_recall.desc"))
    p.add_argument("query", nargs="?", help=i18n.t("cmd.mem_recall.arg.query"))
    p.add_argument("--limit", type=int, default=10, help=i18n.t("cmd.mem_recall.opt.limit"))
    p.set_defaults(handler=cmd_mem_recall)

    p = sub.add_parser("list", parents=[global_parser],
                       help=i18n.t("cmd.mem_list.brief"),
                       description=i18n.t("cmd.mem_list.desc"))
    p.add_argument("--site", default=None, help=i18n.t("cmd.mem_list.opt.site"))
    p.add_argument("--type", default=None, choices=["note", "shortcut"],
                   help=i18n.t("cmd.mem_list.opt.type"))
    p.add_argument("--tag", default=None, help=i18n.t("cmd.mem_list.opt.tag"))
    p.add_argument("--q", default=None, help=i18n.t("cmd.mem_list.opt.q"))
    p.add_argument("--all", action="store_true", help=i18n.t("cmd.mem_list.opt.all"))
    p.set_defaults(handler=cmd_mem_list)

    p = sub.add_parser("show", parents=[global_parser],
                       help=i18n.t("cmd.mem_show.brief"),
                       description=i18n.t("cmd.mem_show.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_show.arg.ref"))
    p.set_defaults(handler=cmd_mem_show)

    p = sub.add_parser("add", parents=[global_parser],
                       help=i18n.t("cmd.mem_add.brief"),
                       description=i18n.t("cmd.mem_add.desc"))
    p.add_argument("--site", default=None, help=i18n.t("cmd.mem_add.opt.site"))
    p.add_argument("--title", required=True, help=i18n.t("cmd.mem_add.opt.title"))
    p.add_argument("--type", default=None, choices=["note", "shortcut"],
                   help=i18n.t("cmd.mem_add.opt.type"))
    p.add_argument("--content", default=None, help=i18n.t("cmd.mem_add.opt.content"))
    p.add_argument("--tags", default=None, help=i18n.t("cmd.mem_add.opt.tags"))
    p.add_argument("--steps", default=None, help=i18n.t("cmd.mem_add.opt.steps"))
    p.set_defaults(handler=cmd_mem_add)

    p = sub.add_parser("update", parents=[global_parser],
                       help=i18n.t("cmd.mem_update.brief"),
                       description=i18n.t("cmd.mem_update.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_update.arg.ref"))
    p.add_argument("--site", default=None, help=i18n.t("cmd.mem_add.opt.site"))
    p.add_argument("--title", default=None, help=i18n.t("cmd.mem_add.opt.title"))
    p.add_argument("--type", default=None, choices=["note", "shortcut"],
                   help=i18n.t("cmd.mem_add.opt.type"))
    p.add_argument("--content", default=None, help=i18n.t("cmd.mem_add.opt.content"))
    p.add_argument("--tags", default=None, help=i18n.t("cmd.mem_add.opt.tags"))
    p.add_argument("--steps", default=None, help=i18n.t("cmd.mem_add.opt.steps"))
    state_group = p.add_mutually_exclusive_group()
    state_group.add_argument("--enable", action="store_true", help=i18n.t("cmd.mem_update.opt.enable"))
    state_group.add_argument("--disable", action="store_true", help=i18n.t("cmd.mem_update.opt.disable"))
    p.set_defaults(handler=cmd_mem_update)

    p = sub.add_parser("delete", parents=[global_parser],
                       help=i18n.t("cmd.mem_delete.brief"),
                       description=i18n.t("cmd.mem_delete.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_delete.arg.ref"))
    p.set_defaults(handler=cmd_mem_delete)

    p = sub.add_parser("run", parents=[global_parser],
                       help=i18n.t("cmd.mem_run.brief"),
                       description=i18n.t("cmd.mem_run.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_run.arg.ref"))
    p.add_argument("--var", action="append", default=None, metavar="KEY=VALUE",
                   help=i18n.t("cmd.mem_run.opt.var"))
    p.add_argument("--dry-run", action="store_true", help=i18n.t("cmd.mem_run.opt.dry_run"))
    p.add_argument("--continue", dest="cont", action="store_true", help=i18n.t("cmd.mem_run.opt.continue"))
    p.set_defaults(handler=cmd_mem_run)

    p = sub.add_parser("serve", parents=[global_parser],
                       help=i18n.t("cmd.mem_serve.brief"),
                       description=i18n.t("cmd.mem_serve.desc"))
    p.add_argument("--host", default=None, help=i18n.t("cmd.mem_serve.opt.host"))
    p.add_argument("--open", action="store_true", help=i18n.t("cmd.mem_serve.opt.open"))
    p.set_defaults(handler=cmd_mem_serve)

    p = sub.add_parser("export", parents=[global_parser],
                       help=i18n.t("cmd.mem_export.brief"),
                       description=i18n.t("cmd.mem_export.desc"))
    p.add_argument("path", nargs="?", help=i18n.t("cmd.mem_export.arg.path"))
    p.set_defaults(handler=cmd_mem_export)

    p = sub.add_parser("import", parents=[global_parser],
                       help=i18n.t("cmd.mem_import.brief"),
                       description=i18n.t("cmd.mem_import.desc"))
    p.add_argument("path", help=i18n.t("cmd.mem_import.arg.path"))
    p.add_argument("--replace", action="store_true", help=i18n.t("cmd.mem_import.opt.replace"))
    p.set_defaults(handler=cmd_mem_import)

    p = sub.add_parser("path", parents=[global_parser],
                       help=i18n.t("cmd.mem_path.brief"),
                       description=i18n.t("cmd.mem_path.desc"))
    p.set_defaults(handler=cmd_mem_path)

    return parser
