# jwxt-ics 开发规范（团队契约）

> 项目根目录：`C:\word\jwxt-ics`。所有代码、测试、文档都在此目录下。
> 本文是并行开发的唯一契约。接口、字段名、行为必须与本文一致；实现内部可自由优化。

> **变更记录 2026-11-04（用户需求）**：扫码登录后**不再自动获取 Cookie**，改为需要用户手动点击
> 「获取 Cookie」才读取/校验/保存（避免抓到登录过程中的临时 Cookie）。对应：
> `QrLoginSession(auto_capture=False)` + `capture_cookie()`；新增 `POST /api/qr/capture`；
> 网页在等待登录阶段显示「获取 Cookie」按钮；CLI `login` 改为登录后按回车手动获取；
> 并增强 AuthError 识别（VPN 会话失效时网关返回的教务系统自身登录页）。

> **变更记录 2026-12-17（用户需求）**：新增考试安排（教务系统「考试安排查询」
> `/jsxsd/xsks/xsksap_query` → POST `/jsxsd/xsks/xsksap_list`）解析与 ICS 导出。
> 对应：`jwxt_ics/exam.py`、`JwxtClient.fetch_exam_schedule()`；
> `GET /api/exams`、`GET /api/exams.ics`、`GET /api/export.ics?...&exams=1`；
> 网页新增「考试安排」区域与「同时包含考试安排」勾选；CLI 新增 `exams` 与 `export --exams`。

> **变更记录 2026-12-17（修复）**：exe 原生窗口空白——`desktop.py` 把
> `WEBVIEW2_USER_DATA_FOLDER` 显式设为 `.data/webview-profile`（退出随数据目录清理），
> 并在 WebView2 加载超时/出错时回退到内置 Chromium 窗口；新增 `tests/test_desktop.py`。

## 1. 目标

做一个 Windows 本地小工具，把「沈阳城市建设学院 教务系统（网瑞达 WebVPN + 正方 jsxsd）」首页的**本周课表**抓下来，生成标准 `.ics` 文件，可导入手机/电脑日历。

两个能力：
1. **Cookie 输入**：手动粘贴 cookie 字符串（用户从浏览器 DevTools 复制），或从配置文件读取。
2. **扫码获取 Cookie**：工具启动一个受控的 Chrome/Edge 窗口打开 VPN 登录页，用户在窗口里用手机扫码（今日校园/企业微信/钉钉）或账号密码登录；工具通过 Chrome DevTools Protocol 轮询浏览器 Cookie，自动拿到 `wengine_vpn_ticketvpn_syucu_edu_cn`，无需手动复制。

GUI：本地 HTTP 服务 + 单页网页，`python -m jwxt_ics` 启动后由 **wxPython + 系统 WebView2 原生窗口**承载（不再打开系统浏览器）；`--no-browser` 仅启动服务，`--browser` 可回退浏览器模式。另有 CLI `python -m jwxt_ics export ...`。

## 2. 环境与依赖

- Windows，Python 3.12（命令 `python` 在 PATH 中）。
- 已安装可用：`requests 2.34+`、`lxml`、`websockets 17+`（含 `websockets.sync`）、`qrcode`、`Pillow`。
- 工具运行依赖只允许这四个第三方包：`requests`、`lxml`、`websockets`、`wxPython`（仅用于 Windows 原生窗口承载前端）。其余一律用标准库。**不要**引入 flask/fastapi/icalendar/pywin32/selenium 等。
- 无外网 CDN 资源（前端不能引 CDN，离线可用）。
- 终端是 Windows 中文控制台（cp936），print 中文可以，但不要 print emoji；文件写入统一 UTF-8。

## 3. 网络与协议事实（已实测，2026-11-04）

默认基础地址（注意路径里是 VPN 加密应用前缀）：

```python
DEFAULT_BASE_URL = "https://vpn.syucu.edu.cn/https/77726476706e69737468656265737421fae00f8f3e256b45300d8db9d6562d"
```

- 请求头建议：`User-Agent` 用桌面 Chrome UA；`Referer` = `{base}/jsxsd/framework/xsMain_new.jsp?t1=1`。
- TLS 证书：老式 VPN，`requests` 里需要 `verify=False`（并 `urllib3.disable_warnings()`）。
- 响应编码 UTF-8（headers 声明 `text/html;charset=UTF-8`），按 utf-8 解码（`errors="replace"`）。

### 3.1 主页（拿「时间模式」值 + 学生信息 + 当前周）

`GET {base}/jsxsd/framework/xsMain_new.jsp?t1=1`

- 含 `<select name="sjms" id="sjms">`，其中 `<option value="ADD87381B10E4DCF998AF5598C5BFA08">默认节次模式</option>` → **默认时间模式值**，应优先从页面提取，失败用常量兜底（见 `config.DEFAULT_SJMS_VALUE`）。
- 含学生信息：`学号` = `255010609`（示例）、`姓名`、`学院`、`专业` 等，HTML 结构形如：
  `<div class="f14 blue middletopdwxxxtit">学号：</div><div class="middletopdwxxcont">255010609</div>`
- 含当前周次：`<span class="main_text main_color">第11周</span>/20周`

### 3.2 本周课表 AJAX（核心）

`GET {base}/jsxsd/framework/main_index_loadkb.jsp?rq=YYYY-MM-DD&sjmsValue=<值>`

- `rq`：该周内任意一天（本工具用目标周的周一，最稳）。服务端按 `rq` 所在教学周返回整周课表。
- `sjmsValue`：3.1 提取的默认值。
- POST 同样可用，但统一用 GET。
- 返回 HTML 片段（约 7–13 KB），真实样本见 `fixtures/loadkb_week11_2026-11-02.html`。

**周次边界（实测）**：以周一为一周开始。
- `rq=2026-11-01`（周日）→ 第10周；`rq=2026-11-02`（周一）→ 第11周；`rq=2026-11-09` → 第12周。
- 因此：`week_monday = rq - (rq.weekday())`（Python `date.weekday()`，周一=0）。
- 周次/总周数从响应 JS 中提取：`$("#li_showWeek").html("<span class=\"main_text main_color\">第11周</span>/20周");` → 正则 `第(\d+)周</span>/(\d+)周`。

**只返回本周实际发生的课**（不是整学期模板），同一门跨多节课的课会**在多个节次行重复出现**，且每处 `<p title="...">` 的 `上课时间` 字段都给出该课**完整节次跨度**（如 `[01-02-03-04-05-06-07-08]节`）。解析时必须按去重合并（见 §5.3）。

### 3.3 登录失效/非教学周 检测

- Cookie 无效或过期：请求会 302 到 `https://vpn.syucu.edu.cn/login`（`requests` 跟随重定向后 `resp.url` 路径为 `/login`），返回 58KB 登录页，HTML 含 `login-nav-item`，**不含** `id="tab1"` 课表表格。→ 抛 `AuthError`。
- 日期不在教学周内：仍 200、含 `id="tab1"`（空表），JS 里会出现 `当前日期不在教学周历内`（此时无法提取 `第N周`）。→ 抛 `NotInSemesterError`。
- 登录页判断优先级：`resp.url` 以 `/login` 结尾 或 `login-nav-item` in html 且 `id="tab1"` 不在 html。

### 3.4 VPN 登录页（扫码用）

- 登录页：`https://vpn.syucu.edu.cn/login`（无 cookie 访问根路径会跳到这里）。
- 页面自带登录方式 tab：**今日校园**（`data-type="cas"`，默认自动选中）、**企业微信**（`data-type="auth_web_wechat"`）、账号密码。用户手机扫码/密码登录后，浏览器会拿到 `wengine_vpn_ticketvpn_syucu_edu_cn` 等 cookie（HttpOnly，JS 读不到，但 CDP 的 `Network.getAllCookies` 能读）。
- `DEFAULT_LOGIN_URL = "https://vpn.syucu.edu.cn/login"`。
- 拿到的 cookie 直接用于 §3.2（同一网关会话，已实测可行）。

## 4. 配置文件（`jwxt_ics/config.py`，由 Lead 实现，不要改）

路径：项目内 `.data/config.json`（可用环境变量 `JWXT_CONFIG` 覆盖）。

配置键：
```json
{
  "cookie": "wengine_vpn_ticketvpn_syucu_edu_cn=...; show_vpn=0; ...",
  "base_url": "https://vpn.syucu.edu.cn/https/...",
  "sjms_value": "ADD87381B10E4DCF998AF5598C5BFA08",
  "login_url": "https://vpn.syucu.edu.cn/login",
  "student": {"name": "姚xx", "id": "255010609", "college": "…", "major": "…"},
  "updated_at": "2026-11-04T19:45:00+08:00"
}
```

公开函数（严格按此签名）：
```python
PROJECT_ROOT: Path
DEFAULT_BASE_URL: str
DEFAULT_SJMS_VALUE: str
DEFAULT_LOGIN_URL: str
DEFAULT_TIMEZONE = "Asia/Shanghai"
def config_path() -> Path
def data_dir() -> Path
def load_config() -> dict[str, Any]      # 缺省字段自动补默认值
def save_config(patch: dict[str, Any]) -> dict[str, Any]   # 合并写回，原子写，自动 updated_at
def normalize_cookie(raw: str) -> str    # 清洗 "Cookie: a=b; c=d" / 换行分隔 → "a=b; c=d"
def cookie_dict(raw: str) -> dict[str, str]
def mask_cookie(raw: str) -> str         # 脱敏，如 "wengine_vpn_ticketvpn_syucu_edu_cn=0b47…；共 7 项"
```
写入文件时权限无特殊要求，但**日志/HTTP 响应/README/样例中不得出现完整 cookie**。

## 5. 数据模型与解析（`jwxt_ics/timetable.py`，data-pipeline 实现）

```python
from dataclasses import dataclass, field
from datetime import date, time

class ParseError(Exception): pass
class NotInSemesterError(ParseError): pass

@dataclass(frozen=True)
class CourseSlot:
    name: str                 # 完整课程名，如 "大学英语1(3)（分组08-C）"
    location: str             # 上课地点，可能 ""
    day: int                  # 1=周一 … 7=周日（按表头“星期X”定）
    periods: tuple[int, ...]  # 合并后的完整节次，如 (1,2,3,4,5,6,7,8)
    start: time               # 该跨度开始时间（取最小节次对应行的开始）
    end: time                 # 该跨度结束时间（取最大节次对应行的结束）
    week_no: int              # 第几周
    attr: str = ""            # 课程属性（必修/任选…）
    credit: str = ""          # 课程学分，字符串
    groups: str = ""          # 分组名，可能 ""

@dataclass(frozen=True)
class CellNote:
    day: int
    periods: tuple[int, ...]
    text: str

@dataclass
class WeekTimetable:
    week_no: int
    total_weeks: int
    monday: date
    courses: list[CourseSlot] = field(default_factory=list)
    notes: list[CellNote] = field(default_factory=list)   # 无法识别的单元格（如考试/“***”）
    warnings: list[str] = field(default_factory=list)

    @property
    def sunday(self) -> date
    def day_label(self, day: int) -> str   # 1→"星期一" …

def parse_loadkb(html: str, monday: date) -> WeekTimetable
```
- `parse_loadkb` 是**纯函数**，不联网。`monday` 为目标周周一（用于生成日期）。
- 解析不到 `第N周` → 抛 `NotInSemesterError("当前日期不在教学周历内")`；完全不是课表页（如登录页）→ `ParseError`。

### 5.1 HTML 结构（真实）

```html
<table id="tab1" class="table table-bordered table-hover table-striped kb_table">
  <thead><tr>
    <th style="width: 14%;">周/节次</th>
    <th style="width: 12%;">星期一</th> … <th style="width: 12%;">星期日</th>
  </tr></thead>
  <tbody>
    <tr>
      <td>一<br/>(01,02小节)<br/>08:30-10:05</td>
      <td>
        <p title="课程学分：1&lt;br/&gt;课程属性：必修&lt;br/&gt;课程名称：机电认知实训&lt;br/&gt;上课时间：第11周 星期一 [01-02-03-04-05-06-07-08]节&lt;br/&gt;上课地点：机电工程实训中心-五轴加工中心实训区" style="…">机电认知实训..</br>机电工程实训中心-五轴加工中心实训区</p>
      </td>
      <td>…</td> … 7 天
    </tr>
    … 共 6 行（01-02 / 03-04 / 05-06 / 07-08 / 09-10 / 11-12 小节，具体时间见行首）
  </tbody>
</table>
```
- 行首 td 文本形如 `一` + `(01,02小节)` + `08:30-10:05`；节次可能是单节 `(01小节)`，时间 `HH:MM-HH:MM`。
- 每个 `<p>` 的 `title` 属性是转义过的 HTML：`&lt;br/&gt;` 分隔，`key：value` 形式。字段：`课程学分/课程属性/课程名称/上课时间/上课地点/分组名`（分组名可能没有）。
- `<p>` 的可见文本是截断课程名（`xxx..`）+ `</br>` + 地点，只能当兜底。
- 单元格可能：空、多个 `<p>`、纯文本（非标准，如考试/调课）。

### 5.2 解析步骤

1. 用 `lxml.html.fromstring` 解析（容错模式）。找不到 `id="tab1"` → `ParseError`。
2. 从 `#tab1` 附近 JS 文本（整个 html 字符串即可）提取 `第(\d+)周</span>/(\d+)周`；缺省 → `NotInSemesterError`。
3. 表头 th：第 0 列是「周/节次」，其余 7 列依次对应 星期一…星期日（按文本映射 day=1..7；不要假设顺序）。
4. 每个 tbody 行：
   - 行首 td 提取：`label`（一/二/…）、`periods`（`01,02` → (1,2)；单节 → (1,)）、`start/end`（`08:30-10:05`）。建立 `period -> (start,end)` 映射。
   - 其余 td 按表头列取 day；收集其中所有 `<p title=...>`；无 `<p>` 但有可见文本 → 记 `CellNote`。
5. 解析 `<p>`：`html.unescape(title)` 后按 `<br/>`（或 `<br>`）切分；`key：value` 冒号可能是全角 `：`（也兼容 `:`）。取字段：
   - `课程名称`；`上课地点`；`上课时间` → 提取 `[..]` 内所有 1–2 位整数为完整 `periods`；`星期一` → day 交叉校验（不一致时以表头 day 为准并记 warning）；`课程属性`；`课程学分`；`分组名`。
   - 若没有 `课程名称`：回退用可见文本第一行去掉结尾 `..`；地点回退第二行。
6. **合并去重**：同一 (day, name, location, 课程名+星期) 在多个行重复出现时合并为一条：
   - 合并键建议：`(day, name, location)`；若同一键出现但「上课时间」文本里的周次不同或 name/location 相同却属于不同课程，按 `periods` 不相交也可拆开。实现策略：先按 `(day, name, location, attr, credit)` 分组，把各次的 `periods` 取并集、`start=min(各行start)`、`end=max(各行end)`；最后按 `(day, min(periods))` 排序。
   - 期望结果：week11 fixture → **14 条** CourseSlot（17 个 `<p>` 中「机电认知实训」重复 4 次合并成 1 条，覆盖周一 1–8 节 08:30–16:20）。
7. `notes`：有内容但解析不出课程的单元格；`warnings`：异常但不致命的信息（中文字符串）。

### 5.3 已知 fixture 期望（测试必须覆盖）

| fixture | 关键期望 |
|---|---|
| `fixtures/loadkb_week11_2026-11-02.html` | week_no=11, total=20, 14 门课；周一「机电认知实训」periods=(1..8), start=08:30, end=16:20, location=机电工程实训中心-五轴加工中心实训区；周四「大学英语1(3)（分组08-C）」location=业精楼C309；周五「物理实验I」08:30-10:05 |
| `fixtures/loadkb_week10_2026-10-26.html` | week_no=10, total=20, 20 个 `<p>` 解析成功且合并后课程数 ≥ 14 |
| `fixtures/loadkb_week17_2026-12-21.html` | 文件名历史遗留：实际是 **第18周**（2026-12-21 = 第11周 11-02 + 7 周，页面 JS 与课程上课时间均为第18周）。期望：week_no=18，课程数 1（物理实验I，科技楼308，周四 1-2 节 08:30-10:05） |
| `fixtures/loadkb_out_of_semester_2027-01-15.html` | 抛 `NotInSemesterError` |
| `fixtures/loadkb_login_page_invalid.html` | 抛 `ParseError`（或更早由 netclient 判 AuthError） |
| `fixtures/jwxt_login_page_stale.html` | 教务系统自身登录页（title=登录 / userAccount / LoginToXk，无 `tab1`、无 `login-nav-item`，VPN 会话失效时网关不重定向直接返回）→ netclient 必须判 `AuthError` |

## 6. 网络客户端（`jwxt_ics/netclient.py`，data-pipeline 实现）

```python
class NetworkError(Exception): pass
class AuthError(NetworkError): pass        # cookie 失效/未配置
class NotInSemesterError(NetworkError): pass

@dataclass
class HomeInfo:
    student_id: str = ""
    student_name: str = ""
    college: str = ""
    major: str = ""
    week_no: int | None = None
    total_weeks: int | None = None

class JwxtClient:
    def __init__(self, cookie: str, base_url: str | None = None,
                 sjms_value: str | None = None, timeout: float = 25.0) -> None
    def fetch_sjms_value(self) -> str          # 失败返回 config.DEFAULT_SJMS_VALUE
    def fetch_home_info(self) -> HomeInfo      # GET xsMain_new.jsp；AuthError 检测
    def fetch_week_html(self, rq: date) -> str # GET main_index_loadkb.jsp；AuthError 检测
    def fetch_week(self, rq: date) -> WeekTimetable  # = parse_loadkb(fetch_week_html(rq), monday_of(rq))
    def close(self) -> None
```
- `monday_of(d: date) -> date` 可放 `timetable.py` 或 `netclient.py`（建议 `timetable.py`，公开函数）。
- 所有请求 `verify=False`、`timeout`、跟随重定向；不可把完整 cookie 打进日志。
- `AuthError` 判定按 §3.3。`fetch_home_info` 解析学生信息用正则/HTML 均可，失败字段留空。
- 允许注入 `requests.Session`（可选构造参数 `session: requests.Session | None = None`）便于测试；单测用 `unittest.mock` 或本地假响应，**不要**在自动测试里依赖真实网络。

## 7. ICS 生成（`jwxt_ics/ics.py`，ics-writer 实现）

```python
class IcsError(Exception): pass

@dataclass(frozen=True)
class IcsEvent:
    summary: str
    location: str
    description: str
    uid: str
    dtstart: datetime      # 带 tzinfo（Asia/Shanghai）的本地时间
    dtend: datetime

def events_from_timetable(tt: WeekTimetable, *, reminder_minutes: int = 0) -> list[IcsEvent]
def build_calendar(events: list[IcsEvent], calendar_name: str) -> str
def write_ics(path: str | Path, events: list[IcsEvent], calendar_name: str) -> Path
```
- 输出必须 RFC5545 合法：全程 CRLF 行尾；每行折叠到 ≤75 octets（UTF-8 安全折叠，续行以单个空格开头）；文本转义 `\ ; , 换行`（换行→`\n`）。
- VCALENDAR：`VERSION:2.0`、`PRODID:-//syucu-jwxt-ics//CN`、`CALSCALE:GREGORIAN`、`X-WR-TIMEZONE:Asia/Shanghai`、`X-WR-CALNAME`、一个固定 `VTIMEZONE`（Asia/Shanghai，+0800 无夏令时）。
- VEVENT：`UID`（稳定且唯一：如 `sha1(f"{week_no}|{day}|{name}|{location}|{periods}|{date}")[:20] + "@jwxt-ics.syucu"`）、`DTSTAMP`（UTC，`now(timezone.utc)` 格式化 `%Y%m%dT%H%M%SZ`）、`DTSTART;TZID=Asia/Shanghai:YYYYMMDDTHHMMSS`、`DTEND` 同、`SUMMARY`、`LOCATION`（空则省略）、`DESCRIPTION`、`STATUS:CONFIRMED`、`TRANSP:OPAQUE`。
- DESCRIPTION 建议多行（转义后的 `\n`）：
  `第{week_no}周 星期X 第1-8节\n学分：1 属性：必修\n分组：…`
- `reminder_minutes > 0` 时给每个 VEVENT 加 `BEGIN:VALARM`（ACTION:DISPLAY, TRIGGER:-PT{n}M, DESCRIPTION:课程提醒）；库默认 0 不加，但网页/CLI 导出默认传 `DEFAULT_REMINDER_MINUTES=15`。
- `events_from_timetable` 用 `tt.monday + (day-1)` 算日期，`start/end` 用 CourseSlot 的 time。
- 模块必须可脱离网络单测（喂构造的 WeekTimetable）。

## 8. 扫码获取 Cookie（`jwxt_ics/cdp.py` + `jwxt_ics/qrlogin.py`，qr-login 实现）

### 8.1 cdp.py —— 极简 Chrome DevTools Protocol 客户端（只用 `websockets.sync.client` + urllib）

```python
class CdpError(Exception): pass
def find_browser() -> str | None:
    # 顺序：环境变量 JWXT_BROWSER → Chrome 默认路径 → Edge 默认路径 → PATH 里的 chrome/msedge
    # 常见: C:\Program Files\Google\Chrome\Application\chrome.exe
    #       C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe

class CdpBrowser:
    def __init__(self, *, browser_path: str | None = None, port: int | None = None,
                 profile_dir: Path | None = None, launch: bool = True) -> None
    def start(self, url: str) -> None
        # launch=False 或环境变量 JWXT_CDP_PORT 存在时：不启动浏览器，直接连到已有端口（测试/调试用）
        # 否则：找空闲端口（socket bind 0 释放），subprocess.Popen([
        #   browser, f"--remote-debugging-port={port}", f"--user-data-dir={profile_dir}",
        #   "--no-first-run", "--no-default-browser-check", "--new-window", url])
        # 轮询 GET http://127.0.0.1:{port}/json/version 直到可用（≤25s），失败抛 CdpError（附 stderr 提示）
        # 找 page target：GET /json/list，取 type=="page"；若列表无可用 target，用 PUT /json/new?url=… 兜底
        # 用 websockets.sync.client.connect 建立页级 ws，Network.enable、Page.enable
    def call(self, method: str, **params) -> dict     # 带自增 id 的同步调用，忽略 event 消息
    def cookies(self, urls: list[str] | None = None) -> list[dict]   # Network.getAllCookies（含 HttpOnly）
    def cookie_header(self, domain_suffix: str = "vpn.syucu.edu.cn") -> str
    def screenshot(self, *, clip: bool = False) -> bytes   # Page.captureScreenshot → PNG 字节
    def evaluate(self, expression: str) -> Any             # Runtime.evaluate，returnByValue
    def navigate(self, url: str) -> None
    def stop(self) -> None   # 关 ws、terminate/kill 进程树（Windows: taskkill /F /T /PID）
```
- Windows 下 Chrome 子进程清理：`subprocess.run(["taskkill","/F","/T","/PID",str(pid)], capture_output=True)`。
- profile 默认 `data_dir()/chrome-profile`（持久化，可复用登录态）；若被占用导致启动失败，自动换 `chrome-profile-<时间戳>` 重试一次。
- 所有异常信息用中文，带可操作提示（如“未找到 Chrome/Edge，请设置环境变量 JWXT_BROWSER”）。

### 8.2 qrlogin.py —— 扫码登录会话

```python
class QrLoginError(Exception): pass

class QrLoginSession:
    def __init__(self, *, login_url: str | None = None,
                 target_cookie_name: str = "wengine_vpn_ticketvpn_syucu_edu_cn",
                 verify_cookie: Callable[[str], bool] | None = None,
                 browser: CdpBrowser | None = None,
                 cdp_port: int | None = None,             # 测试用：连接 mock CDP
                 profile_dir: Path | None = None,
                 auto_capture: bool = True) -> None
    def start(self) -> None          # 后台线程：启动浏览器 → 打开登录页 → 轮询/截图
    def status(self) -> dict         # {"state": "starting|waiting_scan|success|error|cancelled",
                                     #  "message": str, "screenshot_seq": int, "cookie": str|None,
                                     #  "manual_capture": bool, "can_capture": bool}
    def capture_cookie(self, timeout: float = 8.0) -> str
        # 仅 auto_capture=False 模式使用：由网页「获取 Cookie」按钮触发；在轮询线程内
        # 读取一次浏览器 Cookie 并返回 Cookie 头。未登录/浏览器仍在登录页 → 抛 QrLoginError。
    def complete(self, cookie: str) -> None   # 手动获取并校验保存成功后调用：置 success 并关闭浏览器
    def screenshot(self) -> bytes | None
    def cancel(self) -> None
    def join(self, timeout: float | None = None) -> None
```
- **自动模式（默认 `auto_capture=True`，兼容旧行为/单测）**：每 1.0s 取 Cookie，找到 ticket 后
  `verify_cookie` 通过即 success。
- **手动模式（网页服务使用 `auto_capture=False`）**：轮询只更新截图，不读取/不校验 Cookie；
  `state` 停在 `waiting_scan`，直到用户点击按钮 → 服务端调用 `capture_cookie()`；读取动作必须在
  轮询线程内执行（浏览器 CDP 连接只被该线程使用，避免并发写同一 WebSocket）。
- `capture_cookie` 读取前先检查浏览器当前 URL，若仍是 `/login` 登录页 → 返回明确中文错误
  「登录窗口仍停留在登录页，请先完成登录…」；没有 ticket → 「未检测到 VPN 登录 Cookie…」。
- 服务端校验失败时（AuthError）保持会话打开，用户可完成登录后再次点击。
- **可测试性**：测试用 `cdp_port=...` 连 `tests/mock_cdp_server.py` 提供的假 CDP，不启动真浏览器。因此真实启动逻辑必须与轮询/截屏逻辑分离。

### 8.3 mock CDP（`tests/mock_cdp_server.py`）
- stdlib `http.server` 提供 `GET /json/version`、`GET /json/list`（或 PUT `/json/new`）。
- `websockets.sync.server` 提供 ws 端点，响应 CDP 命令：`Network.enable`、`Page.enable`、`Network.getAllCookies`（按配置返回 cookies）、`Page.captureScreenshot`（返回 1x1 PNG base64）、`Runtime.evaluate`、`Page.navigate`。
- 支持“前 N 次 getAllCookies 不返回目标 cookie，之后返回”以测试轮询成功路径；也支持测试超时/取消。

## 9. 本地 Web 服务（`jwxt_ics/server.py` + `jwxt_ics/static/`，webapp 实现）

- 标准库 `http.server.ThreadingHTTPServer` + `BaseHTTPRequestHandler`；只绑定 `127.0.0.1`；端口默认 8765，被占用则 +1 重试（最多 20 个）。
- `python -m jwxt_ics` 启动后自动 `webbrowser.open("http://127.0.0.1:<port>/")`（`--no-browser` 关闭）。
- 静态文件从 `jwxt_ics/static/` 提供（index.html / app.js / style.css），**不允许引用外部 CDN**。
- **可测试性**：`server.STATE` 为全局状态对象，其中 `client_factory: Callable[[str], JwxtClient]` 默认为 `JwxtClient`，单测可替换成 FakeClient；QR 用 `QrLoginSession`，单测用 mock CDP 或替换 `STATE.qr_factory`。
- 提供 `serve(port: int = 0, open_browser: bool = False) -> tuple[ThreadingHTTPServer, int]` 便于测试（port=0 随机端口，返回实际端口）。

### 9.1 HTTP 接口契约

统一 JSON 错误：`{"ok": false, "error": "<CODE>", "message": "<中文提示>"}`；HTTP 状态：cookie 失效 401、参数错误 400、其他 500。成功响应都带 `"ok": true`。

| 方法/路径 | 说明 |
|---|---|
| `GET /` | 返回 index.html（UTF-8） |
| `GET /static/<file>` | 静态文件 |
| `GET /api/status` | `{"ok":true,"cookie_configured":true,"cookie_masked":"…","cookie_updated_at":"…","base_url":"…","week":11,"total_weeks":20,"student":{"name":"…","id":"…"},"qr":{"state":"idle","message":"","screenshot_seq":0}}`。不返回完整 cookie；不发起网络请求（用配置缓存） |
| `POST /api/cookie` | body `{"cookie":"a=b; c=d"}`；清洗→用 `JwxtClient` 验证（fetch_home_info + 本周 fetch_week）→ `save_config`。成功：`{"ok":true,"week":11,"total_weeks":20,"courses":14,"student":{...}}`；失败：401 + `error:"COOKIE_INVALID"`、`message:"Cookie 无效或已过期，请重新获取"` |
| `POST /api/qr/start` | 启动扫码会话（若已在跑直接返回 ok）；`{"ok":true,"qr":{"state":"starting",...}}`。**不会自动获取 Cookie** |
| `GET /api/qr/status` | `{"ok":true,"qr":{"state":"starting|waiting_scan|success|error|cancelled","message":"…","screenshot_seq":3,"elapsed_s":12.3,"can_capture":true}}`。手动模式下用户未点按钮前一直停在 `waiting_scan` |
| `POST /api/qr/capture` | **用户点击「获取 Cookie」时调用**：读取浏览器 Cookie → 校验 → 保存配置 → 会话置 success。成功：`{"ok":true,"week":11,"total_weeks":20,"courses":14,"student":{...},"qr":{"state":"success",...}}`；未登录/仍在登录页：400 `QR_CAPTURE_FAILED`（会话保持打开，可重试）；Cookie 无效：401 `COOKIE_INVALID` |
| `GET /api/qr/screen.png` | 当前截图 PNG；无截图 → 204；`Cache-Control: no-store` |
| `POST /api/qr/cancel` | `{"ok":true}` |
| `GET /api/timetable?date=YYYY-MM-DD` | 目标日期所在周课表：`{"ok":true,"week":11,"total_weeks":20,"monday":"2026-11-02","sunday":"2026-11-08","courses":[{"name":"…","location":"…","day":1,"weekday":"星期一","periods":[1,2],"start":"08:30","end":"10:05","date":"2026-11-02","attr":"必修","credit":"1","groups":""}],"notes":[],"warnings":[]}`；缺 cookie/失效 401 `COOKIE_EXPIRED` |
| `GET /api/export.ics?date=YYYY-MM-DD&future=0` | `future`=未来额外周数（0–20）。生成 ICS 下载：`Content-Type: text/calendar; charset=utf-8`、`Content-Disposition: attachment; filename="kebiao.ics"; filename*=UTF-8''课表_第11周_2026-11-02.ics`。失败同上返回 JSON 错误 |
| 其他 | 404 JSON |

- 周次抓取：`future=N` 时从目标周开始逐周 `date+7*i` 调 `fetch_week`，遇到 `NotInSemesterError` 或 week_no 不再递增则停止；单周失败记 warning 跳过（不整体失败）。
- 日历名：单周 `课表 第11周 (2026-11-02~11-08)`；多周 `课表 第11-13周`。
- 服务端日志写 `.data/app.log`（UTF-8），记录请求路径/错误摘要；**不记录 cookie 明文**。
- 导出文件同时保存一份到 `.data/exports/`（便于 QA 检查），返回给浏览器。

### 9.2 页面（单页，原生 JS）

必须包含（中文界面，简洁美观，深色/浅色均可）：
1. 顶部标题 + Cookie 状态卡：已配置/未配置、脱敏 cookie、更新时间、`重新获取 Cookie` 按钮。
2. **获取 Cookie** 区：
   - `① 扫码登录` 按钮 → 调 `/api/qr/start`，展开面板：实时截图 `<img id="qr-screen">`（每 1.5s 轮询 `/api/qr/screen.png?t=...`，仅在 state=starting/waiting_scan 时轮询）、状态文字、`取消` 按钮；
     进入 `waiting_scan` 后显示 **`获取 Cookie（完成登录后点击）`** 按钮（`id="btn-qr-capture"`）→ 调 `POST /api/qr/capture`，成功后刷新状态与课表；失败则提示原因并保留面板（可重试）。提示文案：“已打开登录窗口，请用手机扫码或账号密码登录。完成登录后，请回到本页点击「获取 Cookie」按钮。”
   - `② 手动粘贴 Cookie` textarea + 保存按钮；placeholder 给出示例格式。
3. 课表预览：日期选择（`<input type="date">` + 本周/上一周/下一周按钮）→ 调 `/api/timetable`；用表格展示 7 天 × 课程（或按天列表），显示“第11周（2026-11-02 ~ 2026-11-08）”和课程数。
4. 导出区：`下载本周 ICS`、`下载未来 N 周`（N 数字输入，默认 3，即本周+3 周）。
5. 所有错误用页面内提示条显示（不要把 JSON 直接丢出来）。
6. 无外部资源；`<meta charset="utf-8">`；移动端可简单自适应。

## 10. CLI（`jwxt_ics/cli.py`，Lead 实现）

```
python -m jwxt_ics                       # 启动本地网页服务（默认）
python -m jwxt_ics serve [--port 8765] [--no-browser]
python -m jwxt_ics export [--date YYYY-MM-DD] [--future N] [--out FILE] [--cookie "..."]
python -m jwxt_ics login [--timeout 300]  # 打开登录窗口，登录后按回车手动获取并保存 cookie
python -m jwxt_ics check                  # 验证当前 cookie，打印周次/学生/课程数
```
- 无 cookie 时 `export/check` 提示先 `login` 或粘贴 cookie（退出码 1）。
- 终端输出中文、简洁。

## 11. 目录与文件所有权（写作用域，禁止越界）

| 负责人 | 文件 |
|---|---|
| Lead | `SPEC.md`, `jwxt_ics/__init__.py`, `jwxt_ics/config.py`, `jwxt_ics/cli.py`, `tests/test_config.py`, `README.md`, `requirements.txt`, `启动.bat`, `.gitignore` |
| data-pipeline | `jwxt_ics/netclient.py`, `jwxt_ics/timetable.py`, `tests/test_parser.py`, `tests/test_netclient.py` |
| ics-writer | `jwxt_ics/ics.py`, `tests/test_ics.py`, `samples/` |
| webapp | `jwxt_ics/server.py`, `jwxt_ics/static/*`, `tests/test_server.py` |
| qr-login | `jwxt_ics/cdp.py`, `jwxt_ics/qrlogin.py`, `tests/mock_cdp_server.py`, `tests/test_cdp_mock.py` |
| QA | `tests/test_acceptance.py`, `tests/validate_ics.py`, `QA_REPORT.md` |

Lead 会在集成阶段统一改 bug（必要时触碰他人文件，会先通知）。其他人不要改别人的文件；发现接口不符先消息通知 Lead。

## 12. 测试与验收

- 测试框架：标准库 `unittest`（不要 pytest 依赖）。测试文件放 `tests/`，从项目根运行：
  `python -m unittest discover -s tests -t . -v`
- 每个模块自测必须绿；不允许在自动测试里依赖真实网络（QA 的 live 测试除外）。
- 代码风格：Python 3.12，`from __future__ import annotations`，全量类型标注，函数/模块中文 docstring，注释简洁。
- 关键错误路径必须有单测：cookie 无效、非教学周、无 tab1、坏 JSON body、ICS 转义/折叠、CDP 缺失浏览器。
- 验收（QA 独立执行）：
  1. 用真实 cookie（`.data/config.json` 已预置，若过期用 `login` 重新获取）跑 `check`、`export`，核对周次=11、课程数=14、日期 2026-11-02~11-08、时间与 fixtures 一致。
  2. ICS 通过独立校验脚本（CRLF、行折叠 ≤75 octets、必需字段、TZID、VEVENT 数量、UID 唯一、转义）。若 `pip install icalendar` 可用可再用第三方库交叉校验（可选，装不上就算）。
  3. 本地服务端到端：起服务 → `GET /api/status`、`POST /api/cookie`、`GET /api/timetable`、`GET /api/export.ics` 校验响应头/内容；坏 cookie 返回 401。
  4. QR 链路：用 mock CDP 验证 `QrLoginSession` 成功/超时/取消三条路径；真浏览器链路由用户实机验证（写出验证步骤到 README）。
  5. 输出 `QA_REPORT.md`：环境、执行过的命令、结果、发现的问题（含最小复现）、最终结论。
