# -*- coding: utf-8 -*-
"""记忆类命令：函数记忆（fn）与站点知识（note）的查询、定义、调用与可视化管理。

记忆模型（schema v2）：
  - fn     站点上的可调用函数：name / params / returns / ops（JSON 操作 AST）
  - note   站点知识文本（页面结构、选择器规律、坑）

命令行入口：
  mem recall/list/show     查询（recall 输出函数签名）
  mem add/update/delete    维护（--ops 或 --fn @file.json 定义函数体）
  mem call                 调用函数：--arg 名称=值 / --args JSON / --dry-run
  mem serve                可视化管理网页
"""

import json
import os
import re
import sys

from .. import helpdoc
from ..config import ROOT
from ..errors import DomateError, exit_code
from ..interp import FnFailure, Runner, format_op, plan, prepare_args
from ..memory import (MemoryStore, fmt_time, memory_path, normalize_site,
                      site_of_url)
from . import shared

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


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


def _text_arg(ctx, raw):
    """命令行参数支持 @文件 读取。"""
    if raw is None:
        return None
    text = str(raw)
    if text.startswith("@"):
        return ctx.read_file_arg(text)
    return text


def _load_fn_spec(ctx, ops_raw, fn_raw):
    """解析 --fn @file.json 与 --ops（JSON 数组 / 含 ops 的完整函数对象 / @文件）。

    返回从文件或内联 JSON 里读到的字段 dict（spec.get("ops") 总是最终函数体）。
    """
    spec = {}
    if fn_raw is not None:
        raw = str(fn_raw)
        path_arg = raw if raw.startswith("@") else "@" + raw
        text = ctx.read_file_arg(path_arg)
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise DomateError("E_USAGE", message="--fn 文件不是合法 JSON：%s" % exc)
        if not isinstance(data, dict):
            raise DomateError("E_USAGE", message="--fn 文件必须是 JSON 对象（含 name / ops 等字段）")
        spec.update(data)
    if ops_raw is not None:
        text = _text_arg(ctx, ops_raw)
        stripped = (text or "").strip()
        if not stripped:
            spec["ops"] = []
        else:
            try:
                value = json.loads(stripped)
            except ValueError as exc:
                raise DomateError("E_USAGE",
                                  message="ops 需要 JSON 数组（[{op: ...}]）或 @file.json：%s" % exc,
                                  hint="mem")
            if isinstance(value, dict):
                for key, val in value.items():
                    if key == "ops":
                        continue
                    spec.setdefault(key, val)
                spec["ops"] = value.get("ops")
            elif isinstance(value, list):
                spec["ops"] = value
            else:
                raise DomateError("E_USAGE", message="ops JSON 必须是数组或含 ops 的对象", hint="mem")
    return spec


def _call_command(item):
    if item.get("type") != "fn":
        return ""
    ref = "%s/%s" % (item.get("site"), item.get("name")) if item.get("site") and item.get("name") \
        else item.get("id")
    cmd = "python main.py mem call %s" % ref
    for param in item.get("params") or []:
        if param.get("required", True):
            cmd += " --arg %s=..." % param["name"]
    return cmd


def _render_result(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _print_trace(ctx, trace, indent=2):
    pad = " " * indent
    for entry in trace or []:
        mark = ctx.out.paint("✔", "green") if entry.get("ok") else ctx.out.paint("✘", "red")
        err = entry.get("error") or {}
        detail = entry.get("call") or format_op_from_entry(entry)
        line = "%s%s %s  %s" % (pad, mark, shared.clip(detail, 100),
                                 ctx.out.paint("%sms" % entry.get("dur_ms", 0), "gray"))
        ctx.out.write(line)
        if err and entry.get("ok") is False:
            ctx.out.write("%s   %s" % (pad, err.get("message") or ""))
        for child in entry.get("steps") or []:
            _print_trace(ctx, [child], indent + 2)


def format_op_from_entry(entry):
    """trace 条目没有原始 op 定义，这里按可用信息还原一行展示。"""
    name = entry.get("op") or "?"
    bits = []
    if entry.get("fn"):
        bits.append("fn=%s" % entry["fn"])
    if entry.get("as"):
        bits.append("as=%s" % entry["as"])
    if "value" in entry and entry.get("as"):
        bits.append("→ %s" % json.dumps(entry["value"], ensure_ascii=False, default=str)[:80])
    if "result" in entry and entry.get("fn"):
        bits.append("→ %s" % json.dumps(entry["result"], ensure_ascii=False, default=str)[:80])
    return "%s(%s)" % (name, ", ".join(bits))


def _detail_lines(ctx, item, detailed=False):
    """记忆的文本展示行（供 recall / show 共用）。"""
    lines = []
    tags = item.get("tags") or []
    meta = [item.get("id"), item.get("site") or "-", item.get("type") or "-"]
    if not item.get("enabled", True):
        meta.append(ctx.text("msg.memory_disabled"))
    if tags:
        meta.append(" ".join("#" + t for t in tags))
    lines.append("  ".join(str(m) for m in meta) + "  |  " + (item.get("title") or ""))
    doc = (item.get("doc") or "").strip()
    if item.get("type") == "fn":
        lines.append("    " + (item.get("signature") or ""))
        if doc:
            if detailed:
                for line in doc.splitlines():
                    lines.append("    " + line)
            else:
                one = " / ".join(l.strip() for l in doc.splitlines() if l.strip())
                lines.append("    " + shared.clip(one, 140))
        ops = item.get("ops") or []
        if detailed:
            for i, op in enumerate(ops, 1):
                lines.append("    %d. %s" % (i, format_op(op, limit=200)))
        else:
            preview = " → ".join(format_op(op, limit=60) for op in ops[:3])
            more = " …(+%d)" % (len(ops) - 3) if len(ops) > 3 else ""
            lines.append("    " + ctx.text("field.ops") + ": " + shared.clip(preview + more, 140))
        params = item.get("params") or []
        if params:
            spec = " ".join("--arg %s=..." % p["name"] for p in params
                            if p.get("required", True)) or \
                   " ".join("--arg %s=..." % p["name"] for p in params[:1])
            lines.append("    " + ctx.text("msg.memory_params_line", params=spec))
    else:
        if doc:
            if detailed:
                for line in doc.splitlines():
                    lines.append("    " + line)
            else:
                one = " / ".join(l.strip() for l in doc.splitlines() if l.strip())
                lines.append("    " + shared.clip(one, 140))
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
        label = item.get("name") if item.get("type") == "fn" else item.get("title")
        rows.append([
            item.get("id"),
            shared.clip(item.get("site") or "-", 24),
            item.get("type"),
            shared.clip(label or "-", 30),
            shared.clip(item.get("title") or "-", 36),
            shared.clip(",".join(item.get("tags") or []) or "-", 24),
            item.get("use_count", 0),
            fmt_time(item.get("updated_at")),
            ",".join(flags),
        ])
    ctx.out.table(
        [ctx.text("field.id"), ctx.text("field.site"), ctx.text("field.mem_type"),
         ctx.text("field.name"), ctx.text("field.title"), ctx.text("field.tags"),
         ctx.text("field.uses"), ctx.text("field.updated"), ctx.text("field.state")],
        rows,
        align=["left", "left", "left", "left", "left", "left", "right", "left", "left"],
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
    rows = [
        (ctx.text("field.site"), item.get("site")),
        (ctx.text("field.mem_type"), item.get("type")),
    ]
    if item.get("type") == "fn":
        rows.append((ctx.text("field.name"), item.get("name")))
        rows.append((ctx.text("field.signature"), item.get("signature")))
    rows += [
        (ctx.text("field.state"), ctx.text("msg.memory_enabled") if item.get("enabled", True)
         else ctx.text("msg.memory_disabled")),
        (ctx.text("field.tags"), ", ".join(item.get("tags") or []) or "-"),
        (ctx.text("field.created"), fmt_time(item.get("created_at"))),
        (ctx.text("field.updated"), fmt_time(item.get("updated_at"))),
        (ctx.text("field.last_used"), fmt_time(item.get("last_used_at"))),
        (ctx.text("field.uses"), "%d" % int(item.get("use_count") or 0)),
    ]
    ctx.out.kv(rows)
    doc = (item.get("doc") or "").strip()
    if doc:
        ctx.out.write("")
        ctx.out.write(ctx.out.paint(ctx.text("field.doc") + ":", "bold"))
        for line in doc.splitlines():
            ctx.out.write("  " + line)
    if item.get("type") == "fn":
        params = item.get("params") or []
        if params:
            ctx.out.write("")
            ctx.out.write(ctx.out.paint(ctx.text("field.params") + ":", "bold"))
            for param in params:
                bits = [param["name"], param.get("type") or "string"]
                if not param.get("required", True):
                    bits.append(ctx.text("msg.param_optional"))
                if "default" in param:
                    bits.append(ctx.text("msg.param_default",
                                         value=json.dumps(param["default"], ensure_ascii=False)))
                if param.get("desc"):
                    bits.append(param["desc"])
                ctx.out.write("  %-16s %s" % (param["name"], "  ".join(bits[1:])))
        returns = item.get("returns") or {}
        if returns:
            ctx.out.write("")
            ctx.out.write(ctx.out.paint(ctx.text("field.returns") + ":", "bold"))
            ctx.out.write("  " + json.dumps(returns, ensure_ascii=False))
        ops = item.get("ops") or []
        ctx.out.write("")
        ctx.out.write(ctx.out.paint(ctx.text("field.ops") + ":", "bold"))
        for i, op in enumerate(ops, 1):
            ctx.out.write("  %d. %s" % (i, format_op(op, limit=220)))
        ctx.out.write("")
        ctx.out.info(ctx.text("msg.memory_show_hint_call", cmd=_call_command(item)))
    return 0


# -------------------------------------------------------------------- add / update / delete
def cmd_mem_add(ctx):
    store = _store(ctx)
    spec = _load_fn_spec(ctx, ctx.opt("ops"), ctx.opt("fn"))

    def pick(cli_value, key):
        return cli_value if cli_value is not None else spec.get(key)

    site = pick(ctx.opt("site"), "site") or _need_site(ctx)
    doc = _text_arg(ctx, ctx.opt("doc")) if ctx.opt("doc") is not None else spec.get("doc")
    params = _text_arg(ctx, ctx.opt("params")) if ctx.opt("params") is not None else spec.get("params")
    returns = _text_arg(ctx, ctx.opt("returns")) if ctx.opt("returns") is not None else spec.get("returns")
    kind = ctx.opt("type")
    item = store.add(
        site,
        title=pick(ctx.opt("title"), "title"),
        kind=kind,
        name=pick(ctx.opt("name"), "name"),
        doc=doc or "",
        tags=ctx.opt("tags") if ctx.opt("tags") is not None else spec.get("tags"),
        params=params,
        returns=returns,
        ops=spec.get("ops"),
    )
    if ctx.emit({"memory": item}):
        return 0
    ctx.out.ok(ctx.text("msg.memory_created", id=item["id"], site=item["site"], title=item["title"]))
    if item.get("type") == "fn":
        ctx.out.info(item.get("signature") or "")
        ctx.out.info(ctx.text("msg.memory_show_hint_call", cmd=_call_command(item)))
    return 0


def cmd_mem_update(ctx):
    store = _store(ctx)
    ref = ctx.need(ctx.opt("ref"))
    spec = _load_fn_spec(ctx, ctx.opt("ops"), ctx.opt("fn"))
    changes = {}
    for opt_name, key in (("site", "site"), ("name", "name"), ("title", "title"), ("type", "type")):
        value = ctx.opt(opt_name)
        if value is not None:
            changes[key] = value
    if ctx.opt("doc") is not None:
        changes["doc"] = _text_arg(ctx, ctx.opt("doc"))
    if ctx.opt("tags") is not None:
        changes["tags"] = ctx.opt("tags")
    if ctx.opt("params") is not None:
        changes["params"] = _text_arg(ctx, ctx.opt("params"))
    if ctx.opt("returns") is not None:
        changes["returns"] = _text_arg(ctx, ctx.opt("returns"))
    for key in ("site", "name", "title", "type", "doc", "tags", "params", "returns", "ops"):
        if key in spec and key not in changes:
            changes[key] = spec[key]
    if ctx.opt("enable", False):
        changes["enabled"] = True
    if ctx.opt("disable", False):
        changes["enabled"] = False
    if not changes:
        raise DomateError("E_USAGE",
                          message="没有指定要修改的内容（--title/--doc/--ops/--enable/...）",
                          hint="mem")
    item = store.update(ref, **changes)
    if ctx.emit({"memory": item}):
        return 0
    ctx.out.ok(ctx.text("msg.memory_updated", id=item["id"], title=item["title"]))
    if item.get("type") == "fn":
        ctx.out.info(item.get("signature") or "")
    return 0


def cmd_mem_delete(ctx):
    store = _store(ctx)
    item = store.delete(ctx.need(ctx.opt("ref")))
    if ctx.emit({"deleted": item}):
        return 0
    ctx.out.ok(ctx.text("msg.memory_deleted", id=item["id"], site=item["site"], title=item["title"]))
    return 0


# -------------------------------------------------------------------- call
def _parse_call_args(ctx, ref):
    raw = {}
    args_text = ctx.opt("args")
    if args_text:
        text = _text_arg(ctx, args_text)
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise DomateError("E_USAGE", message="--args 不是合法 JSON：%s" % exc, hint="mem")
        if not isinstance(parsed, dict):
            raise DomateError("E_USAGE", message="--args 需要 JSON 对象 {参数名: 值}", hint="mem")
        raw.update(parsed)
    for pair in ctx.opt("arg") or []:
        text = str(pair)
        if "=" not in text:
            raise DomateError("E_USAGE", message="--arg 格式应为 名称=值：%s" % text, hint="mem")
        key, value = text.split("=", 1)
        key = key.strip()
        if not _NAME_RE.match(key):
            raise DomateError("E_USAGE", message="参数名不合法：%s" % key, hint="mem")
        raw[key] = value
    return raw


def cmd_mem_call(ctx):
    store = _store(ctx)
    item = store.resolve_fn(ctx.need(ctx.opt("ref")))
    raw_args = _parse_call_args(ctx, item)
    args = prepare_args(item, raw_args)
    meta = {
        "id": item["id"],
        "site": item["site"],
        "name": item.get("name"),
        "title": item.get("title"),
        "signature": item.get("signature"),
    }

    if ctx.opt("dry_run", False):
        steps = plan(item, args, store=store)
        result = {"memory": meta, "dry_run": True, "args": args,
                  "total": len(steps), "steps": steps}
        if ctx.emit(result):
            return 0
        ctx.out.title(ctx.text("msg.memory_call_dry_title", id=item["id"],
                               title=item.get("title") or item.get("name") or ""))
        for row in steps:
            ctx.out.write("  %d. %s" % (row["index"], row["call"]))
        return 0

    runner = Runner(ctx, store=store)
    try:
        value, trace, elapsed = runner.run(item, args)
    except FnFailure as exc:
        result = {"memory": meta, "ok": False, "args": args,
                  "elapsed_ms": exc.elapsed_ms, "steps": exc.trace}
        try:
            store.touch(item["id"])
        except Exception:
            pass
        if ctx.json_mode:
            ctx.out.json_out({"ok": False, "error": exc.to_dict(), "data": result})
        else:
            ctx.out.title(ctx.text("msg.memory_call_title", id=item["id"],
                                   title=item.get("title") or item.get("name") or ""))
            _print_trace(ctx, exc.trace)
            ctx.out.error(exc.message(), exc.hint_text(ctx.i18n))
        return exit_code(exc.code)

    result = {"memory": meta, "ok": True, "args": args, "result": value,
              "elapsed_ms": elapsed, "steps": trace}
    try:
        store.touch(item["id"])
    except Exception:
        pass
    if ctx.emit(result):
        return 0
    ctx.out.title(ctx.text("msg.memory_call_title", id=item["id"],
                           title=item.get("title") or item.get("name") or ""))
    _print_trace(ctx, trace)
    ctx.out.ok(ctx.text("msg.memory_call_summary", ms=elapsed))
    ctx.out.write("")
    ctx.out.write(ctx.out.paint("→", "bold") + " " + _render_result(value))
    return 0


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
    p.add_argument("--type", default=None, choices=["fn", "note"],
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

    def add_definition_options(target, update=False):
        target.add_argument("--site", default=None, help=i18n.t("cmd.mem_add.opt.site"))
        target.add_argument("--name", default=None, help=i18n.t("cmd.mem_add.opt.name"))
        target.add_argument("--title", default=None, help=i18n.t("cmd.mem_add.opt.title"))
        target.add_argument("--type", default=None, choices=["fn", "note"],
                            help=i18n.t("cmd.mem_add.opt.type"))
        target.add_argument("--doc", "--content", dest="doc", default=None,
                            help=i18n.t("cmd.mem_add.opt.doc"))
        target.add_argument("--tags", default=None, help=i18n.t("cmd.mem_add.opt.tags"))
        target.add_argument("--params", default=None, help=i18n.t("cmd.mem_add.opt.params"))
        target.add_argument("--returns", default=None, help=i18n.t("cmd.mem_add.opt.returns"))
        target.add_argument("--ops", default=None, help=i18n.t("cmd.mem_add.opt.ops"))
        target.add_argument("--fn", default=None, help=i18n.t("cmd.mem_add.opt.fn"))

    p = sub.add_parser("add", parents=[global_parser],
                       help=i18n.t("cmd.mem_add.brief"),
                       description=i18n.t("cmd.mem_add.desc"))
    add_definition_options(p)
    p.set_defaults(handler=cmd_mem_add)

    p = sub.add_parser("update", parents=[global_parser],
                       help=i18n.t("cmd.mem_update.brief"),
                       description=i18n.t("cmd.mem_update.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_update.arg.ref"))
    add_definition_options(p, update=True)
    state_group = p.add_mutually_exclusive_group()
    state_group.add_argument("--enable", action="store_true", help=i18n.t("cmd.mem_update.opt.enable"))
    state_group.add_argument("--disable", action="store_true", help=i18n.t("cmd.mem_update.opt.disable"))
    p.set_defaults(handler=cmd_mem_update)

    p = sub.add_parser("delete", parents=[global_parser],
                       help=i18n.t("cmd.mem_delete.brief"),
                       description=i18n.t("cmd.mem_delete.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_delete.arg.ref"))
    p.set_defaults(handler=cmd_mem_delete)

    p = sub.add_parser("call", parents=[global_parser],
                       help=i18n.t("cmd.mem_call.brief"),
                       description=i18n.t("cmd.mem_call.desc"))
    p.add_argument("ref", help=i18n.t("cmd.mem_call.arg.ref"))
    p.add_argument("--arg", action="append", default=None, metavar="KEY=VALUE",
                   help=i18n.t("cmd.mem_call.opt.arg"))
    p.add_argument("--args", default=None,
                   help=i18n.t("cmd.mem_call.opt.args"))
    p.add_argument("--dry-run", action="store_true", help=i18n.t("cmd.mem_call.opt.dry_run"))
    p.set_defaults(handler=cmd_mem_call)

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
