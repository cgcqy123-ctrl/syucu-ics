/* 教务课表 → 日历 ICS：本地单页脚本
 *
 * 原生 JavaScript，无任何外部依赖/CDN。
 * 负责：Cookie 状态卡、扫码登录轮询、手动 Cookie 保存、课表预览、ICS 导出下载。
 */
(function () {
  "use strict";

  const DAY_LABELS = ["", "星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"];
  const QR_ACTIVE_STATES = ["starting", "waiting_scan"];
  const QR_POLL_MS = 1200;      // 扫码状态轮询间隔
  const QR_SCREEN_MS = 1500;    // 登录窗口截图轮询间隔
  const DEFAULT_REMINDER_MINUTES = 15;
  const MAX_REMINDER_MINUTES = 10080;

  let selectedDate = todayString();
  let qrPollTimer = null;
  let qrScreenTimer = null;
  let qrActive = false;
  let alertTimer = null;
  let statusTimer = null;

  // ---------------------------------------------------------------- 工具
  function $(id) {
    return document.getElementById(id);
  }

  function pad2(value) {
    return value < 10 ? "0" + value : String(value);
  }

  function todayString() {
    const now = new Date();
    return now.getFullYear() + "-" + pad2(now.getMonth() + 1) + "-" + pad2(now.getDate());
  }

  function parseIsoDate(text) {
    const parts = String(text || "").split("-").map(Number);
    if (parts.length !== 3 || parts.some(isNaN)) {
      return null;
    }
    return new Date(parts[0], parts[1] - 1, parts[2]);
  }

  function isoDate(dt) {
    return dt.getFullYear() + "-" + pad2(dt.getMonth() + 1) + "-" + pad2(dt.getDate());
  }

  function addDays(isoText, days) {
    const dt = parseIsoDate(isoText);
    if (!dt) {
      return isoText;
    }
    dt.setDate(dt.getDate() + days);
    return isoDate(dt);
  }

  function shortDate(isoText) {
    const dt = parseIsoDate(isoText);
    if (!dt) {
      return isoText;
    }
    return pad2(dt.getMonth() + 1) + "-" + pad2(dt.getDate());
  }

  function formatUpdatedAt(text) {
    if (!text) {
      return "—";
    }
    return String(text).replace("T", " ").replace(/\+\d{2}:\d{2}$/, "").replace(/\.\d+$/, "");
  }

  function getReminderMinutes() {
    const input = $("reminder-minutes");
    let value = input ? parseInt(input.value, 10) : DEFAULT_REMINDER_MINUTES;
    if (isNaN(value)) {
      value = DEFAULT_REMINDER_MINUTES;
    }
    if (value < 0) {
      value = 0;
    } else if (value > MAX_REMINDER_MINUTES) {
      value = MAX_REMINDER_MINUTES;
    }
    if (input) {
      input.value = String(value);
    }
    return value;
  }

  async function saveReminderSetting() {
    const input = $("reminder-minutes");
    const minutes = getReminderMinutes();
    try {
      const data = await requestJson("/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reminder_minutes: minutes })
      });
      if (data && typeof data.reminder_minutes === "number") {
        input.value = String(data.reminder_minutes);
      }
    } catch (err) {
      showAlert("保存提醒设置失败：" + err.message, "error");
    }
  }

  function showAlert(message, type) {
    const bar = $("alert");
    bar.textContent = message;
    bar.className = "alert " + (type || "info");
    bar.hidden = false;
    if (alertTimer) {
      clearTimeout(alertTimer);
    }
    if (type !== "error") {
      alertTimer = setTimeout(hideAlert, 6000);
    }
  }

  function hideAlert() {
    const bar = $("alert");
    bar.hidden = true;
    bar.textContent = "";
    if (alertTimer) {
      clearTimeout(alertTimer);
      alertTimer = null;
    }
  }

  function setBusy(button, busy, busyText) {
    if (!button) {
      return;
    }
    if (busy) {
      if (!button.dataset.originalText) {
        button.dataset.originalText = button.textContent;
      }
      button.textContent = busyText || "处理中…";
      button.disabled = true;
    } else {
      button.textContent = button.dataset.originalText || button.textContent;
      button.disabled = false;
    }
  }

  async function requestJson(url, options) {
    const response = await fetch(url, options || {});
    let data = null;
    const contentType = response.headers.get("content-type") || "";
    if (contentType.indexOf("application/json") !== -1) {
      try {
        data = await response.json();
      } catch (err) {
        data = null;
      }
    }
    if (!response.ok || (data && data.ok === false)) {
      const message = (data && data.message) || ("请求失败（HTTP " + response.status + "）");
      const error = new Error(message);
      error.code = data && data.error;
      error.status = response.status;
      throw error;
    }
    return data;
  }

  // ------------------------------------------------------------ 自动更新
  function formatBytes(value) {
    const bytes = Number(value) || 0;
    if (bytes <= 0) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / 1024 / 1024).toFixed(1) + " MB";
  }

  function renderUpdate(data) {
    if (!data) return;
    $("update-version").textContent = "当前版本：" + (data.current || "—") + (data.latest ? " · 最新：" + data.latest : "");
    $("update-message").textContent = data.message || "";
    const status = data.status || "idle";
    const available = Boolean(data.available);
    const frozen = data.frozen !== false;
    // 自动更新改为直接跳转 Release 下载：不再展示下载进度/自动安装按钮。
    $("btn-update-download").hidden = !(frozen && available && status !== "checking");
    $("update-progress").hidden = true;
    const notes = (data.notes || "").replace(/\s+/g, " ").trim().slice(0, 160);
    $("update-detail").textContent = notes || "点击「前往 Release 下载」获取最新 exe。";
  }

  async function loadUpdate() {
    try {
      const data = await requestJson("/api/update");
      renderUpdate(data);
      return data;
    } catch (err) {
      $("update-message").textContent = "读取更新状态失败：" + err.message;
      return null;
    }
  }

  async function updateAction(path, button) {
    setBusy(button, true);
    try {
      const data = await requestJson(path, { method: "POST", body: JSON.stringify({}), headers: { "Content-Type": "application/json" } });
      renderUpdate(data);
    } catch (err) {
      showAlert("更新操作失败：" + err.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // ---------------------------------------------------------- Cookie 状态
  async function loadStatus() {
    try {
      const data = await requestJson("/api/status");
      renderStatus(data);
      // 页面刷新后若扫码会话仍在进行，恢复面板与轮询
      if (data.qr && QR_ACTIVE_STATES.indexOf(data.qr.state) !== -1) {
        openQrPanel(true);
        applyQrState(data.qr);
        startQrPolling();
      }
      return data;
    } catch (err) {
      showAlert("读取状态失败：" + err.message, "error");
      return null;
    }
  }

  function renderStatus(data) {
    const dot = $("status-dot");
    const title = $("status-title");
    if (data.cookie_configured) {
      dot.className = "dot ok";
      title.textContent = "Cookie 已配置";
    } else {
      dot.className = "dot err";
      title.textContent = "Cookie 未配置";
    }
    $("status-cookie").textContent = "脱敏 Cookie：" + (data.cookie_masked || "—");
    const student = data.student || {};
    if (student.name) {
      $("status-student").textContent =
        "学生：" + student.name + (student.id ? "（" + student.id + "）" : "");
    } else {
      $("status-student").textContent = "";
    }
    if (data.week) {
      $("status-week").textContent =
        "当前第 " + data.week + (data.total_weeks ? " / " + data.total_weeks : "") + " 周";
    } else {
      $("status-week").textContent = "";
    }
    $("status-meta").textContent = "更新时间：" + formatUpdatedAt(data.cookie_updated_at);
    if (typeof data.reminder_minutes === "number") {
      const reminderInput = $("reminder-minutes");
      if (reminderInput && document.activeElement !== reminderInput) {
        reminderInput.value = String(data.reminder_minutes);
      }
    }
  }

  // -------------------------------------------------------------- 课表
  async function loadTimetable(dateText) {
    const target = dateText || selectedDate || todayString();
    selectedDate = target;
    $("date-input").value = target;
    const summary = $("tt-summary");
    summary.textContent = "加载中…";
    try {
      const data = await requestJson("/api/timetable?date=" + encodeURIComponent(target));
      renderTimetable(data);
    } catch (err) {
      summary.textContent = "";
      renderTimetableEmpty();
      if (err.status === 401) {
        showAlert("请先配置 Cookie：可以扫码登录，或手动粘贴 Cookie。", "warn");
      } else {
        showAlert("获取课表失败：" + err.message, "error");
      }
    }
  }

  function renderTimetableEmpty() {
    $("table-wrap").hidden = true;
    $("tt-empty").hidden = false;
    $("tt-notes").textContent = "";
  }

  function renderTimetable(data) {
    const courses = data.courses || [];
    const notes = data.notes || [];
    const warnings = data.warnings || [];
    $("tt-summary").textContent =
      "第" + data.week + "周（" + data.monday + " ~ " + data.sunday + "）· 共 " +
      courses.length + " 门课程";

    if (!courses.length) {
      renderTimetableEmpty();
      if (notes.length) {
        $("tt-empty").hidden = true;
        $("table-wrap").hidden = false;
        renderHead(data);
        renderBody(data);
      }
    } else {
      $("table-wrap").hidden = false;
      $("tt-empty").hidden = true;
      renderHead(data);
      renderBody(data);
    }

    const list = $("tt-notes");
    list.textContent = "";
    notes.forEach(function (note) {
      const item = document.createElement("li");
      const weekday = note.weekday || DAY_LABELS[note.day] || "";
      const periods = (note.periods || []).join("、");
      item.textContent = weekday + (periods ? " 第" + periods + "节" : "") + "：" + note.text;
      list.appendChild(item);
    });
    warnings.forEach(function (text) {
      const item = document.createElement("li");
      item.textContent = "提示：" + text;
      list.appendChild(item);
    });
  }

  function renderHead(data) {
    const row = $("tt-head-row");
    row.textContent = "";
    const today = todayString();
    for (let day = 1; day <= 7; day += 1) {
      const cell = document.createElement("th");
      const weekdayDate = addDays(data.monday, day - 1);
      const label = document.createElement("span");
      label.textContent = DAY_LABELS[day];
      const dateSpan = document.createElement("span");
      dateSpan.className = "th-date";
      dateSpan.textContent = shortDate(weekdayDate);
      cell.appendChild(label);
      cell.appendChild(dateSpan);
      if (weekdayDate === today) {
        cell.className = "today";
      }
      row.appendChild(cell);
    }
  }

  function buildCourseNode(course) {
    const box = document.createElement("div");
    box.className = "course";

    const name = document.createElement("div");
    name.className = "course-name";
    name.textContent = course.name || "（未命名课程）";
    box.appendChild(name);

    const time = document.createElement("div");
    time.className = "course-time";
    const periods = (course.periods || []).join("、");
    time.textContent = (course.start || "") + "-" + (course.end || "") +
      (periods ? " · 第" + periods + "节" : "");
    box.appendChild(time);

    const metaParts = [];
    if (course.location) {
      metaParts.push(course.location);
    }
    if (course.attr) {
      metaParts.push(course.attr);
    }
    if (course.credit) {
      metaParts.push(course.credit + " 学分");
    }
    if (metaParts.length) {
      const meta = document.createElement("div");
      meta.className = "course-meta";
      meta.textContent = metaParts.join(" · ");
      box.appendChild(meta);
    }
    return box;
  }

  function renderBody(data) {
    const byDay = { 1: [], 2: [], 3: [], 4: [], 5: [], 6: [], 7: [] };
    (data.courses || []).forEach(function (course) {
      if (byDay[course.day]) {
        byDay[course.day].push(course);
      }
    });
    let rowCount = 1;
    for (let day = 1; day <= 7; day += 1) {
      rowCount = Math.max(rowCount, byDay[day].length);
    }
    const body = $("tt-body");
    body.textContent = "";
    for (let index = 0; index < rowCount; index += 1) {
      const tr = document.createElement("tr");
      for (let day = 1; day <= 7; day += 1) {
        const td = document.createElement("td");
        const items = byDay[day];
        if (items[index]) {
          td.appendChild(buildCourseNode(items[index]));
        }
        tr.appendChild(td);
      }
      body.appendChild(tr);
    }
  }

  // -------------------------------------------------------------- 考试
  async function loadExams(silent) {
    const summary = $("exam-summary");
    if (!silent) {
      summary.textContent = "加载中…";
    }
    try {
      const data = await requestJson("/api/exams");
      renderExams(data);
      return data;
    } catch (err) {
      renderExamsEmpty();
      if (err.status === 401) {
        $("exam-empty").textContent = err.message || "请先配置 Cookie 后再查看考试安排。";
      } else {
        summary.textContent = "";
        $("exam-empty").textContent = "暂无考试安排：" + (err.message || "获取失败");
        if (!silent) {
          showAlert("获取考试安排失败：" + err.message, "error");
        }
      }
      return null;
    }
  }

  function renderExamsEmpty() {
    $("exam-table-wrap").hidden = true;
    $("exam-empty").hidden = false;
    $("exam-empty").textContent = "暂无考试安排：请先配置 Cookie，然后点击「刷新考试安排」。";
    $("exam-summary").textContent = "";
    $("exam-notes").textContent = "";
  }

  function appendExamMeta(box, text) {
    if (!text) {
      return;
    }
    const meta = document.createElement("div");
    meta.className = "exam-meta";
    meta.textContent = text;
    box.appendChild(meta);
  }

  function buildExamCell(text, metaText, bold) {
    const td = document.createElement("td");
    if (text) {
      if (bold) {
        const name = document.createElement("div");
        name.className = "exam-name";
        name.textContent = text;
        td.appendChild(name);
      } else {
        td.appendChild(document.createTextNode(text));
      }
    }
    appendExamMeta(td, metaText);
    return td;
  }

  function renderExams(data) {
    const exams = data.exams || [];
    const warnings = data.warnings || [];
    const typeName = data.exam_type_name || "";
    $("exam-summary").textContent =
      (data.semester_name || data.semester || "当前学期") +
      (typeName ? " · " + typeName : "") +
      " · 共 " + exams.length + " 场考试";
    const notes = $("exam-notes");
    notes.textContent = "";

    if (!exams.length) {
      $("exam-table-wrap").hidden = true;
      $("exam-empty").hidden = false;
      $("exam-empty").textContent = "当前学期暂无考试安排。";
    } else {
      $("exam-table-wrap").hidden = false;
      $("exam-empty").hidden = true;
      const body = $("exam-body");
      body.textContent = "";
      exams.forEach(function (exam) {
        const tr = document.createElement("tr");
        const timeText = (exam.date || "") + " " + (exam.weekday || "") + " " +
          (exam.start || "") + "-" + (exam.end || "");
        tr.appendChild(buildExamCell(timeText, exam.session, false));
        tr.appendChild(buildExamCell(exam.course_name || "（未命名课程）", exam.course_code, true));
        tr.appendChild(buildExamCell(exam.location || "—", exam.exam_campus || exam.campus, false));
        tr.appendChild(buildExamCell(exam.seat_no || "—", "", false));
        tr.appendChild(buildExamCell(exam.ticket_no || "—", "", false));
        tr.appendChild(buildExamCell(exam.teacher || "—", "", false));
        tr.appendChild(buildExamCell(exam.note || "—", "", false));
        body.appendChild(tr);
      });
    }

    warnings.forEach(function (text) {
      const item = document.createElement("li");
      item.textContent = "提示：" + text;
      notes.appendChild(item);
    });
  }

  // -------------------------------------------------------------- 导出
  function parseFilename(disposition) {
    if (!disposition) {
      return "kebiao.ics";
    }
    let match = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
    if (match) {
      try {
        return decodeURIComponent(match[1]);
      } catch (err) {
        return match[1];
      }
    }
    match = /filename="?([^";]+)"?/i.exec(disposition);
    return match ? match[1] : "kebiao.ics";
  }

  async function downloadIcsFile(url, button) {
    try {
      setBusy(button, true, "正在生成…");
      const response = await fetch(url);
      const contentType = response.headers.get("content-type") || "";
      if (!response.ok || contentType.indexOf("application/json") !== -1) {
        let message = "导出失败（HTTP " + response.status + "）";
        try {
          const data = await response.json();
          if (data && data.message) {
            message = data.message;
          }
        } catch (err) {
          /* 非 JSON 响应时用默认提示 */
        }
        throw new Error(message);
      }
      const blob = await response.blob();
      const filename = parseFilename(response.headers.get("content-disposition"));
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob);
      link.download = filename;
      link.style.display = "none";
      document.body.appendChild(link);
      link.click();
      setTimeout(function () {
        URL.revokeObjectURL(link.href);
        link.remove();
      }, 3000);
      showAlert("已开始下载：" + filename, "success");
    } catch (err) {
      showAlert("导出失败：" + err.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  async function exportIcs(future) {
    const dateText = selectedDate || todayString();
    const reminder = getReminderMinutes();
    let url = "/api/export.ics?date=" + encodeURIComponent(dateText) +
      "&future=" + encodeURIComponent(future) +
      "&reminder=" + encodeURIComponent(reminder);
    if ($("include-exams").checked) {
      url += "&exams=1";
    }
    const button = future > 0 ? $("btn-export-future") : $("btn-export-week");
    await downloadIcsFile(url, button);
  }

  async function exportExams() {
    const reminder = getReminderMinutes();
    await downloadIcsFile(
      "/api/exams.ics?reminder=" + encodeURIComponent(reminder),
      $("btn-export-exams")
    );
  }

  // -------------------------------------------------------------- 扫码
  function openQrPanel(open) {
    $("qr-panel").hidden = !open;
    $("btn-qr-cancel").hidden = !open;
  }

  function setQrStateText(state, message) {
    const stateNode = $("qr-state");
    const textMap = {
      idle: "未开始",
      starting: "正在启动登录窗口…",
      waiting_scan: "等待登录：今日校园扫码 → 教务系统登录 → 进入主页后点击「获取 Cookie」",
      success: "登录成功，已获取 Cookie",
      error: "扫码登录失败",
      cancelled: "已取消扫码登录（窗口最长保持 5 分钟）"
    };
    stateNode.textContent = textMap[state] || state || "未知状态";
    stateNode.className = "qr-state" + (state === "success" ? " success" : "") +
      (state === "error" ? " error" : "");
    $("qr-message").textContent = message || "";
  }

  async function startQr() {
    hideAlert();
    const button = $("btn-qr-start");
    setBusy(button, true, "正在启动…");
    try {
      const data = await requestJson("/api/qr/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}"
      });
      openQrPanel(true);
      applyQrState(data.qr || {});
      startQrPolling();
    } catch (err) {
      showAlert("扫码登录启动失败：" + err.message, "error");
    } finally {
      // 会话已进入轮询状态时按钮由 applyQrState 接管，这里不还原
      if (!qrActive) {
        setBusy(button, false);
      }
    }
  }

  async function captureQrCookie() {
    hideAlert();
    const button = $("btn-qr-capture");
    setBusy(button, true, "正在获取 Cookie…");
    try {
      const data = await requestJson("/api/qr/capture", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}"
      });
      stopQrPolling(true);
      $("btn-qr-capture").hidden = true;
      const hint = data.week
        ? "已获取 Cookie：第" + data.week + "周，本周 " + data.courses + " 门课程。"
        : (data.message || "已获取并保存 Cookie。");
      showAlert(hint, "success");
      if (data.qr) {
        applyQrState(data.qr);
      }
      await loadStatus();
      await loadTimetable(selectedDate);
      await loadExams(true);
    } catch (err) {
      // 未登录/未完成登录时保持登录窗口与面板，用户可完成登录后再次点击
      showAlert("获取 Cookie 失败：" + err.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  function startQrPolling() {
    stopQrPolling(false);
    qrPollTimer = setInterval(pollQrStatus, QR_POLL_MS);
    qrScreenTimer = setInterval(refreshQrScreen, QR_SCREEN_MS);
  }

  function stopQrPolling(resetActive) {
    if (qrPollTimer) {
      clearInterval(qrPollTimer);
      qrPollTimer = null;
    }
    if (qrScreenTimer) {
      clearInterval(qrScreenTimer);
      qrScreenTimer = null;
    }
    if (resetActive) {
      qrActive = false;
    }
  }

  async function pollQrStatus() {
    try {
      const data = await requestJson("/api/qr/status");
      applyQrState(data.qr || {});
    } catch (err) {
      stopQrPolling(true);
      showAlert("读取扫码状态失败：" + err.message, "error");
    }
  }

  function applyQrState(qr) {
    const state = qr.state || "idle";
    setQrStateText(state, qr.message);
    qrActive = QR_ACTIVE_STATES.indexOf(state) !== -1;
    if (qrActive) {
      $("btn-qr-cancel").hidden = false;
      $("btn-qr-start").textContent = "扫码登录中…";
      $("btn-qr-start").disabled = true;
      $("qr-placeholder").textContent = "正在等待登录窗口画面…";
      // 只有进入等待登录阶段才显示「获取 Cookie」按钮（登录完成后由用户点击）
      $("btn-qr-capture").hidden = state !== "waiting_scan";
    } else {
      $("btn-qr-cancel").hidden = true;
      $("btn-qr-capture").hidden = true;
      $("btn-qr-start").textContent = "扫码登录";
      $("btn-qr-start").disabled = false;
    }

    if (state === "success") {
      stopQrPolling(true);
      showAlert("登录成功，已获取 Cookie！", "success");
      loadStatus();
      loadTimetable(selectedDate);
      loadExams(true);
      setTimeout(function () {
        openQrPanel(false);
      }, 1800);
    } else if (state === "error") {
      stopQrPolling(true);
      showAlert(qr.message || "扫码登录失败，可重试或手动粘贴 Cookie。", "error");
    } else if (state === "cancelled") {
      stopQrPolling(true);
      openQrPanel(false);
    }

    if (qrActive && typeof qr.screenshot_seq === "number" && qr.screenshot_seq > 0) {
      refreshQrScreen();
    }
  }

  function refreshQrScreen() {
    if (!qrActive) {
      return;
    }
    // 仅在扫码进行中轮询最新截图；无截图时后端返回 204，由 onerror 显示占位提示
    const image = $("qr-screen");
    image.src = "/api/qr/screen.png?t=" + Date.now();
  }

  async function cancelQr() {
    const button = $("btn-qr-cancel");
    setBusy(button, true, "正在取消…");
    try {
      const data = await requestJson("/api/qr/cancel", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}"
      });
      applyQrState(data.qr || {});
      showAlert("已取消扫码登录。", "info");
    } catch (err) {
      showAlert("取消扫码失败：" + err.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // ------------------------------------------------------ 手动保存 Cookie
  async function saveCookie() {
    const raw = $("cookie-input").value.trim();
    if (!raw) {
      showAlert("请先粘贴 Cookie 内容。", "warn");
      return;
    }
    hideAlert();
    const button = $("btn-save-cookie");
    setBusy(button, true, "正在验证…");
    try {
      const data = await requestJson("/api/cookie", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cookie: raw })
      });
      $("cookie-input").value = "";
      const hint = data.week
        ? "Cookie 保存成功：第" + data.week + "周，本周 " + data.courses + " 门课程。"
        : (data.message || "Cookie 已保存。");
      showAlert(hint, "success");
      await loadStatus();
      await loadTimetable(selectedDate);
      await loadExams(true);
    } catch (err) {
      showAlert("Cookie 保存失败：" + err.message, "error");
    } finally {
      setBusy(button, false);
    }
  }

  // -------------------------------------------------------------- 事件
  function bindEvents() {
    $("btn-refresh-status").addEventListener("click", loadStatus);
    $("btn-update-check").addEventListener("click", function () { updateAction("/api/update/check", this); });
    $("btn-update-download").addEventListener("click", function () {
      window.open("/api/update/release", "_blank", "noopener");
    });
    $("btn-reopen-cookie").addEventListener("click", function () {
      const section = $("cookie-section");
      section.scrollIntoView({ behavior: "smooth", block: "start" });
      section.classList.add("flash");
      setTimeout(function () {
        section.classList.remove("flash");
      }, 1600);
      $("btn-qr-start").focus();
    });
    $("btn-qr-start").addEventListener("click", startQr);
    $("btn-qr-capture").addEventListener("click", captureQrCookie);
    $("btn-qr-cancel").addEventListener("click", cancelQr);
    $("btn-save-cookie").addEventListener("click", saveCookie);
    $("btn-exam-refresh").addEventListener("click", function () { loadExams(false); });
    $("btn-export-exams").addEventListener("click", exportExams);
    $("reminder-minutes").addEventListener("change", saveReminderSetting);

    $("date-input").addEventListener("change", function (event) {
      const value = event.target.value;
      if (value) {
        selectedDate = value;
        loadTimetable(value);
      }
    });
    $("btn-this-week").addEventListener("click", function () {
      loadTimetable(todayString());
    });
    $("btn-prev-week").addEventListener("click", function () {
      loadTimetable(addDays(selectedDate, -7));
    });
    $("btn-next-week").addEventListener("click", function () {
      loadTimetable(addDays(selectedDate, 7));
    });

    $("btn-export-week").addEventListener("click", function () {
      exportIcs(0);
    });
    $("btn-export-future").addEventListener("click", function () {
      let weeks = parseInt($("future-weeks").value, 10);
      if (isNaN(weeks) || weeks < 0) {
        weeks = 0;
      }
      if (weeks > 20) {
        weeks = 20;
        $("future-weeks").value = "20";
      }
      exportIcs(weeks);
    });

    // 截图加载失败（暂无画面）时显示占位提示
    $("qr-screen").addEventListener("load", function () {
      $("qr-screen").hidden = false;
      $("qr-placeholder").hidden = true;
    });
    $("qr-screen").addEventListener("error", function () {
      $("qr-screen").hidden = true;
      $("qr-placeholder").hidden = false;
      $("qr-placeholder").textContent = "正在等待登录窗口画面…";
    });
  }

  function init() {
    selectedDate = todayString();
    $("date-input").value = selectedDate;
    bindEvents();
    loadStatus();
    loadUpdate();
    loadTimetable(selectedDate);
    loadExams(true);
    // 启动时后台自动检查更新（不自动下载），失败不影响使用
    requestJson("/api/update/check", { method: "POST", body: JSON.stringify({}), headers: { "Content-Type": "application/json" } }).then(renderUpdate).catch(function () {});
    // 轻微的定期刷新，让 Cookie 状态卡保持最新（页面不可见时暂停）
    statusTimer = setInterval(function () {
      if (!document.hidden) {
        loadStatus();
      }
    }, 30000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
