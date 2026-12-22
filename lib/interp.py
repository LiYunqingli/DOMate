# -*- coding: utf-8 -*-
"""记忆函数的操作解释器。

一条「函数记忆」= 签名（params / returns）+ 函数体（ops，类型化的操作调用列表）。
本模块负责两件事：

1. `validate_ops()`：在保存记忆时做结构校验（操作名、必填字段、未声明参数引用）。
2. `Runner`：按 ops 顺序执行，把每个 op 映射到已有的 RPC 动作（act.click / dom.text …），
   处理参数类型转换、${} 变量解析、数据流绑定（as）、expect / if / each / call / return，
   并产出逐步 trace。

变量写法（写在任意字符串值里，整串就是表达式时保留原始类型，否则做字符串插值）：
    ${args.name}       调用参数
    ${vars.name}       set / each 写入的局部变量
    ${steps.name}      某个带 as 的步骤绑定值
    ${steps.name.k}    再取一层字段 / 下标
    ${name}            依次在 args → vars → steps 里找

比较特殊的 op：
    set     {"op":"set","name":"x","value":...}
    if      {"op":"if","when":<值>, "then":[ops], "else":[ops]}
    each    {"op":"each","items":<list>,"var":"item","collect":<expr>,"as":"out","do":[ops]}
    call    {"op":"call","fn":"<name|site/name|id>","args":{...},"as":"r"}
    return  {"op":"return","value":...}   — 函数不写 return 时结果为 null
    expect  {"op":"expect","target":...,"text":...,"timeout":8,"message":"..."}
"""

import copy
import json
import re
import time

from .errors import DomateError
from .selector import parse as parse_selector

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
FULL_VAR_RE = re.compile(r"^\s*\$\{([^{}]+)\}\s*$")
VAR_RE = re.compile(r"\$\{([^{}]+)\}")

#: 所有 op 都能带的公共可选字段
COMMON_FIELDS = {"as", "frame", "timeout"}

#: op 表：required 必须出现（值可为 null / 模板），optional 可选
OPS = {
    # ---- 导航
    "goto": {"required": ["url"], "optional": ["wait"]},
    "back": {"required": [], "optional": ["steps"]},
    "forward": {"required": [], "optional": ["steps"]},
    "reload": {"required": [], "optional": ["hard"]},
    # ---- 交互
    "click": {"required": ["target"], "optional": ["double", "right", "force", "wait_nav"]},
    "type": {"required": ["target", "text"], "optional": ["clear", "submit", "delay"]},
    "key": {"required": ["keys"], "optional": []},
    "hover": {"required": ["target"], "optional": []},
    "scroll": {"required": [], "optional": ["target", "by", "top", "bottom", "smooth"]},
    "select": {"required": ["target"], "optional": ["value", "label", "option_index"]},
    "check": {"required": ["target"], "optional": []},
    "uncheck": {"required": ["target"], "optional": []},
    "focus": {"required": ["target"], "optional": []},
    "fill": {"required": ["fields"], "optional": []},
    # ---- 读取
    "text": {"required": ["target"], "optional": []},
    "html": {"required": ["target"], "optional": []},
    "attr": {"required": ["target", "name"], "optional": []},
    "count": {"required": ["target"], "optional": []},
    "find": {"required": ["target"], "optional": ["limit"]},
    "info": {"required": ["target"], "optional": []},
    # ---- 等待 / 断言
    "wait": {"required": [], "optional": ["target", "text", "gone", "timeout"]},
    "expect": {"required": [], "optional": ["target", "text", "gone", "timeout", "message"]},
    # ---- 脚本
    "eval": {"required": ["code"], "optional": []},
    "js": {"required": ["code"], "optional": ["isolated"]},
    # ---- 控制
    "set": {"required": ["name", "value"], "optional": []},
    "if": {"required": ["when", "then"], "optional": ["else"]},
    "each": {"required": ["items", "do"], "optional": ["var", "index", "collect"]},
    "call": {"required": ["fn"], "optional": ["args"]},
    "return": {"required": ["value"], "optional": []},
}

OP_NAMES = tuple(OPS)

#: 这些 op 的 timeout 是给 dom.wait 轮询用的，单位秒
WAIT_OPS = ("wait", "expect")


# ==================================================================== 错误
class FnFailure(DomateError):
    """函数执行失败：携带出错步骤、op 与已产生的 trace。"""

    def __init__(self, code, message, hint=None, step=None, op=None, trace=None):
        DomateError.__init__(self, code, message=message, hint=hint)
        self.step = step
        self.op = op
        self.trace = trace if trace is not None else []
        self.elapsed_ms = 0.0

    def to_dict(self):
        err = {"code": self.code, "message": self.message()}
        if self.hint:
            err["hint"] = self.hint
        if self.step is not None:
            err["step"] = self.step
            err["op"] = self.op
        return err


# ==================================================================== 参数
def coerce(value, type_name, label="参数"):
    """把外部传入的值转成声明的类型；失败抛 E_FN_ARGS。"""
    t = (type_name or "any").lower()
    if t == "any":
        return value
    if t == "string":
        if value is None:
            return ""
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)
    if t == "int":
        if isinstance(value, bool):
            raise DomateError("E_FN_ARGS", message="%s 需要 int，得到布尔值" % label)
        try:
            if isinstance(value, float):
                if not value.is_integer():
                    raise ValueError
                return int(value)
            return int(str(value).strip())
        except (TypeError, ValueError):
            raise DomateError("E_FN_ARGS", message="%s 需要 int，得到 %r" % (label, value))
    if t == "number":
        if isinstance(value, bool):
            raise DomateError("E_FN_ARGS", message="%s 需要 number，得到布尔值" % label)
        try:
            return float(value)
        except (TypeError, ValueError):
            raise DomateError("E_FN_ARGS", message="%s 需要 number，得到 %r" % (label, value))
    if t == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            low = value.strip().lower()
            if low in ("true", "1", "yes", "y", "on"):
                return True
            if low in ("false", "0", "no", "n", "off", ""):
                return False
        raise DomateError("E_FN_ARGS", message="%s 需要 bool，得到 %r" % (label, value))
    if t in ("list", "object"):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                raise DomateError("E_FN_ARGS", message="%s 需要 %s，字符串不是合法 JSON" % (label, t))
        want = list if t == "list" else dict
        if not isinstance(value, want):
            raise DomateError("E_FN_ARGS", message="%s 需要 %s，得到 %s" % (label, t, type(value).__name__))
        return value
    raise DomateError("E_FN", message="不支持的参数类型：%s" % type_name)


def matches_type(value, type_name):
    t = (type_name or "any").lower()
    if t == "any":
        return True
    if t == "string":
        return isinstance(value, str)
    if t == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if t == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t == "bool":
        return isinstance(value, bool)
    if t == "list":
        return isinstance(value, list)
    if t == "object":
        return isinstance(value, dict)
    return True


def prepare_args(item, raw_args):
    """按函数签名清洗调用参数：补默认值、校验必填与类型、拒绝未知参数。"""
    params = item.get("params") or []
    raw = dict(raw_args or {})
    known = [p["name"] for p in params]
    unknown = [k for k in raw if k not in known]
    if unknown:
        allowed = ", ".join(known) if known else "（无）"
        raise DomateError("E_FN_ARGS",
                          message="未知参数：%s（参数列表：%s）" % (", ".join(unknown), allowed),
                          hint="用 --arg 名称=值 传入；参数列表见 mem show")
    out = {}
    for param in params:
        name = param["name"]
        ptype = param.get("type") or "string"
        if name in raw and raw[name] is not None:
            value = raw[name]
        elif "default" in param:
            value = copy.deepcopy(param["default"])
        elif param.get("required", True):
            raise DomateError("E_FN_ARGS", message="缺少必填参数：%s" % name,
                              hint="用 --arg %s=值 传入" % name)
        else:
            out[name] = None
            continue
        try:
            out[name] = coerce(value, ptype, "参数 %s" % name)
        except DomateError as exc:
            raise DomateError(exc.code, message=exc.message(), hint="参数列表见 mem show")
    return out


# ==================================================================== 校验
def _bad(op_name, reason):
    return DomateError("E_FN", message="操作 %s 不合法：%s" % (op_name, reason))


def _validate_target(op_name, value, where):
    if value is None:
        return
    if isinstance(value, str):
        if "${" in value:
            return
        try:
            parse_selector(value)
        except DomateError as exc:
            raise _bad(op_name, "%s 的 target 无法解析：%s" % (where, exc.message()))
        return
    if isinstance(value, dict):
        keys = set(value) - {"index"}
        hit = [k for k in ("css", "text", "xpath") if k in value]
        if len(hit) == 1:
            if not isinstance(value[hit[0]], str):
                # 允许变量占位之外的非字符串被拒绝
                raise _bad(op_name, "%s 的 target.%s 必须是字符串" % (where, hit[0]))
            return
        if "index" in value and not hit:
            return
        raise _bad(op_name, "%s 的 target 需要 css / text / xpath 之一（或 index 索引），得到键：%s"
                   % (where, ", ".join(sorted(value)) or "空"))
    raise _bad(op_name, "%s 的 target 必须是对象或字符串" % where)


def _scan_arg_refs(value, param_names, op_name):
    """静态检查 ${args.xxx} 是否引用了未声明的参数。"""
    if isinstance(value, str):
        for match in VAR_RE.finditer(value):
            path = match.group(1).strip()
            if not path.startswith("args."):
                continue
            name = path.split(".")[1]
            if name and name not in param_names:
                raise _bad(op_name, "引用了未声明的参数 ${%s}" % path)
    elif isinstance(value, list):
        for element in value:
            _scan_arg_refs(element, param_names, op_name)
    elif isinstance(value, dict):
        for element in value.values():
            _scan_arg_refs(element, param_names, op_name)


def _validate_op(spec, param_names, where):
    if not isinstance(spec, dict):
        raise DomateError("E_FN", message="%s：操作必须是对象" % where)
    op_name = spec.get("op")
    if not isinstance(op_name, str) or op_name not in OPS:
        raise DomateError("E_FN", message="%s：未知操作 %r（可用：%s）"
                          % (where, op_name, ", ".join(OP_NAMES)))
    rule = OPS[op_name]
    allowed = set(rule["required"]) | set(rule["optional"]) | COMMON_FIELDS
    unknown = [k for k in spec if k != "op" and k not in allowed]
    if unknown:
        raise _bad(op_name, "%s 不支持字段：%s" % (where, ", ".join(unknown)))
    for field in rule["required"]:
        if field not in spec:
            raise _bad(op_name, "%s 缺少必填字段 %s" % (where, field))

    if "target" in spec:
        _validate_target(op_name, spec.get("target"), where)
    if "as" in spec and (not isinstance(spec["as"], str) or not NAME_RE.match(spec["as"])):
        raise _bad(op_name, "%s 的 as 必须是合法标识符" % where)
    if "frame" in spec and not isinstance(spec["frame"], (str, int)):
        raise _bad(op_name, "%s 的 frame 必须是字符串或整数" % where)
    if "timeout" in spec and not isinstance(spec["timeout"], (int, float)) and "${" not in str(spec["timeout"]):
        raise _bad(op_name, "%s 的 timeout 必须是数字" % where)

    if op_name in WAIT_OPS and "target" not in spec and "text" not in spec:
        raise _bad(op_name, "%s 需要 target 或 text" % where)
    if op_name == "set":
        name = spec.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise _bad(op_name, "%s 的 name 必须是合法标识符" % where)
    if op_name == "each":
        for key in ("var", "index", "as"):
            if key in spec and (not isinstance(spec[key], str) or not NAME_RE.match(spec[key])):
                raise _bad(op_name, "%s 的 %s 必须是合法标识符" % (where, key))
        _validate_block(op_name, spec.get("do"), param_names, where + ".do")
    if op_name == "if":
        _validate_block(op_name, spec.get("then"), param_names, where + ".then")
        if spec.get("else") is not None:
            _validate_block(op_name, spec.get("else"), param_names, where + ".else")
    if op_name == "return":
        pass

    _scan_arg_refs({k: v for k, v in spec.items() if k not in ("then", "else", "do")},
                   param_names, op_name)


def _validate_block(op_name, block, param_names, where):
    if not isinstance(block, list):
        raise _bad(op_name, "%s 必须是操作列表" % where)
    for i, sub in enumerate(block, 1):
        _validate_op(sub, param_names, "%s[%d]" % (where, i))


def validate_ops(ops, param_names=None):
    """校验函数体 ops；不合法时抛 E_FN（信息带位置与原因）。"""
    if not isinstance(ops, list) or not ops:
        raise DomateError("E_FN", message="ops 必须是非空的操作列表")
    names = set(param_names or [])
    for i, spec in enumerate(ops, 1):
        _validate_op(spec, names, "第 %d 步" % i)
    return ops


# ==================================================================== 表达式
def _resolve_path(expr, args, vars_, steps):
    parts = [p for p in expr.split(".") if p != ""]
    if not parts:
        raise DomateError("E_FN_VAR", message="空变量表达式 ${}")
    root, rest = parts[0], parts[1:]
    if root == "args":
        cur, found = args, True
    elif root == "vars":
        cur, found = vars_, True
    elif root == "steps":
        cur, found = steps, True
    else:
        cur, found = None, False
        for mapping in (args, vars_, steps):
            if root in mapping:
                cur, found = mapping[root], True
                break
    if not found:
        raise DomateError("E_FN_VAR", message="变量未定义：${%s}" % expr,
                          hint="可用命名空间：args / vars / steps")
    for key in rest:
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        elif isinstance(cur, list) and key.isdigit() and int(key) < len(cur):
            cur = cur[int(key)]
        else:
            raise DomateError("E_FN_VAR", message="无法从 ${%s} 取值：%s" % (expr, key))
    return cur


def _stringify(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class Runner(object):
    """执行函数记忆。ctx 需要提供 call(action, params, timeout=...) 与 opt("frame"/"timeout")。"""

    def __init__(self, ctx, store=None, max_depth=8):
        self.ctx = ctx
        self.store = store
        self.max_depth = max_depth
        self._stack = []

    # ------------------------------------------------------------------ 入口
    def run(self, item, args):
        """参数已是 prepare_args 的结果。返回 (result, trace, elapsed_ms)。"""
        if item.get("type") != "fn":
            raise DomateError("E_FN", message="%s 不是函数记忆（type=%s）" % (item.get("id"), item.get("type")))
        self._stack = [item["id"]]
        return self._run_frame(item, args, self._stack)

    def _run_frame(self, item, args, stack):
        frame = {
            "item": item, "args": args, "vars": {}, "steps": {},
            "trace": [], "returned": False, "result": None,
        }
        started = time.time()
        try:
            self._exec_block(frame, item.get("ops") or [], stack, in_each=False)
            result = frame["result"] if frame["returned"] else None
            declared = item.get("returns") or {}
            if declared:
                if not frame["returned"]:
                    raise FnFailure("E_FN", message="函数声明了返回值，但没有执行 return",
                                    trace=frame["trace"])
                self._check_returns(declared, result, frame["trace"])
        except FnFailure as exc:
            exc.elapsed_ms = round((time.time() - started) * 1000, 1)
            exc.trace = frame["trace"]
            raise
        elapsed = round((time.time() - started) * 1000, 1)
        return result, frame["trace"], elapsed

    @staticmethod
    def _check_returns(declared, result, trace):
        last = trace[-1] if trace else {}
        where = {"trace": trace, "step": last.get("index"), "op": last.get("op")}

        def fail(message):
            raise FnFailure("E_FN", message=message, **where)

        if not isinstance(result, dict):
            fail("返回值应为对象（声明了字段 %s），得到 %s"
                 % (", ".join(declared), type(result).__name__))
        for field, ftype in declared.items():
            if field not in result:
                fail("返回值缺少字段 %s" % field)
            value = result[field]
            if value is not None and not matches_type(value, ftype):
                fail("返回值字段 %s 应为 %s，得到 %s" % (field, ftype, type(value).__name__))

    # ------------------------------------------------------------------ 执行
    def _exec_block(self, frame, ops, stack, in_each):
        for spec in ops:
            if frame["returned"]:
                break
            self._exec_op(frame, spec, stack, in_each)

    def _exec_op(self, frame, spec, stack, in_each):
        op_name = spec.get("op")
        index = len(frame["trace"]) + 1
        entry = {"index": index, "op": op_name, "call": format_op(spec)}
        frame["trace"].append(entry)
        started = time.time()
        try:
            handler = getattr(self, "_op_%s" % op_name, None)
            if handler is None:
                raise DomateError("E_FN", message="未知操作：%s" % op_name)
            value = handler(frame, spec, stack, in_each, entry)
        except FnFailure:
            entry["ok"] = False
            entry["dur_ms"] = round((time.time() - started) * 1000, 1)
            raise
        except DomateError as exc:
            entry["ok"] = False
            entry["dur_ms"] = round((time.time() - started) * 1000, 1)
            err = {"code": exc.code, "message": exc.message()}
            if exc.hint:
                err["hint"] = exc.hint_text()
            entry["error"] = err
            raise FnFailure(exc.code,
                            message="第 %d 步 %s 失败：%s" % (index, op_name, exc.message()),
                            hint=exc.hint, step=index, op=op_name, trace=frame["trace"])
        entry["ok"] = True
        entry["dur_ms"] = round((time.time() - started) * 1000, 1)
        try:
            entry["call"] = format_op(_plan_resolve(spec, frame["args"], frame["vars"]))
        except Exception:
            pass
        bind = spec.get("as")
        if bind:
            frame["steps"][bind] = value
            entry["as"] = bind
            entry["value"] = _trace_value(value)
        return value

    # ------------------------------------------------------------------ 变量
    def _lookup(self, frame, expr):
        return _resolve_path(expr, frame["args"], frame["vars"], frame["steps"])

    def _resolve(self, frame, value):
        if isinstance(value, str):
            whole = FULL_VAR_RE.match(value)
            if whole:
                return self._lookup(frame, whole.group(1).strip())
            if "${" not in value:
                return value
            return VAR_RE.sub(lambda m: _stringify(self._lookup(frame, m.group(1).strip())), value)
        if isinstance(value, list):
            return [self._resolve(frame, v) for v in value]
        if isinstance(value, dict):
            return {k: self._resolve(frame, v) for k, v in value.items()}
        return value

    # ------------------------------------------------------------------ 工具
    def _timeout(self, spec, default):
        if "timeout" in spec:
            try:
                return float(spec["timeout"])
            except (TypeError, ValueError):
                return default
        return default

    def _call(self, frame, spec, action, params, default_timeout):
        payload = dict(params)
        if spec.get("frame") not in (None, ""):
            payload["frame"] = spec["frame"]
        return self.ctx.call(action, payload, timeout=self._timeout(spec, default_timeout))

    def _target(self, frame, spec, required=True):
        raw = spec.get("target")
        if raw is None:
            if required:
                raise DomateError("E_FN", message="缺少 target")
            return None
        raw = self._resolve(frame, raw)
        return _parse_target(raw)

    # ------------------------------------------------------------------ 导航
    def _op_goto(self, frame, spec, stack, in_each, entry):
        url = _stringify(self._resolve(frame, spec["url"]))
        wait = bool(self._resolve(frame, spec.get("wait", True)))
        return self._call(frame, spec, "nav.goto", {"url": url, "wait": wait}, self.ctx.timeout(15))

    def _op_back(self, frame, spec, stack, in_each, entry):
        steps = int(self._resolve(frame, spec.get("steps", 1)))
        return self._call(frame, spec, "nav.back", {"steps": steps}, self.ctx.timeout(15))

    def _op_forward(self, frame, spec, stack, in_each, entry):
        steps = int(self._resolve(frame, spec.get("steps", 1)))
        return self._call(frame, spec, "nav.forward", {"steps": steps}, self.ctx.timeout(15))

    def _op_reload(self, frame, spec, stack, in_each, entry):
        hard = bool(self._resolve(frame, spec.get("hard", False)))
        return self._call(frame, spec, "nav.reload", {"hard": hard}, self.ctx.timeout(15))

    # ------------------------------------------------------------------ 交互
    def _op_click(self, frame, spec, stack, in_each, entry):
        params = {
            "selector": self._target(frame, spec),
            "double": bool(self._resolve(frame, spec.get("double", False))),
            "right": bool(self._resolve(frame, spec.get("right", False))),
            "force": bool(self._resolve(frame, spec.get("force", False))),
            "waitNav": bool(self._resolve(frame, spec.get("wait_nav", False))),
        }
        return self._call(frame, spec, "act.click", params, self.ctx.timeout(3))

    def _op_type(self, frame, spec, stack, in_each, entry):
        text = self._resolve(frame, spec["text"])
        if text is None:
            text = ""
        params = {
            "selector": self._target(frame, spec),
            "text": _stringify(text) if not isinstance(text, str) else text,
            "clear": bool(self._resolve(frame, spec.get("clear", True))),
            "submit": bool(self._resolve(frame, spec.get("submit", False))),
            "delay": int(self._resolve(frame, spec.get("delay", 0)) or 0),
        }
        return self._call(frame, spec, "act.type", params, self.ctx.timeout(5))

    def _op_key(self, frame, spec, stack, in_each, entry):
        keys = self._resolve(frame, spec["keys"])
        return self._call(frame, spec, "act.key", {"keys": _stringify(keys)}, self.ctx.timeout(3))

    def _op_hover(self, frame, spec, stack, in_each, entry):
        return self._call(frame, spec, "act.hover", {"selector": self._target(frame, spec)},
                          self.ctx.timeout(3))

    def _op_scroll(self, frame, spec, stack, in_each, entry):
        by = self._resolve(frame, spec.get("by")) if "by" in spec else None
        if by is not None:
            try:
                by = int(by)
            except (TypeError, ValueError):
                raise DomateError("E_FN", message="scroll 的 by 需要整数像素")
        params = {
            "selector": self._target(frame, spec, required=False),
            "by": by,
            "top": bool(self._resolve(frame, spec.get("top", False))),
            "bottom": bool(self._resolve(frame, spec.get("bottom", False))),
            "smooth": bool(self._resolve(frame, spec.get("smooth", False))),
        }
        return self._call(frame, spec, "act.scroll", params, self.ctx.timeout(3))

    def _op_select(self, frame, spec, stack, in_each, entry):
        params = {
            "selector": self._target(frame, spec),
            "value": self._resolve(frame, spec.get("value")),
            "label": self._resolve(frame, spec.get("label")),
            "optIndex": self._resolve(frame, spec.get("option_index")),
        }
        if params["value"] is None and params["label"] is None and params["optIndex"] is None:
            raise DomateError("E_FN", message="select 需要 value、label 或 option_index")
        return self._call(frame, spec, "act.select", params, self.ctx.timeout(3))

    def _op_check(self, frame, spec, stack, in_each, entry):
        return self._call(frame, spec, "act.check",
                          {"selector": self._target(frame, spec), "checked": True},
                          self.ctx.timeout(3))

    def _op_uncheck(self, frame, spec, stack, in_each, entry):
        return self._call(frame, spec, "act.check",
                          {"selector": self._target(frame, spec), "checked": False},
                          self.ctx.timeout(3))

    def _op_focus(self, frame, spec, stack, in_each, entry):
        return self._call(frame, spec, "act.focus", {"selector": self._target(frame, spec)},
                          self.ctx.timeout(3))

    def _op_fill(self, frame, spec, stack, in_each, entry):
        raw = self._resolve(frame, spec["fields"])
        fields = []
        if isinstance(raw, dict):
            for sel, value in raw.items():
                fields.append({"selector": _parse_target(sel), "text": _stringify(value), "clear": True})
        elif isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict) or "target" not in item:
                    raise DomateError("E_FN", message="fill 的 fields 元素需要 {target, text}")
                fields.append({
                    "selector": _parse_target(item["target"]),
                    "text": _stringify(item.get("text", item.get("value", ""))),
                    "clear": True,
                })
        else:
            raise DomateError("E_FN", message="fill 的 fields 需要对象 {选择器: 值} 或列表")
        return self._call(frame, spec, "act.fill", {"fields": fields}, self.ctx.timeout(5))

    # ------------------------------------------------------------------ 读取
    def _op_text(self, frame, spec, stack, in_each, entry):
        data = self._call(frame, spec, "dom.text", {"selector": self._target(frame, spec)},
                          self.ctx.timeout(3))
        return (data or {}).get("text", "")

    def _op_html(self, frame, spec, stack, in_each, entry):
        data = self._call(frame, spec, "dom.html", {"selector": self._target(frame, spec)},
                          self.ctx.timeout(3))
        return (data or {}).get("html", "")

    def _op_attr(self, frame, spec, stack, in_each, entry):
        name = _stringify(self._resolve(frame, spec["name"]))
        data = self._call(frame, spec, "dom.attr",
                          {"selector": self._target(frame, spec), "name": name},
                          self.ctx.timeout(3))
        data = data or {}
        return data.get("value") if data.get("exists", True) else None

    def _op_count(self, frame, spec, stack, in_each, entry):
        data = self._call(frame, spec, "dom.count", {"selector": self._target(frame, spec)},
                          self.ctx.timeout(3))
        return int((data or {}).get("count", 0))

    def _op_find(self, frame, spec, stack, in_each, entry):
        limit = int(self._resolve(frame, spec.get("limit", 0)) or 0) or 30
        data = self._call(frame, spec, "dom.find",
                          {"selector": self._target(frame, spec), "limit": limit},
                          self.ctx.timeout(3))
        return (data or {}).get("items") or []

    def _op_info(self, frame, spec, stack, in_each, entry):
        return self._call(frame, spec, "dom.info", {"selector": self._target(frame, spec)},
                          self.ctx.timeout(3))

    # ------------------------------------------------------------------ 等待 / 断言
    def _do_wait(self, frame, spec):
        selector = self._target(frame, spec, required=False)
        text = self._resolve(frame, spec.get("text"))
        if selector is None and text is None:
            raise DomateError("E_FN", message="等待需要 target 或 text")
        timeout = float(self._resolve(frame, spec.get("timeout", 8)) or 8)
        params = {
            "selector": selector,
            "text": None if text is None else _stringify(text),
            "gone": bool(self._resolve(frame, spec.get("gone", False))),
            "timeout": timeout,
        }
        base = timeout + 8
        payload = dict(params)
        if spec.get("frame") not in (None, ""):
            payload["frame"] = spec["frame"]
        data = self.ctx.call("dom.wait", payload, timeout=base)
        return data or {}, timeout

    def _op_wait(self, frame, spec, stack, in_each, entry):
        data, _ = self._do_wait(frame, spec)
        return bool(data.get("found"))

    def _op_expect(self, frame, spec, stack, in_each, entry):
        data, timeout = self._do_wait(frame, spec)
        if not data.get("found"):
            message = self._resolve(frame, spec.get("message"))
            if not message:
                target = spec.get("target")
                if target is not None:
                    message = "元素 %s" % _describe_value(self._resolve(frame, target))
                else:
                    message = "文本 %s" % _describe_value(self._resolve(frame, spec.get("text")))
                if spec.get("gone"):
                    message = message + " 消失"
                else:
                    message = message + " 出现"
            raise DomateError("E_FN_EXPECT", message="期望未满足：%s（等待 %ss）" % (message, timeout))
        return True

    # ------------------------------------------------------------------ 脚本
    def _op_eval(self, frame, spec, stack, in_each, entry):
        code = _stringify(self._resolve(frame, spec["code"]))
        params = {"code": code, "world": "MAIN", "wrap": True, "timeout": self.ctx.timeout(0)}
        data = self._call(frame, spec, "script.inject", params, self.ctx.timeout(5))
        return (data or {}).get("value")

    def _op_js(self, frame, spec, stack, in_each, entry):
        code = _stringify(self._resolve(frame, spec["code"]))
        world = "ISOLATED" if self._resolve(frame, spec.get("isolated", False)) else "MAIN"
        params = {"code": code, "world": world, "timeout": self.ctx.timeout(0)}
        data = self._call(frame, spec, "script.inject", params, self.ctx.timeout(5))
        return (data or {}).get("value")

    # ------------------------------------------------------------------ 控制
    def _op_set(self, frame, spec, stack, in_each, entry):
        name = spec["name"]
        value = self._resolve(frame, spec["value"])
        frame["vars"][name] = value
        return value

    def _op_if(self, frame, spec, stack, in_each, entry):
        when = self._resolve(frame, spec["when"])
        branch = spec.get("then") if _truthy(when) else spec.get("else")
        if branch:
            self._exec_block(frame, branch, stack, in_each)
        return None

    def _op_each(self, frame, spec, stack, in_each, entry):
        items = self._resolve(frame, spec["items"])
        if not isinstance(items, list):
            raise DomateError("E_FN", message="each 的 items 需要 list，得到 %s" % type(items).__name__)
        var_name = spec.get("var") or "item"
        idx_name = spec.get("index") or "index"
        collect = spec.get("collect")
        saved = {}
        for key in (var_name, idx_name):
            if key in frame["vars"]:
                saved[key] = frame["vars"][key]
        collected = []
        try:
            for i, element in enumerate(items):
                frame["vars"][var_name] = element
                frame["vars"][idx_name] = i
                self._exec_block(frame, spec["do"], stack, in_each=True)
                if collect is not None:
                    collected.append(self._resolve(frame, collect))
        finally:
            for key in (var_name, idx_name):
                if key in saved:
                    frame["vars"][key] = saved[key]
                else:
                    frame["vars"].pop(key, None)
        if collect is not None:
            return collected
        return len(items)

    def _op_call(self, frame, spec, stack, in_each, entry):
        ref = _stringify(self._resolve(frame, spec["fn"]))
        raw_args = self._resolve(frame, spec.get("args") or {})
        if not isinstance(raw_args, dict):
            raise DomateError("E_FN", message="call 的 args 必须是对象")
        if self.store is None:
            raise DomateError("E_FN", message="当前环境不支持子函数调用")
        callee = self.store.resolve_fn(ref, site=frame["item"].get("site"))
        if callee["id"] in stack:
            chain = " → ".join(self._names(stack, frame["item"]) + [callee.get("name") or callee["id"]])
            raise DomateError("E_FN_CALL", message="函数循环调用：%s" % chain)
        if len(stack) >= self.max_depth:
            raise DomateError("E_FN_CALL", message="函数调用层级过深（上限 %d）" % self.max_depth)
        args = prepare_args(callee, raw_args)
        result, sub_trace, _ = self._run_frame(callee, args, stack + [callee["id"]])
        entry["fn"] = callee.get("name") or callee["id"]
        entry["result"] = _trace_value(result)
        entry["steps"] = sub_trace
        return result

    def _names(self, stack, current=None):
        names = []
        for mid in stack:
            name = mid
            if self.store is not None:
                try:
                    record = self.store.resolve(mid)
                    name = record.get("name") or record.get("title") or mid
                except DomateError:
                    pass
            names.append(name)
        return names

    def _op_return(self, frame, spec, stack, in_each, entry):
        if in_each:
            raise DomateError("E_FN_OP", message="return 不能出现在 each 的子步骤里")
        value = self._resolve(frame, spec["value"])
        frame["returned"] = True
        frame["result"] = value
        return value


def _truthy(value):
    if value is None or value is False:
        return False
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip() != "" and value.strip().lower() not in ("false", "0", "null", "none")
    if isinstance(value, (list, dict)):
        return len(value) > 0
    return bool(value)


def _parse_target(value):
    """把 op 的 target 转成下发给浏览器的 {by, value, index} 结构。"""
    if isinstance(value, str):
        try:
            return parse_selector(value)
        except DomateError as exc:
            raise DomateError("E_FN", message="target 无法解析：%s" % exc.message())
    if isinstance(value, dict):
        index = value.get("index")
        for key in ("css", "text", "xpath"):
            if key in value:
                text = value[key]
                if text is None or str(text) == "":
                    raise DomateError("E_FN", message="target.%s 不能为空" % key)
                return {"by": key, "value": str(text), "index": index}
        if "index" in value:
            return parse_selector(str(value["index"]))
    raise DomateError("E_FN", message="target 需要 {css|text|xpath: 选择器, index?} 或 outline 索引")


def _trace_value(value, limit=600):
    """trace 里的值：能 JSON 化的保留原类型，过长的截断成文本。"""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "…(%d chars)" % len(value)
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)[:limit]
    if len(text) <= limit:
        return value
    return text[:limit] + "…"


def _describe_value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("css", "text", "xpath"):
            if key in value and len([k for k in ("css", "text", "xpath") if k in value]) == 1:
                return "%s:%s" % (key, value[key])
        if "index" in value and len(value) == 1:
            return "index=%s" % value["index"]
    return json.dumps(value, ensure_ascii=False, default=str)


# ==================================================================== 展示 / dry-run
def _short_value(value, limit=60):
    if isinstance(value, str):
        if len(value) <= limit and not any(ch in value for ch in "\n"):
            if "${" in value or value == "" or any(ch.isspace() for ch in value):
                return json.dumps(value, ensure_ascii=False)
            return value
        return json.dumps(value if len(value) <= limit else value[:limit] + "…", ensure_ascii=False)
    if isinstance(value, list):
        if value and all(isinstance(v, dict) and "op" in v for v in value):
            return "[%d ops]" % len(value)
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, default=str)[:limit]
    return json.dumps(value, ensure_ascii=False, default=str)


def format_op(spec, limit=160):
    """把一个 op 渲染成函数调用样式：click(target=text:登录, wait_nav=true)。"""
    if not isinstance(spec, dict):
        return str(spec)
    parts = []
    for key, value in spec.items():
        if key == "op":
            continue
        parts.append("%s=%s" % (key, _short_value(value)))
    text = "%s(%s)" % (spec.get("op"), ", ".join(parts))
    if len(text) > limit:
        text = text[: max(0, limit - 1)] + "…"
    return text


def _plan_resolve(value, args, vars_):
    """dry-run 用的宽松解析：已知的 args / vars 替换，未知的 ${steps...} 原样保留。"""
    if isinstance(value, str):
        whole = FULL_VAR_RE.match(value)
        if whole:
            return _resolve_lenient(whole.group(1).strip(), args, vars_, original=value)
        if "${" not in value:
            return value

        def repl(match):
            resolved = _resolve_lenient(match.group(1).strip(), args, vars_, original=match.group(0))
            return _stringify(resolved)
        return VAR_RE.sub(repl, value)
    if isinstance(value, list):
        return [_plan_resolve(v, args, vars_) for v in value]
    if isinstance(value, dict):
        return {k: _plan_resolve(v, args, vars_) for k, v in value.items()}
    return value


def _resolve_lenient(expr, args, vars_, original):
    parts = [p for p in expr.split(".") if p != ""]
    if not parts:
        return original
    root, rest = parts[0], parts[1:]
    if root == "steps":
        return original
    if root == "args":
        cur = args
    elif root == "vars":
        cur = vars_
    else:
        if root in args:
            cur = args[root]
        elif root in vars_:
            cur = vars_[root]
        else:
            return original
    for key in rest:
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return original
    return cur


def plan(item, args, store=None):
    """dry-run：返回 [{index, op, call}] 计划列表（不触发浏览器动作）。"""
    out = []

    def walk(ops, site, cur_args, cur_vars):
        for spec in ops:
            index = len(out) + 1
            op_name = spec.get("op")
            resolved = _plan_resolve(spec, cur_args, cur_vars)
            if op_name == "set":
                name = resolved.get("name")
                cur_vars[name] = resolved.get("value")
                out.append({"index": index, "op": "set", "call": format_op(resolved)})
                continue
            if op_name == "call" and store is not None:
                out.append({"index": index, "op": "call", "call": format_op(resolved)})
                try:
                    callee = store.resolve_fn(str(resolved.get("fn") or ""), site=site)
                except DomateError:
                    continue
                raw_args = resolved.get("args") or {}
                if not isinstance(raw_args, dict):
                    raw_args = {}
                try:
                    callee_args = prepare_args(callee, raw_args)
                except DomateError:
                    callee_args = raw_args
                walk(callee.get("ops") or [], callee.get("site") or site, callee_args, {})
                continue
            out.append({"index": index, "op": op_name, "call": format_op(resolved)})
            if op_name == "if":
                walk(resolved.get("then") or [], site, cur_args, cur_vars)
            elif op_name == "each":
                walk(resolved.get("do") or [], site, cur_args, cur_vars)

    walk(item.get("ops") or [], item.get("site") or "", dict(args or {}), {})
    return out
