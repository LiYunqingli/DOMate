# -*- coding: utf-8 -*-
"""记忆系统测试：v2 函数记忆存储 / 解释器 / CLI / 可视化 API。

全程用临时记忆文件，不依赖真实浏览器与后台服务。
运行： python tests/test_memory.py
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib.config import Config                        # noqa: E402
from lib.errors import DomateError                  # noqa: E402
from lib.interp import (FnFailure, Runner, plan, prepare_args,  # noqa: E402
                        validate_ops)
from lib.memory import MemoryStore, normalize_site  # noqa: E402
from memview.server import MemoryServer             # noqa: E402

PASSED = []
FAILED = []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print("  [PASS] %s" % name)
    else:
        FAILED.append(name)
        print("  [FAIL] %s %s" % (name, detail))


def cli_env(memory_file):
    env = dict(os.environ)
    env["DOMATE_MEMORY_FILE"] = memory_file
    env["PYTHONIOENCODING"] = "utf-8"
    env["NO_COLOR"] = "1"
    return env


def cli(memory_file, *args):
    cmd = [sys.executable, os.path.join(ROOT, "main.py")] + list(args)
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=60,
                          env=cli_env(memory_file))
    return proc.returncode, proc.stdout, proc.stderr


def cli_json(memory_file, *args):
    code, out, err = cli(memory_file, *(list(args) + ["--json"]))
    try:
        return code, json.loads(out), err
    except ValueError:
        return code, None, err or out


# ==================================================================== 存储
SEARCH_OPS = [
    {"op": "goto", "url": "https://example.com/search?q=${args.kw}"},
    {"op": "type", "target": {"css": "#q"}, "text": "${args.kw}"},
    {"op": "click", "target": {"text": "搜索"}},
    {"op": "find", "target": {"css": ".result-row"}, "limit": 10, "as": "rows"},
    {"op": "return", "value": {"count": "${steps.rows}", "url": "https://example.com/search"}},
]


def search_spec(**overrides):
    spec = {
        "name": "search",
        "title": "搜索",
        "doc": "在搜索框输入关键词并提交",
        "tags": ["搜索"],
        "params": [
            {"name": "kw", "type": "string", "required": True, "desc": "关键词"},
            {"name": "page", "type": "int", "default": 1},
        ],
        "returns": {"count": "list", "url": "string"},
        "ops": SEARCH_OPS,
    }
    spec.update(overrides)
    return spec


def test_store(tmp):
    path = os.path.join(tmp, "store.json")
    store = MemoryStore(path)

    check("站点归一化去协议/www/路径", normalize_site("https://www.Example.com/login?x=1") == "example.com")
    check("站点归一化保留域名", normalize_site("shop.example.com") == "shop.example.com")
    try:
        normalize_site("not a site")
        check("非法站点被拒绝", False)
    except DomateError as exc:
        check("非法站点被拒绝", exc.code == "E_MEMORY")

    note = store.add("https://www.example.com/a", "订单页结构", kind="note",
                     doc="表格在 #orders", tags="订单, 选择器, 订单")
    check("创建 note 记忆", note["type"] == "note" and note["site"] == "example.com" and
          note["tags"] == ["订单", "选择器"] and note["signature"] == "", note)

    try:
        store.add("example.com", "订单页结构", kind="note", doc="重复")
        check("同站点同名拒绝", False)
    except DomateError as exc:
        check("同站点同名拒绝", exc.code == "E_MEMORY_EXISTS")

    spec = search_spec()
    fn = store.add("example.com", name=spec["name"], title=spec["title"], doc=spec["doc"],
                   tags=spec["tags"], params=spec["params"], returns=spec["returns"], ops=spec["ops"])
    check("创建函数记忆自动判类型", fn["type"] == "fn" and fn["name"] == "search", fn)
    check("函数签名格式", fn["signature"] ==
          "search(kw: string, page?: int = 1) → {count: list, url: string}", fn.get("signature"))
    check("参数默认值已类型化", fn["params"][1]["default"] == 1 and
          fn["params"][1]["required"] is False, fn["params"])

    try:
        store.add("example.com", name="search", title="另一个标题",
                  params=spec["params"], ops=SEARCH_OPS)
        check("同站点同名函数拒绝", False)
    except DomateError as exc:
        check("同站点同名函数拒绝", exc.code == "E_MEMORY_EXISTS")

    try:
        store.add("example.com", title="没有函数体", kind="fn", ops=[])
        check("函数必须有 ops", False)
    except DomateError:
        check("函数必须有 ops", True)

    try:
        store.add("example.com", title="没有函数名", kind="fn", ops=SEARCH_OPS)
        check("函数必须有 name", False)
    except DomateError:
        check("函数必须有 name", True)

    try:
        store.add("example.com", "正文", kind="note", doc="x", ops=SEARCH_OPS)
        check("note 不能带 ops", False)
    except DomateError:
        check("note 不能带 ops", True)

    try:
        store.add("example.com", name="badop", ops=[{"op": "teleport"}])
        check("未知操作被拒绝", False)
    except DomateError as exc:
        check("未知操作被拒绝", exc.code == "E_FN" and "teleport" in exc.message(), exc.message())

    try:
        store.add("example.com", name="badref", ops=[
            {"op": "goto", "url": "https://x/${args.missing}"}])
        check("未声明参数引用被拒绝", False)
    except DomateError as exc:
        check("未声明参数引用被拒绝", exc.code == "E_FN" and "missing" in exc.message(), exc.message())

    try:
        store.add("example.com", name="badtype", params=[{"name": "n", "type": "int", "default": "abc"}],
                  ops=[{"op": "return", "value": {}}])
        check("参数默认值类型校验", False)
    except DomateError as exc:
        check("参数默认值类型校验", exc.code == "E_MEMORY", exc.message())

    try:
        store.add("example.com", name="badret", returns={"x": "nope"}, ops=[{"op": "return", "value": {}}])
        check("返回值类型校验", False)
    except DomateError as exc:
        check("返回值类型校验", exc.code == "E_MEMORY", exc.message())

    # 落盘重载
    reloaded = MemoryStore(path)
    check("落盘后重新加载", len(reloaded.memories) == 2, reloaded.memories)

    # 召回：域名精确匹配 + 关键词
    hits = reloaded.recall("https://sub.example.com/pay", limit=10, touch=True)
    check("域名召回返回同站记忆", len(hits) == 2, [h[0]["title"] for h in hits])
    check("recall 累计使用次数", all(h[0]["use_count"] == 1 for h in hits), hits)
    hits = reloaded.recall("search", limit=10, touch=False)
    check("按函数名召回命中", hits and hits[0][0]["id"] == fn["id"], [h[0]["name"] for h in hits])
    hits = reloaded.recall("订单", limit=10, touch=False)
    check("中文关键词召回", len(hits) == 1 and hits[0][0]["id"] == note["id"], hits)
    check("recall 不命中无关词", reloaded.recall("完全无关词", touch=False) == [])

    # 解析引用
    by_site_name = reloaded.resolve_fn("example.com/search")
    check("site/name 解析函数", by_site_name["id"] == fn["id"])
    by_name = reloaded.resolve_fn("search", site="example.com")
    check("同站点按名称解析函数", by_name["id"] == fn["id"])
    try:
        reloaded.resolve_fn("订单页结构")
        check("note 不能当函数调用", False)
    except DomateError as exc:
        check("note 不能当函数调用", exc.code == "E_MEMORY", exc.message())
    try:
        reloaded.resolve("no-such-id")
        check("找不到记忆报错", False)
    except DomateError as exc:
        check("找不到记忆报错", exc.code == "E_MEMORY_NOT_FOUND")

    # 跨站点同名函数歧义
    store2 = MemoryStore(os.path.join(tmp, "ambig.json"))
    store2.add("a.com", name="pick", ops=[{"op": "return", "value": 1}])
    store2.add("b.com", name="pick", ops=[{"op": "return", "value": 2}])
    try:
        store2.resolve_fn("pick")
        check("跨站点同名函数提示歧义", False)
    except DomateError as exc:
        check("跨站点同名函数提示歧义", exc.code == "E_MEMORY" and "多条" in exc.message(), exc.message())
    check("site/name 可消歧", store2.resolve_fn("b.com/pick")["site"] == "b.com")

    # 更新
    updated = reloaded.update(fn["id"], doc="新版说明", params=[{"name": "kw", "type": "string"}])
    check("更新函数说明与参数", updated["doc"] == "新版说明" and len(updated["params"]) == 1 and
          updated["signature"].startswith("search(kw: string)"), updated["signature"])
    disabled = reloaded.update(note["id"], enabled=False)
    check("禁用记忆", disabled["enabled"] is False)
    check("禁用后 recall 不返回", all(h[0]["id"] != note["id"]
                                   for h in reloaded.recall("example.com", touch=False)))
    check("列表默认隐藏禁用", len(reloaded.list()) == 1)
    check("列表 --all 含禁用", len(reloaded.list(include_disabled=True)) == 2)
    check("按类型筛选", len(reloaded.list(kind="fn")) == 1)

    stats = reloaded.stats()
    check("统计区分函数与知识", stats["functions"] == 1 and stats["notes"] == 1 and
          stats["total"] == 2, stats)
    counts = reloaded.counts_by_site()
    check("按站点计数只算启用项", counts.get("example.com") == 1, counts)
    check("URL 相关计数支持子域", reloaded.count_for_url("https://m.example.com/x") == 1)

    # 导入导出
    exported = reloaded.export_data()
    check("导出带版本号", exported["version"] == 2)
    other = MemoryStore(os.path.join(tmp, "other.json"))
    result = other.import_data(exported)
    check("导入新增全部", result["imported"] == 2, result)
    result = other.import_data(exported)
    check("重复导入被跳过", result["imported"] == 0 and result["skipped"] == 2, result)

    # 删除
    deleted = reloaded.delete(fn["id"])
    check("删除记忆", deleted["id"] == fn["id"] and len(reloaded.memories) == 1)
    try:
        reloaded.delete("no-such-id")
        check("删除不存在的记忆报错", False)
    except DomateError as exc:
        check("删除不存在的记忆报错", exc.code == "E_MEMORY_NOT_FOUND")

    # 旧版 v1 文件：备份后按空库处理
    legacy_path = os.path.join(tmp, "legacy.json")
    with open(legacy_path, "w", encoding="utf-8") as fp:
        json.dump({"version": 1, "memories": [{
            "id": "old1", "site": "example.com", "title": "旧快捷", "type": "shortcut",
            "steps": ["click text=登录"], "content": "", "tags": [], "enabled": True}]}, fp)
    legacy = MemoryStore(legacy_path)
    check("v1 数据被丢弃", legacy.memories == [])
    check("v1 文件已备份", os.path.isfile(legacy_path + ".v1.bak.json"))
    legacy.add("example.com", "新知识", kind="note", doc="x")
    check("新保存覆盖为 v2", json.load(open(legacy_path, encoding="utf-8"))["version"] == 2)


# ==================================================================== 解释器
class FakeCtx(object):
    def __init__(self):
        self.calls = []
        self.responses = {}

    def call(self, action, params=None, timeout=None):
        self.calls.append({"action": action, "params": params, "timeout": timeout})
        if action in self.responses:
            value = self.responses[action]
            if isinstance(value, Exception):
                raise value
            return value
        defaults = {
            "dom.wait": {"found": True, "elapsed": 5},
            "dom.text": {"text": "示例标题"},
            "dom.count": {"count": 3},
            "dom.attr": {"exists": True, "value": "abc"},
            "dom.find": {"items": [{"n": 1}, {"n": 2}]},
            "script.inject": {"value": 42, "type": "number"},
            "act.click": {"ok": True},
        }
        return defaults.get(action, {"echo": action})

    def timeout(self, extra=0):
        return 30 + extra

    def opt(self, name, default=None):
        return default


def test_interp(tmp):
    store = MemoryStore(os.path.join(tmp, "interp.json"))

    # prepare_args 校验与类型转换
    item = store.add("example.com", name="search", title="搜索", tags=["搜索"],
                     params=search_spec()["params"], returns=search_spec()["returns"],
                     ops=SEARCH_OPS)
    args = prepare_args(item, {"kw": "手机", "page": "2"})
    check("参数类型转换 int", args == {"kw": "手机", "page": 2}, args)
    check("默认值填充", prepare_args(item, {"kw": "x"})["page"] == 1)
    try:
        prepare_args(item, {})
        check("缺必填参数报错", False)
    except DomateError as exc:
        check("缺必填参数报错", exc.code == "E_FN_ARGS")
    try:
        prepare_args(item, {"kw": "x", "nope": 1})
        check("未知参数报错", False)
    except DomateError as exc:
        check("未知参数报错", exc.code == "E_FN_ARGS" and "nope" in exc.message())
    try:
        prepare_args(item, {"kw": "x", "page": "abc"})
        check("类型不符报错", False)
    except DomateError as exc:
        check("类型不符报错", exc.code == "E_FN_ARGS")

    # 执行：导航 + 输入 + 点击 + 查找 + 返回
    ctx = FakeCtx()
    runner = Runner(ctx, store=store)
    result, trace, _ = runner.run(item, args)
    actions = [c["action"] for c in ctx.calls]
    check("动作序列映射到 RPC", actions == ["nav.goto", "act.type", "act.click", "dom.find"], actions)
    check("goto 模板插值", ctx.calls[0]["params"]["url"] == "https://example.com/search?q=手机", ctx.calls[0])
    check("target 对象转选择器结构", ctx.calls[1]["params"]["selector"] ==
          {"by": "css", "value": "#q", "index": None}, ctx.calls[1]["params"])
    check("click text 目标", ctx.calls[2]["params"]["selector"] ==
          {"by": "text", "value": "搜索", "index": None}, ctx.calls[2]["params"])
    check("返回值字段绑定", result == {"count": [{"n": 1}, {"n": 2}], "url": "https://example.com/search"}, result)
    check("trace 记录每步且带解析后的 call", len(trace) == 5 and
          trace[0]["call"] == "goto(url=https://example.com/search?q=手机)" and
          all(e["ok"] for e in trace), trace[0])

    # expect 失败 → E_FN_EXPECT，带步骤号
    fail_item = store.add("example.com", name="wait_fail", ops=[
        {"op": "goto", "url": "https://example.com"},
        {"op": "expect", "target": {"css": ".done"}, "timeout": 1, "message": "结果没出来"},
    ])
    ctx2 = FakeCtx()
    ctx2.responses["dom.wait"] = {"found": False, "elapsed": 1}
    try:
        Runner(ctx2, store=store).run(fail_item, {})
        check("expect 超时失败", False)
    except FnFailure as exc:
        check("expect 超时失败", exc.code == "E_FN_EXPECT" and exc.step == 2 and exc.op == "expect" and
              "结果没出来" in exc.message(), exc.to_dict())
        check("失败携带 trace", len(exc.trace) == 2 and exc.trace[1]["ok"] is False, exc.trace)

    # 浏览器错误透传错误码
    rpc_fail = store.add("example.com", name="click_fail", ops=[
        {"op": "click", "target": {"css": "#missing"}}])
    ctx3 = FakeCtx()
    ctx3.responses["act.click"] = DomateError("E_ELEMENT", message="找不到元素")
    try:
        Runner(ctx3, store=store).run(rpc_fail, {})
        check("RPC 失败包装为步骤失败", False)
    except FnFailure as exc:
        check("RPC 失败包装为步骤失败", exc.code == "E_ELEMENT" and exc.step == 1 and
              "第 1 步 click" in exc.message(), exc.to_dict())

    # 未定义变量
    bad_var = store.add("example.com", name="bad_var", ops=[
        {"op": "return", "value": {"x": "${vars.nope}"}}])
    try:
        Runner(FakeCtx(), store=store).run(bad_var, {})
        check("未定义变量报错", False)
    except FnFailure as exc:
        check("未定义变量报错", exc.code == "E_FN_VAR" and "vars.nope" in exc.message(), exc.to_dict())

    # set / if / each(collect) / 读取类绑定
    flow = store.add("example.com", name="flow", params=[{"name": "n", "type": "int", "required": True}],
                     returns={"total": "int", "label": "string", "items": "list"},
                     ops=[
                         {"op": "set", "name": "base", "value": "${args.n}"},
                         {"op": "if", "when": "${args.n}", "then": [
                             {"op": "set", "name": "label", "value": "positive"},
                         ], "else": [
                             {"op": "set", "name": "label", "value": "non-positive"},
                         ]},
                         {"op": "text", "target": {"css": "h1"}, "as": "title"},
                         {"op": "each", "items": [1, 2, 3], "var": "i", "collect": "${vars.i}", "as": "nums",
                          "do": [{"op": "set", "name": "last", "value": "${vars.i}"}]},
                         {"op": "return", "value": {"total": "${vars.base}", "label": "${vars.label}",
                                                    "items": "${steps.nums}"}},
                     ])
    ctx4 = FakeCtx()
    result4, _, _ = Runner(ctx4, store=store).run(flow, {"n": 5})
    check("set / if / each collect / return", result4 == {"total": 5, "label": "positive",
                                                          "items": [1, 2, 3]}, result4)
    result4b, _, _ = Runner(FakeCtx(), store=store).run(flow, {"n": 0})
    check("if 走 else 分支", result4b["label"] == "non-positive", result4b)
    check("返回值类型不符校验", True)
    bad_ret = store.add("example.com", name="bad_ret", returns={"total": "int"},
                        ops=[{"op": "return", "value": {"total": "5"}}])
    try:
        Runner(FakeCtx(), store=store).run(bad_ret, {})
        check("返回值类型不符报错", False)
    except FnFailure as exc:
        check("返回值类型不符报错", exc.code == "E_FN" and "total" in exc.message(), exc.to_dict())

    # 读取类 op 的绑定值
    reads = store.add("example.com", name="reads", ops=[
        {"op": "count", "target": {"css": "li"}, "as": "n"},
        {"op": "attr", "target": {"css": "a"}, "name": "href", "as": "href"},
        {"op": "eval", "code": "1+1", "as": "v"},
        {"op": "return", "value": {"n": "${steps.n}", "href": "${steps.href}", "v": "${steps.v}"}},
    ])
    result_r, _, _ = Runner(FakeCtx(), store=store).run(reads, {})
    check("count/attr/eval 绑定值", result_r == {"n": 3, "href": "abc", "v": 42}, result_r)

    # 子函数调用 + 递归保护
    child = store.add("example.com", name="child", params=[{"name": "x", "type": "string"}],
                      ops=[{"op": "return", "value": {"v": "child:${args.x}"}}])
    parent = store.add("example.com", name="parent", params=[{"name": "a", "type": "string"}],
                       returns={"out": "string"},
                       ops=[
                           {"op": "call", "fn": "child", "args": {"x": "${args.a}"}, "as": "r"},
                           {"op": "return", "value": {"out": "${steps.r.v}"}},
                       ])
    result_c, trace_c, _ = Runner(FakeCtx(), store=store).run(parent, {"a": "ok"})
    check("call 调用同站点子函数", result_c == {"out": "child:ok"}, result_c)
    check("call trace 嵌套子步骤", trace_c[0].get("fn") == "child" and
          trace_c[0].get("steps"), trace_c[0])
    loop = store.add("example.com", name="loop", ops=[{"op": "call", "fn": "loop"}])
    try:
        Runner(FakeCtx(), store=store).run(loop, {})
        check("循环调用被拦截", False)
    except FnFailure as exc:
        check("循环调用被拦截", exc.code == "E_FN_CALL" and "循环" in exc.message(), exc.to_dict())

    # return 不能在 each 内
    bad_each = store.add("example.com", name="bad_each", ops=[
        {"op": "each", "items": [1], "do": [{"op": "return", "value": 1}]}])
    try:
        Runner(FakeCtx(), store=store).run(bad_each, {})
        check("each 内禁止 return", False)
    except FnFailure as exc:
        check("each 内禁止 return", "each" in exc.message(), exc.to_dict())

    # 目标定位支持字符串 / 索引
    check("字符串选择器目标", Runner(FakeCtx(), store=store).run(
        store.add("example.com", name="t_target", ops=[
            {"op": "click", "target": "css=#a@2"},
            {"op": "click", "target": {"index": 3}}]), {})[0] is None)
    ctx5 = FakeCtx()
    t_target = store.resolve_fn("t_target")
    Runner(ctx5, store=store).run(t_target, {})
    check("字符串与索引目标解析", ctx5.calls[0]["params"]["selector"] == {"by": "css", "value": "#a", "index": 2}
          and ctx5.calls[1]["params"]["selector"] == {"by": "css", "value": '[data-domate-idx="3"]', "index": None},
          [c["params"] for c in ctx5.calls])

    # wait 返回 bool（不抛错）
    w = store.add("example.com", name="wait_bool", ops=[
        {"op": "wait", "target": {"css": ".x"}, "timeout": 1, "as": "ok"},
        {"op": "return", "value": {"ok": "${steps.ok}"}}])
    ctx6 = FakeCtx()
    ctx6.responses["dom.wait"] = {"found": False, "elapsed": 1}
    check("wait 超时返回 false 不中断", Runner(ctx6, store=store).run(w, {})[0] == {"ok": False})

    # 校验器细项
    try:
        validate_ops([{"op": "click"}])
        check("click 缺 target 被拒绝", False)
    except DomateError as exc:
        check("click 缺 target 被拒绝", "target" in exc.message())
    try:
        validate_ops([{"op": "click", "target": {"css": "#a"}, "bogus": 1}])
        check("未知字段被拒绝", False)
    except DomateError as exc:
        check("未知字段被拒绝", "bogus" in exc.message())
    try:
        validate_ops([{"op": "wait"}])
        check("wait 缺目标被拒绝", False)
    except DomateError as exc:
        check("wait 缺目标被拒绝", "target" in exc.message())

    # dry-run 计划
    planned = plan(item, {"kw": "手机", "page": 2}, store=store)
    check("dry-run 代入参数", planned[0]["call"] == "goto(url=https://example.com/search?q=手机)", planned)
    check("dry-run 保留步骤引用占位", "${steps.rows}" in planned[4]["call"], planned[4])


# ==================================================================== CLI
def test_cli(tmp):
    path = os.path.join(tmp, "cli.json")
    fn_path = os.path.join(tmp, "search_fn.json")
    spec = search_spec()
    with open(fn_path, "w", encoding="utf-8") as fp:
        json.dump(spec, fp, ensure_ascii=False)

    code, out, err = cli(path, "mem", "path")
    check("mem path 可运行", code == 0 and "记忆存储" in out, err or out)

    code, out, _ = cli(path, "mem", "list")
    check("空记忆列表给出提示", code == 0 and "还没有任何记忆" in out, out)

    code, payload, _ = cli_json(path, "mem", "recall", "no-such-site-12345.invalid")
    check("CLI recall 无结果时 JSON 提示补记忆", code == 0 and payload["data"]["count"] == 0 and
          "mem add" in payload["data"].get("tip", ""), payload)

    code, payload, err = cli_json(path, "mem", "add", "--site", "https://www.example.com",
                                  "--title", "订单页结构", "--doc", "表格在 #orders",
                                  "--tags", "订单,选择器")
    note_id = ((payload or {}).get("data") or {}).get("memory", {}).get("id")
    check("CLI 创建 note", code == 0 and bool(note_id), err or payload)

    code, payload, err = cli_json(path, "mem", "add", "--site", "example.com", "--fn", fn_path)
    fn_item = ((payload or {}).get("data") or {}).get("memory", {})
    fn_id = fn_item.get("id")
    check("CLI 用 --fn 创建函数", code == 0 and fn_item.get("type") == "fn" and
          fn_item.get("name") == "search" and fn_item.get("signature", "").startswith("search(kw: string"),
          err or payload)

    code, payload, err = cli_json(path, "mem", "add", "--site", "example.com",
                                  "--name", "bad_fn", "--ops", '[{"op":"nope"}]')
    check("CLI 非法 op 被拒绝", code != 0 and payload and payload["error"]["code"] == "E_FN", payload)

    # 不依赖浏览器的纯计算函数：set / return
    calc_ops = [
        {"op": "set", "name": "t", "value": "${args.a}"},
        {"op": "return", "value": {"total": "${vars.t}", "b": "${args.b}", "who": "hello ${args.who}"}},
    ]
    code, payload, err = cli_json(path, "mem", "add", "--site", "example.com", "--name", "calc",
                                  "--params",
                                  '[{"name":"a","type":"int","required":true},'
                                  '{"name":"b","type":"int","default":2},'
                                  '{"name":"who","type":"string","default":"world"}]',
                                  "--returns", '{"total":"int","b":"int","who":"string"}',
                                  "--ops", json.dumps(calc_ops))
    calc = ((payload or {}).get("data") or {}).get("memory", {})
    check("CLI 用 --ops/--params/--returns 创建函数", code == 0 and calc.get("type") == "fn" and
          calc.get("signature") ==
          "calc(a: int, b?: int = 2, who?: string = \"world\") → {total: int, b: int, who: string}",
          err or payload)

    code, payload, _ = cli_json(path, "mem", "show", "example.com/search")
    shown = ((payload or {}).get("data") or {}).get("memory", {})
    check("CLI show 支持 site/name", code == 0 and shown.get("id") == fn_id, payload)

    code, out, _ = cli(path, "mem", "show", fn_id)
    check("CLI show 文本输出签名与操作", code == 0 and "search(kw: string" in out and
          "goto(url=" in out and "mem call example.com/search" in out, out)

    code, payload, _ = cli_json(path, "mem", "recall", "https://example.com/order")
    items = ((payload or {}).get("data") or {}).get("items", [])
    check("CLI recall 返回站点记忆", code == 0 and len(items) == 3 and
          payload["data"]["site"] == "example.com" and items[0].get("signature") is not None, payload)

    code, payload, _ = cli_json(path, "mem", "call", "example.com/search", "--dry-run",
                                "--arg", "kw=手机 保护壳", "--arg", "page=3")
    steps = ((payload or {}).get("data") or {}).get("steps", [])
    check("CLI call --dry-run 代入参数", code == 0 and steps and
          "https://example.com/search?q=手机 保护壳" in steps[0]["call"] and
          "--arg" not in steps[0]["call"], payload)

    code, payload, _ = cli_json(path, "mem", "call", "calc", "--arg", "a=40", "--arg", "b=2")
    result = ((payload or {}).get("data") or {}).get("result")
    check("CLI call 执行并返回结构化结果", code == 0 and
          result == {"total": 40, "b": 2, "who": "hello world"}, payload)

    code, payload, _ = cli_json(path, "mem", "call", "example.com/calc", "--arg", "a=1", "--arg", "who=DOMate")
    check("CLI call 类型强转与字符串插值", code == 0 and payload["data"]["result"] ==
          {"total": 1, "b": 2, "who": "hello DOMate"}, payload)

    code, payload, err = cli_json(path, "mem", "call", "calc")
    check("CLI call 缺必填参数退出码 2", code == 2 and payload and
          payload["error"]["code"] == "E_FN_ARGS", (code, payload, err))

    code, payload, _ = cli_json(path, "mem", "call", "calc", "--arg", "a=1", "--arg", "zzz=1")
    check("CLI call 未知参数退出码 2", code == 2 and payload["error"]["code"] == "E_FN_ARGS", payload)

    code, payload, _ = cli_json(path, "mem", "call", "calc", "--arg", "a=not-int")
    check("CLI call 类型错误退出码 2", code == 2 and payload["error"]["code"] == "E_FN_ARGS", payload)

    # 失败结果带 trace（返回值类型不符，不碰浏览器）
    bad_ret_ops = [{"op": "set", "name": "x", "value": 1},
                   {"op": "return", "value": {"total": "not-an-int"}}]
    cli_json(path, "mem", "add", "--site", "example.com", "--name", "bad_ret",
             "--returns", '{"total":"int"}', "--ops", json.dumps(bad_ret_ops))
    code, payload, err = cli_json(path, "mem", "call", "example.com/bad_ret")
    check("CLI call 失败输出结构化错误与 trace", code == 1 and payload and
          payload["ok"] is False and payload["error"]["code"] == "E_FN" and
          len(payload["data"]["steps"]) == 2 and payload["error"]["step"] == 2, (code, payload, err))

    code, out, _ = cli(path, "mem", "call", "calc", "--arg", "a=1")
    check("CLI call 文本模式打印结果", code == 0 and '"total": 1' in out and "调用完成" in out, out)

    code, payload, _ = cli_json(path, "mem", "show", "calc")
    check("CLI call 累计使用次数", payload["data"]["memory"]["use_count"] >= 1, payload["data"]["memory"])

    code, payload, _ = cli_json(path, "mem", "update", calc["id"], "--doc", "计算函数")
    check("CLI update 修改说明", code == 0 and payload["data"]["memory"]["doc"] == "计算函数", payload)

    code, payload, _ = cli_json(path, "mem", "update", note_id, "--disable")
    check("CLI 禁用记忆", code == 0 and payload["data"]["memory"]["enabled"] is False, payload)

    code, payload, _ = cli_json(path, "mem", "list", "--type", "note", "--all")
    check("CLI list 按类型筛选含禁用", code == 0 and payload["data"]["count"] == 1, payload)

    export_path = os.path.join(tmp, "export.json")
    code, out, err = cli(path, "mem", "export", export_path)
    check("CLI export 写文件", code == 0 and os.path.isfile(export_path) and "4" in out, err or out)

    other_path = os.path.join(tmp, "cli-import.json")
    code, payload, _ = cli_json(other_path, "mem", "import", export_path)
    check("CLI import 导入", code == 0 and payload["data"]["imported"] == 4, payload)

    code, payload, _ = cli_json(path, "mem", "delete", fn_id)
    check("CLI delete 删除", code == 0 and payload["data"]["deleted"]["id"] == fn_id, payload)

    code, payload, _ = cli_json(path, "mem", "show", fn_id)
    check("CLI 删除后查找返回 E_MEMORY_NOT_FOUND", code == 1 and
          payload and payload["error"]["code"] == "E_MEMORY_NOT_FOUND", payload)

    code, out, _ = cli(path, "help", "mem", "call")
    check("help mem call 有文档", code == 0 and "--arg" in out and "--dry-run" in out, out)
    code, out, _ = cli(path, "help")
    check("帮助总览包含 mem call", code == 0 and "mem call" in out and "mem run" not in out, out)


# ==================================================================== 网页
def test_web(tmp):
    path = os.path.join(tmp, "web.json")
    MemoryStore(path).add("example.com", "订单页结构", kind="note", doc="表格在 #orders", tags=["订单"])
    server = MemoryServer(("127.0.0.1", 0), Config(), path)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % port
    header = {"X-Requested-With": "domate-memview", "Content-Type": "application/json"}

    def request(method, url, body=None, headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(base + url, data=data, method=method,
                                     headers=headers if headers is not None else header)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    fn_body = dict(search_spec())
    fn_body.update({"site": "https://www.example.com", "type": "fn"})
    try:
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
        check("网页首页可访问", "DOMate 记忆库" in html and "/static/app.js" in html and
              "fOps" in html, html[:200])
        with urllib.request.urlopen(base + "/static/app.js", timeout=5) as resp:
            check("静态脚本可访问", resp.status == 200 and len(resp.read()) > 1000)
        with urllib.request.urlopen(base + "/static/app.css", timeout=5) as resp:
            check("静态样式可访问", resp.status == 200 and len(resp.read()) > 1000)

        status, data = request("GET", "/api/memories", headers={})
        check("GET 列表", status == 200 and data["ok"] and data["data"]["count"] == 1 and
              data["data"]["stats"]["notes"] == 1, data)

        status, data = request("GET", "/api/meta", headers={})
        check("GET meta 返回 schema 版本", status == 200 and data["data"]["schema"] == 2, data)
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            page = resp.read().decode("utf-8")
        check("首页加载带版本参数的静态资源", "app.js?v=" in page and "app.css?v=" in page, page[:300])

        status, data = request("POST", "/api/memories", body=fn_body,
                               headers={"Content-Type": "application/json"})
        check("写接口缺请求头被拒", status == 403 and not data.get("ok"), data)

        status, data = request("POST", "/api/memories", body=fn_body)
        created = ((data or {}).get("data") or {}).get("memory") or {}
        check("POST 创建函数记忆", status == 201 and created.get("site") == "example.com" and
              created.get("type") == "fn" and created.get("signature", "").startswith("search("), data)

        bad_fn = dict(search_spec())
        bad_fn.update({"site": "example.com", "name": "broken",
                       "ops": [{"op": "throw"}]})
        status, data = request("POST", "/api/memories", body=bad_fn)
        check("POST 非法函数返回 400", status == 400 and data["error"]["code"] == "E_FN", data)

        status, data = request("POST", "/api/memories",
                               body={"site": "example.com", "title": "搜索", "type": "note",
                                     "doc": "dup"})
        check("POST 重复返回 409", status == 409 and data["error"]["code"] == "E_MEMORY_EXISTS", data)

        status, data = request("GET", "/api/memories?type=fn&q=%E6%90%9C%E7%B4%A2", headers={})
        check("GET 支持筛选与搜索", status == 200 and data["data"]["count"] == 1, data)

        status, data = request("GET", "/api/memories?site=example.com&all=1", headers={})
        check("GET 返回站点与标签清单", status == 200 and data["data"]["sites"] == ["example.com"] and
              "搜索" in data["data"]["tags"], data)

        new_ops = [{"op": "return", "value": {"count": [], "url": "https://example.com/v2"}}]
        status, data = request("PUT", "/api/memories/" + created["id"],
                               body={"title": "搜索v2", "enabled": False, "doc": "新说明", "ops": new_ops})
        updated = ((data or {}).get("data") or {}).get("memory") or {}
        check("PUT 修改函数记忆", status == 200 and updated.get("title") == "搜索v2" and
              updated.get("enabled") is False and updated.get("doc") == "新说明" and
              updated.get("ops") == new_ops, data)

        status, data = request("GET", "/api/memories?all=1", headers={})
        check("禁用项在 all=1 时可见", status == 200 and data["data"]["count"] == 2, data)

        status, data = request("DELETE", "/api/memories/" + created["id"])
        check("DELETE 删除记忆", status == 200 and data["data"]["deleted"]["id"] == created["id"], data)

        status, data = request("GET", "/api/memories/" + created["id"], headers={})
        check("GET 不存在的记忆返回 404", status == 404 and data["error"]["code"] == "E_MEMORY_NOT_FOUND", data)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def main():
    tmp = tempfile.mkdtemp(prefix="domate-memory-test-")
    try:
        test_store(tmp)
        test_interp(tmp)
        test_cli(tmp)
        test_web(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("\n通过 %d 项，失败 %d 项" % (len(PASSED), len(FAILED)))
    if FAILED:
        print("失败项：" + ", ".join(FAILED))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
