# -*- coding: utf-8 -*-
"""网站记忆的存储、校验与召回。

数据默认存到 ~/.domate/memories.json（可用 config.json 的 memory.file 覆盖，
测试可用环境变量 DOMATE_MEMORY_FILE 临时覆盖），不写进仓库。

每条记忆按站点（域名）归属，分两类：
  - note     站点知识：页面结构、选择器、注意事项等文字
  - shortcut 快捷操作：一组可回放的 DOMate 命令（每行一条，去掉 main.py）

文件结构：
{
  "version": 1,
  "updated_at": 1760000000.0,
  "memories": [{id, site, title, type, content, tags, steps, enabled,
                created_at, updated_at, last_used_at, use_count}, ...]
}
"""

import copy
import json
import os
import re
import shlex
import time
import uuid
from urllib.parse import urlparse

from .errors import DomateError

DEFAULT_FILE = "~/.domate/memories.json"
ENV_FILE = "DOMATE_MEMORY_FILE"
TYPES = ("note", "shortcut")
_VAR_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def extract_params(steps):
    """从步骤里提取 {{变量}} 名（按首次出现顺序去重），供 recall/show 提示参数。"""
    names = []
    for step in steps or []:
        for match in _VAR_RE.finditer(str(step)):
            name = match.group(1)
            if name not in names:
                names.append(name)
    return names


def _public(record):
    """对外返回的记忆副本：附加由 steps 推导的 params，不写回文件。"""
    item = copy.deepcopy(record)
    item["params"] = extract_params(item.get("steps"))
    return item


# -------------------------------------------------------------------- 路径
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


# -------------------------------------------------------------------- 站点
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
_STEP_DICT_FIELDS = ("cmd", "args")


def _quote_arg(value):
    text = str(value)
    if not text or re.search(r"\s", text):
        return shlex.quote(text)
    return text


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


def normalize_steps(value):
    """步骤统一成字符串行列表；接受 list[str]、list[{cmd,args}]、多行文本。"""
    if value is None:
        return []
    if isinstance(value, str):
        items = value.splitlines()
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise DomateError("E_MEMORY", message="steps 必须是步骤字符串列表或多行文本")
    out = []
    for item in items:
        if isinstance(item, dict):
            cmd = str(item.get("cmd") or item.get("command") or "").strip()
            if not cmd:
                continue
            args = item.get("args") or item.get("argv") or []
            if isinstance(args, str):
                args = shlex.split(args)
            line = " ".join([cmd] + [_quote_arg(a) for a in args])
        else:
            line = str(item or "").strip()
        if not line or line.startswith("#"):
            continue
        out.append(line)
    return out


def _new_id(existing):
    for _ in range(100):
        mid = uuid.uuid4().hex[:8]
        if mid not in existing:
            return mid
    raise DomateError("E_MEMORY", message="无法生成唯一记忆 ID")


def _clean_title(value):
    title = str(value or "").strip()
    if not title:
        raise DomateError("E_MEMORY", message="标题不能为空")
    if len(title) > 160:
        raise DomateError("E_MEMORY", message="标题过长（最多 160 字）")
    return title


def _clean_type(value):
    kind = str(value or "").strip().lower()
    if kind not in TYPES:
        raise DomateError("E_MEMORY", message="记忆类型只能是 note 或 shortcut")
    return kind


def _normalize_record(raw, existing_ids):
    if not isinstance(raw, dict):
        raise DomateError("E_MEMORY", message="记忆文件格式错误：列表元素必须是对象")
    mid = str(raw.get("id") or "").strip()
    if not mid:
        mid = _new_id(existing_ids)
    existing_ids.add(mid)
    now = time.time()
    try:
        kind = _clean_type(raw.get("type") or "note")
    except DomateError:
        kind = "note"
    return {
        "id": mid,
        "site": str(raw.get("site") or "").strip().lower(),
        "title": str(raw.get("title") or "").strip(),
        "type": kind,
        "content": str(raw.get("content") or ""),
        "tags": normalize_tags(raw.get("tags")),
        "steps": normalize_steps(raw.get("steps")),
        "enabled": raw.get("enabled", True) is not False,
        "created_at": float(raw.get("created_at") or now),
        "updated_at": float(raw.get("updated_at") or raw.get("created_at") or now),
        "last_used_at": float(raw.get("last_used_at") or 0) or None,
        "use_count": int(raw.get("use_count") or 0),
    }


def fmt_time(ts):
    if not ts:
        return "-"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (ValueError, OSError):
        return "-"


# -------------------------------------------------------------------- Store
class MemoryStore(object):
    """记忆文件读写。每次 save 采用「临时文件 + 原子替换」，避免写一半损坏。"""

    def __init__(self, path=None):
        self.path = os.path.abspath(os.path.expanduser(path or memory_path()))
        self.data = {"version": 1, "updated_at": 0.0, "memories": []}
        self.load()

    # ------------------------------------------------------------------ 读写
    def load(self):
        if not os.path.isfile(self.path):
            self.data = {"version": 1, "updated_at": 0.0, "memories": []}
            return self
        try:
            with open(self.path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
        except (IOError, OSError) as exc:
            raise DomateError("E_MEMORY", message="读取记忆文件失败：%s (%s)" % (self.path, exc))
        except ValueError as exc:
            raise DomateError("E_MEMORY", message="记忆文件不是合法 JSON：%s (%s)" % (self.path, exc))
        if isinstance(raw, list):
            raw = {"memories": raw}
        if not isinstance(raw, dict):
            raise DomateError("E_MEMORY", message="记忆文件格式错误：%s" % self.path)
        ids = set()
        memories = []
        for item in raw.get("memories") or []:
            record = _normalize_record(item, ids)
            if record["site"]:
                memories.append(record)
        self.data = {
            "version": int(raw.get("version") or 1),
            "updated_at": float(raw.get("updated_at") or 0.0),
            "memories": memories,
        }
        return self

    def save(self):
        self.data["updated_at"] = time.time()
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
        items.sort(key=lambda m: (m.get("site") or "", m.get("title") or ""))
        return [_public(m) for m in items]

    def _raw(self, ref):
        text = str(ref or "").strip()
        if not text:
            return None
        for item in self.memories:
            if item["id"] == text:
                return item
        low = text.lower()
        matches = [m for m in self.memories if m["id"].lower().startswith(low)]
        if len(matches) == 1:
            return matches[0]
        matches = [m for m in self.memories if m["title"].lower() == low]
        if len(matches) == 1:
            return matches[0]
        matches = [m for m in self.memories if low in m["title"].lower()]
        if len(matches) == 1:
            return matches[0]
        return None

    def resolve(self, ref):
        item = self._raw(ref)
        if item is None:
            raise DomateError(
                "E_MEMORY_NOT_FOUND",
                message="找不到记忆：%s" % ref,
                hint="memories",
            )
        return item

    def get(self, ref):
        return _public(self.resolve(ref))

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
            "notes": sum(1 for m in items if m.get("type") == "note"),
            "shortcuts": sum(1 for m in items if m.get("type") == "shortcut"),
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
                blob = (item.get("title", "") + " " + item.get("content", "") + " " +
                        " ".join(item.get("tags") or [])).lower()
                for part in parts:
                    if part not in ("www", "index", "html") and part in blob:
                        score += 8
            elif tokens and _tokens_match(item, tokens):
                title = item.get("title", "").lower()
                tags = [str(t).lower() for t in item.get("tags") or []]
                content = item.get("content", "").lower()
                site = (item.get("site") or "").lower()
                for token in tokens:
                    if token in title:
                        score += 50
                    elif any(token in t or t in token for t in tags if t):
                        score += 35
                    elif token in content:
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
    def _find_duplicate(self, site, title, exclude_id=None):
        key = (site or "").lower(), (title or "").strip().lower()
        for item in self.memories:
            if exclude_id and item["id"] == exclude_id:
                continue
            if ((item.get("site") or "").lower(), (item.get("title") or "").strip().lower()) == key:
                return item
        return None

    def _compose(self, site, title, kind, content, tags, steps):
        if kind == "shortcut":
            if not steps:
                raise DomateError("E_MEMORY", message="快捷操作至少需要一条步骤（--steps）")
        else:
            if steps:
                raise DomateError("E_MEMORY", message="note 类型不能包含步骤，需要步骤请用 --type shortcut")
            if not str(content or "").strip() and not normalize_tags(tags):
                raise DomateError("E_MEMORY", message="note 记忆至少需要 --content 或 --tags")
        return {
            "site": site,
            "title": title,
            "type": kind,
            "content": str(content or ""),
            "tags": normalize_tags(tags),
            "steps": steps if kind == "shortcut" else [],
        }

    def add(self, site, title, kind="note", content="", tags=None, steps=None,
            enabled=True, touch=True):
        site = normalize_site(site)
        title = _clean_title(title)
        kind = _clean_type(kind)
        parsed_steps = normalize_steps(steps)
        fields = self._compose(site, title, kind, content, tags, parsed_steps)
        dup = self._find_duplicate(site, title)
        if dup:
            raise DomateError(
                "E_MEMORY_EXISTS",
                message="该网站已有同名记忆：%s（%s）" % (title, dup["id"]),
                hint="改已有记忆用 domate mem update %s ..." % dup["id"],
            )
        now = time.time()
        existing = {m["id"] for m in self.memories}
        record = {
            "id": _new_id(existing),
            "site": site,
            "title": title,
            "type": kind,
            "content": fields["content"],
            "tags": fields["tags"],
            "steps": fields["steps"],
            "enabled": bool(enabled),
            "created_at": now,
            "updated_at": now,
            "last_used_at": None,
            "use_count": 0,
        }
        self.memories.append(record)
        if touch:
            self.save()
        return _public(record)

    def update(self, ref, touch=True, **changes):
        item = self.resolve(ref)
        allowed = {"site", "title", "type", "content", "tags", "steps", "enabled"}
        unknown = [k for k in changes if k not in allowed]
        if unknown:
            raise DomateError("E_MEMORY", message="不支持修改的字段：%s" % ", ".join(unknown))
        if not changes:
            raise DomateError("E_USAGE", message="没有指定要修改的内容", hint="mem")
        site = normalize_site(changes["site"]) if "site" in changes else item["site"]
        title = _clean_title(changes["title"]) if "title" in changes else item["title"]
        kind = _clean_type(changes["type"]) if "type" in changes else item["type"]
        content = changes["content"] if "content" in changes else item["content"]
        tags = changes["tags"] if "tags" in changes else item["tags"]
        if "steps" in changes:
            parsed_steps = normalize_steps(changes["steps"])
            # 没显式改 type 时，补了步骤就自动升为 shortcut
            if "type" not in changes and parsed_steps:
                kind = "shortcut"
        else:
            parsed_steps = item.get("steps") or []
        if kind == "note" and "steps" in changes and parsed_steps:
            raise DomateError("E_MEMORY", message="note 类型不能包含步骤，需要步骤请用 --type shortcut")
        if kind == "shortcut" and not parsed_steps:
            raise DomateError("E_MEMORY", message="快捷操作至少需要一条步骤（--steps）")
        fields = self._compose(site, title, kind, content, tags,
                               parsed_steps if kind == "shortcut" else [])
        dup = self._find_duplicate(site, title, exclude_id=item["id"])
        if dup:
            raise DomateError(
                "E_MEMORY_EXISTS",
                message="该网站已有同名记忆：%s（%s）" % (title, dup["id"]),
                hint="改已有记忆用 domate mem update %s ..." % dup["id"],
            )
        item.update(fields)
        if "enabled" in changes:
            item["enabled"] = bool(changes["enabled"])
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
            "version": 1,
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
                site = normalize_site(raw.get("site"))
                title = _clean_title(raw.get("title"))
                kind = _clean_type(raw.get("type") or "note")
                steps = normalize_steps(raw.get("steps"))
                fields = self._compose(site, title, kind, raw.get("content") or "",
                                       raw.get("tags"), steps)
            except DomateError:
                skipped += 1
                continue
            if self._find_duplicate(site, title):
                skipped += 1
                continue
            mid = str(raw.get("id") or "").strip()
            if not mid or mid in ids:
                mid = _new_id(ids)
            ids.add(mid)
            now = time.time()
            try:
                created = float(raw.get("created_at") or now)
                updated = float(raw.get("updated_at") or created)
                last_used = float(raw.get("last_used_at") or 0) or None
                uses = int(raw.get("use_count") or 0)
            except (TypeError, ValueError):
                created, updated, last_used, uses = now, now, None, 0
            self.memories.append({
                "id": mid,
                "site": site,
                "title": title,
                "type": kind,
                "content": fields["content"],
                "tags": fields["tags"],
                "steps": fields["steps"],
                "enabled": raw.get("enabled", True) is not False,
                "created_at": created,
                "updated_at": updated,
                "last_used_at": last_used,
                "use_count": uses,
            })
            imported += 1
        self.save()
        return {"imported": imported, "skipped": skipped}


def _tokens_match(item, tokens):
    blob = " ".join([
        item.get("id") or "",
        item.get("site") or "",
        item.get("title") or "",
        item.get("content") or "",
        " ".join(item.get("tags") or []),
        " ".join(item.get("steps") or []),
    ]).lower()
    return all(token in blob for token in tokens)
