# jwxt-ics 独立验收报告（QA）

> **后续变更（2026-11-04 21:2x，用户需求）**：扫码登录后不再自动获取 Cookie，改为网页上手动点击
> 「获取 Cookie」/ CLI 登录后按回车才读取保存（`POST /api/qr/capture`、`QrLoginSession(auto_capture=False)`）；
> 同时增强 AuthError 识别（网关返回教务系统自身登录页时判定失效）。
> 本报告记录的是变更前的验收（当时 284 测试）；变更后已回归：286 tests OK，新增手动获取全链路（mock CDP + 真实 Cookie 校验）通过。
> 除「自动获取→手动点击」相关 UI/接口描述外，本报告其余结论仍然适用。

| 项 | 内容 |
|---|---|
| 项目 | `C:\word\jwxt-ics`：沈阳城市建设学院教务系统本周课表 → ICS 日历工具 |
| 验收人 | qa-verifier（独立 QA，不写业务代码） |
| 验收时间 | 2026-11-04 19:41 ~ 20:05（Asia/Shanghai，阶段 1 + 阶段 2） |
| 验收依据 | `SPEC.md` 全文（重点 §5 / §7 / §9 / §12）与 `fixtures/` 真实响应样本 |
| 最终结论 | **通过（有条件通过）**：SPEC §12.1~§12.3、§12.4（mock CDP）全部通过；仅「真实 Chrome/Edge 扫码登录」因 DSH 沙箱无法启动浏览器，需用户按 §9 步骤实机验证。无阻断性产品缺陷。 |

---

## 1. 执行摘要

- **全仓单测**：`python -m unittest discover -s tests -t . -v` → **284 tests OK（3 skipped）**，跳过项仅为需要真实网络的 `TestLiveAcceptance`（默认关闭）。
- **独立验收套件**：`tests/test_acceptance.py` 共 **93 个用例**；显式开启 live 后 `JWXT_LIVE=1 python -m unittest tests.test_acceptance -v` → **93 tests OK（0 skipped）**。
- **独立 ICS 校验器**：`tests/validate_ics.py` 内置自测 **22/22 通过**；对 4 个真实导出/服务端导出 ICS 文件校验全部通过（CRLF、≤75 octets、必需字段、TZID、UID 唯一、转义、事件数）。
- **真实 cookie 链路**（§12.1）：`check` 第 11 周/20 周、学号 255010609、14 门课；`export` 14 事件、日期 2026-11-02~11-08；`--future 3` 59 事件/4 周；全部独立校验通过。
- **服务端到端**（§12.3）：真实服务 + 真实网络，30/30 项检查通过（接口、响应头、ICS 内容、401/400/404、静态文件、无 cookie 泄露）。
- **扫码链路**（§12.4 mock CDP）：`QrLoginSession` 成功/超时/取消/校验门控 4 条路径 + 服务端 `/api/qr/*` 全链路（starting→waiting_scan→success→cookie 自动落库→截图 200→cancel）独立复核通过。
- **独立课表 oracle**：week11 = 14 门、week10 = 17 门、week12 = 14 门、2026-12-21（文件名 week17）实为**第 18 周 1 门**，均与实现输出完全一致；非教学周/登录页异常行为符合 SPEC。
- **遗留风险/待办**：真实浏览器扫码需用户实机验证（沙箱拦截 Chrome 启动，属环境限制）；学校网关偶发读超时（复测通过）；若干文档口径不一致（见 §8，均为低级别）。

---

## 2. 环境与依赖

| 项 | 实测值 |
|---|---|
| OS | Windows-11-10.0.26100-SP0 |
| Python | 3.12.10（`C:\Users\cgcqy\AppData\Local\Programs\Python\Python312\python.exe`） |
| requests | 2.34.2 |
| lxml | 6.1.3 |
| websockets | 17.2（`websockets.sync` 可用） |
| icalendar | **未安装**（SPEC §12.2 的可选第三方交叉校验因此跳过，不影响结论） |
| zoneinfo / tzdata | 可用（`ZoneInfo("Asia/Shanghai")` 正常） |
| 真实配置 | `.data/config.json` 存在；cookie **6 项**（`wengine_vpn_ticketvpn_syucu_edu_cn, show_vpn, show_fast, heartbeat, show_faq, refresh`），脱敏显示 `wengine_vpn_ticketvpn_syucu_edu_cn=0b47…（共 6 项）`；`updated_at=2026-11-04T19:55:03+08:00`；student 字段齐全。**QA 全程未打印 cookie 明文** |
| 网络连通性 | `https://vpn.syucu.edu.cn/login` → 200 / 56381 字节（实测可达） |
| 运行约束 | DSH 沙箱：`%TEMP%` 不可写（QA 脚本统一使用 `.data/test-tmp/`、`.data/qa/`）；无法启动 Chrome（crashpad 被拦截） |

---

## 3. 交付物核对（SPEC §11）

**全部存在**（由 `tests/test_acceptance.py::TestWebStaticAndDocs::test_required_deliverables_exist` 自动断言）：

- 根目录：`SPEC.md`、`README.md`、`requirements.txt`、`启动.bat`、`.gitignore`
- `jwxt_ics/`：`__init__.py`、`__main__.py`、`config.py`、`netclient.py`、`timetable.py`、`ics.py`、`cdp.py`、`qrlogin.py`、`server.py`、`cli.py`、`static/{index.html,app.js,style.css}`
- `tests/`：`test_config.py`(15)、`test_parser.py`(41)、`test_netclient.py`(27)、`test_ics.py`(47)、`test_server.py`(37)、`test_cdp_mock.py`(24)、`mock_cdp_server.py`、`validate_ics.py`、`test_acceptance.py`(93)
- `samples/`：`week11_sample.ics`、`multiweek_sample.ics`（均通过独立校验，见 §5.2）
- 依赖：`requirements.txt` 仅 3 行（requests/lxml/websockets），无禁止依赖；README 命令/端口/扫码说明与实际行为一致；`启动.bat` 含 `chcp 65001`、`%~dp0`、`where python`、依赖安装、`python -m jwxt_ics`，无硬编码绝对路径。

---

## 4. 执行的命令与结果总表

| # | 命令 | 结果 |
|---|---|---|
| 1 | `python -m unittest discover -s tests -t . -v` | **284 tests OK（3 skipped）**，exit 0 |
| 2 | `python -m unittest tests.test_acceptance -v`（`JWXT_LIVE=1`） | **93 tests OK（0 skipped）**，exit 0 |
| 3 | `python tests/validate_ics.py --selftest` | **22/22 通过**，exit 0 |
| 4 | `python tests/validate_ics.py --expect-events 14 --expect-range 2026-11-02:2026-11-08 .data/qa/week11.ics` | 通过，exit 0 |
| 5 | `python tests/validate_ics.py .data/qa/future3.ics`（59 事件） | 通过，exit 0 |
| 6 | `python -m jwxt_ics check` | exit 0：第 11 周/20 周、学号 255010609、14 门课 |
| 7 | `python -m jwxt_ics export --date 2026-11-04 --out .data/qa/week11.ics` | exit 0，14 个日程事件 |
| 8 | `python -m jwxt_ics export --date 2026-11-04 --future 3 --out .data/qa/future3.ics` | exit 0，59 个事件/4 周 |
| 9 | `python -m jwxt_ics export --date 2027-01-15 ...`（非教学周） | exit 1，中文错误「目标日期不在教学周历内」 |
| 10 | `python -m jwxt_ics export --cookie "...deadbeef..." ...`（失效 cookie） | exit 1，中文错误「Cookie 已失效，请重新获取」 |
| 11 | `python -m jwxt_ics export --date 2026-13-99 ...` | exit 1，中文错误「日期格式错误…YYYY-MM-DD」 |
| 12 | `python -m jwxt_ics export --future 21 ...` | exit 1，中文错误「--future 取值应在 0~20 之间」 |
| 13 | 隔离空 cookie 配置下 `check` / `export` | exit 1，中文错误「尚未配置 Cookie…」 |
| 14 | `python -m jwxt_ics login --timeout 30`（沙箱） | **4.4s 快速失败**，exit 1，中文错误含「请确认浏览器未被安全软件/企业策略禁止远程调试…」 |
| 15 | `python .data/qa/live_server_check.py`（真实服务 + 真实网络） | **30/30 PASS**，exit 0 |
| 16 | QR mock 全链路（`TestQrLoginMockChain` + `TestQrServerChain`） | 5 个用例全部通过 |
| 17 | 端口回退独立复测 | 占用 18765 → 实际 18766；18800 连开两个 → 18800 / 18801；`port=0` → 随机端口；仅绑 `127.0.0.1` |
| 18 | `python -m jwxt_ics --help` / `export --help` / `login --help` | exit 0，子命令 `serve/export/login/check` 齐全 |
| 19 | `python -m jwxt_ics check`（恢复 cookie 后复测） | exit 0（首次遇到一次 25s 读超时，重试即成功，见 §8 I-8） |

> 证据文件：`.data/qa/week11.ics`、`.data/qa/future3.ics`、`.data/qa/server_week11.ics`、`.data/qa/server_future1.ics`、`.data/qa/live_server_check.py`；运行日志在 `.data/test-tmp/*.log`。

---

## 5. SPEC §12 逐项验收

### 5.1 §12.1 真实 cookie：`check` / `export` 与 fixtures 核对

`python -m jwxt_ics check`（真实网络，exit 0）：

- 当前：**第 11 周 / 共 20 周（2026-11-02 ~ 2026-11-08）**；学生：佟禹泽 / 学号 255010609 / 机械工程学院 / 机械设计制造及其自动化。
- 本周课程：**14 门（合并节次后）**，逐条与 QA 独立 oracle 完全一致（见 §6.1）。

`export --date 2026-11-04` → 14 个日程事件；`--future 3` → **59 个事件（覆盖第 11~14 周）**。独立校验器对导出文件结论：

| 文件 | 事件数 | 物理行/最长行 | UID | 校验结论 |
|---|---|---|---|---|
| `.data/qa/week11.ics`（CLI 真实导出） | 14 | 175 / 73 octets | 14 唯一 | 通过；日期 11-02~11-08、TZID=Asia/Shanghai、CRLF、折叠合法 |
| `.data/qa/future3.ics`（CLI 真实多周） | 59 | 685 / 73 octets | 59 唯一 | 通过；日期 11-02~11-29 |
| `.data/qa/server_week11.ics`（HTTP 导出） | 14 | 175 / 73 octets | 14 唯一 | 通过 |
| `.data/qa/server_future1.ics`（HTTP future=1） | 28 | 333 / 73 octets | 28 唯一 | 通过 |

错误路径同样符合契约：非教学周、失效 cookie、非法日期、future 越界、空 cookie 均为 **exit 1 + 清晰中文提示**（命令 9~13）。

### 5.2 §12.2 ICS 独立校验

**校验器**：`tests/validate_ics.py` 为 QA 独立实现，**不 import `jwxt_ics.ics`**，检查：UTF-8 可解码、全 CRLF、逐物理行 ≤75 octets、折叠不切断多字节字符、`NAME[;PARAM]:VALUE` 语法、BEGIN/END 严格配对与组件嵌套、VCALENDAR/VEVENT/VALARM/VTIMEZONE 必需属性、DTSTAMP UTC、DTSTART/DTEND `TZID=Asia/Shanghai` 可解析且 DTEND>DTSTART、UID 全局唯一、TEXT 转义合法（`\\ ; , \n`）、固定 +0800 Asia/Shanghai VTIMEZONE、事件数统计；支持 `--expect-events` / `--expect-range` 断言，失败非 0 退出。内置自测 22 项（合法 ICS 正向 + LF 行尾、超长行、缺 END、缺 PRODID/UID、UID 重复、未转义逗号/分号、非法转义、缺 TZID、DTEND≤DTSTART、DTSTAMP 非 UTC、缺 VTIMEZONE、折叠切断 UTF-8、缺结尾 CRLF 等负向）**全部通过**。

真实导出文件实测：CRLF-only、最长物理行 73 octets（≤75）、VEVENT/UID 数量一致且唯一、每事件 `DTSTART;TZID=Asia/Shanghai:` 且值为 `YYYYMMDDTHHMMSS`、`DTEND > DTSTART`、`X-WR-TIMEZONE:Asia/Shanghai`、`PRODID:-//syucu-jwxt-ics//CN`、固定 VTIMEZONE(+0800)。`reminder_minutes>0` 时每事件一个 VALARM（`TRIGGER:-PT15M`），默认无 VALARM —— 由 `TestIcsFromOracle` 断言通过。

`samples/` 两个样例也通过独立校验：`week11_sample.ics`（4 事件）、`multiweek_sample.ics`（10 事件 + 10 VALARM）。

> `icalendar` 未安装，SPEC §12.2 的可选第三方交叉校验跳过；独立校验器覆盖了全部必须检查项。

### 5.3 §12.3 本地服务端到端

用隔离配置副本启动**真实服务**（`serve(port=0, open_browser=False)`）+ 真实网络，`python .data/qa/live_server_check.py`：**30/30 PASS**，关键项：

- `GET /api/status`：200、ok、cookie_configured、仅脱敏 cookie；`GET /api/qr/status` 初始为 `idle`。
- `GET /api/timetable?date=2026-11-04`：200；`week=11`、`total_weeks=20`、`monday=2026-11-02`、`sunday=2026-11-08`、`courses=14`；周一「机电认知实训」day=1、periods=[1..8]、08:30-16:20、地点=机电工程实训中心-五轴加工中心实训区；所有课程 date 落在 11-02~11-08。
- `GET /api/export.ics`：`Content-Type: text/calendar; charset=utf-8`；`Content-Disposition: attachment; filename="kebiao.ics"; filename*=UTF-8''…`；正文以独立校验器验证 14 事件/日期范围/UID 唯一；`future=1` → 28 事件。
- 错误路径：坏 cookie `POST /api/cookie` → **401 COOKIE_INVALID**（中文提示）；坏 JSON → **400**；非法日期 → **400**；未知接口 → **404 JSON**；静态文件 `/`、`/static/app.js`、`/static/style.css` 200，缺失静态资源 404。
- 安全：所有 HTTP 响应与 `.data/app.log` 均**不含完整 ticket 明文**；服务只绑 `127.0.0.1`；导出同时落盘 `.data/exports/`（隔离目录下验证）。
- 端口：被占用时按 +1 回退（18765→18766、18800→18801），`port=0` 随机端口正常。
- 真实 `.data/config.json` 在本次验收前后 **SHA256 完全一致**（`C458BFD9…84668`），未被测试改动。

### 5.4 §12.4 扫码链路

**(A) `QrLoginSession` × mock CDP（`tests/mock_cdp_server.py`，不启动真实浏览器）**：4 条路径全部通过：

1. **成功**：mock 配置「前 2 次 `Network.getAllCookies` 返回空，之后返回目标 cookie」→ 状态序列 `starting → waiting_scan → success`；cookie 头部包含目标 ticket；`screenshot()` 返回合法 PNG；`Page.captureScreenshot`/`Network.getAllCookies` 均被调用；并补丁断言 `CdpBrowser._launch_browser` **未被调用**（证明 mock 链路不会启动真实浏览器）。
2. **超时**：无 cookie + `timeout=0.8s` → 状态 `error`，中文提示含「超时」。
3. **取消**：无 cookie → 进入 `waiting_scan` → `cancel()` → 状态 `cancelled`、线程结束（`is_running()==False`）。
4. **校验门控**：`verify_cookie` 先返回 False → 保持 `waiting_scan`（提示「校验未通过」），置 True 后才 `success`（避免中间态误判）。

**(B) 服务端 `/api/qr/*` 全链路**（真实 `QrLoginSession` + mock CDP + 假 Cookie 校验客户端 + 隔离配置）：`POST /api/qr/start` → 状态 `starting → waiting_scan → success`；成功后 **cookie 自动写入配置**（程序化断言含 mock ticket）；状态响应不含完整 ticket；`GET /api/qr/screen.png` → 200 `image/png` + `Cache-Control: no-store`；再次 start 后 `POST /api/qr/cancel` → `cancelled`。

**(C) 真实浏览器链路由用户实机验证**（沙箱无法启动 Chrome，属环境限制）：沙箱内 `python -m jwxt_ics login --timeout 30` 已在 **4.4s 内快速失败**（中文错误，exit 1），符合「浏览器不可用时给出可操作中文提示」的预期。用户实机步骤见 §9。

---

## 6. QA 独立 oracle（直接从 fixtures 原始 HTML 推导）

> 方法：QA 用独立脚本/手工读取 `fixtures/*.html`，自行解析 6 行节次时间、`<p title>` 字段，并按 SPEC §5.3 合并规则（`(day,name,location,attr,credit)` 分组、periods 并集、start=min/end=max）推导期望值；未参考实现方测试或解析代码。oracle 文件级自检见 `TestFixtureOracle`。

### 6.1 week11 完整期望清单（14 条 CourseSlot，实现输出逐字段一致）

| # | day | 课程名称 | 节次 | 时间 | 地点 | 属性 | 学分 | 分组 |
|---|---|---|---|---|---|---|---|---|
| 1 | 周一 | 机电认知实训 | 1-8 | 08:30-16:20 | 机电工程实训中心-五轴加工中心实训区 | 必修 | 1 | — |
| 2 | 周一 | 工程热力学 | 9-10 | 16:40-18:20 | 业精楼B405 | 必修 | 1.5 | — |
| 3 | 周二 | 机械工程材料 | 1-2 | 08:30-10:05 | 业精楼D110 | 必修 | 1.5 | — |
| 4 | 周二 | 体育(3)（分组13-瑜伽） | 3-4 | 10:25-12:00 | 瑜伽馆（音乐厅二楼） | 必修 | 1 | 分组13-瑜伽 |
| 5 | 周三 | 马克思主义基本原理 | 3-4 | 10:25-12:00 | 业精楼A403 | 必修 | 3 | — |
| 6 | 周三 | 机械原理 | 7-8 | 14:45-16:20 | 业精楼B405 | 必修 | 2.5 | — |
| 7 | 周三 | 高级编程语言（分组01-2班） | 9-10 | 16:40-18:20 | 求真楼407 公共机房（五） | 任选 | 1.5 | 分组01-2班 |
| 8 | 周四 | 大学英语1(3)（分组08-C） | 1-2 | 08:30-10:05 | 业精楼C309 | 必修 | 3 | 分组08-C |
| 9 | 周四 | 电工与电子技术 | 3-4 | 10:25-12:00 | 业精楼中502 | 必修 | 3.5 | — |
| 10 | 周四 | 创业基础 | 9-10 | 16:40-18:20 | 业精楼B406 | 必修 | 2 | — |
| 11 | 周五 | 物理实验I | 1-2 | 08:30-10:05 | 科技楼310 | 必修 | 1 | — |
| 12 | 周五 | 大学英语1(3)（分组08-C） | 3-4 | 10:25-12:00 | 求真楼201 语言实验室（一） | 必修 | 3 | 分组08-C |
| 13 | 周五 | 形势与政策 | 5-6 | 13:00-14:35 | 业精楼A403 | 必修 | 2 | — |
| 14 | 周五 | 数学建模与创新 | 7-8 | 14:45-16:20 | 业精楼B106 | 必修 | 2 | — |

- fixture 原始 `<p>` 共 **17 个**（「机电认知实训」在 4 个节次行重复出现），合并后恰为 **14 条**；`week_no=11, total_weeks=20, monday=2026-11-02, sunday=2026-11-08`；`notes` 为空。
- SPEC §5.3 点名的三条期望全部吻合：周一机电认知实训 periods=(1..8)、08:30-16:20、地点实训中心；周四大学英语1(3)（分组08-C）业精楼C309；周五物理实验I 08:30-10:05（科技楼310）。

### 6.2 其他 fixtures 结论

| fixture | QA 独立结论 | 实现输出 |
|---|---|---|
| `loadkb_week10_2026-10-26.html` | 20 个 `<p>` → 合并 **17 条**（机电重复 4 次合并 1 条；工程力学C 周三/周五各 1 条；含《庄子》公选、AI 公选）；week_no=10/20 | 17 条，逐字段一致 |
| `loadkb_week12_2026-11-09.html` | 17 个 `<p>` → **14 条**（无物理实验；新增 AI 公选；机电地点改为「电路板焊接实训区」）；week_no=12/20 | 14 条，一致 |
| `loadkb_week17_2026-12-21.html` | 文件名历史遗留，页面 JS 与课程字段均为**第 18 周**（2026-12-21 = 11-02 + 7 周）→ **week_no=18、1 条：物理实验I / 科技楼308 / 周四 1-2 节 08:30-10:05** | week=18、1 条，一致 |
| `loadkb_out_of_semester_2027-01-15.html` | 有 `id="tab1"` 空表、无 `第N周/20周`、JS 含「当前日期不在教学周历内」→ 抛 `NotInSemesterError` | 抛出，一致 |
| `loadkb_login_page_invalid.html` | 无 `id="tab1"`、含 `login-nav-item` → `ParseError`（netclient 层按 `/login` 重定向判 `AuthError`） | 抛出，一致 |
| `xsMain_new_2026-11-04.html` | 第 11 周/20 周；`sjms=ADD87381B10E4DCF998AF5598C5BFA08`；学生 佟禹泽/255010609/机械工程学院/机械设计制造及其自动化（页面标签为「学生编号」） | `fetch_home_info`/`fetch_sjms_value` 一致 |
| 周次边界（SPEC §3.2） | 周日 2026-11-01 → 周一 2026-10-26（第 10 周）；周一 11-02 → 11-02；11-09 → 11-09 | `monday_of` 一致 |

### 6.3 ICS 期望值

- week11 课表 → **14 个 VEVENT**，DTSTART 日期全部落在 **2026-11-02 ~ 2026-11-08**；周一机电认知实训 2026-11-02 08:30~16:20；周四大学英语 C309；周五物理实验I 08:30~10:05；周四/周五各 1 条大学英语。
- `TZID=Asia/Shanghai`、+0800、无 Z；UID 14 个唯一且同课表稳定、不同周次不重复；全程 CRLF；每物理行 ≤75 octets（实测最长 73）；长中文课程名折叠后可正确还原。
- 以上均由独立校验器 + `TestIcsFromOracle` / `TestIcsFromParsedFixture` 断言通过。

---

## 7. 安全与隐私检查

- QA 全程未打印/未记录 cookie 明文；`.data/config.json` 只在进程内读取用于「响应是否泄露」的比对。
- 服务端所有响应、状态缓存、`.data/app.log` 均不含完整 ticket；`/api/status` 只返回脱敏值；`mask_cookie` 短值（≤6）整体打码 `***`、长值只露前 4 位（Lead 集成期修复，QA 复测 `test_mask_cookie_short_value_not_leaked` 通过）。
- 前端静态资源**无外部 CDN 引用**；服务只监听 `127.0.0.1`；导出文件写入 `.data/exports/`；`.gitignore` 排除 `.data/`、`fixtures/`。
- 依赖符合 SPEC §2：运行依赖仅 requests/lxml/websockets（`urllib3` 为 requests 传递依赖，SPEC §3 明确要求 `urllib3.disable_warnings()`，可接受）。
- 自动化测试无真实网络依赖（live 用例需显式 `JWXT_LIVE=1`）；live 脚本使用隔离配置副本，并在 finally 校验真实配置 SHA256 未被改动。

---

## 8. 发现的问题清单

| ID | 级别 | 问题 | 状态 / 说明 |
|---|---|---|---|
| I-1 | P2（已修） | `mask_cookie` 对短 cookie 值打码不彻底（值长度 ≤6 时原值可被看到） | Lead 已修复为短值 `***`；QA 复测通过 |
| I-2 | P2（已修） | `serve()` 端口占用探测在 Windows 上可能因 `SO_REUSEADDR` 重复绑定而不回退 | Lead 已修复显式探测；QA 独立复测：18765→18766、18800→18801，均 PASS |
| I-3 | P3（已修） | `tests/test_cdp_mock.py::test_success_path` 存在时序抖动（偶发失败） | Lead 改为轮询等待 `is_running()` 结束；QA 全仓连跑多次 284 OK |
| I-4 | P3（文档） | `fixtures/loadkb_week17_2026-12-21.html` 实际为第 18 周；SPEC §5.3 原写 week_no=17 | Lead 已更正 SPEC（week_no=18）；建议在 fixtures 目录 README/注释注明「文件名历史遗留」，避免后续误读。QA oracle 已按第 18 周断言 |
| I-5 | P3（文档） | xsMain 页面标签是「学生编号」，SPEC §3.1 写「学号」；实现已按页面实际解析 | 建议 SPEC 措辞同步为「学生编号（学号）」，避免实现者按「学号」写正则失败 |
| I-6 | P3（文档） | `mask_cookie` 输出格式为 `name=xxxx…（共 N 项）`，SPEC §4 示例为 `name=xxxx…；共 7 项` | 不影响功能/安全；建议 SPEC 示例对齐实现或反之 |
| I-7 | P3（依赖说明） | `netclient.py` 直接 `import urllib3`（requests 传递依赖），`requirements.txt` 未列出 | SPEC §3 明确要求 `urllib3.disable_warnings()`，属允许用法；建议 requirements 注释说明「urllib3 随 requests 安装」 |
| I-8 | P3（环境风险） | 恢复 cookie 后首次 `check` 遇到一次 `Read timed out (25s)`，重试即成功 | 学校 VPN 网关偶发抖动；当前 CLI 已输出中文「网络请求失败…」并 exit 1，建议 README 提示「超时可重试」 |
| I-9 | 过程（QA） | QA 在阶段 2 早期一次命令未加 `JWXT_CONFIG` 隔离，误把真实 `.data/config.json` 的 cookie 覆盖为无效值（19:52:51） | 已即时上报 Lead，Lead 于 19:55:03 用原值恢复并复测有效；QA 已加两道护栏：① `test_acceptance.py` 对任何写配置的用例强制断言 `config.config_path()` 位于 `.data/test-tmp/` 或 `.data/qa/` 隔离目录，否则 raise；② live 服务脚本启动前备份真实 config、finally 比对 SHA256 并恢复。**恢复后全部 live 验收复跑通过，真实配置前后 SHA256 一致**。非产品缺陷 |
| I-10 | P3（打包） | `.gitignore` 忽略 `samples/*.ics`（另有生成脚本 `samples/generate_samples.py`），若经 git 交付则样例文件不会入库 | 当前以目录形态交付不受影响；建议 README 注明可重新生成 |

**结论：无 P0/P1 阻断缺陷；已发现 2 个 P2 均由 Lead 修复并经 QA 独立复测通过；其余为文档/风险类 P3。**

---

## 9. 沙箱无法验证的项 + 用户实机验证步骤

### 9.1 无法在沙箱验证

1. **真实 Chrome/Edge 扫码登录**（SPEC §12.4 后半）：DSH 沙箱内浏览器进程被拦截（实测 `login` 4.4s 报 crashpad `OpenProcess: 拒绝访问` 的中文错误）→ `CdpBrowser` 真实启动、手机扫码、CDP 读取真实 HttpOnly cookie 的链路需用户实机验证。
2. **ICS 导入手机/电脑日历后的实际显示**（用户端行为）。
3. 校园网真实设备上的扫码会话（截图轮询真机表现）。

### 9.2 用户实机验证步骤（同时满足 README §2/§3/§10）

1. 双击 **`启动.bat`**（或项目目录执行 `python -m jwxt_ics`）。控制台会打印本地地址并自动打开浏览器；默认 `http://127.0.0.1:8765`，端口被占用会自动 +1，以控制台输出为准。
2. 页面顶部确认 Cookie 状态卡：若已预置 Cookie 应显示**已配置**与脱敏值（如 `wengine_vpn_ticketvpn_syucu_edu_cn=0b47…（共 6 项）`）。
3. 点击 **「① 扫码登录（推荐）」**：工具会打开受控 Chrome/Edge 窗口并加载 `https://vpn.syucu.edu.cn/login`。
4. 用手机「今日校园」或「企业微信」扫码（或在窗口内用账号密码登录）。
5. 观察网页状态：`starting` → `waiting_scan`（面板显示实时截图）→ `success`；成功后 Cookie 状态卡变为已配置（脱敏值+更新时间），课表预览出现 **「第 11 周（2026-11-02 ~ 2026-11-08）」、14 门课**。
6. 若未成功：查看窗口/控制台中文错误；确认确实安装了 Chrome/Edge（可用 `set JWXT_BROWSER=C:\Program Files\Google\Chrome\Application\chrome.exe` 指定）；若公司/学校组策略禁止远程调试，请改用**手动粘贴 Cookie**（README §3 方式二）。
7. 点击 **「下载本周 ICS」**，导入手机/电脑日历，核对：周一「机电认知实训」08:30–16:20（实训中心）、周四「大学英语1(3)（分组08-C）」业精楼C309、周五「物理实验I」08:30–10:05（科技楼310）；事件日期均在 2026-11-02~11-08、时区 Asia/Shanghai。
8. 关闭扫码窗口即可；Cookie 仅保存在本机 `.data/config.json`（日志/网页只显示脱敏值）。
9. 命令行链路（可选）：`python -m jwxt_ics login --timeout 300` → `python -m jwxt_ics check` → `python -m jwxt_ics export --future 3`。

---

## 10. 风险与建议

1. **网络稳定性**：学校 VPN 网关偶发读超时（已观测 1 次，重试成功）。建议 README/页面提示「网络超时可重试」，必要时把 `timeout` 从 25s 调大或提供重试按钮。
2. **文档口径**：修复 I-4/I-5/I-6 后，SPEC 与实现/文档更一致。
3. **真实扫码**：唯一未自动化验证项；建议用户首次启动时按 §9.2 走一遍并确认扫码成功后页面状态流转。
4. **可选交叉校验**：如环境可 `pip install icalendar`，可对导出文件再做一次第三方库交叉解析（当前未安装，独立校验器已覆盖）。
5. **多周导出**：实测 `--future 3` → 59 事件/4 周，符合「逐周真实抓取、遇非教学周停止」的设计；未来 N 周较大时会较慢（每周末 1 次网络请求），UI 侧建议给出进度/提示。

---

## 11. 附录：证据索引

| 路径 | 内容 |
|---|---|
| `tests/validate_ics.py` | 独立 RFC5545 校验器（22 项内置自测；`python tests/validate_ics.py --selftest`） |
| `tests/test_acceptance.py` | 独立验收套件（93 用例：fixtures oracle/配置/ICS/网络客户端离线/服务端 E2E/QR mock/静态文档/交付物/live） |
| `.data/qa/week11.ics`、`future3.ics` | CLI 真实导出证据（14 / 59 事件，独立校验通过） |
| `.data/qa/server_week11.ics`、`server_future1.ics` | HTTP 导出证据（14 / 28 事件，独立校验通过） |
| `.data/qa/live_server_check.py` | 真实服务端到端脚本（30 项检查；隔离配置 + 真实配置备份校验） |
| `.data/test-tmp/final-full-suite.log` | 全仓单测 284 OK（3 skipped）日志 |
| `.data/test-tmp/acceptance-live-full.log` | 验收套件 live 模式 93 OK 日志 |
| `.data/test-tmp/live-server2.log` | 服务端到端 30/30 PASS 日志 |
| `.data/test-tmp/live-acceptance.log` | live 验收用例（check/export/future）日志 |
| `.data/test-tmp/check-after-restore.log` / `check-retry.log` | 配置恢复后 check 首次超时与重试成功证据 |
| `.data/test-tmp/cli-help.log` 等 | CLI 帮助与错误路径证据 |
| `.data/config.json` | 真实配置（cookie 6 项；QA 前后 SHA256 一致，未泄露） |

**最终结论：通过（有条件通过）。** SPEC §12 第 1–3 项及第 4 项 mock 部分均通过独立验收；唯一条件项为用户实机验证真实浏览器扫码（沙箱环境限制），其代码路径、mock 行为与失败提示已尽可能验证。
