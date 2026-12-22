# -*- coding: utf-8 -*-
"""记忆系统测试：存储/召回/CLI/可视化 API，全程用临时文件，不依赖真实浏览器。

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
from lib.memory import MemoryStore, normalize_site  # noqa: E402
from lib.commands.mem_cmd import _argv_text, _expand_args  # noqa: E402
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
                     content="表格在 #orders", tags="订单, 选择器, 订单")
    check("创建 note 记忆", note["type"] == "note" and note["site"] == "example.com" and
          note["tags"] == ["订单", "选择器"], note)

    try:
        store.add("example.com", "订单页结构", kind="note", content="重复")
        check("同站点同名拒绝", False)
    except DomateError as exc:
        check("同站点同名拒绝", exc.code == "E_MEMORY_EXISTS")

    shortcut = store.add("example.com", "搜索流程", kind="shortcut", tags=["搜索"],
                         steps=["type css=#q {{kw}}", "key Enter"])
    check("创建 shortcut 记忆", shortcut["type"] == "shortcut" and len(shortcut["steps"]) == 2, shortcut)
    check("快捷操作自动提取参数名", shortcut.get("params") == ["kw"], shortcut)
    check("note 记忆没有参数", note.get("params") == [], note)

    try:
        store.add("example.com", "空快捷操作", kind="shortcut")
        check("快捷操作必须有步骤", False)
    except DomateError:
        check("快捷操作必须有步骤", True)

    # 重新加载确认落盘
    reloaded = MemoryStore(path)
    check("记忆落盘可重新加载", len(reloaded.memories) == 2, reloaded.memories)

    # 召回：域名精确匹配 + 子域匹配
    hits = reloaded.recall("https://login.example.com/pay", limit=10, touch=True)
    check("域名召回返回同站记忆", len(hits) == 2, [h[0]["title"] for h in hits])
    check("recall 累计使用次数", all(h[0]["use_count"] == 1 for h in hits), hits)

    hits = reloaded.recall("orders", limit=10, touch=False)
    check("关键词召回命中标题", len(hits) == 1 and hits[0][0]["id"] == note["id"], hits)
    check("recall 不命中无关关键词", reloaded.recall("完全无关词", touch=False) == [])

    # 关键词匹配中文
    hits = reloaded.recall("搜索", limit=10, touch=False)
    check("中文关键词召回", len(hits) == 1 and hits[0][0]["id"] == shortcut["id"], hits)

    # 更新：自动升级类型、禁用
    updated = reloaded.update(shortcut["id"], steps=["click text=搜索"], tags=["搜索", "新版"])
    check("更新步骤与标签", updated["steps"] == ["click text=搜索"] and "新版" in updated["tags"], updated)
    disabled = reloaded.update(note["id"], enabled=False)
    check("禁用记忆", disabled["enabled"] is False)
    check("禁用后 recall 不返回", all(h[0]["id"] != note["id"] for h in reloaded.recall("example.com", touch=False)))
    check("列表默认隐藏禁用", len(reloaded.list()) == 1)
    check("列表 --all 包含禁用", len(reloaded.list(include_disabled=True)) == 2)
    check("按类型筛选", len(reloaded.list(kind="shortcut")) == 1)

    counts = reloaded.counts_by_site()
    check("按站点计数只算启用项", counts.get("example.com") == 1, counts)
    check("URL 相关计数支持子域", reloaded.count_for_url("https://m.example.com/x") == 1)

    # 导出 / 导入
    exported = reloaded.export_data()
    other = MemoryStore(os.path.join(tmp, "other.json"))
    result = other.import_data(exported)
    check("导入新增全部", result["imported"] == 2, result)
    result = other.import_data(exported)
    check("重复导入被跳过", result["imported"] == 0 and result["skipped"] == 2, result)

    # 删除与查找
    deleted = reloaded.delete(shortcut["id"])
    check("删除记忆", deleted["id"] == shortcut["id"] and len(reloaded.memories) == 1)
    try:
        reloaded.delete("no-such-id")
        check("删除不存在的记忆报错", False)
    except DomateError as exc:
        check("删除不存在的记忆报错", exc.code == "E_MEMORY_NOT_FOUND")


def test_cli(tmp):
    path = os.path.join(tmp, "cli.json")

    code, out, err = cli(path, "mem", "path")
    check("mem path 可运行", code == 0 and "记忆存储" in out, err or out)

    code, out, _ = cli(path, "mem", "list")
    check("空记忆列表给出提示", code == 0 and "还没有任何记忆" in out, out)

    code, payload, _ = cli_json(path, "mem", "recall", "no-such-site-12345.invalid")
    check("CLI recall 无结果时 JSON 提示补记忆", code == 0 and payload["data"]["count"] == 0 and
          "mem add" in payload["data"].get("tip", ""), payload)

    code, out, _ = cli(path, "mem", "recall", "no-such-site-12345.invalid")
    check("CLI recall 文本模式提示补记忆", code == 0 and "mem add" in out, out)

    code, payload, err = cli_json(path, "mem", "add", "--site", "https://www.example.com",
                                  "--title", "订单页结构", "--content", "表格在 #orders",
                                  "--tags", "订单,选择器")
    note_id = ((payload or {}).get("data") or {}).get("memory", {}).get("id")
    check("CLI 创建 note", code == 0 and bool(note_id), err or payload)

    code, payload, err = cli_json(path, "mem", "add", "--site", "example.com", "--title", "搜索流程",
                                  "--steps", '["type css=#q {{kw}}", "version"]')
    shortcut = ((payload or {}).get("data") or {}).get("memory", {})
    shortcut_id = shortcut.get("id")
    check("CLI 创建 shortcut 并自动判定类型", code == 0 and shortcut.get("type") == "shortcut", err or payload)
    check("CLI shortcut 返回参数名", shortcut.get("params") == ["kw"], shortcut)

    argv = _expand_args("type css=#q {{kw}}", {"kw": "手机 保护壳"})
    check("变量值含空格仍是单个参数", argv == ["type", "css=#q", "手机 保护壳"] and
          _argv_text(argv) == "type css=#q '手机 保护壳'", argv)

    code, payload, _ = cli_json(path, "mem", "recall", "https://example.com/order")
    items = ((payload or {}).get("data") or {}).get("items", [])
    check("CLI recall 返回站点记忆", code == 0 and len(items) == 2 and payload["data"]["site"] == "example.com", payload)

    code, payload, _ = cli_json(path, "mem", "show", note_id)
    check("CLI show 返回详情", code == 0 and payload["data"]["memory"]["content"] == "表格在 #orders", payload)

    code, payload, _ = cli_json(path, "mem", "show", shortcut_id)
    check("CLI show 列出快捷操作参数", code == 0 and payload["data"]["memory"]["params"] == ["kw"], payload)

    code, payload, _ = cli_json(path, "mem", "show", "订单页结构")
    check("CLI show 支持标题定位", code == 0 and payload["data"]["memory"]["id"] == note_id, payload)

    code, payload, _ = cli_json(path, "mem", "update", note_id, "--content", "新说明")
    check("CLI update 修改内容", code == 0 and payload["data"]["memory"]["content"] == "新说明", payload)

    code, payload, _ = cli_json(path, "mem", "run", shortcut_id, "--dry-run", "--var", "kw=手机")
    steps = ((payload or {}).get("data") or {}).get("steps", [])
    check("CLI run --dry-run 展开变量", code == 0 and steps and steps[0]["cmd"] == "type css=#q 手机", payload)

    code, payload, _ = cli_json(path, "mem", "run", shortcut_id, "--dry-run", "--var", "kw=手机 保护壳")
    steps = ((payload or {}).get("data") or {}).get("steps", [])
    check("CLI dry-run 含空格参数保持完整", code == 0 and steps and "手机 保护壳" in steps[0]["cmd"], payload)

    code, payload, _ = cli_json(path, "mem", "run", shortcut_id)
    run_data = (payload or {}).get("data") or {}
    check("CLI run 缺少变量时报错", code == 1 and run_data.get("ok") is False and
          run_data.get("steps", [{}])[0].get("error", {}).get("code") == "E_USAGE", payload)

    # 换成能本地成功的步骤验证完整成功路径
    cli_json(path, "mem", "update", shortcut_id, "--steps", '["version"]')
    code, payload, _ = cli_json(path, "mem", "run", shortcut_id)
    run_data = (payload or {}).get("data") or {}
    check("CLI run 成功路径", code == 0 and run_data.get("ok") is True and
          run_data.get("steps", [{}])[0].get("data", {}).get("name") == "DOMate", payload)

    code, payload, _ = cli_json(path, "mem", "update", shortcut_id, "--disable")
    check("CLI 禁用记忆", code == 0 and payload["data"]["memory"]["enabled"] is False, payload)

    code, payload, _ = cli_json(path, "mem", "list", "--type", "shortcut", "--all")
    check("CLI list 筛选类型与禁用", code == 0 and payload["data"]["count"] == 1, payload)

    export_path = os.path.join(tmp, "export.json")
    code, out, err = cli(path, "mem", "export", export_path)
    check("CLI export 写文件", code == 0 and os.path.isfile(export_path) and "2" in out, err or out)

    other_path = os.path.join(tmp, "cli-import.json")
    code, payload, _ = cli_json(other_path, "mem", "import", export_path)
    check("CLI import 导入", code == 0 and payload["data"]["imported"] == 2, payload)

    code, payload, _ = cli_json(path, "mem", "delete", shortcut_id)
    check("CLI delete 删除", code == 0 and payload["data"]["deleted"]["id"] == shortcut_id, payload)

    code, payload, _ = cli_json(path, "mem", "show", shortcut_id)
    check("CLI 删除后查找返回 E_MEMORY_NOT_FOUND", code == 1 and
          payload and payload["error"]["code"] == "E_MEMORY_NOT_FOUND", payload)


def test_web(tmp):
    path = os.path.join(tmp, "web.json")
    MemoryStore(path).add("example.com", "订单页结构", kind="note", content="表格在 #orders", tags=["订单"])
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

    try:
        with urllib.request.urlopen(base + "/", timeout=5) as resp:
            html = resp.read().decode("utf-8")
        check("网页首页可访问", "DOMate 记忆库" in html and "/static/app.js" in html)
        with urllib.request.urlopen(base + "/static/app.js", timeout=5) as resp:
            check("静态脚本可访问", resp.status == 200 and len(resp.read()) > 1000)
        with urllib.request.urlopen(base + "/static/app.css", timeout=5) as resp:
            check("静态样式可访问", resp.status == 200 and len(resp.read()) > 1000)

        status, data = request("GET", "/api/memories", headers={})
        check("GET 列表", status == 200 and data["ok"] and data["data"]["count"] == 1, data)

        status, data = request("POST", "/api/memories",
                               body={"site": "https://www.example.com", "title": "搜索流程",
                                     "type": "shortcut", "steps": ["type css=#q {{kw}}", "key Enter"],
                                     "tags": ["搜索"]}, headers={"Content-Type": "application/json"})
        check("写接口缺请求头被拒", status == 403 and not data.get("ok"), data)

        status, data = request("POST", "/api/memories",
                               body={"site": "https://www.example.com", "title": "搜索流程",
                                     "type": "shortcut", "steps": ["type css=#q {{kw}}", "key Enter"],
                                     "tags": ["搜索"]})
        created = ((data or {}).get("data") or {}).get("memory") or {}
        check("POST 创建记忆", status == 201 and created.get("site") == "example.com" and
              created.get("type") == "shortcut", data)

        status, data = request("POST", "/api/memories",
                               body={"site": "example.com", "title": "搜索流程", "type": "note",
                                     "content": "dup"})
        check("POST 重复返回 409", status == 409 and data["error"]["code"] == "E_MEMORY_EXISTS", data)

        status, data = request("GET", "/api/memories?type=shortcut&q=%E6%90%9C%E7%B4%A2", headers={})
        check("GET 支持筛选与搜索", status == 200 and data["data"]["count"] == 1, data)

        status, data = request("GET", "/api/memories?site=example.com&all=1", headers={})
        check("GET 返回站点与标签清单", status == 200 and data["data"]["sites"] == ["example.com"] and
              "搜索" in data["data"]["tags"], data)

        status, data = request("PUT", "/api/memories/" + created["id"],
                               body={"title": "搜索流程v2", "enabled": False, "steps": ["version"]})
        updated = ((data or {}).get("data") or {}).get("memory") or {}
        check("PUT 修改记忆", status == 200 and updated.get("title") == "搜索流程v2" and
              updated.get("enabled") is False and updated.get("steps") == ["version"], data)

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
