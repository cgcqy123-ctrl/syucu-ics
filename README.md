# syucu-ics：沈阳城市建设学院教务系统日程生成器

<p align="center"><img src="assets/syucu-ics.png" width="120" alt="syucu-ics 图标"></p>

把**沈阳城市建设学院教务系统**（WebVPN + 正方 jsxsd）首页的**本周课表**自动抓取并生成标准 `.ics` 日历文件，
可导入手机 / 电脑日历（iPhone、安卓、Outlook、Windows 日历等）。

- ✅ 本周实际课表（不是学期模板）：日期、节次起止时间、上课地点全部来自教务系统当周数据
- ✅ Windows 原生窗口界面（wxPython + WebView2），无需打开系统浏览器，Cookie 只存本机
- ✅ **扫码获取 Cookie**：exe 内置 Chromium 内核，进入今日校园扫码后打开【教务系统】，用学号/账号密码登录，进入主页后手动点击获取 Cookie
- ✅ 也可手动粘贴 Cookie；支持命令行导出、批量导出未来 N 周
- ✅ **考试安排导出**：查询教务系统「考试安排查询」，考试可单独导出 ICS，也可与周课表合并导出
- ✅ 生成的 ICS 默认带 **课前 15 分钟提醒**（VALARM），可在网页导出区或 CLI `--reminder` 自定义分钟数（0 = 不提醒）
- ✅ 纯 Python 标准库 + requests/lxml/websockets/wxPython，无云端服务、无第三方日历库

> **建议每周使用一次**：Cookie 会过期，课表也按教学周更新；每周重新打开程序并点一次「获取 Cookie」，可以保证导出的是当周最新课表。

---

## CNB Release 自动更新

exe 启动后会后台检查 CNB 仓库 `cgcqy123-ctrl/syucu-ics` 的最新 Release（https://cnb.cool/cgcqy123-ctrl/syucu-ics/-/releases ），窗口内显示当前版本/最新版本；点击「前往 Release 下载」会打开 CNB Release 页面，下载最新 exe 后手动替换即可。命令行仍可执行 `syucu-ics.exe update` 检查版本。点击「重新检查」会等待检查完成再显示结果。

## 1. 环境要求

- Windows 10/11（使用 exe 无需安装 Python；源码运行需要 Python 3.12 且 `python` 在 PATH 中）
- 扫码窗口优先使用 **exe 内置 Chromium**，无需目标电脑安装浏览器；只有内置内核不可用时才回退到系统默认浏览器 / Edge / Chrome
- 首次运行会检查依赖；缺依赖时执行：

```bat
python -m pip install -r requirements.txt
```

依赖仅四个：`requests`、`lxml`、`websockets`、`wxPython`（原生窗口）。

## 2. 快速开始

### 方式一：单文件 exe（推荐，无需安装 Python）

双击 **`syucu-ics.exe`**（或把它复制到任意文件夹后双击）：

1. 首次运行会在 exe **同目录**自动创建 `.data` 文件夹（保存 Cookie、日志、导出的 ICS）；
2. 程序自动打开**应用窗口**（不是浏览器），之后按下面第 3 步获取 Cookie 即可；
3. Windows SmartScreen 可能提示「未知发布者」，点「更多信息 → 仍要运行」即可（本工具未做代码签名）；
4. 需要退出时直接关闭应用窗口即可，程序会自动退出。

> 单文件 exe 内置 Chromium，体积约 204 MB；首次启动会解压到 `.data\pyi-runtime`，约 4–10 秒。
> 双击运行**不会弹出黑色终端窗口**，只会打开应用窗口；退出时直接关闭窗口即可。`.data` 跟随 exe 所在目录，换电脑时把 exe 和
> `.data` 一起复制即可保留 Cookie。若 exe 所在目录不可写（如 Program Files），会自动改用
> `%LOCALAPPDATA%\syucu-ics\.data`。

### 方式二：Python 源码运行

1. 双击 **`启动.bat`**（或在本目录执行 `python -m jwxt_ics`）。
2. 自动打开应用窗口（本地服务地址为 <http://127.0.0.1:8765>）。
3. 点 **「① 扫码登录」**：
   - 工具会打开一个受控的内置 Chromium 窗口，显示 VPN 登录页；
   - 先进入今日校园用手机扫码，再进入【教务系统】输入学号/账号和密码登录；
   - **进入教务系统主页后回到本页，点「获取 Cookie（进入教务系统主页后点击）」按钮**，工具才会读取并保存 Cookie
     （不会自动获取，避免抓到登录过程中的临时 Cookie）。
4. 页面显示「第 11 周（2026-11-02 ~ 2026-11-08）」的课表预览。
5. 点 **「下载本周 ICS」**，把下载的 `.ics` 文件导入日历即可。

> 扫码窗口只用于登录 VPN，获取 Cookie 后可以关闭。Cookie 保存在本机 `.data/config.json`，不会上传到任何服务器。

## 3. 获取 Cookie 的两种方式

### 方式一：扫码登录（手动点击获取 Cookie）

原理：工具用 Chromium DevTools Protocol 启动一个**独立的浏览器配置目录**打开
`https://vpn.syucu.edu.cn/login`。你在该窗口里完成扫码（或账号密码）登录后，
**回到工具页面点击「获取 Cookie」按钮**，工具才会读取浏览器的 Cookie
（`wengine_vpn_ticketvpn_syucu_edu_cn` 等，HttpOnly 也能读取）并校验保存。

> 故意不做「登录后自动获取」：扫码登录过程中浏览器会出现临时/未完成登录的 Cookie，
> 自动抓取容易抓到无效 Cookie；手动点击可确保你已经在浏览器里看到教务系统主页后再获取。

具体流程：
1. 网页上点 **「① 扫码登录」**，手机准备好 **今日校园** App；在窗口中先进入今日校园扫码，
   再进入【教务系统】用学号/账号密码登录；
2. 工具会自动打开内置 Chromium 窗口，定位到 VPN 登录页；网页上同时显示该窗口的
   **实时截图** 和状态（`正在启动` → `等待登录`）；
3. 用手机今日校园 App 扫码登录，再在今日校园中进入【教务系统】，用学号/账号密码登录，直到浏览器窗口进入教务系统主页；
4. 进入教务系统主页后，回到工具网页，点 **「获取 Cookie（进入教务系统主页后点击）」**：
   - 成功：状态变为「登录成功，已获取 Cookie」，Cookie 状态卡与课表预览自动刷新；
   - 失败（例如还没登录完）：会提示「登录窗口仍停留在登录页」或「未检测到 VPN 登录 Cookie」，
     完成登录后再点一次即可；
5. 获取成功后登录窗口会自动关闭，也可以手动关掉。整个流程建议只开一个扫码会话。

- 浏览器查找顺序：环境变量 `JWXT_BROWSER` → exe 内置 Chromium → 系统默认浏览器 → Edge（含 EdgeCore 版本目录）→ Chrome → PATH。可先自测：
  `python -c "from jwxt_ics.cdp import find_browser; print(find_browser())"`
- 若学校/公司组策略或安全软件禁止浏览器远程调试（如 Chromium 浏览器的 `RemoteDebuggingAllowed=false`），
  扫码方式不可用——请改用手动粘贴；详细排查见「常见问题」。
- 浏览器使用独立 profile（`.data/chrome-profile`），不会动你日常浏览器的登录状态。

### 方式二：手动粘贴 Cookie

1. 用电脑浏览器登录 <https://vpn.syucu.edu.cn/>，进入教务系统页面；
2. 按 `F12` 打开开发者工具 → **Network（网络）** → 刷新页面 → 点任意 `jsxsd` 请求 →
   **Request Headers** 里的 `Cookie:` 一整行，或 **Application（应用）→ Cookies** 里
   `vpn.syucu.edu.cn` 下的全部 Cookie；
3. 复制成 `name=value; name2=value2; ...` 格式，粘贴到网页「② 手动粘贴 Cookie」框，点击保存。

Cookie 有效期由学校 VPN 决定（通常数小时到数天）。失效后页面会提示「Cookie 已失效」，重新获取即可。

## 4. 页面功能

| 区域 | 说明 |
|---|---|
| Cookie 状态卡 | 显示是否已配置、脱敏后的 Cookie、更新时间 |
| 扫码登录 | 显示登录窗口实时截图；登录完成后需点「获取 Cookie」手动读取保存 |
| 手动粘贴 | 粘贴 Cookie 并立即校验 |
| 课表预览 | 选择日期（自动定位所在周），显示本周 7 天课程、节次、时间、地点 |
| 考试安排 | 查询当前学期考试（考试时间、课程、考场、座位号、准考证号、授课教师、备注），可单独下载考试 ICS |
| 下载 | 「下载本周 ICS」；「下载未来 N 周」按周逐周抓取真实课表（默认本周+3 周）；「提前 N 分钟提醒」自定义 VALARM（默认 15，0 = 不提醒，修改后自动保存） |
| 合并导出 | 勾选「同时包含考试安排」后，周课表与当前学期的考试事件写入同一个 `.ics` |

## 5. 命令行用法

源码运行：

```bat
python -m jwxt_ics                          :: 启动本地网页服务（默认，等同 serve）
python -m jwxt_ics serve [--port 8765] [--no-browser]
python -m jwxt_ics login [--timeout 300]    :: 打开登录窗口，登录后按回车手动获取并保存 Cookie
python -m jwxt_ics check                    :: 检查 Cookie，打印学生信息与本周课程
python -m jwxt_ics export [--date 2026-11-04] [--future 3] [--reminder 30] [--out 课表.ics] [--cookie "..."]
python -m jwxt_ics export --exams           :: 周课表 + 考试安排合并导出
python -m jwxt_ics exams [--semester 2026-2027-1] [--type 3] [--reminder 30] [--out 考试.ics]
```

exe 运行（参数完全相同）：

```bat
syucu-ics.exe                                 :: 双击等同此命令：启动服务并打开应用窗口
syucu-ics.exe check
syucu-ics.exe export --future 3 --out 课表.ics
syucu-ics.exe exams --out 考试安排.ics
```

`export` 默认导出目标日期所在周的 ICS；`--future N` 额外导出未来 N 周（逐周抓取真实课表）。
默认输出到 `.data/exports/`。

### 考试安排

网页「考试安排」区域会调用教务系统「考试安排查询」，显示当前学期的考试安排，并支持：

- 点击「下载考试 ICS」单独导出考试日历；
- 在「导出日历」勾选「同时包含考试安排」，把当前学期考试与本周 / 未来 N 周课表写入同一个 `.ics`；
- 命令行 `exams` 只导出考试；`export --exams` 合并导出（`--type 3` 表示只查期末，默认全部）。

考试事件标题为 `【考试】课程名`，地点为考场，详情包含学期、课程编号、授课教师、考试场次、座位号、准考证号和备注；默认同样带 15 分钟提醒，可用 `--reminder` 或网页导出区的提醒设置自定义（`0` 表示不提醒）。

## 6. 把 ICS 导入日历

- **iPhone**：把 `.ics` 发到手机（微信/邮件/AirDrop）→ 点开 → 添加到日历；或用「日历」App 的订阅方式。
- **安卓**：用系统日历或 Google 日历导入；也可以下载 "ICSx5" 等开源 App 订阅本地文件。
- **Outlook**：文件 → 打开并导出 → 导入/导出 → 从 iCalendar 文件导入。
- **Windows 日历**：双击 `.ics` 文件即可导入。

> ICS 中的时间使用 `Asia/Shanghai` 时区；课程名称、地点、节次、学分、课程属性写入日程详情，
> 每个课程事件默认带课前 **15 分钟**提醒（`VALARM`），可在网页导出区或 CLI `--reminder` 自定义（`0` 表示关闭），手机日历导入后无需再批量设置。

## 7. 工作原理（技术细节）

- 基础地址（VPN 应用前缀）：
  `https://vpn.syucu.edu.cn/https/77726476706e69737468656265737421fae00f8f3e256b45300d8db9d6562d`
- 课表接口：`GET {base}/jsxsd/framework/main_index_loadkb.jsp?rq=YYYY-MM-DD&sjmsValue=<时间模式>`
  - `rq`：目标周内任意一天，工具传**周一**；
  - `sjmsValue`：从主页 `<select id="sjms">` 提取（默认节次模式）；
  - 返回的是「按周过滤」后的真实课表片段。
- 每周以**周一**开始：`周一的日期 = 目标日期 - (weekday)`。
- 同一门跨多节的课会在 HTML 中重复出现（每个节次行一次），工具按
  `(星期, 课程名, 地点)` 合并节次，得到完整时间跨度（如周一 1–8 节 08:30–16:20）。
- 生成 RFC5545 标准 `.ics`：CRLF、75 字节折叠、TEXT 转义、Asia/Shanghai VTIMEZONE、稳定唯一 UID。

## 8. 目录结构

```
syucu-ics/
├─ syucu-ics.exe         # 打包好的单文件 exe（双击运行）
├─ 启动.bat                  # 源码方式双击启动
├─ build_exe.bat             # 重新打包 exe
├─ exe_entry.py              # exe 入口
├─ requirements.txt
├─ SPEC.md                   # 开发契约/实现细节
├─ jwxt_ics/
│  ├─ config.py              # 配置与 Cookie 文本处理（含 exe 模式数据目录）
│  ├─ netclient.py           # 教务系统网络客户端
│  ├─ timetable.py           # 课表 HTML 解析
│  ├─ exam.py                # 考试安排解析与考试 ICS 事件
│  ├─ ics.py                 # ICS 生成
│  ├─ cdp.py                 # Chromium DevTools Protocol 客户端
│  ├─ qrlogin.py             # 扫码登录会话
│  ├─ server.py              # 本地 HTTP 服务
│  ├─ cli.py                 # 命令行入口
│  └─ static/                # 网页前端（打包时嵌入 exe）
├─ fixtures/                 # 真实响应样本（离线测试用，含个人课表）
├─ tests/                    # 单元 / 验收测试
├─ samples/                  # 示例 ICS
└─ .data/                    # 本地数据：config.json（含 cookie）、日志、导出文件
```

## 9. 打包成单文件 exe

已提供打包好的 **`syucu-ics.exe`**（单个文件，无需安装 Python，可复制到任意文件夹运行）。
重新打包前先准备内置 Chromium（仅开发机需要）：

```bat
python tools\prepare_chromium.py
```

然后双击 **`build_exe.bat`**（需要本机有 Python 3.12 + PyInstaller）。

```bat
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean syucu-ics.spec
```

`build_exe.bat` 使用 `syucu-ics.spec`，产物为 `dist\syucu-ics.exe`，采用窗口模式（`console=False`），双击不显示终端。

打包说明：

- 产物：`syucu-ics.exe`；运行时 `.data` 数据目录在 **exe 同目录**（不可写时回退 `%LOCALAPPDATA%\syucu-ics\.data`）。
- 单文件模式首次启动会解压自身（含 Chromium）到 `.data\pyi-runtime`，约 4–10 秒；杀毒软件偶尔会对 PyInstaller 打包的程序误报，
  如被拦截请添加信任/白名单。
- 网页前端与 Chromium 内核都已嵌入 exe，不需要额外文件，也不需要目标电脑安装浏览器。

## 10. 隐私与安全

- Cookie 仅保存在本机 `.data/config.json`（源码运行时在项目内，exe 运行时在 exe 同目录/`%LOCALAPPDATA%`），
  不会上传；日志与网页接口中只显示脱敏值。
- `.data/`、`fixtures/` 已加入 `.gitignore`，**不要**把这两个目录发给别人（含个人课表与凭据）。
- 本工具只在 `127.0.0.1` 上提供网页服务，不监听局域网。
- 如不再需要，删除 `.data/config.json` 即可清除 Cookie；在教务系统/VPN 里修改密码或注销会话可使其立即失效。

## 11. 常见问题

1. **提示「Cookie 无效或已过期」**：重新扫码登录或重新粘贴 Cookie。
2. **扫码时没有弹出浏览器**：exe 内置 Chromium 会优先启动；若被安全软件拦截，可将 exe 加入信任，或设置 `JWXT_BROWSER` 指向本机 Edge/Chrome。用上面的一行命令确认 `find_browser()` 有输出，
   为空则设置 `set JWXT_BROWSER=C:\Program Files\Google\Chrome\Application\chrome.exe` 后重试；
   公司/学校的组策略可能禁止浏览器远程调试，此时请用手动方式。浏览器启动失败的原始输出会记录在
   `.data/chrome-launch.log`（正常登录成功后不会再需要这个文件）。
3. **扫码登录后一直显示「等待登录」**：这是正常的——工具**不会自动获取** Cookie。请先在浏览器窗口里
   完成扫码/账号密码登录，看到 VPN 门户或应用页面后，回到工具页点 **「获取 Cookie」**。
4. **点「获取 Cookie」提示「登录窗口仍停留在登录页」或「未检测到 VPN 登录 Cookie」**：
   说明浏览器里还没完成登录（或需要二次验证）。请在登录窗口内完成登录后再次点击；
   若登录窗口已被关闭，重新点「扫码登录」即可。请勿在登录完成前点击获取。
5. **扫码报浏览器启动失败/端口异常**：先关闭所有由工具启动的浏览器窗口，删除 `.data/chrome-profile*`
   目录后重试；确认没有残留浏览器进程占用 profile（任务管理器结束对应进程亦可）。
6. **「当前日期不在教学周历内」**：今天不是教学周（假期/开学前），页面可用日期选择器选一个教学周内日期试导出。
7. **没有导出任何课程**：该周可能没有课（考试周/假期），或课表尚未发布。
8. **端口被占用**：默认从 8765 起自动尝试后续端口，以启动日志打印的地址为准（同机可同时跑多个实例，端口自动 +1）。
9. **ICS 导入后没有提醒**：本工具默认已生成课前 15 分钟提醒（VALARM），可在网页导出区或 CLI `--reminder` 调整（0 表示不提醒）；若仍不生效，请在日历 App 里检查通知权限。
10. **双击 exe 提示「Windows 已保护你的电脑」**：点「更多信息 → 仍要运行」；这是未签名程序的常规提示。
11. **exe 找不到 `.data`/Cookie 丢了**：`.data` 在 exe 同目录；若 exe 放在 Program Files 等不可写目录，
    数据会存到 `%LOCALAPPDATA%\syucu-ics\.data`。复制 exe 时把 `.data` 一起复制即可保留 Cookie。
12. **应用窗口打开但内容空白**：新版把 WebView2 用户数据放在 `.data/webview-profile`，并在加载超时后自动回退到内置 Chromium 窗口；
    若仍为空白，可删除 `.data/webview-profile` 后重启，旧版本残留的 `%LOCALAPPDATA%\syucu-ics\EBWebView` 已不再使用、可以删除。

## 12. 测试

```bat
python -m unittest discover -s tests -t . -v
```

包括解析器（真实 fixtures）、ICS 格式校验、网络客户端、Web 接口、CDP mock 等测试，均不依赖真实网络。

- 独立验收报告：`QA_REPORT.md`（环境、结果表、问题清单、实机扫码验证步骤）
- 独立 ICS 校验器：`python tests/validate_ics.py 文件.ics`（可选 `--expect-events N`、`--selftest`）
- 真实链路测试（需要有效 Cookie）：`set JWXT_LIVE=1 && python -m unittest tests.test_acceptance -v`
- 已验证：全仓 **286 个用例通过**（3 个 live 用例默认跳过）；真实链路 check/export/服务端 E2E 通过；
  扫码登录 → **手动点击「获取 Cookie」** 的服务端全链路（mock CDP）通过。
  真实默认浏览器/Edge/Chrome 扫码窗口需在你的桌面上实机验证一次（开发沙箱无法启动浏览器），步骤见 QA_REPORT.md §9。

## 13. 免责声明

仅用于个人课表导出，便于自己安排时间；请遵守学校网络与信息系统使用规定，不要将 Cookie 分享给他人，
不要高频请求教务系统。课表以教务系统实际显示为准。

## 发布

主仓库（CNB）：https://cnb.cool/cgcqy123-ctrl/syucu-ics

镜像仓库（自动同步）：https://github.com/cgcqy123-ctrl/syucu-ics

Release 资源：

- `syucu-ics.exe`：单文件可执行程序（内置 Python 与依赖，无需目标电脑安装依赖）
- `syucu-ics.exe.sha256`：自动更新校验用的 SHA-256 摘要

更新流程：exe 启动时检查 CNB 仓库最新 Release；点击「前往 Release 下载」后打开 CNB Release 页面，手动下载并替换 exe。日常只向 CNB 推送代码，GitHub 由 `.cnb.yml` 流水线自动同步。
