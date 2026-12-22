# -*- coding: utf-8 -*-
"""网站记忆的存储、校验与召回。

数据默认存到 ~/.domate/memories.json（可用 config.json 的 memory.file 覆盖，
测试可用环境变量 DOMATE_MEMORY_FILE 临时覆盖），不写进仓库。

每条记忆按站点（域名）归属，分两类（schema version 2）：
  - fn    函数记忆：站点上的一个可调用函数，有 name / params / returns / ops
  - note  站点知识：纯文字说明（页面结构、选择器规律、坑），没有函数体

函数记忆记录结构：
  {id, site, type:"fn", name, title, doc, tags,
   params: [{name, type, required, default?, desc}],
   returns: {字段: 类型},
   ops: [ {op: "...", ...}, ... ],
   enabled, created_at, updated_at, last_used_at, use_count}

文件结构：
  {"version": 2, "updated_at": 1760000000.0, "memories": [...]}

旧版（version 1，shortcut 文本步骤）数据不做迁移：首次读取旧文件时先备份为
memories.json.v1.bak.json，然后按空库处理，下次保存即覆盖为 v2。
"""

import copy
import json
import os
import re
import shutil
import time
import uuid
from urllib.parse import urlparse

from .errors import DomateError
from .interp import NAME_RE, coerce, validate_ops

DEFAULT_FILE = "~/.domate/memories.json"
ENV_FILE = "DOMATE_MEMORY_FILE"
SCHEMA_VERSION = 2
TYPES = ("fn", "note")
PARAM_TYPES = ("string", "int", "number", "bool", "list", "object", "any")
RETURN_TYPES = ("string", "int", "number", "bool", "list", "object", "any")


# -------------------------------------------------------------------- 站点
def memory_path(config=None):
    """记忆文件绝对路径：环境变量 > config.memory.file > 默认值。"""
    raw = os.environ.get(ENV_FILE)
    if not raw and config is not None:
        raw = config.get("memory.file", DEFAULT_FILE)
    raw = str(raw or DEFAULT_FILE).strip()
    path = os.path.expanduser(raw)
    if not os.path.isabs(path):
        if config is not None:
            path = config.abs_path(path)
        else:
            path = os.path.abspath(path)
    return path


_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9._-]*[a-z0-9])?$")


def normalize_site(value):
    """把网址 / 域名归一化成站点键：小写 host，去掉 www. 和默认端口。"""
    text = str(value or "").strip()
    if not text:
        raise DomateError("E_MEMORY", message="网站不能为空（示例：example.com 或 https://example.com/page）")
    probe = text if "://" in text else "//" + text
    try:
        parsed = urlparse(probe)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        host, port = "", None
    if not host or "." not in host and host != "localhost":
        raise DomateError(
            "E_MEMORY",
            message="网站格式不正确：%s（示例：example.com 或 https://example.com/page）" % text,
        )
    if not _HOST_RE.match(host):
        raise DomateError("E_MEMORY", message="网站域名包含不支持的字符：%s" % text)
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    if port and port not in (80, 443) and host in ("localhost", "127.0.0.1"):
        host = "%s:%d" % (host, port)
    return host


def site_of_url(url):
    """从 URL 取站点键；取不到返回空字符串（不抛错）。"""
    try:
        return normalize_site(url)
    except DomateError:
        return ""


def _looks_like_site(query):
    text = str(query or "").strip()
    if not text or " " in text:
        return False
    if "://" in text:
        return True
    return bool(re.match(r"^(www\.)?[a-z0-9-]+(\.[a-z0-9-]+)+([:/].*)?$", text.lower())) or \
        text.lower().startswith("localhost")


def _site_relation(memory_site, query_site):
    """站点匹配分：完全相同 120，父子域 90，否则 0。"""
    if not memory_site or not query_site:
        return 0
    if memory_site == query_site:
        return 120
    if query_site.endswith("." + memory_site) or memory_site.endswith("." + query_site):
        return 90
    return 0


def counts_for_url(counts, url):
    """从 {site: count} 中挑出与某个标签页 URL 相关的站点计数。"""
    site = site_of_url(url)
    if not site:
        return {}
    return {key: n for key, n in (counts or {}).items() if _site_relation(key, site) > 0}


# -------------------------------------------------------------------- 字段清洗
def _jsonish(value, label):
    """允许 API/CLI 传 JSON 字符串，统一解析成 Python 对象。"""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError as exc:
            raise DomateError("E_MEMORY", message="%s 不是合法 JSON：%s" % (label, exc))
    return value


def normalize_tags(value):
    if value is None:
        return []
    if isinstance(value, str):
        raw = re.split(r"[,，]", value)
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        raw = [value]
    out = []
    seen = set()
    for item in raw:
        tag = str(item or "").strip()
        if tag and tag.lower() not in seen:
            seen.add(tag.lower())
            out.append(tag)
    return out


def normalize_params(value):
    """参数列表：list[{name,type,required,default,desc}] 或 JSON 字符串。"""
    if value is None:
        return []
    value = _jsonish(value, "params")
    if not value:
        return []
    if not isinstance(value, (list, tuple)):
        raise DomateError("E_MEMORY", message="params 必须是数组：[{name, type, required, default, desc}]")
    out = []
    seen = set()
    for raw in value:
        if isinstance(raw, str):
            raw = {"name": raw}
        if not isinstance(raw, dict):
            raise DomateError("E_MEMORY", message="params 的元素必须是对象或字符串")
        name = str(raw.get("name") or "").strip()
        if not NAME_RE.match(name):
            raise DomateError("E_MEMORY", message="参数名不合法：%r（需为字母/数字/下划线，且不以数字开头）" % name)
        if name in seen:
            raise DomateError("E_MEMORY", message="参数名重复：%s" % name)
        seen.add(name)
        ptype = str(raw.get("type") or "string").strip().lower()
        if ptype not in PARAM_TYPES:
            raise DomateError("E_MEMORY", message="参数 %s 的类型不支持：%s（可用：%s）"
                              % (name, ptype, ", ".join(PARAM_TYPES)))
        has_default = "default" in raw and raw.get("default") is not None
        item = {
            "name": name,
            "type": ptype,
            "required": bool(raw.get("required", not has_default)),
            "desc": str(raw.get("desc") or "").strip(),
        }
        if has_default:
            try:
                item["default"] = coerce(raw["default"], ptype, "参数 %s 的默认值" % name)
            except DomateError as exc:
                raise DomateError("E_MEMORY", message=exc.message())
            item["required"] = False
        out.append(item)
    return out


def normalize_returns(value):
    """返回值声明：{字段: 类型} 或 JSON 字符串。"""
    if value is None:
        return {}
    value = _jsonish(value, "returns")
    if not value:
        return {}
    if not isinstance(value, dict):
        raise DomateError("E_MEMORY", message="returns 必须是对象：{字段: 类型}（类型如 string/int/bool/list/object/any）")
    out = {}
    for field, ftype in value.items():
        fname = str(field or "").strip()
        if not NAME_RE.match(fname):
            raise DomateError("E_MEMORY", message="returns 字段名不合法：%r" % fname)
        t = str(ftype or "any").strip().lower()
        if t not in RETURN_TYPES:
            raise DomateError("E_MEMORY", message="returns 字段 %s 的类型不支持：%s（可用：%s）"
                              % (fname, t, ", ".join(RETURN_TYPES)))
        out[fname] = t
    return out


def normalize_ops(value):
    """函数体 ops：操作对象数组或 JSON 字符串。"""
    if value is None or value == [] or value == "":
        return []
    value = _jsonish(value, "ops")
    if not isinstance(value, list):
        raise DomateError("E_MEMORY", message="ops 必须是操作数组：[{op: ..., ...}]")
    if not value:
        return []
    return copy.deepcopy(value)


def _check_title(value, fallback=""):
    title = str(value if value is not None else fallback).strip()
    if not title:
        raise DomateError("E_MEMORY", message="标题不能为空")
    if len(title) > 160:
        raise DomateError("E_MEMORY", message="标题过长（最多 160 字）")
    return title


def _clean_type(value):
    kind = str(value or "").strip().lower()
    if kind == "function":
        kind = "fn"
    if kind == "shortcut":
        kind = "fn"
    if kind not in TYPES:
        raise DomateError("E_MEMORY", message="记忆类型只能是 fn（函数）或 note（站点知识）")
    return kind


def _clean_name(value):
    name = str(value or "").strip()
    if not name:
        return ""
    if len(name) > 64 or not NAME_RE.match(name):
        raise DomateError("E_MEMORY", message="函数名不合法：%r（需为字母/数字/下划线，且不以数字开头）" % name)
    return name


def format_param_spec(param):
    text = param["name"]
    if not param.get("required", True):
        text += "?"
    text += ": " + (param.get("type") or "string")
    if "default" in param:
        text += " = " + json.dumps(param["default"], ensure_ascii=False)
    return text


def format_signature(item):
    """函数签名文本：search(kw: string, page?: int = 1) → {count: int}"""
    if not isinstance(item, dict) or item.get("type") != "fn":
        return ""
    params = item.get("params") or []
    sig = "%s(%s)" % (item.get("name") or "fn", ", ".join(format_param_spec(p) for p in params))
    returns = item.get("returns") or {}
    if returns:
        sig += " → {" + ", ".join("%s: %s" % (k, v) for k, v in returns.items()) + "}"
    return sig


def _new_id(existing):
    for _ in range(100):
        mid = uuid.uuid4().hex[:8]
        if mid not in existing:
            return mid
    raise DomateError("E_MEMORY", message="无法生成唯一记忆 ID")


def _compose_fields(kind, name, title, doc, tags, params, returns, ops):
    """校验并规范化一条记忆的业务字段。"""
    kind = _clean_type(kind)
    norm_tags = normalize_tags(tags)
    if kind == "fn":
        name = _clean_name(name)
        if not name:
            raise DomateError("E_MEMORY", message="函数记忆需要 name（--name，合法标识符，如 open_course）")
        params_n = normalize_params(params)
        returns_n = normalize_returns(returns)
        ops_n = normalize_ops(ops)
        if not ops_n:
            raise DomateError("E_MEMORY", message="函数记忆需要 ops（--ops 或 --fn @file.json，至少一条操作）")
        validate_ops(ops_n, [p["name"] for p in params_n])
        return {
            "name": name,
            "title": _check_title(title, name),
            "doc": str(doc or ""),
            "tags": norm_tags,
            "params": params_n,
            "returns": returns_n,
            "ops": ops_n,
        }
    # note
    if name:
        raise DomateError("E_MEMORY", message="note 类型不能设置 name / params / returns / ops，需要可执行流程请用 fn")
    if ops:
        raise DomateError("E_MEMORY", message="note 类型不能包含 ops，需要可执行流程请用 --type fn")
    if params is not None and normalize_params(params):
        raise DomateError("E_MEMORY", message="note 类型不能设置 params")
    if returns is not None and normalize_returns(returns):
        raise DomateError("E_MEMORY", message="note 类型不能设置 returns")
    body = str(doc or "")
    if not body.strip() and not norm_tags:
        raise DomateError("E_MEMORY", message="note 记忆至少需要 --doc（正文）或 --tags")
    return {
        "name": "",
        "title": _check_title(title),
        "doc": body,
        "tags": norm_tags,
        "params": [],
        "returns": {},
        "ops": [],
    }


def _normalize_record(raw, existing_ids):
    if not isinstance(raw, dict):
        raise DomateError("E_MEMORY", message="记忆文件格式错误：列表元素必须是对象")
    now = time.time()
    mid = str(raw.get("id") or "").strip() or _new_id(existing_ids)
    kind = _clean_type(raw.get("type") or ("fn" if raw.get("ops") else "note"))
    fields = _compose_fields(
        kind, raw.get("name"), raw.get("title"), raw.get("doc"), raw.get("tags"),
        raw.get("params"), raw.get("returns"), raw.get("ops"),
    )
    existing_ids.add(mid)
    try:
        created = float(raw.get("created_at") or now)
        updated = float(raw.get("updated_at") or created)
        last_used = float(raw.get("last_used_at") or 0) or None
        uses = int(raw.get("use_count") or 0)
    except (TypeError, ValueError):
        created, updated, last_used, uses = now, now, None, 0
    record = {
        "id": mid,
        "site": normalize_site(raw.get("site")),
        "type": kind,
        "enabled": raw.get("enabled", True) is not False,
        "created_at": created,
        "updated_at": updated,
        "last_used_at": last_used,
        "use_count": uses,
    }
    record.update(fields)
    return record


def _public(record):
    """对外返回的记忆副本：附加签名文本，不写回文件。"""
    item = copy.deepcopy(record)
    item["signature"] = format_signature(item)
    return item


def fmt_time(ts):
    if not ts:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (ValueError, OSError):
        return "-"


def _describe_ref(item):
    if item.get("type") == "fn" and item.get("name"):
        return "%s/%s（%s）" % (item.get("site") or "-", item["name"], item.get("id"))
    return "%s（%s）" % (item.get("title") or "-", item.get("id"))


# -------------------------------------------------------------------- Store
class MemoryStore(object):
    """记忆文件读写。每次 save 采用「临时文件 + 原子替换」，避免写一半损坏。"""

    def __init__(self, path=None):
        self.path = os.path.abspath(os.path.expanduser(path or memory_path()))
        self.data = self._empty()
        self.load()

    @staticmethod
    def _empty():
        return {"version": SCHEMA_VERSION, "updated_at": 0.0, "memories": []}

    # ------------------------------------------------------------------ 读写
    def load(self):
        if not os.path.isfile(self.path):
            self.data = self._empty()
            return self
        try:
            with open(self.path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
        except (IOError, OSError) as exc:
            raise DomateError("E_MEMORY", message="读取记忆文件失败：%s (%s)" % (self.path, exc))
        except ValueError as exc:
            raise DomateError("E_MEMORY", message="记忆文件不是合法 JSON：%s (%s)" % (self.path, exc))
        version = 0
        if isinstance(raw, dict):
            try:
                version = int(raw.get("version") or 0)
            except (TypeError, ValueError):
                version = 0
        if version != SCHEMA_VERSION:
            # 旧版（v1 shortcut / 无版本）不做迁移：备份后按空库处理
            self._backup_legacy(version)
            self.data = self._empty()
            return self
        ids = set()
        memories = []
        for item in raw.get("memories") or []:
            try:
                record = _normalize_record(item, ids)
            except DomateError:
                continue
            memories.append(record)
        self.data = {
            "version": SCHEMA_VERSION,
            "updated_at": float(raw.get("updated_at") or 0.0),
            "memories": memories,
        }
        return self

    def _backup_legacy(self, version):
        """旧版记忆文件备份到旁路文件（只备份一次），不删除原文件。"""
        suffix = ".v%d.bak.json" % version if version else ".bak.json"
        backup = self.path + suffix
        if os.path.exists(backup):
            return backup
        try:
            shutil.copy2(self.path, backup)
        except (IOError, OSError):
            return None
        return backup

    def save(self):
        self.data["updated_at"] = time.time()
        self.data["version"] = SCHEMA_VERSION
        folder = os.path.dirname(self.path) or "."
        try:
            os.makedirs(folder, exist_ok=True)
            tmp = "%s.%d.tmp" % (self.path, os.getpid())
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(self.data, fp, ensure_ascii=False, indent=2)
                fp.write("\n")
            os.replace(tmp, self.path)
        except (IOError, OSError) as exc:
            raise DomateError("E_MEMORY", message="保存记忆文件失败：%s (%s)" % (self.path, exc))
        return self

    def reload(self):
        return self.load()

    # ------------------------------------------------------------------ 查询
    @property
    def memories(self):
        return self.data["memories"]

    def all(self, include_disabled=False):
        items = list(self.memories)
        if not include_disabled:
            items = [m for m in items if m.get("enabled", True)]
        items.sort(key=lambda m: (m.get("site") or "", m.get("name") or "", m.get("title") or ""))
        return [_public(m) for m in items]

    def _candidates(self, ref):
        text = str(ref or "").strip()
        if not text:
            return []
        # site/name 形式
        if "/" in text:
            site_part, _, name_part = text.partition("/")
            try:
                site_key = normalize_site(site_part)
            except DomateError:
                site_key = ""
            if site_key and name_part:
                low_name = name_part.strip().lower()
                matches = [m for m in self.memories
                           if m.get("site") == site_key and m.get("type") == "fn"
                           and (m.get("name") or "").lower() == low_name]
                if matches:
                    return matches
        for item in self.memories:
            if item["id"] == text:
                return [item]
        low = text.lower()
        matches = [m for m in self.memories if m["id"].lower().startswith(low)]
        if matches:
            return matches
        matches = [m for m in self.memories
                   if m.get("type") == "fn" and (m.get("name") or "").lower() == low]
        if matches:
            return matches
        matches = [m for m in self.memories if (m.get("title") or "").lower() == low]
        if matches:
            return matches
        return [m for m in self.memories if low in (m.get("title") or "").lower()]

    def resolve(self, ref):
        text = str(ref or "").strip()
        if not text:
            raise DomateError("E_MEMORY_NOT_FOUND", message="找不到记忆：%s" % ref, hint="memories")
        matches = self._candidates(text)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            enabled = [m for m in matches if m.get("enabled", True)]
            if len(enabled) == 1:
                return enabled[0]
            chosen = enabled or matches
            raise DomateError(
                "E_MEMORY",
                message="%s 匹配到多条记忆：%s" % (text, "; ".join(_describe_ref(m) for m in chosen[:6])),
                hint="用 ID、完整 site/name 或标题精确指定，先 mem list 查看",
            )
        raise DomateError(
            "E_MEMORY_NOT_FOUND",
            message="找不到记忆：%s" % text,
            hint="memories",
        )

    def get(self, ref):
        return _public(self.resolve(ref))

    def resolve_fn(self, ref, site=None):
        """按引用解析一条函数记忆；site 给了时优先在同站点按 name 查。"""
        text = str(ref or "").strip()
        if not text:
            raise DomateError("E_MEMORY_NOT_FOUND", message="找不到函数：%s" % ref, hint="memories")
        if "/" not in text and site:
            low = text.lower()
            same = [m for m in self.memories
                    if m.get("type") == "fn" and m.get("site") == site
                    and (m.get("name") or "").lower() == low]
            if len(same) == 1:
                return _public(same[0])
            enabled = [m for m in same if m.get("enabled", True)]
            if len(enabled) == 1:
                return _public(enabled[0])
        item = self.resolve(text)
        if item.get("type") != "fn":
            raise DomateError(
                "E_MEMORY",
                message="%s 不是函数记忆（type=%s），用 mem show %s 查看说明"
                        % (item["id"], item.get("type"), item["id"]),
            )
        return _public(item)

    def list(self, site=None, kind=None, tag=None, query=None, include_disabled=False):
        items = self.all(include_disabled=include_disabled)
        site_key = normalize_site(site) if site else None
        if site_key:
            items = [m for m in items if _site_relation(m.get("site") or "", site_key) > 0]
        if kind:
            kind = _clean_type(kind)
            items = [m for m in items if m.get("type") == kind]
        if tag:
            needle = str(tag).strip().lower()
            items = [m for m in items if any(t.lower() == needle for t in m.get("tags") or [])]
        if query:
            tokens = str(query).lower().split()
            items = [m for m in items if _tokens_match(m, tokens)]
        return items

    def counts_by_site(self):
        """启用中的记忆按站点计数，用于 tab list / page info 提示。"""
        counts = {}
        for item in self.memories:
            if not item.get("enabled", True):
                continue
            site = item.get("site") or ""
            if site:
                counts[site] = counts.get(site, 0) + 1
        return counts

    def count_for_url(self, url_or_site):
        """某个 URL / 站点命中的启用记忆数（含子域关系）。"""
        text = str(url_or_site or "").strip()
        if not text:
            return 0
        site = site_of_url(text if ("://" in text or _looks_like_site(text)) else text)
        if not site:
            return 0
        return sum(1 for m in self.memories
                   if m.get("enabled", True) and _site_relation(m.get("site") or "", site) > 0)

    def stats(self):
        items = self.memories
        return {
            "total": len(items),
            "enabled": sum(1 for m in items if m.get("enabled", True)),
            "disabled": sum(1 for m in items if not m.get("enabled", True)),
            "sites": len({m.get("site") for m in items if m.get("site")}),
            "functions": sum(1 for m in items if m.get("type") == "fn"),
            "notes": sum(1 for m in items if m.get("type") == "note"),
            "uses": sum(int(m.get("use_count") or 0) for m in items),
        }

    # ------------------------------------------------------------------ 召回
    def recall(self, query, limit=10, touch=True):
        """按站点 / 关键词召回启用中的记忆，返回 [(record, score)]。"""
        text = str(query or "").strip()
        if not text:
            return []
        query_site = ""
        if _looks_like_site(text):
            try:
                query_site = normalize_site(text)
            except DomateError:
                query_site = ""
        tokens = [] if query_site else [t for t in text.lower().split() if t]
        low = text.lower()

        scored = []
        for item in self.memories:
            if not item.get("enabled", True):
                continue
            score = 0
            if item["id"].lower().startswith(low):
                score += 300
            rel = _site_relation(item.get("site") or "", query_site) if query_site else 0
            if rel:
                score += rel
                # URL 里的路径片段也参与加分（如 /checkout）
                try:
                    path = urlparse(text if "://" in text else "//" + text).path.lower()
                except ValueError:
                    path = ""
                parts = [p for p in re.split(r"[^a-z0-9\u4e00-\u9fff]+", path) if len(p) > 1]
                blob = (item.get("name", "") + " " + item.get("title", "") + " " +
                        item.get("doc", "") + " " + " ".join(item.get("tags") or [])).lower()
                for part in parts:
                    if part not in ("www", "index", "html") and part in blob:
                        score += 8
            elif tokens and (_tokens_match(item, tokens) or _name_matches(item, tokens)):
                name = (item.get("name") or "").lower()
                title = item.get("title", "").lower()
                tags = [str(t).lower() for t in item.get("tags") or []]
                doc = item.get("doc", "").lower()
                site = (item.get("site") or "").lower()
                for token in tokens:
                    if name and token == name:
                        score += 150
                    elif name and token in name:
                        score += 60
                    if token in title:
                        score += 50
                    elif any(token in t or t in token for t in tags if t):
                        score += 35
                    elif token in doc:
                        score += 20
                    elif token in site:
                        score += 10
            if score <= 0:
                continue
            scored.append([score, item])

        scored.sort(key=lambda pair: (
            -pair[0],
            -(pair[1].get("last_used_at") or 0),
            -(pair[1].get("updated_at") or 0),
            pair[1].get("title") or "",
        ))
        if limit and limit > 0:
            scored = scored[:limit]
        if touch and scored:
            now = time.time()
            for _, item in scored:
                item["last_used_at"] = now
                item["use_count"] = int(item.get("use_count") or 0) + 1
            self.save()
        return [(_public(item), score) for score, item in scored]

    def touch(self, ref):
        item = self.resolve(ref)
        item["last_used_at"] = time.time()
        item["use_count"] = int(item.get("use_count") or 0) + 1
        self.save()
        return _public(item)

    # ------------------------------------------------------------------ 增删改
    def _find_duplicate(self, site, title, name=None, exclude_id=None):
        title_key = (site or "").lower(), (title or "").strip().lower()
        name_key = (site or "").lower(), (name or "").strip().lower()
        for item in self.memories:
            if exclude_id and item["id"] == exclude_id:
                continue
            if ((item.get("site") or "").lower(), (item.get("title") or "").strip().lower()) == title_key:
                return item
            if name and item.get("type") == "fn" and \
                    ((item.get("site") or "").lower(), (item.get("name") or "").strip().lower()) == name_key:
                return item
        return None

    def add(self, site, title=None, kind=None, name=None, doc="", tags=None,
            params=None, returns=None, ops=None, enabled=True, touch=True):
        site = normalize_site(site)
        if kind is None:
            kind = "fn" if (ops is not None or name) else "note"
        kind = _clean_type(kind)
        fields = _compose_fields(kind, name, title, doc, tags, params, returns, ops)
        dup = self._find_duplicate(site, fields["title"], fields["name"])
        if dup:
            raise DomateError(
                "E_MEMORY_EXISTS",
                message="该网站已有同名记忆：%s（%s）" % (fields["title"], dup["id"]),
                hint="改已有记忆用 domate mem update %s ..." % dup["id"],
            )
        now = time.time()
        existing = {m["id"] for m in self.memories}
        record = {
            "id": _new_id(existing),
            "site": site,
            "type": kind,
            "enabled": bool(enabled),
            "created_at": now,
            "updated_at": now,
            "last_used_at": None,
            "use_count": 0,
        }
        record.update(fields)
        self.memories.append(record)
        if touch:
            self.save()
        return _public(record)

    def update(self, ref, touch=True, **changes):
        item = self.resolve(ref)
        aliases = {"content": "doc", "kind": "type"}
        normalized = {}
        for key, value in changes.items():
            normalized[aliases.get(key, key)] = value
        allowed = {"site", "name", "title", "type", "doc", "tags", "params", "returns", "ops", "enabled"}
        unknown = [k for k in normalized if k not in allowed]
        if unknown:
            raise DomateError("E_MEMORY", message="不支持修改的字段：%s" % ", ".join(unknown))
        if not normalized:
            raise DomateError("E_USAGE", message="没有指定要修改的内容", hint="mem")
        site = normalize_site(normalized["site"]) if "site" in normalized else item["site"]
        kind = _clean_type(normalized["type"]) if "type" in normalized else item["type"]
        if "ops" in normalized and "type" not in normalized and normalized["ops"]:
            kind = "fn"
        title = normalized["title"] if "title" in normalized else item["title"]
        if kind == "note":
            name = ""
            params = []
            returns = {}
            ops = []
            if "ops" in normalized and normalize_ops(normalized["ops"]):
                raise DomateError("E_MEMORY", message="note 类型不能包含 ops，需要可执行流程请用 --type fn")
        else:
            name = normalized["name"] if "name" in normalized else item.get("name")
            params = normalized["params"] if "params" in normalized else item.get("params")
            returns = normalized["returns"] if "returns" in normalized else item.get("returns")
            ops = normalized["ops"] if "ops" in normalized else item.get("ops")
            if not ops:
                raise DomateError("E_MEMORY", message="函数记忆需要 ops（至少一条操作）")
        doc = normalized["doc"] if "doc" in normalized else item.get("doc")
        tags = normalized["tags"] if "tags" in normalized else item.get("tags")
        fields = _compose_fields(kind, name, title, doc, tags, params, returns, ops)
        dup = self._find_duplicate(site, fields["title"], fields["name"], exclude_id=item["id"])
        if dup:
            raise DomateError(
                "E_MEMORY_EXISTS",
                message="该网站已有同名记忆：%s（%s）" % (fields["title"], dup["id"]),
                hint="改已有记忆用 domate mem update %s ..." % dup["id"],
            )
        item["site"] = site
        item["type"] = kind
        item.update(fields)
        if "enabled" in normalized:
            item["enabled"] = bool(normalized["enabled"])
        item["updated_at"] = time.time()
        if touch:
            self.save()
        return _public(item)

    def delete(self, ref, touch=True):
        item = self.resolve(ref)
        self.memories.remove(item)
        if touch:
            self.save()
        return _public(item)

    # ------------------------------------------------------------------ 导入导出
    def export_data(self):
        return {
            "version": SCHEMA_VERSION,
            "exported_at": time.time(),
            "memories": self.all(include_disabled=True),
        }

    def import_data(self, payload, replace=False):
        if isinstance(payload, dict):
            items = payload.get("memories")
        else:
            items = payload
        if not isinstance(items, list):
            raise DomateError("E_MEMORY", message="导入内容格式错误：需要记忆列表或 {memories:[...]}")
        imported = 0
        skipped = 0
        ids = {m["id"] for m in self.memories}
        if replace:
            self.memories[:] = []
            ids = set()
        for raw in items:
            if not isinstance(raw, dict):
                skipped += 1
                continue
            try:
                raw_copy = dict(raw)
                if not str(raw_copy.get("id") or "").strip() or raw_copy.get("id") in ids:
                    raw_copy["id"] = ""
                record = _normalize_record(raw_copy, ids)
            except DomateError:
                skipped += 1
                continue
            if self._find_duplicate(record["site"], record["title"], record.get("name")):
                skipped += 1
                continue
            self.memories.append(record)
            imported += 1
        self.save()
        return {"imported": imported, "skipped": skipped}


def _name_matches(item, tokens):
    name = (item.get("name") or "").lower()
    if not name:
        return False
    return all(token in name for token in tokens)


def _tokens_match(item, tokens):
    ops_text = json.dumps(item.get("ops") or [], ensure_ascii=False)
    blob = " ".join([
        item.get("id") or "",
        item.get("site") or "",
        item.get("name") or "",
        item.get("title") or "",
        item.get("doc") or "",
        " ".join(item.get("tags") or []),
        ops_text,
    ]).lower()
    return all(token in blob for token in tokens)
