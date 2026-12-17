"""教务系统网络客户端（data-pipeline 负责实现）。

封装「网瑞达 WebVPN + 正方 jsxsd」首页/本周课表两个 GET 请求，并把页面内容
转交给 :mod:`jwxt_ics.timetable` 解析。协议事实见 SPEC §3：

* 所有请求 ``verify=False``（老式 VPN 证书链不完整），并关闭 urllib3 警告；
* 响应统一按 UTF-8 解码（``errors="replace"``）；
* Cookie 失效时 VPN 会 302 到 ``/login``，跟随重定向后按 SPEC §3.3 规则判 ``AuthError``；
* 任何日志/异常信息都不得包含完整 Cookie。

测试可注入 ``requests.Session`` 或同接口假对象，见 ``session`` 构造参数。
"""

from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass
from datetime import date
from typing import Any
from urllib.parse import urlparse

import requests
import urllib3

from . import config
from .exam import (
    EXAM_TYPE_NAMES,
    ExamParseError,
    ExamQueryOptions,
    ExamSchedule,
    parse_exam_list,
    parse_exam_query,
)
from .timetable import NotInSemesterError as TimetableNotInSemesterError
from .timetable import ParseError as TimetableParseError
from .timetable import WeekTimetable, extract_week_info, monday_of, parse_loadkb

__all__ = [
    "AuthError",
    "DEFAULT_USER_AGENT",
    "HomeInfo",
    "JwxtClient",
    "NetworkError",
    "NotInSemesterError",
]

#: 关闭自签名证书/不安全请求的 urllib3 警告（避免污染控制台输出）。
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

#: 桌面版 Chrome UA（SPEC §3 建议值；部分老系统会按 UA 返回不同页面）。
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

HOME_PATH = "/jsxsd/framework/xsMain_new.jsp"
KB_PATH = "/jsxsd/framework/main_index_loadkb.jsp"
EXAM_QUERY_PATH = "/jsxsd/xsks/xsksap_query"
EXAM_LIST_PATH = "/jsxsd/xsks/xsksap_list"

#: 登录页标记（SPEC §3.3）。
_LOGIN_MARKER = "login-nav-item"
_TABLE_MARKER = 'id="tab1"'
#: 教务系统自身登录页（VPN 会话失效时网关直接返回该页面，不重定向到 /login）：
#: 特征为 <title>登录</title>、账号密码输入框 userAccount、表单动作 LoginToXk。
_JWXT_LOGIN_MARKERS = ("<title>登录</title>", 'id="userAccount"', "用户登录", "LoginToXk")

#: 学生信息块：``<div class="...middletopdwxxtit">学号：</div><div class="...middletopdwxxcont">255010609</div>``
_STUDENT_FIELD_RE = re.compile(
    r'<div[^>]*class="[^"]*middletopdwxxtit[^"]*"[^>]*>(?P<label>.*?)</div>\s*'
    r'<div[^>]*class="[^"]*middletopdwxxcont[^"]*"[^>]*>(?P<value>.*?)</div>',
    re.DOTALL,
)

#: 学生信息标签到 :class:`HomeInfo` 字段的映射。
_STUDENT_LABEL_MAP: dict[str, str] = {
    "学生姓名": "student_name",
    "姓名": "student_name",
    "学生编号": "student_id",
    "学生学号": "student_id",
    "学号": "student_id",
    "所属院系": "college",
    "院系": "college",
    "学院": "college",
    "所在学院": "college",
    "专业名称": "major",
    "专业": "major",
}

_TAG_RE = re.compile(r"<[^>]+>")


class NetworkError(Exception):
    """网络/服务端异常（非 Cookie 问题）。"""


class AuthError(NetworkError):
    """Cookie 未配置、无效或已过期。"""


class NotInSemesterError(NetworkError):
    """目标日期不在教学周历内。"""


@dataclass
class HomeInfo:
    """教务系统首页上的学生信息与当前周次（解析不到的字段留空/``None``）。"""

    student_id: str = ""
    student_name: str = ""
    college: str = ""
    major: str = ""
    week_no: int | None = None
    total_weeks: int | None = None


class JwxtClient:
    """正方 jsxsd 课表接口客户端。

    :param cookie: 浏览器里复制的 Cookie 字符串（``a=b; c=d``）。
    :param base_url: VPN 加密应用前缀地址，默认 :data:`config.DEFAULT_BASE_URL`。
    :param sjms_value: 时间模式值；不传则从首页 ``#sjms`` 提取，失败用默认常量。
    :param timeout: 单次请求超时（秒）。
    :param session: 可选的 ``requests.Session``（或同接口假对象），便于单测注入。
    """

    def __init__(
        self,
        cookie: str,
        base_url: str | None = None,
        sjms_value: str | None = None,
        timeout: float = 25.0,
        session: requests.Session | None = None,
    ) -> None:
        self.cookie = _normalize_cookie_or_empty(cookie)
        self.base_url = ((base_url or config.DEFAULT_BASE_URL) or "").rstrip("/")
        self.timeout = float(timeout)
        self._sjms_value = (sjms_value or "").strip() or None
        self._home_html: str | None = None
        self._closed = False
        self._owns_session = session is None
        self.session: requests.Session = session if session is not None else requests.Session()
        self._setup_session()

    # -- 公开接口 ---------------------------------------------------------

    def fetch_sjms_value(self) -> str:
        """返回首页下拉框里的「时间模式」值；失败返回 :data:`config.DEFAULT_SJMS_VALUE`。"""
        if self._sjms_value:
            return self._sjms_value
        try:
            home_html = self._get_home_html()
        except NetworkError:
            return config.DEFAULT_SJMS_VALUE
        value = _extract_sjms_value(home_html) or config.DEFAULT_SJMS_VALUE
        self._sjms_value = value
        return value

    def fetch_home_info(self) -> HomeInfo:
        """抓取并解析首页的学生信息与当前周次。

        :raises AuthError: Cookie 无效/过期（被重定向到 VPN 登录页）。
        :raises NetworkError: 其它网络错误或 HTTP 错误。
        """
        home_html = self._get_home_html()
        return _parse_home_info(home_html)

    def fetch_week_html(self, rq: date) -> str:
        """抓取 ``rq`` 所在教学周的课表 HTML 片段。

        :param rq: 该周内任意一天（本工具统一传周一；服务端按所在教学周返回整周）。
        :raises AuthError: Cookie 无效/过期。
        :raises NetworkError: 其它网络错误或 HTTP 错误。
        """
        params = {"rq": rq.isoformat(), "sjmsValue": self.fetch_sjms_value()}
        return self._get(KB_PATH, params=params)

    def fetch_week(self, rq: date) -> WeekTimetable:
        """抓取并解析 ``rq`` 所在教学周的课表。

        :raises AuthError: Cookie 无效/过期。
        :raises NotInSemesterError: ``rq`` 不在教学周历内。
        :raises NetworkError: 其它网络错误或页面无法解析。
        """
        html = self.fetch_week_html(rq)
        try:
            return parse_loadkb(html, monday_of(rq))
        except TimetableNotInSemesterError as exc:
            raise NotInSemesterError(str(exc) or "当前日期不在教学周历内") from exc
        except TimetableParseError as exc:
            raise NetworkError(f"课表页面解析失败：{exc}") from exc

    def fetch_exam_options(self) -> ExamQueryOptions:
        """抓取并解析考试查询页的学年学期选项。

        :raises AuthError: Cookie 无效/过期。
        :raises NetworkError: 其它网络错误或页面无法解析。
        """
        html = self._get(EXAM_QUERY_PATH)
        try:
            return parse_exam_query(html)
        except ExamParseError as exc:
            raise NetworkError(f"考试查询页面解析失败：{exc}") from exc

    def fetch_exam_schedule(
        self, semester: str | None = None, exam_type: str | None = None
    ) -> ExamSchedule:
        """抓取并解析考试安排（默认当前学期、全部考试类型）。

        :param semester: 学年学期值（如 ``2026-2027-1``），为空时用查询页选中的学期。
        :param exam_type: 考试类型值（``1``/``2``/``3``），为空表示全部。
        :raises AuthError: Cookie 无效/过期。
        :raises NetworkError: 其它网络错误或页面无法解析。
        """
        try:
            options = parse_exam_query(self._get(EXAM_QUERY_PATH))
        except ExamParseError as exc:
            raise NetworkError(f"考试查询页面解析失败：{exc}") from exc

        chosen = (semester or "").strip() or options.selected_semester
        if not chosen:
            raise NetworkError("考试查询页面中未找到学年学期选项")
        type_code = (exam_type or "").strip()
        type_names = dict(options.exam_types) or dict(EXAM_TYPE_NAMES)
        type_name = type_names.get(type_code, EXAM_TYPE_NAMES.get(type_code, ""))
        semester_name = dict(options.semesters).get(chosen, chosen)
        data = {
            "xnxqid": chosen,
            "xqlb": type_code,
            "xqlbmc": type_name if type_code else "",
            "sxxnxq": options.hidden.get("sxxnxq", ""),
            "dqxnxq": options.hidden.get("dqxnxq", ""),
            "ckbz": options.hidden.get("ckbz", ""),
        }
        html = self._post(EXAM_LIST_PATH, data=data)
        try:
            return parse_exam_list(
                html,
                semester=chosen,
                semester_name=semester_name,
                exam_type=type_code,
                exam_type_name=type_name,
            )
        except ExamParseError as exc:
            raise NetworkError(f"考试安排页面解析失败：{exc}") from exc

    def close(self) -> None:
        """关闭自己创建的 HTTP 会话（注入的 session 由调用方负责关闭）。"""
        if self._closed:
            return
        self._closed = True
        if self._owns_session and hasattr(self.session, "close"):
            try:
                self.session.close()
            except Exception:  # pragma: no cover - 清理失败不应影响调用方
                pass

    def __enter__(self) -> "JwxtClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    # -- 内部实现 ---------------------------------------------------------

    def _setup_session(self) -> None:
        """设置默认请求头与 Cookie（不落日志、不打印）。"""
        headers = getattr(self.session, "headers", None)
        if headers is None:
            self.session.headers = {}  # type: ignore[attr-defined]
            headers = self.session.headers
        headers.update(
            {
                "User-Agent": DEFAULT_USER_AGENT,
                "Referer": f"{self.base_url}/jsxsd/framework/xsMain_new.jsp?t1=1",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
            }
        )
        if self.cookie:
            headers["Cookie"] = self.cookie

    def _get_home_html(self) -> str:
        """抓取首页 HTML（成功后缓存，避免重复请求）。"""
        if self._home_html is None:
            self._home_html = self._get(HOME_PATH, params={"t1": "1"})
        return self._home_html

    def _get(self, path: str, params: dict[str, str] | None = None) -> str:
        """GET ``base_url + path``，统一处理超时/网络错误/登录失效。"""
        url = f"{self.base_url}{path}"
        try:
            response = self.session.get(
                url,
                params=params,
                timeout=self.timeout,
                verify=False,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise NetworkError(f"请求教务系统失败：{exc}") from exc
        except OSError as exc:  # pragma: no cover - 极端网络环境
            raise NetworkError(f"请求教务系统失败：{exc}") from exc

        return self._handle_response(response, path)

    def _post(self, path: str, data: dict[str, str] | None = None) -> str:
        """POST ``base_url + path``，统一处理超时/网络错误/登录失效。"""
        url = f"{self.base_url}{path}"
        try:
            response = self.session.post(
                url,
                data=data,
                timeout=self.timeout,
                verify=False,
                allow_redirects=True,
            )
        except requests.RequestException as exc:
            raise NetworkError(f"请求教务系统失败：{exc}") from exc
        except OSError as exc:  # pragma: no cover - 极端网络环境
            raise NetworkError(f"请求教务系统失败：{exc}") from exc

        return self._handle_response(response, path)

    def _handle_response(self, response: Any, path: str) -> str:
        """统一检查 HTTP 状态与登录页，并返回 UTF-8 文本。"""
        status = int(getattr(response, "status_code", 0) or 0)
        text = _decode_body(response)
        final_url = str(getattr(response, "url", "") or "")
        if status >= 400:
            raise NetworkError(f"服务器返回 HTTP {status}（{path}），请稍后重试")
        if _is_login_page(text, final_url):
            raise AuthError("Cookie 无效或已过期，请重新登录")
        return text


# ---------------------------------------------------------------------------
# 解析辅助（纯函数，便于单测）
# ---------------------------------------------------------------------------


def _normalize_cookie_or_empty(raw: str) -> str:
    """清洗 Cookie 文本；无效/为空时返回空字符串（不抛异常）。"""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    try:
        return config.normalize_cookie(raw)
    except ValueError:
        return ""


def _decode_body(response: requests.Response) -> str:
    """按 UTF-8 解码响应体（SPEC §3：``errors="replace"``）。"""
    content = getattr(response, "content", b"")
    if isinstance(content, str):
        return content
    if not content:
        return ""
    return bytes(content).decode("utf-8", errors="replace")


def _is_login_page(text: str, final_url: str) -> bool:
    """判断响应是否为登录页（VPN 登录页或教务系统自身登录页）。"""
    path = urlparse(final_url).path.rstrip("/")
    if path.endswith("/login"):
        return True
    if _TABLE_MARKER in text:
        # 有课表表格说明已是业务页面，避免误判
        return False
    if _LOGIN_MARKER in text:
        return True
    # VPN 会话失效时网关会直接返回教务系统登录页（无 302），必须按内容识别
    return any(marker in text for marker in _JWXT_LOGIN_MARKERS)


def _extract_sjms_value(home_html: str) -> str:
    """从首页 ``<select id="sjms">`` 提取默认时间模式值。"""
    select_match = re.search(
        r'<select[^>]*\bid="sjms"[^>]*>(.*?)</select>', home_html or "", re.DOTALL | re.IGNORECASE
    )
    if not select_match:
        return ""
    for value in re.findall(r'<option[^>]*\bvalue="([^"]*)"', select_match.group(1), re.IGNORECASE):
        value = value.strip()
        if value:
            return value
    return ""


def _parse_home_info(home_html: str) -> HomeInfo:
    """解析首页学生信息与当前周次；字段缺失时留空。"""
    info = HomeInfo()
    for match in _STUDENT_FIELD_RE.finditer(home_html or ""):
        label = _clean_html_text(match.group("label")).rstrip("：:").strip()
        value = _clean_html_text(match.group("value"))
        attribute = _STUDENT_LABEL_MAP.get(label)
        if attribute and value and not getattr(info, attribute):
            setattr(info, attribute, value)

    week_info = extract_week_info(home_html)
    if week_info is not None:
        info.week_no, info.total_weeks = week_info
    return info


def _clean_html_text(fragment: str) -> str:
    """去掉 HTML 标签与 ``&nbsp;`` 等实体，返回干净文本。"""
    return _html.unescape(_TAG_RE.sub("", fragment or "")).replace("\xa0", " ").strip()
