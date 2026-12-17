"""netclient.py 考试查询相关单元测试（完全离线，注入假 Session）。"""

from __future__ import annotations

import unittest
from datetime import date, time
from typing import Any

from jwxt_ics.netclient import AuthError, JwxtClient, NetworkError

BASE = "https://vpn.syucu.edu.cn/https/test-app-prefix"
QUERY_URL = BASE + "/jsxsd/xsks/xsksap_query"
LIST_URL = BASE + "/jsxsd/xsks/xsksap_list"
FAKE_COOKIE = "wengine_vpn_ticketvpn_syucu_edu_cn=FAKE-TICKET-123; show_vpn=0"

QUERY_HTML = """
<html><body>
<input type="hidden" name="sxxnxq" value="2026-2027-1"/>
<input type="hidden" name="dqxnxq" value="2026-2027-1"/>
<input type="hidden" name="ckbz" value="1"/>
<select id="xnxqid" name="xnxqid">
  <option value="2026-2027-2">2027年春季学期</option>
  <option selected value="2026-2027-1">2026年秋季学期</option>
</select>
<select id="xqlb" name="xqlb">
  <option value="1">期初</option><option value="2">期中</option><option value="3">期末</option>
</select>
</body></html>
"""

LIST_HTML = """
<html><body><table id="dataList">
<tr><th>序号</th><th>校区</th><th>考场校区</th><th>考试场次</th><th>课程编号</th>
<th>课程名称</th><th>授课教师</th><th>考试时间</th><th>考场</th><th>座位号</th>
<th>准考证号</th><th>备注</th><th>操作</th></tr>
<tr><td>1</td><td>主校区</td><td>主校区</td><td>第一场</td><td>10302001</td>
<td>工程热力学</td><td>沈琳</td><td>2026-12-17 17:00~18:30</td>
<td>业精楼B406</td><td></td><td></td><td></td><td><a href="#">备注</a></td></tr>
</table></body></html>
"""


class FakeResponse:
    def __init__(self, text: str, url: str, status_code: int = 200) -> None:
        self.content = text.encode("utf-8")
        self.url = url
        self.status_code = status_code


class FakeSession:
    def __init__(self, responses: list[FakeResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}
        self.closed = False

    def _next(self, method: str, url: str, kwargs: dict[str, Any]) -> FakeResponse:
        self.calls.append({"method": method, "url": url, "kwargs": kwargs})
        if not self._responses:
            raise AssertionError(f"未预期的请求：{method} {url}")
        return self._responses.pop(0)

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._next("GET", url, kwargs)

    def post(self, url: str, **kwargs: Any) -> FakeResponse:
        return self._next("POST", url, kwargs)

    def close(self) -> None:
        self.closed = True


def make_client(session: FakeSession) -> JwxtClient:
    return JwxtClient(FAKE_COOKIE, base_url=BASE, sjms_value="SJMS", session=session)


class ExamFetchTest(unittest.TestCase):
    def test_fetch_exam_schedule_defaults_to_selected_semester(self) -> None:
        session = FakeSession(
            [
                FakeResponse(QUERY_HTML, QUERY_URL),
                FakeResponse(LIST_HTML, LIST_URL),
            ]
        )
        client = make_client(session)
        schedule = client.fetch_exam_schedule()
        self.assertEqual(len(schedule.exams), 1)
        exam = schedule.exams[0]
        self.assertEqual(exam.name, "工程热力学")
        self.assertEqual(exam.exam_date, date(2026, 12, 17))
        self.assertEqual(exam.start, time(17, 0))
        self.assertEqual(exam.end, time(18, 30))
        self.assertEqual(exam.location, "业精楼B406")
        self.assertEqual(schedule.semester, "2026-2027-1")
        self.assertEqual(schedule.semester_name, "2026年秋季学期")
        self.assertEqual(len(session.calls), 2)
        get_call, post_call = session.calls
        self.assertEqual(get_call["method"], "GET")
        self.assertEqual(get_call["url"], QUERY_URL)
        self.assertEqual(post_call["method"], "POST")
        self.assertEqual(post_call["url"], LIST_URL)
        self.assertEqual(
            post_call["kwargs"]["data"],
            {
                "xnxqid": "2026-2027-1",
                "xqlb": "",
                "xqlbmc": "",
                "sxxnxq": "2026-2027-1",
                "dqxnxq": "2026-2027-1",
                "ckbz": "1",
            },
        )

    def test_fetch_exam_schedule_with_explicit_semester_and_type(self) -> None:
        session = FakeSession(
            [
                FakeResponse(QUERY_HTML, QUERY_URL),
                FakeResponse(LIST_HTML, LIST_URL),
            ]
        )
        client = make_client(session)
        schedule = client.fetch_exam_schedule(semester="2026-2027-1", exam_type="3")
        self.assertEqual(schedule.exam_type, "3")
        self.assertEqual(schedule.exam_type_name, "期末")
        data = session.calls[1]["kwargs"]["data"]
        self.assertEqual(data["xnxqid"], "2026-2027-1")
        self.assertEqual(data["xqlb"], "3")
        self.assertEqual(data["xqlbmc"], "期末")

    def test_auth_error_on_query_page(self) -> None:
        session = FakeSession([FakeResponse("login", "https://vpn.syucu.edu.cn/login")])
        client = make_client(session)
        with self.assertRaises(AuthError):
            client.fetch_exam_schedule()

    def test_auth_error_on_list_page(self) -> None:
        session = FakeSession(
            [
                FakeResponse(QUERY_HTML, QUERY_URL),
                FakeResponse("login", "https://vpn.syucu.edu.cn/login"),
            ]
        )
        client = make_client(session)
        with self.assertRaises(AuthError):
            client.fetch_exam_schedule()

    def test_parse_error_becomes_network_error(self) -> None:
        session = FakeSession(
            [
                FakeResponse(QUERY_HTML, QUERY_URL),
                FakeResponse("<html><body>no table</body></html>", LIST_URL),
            ]
        )
        client = make_client(session)
        with self.assertRaises(NetworkError):
            client.fetch_exam_schedule()

    def test_fetch_exam_options(self) -> None:
        session = FakeSession([FakeResponse(QUERY_HTML, QUERY_URL)])
        client = make_client(session)
        options = client.fetch_exam_options()
        self.assertEqual(options.selected_semester, "2026-2027-1")
        self.assertEqual(len(options.semesters), 2)


if __name__ == "__main__":
    unittest.main()
