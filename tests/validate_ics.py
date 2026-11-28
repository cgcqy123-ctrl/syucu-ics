#!/usr/bin/env python3
"""独立 RFC 5545（iCalendar）校验器（QA 专用）。

本文件不 import ``jwxt_ics.ics``，用于对导出的 ``.ics`` 文件做独立验收。
检查项：

1. 文件可按 UTF-8 解码；行尾必须全部为 CRLF（``\\r\\n``），文件须以 CRLF 结尾；
2. 每个物理行（含续行）不超过 75 octets；折叠不得切断 UTF-8 多字节字符；
3. 解折叠后逐逻辑行校验 ``NAME[;PARAM=...]*:VALUE`` 语法，BEGIN/END 严格配对；
4. 顶层必须且只能有一个 VCALENDAR，必需属性齐全；
5. VEVENT 必需 UID / DTSTAMP / DTSTART / DTEND / SUMMARY / DESCRIPTION / STATUS / TRANSP；
   DTSTAMP 为 UTC（...Z），DTSTART/DTEND 带 ``TZID=Asia/Shanghai`` 且可解析、DTEND > DTSTART；
6. UID 全局唯一；TEXT 值转义合法（``\\\\`` ``\\;`` ``\\,`` ``\\n``），
   不得出现未转义的 ``;`` / ``,`` 或控制字符；
7. VTIMEZONE 固定为 Asia/Shanghai（+0800、无 DAYLIGHT）；VALARM 结构合法；
8. 统计事件数，并可用 ``--expect-events`` / ``--expect-range`` 做断言。

用法::

    python tests/validate_ics.py 文件.ics [文件2.ics ...]
    python tests/validate_ics.py --expect-events 14 文件.ics
    python tests/validate_ics.py --expect-range 2026-11-02:2026-11-08 文件.ics
    python tests/validate_ics.py --relaxed 文件.ics   # 只做 RFC 基础检查，放宽项目契约
    python tests/validate_ics.py --selftest           # 运行内置自测

退出码：0=全部通过；1=校验失败/断言不符；2=用法或文件读取错误。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

CRLF = b"\r\n"
MAX_LINE_OCTETS = 75
PROJECT_TZID = "Asia/Shanghai"
PROJECT_TZ_OFFSET = "+0800"

_NAME_RE = re.compile(r"^[A-Za-z0-9-]+$")
_DT_LOCAL_RE = re.compile(r"^(\d{8})T(\d{6})$")
_DT_UTC_RE = re.compile(r"^(\d{8})T(\d{6})Z$")
_TRIGGER_RE = re.compile(
    r"^[+-]?P(?:\d+W)?(?:\d+D)?(?:T(?:\d+H)?(?:\d+M)?(?:\d+S)?)?$"
)
_TZOFFSET_RE = re.compile(r"^[+-]\d{4}$")

#: TEXT 类型属性：需要检查转义合法性（``;`` ``,`` 反斜杠、控制字符）。
_TEXT_PROPS = frozenset(
    {
        "SUMMARY",
        "LOCATION",
        "DESCRIPTION",
        "UID",
        "TZNAME",
        "TZID",
        "X-WR-CALNAME",
        "X-WR-TIMEZONE",
    }
)

#: 项目契约要求的 VCALENDAR 属性（``--relaxed`` 时只要求 VERSION / PRODID）。
_VCALENDAR_REQUIRED = ("VERSION", "PRODID")
_VCALENDAR_PROJECT_REQUIRED = ("CALSCALE", "X-WR-TIMEZONE", "X-WR-CALNAME")

#: 项目契约要求的 VEVENT 属性（``--relaxed`` 时只要求 UID / DTSTAMP / DTSTART）。
_VEVENT_REQUIRED = ("UID", "DTSTAMP", "DTSTART")
_VEVENT_PROJECT_REQUIRED = ("DTEND", "SUMMARY", "DESCRIPTION", "STATUS", "TRANSP")


# ---------------------------------------------------------------------------
# 结果对象
# ---------------------------------------------------------------------------


@dataclass
class ValidationResult:
    """一次校验的完整结果。"""

    source: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    physical_lines: int = 0
    max_line_octets: int = 0
    logical_lines: int = 0
    event_count: int = 0
    alarm_count: int = 0
    timezone_count: int = 0
    uid_count: int = 0
    start_dates: list[date] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """没有错误即视为通过（警告不影响结论）。"""
        return not self.errors

    def summary(self) -> str:
        """返回一行统计信息（中文，供 CLI 输出）。"""
        return (
            f"物理行 {self.physical_lines}（最长 {self.max_line_octets} octets）；"
            f"逻辑行 {self.logical_lines}；VEVENT {self.event_count}；"
            f"VTIMEZONE {self.timezone_count}；VALARM {self.alarm_count}；UID {self.uid_count}"
        )


@dataclass
class Property:
    """解折叠后的一个内容行（属性）。"""

    name: str
    params: dict[str, str]
    value: str
    line_no: int


@dataclass
class Component:
    """一个 iCalendar 组件树节点（BEGIN/END 配对结果）。"""

    name: str
    line_no: int
    props: list[Property] = field(default_factory=list)
    children: list["Component"] = field(default_factory=list)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _split_unquoted(text: str, separator: str) -> list[str]:
    """按 ``separator`` 切分，但忽略双引号内的分隔符（参数值可能被引号包裹）。"""
    parts: list[str] = []
    current: list[str] = []
    in_quotes = False
    for ch in text:
        if ch == '"':
            in_quotes = not in_quotes
            current.append(ch)
        elif ch == separator and not in_quotes:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    parts.append("".join(current))
    return parts


def _find_unquoted_colon(text: str) -> int:
    """返回第一个不在双引号内的 ``:`` 下标；没有则返回 -1。"""
    in_quotes = False
    for index, ch in enumerate(text):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == ":" and not in_quotes:
            return index
    return -1


def _unquote_param_value(value: str) -> str:
    """去掉参数值两侧的双引号（RFC5545 参数值引用形式）。"""
    if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        return value[1:-1]
    return value


def _parse_property_line(line: str, line_no: int) -> tuple[Property | None, list[str]]:
    """解析一条逻辑行，返回 (属性或 None, 错误列表)。"""
    errors: list[str] = []
    colon = _find_unquoted_colon(line)
    if colon < 0:
        return None, [f"逻辑行 {line_no}: 缺少冒号，不是合法的内容行：{line[:60]!r}"]
    head, value = line[:colon], line[colon + 1 :]
    tokens = _split_unquoted(head, ";")
    name = tokens[0].strip()
    if not name:
        return None, [f"逻辑行 {line_no}: 属性名为空"]
    if not _NAME_RE.match(name):
        return None, [f"逻辑行 {line_no}: 非法属性名 {name!r}（只允许字母/数字/连字符）"]
    params: dict[str, str] = {}
    for token in tokens[1:]:
        token = token.strip()
        if not token:
            errors.append(f"逻辑行 {line_no}: {name} 含空参数")
            continue
        if "=" in token:
            key, _, raw_value = token.partition("=")
            key = key.strip()
            if not key or not _NAME_RE.match(key):
                errors.append(f"逻辑行 {line_no}: {name} 含非法参数名 {key!r}")
                continue
            params[key.upper()] = _unquote_param_value(raw_value.strip())
        else:
            if not _NAME_RE.match(token):
                errors.append(f"逻辑行 {line_no}: {name} 含非法参数 {token!r}")
                continue
            params[token.upper()] = ""
    return Property(name=name.upper(), params=params, value=value, line_no=line_no), errors


# ---------------------------------------------------------------------------
# 第一步：解码 + 解折叠
# ---------------------------------------------------------------------------


def _decode_and_unfold(raw: bytes, res: ValidationResult) -> list[str]:
    """校验编码/行尾/物理行长度并解折叠，返回逻辑行列表。"""
    errors = res.errors
    if not raw:
        errors.append("文件为空")
        return []
    if not raw.endswith(CRLF):
        errors.append("文件未以 CRLF 结尾（RFC5545 要求最后一行也是 CRLF）")

    # --- 行尾检查：不允许裸 LF / 裸 CR ---
    bare_cr = 0
    bare_lf = 0
    index = 0
    total = len(raw)
    while index < total:
        byte = raw[index]
        if byte == 0x0D:
            if index + 1 >= total or raw[index + 1] != 0x0A:
                bare_cr += 1
        elif byte == 0x0A:
            if index == 0 or raw[index - 1] != 0x0D:
                bare_lf += 1
        index += 1
    if bare_cr:
        errors.append(f"发现 {bare_cr} 处裸 CR（0x0D）行尾，RFC5545 要求 CRLF")
    if bare_lf:
        errors.append(f"发现 {bare_lf} 处裸 LF（0x0A）行尾，RFC5545 要求 CRLF")

    # --- 物理行检查 ---
    physical = raw.split(CRLF)
    if physical and physical[-1] == b"":
        physical.pop()
    if not physical:
        errors.append("文件解析后没有任何物理行")
        return []
    res.physical_lines = len(physical)
    for number, line_bytes in enumerate(physical, 1):
        length = len(line_bytes)
        if length > res.max_line_octets:
            res.max_line_octets = length
        if length > MAX_LINE_OCTETS:
            errors.append(
                f"物理行 {number} 长度 {length} octets 超过 {MAX_LINE_OCTETS}"
                "（未按 RFC5545 折叠）"
            )
        if not line_bytes:
            errors.append(f"物理行 {number} 为空白行（iCalendar 内容之间不允许空行）")
        try:
            line_bytes.decode("utf-8")
        except UnicodeDecodeError:
            errors.append(f"物理行 {number} 不是完整 UTF-8（折叠切断了多字节字符）")

    # --- 解折叠：以空格/TAB 开头的物理行是上一逻辑行的续行 ---
    logical: list[str] = []
    for number, line_bytes in enumerate(physical, 1):
        text = line_bytes.decode("utf-8", errors="replace")
        if text.startswith((" ", "\t")):
            if logical:
                logical[-1] += text[1:]
            else:
                errors.append(f"物理行 {number} 是续行（以空格/TAB 开头）但前面没有逻辑行")
                logical.append(text[1:])
        else:
            logical.append(text)
    res.logical_lines = len(logical)
    return logical


# ---------------------------------------------------------------------------
# 第二步：解析组件树
# ---------------------------------------------------------------------------


def _parse_components(logical: list[str], res: ValidationResult) -> list[Component]:
    """按 BEGIN/END 构建组件树，返回顶层组件列表。"""
    roots: list[Component] = []
    stack: list[Component] = []
    for line_no, line in enumerate(logical, 1):
        if not line.strip():
            res.errors.append(f"逻辑行 {line_no}: 空白逻辑行")
            continue
        prop, prop_errors = _parse_property_line(line, line_no)
        if prop_errors:
            res.errors.extend(prop_errors)
        if prop is None:
            continue
        if prop.name == "BEGIN":
            comp_name = prop.value.strip().upper()
            if not comp_name:
                res.errors.append(f"逻辑行 {line_no}: BEGIN 缺少组件名")
                continue
            component = Component(name=comp_name, line_no=line_no)
            if stack:
                stack[-1].children.append(component)
            else:
                roots.append(component)
            stack.append(component)
        elif prop.name == "END":
            comp_name = prop.value.strip().upper()
            if not stack:
                res.errors.append(f"逻辑行 {line_no}: END:{comp_name} 没有对应的 BEGIN")
                continue
            top = stack.pop()
            if top.name != comp_name:
                res.errors.append(
                    f"逻辑行 {line_no}: END:{comp_name} 与最近未闭合的 BEGIN:{top.name}"
                    f"（逻辑行 {top.line_no}）不配对"
                )
        else:
            if not stack:
                res.errors.append(
                    f"逻辑行 {line_no}: 属性 {prop.name} 出现在任何组件（BEGIN/END）之外"
                )
            else:
                stack[-1].props.append(prop)
    for component in stack:
        res.errors.append(
            f"逻辑行 {component.line_no}: BEGIN:{component.name} 到文件结束都没有 END 闭合"
        )
    return roots


# ---------------------------------------------------------------------------
# 第三步：语义检查
# ---------------------------------------------------------------------------


def _props(component: Component, name: str) -> list[Property]:
    return [p for p in component.props if p.name == name]


def _one(component: Component, name: str) -> Property | None:
    matches = _props(component, name)
    return matches[0] if matches else None


def _require_props(
    component: Component, names: tuple[str, ...], res: ValidationResult
) -> None:
    for name in names:
        if _one(component, name) is None:
            res.errors.append(
                f"逻辑行 {component.line_no}: {component.name} 缺少必需属性 {name}"
            )


def _check_duplicate_props(component: Component, names: tuple[str, ...], res: ValidationResult) -> None:
    for name in names:
        if len(_props(component, name)) > 1:
            res.errors.append(f"{component.name} 属性 {name} 重复出现")


def _check_control_chars(prop: Property, res: ValidationResult) -> None:
    for ch in prop.value:
        if ch < " " or ch == "\x7f":
            res.errors.append(
                f"逻辑行 {prop.line_no}: {prop.name} 值含非法控制字符 U+{ord(ch):04X}"
            )
            return


def _check_text_escapes(prop: Property, res: ValidationResult) -> None:
    """校验 TEXT 类型值的转义：反斜杠只能组成 \\\\ \\; \\, \\n \\N，; 与 , 必须转义。"""
    value = prop.value
    index = 0
    while index < len(value):
        ch = value[index]
        if ch == "\\":
            if index + 1 >= len(value):
                res.errors.append(
                    f"逻辑行 {prop.line_no}: {prop.name} 值以孤立反斜杠结尾（转义不完整）"
                )
                return
            escaped = value[index + 1]
            if escaped not in "\\;,nN":
                res.errors.append(
                    f"逻辑行 {prop.line_no}: {prop.name} 值含非法转义 "
                    f"\\{escaped}（只允许 \\\\ \\; \\, \\n \\N）"
                )
            index += 2
            continue
        if ch in ";,":
            res.errors.append(
                f"逻辑行 {prop.line_no}: {prop.name} 值含未转义的 {ch!r}"
                f"（TEXT 中必须写成 \\{ch}）"
            )
        index += 1


def _check_property_value(prop: Property, res: ValidationResult) -> None:
    _check_control_chars(prop, res)
    if prop.name in _TEXT_PROPS:
        _check_text_escapes(prop, res)


def _parse_dt_value(
    prop: Property,
    res: ValidationResult,
    *,
    relaxed: bool,
    require_tzid: bool,
    tzids: set[str],
) -> datetime | None:
    """解析 DTSTART/DTEND，返回带时区的 datetime；``require_tzid`` 表达项目契约。"""
    tzid = prop.params.get("TZID")
    if require_tzid and not relaxed:
        if not tzid:
            res.errors.append(
                f"逻辑行 {prop.line_no}: {prop.name} 缺少 TZID={PROJECT_TZID} 参数"
            )
        elif tzid != PROJECT_TZID:
            res.errors.append(
                f"逻辑行 {prop.line_no}: {prop.name} 的 TZID={tzid!r}，项目要求 "
                f"TZID={PROJECT_TZID}"
            )
        elif tzids and tzid not in tzids:
            res.errors.append(
                f"逻辑行 {prop.line_no}: {prop.name} 使用了 TZID={tzid}，"
                "但 VCALENDAR 中没有对应的 VTIMEZONE 定义"
            )
    match_local = _DT_LOCAL_RE.match(prop.value)
    match_utc = _DT_UTC_RE.match(prop.value)
    if match_local is None and match_utc is None:
        res.errors.append(
            f"逻辑行 {prop.line_no}: {prop.name} 值 {prop.value!r} 不是可解析的"
            " iCalendar 时间（期望 YYYYMMDDTHHMMSS 或 YYYYMMDDTHHMMSSZ）"
        )
        return None
    raw_value = prop.value
    try:
        if match_utc is not None:
            if tzid:
                res.errors.append(
                    f"逻辑行 {prop.line_no}: {prop.name} 带 TZID 时值不能以 Z 结尾"
                )
            parsed = datetime.strptime(raw_value, "%Y%m%dT%H%M%SZ")
            return parsed.replace(tzinfo=timezone.utc)
        parsed = datetime.strptime(raw_value, "%Y%m%dT%H%M%S")
        if tzid == PROJECT_TZID:
            return parsed.replace(tzinfo=timezone(timedelta(hours=8)))
        return parsed
    except ValueError:
        res.errors.append(
            f"逻辑行 {prop.line_no}: {prop.name} 值 {raw_value!r} 不是合法日期时间"
        )
        return None


def _check_dtstamp(prop: Property, res: ValidationResult, *, relaxed: bool) -> None:
    value = prop.value.strip()
    if relaxed:
        if _DT_LOCAL_RE.match(value) or _DT_UTC_RE.match(value):
            return
        res.errors.append(
            f"逻辑行 {prop.line_no}: DTSTAMP 值 {value!r} 无法解析"
        )
        return
    if not _DT_UTC_RE.match(value):
        res.errors.append(
            f"逻辑行 {prop.line_no}: DTSTAMP 必须是 UTC 时间（YYYYMMDDTHHMMSSZ），"
            f"实际为 {value!r}"
        )
        return
    try:
        datetime.strptime(value, "%Y%m%dT%H%M%SZ")
    except ValueError:
        res.errors.append(f"逻辑行 {prop.line_no}: DTSTAMP 值 {value!r} 不是合法日期时间")


def _validate_valarm(alarm: Component, res: ValidationResult, *, relaxed: bool) -> None:
    res.alarm_count += 1
    _require_props(alarm, ("ACTION", "TRIGGER"), res)
    action = _one(alarm, "ACTION")
    if action is not None and action.value.strip().upper() == "DISPLAY":
        _require_props(alarm, ("DESCRIPTION",), res)
    trigger = _one(alarm, "TRIGGER")
    if trigger is not None:
        value = trigger.value.strip()
        if not _TRIGGER_RE.match(value) or value.lstrip("+-") == "P":
            res.errors.append(
                f"逻辑行 {trigger.line_no}: TRIGGER 值 {value!r} 不是合法的"
                " 持续时间（如 -PT15M）"
            )
    for child in alarm.children:
        res.errors.append(
            f"逻辑行 {child.line_no}: VALARM 中不允许出现子组件 {child.name}"
        )
    for prop in alarm.props:
        _check_property_value(prop, res)
        if prop.name == "DESCRIPTION" and prop.value == "":
            res.errors.append(
                f"逻辑行 {prop.line_no}: VALARM 的 DESCRIPTION 不能为空"
            )


def _validate_vevent(
    event: Component,
    res: ValidationResult,
    *,
    relaxed: bool,
    tzids: set[str],
) -> str | None:
    """校验单个 VEVENT，返回 UID 文本（若有）。"""
    res.event_count += 1
    required = list(_VEVENT_REQUIRED)
    if not relaxed:
        required.extend(_VEVENT_PROJECT_REQUIRED)
    _require_props(event, tuple(required), res)
    _check_duplicate_props(
        event, ("UID", "DTSTAMP", "DTSTART", "DTEND", "SUMMARY"), res
    )
    for prop in event.props:
        _check_property_value(prop, res)

    uid_text: str | None = None
    uid_prop = _one(event, "UID")
    if uid_prop is not None:
        uid_text = uid_prop.value.strip()
        if not uid_text:
            res.errors.append(f"逻辑行 {uid_prop.line_no}: UID 不能为空")

    summary = _one(event, "SUMMARY")
    if summary is not None and not summary.value.strip():
        res.errors.append(f"逻辑行 {summary.line_no}: SUMMARY 不能为空")
    location = _one(event, "LOCATION")
    if location is not None and not location.value.strip():
        res.errors.append(
            f"逻辑行 {location.line_no}: LOCATION 存在但为空（项目要求空地点直接省略）"
        )

    dtstamp = _one(event, "DTSTAMP")
    if dtstamp is not None:
        _check_dtstamp(dtstamp, res, relaxed=relaxed)

    dtstart = _one(event, "DTSTART")
    dtend = _one(event, "DTEND")
    start_dt: datetime | None = None
    end_dt: datetime | None = None
    if dtstart is not None:
        start_dt = _parse_dt_value(
            dtstart, res, relaxed=relaxed, require_tzid=True, tzids=tzids
        )
        if start_dt is not None:
            res.start_dates.append(start_dt.date())
    if dtend is not None:
        end_dt = _parse_dt_value(dtend, res, relaxed=relaxed, require_tzid=True, tzids=tzids)
    if start_dt is not None and end_dt is not None:
        if (start_dt.tzinfo is None) != (end_dt.tzinfo is None):
            res.errors.append(
                f"{event.name}（逻辑行 {event.line_no}）的 DTSTART 与 DTEND 时区形式不一致"
            )
        elif end_dt <= start_dt:
            res.errors.append(
                f"{event.name}（逻辑行 {event.line_no}）的 DTEND 必须晚于 DTSTART"
            )

    if not relaxed:
        status = _one(event, "STATUS")
        if status is not None and status.value.strip().upper() != "CONFIRMED":
            res.errors.append(
                f"逻辑行 {status.line_no}: STATUS 应为 CONFIRMED，实际 {status.value!r}"
            )
        transp = _one(event, "TRANSP")
        if transp is not None and transp.value.strip().upper() != "OPAQUE":
            res.errors.append(
                f"逻辑行 {transp.line_no}: TRANSP 应为 OPAQUE，实际 {transp.value!r}"
            )

    for child in event.children:
        if child.name == "VALARM":
            _validate_valarm(child, res, relaxed=relaxed)
        else:
            res.errors.append(
                f"逻辑行 {child.line_no}: VEVENT 中不允许出现子组件 {child.name}"
            )
    return uid_text


def _validate_vtimezone(tz: Component, res: ValidationResult, *, relaxed: bool) -> str:
    """校验 VTIMEZONE，返回其 TZID。"""
    res.timezone_count += 1
    tzid_prop = _one(tz, "TZID")
    tzid = tzid_prop.value.strip() if tzid_prop is not None else ""
    if tzid_prop is None:
        res.errors.append(
            f"逻辑行 {tz.line_no}: VTIMEZONE 缺少必需属性 TZID"
        )
    for prop in tz.props:
        _check_property_value(prop, res)
    standard = [c for c in tz.children if c.name == "STANDARD"]
    daylight = [c for c in tz.children if c.name == "DAYLIGHT"]
    for child in tz.children:
        if child.name not in ("STANDARD", "DAYLIGHT"):
            res.errors.append(
                f"逻辑行 {child.line_no}: VTIMEZONE 中出现非法子组件 {child.name}"
            )
    if relaxed:
        if not standard and not daylight:
            res.warnings.append(f"逻辑行 {tz.line_no}: VTIMEZONE 缺少 STANDARD/DAYLIGHT")
        return tzid
    if tzid != PROJECT_TZID:
        res.errors.append(
            f"逻辑行 {tz.line_no}: 项目要求唯一的 VTIMEZONE 为 {PROJECT_TZID}，"
            f"实际 TZID={tzid!r}"
        )
    if not standard:
        res.errors.append(
            f"逻辑行 {tz.line_no}: VTIMEZONE({tzid or '?'}) 缺少 STANDARD 定义"
        )
    if daylight:
        res.warnings.append(
            f"逻辑行 {tz.line_no}: VTIMEZONE 含 DAYLIGHT（Asia/Shanghai 无夏令时，建议删除）"
        )
    for child in standard + daylight:
        _require_props(child, ("DTSTART", "TZOFFSETFROM", "TZOFFSETTO"), res)
        for name in ("TZOFFSETFROM", "TZOFFSETTO"):
            prop = _one(child, name)
            if prop is not None and not _TZOFFSET_RE.match(prop.value.strip()):
                res.errors.append(
                    f"逻辑行 {prop.line_no}: {name} 值 {prop.value!r} 不是 ±HHMM 形式"
                )
        to_prop = _one(child, "TZOFFSETTO")
        if to_prop is not None and to_prop.value.strip() != PROJECT_TZ_OFFSET:
            res.errors.append(
                f"逻辑行 {to_prop.line_no}: TZOFFSETTO 应为 {PROJECT_TZ_OFFSET}，"
                f"实际 {to_prop.value!r}"
            )
        for prop in child.props:
            _check_property_value(prop, res)
        for grandchild in child.children:
            res.errors.append(
                f"逻辑行 {grandchild.line_no}: {child.name} 中不允许出现子组件"
                f" {grandchild.name}"
            )
    return tzid


def _validate_vcalendar(
    vcalendar: Component, res: ValidationResult, *, relaxed: bool
) -> None:
    """校验 VCALENDAR 及其子组件。"""
    required = list(_VCALENDAR_REQUIRED)
    if not relaxed:
        required.extend(_VCALENDAR_PROJECT_REQUIRED)
    _require_props(vcalendar, tuple(required), res)
    _check_duplicate_props(
        vcalendar,
        ("VERSION", "PRODID", "CALSCALE", "X-WR-TIMEZONE", "X-WR-CALNAME"),
        res,
    )
    for prop in vcalendar.props:
        _check_property_value(prop, res)

    version = _one(vcalendar, "VERSION")
    if version is not None and version.value.strip() != "2.0":
        res.errors.append(
            f"逻辑行 {version.line_no}: VERSION 必须为 2.0，实际 {version.value!r}"
        )
    calscale = _one(vcalendar, "CALSCALE")
    if calscale is not None and calscale.value.strip().upper() != "GREGORIAN":
        res.errors.append(
            f"逻辑行 {calscale.line_no}: CALSCALE 应为 GREGORIAN，实际 {calscale.value!r}"
        )
    if not relaxed:
        project_tz = _one(vcalendar, "X-WR-TIMEZONE")
        if project_tz is not None and project_tz.value.strip() != PROJECT_TZID:
            res.errors.append(
                f"逻辑行 {project_tz.line_no}: X-WR-TIMEZONE 应为 {PROJECT_TZID}，"
                f"实际 {project_tz.value!r}"
            )
        calname = _one(vcalendar, "X-WR-CALNAME")
        if calname is not None and not calname.value.strip():
            res.errors.append(f"逻辑行 {calname.line_no}: X-WR-CALNAME 不能为空")

    tzids: set[str] = set()
    for child in vcalendar.children:
        if child.name == "VTIMEZONE":
            tzids.add(_validate_vtimezone(child, res, relaxed=relaxed))
        elif child.name == "VEVENT":
            continue
        else:
            res.errors.append(
                f"逻辑行 {child.line_no}: VCALENDAR 中出现非法子组件 {child.name}"
            )
    if not relaxed and not tzids:
        res.errors.append("VCALENDAR 缺少 VTIMEZONE（项目要求固定 Asia/Shanghai）")
    if not relaxed and len(tzids) > 1:
        res.warnings.append(f"文件含多个 VTIMEZONE：{sorted(tzids)}（项目要求唯一）")

    uids: list[tuple[str, int]] = []
    for child in vcalendar.children:
        if child.name != "VEVENT":
            continue
        uid = _validate_vevent(child, res, relaxed=relaxed, tzids=tzids)
        if uid:
            uids.append((uid, child.line_no))
    res.uid_count = len(uids)
    seen: dict[str, int] = {}
    for uid, line_no in uids:
        if uid in seen:
            res.errors.append(
                f"UID 重复：{uid!r}（逻辑行 {line_no} 与逻辑行 {seen[uid]}）"
            )
        else:
            seen[uid] = line_no


def _validate_tree(
    roots: list[Component], res: ValidationResult, *, relaxed: bool
) -> None:
    """校验顶层结构并逐个 VCALENDAR 做语义检查。"""
    if len(roots) != 1:
        names = ", ".join(c.name for c in roots) or "无"
        res.errors.append(f"顶层必须且只能有一个 VCALENDAR 组件，实际为 {len(roots)} 个（{names}）")
    for component in roots:
        if component.name != "VCALENDAR":
            res.errors.append(
                f"逻辑行 {component.line_no}: 顶层组件 {component.name} 非法（只允许 VCALENDAR）"
            )
    for component in roots:
        if component.name == "VCALENDAR":
            _validate_vcalendar(component, res, relaxed=relaxed)


# ---------------------------------------------------------------------------
# 对外 API
# ---------------------------------------------------------------------------


def validate_ics_bytes(
    raw: bytes, *, source: str = "<bytes>", relaxed: bool = False
) -> ValidationResult:
    """校验 ICS 字节内容，返回 :class:`ValidationResult`（不抛异常）。"""
    res = ValidationResult(source=source)
    logical = _decode_and_unfold(raw, res)
    if logical:
        roots = _parse_components(logical, res)
        _validate_tree(roots, res, relaxed=relaxed)
    return res


def validate_ics_text(
    text: str, *, source: str = "<text>", relaxed: bool = False
) -> ValidationResult:
    """校验 ICS 文本（内部按 UTF-8 编码后校验，CRLF 必须由文本本身携带）。"""
    return validate_ics_bytes(text.encode("utf-8"), source=source, relaxed=relaxed)


def validate_ics_file(
    path: str | Path, *, relaxed: bool = False
) -> ValidationResult:
    """校验一个 .ics 文件。"""
    file_path = Path(path)
    return validate_ics_bytes(
        file_path.read_bytes(), source=str(file_path), relaxed=relaxed
    )


# ---------------------------------------------------------------------------
# 内置自测（不依赖项目其他模块）
# ---------------------------------------------------------------------------


def _fold_line(text: str) -> bytes:
    """把一条逻辑行按 RFC5545 折叠为若干物理行（UTF-8 安全，每行 ≤75 octets）。"""
    data = text.encode("utf-8")
    if len(data) <= MAX_LINE_OCTETS:
        return data
    chunks: list[bytes] = []
    start = 0
    first = True
    while start < len(data):
        limit = MAX_LINE_OCTETS if first else MAX_LINE_OCTETS - 1
        end = start + limit
        if end >= len(data):
            chunk = data[start:]
            chunks.append((b"" if first else b" ") + chunk)
            break
        while end > start and (data[end] & 0xC0) == 0x80:
            end -= 1
        chunk = data[start:end]
        chunks.append((b"" if first else b" ") + chunk)
        first = False
        start = end
    return CRLF.join(chunks)


def _build_valid_ics(
    *,
    summary: str = "TestCourse",
    location: str = "Room101",
    description: str = r"week 11\ncredit 2",
    two_events: bool = False,
    duplicate_uid: bool = False,
    alarm: bool = False,
    include_vtimezone: bool = True,
    no_events: bool = False,
) -> bytes:
    """构造一份符合项目契约的合法 ICS（UTF-8 + CRLF + 折叠），供自测使用。"""
    uid1 = "event-1@jwxt-ics.syucu"
    uid2 = uid1 if duplicate_uid else "event-2@jwxt-ics.syucu"
    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//syucu-jwxt-ics//CN",
        "CALSCALE:GREGORIAN",
        "X-WR-TIMEZONE:Asia/Shanghai",
        "X-WR-CALNAME:课表 第11周 (2026-11-02~11-08)",
    ]
    if include_vtimezone:
        lines += [
            "BEGIN:VTIMEZONE",
            "TZID:Asia/Shanghai",
            "BEGIN:STANDARD",
            "DTSTART:19700101T000000",
            "TZOFFSETFROM:+0800",
            "TZOFFSETTO:+0800",
            "TZNAME:CST",
            "END:STANDARD",
            "END:VTIMEZONE",
        ]

    def append_event(uid: str, day: int, start_hm: str, end_hm: str, title: str) -> None:
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                "DTSTAMP:20261104T120000Z",
                f"DTSTART;TZID=Asia/Shanghai:202611{day:02d}T{start_hm}00",
                f"DTEND;TZID=Asia/Shanghai:202611{day:02d}T{end_hm}00",
                f"SUMMARY:{title}",
                f"LOCATION:{location}",
                f"DESCRIPTION:{description}",
                "STATUS:CONFIRMED",
                "TRANSP:OPAQUE",
            ]
        )
        if alarm:
            lines.extend(
                [
                    "BEGIN:VALARM",
                    "ACTION:DISPLAY",
                    "TRIGGER:-PT15M",
                    "DESCRIPTION:课程提醒",
                    "END:VALARM",
                ]
            )
        lines.append("END:VEVENT")

    if not no_events:
        append_event(uid1, 2, "0830", "1005", summary)
        if two_events:
            append_event(uid2, 3, "1025", "1200", "TestCourse2")
    lines.append("END:VCALENDAR")
    return b"".join(_fold_line(line) + CRLF for line in lines)


def run_selftest(*, verbose: bool = False) -> list[str]:
    """运行校验器内置自测；返回失败项描述列表（空列表表示全部通过）。"""
    failures: list[str] = []

    def check(name: str, passed: bool, detail: str = "") -> None:
        if not passed:
            failures.append(name + (f"（{detail}）" if detail else ""))
        if verbose:
            shown = f"  {detail}" if (detail and not passed) else ""
            print(("PASS  " if passed else "FAIL  ") + name + shown)

    def expect_ok(name: str, raw: bytes, *, relaxed: bool = False) -> None:
        result = validate_ics_bytes(raw, source=name, relaxed=relaxed)
        check(name, result.ok, "；".join(result.errors[:3]))

    def expect_fail(
        name: str, raw: bytes, *, keyword: str | None = None, relaxed: bool = False
    ) -> None:
        result = validate_ics_bytes(raw, source=name, relaxed=relaxed)
        if result.ok:
            check(name, False, "未检出任何错误")
            return
        if keyword is not None and not any(keyword in error for error in result.errors):
            check(name, False, f"错误未含关键字 {keyword!r}")
            return
        check(name, True)

    valid = _build_valid_ics()
    expect_ok("合法 ICS（含中文、CRLF、折叠）应通过", valid)
    expect_ok("合法 ICS 带 VALARM 应通过", _build_valid_ics(alarm=True))
    expect_ok("宽松模式合法 ICS 应通过", valid, relaxed=True)
    expect_ok("空日历（0 个 VEVENT）作为 RFC 合法文件应通过", _build_valid_ics(no_events=True))

    expect_fail(
        "LF 行尾应检出", valid.replace(CRLF, b"\n"), keyword="裸 LF"
    )
    expect_fail(
        "超长物理行应检出",
        valid.replace(b"SUMMARY:TestCourse", b"SUMMARY:TestCourse" + "课".encode("utf-8") * 30),
        keyword="超过 75",
    )
    expect_fail(
        "多余 END:VEVENT 应检出",
        valid.replace(b"END:VEVENT" + CRLF, b"END:VEVENT" + CRLF + b"END:VEVENT" + CRLF),
        keyword="不配对",
    )
    expect_fail(
        "缺少 PRODID 应检出",
        valid.replace(b"PRODID:-//syucu-jwxt-ics//CN" + CRLF, b""),
        keyword="PRODID",
    )
    expect_fail(
        "缺少 UID 应检出",
        valid.replace(b"UID:event-1@jwxt-ics.syucu" + CRLF, b""),
        keyword="UID",
    )
    expect_fail(
        "UID 重复应检出",
        _build_valid_ics(two_events=True, duplicate_uid=True),
        keyword="UID 重复",
    )
    expect_fail(
        "SUMMARY 未转义逗号应检出",
        valid.replace(b"SUMMARY:TestCourse", b"SUMMARY:Test,Course"),
        keyword="未转义",
    )
    expect_fail(
        "LOCATION 未转义分号应检出",
        valid.replace(b"LOCATION:Room101", b"LOCATION:Room;101"),
        keyword="未转义",
    )
    expect_fail(
        "非法转义 \\x 应检出",
        valid.replace(b"SUMMARY:TestCourse", b"SUMMARY:Test\\xCourse"),
        keyword="非法转义",
    )
    expect_fail(
        "DTSTART 缺少 TZID 应检出",
        valid.replace(b"DTSTART;TZID=Asia/Shanghai:", b"DTSTART:"),
        keyword="TZID",
    )
    expect_ok(
        "DTSTART/DTEND 缺少 TZID 在 --relaxed 下允许",
        valid.replace(b";TZID=Asia/Shanghai:", b":"),
        relaxed=True,
    )
    expect_fail(
        "DTEND 等于 DTSTART 应检出",
        valid.replace(b"DTEND;TZID=Asia/Shanghai:20261102T100500", b"DTEND;TZID=Asia/Shanghai:20261102T083000"),
        keyword="DTEND 必须晚于 DTSTART",
    )
    expect_fail(
        "DTSTAMP 非 UTC 应检出",
        valid.replace(b"DTSTAMP:20261104T120000Z", b"DTSTAMP:20261104T120000"),
        keyword="UTC",
    )
    expect_fail(
        "缺少 VTIMEZONE 而使用 TZID 应检出",
        _build_valid_ics(include_vtimezone=False),
        keyword="VTIMEZONE",
    )
    expect_ok(
        "缺少 VTIMEZONE 在 --relaxed 下允许",
        _build_valid_ics(include_vtimezone=False),
        relaxed=True,
    )
    chinese_valid = _build_valid_ics(
        summary="数学建模与创新（含特殊字符：逗号\\, 分号\\; 反斜杠\\\\ 换行\\n）",
        location="业精楼B106",
        description="第11周 星期一 第1-2节\\n学分：2 属性：必修",
    )
    expect_ok("含转义特殊字符的长中文 ICS 应通过", chinese_valid)
    split_bytes = chinese_valid.replace("课".encode("utf-8"), b"\xe8" + CRLF + b" \xaf\xbe", 1)
    expect_fail(
        "折叠切断 UTF-8 多字节字符应检出",
        split_bytes,
        keyword="不是完整 UTF-8",
    )
    expect_fail(
        "缺少结尾 CRLF 应检出", valid[:-2], keyword="CRLF 结尾"
    )
    expect_fail(
        "缺少 END:VCALENDAR 应检出",
        valid.replace(b"END:VCALENDAR" + CRLF, b""),
        keyword="没有 END",
    )
    if verbose:
        total = 6 + 16
        print(f"\n自测结果：{total - len(failures)}/{total} 通过")
    return failures


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _configure_stdio() -> None:
    """管道/重定向输出统一 UTF-8，避免 Windows cp936 控制台编码问题。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            if not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


def _parse_range(value: str) -> tuple[date, date]:
    parts = value.split(":")
    if len(parts) != 2:
        raise ValueError("--expect-range 格式应为 YYYY-MM-DD:YYYY-MM-DD")
    return date.fromisoformat(parts[0].strip()), date.fromisoformat(parts[1].strip())


def _check_expectations(
    result: ValidationResult,
    *,
    expect_events: int | None,
    expect_range: tuple[date, date] | None,
) -> list[str]:
    """在结构校验之外检查 --expect-events / --expect-range 断言，返回额外错误。"""
    extra: list[str] = []
    if expect_events is not None and result.event_count != expect_events:
        extra.append(
            f"事件数不符：期望 {expect_events} 个 VEVENT，实际 {result.event_count} 个"
        )
    if expect_range is not None:
        start, end = expect_range
        bad = [d for d in result.start_dates if not (start <= d <= end)]
        if bad:
            extra.append(
                f"有 {len(bad)} 个事件的 DTSTART 日期超出 {start}~{end}："
                f"{sorted({str(d) for d in bad})[:5]}"
            )
        if result.event_count == 0:
            extra.append("期望日期范围内有课程事件，但文件中没有 VEVENT")
    return extra


def _validate_one(
    path: Path,
    *,
    relaxed: bool,
    expect_events: int | None,
    expect_range: tuple[date, date] | None,
) -> tuple[ValidationResult, list[str]]:
    """校验单个文件，返回 (结果, 追加的断言错误)。"""
    result = validate_ics_bytes(path.read_bytes(), source=str(path), relaxed=relaxed)
    extra = _check_expectations(
        result, expect_events=expect_events, expect_range=expect_range
    )
    return result, extra


def main(argv: list[str] | None = None) -> int:
    """CLI 入口：返回退出码（0=通过，1=校验失败，2=用法/文件错误）。"""
    _configure_stdio()
    parser = argparse.ArgumentParser(
        description="独立 RFC5545 ICS 校验器（QA 验收用，不依赖 jwxt_ics 包）"
    )
    parser.add_argument("files", nargs="*", help="待校验的 .ics 文件")
    parser.add_argument("--selftest", action="store_true", help="运行内置自测")
    parser.add_argument(
        "--relaxed", action="store_true", help="只做 RFC 基础检查，放宽项目契约"
    )
    parser.add_argument(
        "--expect-events", type=int, default=None, help="断言 VEVENT 数量（如 14）"
    )
    parser.add_argument(
        "--expect-range",
        default=None,
        metavar="YYYY-MM-DD:YYYY-MM-DD",
        help="断言所有事件 DTSTART 日期都在给定范围内",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    args = parser.parse_args(argv)

    if args.selftest:
        failures = run_selftest(verbose=not args.json)
        if args.json:
            print(json.dumps({"selftest": {"passed": not failures, "failures": failures}}, ensure_ascii=False))
        elif not failures:
            print("自测全部通过。")
        else:
            print("自测存在失败项：")
            for item in failures:
                print(f"  - {item}")
        return 0 if not failures else 1

    if not args.files:
        parser.print_usage()
        print("错误：请指定至少一个 .ics 文件，或使用 --selftest。", file=sys.stderr)
        return 2

    expect_range: tuple[date, date] | None = None
    if args.expect_range is not None:
        try:
            expect_range = _parse_range(args.expect_range)
        except ValueError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

    file_errors = 0
    failed = 0
    json_items: list[dict[str, object]] = []
    for number, raw_path in enumerate(args.files, 1):
        path = Path(raw_path)
        print(f"[{number}/{len(args.files)}] {path}")
        if not path.is_file():
            print("  结果: 错误（文件不存在或不是普通文件）")
            file_errors += 1
            continue
        try:
            result, extra = _validate_one(
                path,
                relaxed=args.relaxed,
                expect_events=args.expect_events,
                expect_range=expect_range,
            )
        except OSError as exc:
            print(f"  结果: 错误（读取失败：{exc}）")
            file_errors += 1
            continue
        problems = result.errors + extra
        print(f"  统计: {result.summary()}")
        for warning in result.warnings:
            print(f"  [警告] {warning}")
        for problem in problems:
            print(f"  [错误] {problem}")
        print("  结果: " + ("通过" if not problems else f"失败（{len(problems)} 项错误）"))
        if problems:
            failed += 1
        json_items.append(
            {
                "file": str(path),
                "ok": not problems,
                "errors": problems,
                "warnings": result.warnings,
                "event_count": result.event_count,
                "uid_count": result.uid_count,
                "physical_lines": result.physical_lines,
                "max_line_octets": result.max_line_octets,
                "start_dates": [d.isoformat() for d in result.start_dates],
            }
        )
    if args.json:
        print(json.dumps({"files": json_items}, ensure_ascii=False))
    if file_errors:
        return 2
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
