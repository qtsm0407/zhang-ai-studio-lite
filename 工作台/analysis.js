"use strict";
/* 试卷分析开关（只在服务器上有）：学生数据（小题分、学情档案、答题卡、名单）只在老师打开时对 agent 开放；试卷题与题池等公开材料不设门。侧栏左下角显示状态：“开始试卷分析”开 2 小时，
   “关闭”马上关；开着时“分析结果”按考次列出分析结果供下载。页面载入时取一次状态，开着时每分钟看一次是否到点。
   接口：GET / POST api/analysis、GET api/analysis/file?path=（workspace.py）。本机没有这个开关（available 为 false），整块不显示。 */
(function () {
  const $ = (id) => document.getElementById(id);
  const W = () => window.Workbench;
  const HOURS = 2;
  const gate = {data: null, pending: false, timer: 0};

  function until(data) { const time = data?.until ? new Date(data.until) : null; return time && !Number.isNaN(time.getTime()) ? time : null; }
  function isOpen(data) { const time = until(data); return Boolean(data?.open) && (!time || time > new Date()); }
  function clock(time) { return time.toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit", hour12: false}); }
  async function request(options = {}) {
    const response = await fetch(W().api("analysis"), {cache: "no-store", credentials: "same-origin", ...options});
    const body = await response.json().catch(() => null);
    if (response.status === 401) { W().loginExpired(); throw new Error("请先登录"); }
    if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
    return body.data;
  }

  function render() {
    const data = gate.data, box = $("analysis-switch");
    clearTimeout(gate.timer); gate.timer = 0;
    box.hidden = !data?.available;
    if (box.hidden) return;
    const open = isOpen(data), time = until(data), toggle = $("analysis-toggle");
    box.classList.toggle("is-open", open);
    $("analysis-state").textContent = open ? (time ? `试卷分析开着，${clock(time)} 自动关闭` : "试卷分析开着") : "试卷分析：关闭";
    toggle.textContent = gate.pending ? (open ? "正在关闭…" : "正在开启…") : open ? "关闭" : "开始试卷分析";
    toggle.classList.toggle("secondary", open);
    toggle.disabled = gate.pending;
    $("analysis-results").hidden = !open;
    // 开着时至多一分钟看一次；到点那一刻再问一次服务端，显示为关闭。
    if (open && time) gate.timer = setTimeout(() => (isOpen(gate.data) ? render() : load()), Math.min(60000, Math.max(1000, time - Date.now() + 500)));
  }
  async function load() {
    if (!W().served()) return;
    try { gate.data = await request(); } catch (_) { if (gate.data) gate.data = {...gate.data, open: isOpen(gate.data)}; }
    render();
  }
  async function toggle() {
    if (gate.pending || !gate.data?.available) return;
    const open = !isOpen(gate.data);
    gate.pending = true; render();
    try {
      gate.data = await request({method: "POST", headers: {"Content-Type": "application/json"},
                                 body: JSON.stringify(open ? {open: true, hours: HOURS} : {open: false})});
    } catch (error) {
      W().showToast(`${open ? "没能开启" : "没能关闭"}：${error.message}`, false);
    } finally {
      gate.pending = false; render();
    }
  }
  async function showResults() {
    const w = W(), dialog = $("analysis"), list = $("analysis-list"), status = $("analysis-status");
    list.replaceChildren(); status.textContent = "正在载入…";
    if (!dialog.open) dialog.showModal();
    try {
      gate.data = await request();
      render();
      if (!isOpen(gate.data)) { status.textContent = "试卷分析已经关闭。"; return; }
      const files = gate.data.files || [], groups = new Map();
      status.textContent = files.length ? "" : "还没有分析结果";
      for (const file of files) groups.set(file.exam, [...(groups.get(file.exam) || []), file]);
      for (const [exam, rows] of groups) {
        const section = w.el("section", "group"), header = w.el("h3", "group-header"), items = w.el("ul", "analysis-files");
        header.append(w.el("span", "", exam), w.el("span", "group-count", `${rows.length} 份`));
        for (const file of rows) {
          const link = w.el("a", "analysis-file"), size = w.sizeLabel(file.size);
          link.href = w.api(`analysis/file?path=${encodeURIComponent(file.path)}`);
          link.setAttribute("download", file.name); link.title = file.path;
          link.setAttribute("aria-label", `下载 ${file.name}（${size}）`);
          link.append(w.fileIcon(file.name.split(".").pop().toLowerCase()), w.el("span", "analysis-file-name", file.name),
                      w.el("span", "analysis-file-size", size), w.glyph("analysis-file-get", w.downloadPaths));
          const row = w.el("li"); row.append(link); items.append(row);
        }
        section.append(header, items); list.append(section);
      }
    } catch (error) {
      status.textContent = `分析结果没载入：${error.message}`;
    }
  }

  function init() {
    if (!$("analysis-switch")) return;
    $("analysis-toggle").addEventListener("click", toggle);
    $("analysis-results").addEventListener("click", showResults);
    $("analysis-done").addEventListener("click", () => $("analysis").close());
    load();
  }
  document.addEventListener("DOMContentLoaded", init);
})();
