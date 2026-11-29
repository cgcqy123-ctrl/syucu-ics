"""独立验收测试（QA 编写）。

设计原则：
1. **独立 oracle**：所有期望值由 QA 独立阅读 ``SPEC.md`` 与 ``fixtures/`` 原始 HTML 得出，
   不参考实现方的测试或代码。
2. **离线**：不依赖真实网络；真实 cookie/服务的 live 用例仅在 ``JWXT_LIVE=1`` 时运行。
3. **不落临时目录**：DSH 沙箱下 ``%TEMP%`` 不可写，临时文件统一放项目内
   ``.data/test-tmp/``。
4. **未就绪自动跳过**：队友模块仍是 stub（抛 ``NotImplementedError``）时相关用例
   ``skipTest`` 并说明原因；模块实现后自动启用。每个模块是否已实现的探测在用例内
   进行（``setUp`` 调用 ``self.skipTest``），避免并行开发期间 import 竞态。

覆盖：fixtures oracle / 数据模型 / 配置 / ICS 独立校验 / 解析 / ICS 生成 /
网络客户端（FakeSession 离线）/ Web 服务端到端（FakeClient）/ CLI（需真实 cookie）/
QR 链路（mock，待补齐）/ 队友单测套件执行。
"""

from __future__ import annotations

import ast
import contextlib
import functools
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time as time_module
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES = PROJECT_ROOT / "fixtures"
TMP_ROOT = PROJECT_ROOT / ".data" / "test-tmp"

#: Asia/Shanghai 固定偏移（不用 zoneinfo，避免 Windows 缺 tzdata）
CST = timezone(timedelta(hours=8))

# ---------------------------------------------------------------------------
# 独立加载 tests/validate_ics.py（独立 ICS 校验器，不 import jwxt_ics.ics）
# ---------------------------------------------------------------------------

_VALIDATOR_SPEC = importlib.util.spec_from_file_location(
    "qa_validate_ics", Path(__file__).resolve().parent / "validate_ics.py"
)
assert _VALIDATOR_SPEC is not None and _VALIDATOR_SPEC.loader is not None
# 先注册到 sys.modules 再 exec：dataclasses 解析字符串注解时需要能查到模块
validate_ics = importlib.util.module_from_spec(_VALIDATOR_SPEC)
sys.modules["qa_validate_ics"] = validate_ics
_VALIDATOR_SPEC.loader.exec_module(validate_ics)

# ---------------------------------------------------------------------------
# 独立 oracle：fixtures 文件名与常量
# ---------------------------------------------------------------------------

FIX_WEEK11 = "loadkb_week11_2026-11-02.html"
FIX_WEEK10 = "loadkb_week10_2026-10-26.html"
FIX_WEEK12 = "loadkb_week12_2026-11-09.html"
# 文件名写 week17，但 HTML 自述「第18周」；QA 独立 oracle 以 HTML 自述为准（SPEC §5.3 疑似笔误）
FIX_WEEK18 = "loadkb_week17_2026-12-21.html"
FIX_OUT_OF_SEMESTER = "loadkb_out_of_semester_2027-01-15.html"
FIX_LOGIN = "loadkb_login_page_invalid.html"
FIX_XSMAIN = "xsMain_new_2026-11-04.html"

WEEK11_MONDAY = date(2026, 11, 2)
WEEK10_MONDAY = date(2026, 10, 26)
WEEK12_MONDAY = date(2026, 11, 9)
WEEK18_MONDAY = date(2026, 12, 21)
OUT_OF_SEMESTER_DATE = date(2027, 1, 15)

SJMS_VALUE = "ADD87381B10E4DCF998AF5598C5BFA08"
STUDENT_EXPECTED = {
    "student_id": "255010609",
    "student_name": "佟禹泽",
    "college": "机械工程学院",
    "major": "机械设计制造及其自动化",
}

#: 每行节次与起止时间（fixtures 中 6 行的行首信息，week10/11/12 一致）
ROW_TIMES: tuple[tuple[tuple[int, ...], time, time], ...] = (
    ((1, 2), time(8, 30), time(10, 5)),
    ((3, 4), time(10, 25), time(12, 0)),
    ((5, 6), time(13, 0), time(14, 35)),
    ((7, 8), time(14, 45), time(16, 20)),
    ((9, 10), time(16, 40), time(18, 20)),
    ((11, 12), time(18, 30), time(20, 10)),
)

#: week11 独立 oracle：14 条 CourseSlot（按 (day, 首个节次) 排序）
#: 字段：day, name, location, periods, start, end, attr, credit, groups
WEEK11_EXPECTED = (
    (1, "机电认知实训", "机电工程实训中心-五轴加工中心实训区", (1, 2, 3, 4, 5, 6, 7, 8),
     time(8, 30), time(16, 20), "必修", "1", ""),
    (1, "工程热力学", "业精楼B405", (9, 10), time(16, 40), time(18, 20), "必修", "1.5", ""),
    (2, "机械工程材料", "业精楼D110", (1, 2), time(8, 30), time(10, 5), "必修", "1.5", ""),
    (2, "体育(3)（分组13-瑜伽）", "瑜伽馆（音乐厅二楼）", (3, 4),
     time(10, 25), time(12, 0), "必修", "1", "分组13-瑜伽"),
    (3, "马克思主义基本原理", "业精楼A403", (3, 4), time(10, 25), time(12, 0), "必修", "3", ""),
    (3, "机械原理", "业精楼B405", (7, 8), time(14, 45), time(16, 20), "必修", "2.5", ""),
    (3, "高级编程语言（分组01-2班）", "求真楼407 公共机房（五）", (9, 10),
     time(16, 40), time(18, 20), "任选", "1.5", "分组01-2班"),
    (4, "大学英语1(3)（分组08-C）", "业精楼C309", (1, 2),
     time(8, 30), time(10, 5), "必修", "3", "分组08-C"),
    (4, "电工与电子技术", "业精楼中502", (3, 4), time(10, 25), time(12, 0), "必修", "3.5", ""),
    (4, "创业基础", "业精楼B406", (9, 10), time(16, 40), time(18, 20), "必修", "2", ""),
    (5, "物理实验I", "科技楼310", (1, 2), time(8, 30), time(10, 5), "必修", "1", ""),
    (5, "大学英语1(3)（分组08-C）", "求真楼201 语言实验室（一）", (3, 4),
     time(10, 25), time(12, 0), "必修", "3", "分组08-C"),
    (5, "形势与政策", "业精楼A403", (5, 6), time(13, 0), time(14, 35), "必修", "2", ""),
    (5, "数学建模与创新", "业精楼B106", (7, 8), time(14, 45), time(16, 20), "必修", "2", ""),
)

#: week10 独立 oracle：合并后 17 条（原始 20 个 <p>，机电认知实训重复 4 次合并为 1）
WEEK10_EXPECTED = (
    (1, "机电认知实训", "业精楼1-3B实验室", (1, 2, 3, 4, 5, 6, 7, 8),
     time(8, 30), time(16, 20), "必修", "1", ""),
    (1, "工程热力学", "业精楼B405", (9, 10), time(16, 40), time(18, 20), "必修", "1.5", ""),
    (2, "机械工程材料", "业精楼D110", (1, 2), time(8, 30), time(10, 5), "必修", "1.5", ""),
    (2, "体育(3)（分组13-瑜伽）", "瑜伽馆（音乐厅二楼）", (3, 4),
     time(10, 25), time(12, 0), "必修", "1", "分组13-瑜伽"),
    (2, "《庄子》给大学生的心灵成长课", "知行楼214", (9, 10),
     time(16, 40), time(18, 20), "公选", "2", ""),
    (3, "工程力学C", "业精楼C107", (1, 2), time(8, 30), time(10, 5), "必修", "3", ""),
    (3, "马克思主义基本原理", "业精楼A403", (3, 4), time(10, 25), time(12, 0), "必修", "3", ""),
    (3, "机械原理", "业精楼B405", (7, 8), time(14, 45), time(16, 20), "必修", "2.5", ""),
    (3, "高级编程语言（分组01-2班）", "求真楼407 公共机房（五）", (9, 10),
     time(16, 40), time(18, 20), "任选", "1.5", "分组01-2班"),
    (4, "大学英语1(3)（分组08-C）", "业精楼C309", (1, 2),
     time(8, 30), time(10, 5), "必修", "3", "分组08-C"),
    (4, "电工与电子技术", "业精楼中502", (3, 4), time(10, 25), time(12, 0), "必修", "3.5", ""),
    (4, "创业基础", "业精楼B406", (9, 10), time(16, 40), time(18, 20), "必修", "2", ""),
    (5, "工程力学C", "业精楼C107", (1, 2), time(8, 30), time(10, 5), "必修", "3", ""),
    (5, "大学英语1(3)（分组08-C）", "求真楼201 语言实验室（一）", (3, 4),
     time(10, 25), time(12, 0), "必修", "3", "分组08-C"),
    (5, "形势与政策", "业精楼A403", (5, 6), time(13, 0), time(14, 35), "必修", "2", ""),
    (5, "数学建模与创新", "业精楼B106", (7, 8), time(14, 45), time(16, 20), "必修", "2", ""),
    (5, "AI的应用与思考", "学勤楼404", (9, 10), time(16, 40), time(18, 20), "公选", "2", ""),
)

#: week12 独立 oracle：14 条（无物理实验，新增 AI 公选；机电地点改为电路板焊接实训区）
WEEK12_EXPECTED = (
    (1, "机电认知实训", "机电工程实训中心-电路板焊接实训区", (1, 2, 3, 4, 5, 6, 7, 8),
     time(8, 30), time(16, 20), "必修", "1", ""),
    (1, "工程热力学", "业精楼B405", (9, 10), time(16, 40), time(18, 20), "必修", "1.5", ""),
    (2, "机械工程材料", "业精楼D110", (1, 2), time(8, 30), time(10, 5), "必修", "1.5", ""),
    (2, "体育(3)（分组13-瑜伽）", "瑜伽馆（音乐厅二楼）", (3, 4),
     time(10, 25), time(12, 0), "必修", "1", "分组13-瑜伽"),
    (3, "马克思主义基本原理", "业精楼A403", (3, 4), time(10, 25), time(12, 0), "必修", "3", ""),
    (3, "机械原理", "业精楼B405", (7, 8), time(14, 45), time(16, 20), "必修", "2.5", ""),
    (3, "高级编程语言（分组01-2班）", "求真楼407 公共机房（五）", (9, 10),
     time(16, 40), time(18, 20), "任选", "1.5", "分组01-2班"),
    (4, "大学英语1(3)（分组08-C）", "业精楼C309", (1, 2),
     time(8, 30), time(10, 5), "必修", "3", "分组08-C"),
    (4, "电工与电子技术", "业精楼中502", (3, 4), time(10, 25), time(12, 0), "必修", "3.5", ""),
    (4, "创业基础", "业精楼B406", (9, 10), time(16, 40), time(18, 20), "必修", "2", ""),
    (5, "大学英语1(3)（分组08-C）", "求真楼201 语言实验室（一）", (3, 4),
     time(10, 25), time(12, 0), "必修", "3", "分组08-C"),
    (5, "形势与政策", "业精楼A403", (5, 6), time(13, 0), time(14, 35), "必修", "2", ""),
    (5, "数学建模与创新", "业精楼B106", (7, 8), time(14, 45), time(16, 20), "必修", "2", ""),
    (5, "AI的应用与思考", "学勤楼404", (9, 10), time(16, 40), time(18, 20), "公选", "2", ""),
)

#: 文件名 week17 的 fixture 自述为第 18 周，仅 1 条课
WEEK18_EXPECTED = (
    (4, "物理实验I", "科技楼308", (1, 2), time(8, 30), time(10, 5), "必修", "1", ""),
)


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8", errors="replace")


def _fixture_available() -> bool:
    """fixtures 是否齐全（缺失时相关用例 skip 并提示）。"""
    required = (
        FIX_WEEK11,
        FIX_WEEK10,
        FIX_WEEK12,
        FIX_WEEK18,
        FIX_OUT_OF_SEMESTER,
        FIX_LOGIN,
        FIX_XSMAIN,
    )
    return all((FIXTURES / name).is_file() for name in required)


def _slot_tuple(slot: object) -> tuple[object, ...]:
    """把 CourseSlot 归一化为可比较元组（含全部字段）。"""
    return (
        slot.day,  # type: ignore[attr-defined]
        slot.name,  # type: ignore[attr-defined]
        slot.location,  # type: ignore[attr-defined]
        tuple(slot.periods),  # type: ignore[attr-defined]
        slot.start,  # type: ignore[attr-defined]
        slot.end,  # type: ignore[attr-defined]
        slot.week_no,  # type: ignore[attr-defined]
        slot.attr,  # type: ignore[attr-defined]
        slot.credit,  # type: ignore[attr-defined]
        slot.groups,  # type: ignore[attr-defined]
    )


def _expected_slot_tuples(
    expected: tuple[tuple[object, ...], ...], week_no: int
) -> list[tuple[object, ...]]:
    """把 oracle 元组补齐 week_no 后排序（与实现输出比较）。"""
    rows = [
        (day, name, location, periods, start, end, week_no, attr, credit, groups)
        for day, name, location, periods, start, end, attr, credit, groups in expected
    ]
    rows.sort(key=lambda row: (row[0], min(row[3])))  # type: ignore[arg-type]
    return rows


def _run_cli(args: list[str], *, timeout: float = 120.0) -> tuple[int, str, str]:
    """以子进程运行项目 CLI / 校验脚本，返回 (退出码, stdout, stderr)，UTF-8 解码。"""
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    process = subprocess.run(
        [sys.executable, *args],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        timeout=timeout,
        env=env,
    )
    return (
        process.returncode,
        process.stdout.decode("utf-8", errors="replace"),
        process.stderr.decode("utf-8", errors="replace"),
    )


def _assert_config_isolated_global(config_module: object) -> None:
    """安全护栏（可被 classmethod / 脚本复用）：禁止写真实 .data/config.json。"""
    path = Path(config_module.config_path()).resolve()  # type: ignore[attr-defined]
    roots = ((TMP_ROOT).resolve(), (PROJECT_ROOT / ".data" / "qa").resolve())
    if not any(path.is_relative_to(root) for root in roots):
        raise AssertionError(
            f"测试可能写真实配置文件（{path}）！必须设置 JWXT_CONFIG 指向 "
            f".data/test-tmp/ 或 .data/qa/ 等隔离目录"
        )


class _ProjectTest(unittest.TestCase):
    """项目验收测试基类：负责临时目录与 fixtures 检查。"""

    #: 允许写配置的隔离目录（任何写配置的用例必须先断言 config_path() 落在其中）
    ISOLATED_CONFIG_ROOTS: tuple[Path, ...] = (
        (TMP_ROOT).resolve(),
        (PROJECT_ROOT / ".data" / "qa").resolve(),
    )

    def setUp(self) -> None:
        super().setUp()
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        if not _fixture_available():
            self.skipTest(f"fixtures 不完整，等待 Lead 提供（{FIXTURES}）")

    def assert_config_isolated(self, config_module: object) -> None:
        """安全护栏：会写配置的测试必须把 JWXT_CONFIG 指向隔离目录，绝不写真实配置。"""
        _assert_config_isolated_global(config_module)

    def case_dir(self, name: str) -> Path:
        """返回本用例专用临时目录（项目内 .data/test-tmp，清理后重建）。"""
        directory = TMP_ROOT / name
        shutil.rmtree(directory, ignore_errors=True)
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def assert_no_cookie_leak(self, text: str, cookie: str) -> None:
        """敏感信息检查：响应/输出中不得出现完整 cookie 值。"""
        if cookie and len(cookie) >= 6:
            self.assertNotIn(cookie, text, "输出/响应中出现了完整 cookie 明文")


# ---------------------------------------------------------------------------
# 模块就绪探测（stub 时自动 skip；探测只做最小调用，不依赖真实网络）
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=None)
def _parser_ready() -> bool:
    try:
        from jwxt_ics.timetable import parse_loadkb
    except Exception:
        return False
    try:
        parse_loadkb(_fixture_text(FIX_WEEK11), WEEK11_MONDAY)
    except NotImplementedError:
        return False
    except Exception:
        return True  # 已实现但行为有 bug → 让正式用例暴露
    return True


@functools.lru_cache(maxsize=None)
def _ics_ready() -> bool:
    try:
        from jwxt_ics.ics import events_from_timetable
        from jwxt_ics.timetable import CourseSlot, WeekTimetable
    except Exception:
        return False
    try:
        tt = WeekTimetable(
            week_no=11,
            total_weeks=20,
            monday=WEEK11_MONDAY,
            courses=[
                CourseSlot(
                    name="探测课程",
                    location="探测地点",
                    day=1,
                    periods=(1, 2),
                    start=time(8, 30),
                    end=time(10, 5),
                    week_no=11,
                )
            ],
        )
        events_from_timetable(tt)
    except NotImplementedError:
        return False
    except Exception:
        return True
    return True


class _ProbeSession:
    """就绪探测用假 session：任何请求都抛错，绝不出网。"""

    headers: dict[str, str] = {}
    verify = False

    def get(self, *_args: object, **_kwargs: object) -> object:
        raise RuntimeError("probe session：不应发生真实网络请求")

    def close(self) -> None:
        return None


@functools.lru_cache(maxsize=None)
def _netclient_ready() -> bool:
    try:
        from jwxt_ics.netclient import JwxtClient
    except Exception:
        return False
    try:
        client = JwxtClient("probe=1", session=_ProbeSession(), timeout=0.5)
    except TypeError:
        return False  # 构造签名与 SPEC 不符（应支持 session= 注入）
    except Exception:
        return True
    try:
        client.fetch_home_info()
    except NotImplementedError:
        return False
    except Exception:
        return True
    finally:
        with contextlib.suppress(Exception):
            client.close()
    return True


def _server_ready() -> bool:
    try:
        from jwxt_ics import server
    except Exception:
        return False
    return hasattr(server, "serve") and hasattr(server, "STATE")


# ---------------------------------------------------------------------------
# 环境与依赖检查（SPEC §2 运行环境；现在即可运行）
# ---------------------------------------------------------------------------


class TestEnvironment(_ProjectTest):
    """运行环境 / 依赖 / 项目约束检查。"""

    def test_python_version_is_312(self) -> None:
        self.assertGreaterEqual(sys.version_info[:2], (3, 12), f"Python 版本过低：{sys.version}")
        self.assertLess(sys.version_info[0], 4)

    def test_required_third_party_dependencies(self) -> None:
        import lxml  # noqa: PLC0415
        import lxml.html  # noqa: PLC0415
        import requests  # noqa: PLC0415
        import websockets  # noqa: PLC0415
        from websockets.sync import client as ws_sync_client  # noqa: PLC0415

        self.assertTrue(hasattr(requests, "Session"))
        self.assertTrue(hasattr(lxml, "html"))
        self.assertTrue(callable(ws_sync_client.connect))

    def test_config_file_exists_but_not_inspected(self) -> None:
        """SPEC §12.1 要求 .data/config.json 已预置；QA 只检查存在性，不读取/打印 cookie。"""
        config_file = PROJECT_ROOT / ".data" / "config.json"
        self.assertTrue(config_file.is_file(), f"缺少预置配置：{config_file}（需先 login 或写入 cookie）")

    def test_only_allowed_third_party_imports(self) -> None:
        """SPEC §2：运行依赖只允许 requests / lxml / websockets / wxPython。

        ``urllib3`` 作为 requests 的传递依赖，SPEC §3 明确要求用
        ``urllib3.disable_warnings()``，因此视为允许项。
        ``wx`` 是 wxPython 的导入名，用于 Windows 原生窗口。
        """
        allowed = {"requests", "lxml", "websockets", "urllib3", "wx"}
        stdlib = set(sys.stdlib_module_names)
        offenders: list[str] = []
        package_dir = PROJECT_ROOT / "jwxt_ics"
        if not package_dir.is_dir():
            self.skipTest("jwxt_ics 包目录尚未创建")
        for path in sorted(package_dir.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError as exc:  # 并行开发中文件可能暂时不完整
                self.skipTest(f"{path.name} 暂不可解析（并行开发中）：{exc}")
            for node in ast.walk(tree):
                modules: list[str] = []
                if isinstance(node, ast.Import):
                    modules = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    modules = [node.module.split(".")[0]]
                for module in modules:
                    if module in stdlib or module in allowed or module in {"jwxt_ics", "__future__"}:
                        continue
                    offenders.append(f"{path.relative_to(PROJECT_ROOT)}: import {module}")
        self.assertEqual(offenders, [], "引入了 SPEC §2 禁止的第三方依赖：\n" + "\n".join(offenders))

    def test_data_dir_writable(self) -> None:
        probe = TMP_ROOT / "probe.txt"
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        self.assertTrue(probe.is_file())
        probe.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# fixtures 原始 HTML 的独立 oracle 自检（证明 oracle 本身正确；现在即可运行）
# ---------------------------------------------------------------------------


class TestFixtureOracle(_ProjectTest):
    """QA 独立从原始 HTML 提取期望值，并验证提取结果（不依赖任何实现）。"""

    def _row_times(self, html: str) -> list[tuple[tuple[int, ...], time, time]]:
        import re  # noqa: PLC0415

        import lxml.html  # noqa: PLC0415

        from datetime import datetime as _datetime

        root = lxml.html.fromstring(html)
        table = root.xpath('//table[@id="tab1"]')[0]
        result: list[tuple[tuple[int, ...], time, time]] = []
        for row in table.xpath(".//tbody/tr"):
            head = row.xpath("./td")[0].text_content()
            period_match = re.search(r"\((\d+)(?:,(\d+))?小节\)", head)
            time_match = re.search(r"(\d{2}:\d{2})-(\d{2}:\d{2})", head)
            assert period_match and time_match, f"行首格式异常：{head!r}"
            periods = tuple(int(value) for value in period_match.groups() if value)
            start = _datetime.strptime(time_match.group(1), "%H:%M").time()
            end = _datetime.strptime(time_match.group(2), "%H:%M").time()
            result.append((periods, start, end))
        return result

    def test_row_time_map(self) -> None:
        for name in (FIX_WEEK11, FIX_WEEK10, FIX_WEEK12, FIX_WEEK18):
            self.assertEqual(
                tuple(self._row_times(_fixture_text(name))), ROW_TIMES, f"{name} 行首时间与 oracle 不一致"
            )

    def test_week11_raw_structure(self) -> None:
        html = _fixture_text(FIX_WEEK11)
        self.assertIn('id="tab1"', html)
        self.assertRegex(html, r"第11周</span>/20周")
        self.assertEqual(html.count("<p title="), 17, "week11 应有 17 个 <p>（14 门课，机电重复 4 次）")
        self.assertIn("机电工程实训中心-五轴加工中心实训区", html)
        self.assertIn("业精楼C309", html)
        self.assertIn("物理实验I", html)
        self.assertIn("科技楼310", html)

    def test_week10_raw_structure(self) -> None:
        html = _fixture_text(FIX_WEEK10)
        self.assertRegex(html, r"第10周</span>/20周")
        self.assertEqual(html.count("<p title="), 20, "week10 应有 20 个 <p>")
        self.assertIn("业精楼1-3B实验室", html)

    def test_week12_raw_structure(self) -> None:
        html = _fixture_text(FIX_WEEK12)
        self.assertRegex(html, r"第12周</span>/20周")
        self.assertEqual(html.count("<p title="), 17)
        self.assertIn("机电工程实训中心-电路板焊接实训区", html)

    def test_week17_fixture_actually_declares_week18(self) -> None:
        """SPEC §5.3 表格写 week_no=17，但 fixture HTML 自述「第18周」——记录该矛盾。"""
        html = _fixture_text(FIX_WEEK18)
        self.assertRegex(html, r"第18周</span>/20周")
        self.assertEqual(html.count("<p title="), 1)
        self.assertIn("科技楼308", html)

    def test_out_of_semester_raw_structure(self) -> None:
        html = _fixture_text(FIX_OUT_OF_SEMESTER)
        self.assertIn('id="tab1"', html)
        self.assertNotRegex(html, r"第(\d+)周</span>/(\d+)周")
        self.assertIn("当前日期不在教学周历内", html)
        import lxml.html  # noqa: PLC0415

        table = lxml.html.fromstring(html).xpath('//table[@id="tab1"]')[0]
        self.assertEqual(table.xpath(".//tbody/tr"), [], "非教学周课表 tbody 应为空")

    def test_login_page_raw_structure(self) -> None:
        html = _fixture_text(FIX_LOGIN)
        self.assertNotIn('id="tab1"', html)
        self.assertIn("login-nav-item", html)

    def test_xsmain_raw_structure(self) -> None:
        import re  # noqa: PLC0415

        html = _fixture_text(FIX_XSMAIN)
        self.assertRegex(html, r"第11周</span>/20周")
        self.assertIn(f'value="{SJMS_VALUE}"', html)
        self.assertIn("默认节次模式", html)
        for label in ("学生姓名", "学生编号", "所属院系", "专业名称"):
            self.assertIn(label, html)
        # fixture 中使用「学生编号」而非 SPEC 示例里的「学号」
        self.assertIn("学生编号：</div><div class=\"middletopdwxxcont\">255010609</div>", html.replace("\n", ""))

    def test_expected_oracle_internal_consistency(self) -> None:
        """oracle 自身一致性：14/17/14 条，排序键、时间段与行映射一致。"""
        self.assertEqual(len(WEEK11_EXPECTED), 14)
        self.assertEqual(len(WEEK10_EXPECTED), 17)
        self.assertEqual(len(WEEK12_EXPECTED), 14)
        row_map = {periods: (start, end) for periods, start, end in ROW_TIMES}
        for expected in (WEEK11_EXPECTED, WEEK10_EXPECTED, WEEK12_EXPECTED, WEEK18_EXPECTED):
            for day, name, _loc, periods, start, end, _attr, _credit, _groups in expected:
                self.assertIn(day, range(1, 8))
                # 跨多行的课：所覆盖的行取并集应等于完整节次跨度
                covered = [pair for pair in row_map if set(pair) & set(periods)]
                self.assertTrue(covered, f"{name} 的节次 {periods} 未覆盖任何行")
                union: set[int] = set()
                for pair in covered:
                    union.update(pair)
                self.assertEqual(set(periods), union, f"{name} 的节次跨度与行映射不一致")
                starts = [row_map[pair][0] for pair in covered]
                ends = [row_map[pair][1] for pair in covered]
                self.assertEqual(start, min(starts), f"{name} 开始时间与行映射不符")
                self.assertEqual(end, max(ends), f"{name} 结束时间与行映射不符")
        week11_names = [row[1] for row in WEEK11_EXPECTED]
        self.assertEqual(week11_names.count("机电认知实训"), 1, "机电认知实训应合并为 1 条")
        self.assertEqual(week11_names.count("大学英语1(3)（分组08-C）"), 2, "大学英语周四/周五各 1 条")


# ---------------------------------------------------------------------------
# 数据模型（timetable.py 中的纯数据部分已可用；现在即可运行）
# ---------------------------------------------------------------------------


class TestTimetableModel(_ProjectTest):
    """WeekTimetable / monday_of / day_label 契约（SPEC §5）。"""

    def setUp(self) -> None:
        super().setUp()
        try:
            from jwxt_ics.timetable import (  # noqa: PLC0415
                DAY_LABELS,
                CourseSlot,
                WeekTimetable,
                monday_of,
            )
        except Exception as exc:  # pragma: no cover - 包结构异常时提示
            self.skipTest(f"jwxt_ics.timetable 暂不可导入：{exc}")
        self.DAY_LABELS = DAY_LABELS
        self.CourseSlot = CourseSlot
        self.WeekTimetable = WeekTimetable
        self.monday_of = monday_of

    def test_monday_of_week_boundaries(self) -> None:
        """SPEC §3.2 实测周次边界：周日 11-01 → 第10周周一 10-26；周一 11-02 → 11-02。"""
        self.assertEqual(self.monday_of(date(2026, 11, 1)), date(2026, 10, 26))
        self.assertEqual(self.monday_of(date(2026, 11, 2)), date(2026, 11, 2))
        self.assertEqual(self.monday_of(date(2026, 11, 4)), date(2026, 11, 2))
        self.assertEqual(self.monday_of(date(2026, 11, 8)), date(2026, 11, 2))
        self.assertEqual(self.monday_of(date(2026, 11, 9)), date(2026, 11, 9))
        self.assertEqual(self.monday_of(date(2026, 10, 26)), date(2026, 10, 26))

    def test_week_timetable_sunday_and_day_labels(self) -> None:
        tt = self.WeekTimetable(week_no=11, total_weeks=20, monday=WEEK11_MONDAY)
        self.assertEqual(tt.sunday, date(2026, 11, 8))
        self.assertEqual(tt.day_label(1), "星期一")
        self.assertEqual(tt.day_label(7), "星期日")
        self.assertEqual(self.DAY_LABELS[1:], ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"))

    def test_course_slot_fields_and_order(self) -> None:
        slot = self.CourseSlot(
            name="机电认知实训",
            location="机电工程实训中心-五轴加工中心实训区",
            day=1,
            periods=(1, 2, 3, 4, 5, 6, 7, 8),
            start=time(8, 30),
            end=time(16, 20),
            week_no=11,
            attr="必修",
            credit="1",
            groups="",
        )
        self.assertEqual(slot.periods, tuple(range(1, 9)))
        self.assertEqual(slot.start, time(8, 30))
        self.assertEqual(slot.groups, "")
        tt = self.WeekTimetable(week_no=11, total_weeks=20, monday=WEEK11_MONDAY, courses=[slot])
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.notes, [])
        self.assertEqual(tt.warnings, [])


# ---------------------------------------------------------------------------
# 配置（config.py，Lead 已实现；现在即可运行）
# ---------------------------------------------------------------------------


class TestConfigAcceptance(_ProjectTest):
    """配置与 Cookie 文本处理（SPEC §4）。"""

    def setUp(self) -> None:
        super().setUp()
        try:
            from jwxt_ics import config  # noqa: PLC0415
        except Exception as exc:
            self.skipTest(f"jwxt_ics.config 暂不可导入：{exc}")
        self.config = config
        self._env_backup = {key: os.environ.get(key) for key in ("JWXT_CONFIG", "JWXT_DATA_DIR")}
        workdir = self.case_dir("config-acceptance")
        self.workdir = workdir
        os.environ["JWXT_CONFIG"] = str(workdir / "config.json")
        os.environ["JWXT_DATA_DIR"] = str(workdir)
        self.assert_config_isolated(config)

    def tearDown(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(self.workdir, ignore_errors=True)
        super().tearDown()

    def test_spec_constants(self) -> None:
        self.assertEqual(
            self.config.DEFAULT_BASE_URL,
            "https://vpn.syucu.edu.cn/https/"
            "77726476706e69737468656265737421fae00f8f3e256b45300d8db9d6562d",
        )
        self.assertEqual(self.config.DEFAULT_SJMS_VALUE, SJMS_VALUE)
        self.assertEqual(self.config.DEFAULT_LOGIN_URL, "https://vpn.syucu.edu.cn/login")
        self.assertEqual(self.config.DEFAULT_TIMEZONE, "Asia/Shanghai")
        self.assertTrue(hasattr(self.config, "PROJECT_ROOT"))

    def test_paths_under_project(self) -> None:
        self.assertEqual(self.config.config_path(), self.workdir / "config.json")
        self.assertTrue(str(self.config.data_dir()).startswith(str(PROJECT_ROOT)))

    def test_load_config_defaults_and_roundtrip(self) -> None:
        cfg = self.config.load_config()
        for key in ("cookie", "base_url", "sjms_value", "login_url", "student", "updated_at"):
            self.assertIn(key, cfg, f"load_config 缺省字段缺失：{key}")
        self.assertEqual(cfg["base_url"], self.config.DEFAULT_BASE_URL)
        saved = self.config.save_config({"cookie": "a=1; b=2", "student": {"name": "测试"}})
        self.assertEqual(saved["cookie"], "a=1; b=2")
        self.assertEqual(saved["student"], {"name": "测试"})
        self.assertTrue(self.config.config_path().is_file())
        reloaded = self.config.load_config()
        self.assertEqual(reloaded["cookie"], "a=1; b=2")
        self.assertEqual(reloaded["updated_at"], saved["updated_at"])
        updated_at = datetime.fromisoformat(reloaded["updated_at"])
        self.assertIsNotNone(updated_at.tzinfo)
        self.assertEqual(updated_at.utcoffset(), timedelta(hours=8))
        # 原子写：不应残留 .tmp 文件
        leftovers = list(self.config.config_path().parent.glob("*.tmp"))
        self.assertEqual(leftovers, [], f"save_config 残留临时文件：{leftovers}")

    def test_normalize_cookie(self) -> None:
        normalize = self.config.normalize_cookie
        self.assertEqual(normalize("Cookie: a=1; b=2"), "a=1; b=2")
        self.assertEqual(normalize("a=1\r\nb=2"), "a=1; b=2")
        self.assertEqual(normalize("  a=1 ;  b=2  "), "a=1; b=2")
        self.assertEqual(normalize("a=1; a=2; b=3"), "a=1; b=3", "同名 cookie 应去重保留首个")
        self.assertEqual(normalize("cookie:a=1"), "a=1")
        with self.assertRaises(ValueError):
            normalize("")
        with self.assertRaises(ValueError):
            normalize("不是cookie格式")

    def test_cookie_dict(self) -> None:
        parsed = self.config.cookie_dict("a=1; b=x=y; c=")
        self.assertEqual(parsed["a"], "1")
        self.assertEqual(parsed["b"], "x=y", "值中的 = 应保留")
        self.assertEqual(parsed["c"], "")
        self.assertEqual(self.config.cookie_dict(""), {})

    def test_mask_cookie_no_plaintext(self) -> None:
        raw = "wengine_vpn_ticketvpn_syucu_edu_cn=SECRET123456; show_vpn=0"
        masked = self.config.mask_cookie(raw)
        self.assertNotIn("SECRET123456", masked, "mask_cookie 泄露完整 cookie 值")
        self.assertIn("wengine_vpn_ticketvpn_syucu_edu_cn", masked)
        self.assertIn("2", masked, "脱敏文本应包含 cookie 项数")
        self.assertEqual(self.config.mask_cookie(""), "")

    def test_mask_cookie_short_value_not_leaked(self) -> None:
        """短 cookie 值必须完全打码（不出现原值），长值只露前 4 位。"""
        short_masked = self.config.mask_cookie("a=12345; b=LONGSECRETVALUE")
        self.assertNotIn("12345", short_masked, "短 cookie 值不应出现在脱敏文本中")
        self.assertIn("***", short_masked)
        long_masked = self.config.mask_cookie(
            "wengine_vpn_ticketvpn_syucu_edu_cn=SECRETLONGVALUE123; show_vpn=0"
        )
        self.assertNotIn("SECRETLONGVALUE123", long_masked, "长 cookie 值不应完整出现")
        self.assertIn("SECR", long_masked, "长 cookie 值应保留前 4 位便于识别")
        self.assertIn("2", long_masked, "脱敏文本应包含 cookie 项数")

    def test_save_config_preserves_unrelated_keys(self) -> None:
        self.config.save_config({"cookie": "x=1"})
        self.config.save_config({"sjms_value": "ABC"})
        cfg = self.config.load_config()
        self.assertEqual(cfg["cookie"], "x=1")
        self.assertEqual(cfg["sjms_value"], "ABC")


# ---------------------------------------------------------------------------
# 独立 ICS 校验器自测与 CLI（现在即可运行）
# ---------------------------------------------------------------------------


class TestValidateIcsTool(_ProjectTest):
    """tests/validate_ics.py 的独立自测：合法/非法 ICS、CLI 退出码、断言选项。"""

    def test_embedded_selftest_passes(self) -> None:
        failures = validate_ics.run_selftest(verbose=False)
        self.assertEqual(failures, [], "validate_ics 内置自测失败：" + "；".join(failures))

    def test_cli_selftest_exit_zero(self) -> None:
        code, stdout, stderr = _run_cli(["tests/validate_ics.py", "--selftest"])
        self.assertEqual(code, 0, f"validate_ics --selftest 退出码 {code}；stderr={stderr}")
        self.assertIn("自测", stdout)

    def test_valid_ics_file_passes_and_counts_events(self) -> None:
        workdir = self.case_dir("validate-ics-valid")
        path = workdir / "valid.ics"
        path.write_bytes(validate_ics._build_valid_ics())
        code, stdout, _ = _run_cli(["tests/validate_ics.py", "--expect-events", "1", str(path)])
        self.assertEqual(code, 0, f"合法 ICS 校验应通过；输出={stdout}")
        self.assertIn("通过", stdout)
        self.assertIn("VEVENT 1", stdout)

    def test_invalid_ics_file_exits_nonzero_and_explains(self) -> None:
        workdir = self.case_dir("validate-ics-invalid")
        path = workdir / "bad_line_endings.ics"
        path.write_bytes(validate_ics._build_valid_ics().replace(validate_ics.CRLF, b"\n"))
        code, stdout, _ = _run_cli(["tests/validate_ics.py", str(path)])
        self.assertNotEqual(code, 0, "非法 LF 行尾的 ICS 必须非 0 退出")
        self.assertIn("失败", stdout)
        self.assertIn("[错误]", stdout)
        self.assertIn("LF", stdout)

    def test_missing_file_exits_2(self) -> None:
        workdir = self.case_dir("validate-ics-missing")
        code, stdout, _stderr = _run_cli(["tests/validate_ics.py", str(workdir / "不存在.ics")])
        self.assertEqual(code, 2, "文件不存在应返回退出码 2")
        self.assertIn("文件不存在", stdout)

    def test_expect_events_and_range_assertions(self) -> None:
        workdir = self.case_dir("validate-ics-expect")
        path = workdir / "one_event.ics"
        path.write_bytes(validate_ics._build_valid_ics())
        code, stdout, _ = _run_cli(
            ["tests/validate_ics.py", "--expect-events", "2", str(path)]
        )
        self.assertEqual(code, 1, "--expect-events 不符应失败")
        self.assertIn("事件数不符", stdout)
        code, _, _ = _run_cli(
            ["tests/validate_ics.py", "--expect-range", "2026-11-01:2026-11-08", str(path)]
        )
        self.assertEqual(code, 0, "--expect-range 匹配应通过")
        code, _, _ = _run_cli(
            ["tests/validate_ics.py", "--expect-range", "2026-10-01:2026-10-02", str(path)]
        )
        self.assertEqual(code, 1, "--expect-range 不符应失败")

    def test_validator_rejects_each_defect_class(self) -> None:
        """逐类缺陷手工构造，确认独立校验器能发现问题（超出内置自测的黑盒确认）。"""
        valid = validate_ics._build_valid_ics(two_events=True)
        cases: dict[str, tuple[bytes, str]] = {
            "缺少 DTSTAMP": (valid.replace(b"DTSTAMP:20261104T120000Z" + validate_ics.CRLF, b""), "DTSTAMP"),
            "缺少 VERSION": (valid.replace(b"VERSION:2.0" + validate_ics.CRLF, b""), "VERSION"),
            "BEGIN/END 错配": (
                valid.replace(b"END:VEVENT" + validate_ics.CRLF, b"END:VTIMEZONE" + validate_ics.CRLF, 1),
                "",
            ),
            "LOCATION 为空": (valid.replace(b"LOCATION:Room101", b"LOCATION:"), "LOCATION"),
            "STATUS 非 CONFIRMED": (
                valid.replace(b"STATUS:CONFIRMED", b"STATUS:TENTATIVE"),
                "CONFIRMED",
            ),
            "SUMMARY 转义换行为字面反斜杠": (
                valid.replace(b"SUMMARY:TestCourse", b"SUMMARY:TestCourse\\"),
                "反斜杠",
            ),
            "缺少 DESCRIPTION": (
                valid.replace(b"DESCRIPTION:week 11\\ncredit 2" + validate_ics.CRLF, b""),
                "DESCRIPTION",
            ),
        }
        for name, (raw, keyword) in cases.items():
            with self.subTest(name=name):
                result = validate_ics.validate_ics_bytes(raw, source=name)
                self.assertFalse(result.ok, f"{name} 未被检出")
                if keyword:
                    self.assertTrue(
                        any(keyword in error for error in result.errors),
                        f"{name} 的错误信息未包含 {keyword!r}：{result.errors}",
                    )


# ---------------------------------------------------------------------------
# 解析器：fixtures oracle 验收（data-pipeline 实现后自动启用）
# ---------------------------------------------------------------------------


class TestParserFixtureOracle(_ProjectTest):
    """parse_loadkb 对 fixtures 的独立 oracle 验收（SPEC §5、§5.3）。"""

    def setUp(self) -> None:
        super().setUp()
        if not _parser_ready():
            self.skipTest("jwxt_ics.timetable.parse_loadkb 尚未实现（stub），等待 data-pipeline 完成后启用")
        from jwxt_ics import timetable  # noqa: PLC0415

        self.timetable = timetable

    def _parse(self, fixture: str, monday: date) -> object:
        return self.timetable.parse_loadkb(_fixture_text(fixture), monday)

    def _assert_slots(self, tt: object, expected: tuple[tuple[object, ...], ...]) -> None:
        actual = sorted(
            (_slot_tuple(slot) for slot in tt.courses),  # type: ignore[attr-defined]
            key=lambda row: (row[0], min(row[3])),  # type: ignore[arg-type]
        )
        self.assertEqual(actual, _expected_slot_tuples(expected, tt.week_no))  # type: ignore[attr-defined]

    def test_week11_full_oracle(self) -> None:
        tt = self._parse(FIX_WEEK11, WEEK11_MONDAY)
        self.assertEqual(tt.week_no, 11)
        self.assertEqual(tt.total_weeks, 20)
        self.assertEqual(tt.monday, WEEK11_MONDAY)
        self.assertEqual(tt.sunday, date(2026, 11, 8))
        self.assertEqual(len(tt.courses), 14, "week11 应合并为 14 条 CourseSlot")
        self.assertEqual(tt.notes, [], "fixtures 中无异常单元格，notes 应为空")
        self._assert_slots(tt, WEEK11_EXPECTED)

    def test_week11_spec_spot_checks(self) -> None:
        """SPEC §5.3 明确点名的三条期望。"""
        tt = self._parse(FIX_WEEK11, WEEK11_MONDAY)
        by_key = {(slot.day, slot.name): slot for slot in tt.courses}
        mech = by_key[(1, "机电认知实训")]
        self.assertEqual(mech.periods, tuple(range(1, 9)))
        self.assertEqual(mech.start, time(8, 30))
        self.assertEqual(mech.end, time(16, 20))
        self.assertEqual(mech.location, "机电工程实训中心-五轴加工中心实训区")
        english = by_key[(4, "大学英语1(3)（分组08-C）")]
        self.assertEqual(english.location, "业精楼C309")
        physics = by_key[(5, "物理实验I")]
        self.assertEqual(physics.start, time(8, 30))
        self.assertEqual(physics.end, time(10, 5))
        self.assertEqual(physics.location, "科技楼310")

    def test_week10(self) -> None:
        tt = self._parse(FIX_WEEK10, WEEK10_MONDAY)
        self.assertEqual(tt.week_no, 10)
        self.assertEqual(tt.total_weeks, 20)
        self.assertEqual(tt.monday, WEEK10_MONDAY)
        self.assertEqual(len(tt.courses), 17, "week10 合并后应为 17 条（SPEC §5.3 要求 ≥14）")
        self._assert_slots(tt, WEEK10_EXPECTED)

    def test_week12(self) -> None:
        tt = self._parse(FIX_WEEK12, WEEK12_MONDAY)
        self.assertEqual(tt.week_no, 12)
        self.assertEqual(len(tt.courses), 14)
        self._assert_slots(tt, WEEK12_EXPECTED)

    def test_week17_fixture_declares_week18(self) -> None:
        """fixture 文件名 week17，但 HTML 自述第18周：以 HTML 为准，并记录 SPEC 笔误。"""
        tt = self._parse(FIX_WEEK18, WEEK18_MONDAY)
        self.assertEqual(tt.week_no, 18)
        self.assertEqual(tt.total_weeks, 20)
        self.assertEqual(len(tt.courses), 1)
        self._assert_slots(tt, WEEK18_EXPECTED)

    def test_out_of_semester_raises(self) -> None:
        with self.assertRaises(self.timetable.NotInSemesterError):
            self._parse(FIX_OUT_OF_SEMESTER, OUT_OF_SEMESTER_DATE - timedelta(days=OUT_OF_SEMESTER_DATE.weekday()))

    def test_login_page_raises_parse_error(self) -> None:
        with self.assertRaises(self.timetable.ParseError):
            self._parse(FIX_LOGIN, WEEK11_MONDAY)

    def test_no_tab1_raises_parse_error(self) -> None:
        with self.assertRaises(self.timetable.ParseError):
            self.timetable.parse_loadkb("<html><body>不是课表</body></html>", WEEK11_MONDAY)

    def test_parse_is_pure_function(self) -> None:
        """同一输入两次解析结果一致（纯函数）。"""
        first = self._parse(FIX_WEEK11, WEEK11_MONDAY)
        second = self._parse(FIX_WEEK11, WEEK11_MONDAY)
        self.assertEqual(
            [_slot_tuple(slot) for slot in first.courses],
            [_slot_tuple(slot) for slot in second.courses],
        )


# ---------------------------------------------------------------------------
# ICS 生成：从 oracle WeekTimetable 出发（ics-writer 实现后自动启用）
# ---------------------------------------------------------------------------


def _oracle_course_slot(row: tuple[object, ...]) -> object:
    from jwxt_ics.timetable import CourseSlot  # noqa: PLC0415

    day, name, location, periods, start, end, attr, credit, groups = row
    return CourseSlot(
        name=name,  # type: ignore[arg-type]
        location=location,  # type: ignore[arg-type]
        day=day,  # type: ignore[arg-type]
        periods=periods,  # type: ignore[arg-type]
        start=start,  # type: ignore[arg-type]
        end=end,  # type: ignore[arg-type]
        week_no=11,
        attr=attr,  # type: ignore[arg-type]
        credit=credit,  # type: ignore[arg-type]
        groups=groups,  # type: ignore[arg-type]
    )


def _oracle_week11_tt() -> object:
    from jwxt_ics.timetable import WeekTimetable  # noqa: PLC0415

    return WeekTimetable(
        week_no=11,
        total_weeks=20,
        monday=WEEK11_MONDAY,
        courses=[_oracle_course_slot(row) for row in WEEK11_EXPECTED],
    )


def _unfold_ics_text(text: str) -> list[str]:
    """解折叠 ICS 文本为逻辑行（测试侧独立实现，用于回读校验）。"""
    logical: list[str] = []
    for line in text.split("\r\n"):
        if line.startswith((" ", "\t")):
            logical[-1] += line[1:]
        elif line:
            logical.append(line)
    return logical


def _unescape_text(value: str) -> str:
    """把 ICS TEXT 值还原为 Python 字符串。"""
    result: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            escaped = value[index + 1]
            mapping = {"n": "\n", "N": "\n", "\\": "\\", ";": ";", ",": ","}
            result.append(mapping.get(escaped, escaped))
            index += 2
            continue
        result.append(char)
        index += 1
    return "".join(result)


class TestIcsFromOracle(_ProjectTest):
    """events_from_timetable / build_calendar / write_ics 的独立验收（SPEC §7）。"""

    def setUp(self) -> None:
        super().setUp()
        if not _ics_ready():
            self.skipTest("jwxt_ics.ics 尚未实现（stub），等待 ics-writer 完成后启用")
        from jwxt_ics import ics  # noqa: PLC0415

        self.ics = ics
        self.tt = _oracle_week11_tt()
        self.events = ics.events_from_timetable(self.tt)
        self.calendar_name = "课表 第11周 (2026-11-02~11-08)"
        self.text = ics.build_calendar(self.events, self.calendar_name)

    def test_event_count_and_fields(self) -> None:
        self.assertEqual(len(self.events), 14, "week11 应生成 14 个事件")
        self.assertEqual(len({event.uid for event in self.events}), 14, "UID 必须唯一")
        for event in self.events:
            self.assertTrue(event.summary)
            self.assertTrue(event.description)
            self.assertIsInstance(event.uid, str)
            self.assertGreater(len(event.uid), 0)
            self.assertEqual(event.dtstart.utcoffset(), timedelta(hours=8), "DTSTART 应为 +0800")
            self.assertEqual(event.dtend.utcoffset(), timedelta(hours=8), "DTEND 应为 +0800")
            self.assertLess(event.dtstart, event.dtend)
            self.assertEqual(event.dtstart.date(), event.dtend.date(), "单周课不应跨天")
            self.assertTrue(
                date(2026, 11, 2) <= event.dtstart.date() <= date(2026, 11, 8),
                f"事件日期超出本周范围：{event.dtstart}",
            )

    def test_spot_event_monday_mechanic_training(self) -> None:
        monday_events = [event for event in self.events if event.dtstart.date() == date(2026, 11, 2)]
        target = next((e for e in monday_events if e.summary == "机电认知实训"), None)
        self.assertIsNotNone(target, "缺少周一「机电认知实训」事件")
        assert target is not None
        self.assertEqual(
            (target.dtstart.hour, target.dtstart.minute), (8, 30), "机电认知实训应 08:30 开始"
        )
        self.assertEqual((target.dtend.hour, target.dtend.minute), (16, 20), "机电认知实训应 16:20 结束")
        self.assertEqual(target.location, "机电工程实训中心-五轴加工中心实训区")

    def test_tuesday_english_on_thursday(self) -> None:
        thursday = [
            event
            for event in self.events
            if event.dtstart.date() == date(2026, 11, 5) and event.summary == "大学英语1(3)（分组08-C）"
        ]
        self.assertEqual(len(thursday), 1, "周四应有 1 条大学英语")
        self.assertEqual(thursday[0].location, "业精楼C309")
        self.assertEqual((thursday[0].dtstart.hour, thursday[0].dtstart.minute), (8, 30))

    def test_friday_physics_lab(self) -> None:
        friday = [
            event
            for event in self.events
            if event.dtstart.date() == date(2026, 11, 6) and event.summary == "物理实验I"
        ]
        self.assertEqual(len(friday), 1)
        self.assertEqual((friday[0].dtstart.hour, friday[0].dtstart.minute), (8, 30))
        self.assertEqual((friday[0].dtend.hour, friday[0].dtend.minute), (10, 5))

    def test_uid_stability(self) -> None:
        again = self.ics.events_from_timetable(self.tt)
        self.assertEqual([e.uid for e in again], [e.uid for e in self.events], "UID 应对同一课表稳定")
        other_monday = WEEK11_MONDAY + timedelta(days=7)
        tt_next = self.ics.events_from_timetable(
            type(self.tt)(
                week_no=12,
                total_weeks=20,
                monday=other_monday,
                courses=list(self.tt.courses),
            )
        )
        self.assertFalse(
            {e.uid for e in tt_next} & {e.uid for e in self.events},
            "不同周次的 UID 不应相同",
        )

    def test_calendar_validates_rfc5545(self) -> None:
        self.assertIsInstance(self.text, str)
        result = validate_ics.validate_ics_text(self.text, source="build_calendar")
        self.assertTrue(result.ok, "ICS 校验失败：" + "；".join(result.errors))
        self.assertEqual(result.event_count, 14)
        self.assertEqual(result.uid_count, 14)
        self.assertEqual(result.max_line_octets <= 75, True)
        # CRLF-only
        encoded = self.text.encode("utf-8")
        self.assertEqual(encoded.count(b"\n"), encoded.count(b"\r\n"), "不得出现裸 LF 行尾")
        # 必需头部
        self.assertIn("BEGIN:VCALENDAR", self.text)
        self.assertIn("VERSION:2.0", self.text)
        self.assertIn("PRODID:-//syucu-jwxt-ics//CN", self.text)
        self.assertIn("CALSCALE:GREGORIAN", self.text)
        self.assertIn("X-WR-TIMEZONE:Asia/Shanghai", self.text)
        self.assertIn(self.calendar_name, self.text)
        self.assertIn("TZID:Asia/Shanghai", self.text)
        self.assertEqual(self.text.count("BEGIN:VEVENT"), 14)
        self.assertEqual(self.text.count("BEGIN:VALARM"), 0, "默认 reminder_minutes=0 不应有 VALARM")
        self.assertTrue(self.text.endswith("END:VCALENDAR\r\n"))

    def test_event_dates_within_week11_range(self) -> None:
        """SPEC §12.1：本周 ICS 日期范围应为 2026-11-02 ~ 2026-11-08。"""
        result = validate_ics.validate_ics_text(self.text, source="week11-range")
        self.assertTrue(result.ok, "；".join(result.errors))
        self.assertTrue(result.start_dates)
        self.assertGreaterEqual(min(result.start_dates), date(2026, 11, 2))
        self.assertLessEqual(max(result.start_dates), date(2026, 11, 8))
        self.assertEqual(set(result.start_dates), {date(2026, 11, 2), date(2026, 11, 3),
                                                   date(2026, 11, 4), date(2026, 11, 5),
                                                   date(2026, 11, 6)})

    def test_tzid_and_datetime_format(self) -> None:
        logical = _unfold_ics_text(self.text)
        dtstart_lines = [
            line for line in logical if line.startswith("DTSTART;TZID=Asia/Shanghai:")
        ]
        self.assertEqual(len(dtstart_lines), 14)
        for line in dtstart_lines:
            value = line.split(":", 1)[1]
            self.assertRegex(value, r"^\d{8}T\d{6}$")
            datetime.strptime(value, "%Y%m%dT%H%M%S")
        # VTIMEZONE 的 STANDARD 另有 1 条不带 TZID 的 DTSTART
        all_dtstart = [line for line in logical if line.startswith("DTSTART")]
        self.assertEqual(len(all_dtstart), 15)

    def test_write_ics_file(self) -> None:
        workdir = self.case_dir("ics-write")
        path = workdir / "week11.ics"
        written = self.ics.write_ics(path, self.events, self.calendar_name)
        self.assertTrue(Path(written).is_file(), "write_ics 应返回已写入的文件路径")
        result = validate_ics.validate_ics_file(written)
        self.assertTrue(result.ok, "写出的 ICS 校验失败：" + "；".join(result.errors))
        self.assertEqual(result.event_count, 14)
        raw = Path(written).read_bytes()
        self.assertIn(b"BEGIN:VCALENDAR\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), "文件中存在裸 LF")
        self.assertTrue(raw.endswith(b"END:VCALENDAR\r\n"))

    def test_reminder_adds_valarm(self) -> None:
        with_reminder = self.ics.events_from_timetable(self.tt, reminder_minutes=15)
        text = self.ics.build_calendar(with_reminder, self.calendar_name)
        self.assertEqual(text.count("BEGIN:VALARM"), 14, "reminder_minutes>0 时应每个事件加 VALARM")
        self.assertIn("TRIGGER:-PT15M", text)
        result = validate_ics.validate_ics_text(text, source="with-reminder")
        self.assertTrue(result.ok, "；".join(result.errors))

    def test_text_escaping_roundtrip(self) -> None:
        from jwxt_ics.timetable import CourseSlot, WeekTimetable  # noqa: PLC0415

        tricky_name = "测试,逗号;分号\\反斜杠"
        tricky_location = "楼, A; B\\ C"
        tt = WeekTimetable(
            week_no=11,
            total_weeks=20,
            monday=WEEK11_MONDAY,
            courses=[
                CourseSlot(
                    name=tricky_name,
                    location=tricky_location,
                    day=1,
                    periods=(1, 2),
                    start=time(8, 30),
                    end=time(10, 5),
                    week_no=11,
                    attr="必修",
                    credit="2",
                )
            ],
        )
        events = self.ics.events_from_timetable(tt)
        text = self.ics.build_calendar(events, "转义测试")
        result = validate_ics.validate_ics_text(text, source="escaping")
        self.assertTrue(result.ok, "转义后 ICS 校验失败：" + "；".join(result.errors))
        logical = _unfold_ics_text(text)
        summary_line = next(line for line in logical if line.startswith("SUMMARY:"))
        self.assertEqual(_unescape_text(summary_line.split(":", 1)[1]), tricky_name)
        location_line = next(line for line in logical if line.startswith("LOCATION:"))
        self.assertEqual(_unescape_text(location_line.split(":", 1)[1]), tricky_location)
        self.assertNotIn("SUMMARY:" + tricky_name, text, "含特殊字符的 TEXT 未转义")

    def test_empty_location_is_omitted(self) -> None:
        from jwxt_ics.timetable import CourseSlot, WeekTimetable  # noqa: PLC0415

        tt = WeekTimetable(
            week_no=11,
            total_weeks=20,
            monday=WEEK11_MONDAY,
            courses=[
                CourseSlot(
                    name="无地点课程",
                    location="",
                    day=2,
                    periods=(1, 2),
                    start=time(8, 30),
                    end=time(10, 5),
                    week_no=11,
                )
            ],
        )
        text = self.ics.build_calendar(self.ics.events_from_timetable(tt), "空地点")
        logical = _unfold_ics_text(text)
        self.assertFalse(any(line.startswith("LOCATION:") for line in logical), "空 location 应省略 LOCATION")
        self.assertTrue(validate_ics.validate_ics_text(text, source="empty-location").ok)

    def test_long_chinese_summary_folded(self) -> None:
        from jwxt_ics.timetable import CourseSlot, WeekTimetable  # noqa: PLC0415

        long_name = "超长课程名称用于检验UTF8安全折叠" * 8
        tt = WeekTimetable(
            week_no=11,
            total_weeks=20,
            monday=WEEK11_MONDAY,
            courses=[
                CourseSlot(
                    name=long_name,
                    location="折叠楼101",
                    day=3,
                    periods=(3, 4),
                    start=time(10, 25),
                    end=time(12, 0),
                    week_no=11,
                )
            ],
        )
        text = self.ics.build_calendar(self.ics.events_from_timetable(tt), "折叠测试")
        raw = text.encode("utf-8")
        for physical in raw.split(b"\r\n")[:-1]:
            self.assertLessEqual(len(physical), 75)
        logical = _unfold_ics_text(text)
        summary_line = next(line for line in logical if line.startswith("SUMMARY:"))
        self.assertEqual(_unescape_text(summary_line.split(":", 1)[1]), long_name)
        self.assertTrue(validate_ics.validate_ics_text(text, source="folding").ok)


class TestIcsFromParsedFixture(_ProjectTest):
    """解析 + ICS 生成的离线链路：week11 fixture → 14 事件、日期 11-02~11-08。"""

    def setUp(self) -> None:
        super().setUp()
        if not _parser_ready():
            self.skipTest("parse_loadkb 尚未实现，等待 data-pipeline")
        if not _ics_ready():
            self.skipTest("jwxt_ics.ics 尚未实现，等待 ics-writer")
        from jwxt_ics import ics, timetable  # noqa: PLC0415

        self.ics = ics
        self.tt = timetable.parse_loadkb(_fixture_text(FIX_WEEK11), WEEK11_MONDAY)
        self.events = ics.events_from_timetable(self.tt)

    def test_parsed_week11_to_ics(self) -> None:
        self.assertEqual(len(self.events), 14)
        text = self.ics.build_calendar(self.events, "课表 第11周 (2026-11-02~11-08)")
        result = validate_ics.validate_ics_text(text, source="parsed-week11")
        self.assertTrue(result.ok, "；".join(result.errors))
        self.assertEqual(result.event_count, 14)
        self.assertGreaterEqual(min(result.start_dates), date(2026, 11, 2))
        self.assertLessEqual(max(result.start_dates), date(2026, 11, 8))

    def test_parsed_week11_to_file(self) -> None:
        workdir = self.case_dir("parsed-ics")
        path = workdir / "kebiao_week11.ics"
        self.ics.write_ics(path, self.events, "课表 第11周 (2026-11-02~11-08)")
        result = validate_ics.validate_ics_file(path)
        self.assertTrue(result.ok, "；".join(result.errors))
        self.assertEqual(result.event_count, 14)


# ---------------------------------------------------------------------------
# 网络客户端：FakeSession 离线验收（data-pipeline 实现后自动启用）
# ---------------------------------------------------------------------------


class _FakeResponse:
    """requests.Response 的最小替身。"""

    def __init__(
        self,
        text: str = "",
        *,
        url: str = "https://vpn.syucu.edu.cn/https/fake/jsxsd/framework/xsMain_new.jsp?t1=1",
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.text = text
        self.url = url
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "text/html;charset=UTF-8"}
        self.content = text.encode("utf-8")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            import requests  # noqa: PLC0415

            raise requests.HTTPError(f"HTTP {self.status_code}", response=self)  # type: ignore[arg-type]


class _FakeSession:
    """按 URL 子串路由的假 requests.Session；记录全部调用，绝不出网。"""

    def __init__(self, routes: list[tuple[str, _FakeResponse]]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.headers: dict[str, str] = {}
        self.verify = True

    def get(self, url: str, **kwargs: object) -> _FakeResponse:
        self.calls.append((url, dict(kwargs)))
        for needle, response in self.routes:
            if needle in url:
                return response
        raise RuntimeError(f"FakeSession 未配置该请求：{url}")

    def close(self) -> None:
        return None


class TestNetclientOffline(_ProjectTest):
    """JwxtClient 对 fixtures 假响应的离线验收（SPEC §3、§6）。"""

    BASE = (
        "https://vpn.syucu.edu.cn/https/"
        "77726476706e69737468656265737421fae00f8f3e256b45300d8db9d6562d"
    )

    def setUp(self) -> None:
        super().setUp()
        if not _netclient_ready():
            self.skipTest("jwxt_ics.netclient 尚未实现或不可注入 session，等待 data-pipeline")
        from jwxt_ics import netclient  # noqa: PLC0415

        self.netclient = netclient
        self._closers: list[object] = []

    def tearDown(self) -> None:
        for client in self._closers:
            with contextlib.suppress(Exception):
                client.close()  # type: ignore[attr-defined]
        super().tearDown()

    def _client(self, session: _FakeSession) -> object:
        client = self.netclient.JwxtClient(
            "wengine_vpn_ticketvpn_syucu_edu_cn=token; show_vpn=0",
            base_url=self.BASE,
            session=session,
            timeout=1.0,
        )
        self._closers.append(client)
        return client

    def test_fetch_home_info_parses_student_and_week(self) -> None:
        session = _FakeSession([("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN)))])
        info = self._client(session).fetch_home_info()
        self.assertEqual(info.student_id, STUDENT_EXPECTED["student_id"])
        self.assertEqual(info.student_name, STUDENT_EXPECTED["student_name"])
        self.assertEqual(info.college, STUDENT_EXPECTED["college"])
        self.assertEqual(info.major, STUDENT_EXPECTED["major"])
        self.assertEqual(info.week_no, 11)
        self.assertEqual(info.total_weeks, 20)

    def test_fetch_sjms_value(self) -> None:
        session = _FakeSession([("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN)))])
        self.assertEqual(self._client(session).fetch_sjms_value(), SJMS_VALUE)

    def test_fetch_sjms_value_fallback(self) -> None:
        session = _FakeSession([("xsMain_new.jsp", _FakeResponse("<html>无 sjms 选项</html>"))])
        from jwxt_ics import config  # noqa: PLC0415

        self.assertEqual(self._client(session).fetch_sjms_value(), config.DEFAULT_SJMS_VALUE)

    def test_fetch_week_uses_monday_and_returns_14_courses(self) -> None:
        loadkb_url = f"{self.BASE}/jsxsd/framework/main_index_loadkb.jsp"
        session = _FakeSession(
            [
                ("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN))),
                ("main_index_loadkb.jsp", _FakeResponse(_fixture_text(FIX_WEEK11))),
            ]
        )
        tt = self._client(session).fetch_week(date(2026, 11, 4))  # 周三也应归到本周周一
        self.assertEqual(tt.week_no, 11)
        self.assertEqual(tt.monday, date(2026, 11, 2))
        self.assertEqual(len(tt.courses), 14)
        self.assertTrue(session.calls, "fetch_week 未发起请求")
        loadkb_calls = [
            (url, kwargs) for url, kwargs in session.calls if "main_index_loadkb.jsp" in url
        ]
        self.assertEqual(len(loadkb_calls), 1, "fetch_week 应只请求一次 loadkb 接口")
        url, kwargs = loadkb_calls[-1]
        params = kwargs.get("params") or {}
        request_text = url + json.dumps(kwargs, ensure_ascii=False, default=str)
        # SPEC §3.2：rq 可为该周内任意一天（工具推荐用周一）；契约要求 fetch_week 的 monday 正确
        rq_value = str(params.get("rq", "")) if isinstance(params, dict) else ""
        self.assertRegex(rq_value, r"^2026-11-0[2-8]$", f"rq 应为目标周内日期，实际调用：{url} {kwargs}")
        rq_date = date.fromisoformat(rq_value)
        self.assertGreaterEqual(rq_date, date(2026, 11, 2))
        self.assertLessEqual(rq_date, date(2026, 11, 8))
        self.assertIn("sjmsValue", request_text, "请求应携带 sjmsValue 参数")
        self.assertIn(SJMS_VALUE, request_text)
        self.assertTrue(
            any(call_kwargs.get("verify") is False for _, call_kwargs in session.calls)
            or session.verify is False,
            "请求未关闭 TLS 校验（SPEC 要求 verify=False）",
        )

    def test_fetch_week_html_returns_fixture(self) -> None:
        session = _FakeSession(
            [
                ("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN))),
                ("main_index_loadkb.jsp", _FakeResponse(_fixture_text(FIX_WEEK11))),
            ]
        )
        html = self._client(session).fetch_week_html(WEEK11_MONDAY)
        self.assertIn('id="tab1"', html)
        self.assertIn("第11周", html)

    def test_auth_error_on_redirect_to_login_page(self) -> None:
        """cookie 失效：响应 url 为 /login 且是登录页 → AuthError。"""
        response = _FakeResponse(_fixture_text(FIX_LOGIN), url="https://vpn.syucu.edu.cn/login")
        session = _FakeSession(
            [
                ("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN))),
                ("main_index_loadkb.jsp", response),
            ]
        )
        with self.assertRaises(self.netclient.AuthError):
            self._client(session).fetch_week(WEEK11_MONDAY)
        with self.assertRaises(self.netclient.AuthError):
            self._client(session).fetch_week_html(WEEK11_MONDAY)

    def test_auth_error_detected_by_content_markers(self) -> None:
        """url 未变但内容为登录页（无 tab1、有 login-nav-item）→ AuthError。"""
        response = _FakeResponse(
            _fixture_text(FIX_LOGIN),
            url=f"{self.BASE}/jsxsd/framework/main_index_loadkb.jsp?rq=2026-11-02",
        )
        session = _FakeSession(
            [
                ("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN))),
                ("main_index_loadkb.jsp", response),
            ]
        )
        with self.assertRaises(self.netclient.AuthError):
            self._client(session).fetch_week(WEEK11_MONDAY)

    def test_not_in_semester_raises(self) -> None:
        response = _FakeResponse(
            _fixture_text(FIX_OUT_OF_SEMESTER),
            url=f"{self.BASE}/jsxsd/framework/main_index_loadkb.jsp?rq=2027-01-15",
        )
        session = _FakeSession(
            [
                ("xsMain_new.jsp", _FakeResponse(_fixture_text(FIX_XSMAIN))),
                ("main_index_loadkb.jsp", response),
            ]
        )
        from jwxt_ics import timetable  # noqa: PLC0415

        with self.assertRaises((self.netclient.NotInSemesterError, timetable.NotInSemesterError)):
            self._client(session).fetch_week(date(2027, 1, 15))

    def test_network_error_wrapped(self) -> None:
        """网络层异常应包装为 NetworkError（SPEC §6 的异常体系）。"""
        import requests  # noqa: PLC0415

        class _BoomSession(_FakeSession):
            def get(self, url: str, **kwargs: object) -> _FakeResponse:
                raise requests.ConnectionError("模拟断网")

        session = _BoomSession([])
        with self.assertRaises(self.netclient.NetworkError):
            self._client(session).fetch_home_info()


# ---------------------------------------------------------------------------
# Web 服务端到端（webapp 实现后自动启用）
# ---------------------------------------------------------------------------


def _orb_week11_tt_for(monday: date, week_no: int) -> object:
    from jwxt_ics.timetable import WeekTimetable  # noqa: PLC0415

    courses = [_oracle_course_slot(row) for row in WEEK11_EXPECTED]
    for slot in courses:
        object.__setattr__(slot, "week_no", week_no)  # frozen dataclass 仅测试内改周次
    return WeekTimetable(week_no=week_no, total_weeks=20, monday=monday, courses=courses)


def _make_server_fake_client() -> object:
    """构造服务端验收用 FakeClient 类（按 cookie 内容模拟成功/失效）。"""
    from jwxt_ics import netclient, timetable  # noqa: PLC0415

    class _FakeClient:
        def __init__(self, cookie: str) -> None:
            self.cookie = cookie

        def _guard(self) -> None:
            if "bad" in self.cookie or not self.cookie.strip():
                raise netclient.AuthError("Cookie 无效或已过期")

        def fetch_sjms_value(self) -> str:
            return SJMS_VALUE

        def fetch_home_info(self) -> object:
            self._guard()
            return netclient.HomeInfo(
                student_id=STUDENT_EXPECTED["student_id"],
                student_name=STUDENT_EXPECTED["student_name"],
                college=STUDENT_EXPECTED["college"],
                major=STUDENT_EXPECTED["major"],
                week_no=11,
                total_weeks=20,
            )

        def fetch_week_html(self, rq: date) -> str:
            self._guard()
            return _fixture_text(FIX_WEEK11)

        def fetch_week(self, rq: date) -> object:
            self._guard()
            monday = timetable.monday_of(rq)
            week_no = 11 + (monday - WEEK11_MONDAY).days // 7
            if week_no > 13:
                raise netclient.NotInSemesterError("当前日期不在教学周历内")
            return _orb_week11_tt_for(monday, week_no)

        def close(self) -> None:
            return None

    return _FakeClient


class _FakeQrSession:
    """服务端验收用假扫码会话。"""

    TINY_PNG = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    def __init__(self) -> None:
        self._state = {
            "state": "waiting_scan",
            "message": "已打开登录窗口，请扫码",
            "screenshot_seq": 1,
            "elapsed_s": 1.5,
            "cookie": None,
        }

    def start(self) -> None:
        self._state["state"] = "starting"
        self._state["message"] = "正在启动浏览器"

    def status(self) -> dict[str, object]:
        return dict(self._state)

    def screenshot(self) -> bytes:
        return self.TINY_PNG

    def cancel(self) -> None:
        self._state["state"] = "cancelled"
        self._state["message"] = "已取消"

    def join(self, timeout: float | None = None) -> None:
        return None


class TestServerEndToEnd(_ProjectTest):
    """本地 Web 服务端到端验收（SPEC §9、§12.3）。"""

    #: 足够长的假 cookie 值，便于检查「完整 ticket 值是否泄露」
    FAKE_COOKIE = (
        "wengine_vpn_ticketvpn_syucu_edu_cn=FAKETICKET_0123456789ABCDEF; show_vpn=0"
    )
    FAKE_TOKEN = "FAKETICKET_0123456789ABCDEF"

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        if not _server_ready():
            raise unittest.SkipTest("jwxt_ics.server 尚未实现，等待 webapp")
        if not _fixture_available():
            raise unittest.SkipTest("fixtures 不完整")
        from jwxt_ics import config, server  # noqa: PLC0415

        cls.server = server
        cls.workdir = TMP_ROOT / "server-end2end"
        shutil.rmtree(cls.workdir, ignore_errors=True)
        cls.workdir.mkdir(parents=True, exist_ok=True)
        cls._env_backup = {key: os.environ.get(key) for key in ("JWXT_CONFIG", "JWXT_DATA_DIR")}
        os.environ["JWXT_DATA_DIR"] = str(cls.workdir)
        os.environ["JWXT_CONFIG"] = str(cls.workdir / "config.json")
        _assert_config_isolated_global(config)
        config.save_config({"cookie": cls.FAKE_COOKIE, "student": dict(STUDENT_EXPECTED)})
        cls._old_factory = getattr(server.STATE, "client_factory", None)
        cls._old_qr_factory = getattr(server.STATE, "qr_factory", None)
        server.STATE.client_factory = _make_server_fake_client()
        if cls._old_qr_factory is not None or hasattr(server.STATE, "qr_factory"):
            with contextlib.suppress(Exception):
                server.STATE.qr_factory = lambda: _FakeQrSession()
        cls.httpd, cls.port = server.serve(port=0, open_browser=False)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        for _ in range(100):
            try:
                cls._request("GET", "/api/status")
                break
            except Exception:
                time_module.sleep(0.05)
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls) -> None:
        with contextlib.suppress(Exception):
            cls.httpd.shutdown()
        with contextlib.suppress(Exception):
            cls.httpd.server_close()
        with contextlib.suppress(Exception):
            server = cls.server
            server.STATE.client_factory = cls._old_factory
            if cls._old_qr_factory is not None or hasattr(server.STATE, "qr_factory"):
                server.STATE.qr_factory = cls._old_qr_factory
        for key, value in cls._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(cls.workdir, ignore_errors=True)
        super().tearDownClass()

    @classmethod
    def _request(
        cls, method: str, path: str, body: bytes | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        url = f"http://127.0.0.1:{cls.port}{path}"
        request = urllib.request.Request(url, data=body, method=method)
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers or {}), error.read()

    def _json(self, method: str, path: str, body: bytes | None = None) -> tuple[int, dict[str, object]]:
        status, _headers, raw = self._request(method, path, body)
        return status, json.loads(raw.decode("utf-8"))

    def test_status_endpoint(self) -> None:
        status, payload = self._json("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))
        self.assertTrue(payload.get("cookie_configured"))
        raw = json.dumps(payload, ensure_ascii=False)
        self.assert_no_cookie_leak(raw, self.FAKE_TOKEN)
        self.assertIn("cookie_masked", payload)
        self.assertIn("qr", payload)

    def test_post_cookie_success(self) -> None:
        cookie = self.FAKE_COOKIE
        body = json.dumps({"cookie": cookie}).encode("utf-8")
        status, payload = self._json("POST", "/api/cookie", body)
        self.assertEqual(status, 200, f"保存有效 cookie 应成功：{payload}")
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("week"), 11)
        self.assertEqual(payload.get("total_weeks"), 20)
        self.assertEqual(payload.get("courses"), 14)
        self.assert_no_cookie_leak(json.dumps(payload, ensure_ascii=False), self.FAKE_TOKEN)

    def test_post_cookie_invalid_returns_401(self) -> None:
        body = json.dumps({"cookie": "bad=1"}).encode("utf-8")
        status, payload = self._json("POST", "/api/cookie", body)
        self.assertEqual(status, 401, f"坏 cookie 应返回 401：{payload}")
        self.assertFalse(payload.get("ok"))
        self.assertEqual(payload.get("error"), "COOKIE_INVALID")
        self.assertIn("Cookie", str(payload.get("message", "")))

    def test_post_cookie_bad_json_returns_400(self) -> None:
        status, payload = self._json("POST", "/api/cookie", b"{bad json")
        self.assertEqual(status, 400)
        self.assertFalse(payload.get("ok"))

    def test_timetable_endpoint_week11(self) -> None:
        status, payload = self._json("GET", "/api/timetable?date=2026-11-04")
        self.assertEqual(status, 200, f"/api/timetable 失败：{payload}")
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("week"), 11)
        self.assertEqual(payload.get("total_weeks"), 20)
        self.assertEqual(payload.get("monday"), "2026-11-02")
        self.assertEqual(payload.get("sunday"), "2026-11-08")
        courses = payload.get("courses")
        self.assertIsInstance(courses, list)
        assert isinstance(courses, list)
        self.assertEqual(len(courses), 14, "week11 课表应有 14 条课程")
        for course in courses:
            self.assertTrue(course.get("name"))
            self.assertIn(course.get("day"), range(1, 8))
            self.assertIsInstance(course.get("periods"), list)
            self.assertRegex(str(course.get("start")), r"^\d{2}:\d{2}$")
            self.assertRegex(str(course.get("end")), r"^\d{2}:\d{2}$")
            course_date = date.fromisoformat(str(course.get("date")))
            self.assertGreaterEqual(course_date, date(2026, 11, 2))
            self.assertLessEqual(course_date, date(2026, 11, 8))
            self.assertEqual(course.get("weekday"), ("星期一", "星期二", "星期三", "星期四",
                                                     "星期五", "星期六", "星期日")[int(course["day"]) - 1])

    def test_timetable_invalid_date_returns_400(self) -> None:
        status, payload = self._json("GET", "/api/timetable?date=not-a-date")
        self.assertEqual(status, 400)
        self.assertFalse(payload.get("ok"))

    def test_export_ics_headers_and_content(self) -> None:
        status, headers, body = self._request("GET", "/api/export.ics?date=2026-11-04")
        self.assertEqual(status, 200, f"导出失败：{body[:200]!r}")
        content_type = headers.get("Content-Type", "").lower()
        self.assertIn("text/calendar", content_type)
        self.assertIn("charset=utf-8", content_type)
        disposition = headers.get("Content-Disposition", "")
        self.assertIn("attachment", disposition)
        self.assertIn('filename="kebiao.ics"', disposition)
        self.assertIn("filename*=UTF-8''", disposition)
        result = validate_ics.validate_ics_bytes(body, source="server-export")
        self.assertTrue(result.ok, "导出的 ICS 校验失败：" + "；".join(result.errors))
        self.assertEqual(result.event_count, 14, "week11 导出应有 14 个事件")
        self.assertGreaterEqual(min(result.start_dates), date(2026, 11, 2))
        self.assertLessEqual(max(result.start_dates), date(2026, 11, 8))

    def test_export_ics_future_weeks(self) -> None:
        status, _headers, body = self._request("GET", "/api/export.ics?date=2026-11-04&future=2")
        self.assertEqual(status, 200)
        result = validate_ics.validate_ics_bytes(body, source="server-export-future")
        self.assertTrue(result.ok, "；".join(result.errors))
        self.assertEqual(result.event_count, 42, "本周+2 周（week11/12/13）应 3×14=42 个事件")
        self.assertGreaterEqual(min(result.start_dates), date(2026, 11, 2))
        self.assertLessEqual(max(result.start_dates), date(2026, 11, 22))

    def test_timetable_401_when_cookie_expired(self) -> None:
        from jwxt_ics import config  # noqa: PLC0415

        saved = config.load_config().get("cookie", "")
        try:
            config.save_config({"cookie": ""})
            status, payload = self._json("GET", "/api/timetable?date=2026-11-04")
            self.assertEqual(status, 401, f"无 cookie 应 401：{payload}")
            self.assertEqual(payload.get("error"), "COOKIE_EXPIRED")
        finally:
            config.save_config({"cookie": saved})

    def test_404_json(self) -> None:
        status, payload = self._json("GET", "/api/nonexistent-endpoint")
        self.assertEqual(status, 404)
        self.assertFalse(payload.get("ok"))

    def test_qr_endpoints_with_fake_session(self) -> None:
        if not hasattr(self.server.STATE, "qr_factory"):
            self.skipTest("server.STATE 未提供 qr_factory（SPEC §9 可测试性要求）")
        status, payload = self._json("POST", "/api/qr/start", b"{}")
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))
        status, _headers, raw = self._request("GET", "/api/qr/status")
        self.assertEqual(status, 200)
        qr = json.loads(raw.decode("utf-8")).get("qr", {})
        self.assertIn(qr.get("state"), ("starting", "waiting_scan", "success"))
        status, headers, _body = self._request("GET", "/api/qr/screen.png")
        self.assertIn(status, (200, 204))
        if status == 200:
            self.assertIn("image/png", headers.get("Content-Type", ""))
            self.assertIn("no-store", headers.get("Cache-Control", ""))
        status, payload = self._json("POST", "/api/qr/cancel", b"{}")
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))

    def test_app_log_has_no_cookie_plaintext(self) -> None:
        from jwxt_ics import config  # noqa: PLC0415

        self._request("GET", "/api/status")
        log_path = config.data_dir() / "app.log"
        if not log_path.is_file():
            self.skipTest("服务端未写 .data/app.log（SPEC §9.1 要求）")
        content = log_path.read_text(encoding="utf-8", errors="replace")
        self.assert_no_cookie_leak(content, self.FAKE_TOKEN)


# ---------------------------------------------------------------------------
# 样例 / 队友单测 / live 验收（阶段 2 使用）
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 扫码链路（mock CDP，不启动真实浏览器；SPEC §8、§12.4）
# ---------------------------------------------------------------------------


class TestQrLoginMockChain(_ProjectTest):
    """QrLoginSession × mock CDP 独立复核：成功 / 超时 / 取消 / 校验门控。

    mock CDP 由 ``tests/mock_cdp_server.py`` 提供（队友实现，QA 独立调用验证行为）；
    全程不启动真实浏览器（并断言 ``CdpBrowser._launch_browser`` 未被调用）。
    """

    COOKIE_TOKEN = "MOCKTICKET_0123456789ABCDEF"
    DOMAIN = "vpn.syucu.edu.cn"

    def setUp(self) -> None:
        super().setUp()
        try:
            from jwxt_ics.qrlogin import QrLoginSession  # noqa: PLC0415
            from tests.mock_cdp_server import MockCdpServer, MockCdpState  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001 - 并行开发期间模块可能暂不可用
            self.skipTest(f"qr-login / mock CDP 尚未就绪：{exc}")
        self.QrLoginSession = QrLoginSession
        self.MockCdpServer = MockCdpServer
        self.MockCdpState = MockCdpState
        self._mock: object | None = None
        self._session: object | None = None

    def tearDown(self) -> None:
        if self._session is not None:
            with contextlib.suppress(Exception):
                self._session.cancel()  # type: ignore[attr-defined]
        if self._mock is not None:
            with contextlib.suppress(Exception):
                self._mock.stop()  # type: ignore[attr-defined]
        super().tearDown()

    def _cookie_items(self) -> list[dict[str, object]]:
        return [
            {
                "name": "wengine_vpn_ticketvpn_syucu_edu_cn",
                "value": self.COOKIE_TOKEN,
                "domain": self.DOMAIN,
                "path": "/",
                "httpOnly": True,
                "secure": True,
            },
            {"name": "show_vpn", "value": "0", "domain": self.DOMAIN, "path": "/"},
        ]

    def _start_mock(self, *, cookies: list[dict[str, object]] | None = None,
                    polls_before_ready: int = 0) -> object:
        state = self.MockCdpState()
        state.cookies = [dict(cookie) for cookie in (cookies or [])]
        state.cookie_polls_before_ready = polls_before_ready
        mock = self.MockCdpServer(state).start()
        self._mock = mock
        return mock

    def _new_session(self, mock: object, **kwargs: object) -> object:
        session = self.QrLoginSession(  # type: ignore[call-arg]
            cdp_port=mock.http_port,  # type: ignore[attr-defined]
            poll_interval=0.05,
            screenshot_interval=0.1,
            **kwargs,
        )
        self._session = session
        return session

    @staticmethod
    def _wait_states(session: object, terminal: set[str], timeout: float = 15.0) -> list[str]:
        seen: list[str] = []
        deadline = time_module.monotonic() + timeout
        while time_module.monotonic() < deadline:
            state = str(session.status().get("state"))  # type: ignore[attr-defined]
            if not seen or seen[-1] != state:
                seen.append(state)
            if state in terminal:
                return seen
            time_module.sleep(0.02)
        raise AssertionError(f"等待状态 {terminal} 超时，已观察：{seen}")

    def test_success_path_no_real_browser(self) -> None:
        import unittest.mock as mock_module  # noqa: PLC0415

        from jwxt_ics import cdp  # noqa: PLC0415

        mock = self._start_mock(cookies=self._cookie_items(), polls_before_ready=2)
        session = self._new_session(mock, timeout=20.0)
        with mock_module.patch.object(
            cdp.CdpBrowser,
            "_launch_browser",
            side_effect=AssertionError("扫码 mock 链路不应启动真实浏览器"),
        ):
            session.start()  # type: ignore[attr-defined]
            seen = self._wait_states(session, {"success", "error"})
        self.assertIn("success", seen, f"扫码成功路径失败，状态序列：{seen}")
        self.assertEqual(seen[0], "starting")
        self.assertIn("waiting_scan", seen)
        status = session.status()  # type: ignore[attr-defined]
        self.assertIn(self.COOKIE_TOKEN, str(status.get("cookie")))
        screenshot = session.screenshot()  # type: ignore[attr-defined]
        self.assertIsInstance(screenshot, bytes)
        assert isinstance(screenshot, bytes)
        self.assertTrue(screenshot.startswith(b"\x89PNG\r\n\x1a\n"), "截图应为 PNG")
        self.assertGreaterEqual(mock.state.command_count("Network.getAllCookies"), 1)  # type: ignore[attr-defined]
        self.assertGreaterEqual(mock.state.command_count("Page.captureScreenshot"), 1)  # type: ignore[attr-defined]

    def test_timeout_path(self) -> None:
        mock = self._start_mock()
        session = self._new_session(mock, timeout=0.8)
        session.start()  # type: ignore[attr-defined]
        seen = self._wait_states(session, {"error"}, timeout=10.0)
        self.assertEqual(seen[-1], "error")
        message = str(session.status().get("message"))  # type: ignore[attr-defined]
        self.assertIn("超时", message, f"超时状态应给出中文提示，实际：{message}")

    def test_cancel_path(self) -> None:
        mock = self._start_mock()
        session = self._new_session(mock, timeout=30.0)
        session.start()  # type: ignore[attr-defined]
        self._wait_states(session, {"waiting_scan", "error"}, timeout=10.0)
        session.cancel()  # type: ignore[attr-defined]
        session.join(timeout=5.0)  # type: ignore[attr-defined]
        self.assertEqual(session.status().get("state"), "cancelled")  # type: ignore[attr-defined]
        self.assertFalse(session.is_running())  # type: ignore[attr-defined]

    def test_verify_cookie_gate(self) -> None:
        """Cookie 已出现在浏览器但外部校验未通过时，应继续等待而不是 success。"""
        allow = {"ok": False}
        mock = self._start_mock(cookies=self._cookie_items())
        session = self._new_session(
            mock,
            timeout=10.0,
            verify_cookie=lambda header: allow["ok"] and self.COOKIE_TOKEN in header,
        )
        session.start()  # type: ignore[attr-defined]
        deadline = time_module.monotonic() + 5.0
        gated = False
        while time_module.monotonic() < deadline:
            status = session.status()  # type: ignore[attr-defined]
            state = str(status.get("state"))
            if state == "waiting_scan" and "校验" in str(status.get("message")):
                gated = True
                break
            if state in ("success", "error"):
                break
            time_module.sleep(0.02)
        self.assertTrue(gated, f"未观察到校验门控等待状态：{session.status()}")  # type: ignore[attr-defined]
        allow["ok"] = True
        seen = self._wait_states(session, {"success", "error"}, timeout=10.0)
        self.assertIn("success", seen)


class TestQrServerChain(_ProjectTest):
    """服务端 /api/qr/* 全链路：真实 QrLoginSession + mock CDP + 假 Cookie 校验客户端。"""

    COOKIE_TOKEN = "MOCKTICKET_SERVER_0123456789"

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        if not _server_ready():
            raise unittest.SkipTest("jwxt_ics.server 尚未实现")
        try:
            from tests.mock_cdp_server import MockCdpServer, MockCdpState  # noqa: PLC0415
        except Exception as exc:  # noqa: BLE001
            raise unittest.SkipTest(f"mock CDP 不可用：{exc}")
        from jwxt_ics import config, server  # noqa: PLC0415

        cls.server = server
        cls.config = config
        cls.workdir = TMP_ROOT / "qr-server-chain"
        shutil.rmtree(cls.workdir, ignore_errors=True)
        cls.workdir.mkdir(parents=True, exist_ok=True)
        cls._env_backup = {
            key: os.environ.get(key) for key in ("JWXT_CONFIG", "JWXT_DATA_DIR", "JWXT_CDP_PORT")
        }
        os.environ["JWXT_CONFIG"] = str(cls.workdir / "config.json")
        os.environ["JWXT_DATA_DIR"] = str(cls.workdir)
        _assert_config_isolated_global(config)
        config.save_config({"cookie": "", "student": {}})
        cls.mock = MockCdpServer(MockCdpState()).start()
        cls.mock.state.cookies = [
            {
                "name": "wengine_vpn_ticketvpn_syucu_edu_cn",
                "value": cls.COOKIE_TOKEN,
                "domain": "vpn.syucu.edu.cn",
                "path": "/",
                "httpOnly": True,
            },
            {"name": "show_vpn", "value": "0", "domain": "vpn.syucu.edu.cn", "path": "/"},
        ]
        cls.mock.state.cookie_polls_before_ready = 2
        os.environ["JWXT_CDP_PORT"] = str(cls.mock.http_port)
        cls._old_factory = getattr(server.STATE, "client_factory", None)
        server.STATE.client_factory = _make_server_fake_client()
        server.STATE.reset_runtime()
        cls.httpd, cls.port = server.serve(port=0, open_browser=False)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        with contextlib.suppress(Exception):
            cls.httpd.shutdown()
        with contextlib.suppress(Exception):
            cls.httpd.server_close()
        with contextlib.suppress(Exception):
            cls.server.STATE.reset_runtime()
            cls.server.STATE.client_factory = cls._old_factory
        with contextlib.suppress(Exception):
            cls.mock.stop()
        for key, value in cls._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(cls.workdir, ignore_errors=True)
        super().tearDownClass()

    def _request(
        self, method: str, path: str, body: bytes | None = None
    ) -> tuple[int, dict[str, str], bytes]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=body, method=method
        )
        if body is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            return error.code, dict(error.headers or {}), error.read()

    def _json(self, method: str, path: str, body: bytes | None = None) -> tuple[int, dict[str, object]]:
        status, _headers, raw = self._request(method, path, body)
        return status, json.loads(raw.decode("utf-8"))

    def test_qr_full_chain_manual_capture_then_cancel(self) -> None:
        status, payload = self._json("POST", "/api/qr/start", b"{}")
        self.assertEqual(status, 200, f"/api/qr/start 失败：{payload}")
        self.assertTrue(payload.get("ok"))
        qr = payload.get("qr")
        self.assertIsInstance(qr, dict)
        assert isinstance(qr, dict)
        self.assertIn(qr.get("state"), ("starting", "waiting_scan"))

        seen: list[str] = []
        waiting = False
        deadline = time_module.monotonic() + 30.0
        while time_module.monotonic() < deadline:
            status, current = self._json("GET", "/api/qr/status")
            self.assertEqual(status, 200)
            qr = current.get("qr")
            assert isinstance(qr, dict)
            state = str(qr.get("state"))
            if not seen or seen[-1] != state:
                seen.append(state)
            if state == "waiting_scan":
                waiting = True
                break
            if state in ("error", "cancelled", "success"):
                break
            time_module.sleep(0.1)
        self.assertTrue(waiting, f"未进入等待登录状态，状态序列：{seen}")
        self.assertIn("starting", seen)
        # 关键：扫码登录后不会自动获取 Cookie，状态仍停在 waiting_scan
        status, payload = self._json("GET", "/api/qr/status")
        self.assertEqual(payload["qr"]["state"], "waiting_scan", "扫码登录后不应自动获取 Cookie")
        self.assertNotIn("cookie", payload["qr"], "等待状态不应返回 Cookie")

        # 模拟用户在浏览器中完成登录 → 点击「获取 Cookie」手动触发
        type(self).mock.state.cookie_polls_before_ready = 0
        status, capture = self._json("POST", "/api/qr/capture", b"{}")
        self.assertEqual(status, 200, f"/api/qr/capture 失败：{capture}")
        self.assertTrue(capture.get("ok"))
        self.assertEqual(capture.get("week"), 11)
        self.assertEqual(capture.get("courses"), len(WEEK11_EXPECTED))
        qr = capture.get("qr")
        assert isinstance(qr, dict)
        self.assertEqual(qr.get("state"), "success")

        # Cookie 手动落库（只做程序化断言，不打印）
        saved_cookie = str(self.config.load_config().get("cookie") or "")
        self.assertIn(self.COOKIE_TOKEN, saved_cookie, "手动获取后 Cookie 未写入配置")

        # 状态响应不得回传完整 ticket
        raw = json.dumps(capture, ensure_ascii=False)
        self.assertNotIn(self.COOKIE_TOKEN, raw, "扫码状态响应泄露完整 ticket")

        # 截图接口
        status, headers, body = self._request("GET", "/api/qr/screen.png")
        self.assertEqual(status, 200, "扫码期间应能取得截图")
        self.assertIn("image/png", headers.get("Content-Type", ""))
        self.assertIn("no-store", headers.get("Cache-Control", ""))
        self.assertTrue(body.startswith(b"\x89PNG\r\n\x1a\n"))

        # 重新启动 → 取消
        status, payload = self._json("POST", "/api/qr/start", b"{}")
        self.assertEqual(status, 200)
        status, payload = self._json("POST", "/api/qr/cancel", b"{}")
        self.assertEqual(status, 200)
        self.assertTrue(payload.get("ok"))
        status, payload = self._json("GET", "/api/qr/status")
        qr = payload.get("qr")
        assert isinstance(qr, dict)
        self.assertEqual(qr.get("state"), "cancelled")


# ---------------------------------------------------------------------------
# 前端静态资源 / 交付物 / 文档一致性检查
# ---------------------------------------------------------------------------


class TestWebStaticAndDocs(_ProjectTest):
    """静态页面无外部 CDN、接口齐全；交付物与 README 一致性（SPEC §9.2、§11）。"""

    def test_static_files_exist_without_external_cdn(self) -> None:
        import re  # noqa: PLC0415

        static = PROJECT_ROOT / "jwxt_ics" / "static"
        for name in ("index.html", "app.js", "style.css"):
            self.assertTrue((static / name).is_file(), f"缺少静态文件 {name}")
        texts = {name: (static / name).read_text(encoding="utf-8") for name in ("index.html", "app.js", "style.css")}
        external: list[tuple[str, str]] = []
        for name, text in texts.items():
            for url in re.findall(r"https?://[^\s\"'<>)]+", text):
                if not any(host in url for host in ("127.0.0.1", "localhost")):
                    external.append((name, url))
        self.assertEqual(external, [], f"前端引用了外部资源（SPEC §9.2 禁止 CDN）：{external}")
        html = texts["index.html"]
        self.assertIn('charset="utf-8"', html.lower())
        for endpoint in (
            "/api/status",
            "/api/timetable",
            "/api/export.ics",
            "/api/cookie",
            "/api/qr/start",
            "/api/qr/status",
            "/api/qr/screen.png",
            "/api/qr/capture",
            "/api/qr/cancel",
        ):
            self.assertIn(endpoint, html + texts["app.js"], f"前端未调用接口 {endpoint}")
        combined = html + texts["app.js"]
        for keyword in ("扫码", "获取 Cookie", "手动粘贴", "下载本周"):
            self.assertIn(keyword, combined, f"页面缺少功能文案：{keyword}")
        self.assertIn('type="date"', combined, "缺少日期选择 <input type=date>")
        self.assertIn("qr-screen", combined, "缺少扫码截图 <img> 元素")

    def test_required_deliverables_exist(self) -> None:
        required = [
            "SPEC.md",
            "README.md",
            "requirements.txt",
            "启动.bat",
            "jwxt_ics/__init__.py",
            "jwxt_ics/__main__.py",
            "jwxt_ics/config.py",
            "jwxt_ics/netclient.py",
            "jwxt_ics/timetable.py",
            "jwxt_ics/ics.py",
            "jwxt_ics/cdp.py",
            "jwxt_ics/qrlogin.py",
            "jwxt_ics/server.py",
            "jwxt_ics/cli.py",
            "jwxt_ics/static/index.html",
            "jwxt_ics/static/app.js",
            "jwxt_ics/static/style.css",
            "tests/test_config.py",
            "tests/test_parser.py",
            "tests/test_netclient.py",
            "tests/test_ics.py",
            "tests/test_server.py",
            "tests/test_cdp_mock.py",
            "tests/mock_cdp_server.py",
            "tests/validate_ics.py",
            "tests/test_acceptance.py",
        ]
        missing = [name for name in required if not (PROJECT_ROOT / name).is_file()]
        self.assertEqual(missing, [], f"缺少交付文件：{missing}")
        samples = sorted((PROJECT_ROOT / "samples").glob("*.ics"))
        self.assertGreaterEqual(len(samples), 2, "SPEC §7 要求 samples/ 至少 2 个示例 ICS")

    def test_requirements_only_allowed_dependencies(self) -> None:
        lines = [
            line.strip()
            for line in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(len(lines), 4, f"依赖应只有 4 个：{lines}")
        joined = "\n".join(lines).lower()
        for package in ("requests", "lxml", "websockets", "wxpython"):
            self.assertIn(package, joined)
        for forbidden in ("flask", "fastapi", "icalendar", "selenium", "pywin32", "django"):
            self.assertNotIn(forbidden, joined, f"禁止的依赖：{forbidden}")

    def test_start_bat_syntax_and_paths(self) -> None:
        text = (PROJECT_ROOT / "启动.bat").read_bytes().decode("utf-8")
        for snippet in ("chcp 65001", "%~dp0", "where python", "pip install -r requirements.txt", "python -m jwxt_ics"):
            self.assertIn(snippet, text, f"启动.bat 缺少：{snippet}")
        self.assertNotIn("C:\\word\\", text, "启动.bat 不应硬编码绝对路径")

    def test_readme_matches_actual_behavior(self) -> None:
        import re  # noqa: PLC0415

        text = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
        for snippet in (
            "python -m jwxt_ics check",
            "python -m jwxt_ics export",
            "python -m jwxt_ics login",
            "python -m jwxt_ics serve",
            "JWXT_BROWSER",
            "127.0.0.1:8765",
            "扫码",
            "Cookie",
        ):
            self.assertIn(snippet, text, f"README 缺少：{snippet}")
        # README 不得出现真实 ticket 值（允许占位/省略号）
        self.assertIsNone(
            re.search(r"wengine_vpn_ticketvpn_syucu_edu_cn=[A-Za-z0-9_\-]{12,}", text),
            "README 疑似泄露真实 cookie 值",
        )

    def test_spec_contains_week18_correction(self) -> None:
        spec = (PROJECT_ROOT / "SPEC.md").read_text(encoding="utf-8")
        self.assertIn("week_no=18", spec, "SPEC §5.3 应已更正为 week_no=18")
        self.assertIn("第18周", spec)


class TestSamples(_ProjectTest):
    """samples/ 下 ICS 样例必须通过独立校验（ics-writer 交付后启用）。"""

    def test_samples_exist_and_validate(self) -> None:
        samples = sorted((PROJECT_ROOT / "samples").glob("*.ics"))
        if not samples:
            self.skipTest("samples/ 尚无 .ics 样例，等待 ics-writer 交付")
        for path in samples:
            with self.subTest(sample=path.name):
                result = validate_ics.validate_ics_file(path)
                self.assertTrue(result.ok, f"{path.name} 校验失败：" + "；".join(result.errors))
                self.assertGreater(result.event_count, 0)
                self.assertGreaterEqual(result.timezone_count, 1)


class TestTeamModuleSuites(_ProjectTest):
    """队友模块单测必须全绿（SPEC §12：每个模块自测必须绿）。"""

    MODULES = (
        ("test_config.py", "tests.test_config"),
        ("test_parser.py", "tests.test_parser"),
        ("test_netclient.py", "tests.test_netclient"),
        ("test_ics.py", "tests.test_ics"),
        ("test_server.py", "tests.test_server"),
        ("test_cdp_mock.py", "tests.test_cdp_mock"),
    )

    def test_team_suites_green(self) -> None:
        existing = [
            module
            for filename, module in self.MODULES
            if (PROJECT_ROOT / "tests" / filename).is_file()
        ]
        if not existing:
            self.skipTest("队友测试文件尚未就绪")
        code, stdout, stderr = _run_cli(["-m", "unittest", *existing, "-v"], timeout=600)
        self.assertEqual(code, 0, "队友单测未全绿：\n" + (stdout + stderr)[-8000:])


class TestLiveAcceptance(_ProjectTest):
    """真实 cookie / 真实网络验收（SPEC §12.1）。默认跳过，设 JWXT_LIVE=1 显式运行。"""

    def setUp(self) -> None:
        super().setUp()
        if os.environ.get("JWXT_LIVE") != "1":
            self.skipTest("live 验收需显式设置环境变量 JWXT_LIVE=1")
        try:
            from jwxt_ics import config  # noqa: PLC0415
        except Exception as exc:
            self.skipTest(f"jwxt_ics.config 不可用：{exc}")
        self.config = config
        # 安全护栏：live 用例只读真实配置，禁止任何 env 覆盖（避免误写真实文件）
        self.assertIsNone(
            os.environ.get("JWXT_CONFIG"),
            "live 验收用例以只读方式使用真实配置，不应设置 JWXT_CONFIG",
        )
        real_path = (PROJECT_ROOT / ".data" / "config.json").resolve()
        self.assertEqual(
            Path(config.config_path()).resolve(),
            real_path,
            "live 验收应以真实 .data/config.json 为准",
        )
        cookie = config.load_config().get("cookie", "")
        if not cookie:
            self.skipTest(".data/config.json 未配置 cookie，先 python -m jwxt_ics login")

    def test_check_command(self) -> None:
        code, stdout, stderr = _run_cli(["-m", "jwxt_ics", "check"], timeout=180)
        self.assertEqual(code, 0, f"check 退出码 {code}\nstdout={stdout}\nstderr={stderr}")
        self.assertIn("第11周", stdout, "check 输出应包含当前周次 第11周")
        self.assertIn("14", stdout, "check 输出应包含课程数 14")
        cookie = self.config.load_config().get("cookie", "")
        self.assert_no_cookie_leak(stdout + stderr, cookie)

    def test_export_command_week11(self) -> None:
        workdir = self.case_dir("live-export")
        out = workdir / "kebiao_week11.ics"
        code, stdout, stderr = _run_cli(
            ["-m", "jwxt_ics", "export", "--date", "2026-11-04", "--out", str(out)],
            timeout=180,
        )
        self.assertEqual(code, 0, f"export 退出码 {code}\nstdout={stdout}\nstderr={stderr}")
        self.assertTrue(out.is_file(), "export 未生成 ICS 文件")
        result = validate_ics.validate_ics_file(out)
        self.assertTrue(result.ok, "真实导出 ICS 校验失败：" + "；".join(result.errors))
        self.assertEqual(result.event_count, 14, "week11 真实导出应有 14 个事件")
        self.assertGreaterEqual(min(result.start_dates), date(2026, 11, 2))
        self.assertLessEqual(max(result.start_dates), date(2026, 11, 8))
        cookie = self.config.load_config().get("cookie", "")
        self.assert_no_cookie_leak(stdout + stderr, cookie)

    def test_export_command_future_weeks(self) -> None:
        workdir = self.case_dir("live-export-future")
        out = workdir / "kebiao_future.ics"
        code, stdout, stderr = _run_cli(
            ["-m", "jwxt_ics", "export", "--date", "2026-11-04", "--future", "2", "--out", str(out)],
            timeout=300,
        )
        self.assertEqual(code, 0, f"export --future 退出码 {code}\nstdout={stdout}\nstderr={stderr}")
        result = validate_ics.validate_ics_file(out)
        self.assertTrue(result.ok, "；".join(result.errors))
        self.assertGreaterEqual(result.event_count, 28, "本周+2 周至少应有 28 个事件")
        self.assertGreaterEqual(min(result.start_dates), date(2026, 11, 2))
        self.assertLessEqual(max(result.start_dates), date(2026, 11, 22))


if __name__ == "__main__":
    unittest.main(verbosity=2)
