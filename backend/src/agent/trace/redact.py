"""Unified redaction for trace payloads.

Traces must be safe-to-inspect by default: no API keys, tokens, cookies or
credential material may ever be persisted, streamed, or returned by the API.
This module is the single choke point for that guarantee.

打码分三层，**不靠正则猜密钥长什么样**这一条路径：

1. **字段名**（结构化）：键名命中 (`password` / `secret` / `api_key` /
   `authorization` / `cookie` …) 的整个值直接替换，不管值长什么样 ——
   也包含工具 schema 自己声明的 `secret_fields`；
2. **已知密钥登记表**（exact match）：真正在用的凭据值登记在这里，出现即替换。
   这是唯一能挡住「形状不像密钥」的密钥（随机串、密码、自定义 token）的办法；
   登记表只活在进程内存里：不落库、不进日志、不发事件、**不送给模型**；
   对外只能问到条数（`registered_secret_count`），拿不到值；
3. **形状正则**（只是兜底，**不是主防线**）：Bearer / sk-·pk-·rk- / JWT /
   裸的 `qio_key_` 令牌 / URL 里的 user:pass / PEM 私钥块 / `key=value` 形式。

分工会被误解，所以写在这里：正则永远只能覆盖「长得像密钥」的东西 —— 随机串、
密码、自定义 token 它一概认不出。**主防线是第 2 层的精确登记**：真正在用的
凭据值一律从凭据读路径登记进来，出现即替换。正则只负责「这个值还没被登记过，
但它明显是密钥形状」这类兜底；加了新正则不等于可以少登记。

字符串里嵌的 JSON 文档会先按结构打码再序列化回去，避免「正则把 JSON 里的
引号一起吃掉」这种既难看又可能漏掉的情况。
"""

from __future__ import annotations

import json
import logging
import re
import threading
import traceback
from collections import OrderedDict
from typing import Any, Iterable

REDACTED = "***redacted***"

# 太短的值不当已知密钥：一个字符的「密钥」会把整段文本打烂，而且登记它没有意义。
_MIN_SECRET_LENGTH = 6

# 字段名命中即整体替换（大小写不敏感）。
# 注意：token 用 (?!s) 排除 total_tokens / output_tokens 这类计数字段。
_SECRET_FIELD = re.compile(
    r"(?i)("
    r"pass(word|wd|phrase)?|secret|token(?!s)|api[_-]?key|apikey|"
    r"authorization|cookie|credential|private[_-]?key|qio_key|"
    r"(^|_)key$|^key$"
    r")"
)

# 文本内联模式（兜底）
_INLINE_PATTERNS = [
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]+"), "Bearer " + REDACTED),
    (re.compile(r"(?i)\b(sk|pk|rk)-[A-Za-z0-9_\-]{6,}"), REDACTED),
    # 单独出现的 QIO_KEY_WEATHER_KEY 之类环境变量名不是值，但也可能是值的一部分，
    # 于是把它后面的 `=值` 交给下面的 kv 规则处理。
    # URL 里内嵌的 user:password（http://user:pass@host）
    (
        re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s:@]+:[^/\s@]+@"),
        lambda m: m.group(1) + REDACTED + "@",
    ),
    # JWT（三段式）：不打码的话它整条都是可用凭据
    (
        re.compile(r"\beyJ[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{6,}\.[A-Za-z0-9_\-]{2,}"),
        REDACTED,
    ),
    # PEM 私钥块（含多行内容）
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"
        ),
        REDACTED,
    ),
    # key: value / key=value 形式
    (
        re.compile(
            r"(?i)\b(api[_-]?key|authorization|cookie|token|secret|password|"
            r"qio_key_[A-Z0-9_]+)\s*[:=]\s*\S+"
        ),
        lambda m: m.group(0).split(":", 1)[0].split("=", 1)[0].strip() + "=" + REDACTED,
    ),
    # 裸的 qio_key_ 令牌（后面没有 : 或 =）。**必须排在 kv 那条之后**：
    # 先让 kv 规则把 `QIO_KEY_X=<值>` 的**值**一起打掉，再由这条把剩下的名字打掉；
    # 反过来先吃掉名字，kv 规则就再也看不到 `名字=值`，值会漏出去（实测过）。
    # qio_key 后面必须跟下划线：`qio_keyword_test` 这种词不会被误伤。
    (re.compile(r"(?i)\bqio_key_[A-Za-z0-9_\-]{6,}"), REDACTED),
]

# 已知密钥登记表：进程内、只用于匹配。**有界**：超过上限先淘汰最早登记的，
# 免得长期运行的进程把内存吃成一条新的可靠性问题。
MAX_KNOWN_SECRETS = 64

_secrets_lock = threading.Lock()
_known_secrets: "OrderedDict[str, None]" = OrderedDict()
_ordered_cache: tuple[str, ...] | None = None  # 长的在前，避免短前缀先啃掉长值

# 字符串里嵌的 JSON 最多再往下一层解析这么多次，避免构造出来的深嵌套文本
# 把打码变成指数级工作。
_MAX_JSON_DEPTH = 3


def register_secret(value: str | None, *, source: str | None = None) -> bool:
    """把一个**真的在用**的密钥登记进打码表（返回值：是否登记成功）。

    只存进进程内存。调用方（凭据库读取密钥的地方）不需要、也不应该把值写进
    任何日志：这里同样不记。
    """
    text = str(value or "")
    if len(text) < _MIN_SECRET_LENGTH:
        return False
    global _ordered_cache
    with _secrets_lock:
        if text in _known_secrets:
            return False
        _known_secrets[text] = None
        while len(_known_secrets) > MAX_KNOWN_SECRETS:
            _known_secrets.popitem(last=False)
        _ordered_cache = None
    return True


def register_secrets(values: Iterable[str | None]) -> int:
    """批量登记；返回新登记成功的条数（不是总条数）。"""
    added = 0
    for value in values:
        if register_secret(value):
            added += 1
    return added


def registered_secret_count() -> int:
    """登记表里有多少条（**只给条数**：值本身不对外暴露）。"""
    with _secrets_lock:
        return len(_known_secrets)


def clear_registered_secrets() -> None:
    """清空登记表（测试用；也用于凭据被删除后主动失效）。"""
    global _ordered_cache
    with _secrets_lock:
        _known_secrets.clear()
        _ordered_cache = None


def _ordered_secrets() -> tuple[str, ...]:
    """长的在前：短的前缀先替换会把长值啃成半截，剩下的仍然泄露。"""
    global _ordered_cache
    with _secrets_lock:
        cached = _ordered_cache
        if cached is None:
            cached = tuple(sorted(_known_secrets, key=len, reverse=True))
            _ordered_cache = cached
        return cached


def _replace_known_secrets(text: str) -> str:
    if not text:
        return text
    for secret in _ordered_secrets():
        if secret in text:
            text = text.replace(secret, REDACTED)
    return text


# 已登记敏感值的全部非空前缀（有界缓存）：流式出口用它判断「尾部是不是某个
# 敏感值的开头」，从而扣留未定稿的尾部（冻结契约 C3）。登记表一变就失效。
_prefix_lock = threading.Lock()
_prefix_source: tuple[str, ...] | None = None
_prefix_set: frozenset[str] = frozenset()
_prefix_max: int = 0


def _prefix_index() -> tuple[frozenset[str], int]:
    global _prefix_source, _prefix_set, _prefix_max
    ordered = _ordered_secrets()
    with _prefix_lock:
        if ordered is _prefix_source:
            return _prefix_set, _prefix_max
        prefixes: set[str] = set()
        longest = 0
        for secret in ordered:
            longest = max(longest, len(secret))
            for size in range(1, len(secret) + 1):
                prefixes.add(secret[:size])
        _prefix_source = ordered
        _prefix_set = frozenset(prefixes)
        _prefix_max = longest
        return _prefix_set, _prefix_max


def undecided_tail_length(text: str) -> int:
    """已登记敏感值在 text 末尾「未定稿」的字符数（0 = 可以整段发布）。

    返回 text 最长的、同时是某个已登记敏感值前缀的后缀长度（含整值）：这段尾部
    还不能确定是不是敏感值的开头，必须在流式出口扣留；等后续分块把对齐打破
    （或流结束）后再放行。没有登记表时恒为 0 —— 正常流式完全不受影响。
    """
    if not text:
        return 0
    prefixes, longest = _prefix_index()
    if not prefixes or longest <= 0:
        return 0
    for size in range(min(longest, len(text)), 0, -1):
        if text[-size:] in prefixes:
            return size
    return 0


def redact_text(text: str | None, *, secret_fields: set[str] | None = None) -> str:
    return _redact_text(text, secret_fields=secret_fields, depth=0)


def _redact_text(
    text: str | None, *, secret_fields: set[str] | None, depth: int
) -> str:
    if not text:
        return ""
    out = _replace_known_secrets(text)
    if depth < _MAX_JSON_DEPTH:
        out = _redact_embedded_json(out, secret_fields=secret_fields, depth=depth)
    for pattern, repl in _INLINE_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _redact_embedded_json(text: str, *, secret_fields: set[str] | None, depth: int) -> str:
    """字符串里嵌着完整 JSON 文档时按**结构**打码，而不是靠正则猜。

    只处理「整段就是一份 JSON 对象/数组」的情况：散文里的一段 JSON 片段不动，
    免得把无关文本重排。

    与 `redact_any` 的关键差别：这里**只动字符串叶子**。字符串才是要交给模型 /
    落库的内容；把非字符串叶子也按字段名替换会改掉数据形状 —— 全量回归抓过一次：
    工具返回 {"has_key": true} 会变成 {"has_key": "***redacted***"}，类型都变了。
    结构化路径（`redact_any`）保留「整个子树替换」的强行为。
    """
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return text
    try:
        parsed = json.loads(stripped)
    except (ValueError, TypeError):
        return text
    if not isinstance(parsed, (dict, list)):
        return text
    cleaned = _redact_json_strings(parsed, secret_fields=secret_fields, depth=depth + 1)
    try:
        return json.dumps(cleaned, ensure_ascii=False)
    except (TypeError, ValueError):
        return text


def _is_secret_name(key: str, secret_fields: set[str] | None) -> bool:
    if secret_fields and key in secret_fields:
        return True
    return is_secret_field(key)


def _redact_json_strings(
    value: Any, *, secret_fields: set[str] | None, depth: int
) -> Any:
    """嵌在文本里的 JSON：只替换字符串，非字符串（bool/数字/null）原样保留。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            if isinstance(item, str) and _is_secret_name(name, secret_fields):
                out[name] = REDACTED
            else:
                out[name] = _redact_json_strings(
                    item, secret_fields=secret_fields, depth=depth
                )
        return out
    if isinstance(value, (list, tuple)):
        return [
            _redact_json_strings(item, secret_fields=secret_fields, depth=depth)
            for item in value
        ]
    if isinstance(value, str):
        return _redact_text(value, secret_fields=secret_fields, depth=depth)
    return value


def is_secret_field(name: str) -> bool:
    return bool(_SECRET_FIELD.search(name or ""))


def redact_value(key: str, value: Any, *, secret_fields: set[str] | None = None) -> Any:
    """Redact one key/value pair. `secret_fields` = tool-schema declared secrets."""
    if secret_fields and key in secret_fields:
        return REDACTED
    if is_secret_field(key):
        return REDACTED
    return redact_any(value, secret_fields=secret_fields)


def redact_any(value: Any, *, secret_fields: set[str] | None = None) -> Any:
    return _redact_any(value, secret_fields=secret_fields, depth=0)


def _redact_any(value: Any, *, secret_fields: set[str] | None, depth: int) -> Any:
    if isinstance(value, dict):
        return {
            str(k): redact_value(str(k), v, secret_fields=secret_fields)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_any(v, secret_fields=secret_fields) for v in value]
    if isinstance(value, str):
        return _redact_text(value, secret_fields=secret_fields, depth=depth)
    return value


def preview(value: Any, limit: int = 400, *, secret_fields: set[str] | None = None) -> str:
    """Redacted, truncated string preview for trace storage."""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        # 序列化失败时也只能回退到**已打码**的 cleaned：普通 dict 的 str() 是单引号的
        # Python repr（不是 JSON），拿原 value 去 str() 再走 redact_text 认不出字段结构。
        cleaned = redact_any(value, secret_fields=secret_fields)
        try:
            text = json.dumps(cleaned, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(cleaned)
    text = redact_text(text, secret_fields=secret_fields)
    return text if len(text) <= limit else text[:limit] + "…"


def sanitize_error_text(text: str | None, *, limit: int = 200) -> str:
    """错误出口统一语义：先打码、再截断（契约 3）。

    以前散落的「str(exc)[:N]」是先截断后落事件/落库：一个排在消息末尾的注册
    密钥会在截断后只剩前缀（打码函数再也识别不到它）。错误文本的出口语义
    只有一条 —— 先全量替换已知密钥与敏感字段值，再截断；截断后的文本仍
    再过一次 redact_text（防御：截断点切进 key=value 模式时 INLINE 模式照样拦）。
    """
    if not text:
        return ""
    cleaned = redact_text(str(text))
    if limit and len(cleaned) > limit:
        cleaned = cleaned[:limit]
        cleaned = redact_text(cleaned)
    return cleaned

def assert_clean(payload: Any, secrets: list[str]) -> None:
    """Test/guard helper: raise if any raw secret leaks into the payload."""
    blob = payload if isinstance(payload, str) else str(payload)
    for s in secrets:
        if s and s in blob:
            raise AssertionError(f"secret leaked into trace payload: {s[:4]}…")

# ---------- 日志路径：密钥同样不许出现 ----------
#
# trace / 工具历史走的是 redact_any / redact_text；日志是另一条独立出口，
# 以前谁都没管它。这里用 LogRecord 工厂做全局兜底：任何 logger 打出来的
# 记录，在**进入任何 handler 之前**先过一遍打码。
#
# 为什么不是给 root logger 加 Filter：Filter 只作用于「直接打在它身上」的记录，
# 子 logger 向上传的记录不会经过 root 的 filter（只会经过 handler 的）。

_factory_lock = threading.Lock()
_log_redaction_installed = False
_previous_factory = None


# %-格式指令（含宽度/精度/长度修饰与 %%）。只用来数「模板里的占位符有没有被动过」，
# 不做格式化本身。
_PERCENT_DIRECTIVE = re.compile(
    # 命名占位符 %(name)s 也是 % 模板的一部分：少了它，模板里的 %(api_key)s 被
    # kv 规则吃掉后计数不变，会被误当成安全替换，导致字段名和已脱敏值一起消失。
    r"%(?:\([^)]+\))?[-#0 +]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrsa%]"
)

# 命名 %-指令单独拆出转换类型：只用于「敏感绑定参数的占位符改写」，不匹配位置占位。
# 连续百分号只有最后一个处于奇数位时才开始真正的转换指令；它前面的成对 %%
# 是字面转义，先捕获在 literal 里，改写时原样保留。偶数个（纯字面）不匹配。
_NAMED_PERCENT_DIRECTIVE = re.compile(
    r"(?<!%)(?P<literal>(?:%%)*)%\((?P<param>[^)]+)\)[-#0 +]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?(?P<conversion>[diouxXeEfFgGcrsa%])"
)

# REDACTED 是字符串：%s/%r/%a 可直接格式化它；数值/单字符转换（%d、%.2f、%x、
# %c 等）仍要求数值或单字符，直接换入字符串会 TypeError。
_REDACTED_SAFE_CONVERSIONS = frozenset("sra")


def _percent_directive_count(text: str) -> int:
    return len(_PERCENT_DIRECTIVE.findall(text or ""))


# 日志对象和日志模板共享的递归安全上限。路径身份检测挡住循环引用；深度上限
# 保证极深但无环的输入也会在构造安全副本时停下，而不是等 CPython 的 RecursionError。
_MAX_LOG_DEPTH = 64

# 模板中「明确的敏感字段名 紧跟其对应命名占位符」（中间可有空白和引号）。只用于
# 把该占位符从 mapping 里取的参数标成敏感；不对参数名（value/v）做规则，也不删除模板。
_TEMPLATE_SECRET_PARAM = re.compile(
    r"""(?i)(?<![\w-])['"]?(?P<field>[A-Za-z_][A-Za-z0-9_-]*)['"]?\s*[:=]\s*["']?\s*(?:%%)*"""
    r"""%\((?P<param>[^)]+)\)[-#0 +]*(?:\d+|\*)?(?:\.(?:\d+|\*))?[hlL]?[diouxXeEfFgGcrsa%]"""
)


def _template_secret_params(template: str) -> frozenset[str]:
    """返回日志模板中由明确敏感字段绑定的命名参数名（不改模板也不看参数值）。

    字段与占位符之间只放宽合法的空白及成对书写时的单/双引号（如 token="%(v)s"、
    'api_key': '%(v)s'）；仍要求真正的命名占位符直接跟在明确敏感字段标记之后。
    前导成对 %% 是字面转义而非指令：只有其后仍跟一个真正指令的奇数串才命中
    （如 token=%%%(v).2f），纯字面 token=%%(v)d 不绑定。
    """
    return frozenset(
        match.group("param")
        for match in _TEMPLATE_SECRET_PARAM.finditer(template or "")
        if is_secret_field(match.group("field"))
    )


def _template_safe_for_redacted_args(
    template: str, secret_params: frozenset[str]
) -> str:
    """构造安全模板副本：只把敏感绑定参数的数值型命名占位符改成 %s。

    这些参数在 mapping 中一律被替换成字符串 REDACTED；%(v)d、%(v).2f、%(v)x
    之类的转换仍要求数值，会触发 TypeError 连整条日志都丢掉。改写时把这个
    敏感占位符整体规范为 %(v)s（不 Padding、不截断固定占位内容）；位置占位、
    非敏感字段的类型/宽度/精度、原本就接受字符串的 %s/%r/%a 命名字段，以及
    占位符之前的成对字面 %% 保持原样。
    """
    if not template or not secret_params:
        return template

    def _safe_directive(match: re.Match[str]) -> str:
        if match.group("param") not in secret_params:
            return match.group(0)
        if match.group("conversion") in _REDACTED_SAFE_CONVERSIONS:
            return match.group(0)
        return match.group("literal") + f"%({match.group('param')})s"

    return _NAMED_PERCENT_DIRECTIVE.sub(_safe_directive, template)


def _redact_log_mapping(
    value: dict,
    *,
    secret_params: frozenset[str] = frozenset(),
    _depth: int = 0,
    _seen: set[int] | None = None,
) -> dict:
    """打码一个 dict 形态的日志值：键名命中敏感字段的值整体替换，嵌套值递归。

    **不改 key 名**：%(name)s 按原键查 mapping，改名会让格式化失败。敏感键名的
    整个值一律替换（与 redact_value 同语义，不因类型不是字符串而放行原值）。
    secret_params 来自模板并且只约束这一层的直接键；向子容器递归时不传递，嵌套
    对象只按自身敏感字段名、已登记值与内容规则处理。
    **原地不动调用方对象**：复制容器；当前递归路径上的同一对象再次出现，或嵌套达到
    安全上限时，该位置换成固定占位，不把原始对象交给格式化器。
    """
    if _depth >= _MAX_LOG_DEPTH:
        return REDACTED
    seen = set() if _seen is None else _seen
    ident = id(value)
    if ident in seen:
        return REDACTED
    seen.add(ident)
    try:
        out: dict = {}
        for key, item in value.items():
            if isinstance(key, str) and (key in secret_params or is_secret_field(key)):
                out[key] = REDACTED
            else:
                out[key] = _redact_arg_leaf(
                    item, _depth=_depth + 1, _seen=seen
                )
        return out
    finally:
        seen.remove(ident)


def _redact_arg_leaf(
    value: Any,
    *,
    secret_params: frozenset[str] = frozenset(),
    _depth: int = 0,
    _seen: set[int] | None = None,
) -> Any:
    """按**叶子**打码一个 % 参数或结构化日志正文（含 dict/tuple 容器里的值），并尽量保持类型。

    * str → 打码后的字符串；
    * int / float / bool / None → 原样（uvicorn 的 status_code 之类要靠类型）；
    * dict → 仍是 dict：敏感字段名的值整体替换，嵌套值递归；
    * list / tuple → 保持原容器类型，逐项递归；
    * 其它对象（异常、自定义对象）→ 取其文本形态再打码。这里**确实换了类型**，
      但换成字符串后 %s 的输出与原来完全一致，而 %r/%d 这类用法本来就少见；
      不这样做就没法检查对象内部文本，也就挡不住 'call failed: %s' % exc 这条路。

    secret_params 只用于本次直接处理的 mapping 这一层；向 dict/list/tuple 的
    子项递归时清空，避免把模板只绑定的顶层参数名误套到任意嵌套对象。
    循环检测只记录**当前递归路径**的对象身份并在返回时移除：同一正常子对象出现在
    不同字段不是循环，会各自完整保留。达到 _MAX_LOG_DEPTH 或遇到路径回边时，该位置
    使用固定 REDACTED；结果里没有可被 str()/repr() 再次无限展开的原对象或循环。
    """
    if isinstance(value, str):
        return redact_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, dict):
        return _redact_log_mapping(
            value, secret_params=secret_params, _depth=_depth, _seen=_seen
        )
    if isinstance(value, (list, tuple)):
        if _depth >= _MAX_LOG_DEPTH:
            return REDACTED
        seen = set() if _seen is None else _seen
        ident = id(value)
        if ident in seen:
            return REDACTED
        seen.add(ident)
        try:
            items = [
                _redact_arg_leaf(
                    item, _depth=_depth + 1, _seen=seen
                )
                for item in value
            ]
        finally:
            seen.remove(ident)
        return tuple(items) if isinstance(value, tuple) else items
    try:
        return redact_text(str(value))
    except Exception:  # noqa: BLE001 - 连 str() 都失败的怪对象：不能回退泄露原对象
        return REDACTED


def _redact_log_args(args: Any, *, secret_params: frozenset[str] = frozenset()) -> Any:
    """打码 % 参数，**保持容器形状**：tuple 还是 tuple、dict 还是 dict、长度不变。

    为什么不能像第一版那样「先合成消息再把 args 清空」：uvicorn 的
    AccessFormatter.formatMessage 会 `client_addr, method, full_path, http_version,
    status_code = record.args` **按位置解包**，args=None 直接 TypeError
    （每个 HTTP 请求往 stderr 打一条 traceback，访问日志全丢）。

    secret_params 只作用于 dict 形态 mapping 的顶层键；位置 tuple、单值参数不适用。
    """
    if isinstance(args, dict):
        # 只有 dict 形态的 mapping 顶层键才是模板命名参数的直接绑定层级。
        return _redact_log_mapping(args, secret_params=secret_params)
    if isinstance(args, tuple):
        # 位置参数不承接模板里命名敏感参数的绑定。
        return tuple(_redact_arg_leaf(value) for value in args)
    return _redact_arg_leaf(args)


# 日志量远大于 trace：普通日志不该为了一条「没有任何可疑痕迹」的消息跑五条正则。
# 先做一次廉价的「有没有可能藏着密钥」预筛，命中才走完整打码。
_LOG_HINT = re.compile(
    r"(?i)sk-|pk-|rk-|bearer|://|-----begin|eyj|token|key|secret|password|cookie|authorization"
)


def _redact_log_message(text: str) -> str:
    """日志消息打码：已知密钥 exact match（便宜）+ 命中线索才跑完整规则。"""
    out = _replace_known_secrets(text)
    stripped = out.lstrip()
    if stripped[:1] in ("{", "[") or _LOG_HINT.search(out):
        return _redact_text(out, secret_fields=None, depth=0)
    return out


def _redact_log_record(record: logging.LogRecord) -> logging.LogRecord:
    """把一条日志记录打码（只做本地替换，值不出进程）。

    **不动 record.args 的容器形状**：tuple 还是 tuple、dict 还是 dict、长度与简单类型的
    元素原样保留；dict 与嵌套容器里的敏感字段名同样按字段规则打码。第一版为了避开
    「在模板上误伤 %s」而改成「先合成消息、再 args=None」，结果把 uvicorn 的访问日志
    打成了每个请求一条 TypeError（AccessFormatter 按位置解包 record.args）—— 那是
    一条真实产品缺陷。

    现在的做法是两条互不冲突的规则：

    1. args 按叶子打码（形状不变；容器内的字典按敏感字段名处理）→ 格式化时值已经干净；
    2. msg 模板只有在**%-指令数量不变**时才替换 —— 上一次的坑正是「模板里的
       `token=%s` 被 kv 规则吃掉 %s」，导致 'not all arguments converted'。
       数量变了就保留原模板：这时值仍然由第 1 条挡着，格式化出来的文本是干净的
       （`'token=%s' % ('sk-x',)` → `token=***redacted***`）。

    exc_info 的栈文本与 stack_info 依旧单独打码（它们不经过 msg/args）。
    """
    # 1) % 参数：先取模板中明确的敏感字段↔命名参数绑定，再保持形状按叶子打码。
    # mapping 参数名（value/v）可被任何正常模板的明确敏感标记遮盖；普通绑定、
    # 位置参数和其它 mapping 参数仍保留原类型与值（未登记普通值不靠形状猜）。
    if isinstance(record.msg, str):
        template_params = _template_secret_params(record.msg)
    else:
        template_params = frozenset()
    if record.args:
        record.args = _redact_log_args(record.args, secret_params=template_params)
        # 敏感值已换成字符串 REDACTED：只在安全模板副本上让绑定的数值型命名
        # 占位符改用兼容的 %s，否则 %(v)d / %(v).2f 会格式化失败、整条诊断丢失。
        if isinstance(record.msg, str) and template_params:
            record.msg = _template_safe_for_redacted_args(record.msg, template_params)

    # 2) 消息模板：只在不会动到占位符时替换
    if isinstance(record.msg, str) and record.msg:
        cleaned = _redact_log_message(record.msg)
        if cleaned != record.msg and _percent_directive_count(cleaned) == _percent_directive_count(
            record.msg
        ):
            record.msg = cleaned
    # 3) 结构化正文（dict/list/tuple 直接作为 msg，没有模板占位符）：复用同一
    #    安全递归与敏感字段/已登记值/内容规则，复制而非改写调用方原对象。
    elif isinstance(record.msg, (dict, list, tuple)):
        record.msg = _redact_arg_leaf(record.msg, _seen=set())
    if record.exc_info and not record.exc_text:
        try:
            text = "".join(traceback.format_exception(*record.exc_info))
        except Exception:  # noqa: BLE001 - 拿不到 traceback 不算打码失败
            text = ""
        if text:
            # 先落一份打过码的栈文本：Formatter 看到 exc_text 已经有了就不再自己渲染，
            # 于是 exc_info=True 这条通道也被覆盖（这是「只改 msg/args 的过滤器」的经典漏点）。
            record.exc_text = redact_text(text)
    if record.stack_info:
        # stack_info=True 渲染的是另一段文本（formatStack），同样不经过 msg。
        record.stack_info = redact_text(str(record.stack_info))
    # 已知边界：logger(..., extra={...}) 的字段由 Logger.makeRecord 在工厂返回之后
    # 才写入 record.__dict__，因此不经过 LogRecordFactory；不在本函数的覆盖范围。
    return record


def install_log_redaction() -> bool:
    """装上日志打码（幂等）。返回本次是否真的装上了。"""
    global _log_redaction_installed, _previous_factory
    with _factory_lock:
        if _log_redaction_installed:
            return False
        _previous_factory = logging.getLogRecordFactory()

        def _factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = _previous_factory(*args, **kwargs)
            return _redact_log_record(record)

        logging.setLogRecordFactory(_factory)
        _log_redaction_installed = True
        return True


def log_redaction_installed() -> bool:
    return _log_redaction_installed


# 导入即装：redact 模块本身就是「密钥不出现在持久化/输出路径」的唯一收口，
# 让日志这条路依赖各调用方记得安装，等于默认留了一条漏的路径。
install_log_redaction()
