"use strict";
/* 工作台外壳：侧栏导航与路由、资料库（按教材章节分组、类型与细类筛选、下载与打包）、考试资料按考次分组、快速预览；
   题库见 bank.js，标注见 label.js，试卷分析与考试侧栏见 exam.js，上传见 upload.js，侧栏左下角的试卷分析开关见 analysis.js。 */
(function () {
  const catalog = window.WORKSPACE_CATALOG;
  const R = window.WorkspaceRender;
  const $ = (id) => document.getElementById(id);
  const NS = "http://www.w3.org/2000/svg";
  const collator = new Intl.Collator("zh-CN", {numeric: true});
  const CN = "零一二三四五六七八九十";
  const FORMAT = {pdf: ["PDF", "pdf"], docx: ["WORD", "word"], doc: ["WORD", "word"], pptx: ["PPT", "ppt"], ppt: ["PPT", "ppt"], md: ["MD", "md"], html: ["HTML", "html"], htm: ["HTML", "html"], exam: ["分析", "other"]};
  const FORMAT_FILTER = {pdf: ["pdf"], word: ["docx", "doc"], ppt: ["pptx", "ppt"], md: ["md"], html: ["html", "htm"]};
  const PAGE = 120;
  const TYPE_ORDER = ["备课稿", "课件", "学案", "习题", "试卷", "讲义", "教材"];
  // 试卷不散在各章里：每册单列一项“试卷”，与各章并排（#/library/<册>/试卷）。
  const PAPER = "试卷";
  // 资料类型的颜色与图形：左栏“类型”、列表里的类型分块和文件图标共用一套，颜色之外另有图形与文字。
  const TYPE_STYLE = {
    备课稿: ["orange", '<path d="M7.6 3H4.6A1.6 1.6 0 0 0 3 4.6v6.8A1.6 1.6 0 0 0 4.6 13h6.8a1.6 1.6 0 0 0 1.6-1.6V8.4"/><path d="M11.7 2.6a1.4 1.4 0 0 1 2 2L8.6 9.7l-2.4.6.6-2.4z"/>'],
    课件: ["red", '<rect x="2" y="2.8" width="12" height="8.7" rx="1.6"/><path d="M8 11.5V14M5.5 14h5"/><path class="solid" d="M6.8 5.1v4.1l3.3-2.05z"/>'],
    学案: ["green", '<path d="M8 3.2 1.6 6.2 8 9.2l6.4-3z"/><path d="M4.2 7.6v3c1.1 1.1 2.4 1.7 3.8 1.7s2.7-.6 3.8-1.7v-3"/><path d="M14.4 6.2v3.5"/>'],
    习题: ["blue", '<path d="m2.4 4.5 1.3 1.3 2.3-2.5"/><path d="M8.2 4.6h5.4"/><path d="m2.4 9.3 1.3 1.3 2.3-2.5"/><path d="M8.2 9.4h5.4"/><path d="M3 13.4h2M8.2 13.4h5.4"/>'],
    试卷: ["purple", '<path d="M5.6 3.3h-1A1.6 1.6 0 0 0 3 4.9v7.5A1.6 1.6 0 0 0 4.6 14h6.8a1.6 1.6 0 0 0 1.6-1.6V4.9a1.6 1.6 0 0 0-1.6-1.6h-1"/><rect x="5.6" y="2" width="4.8" height="2.6" rx="1"/><path d="m5.8 9.2 1.6 1.6 2.9-3.2"/>'],
    讲义: ["teal", '<path d="M3 3.8h10M3 6.6h10M3 9.4h10M3 12.2h6"/>'],
    教材: ["slate", '<path d="M3 3.2c1.8-.7 3.6-.6 5 .6v9.4c-1.4-1.1-3.2-1.3-5-.6z"/><path d="M13 3.2c-1.8-.7-3.6-.6-5 .6v9.4c1.4-1.1 3.2-1.3 5-.6z"/>'],
  };
  const typeRank = (type) => (TYPE_ORDER.indexOf(type) + 1) || 99;
  // 细类（课件的课型、备课稿的学科哲学与课型）：顺序与默认值来自 工作区.json，经 catalog.subtypes 传来。
  const SUBTYPES = catalog?.subtypes || {};
  const subtypeOrder = (type) => SUBTYPES[type]?.order || [];
  const subtypeRank = (item) => (subtypeOrder(item.type).indexOf(item.subtype) + 1) || 99;
  const subtypeTag = (item) => item.subtype && item.subtype !== SUBTYPES[item.type]?.default ? item.subtype.replace(new RegExp(`(.{2,})${item.type}$`), "$1") : "";
  const COLLECTION_ORDER = ["导学案", "反馈检测", "学科哲学备课稿"];
  // Word 与 PPT 在网页上看转换好的 PDF 预览，原件只供下载。
  const OFFICE = ["docx", "doc", "pptx", "ppt"];
  const officeName = (format) => format.startsWith("ppt") ? "PPT" : "Word";
  const EXAMS = "周考/考试";
  // 考试类别：周考、月考、期中考、期末考常驻侧栏；其他考次（单元测等）有资料时才出现。
  const EXAM_LEVELS = ["周考", "月考", "期中考", "期末考"];
  const SESSION = /(周考|月考|期中|期末|单元测(?:试)?)[\s_-]*([0-9０-９]{1,3}|[一二三四五六七八九十]{1,3})?/;
  const DOWNLOAD_PATHS = ["M8 2.5v8", "M4.5 7 8 10.5 11.5 7", "M3 13.5h10"];
  const ZIP_LIMIT = {files: 3000, bytes: 4 * 1024 ** 3, confirm: 1024 ** 3};
  const items = catalog && Array.isArray(catalog.items) ? catalog.items : [];
  const books = catalog && Array.isArray(catalog.books) ? catalog.books : [];
  const byPath = new Map(items.map((item) => [item.path, item]));
  const lib = {route: null, type: "", subtype: "", units: [], rendered: 0, list: [], current: null, tocIndex: -1, jumpY: -1, spyFrame: 0};
  const preview = {list: [], index: -1};
  let toastTimer = 0;
  let observer = null;

  /* ---------------- 共用小工具 ---------------- */
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }
  function svgNode(tag, attrs, parent) {
    const node = document.createElementNS(NS, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (parent) parent.append(node);
    return node;
  }
  function glyph(className, paths) {
    const svg = svgNode("svg", {class: className, viewBox: "0 0 16 16", "aria-hidden": "true"});
    for (const d of paths) svgNode("path", {d}, svg);
    return svg;
  }
  const COPY_PATHS = ["M10.5 5.5V4a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v4.5a2 2 0 0 0 2 2h1.5", "M7.5 5.5h4.5a2 2 0 0 1 2 2V12a2 2 0 0 1-2 2H7.5a2 2 0 0 1-2-2V7.5a2 2 0 0 1 2-2z"];
  function copyButton(label, text, done) {
    const button = el("button", "icon-button copy-action");
    button.type = "button"; button.title = label; button.setAttribute("aria-label", label);
    button.append(glyph("glyph-copy", COPY_PATHS), glyph("glyph-done", ["m3.5 8.5 3 3 6-7"]));
    button.addEventListener("click", () => copyText(text, button, done, "无法写入剪贴板，请手动选中复制"));
    return button;
  }
  // 接口回 401：侧栏露出“重新登录”（提示条与上传对话框共用）。
  function loginExpired() {
    $("account-actions").hidden = false; $("login-again").hidden = false;
    $("account-status").textContent = "登录已过期，请重新登录。";
  }
  function showToast(message, ok = true) {
    if (!ok && /HTTP 401\b/.test(message)) {
      message = message.replace(/HTTP 401\b/g, "登录已过期，请重新登录");
      loginExpired();
    }
    const toast = $("toast");
    toast.dataset.tone = ok ? "ok" : "error"; toast.classList.add("is-visible"); $("toast-text").textContent = message;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => toast.classList.remove("is-visible"), 2200);
  }
  async function copyText(text, button, done, failed) {
    try {
      await navigator.clipboard.writeText(text);
      if (button) { button.classList.add("is-done"); setTimeout(() => button.classList.remove("is-done"), 1600); }
      showToast(done, true);
    } catch (_) { showToast(failed || "无法写入剪贴板", false); }
  }
  function fileIcon(format, type) {
    // 给出类型时，纸面图形和色标颜色表示类型，色标文字仍是格式；不给类型时按格式着色。
    const [label, tone] = FORMAT[format] || [String(format).toUpperCase().slice(0, 4), "other"];
    const kind = TYPE_STYLE[type];
    const svg = svgNode("svg", {class: `file-icon ${kind ? `kind-${kind[0]}` : `tone-${tone}`}`, viewBox: "0 0 32 40", "aria-hidden": "true"});
    svgNode("path", {class: "paper", d: "M5 1.5h15.5l8 8V35a3.5 3.5 0 0 1-3.5 3.5H5A3.5 3.5 0 0 1 1.5 35V5A3.5 3.5 0 0 1 5 1.5z"}, svg);
    svgNode("path", {class: "fold", d: "M20.5 1.5V7a2.5 2.5 0 0 0 2.5 2.5h5.5"}, svg);
    if (kind) svgNode("svg", {class: "mark", x: 7.5, y: 9, width: 14, height: 14, viewBox: "0 0 16 16"}, svg).innerHTML = kind[1];
    else for (const [y, width] of [[12, 13], [16, 18], [20, 15]]) svgNode("rect", {class: "line", x: 6, y, width, height: 1.6, rx: .8}, svg);
    svgNode("rect", {class: "badge", x: 3.5, y: 26, width: 23, height: 9, rx: 2.5}, svg);
    svgNode("text", {class: "badge-text", x: 15, y: 32.7, "text-anchor": "middle"}, svg).textContent = label;
    return svg;
  }
  function api(path) { return new URL("../api/" + path, location.href).toString(); }
  function served() { return location.protocol === "http:" || location.protocol === "https:"; }
  let sessionPending = false, logoutPending = false;
  function goToLogin(path = new URL("../login", location.href).pathname) {
    const target = new URL(path, location.href);
    if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//") || path.includes("\\") || target.origin !== location.origin) {
      throw new Error("返回地址无效，请使用“重新登录”。");
    }
    location.replace(target.href);
  }
  async function checkSession() {
    if (!served() || sessionPending || logoutPending) return;
    sessionPending = true;
    try {
      const response = await fetch(api("session"), {cache: "no-store", credentials: "same-origin"});
      if (response.status === 401) { goToLogin(); return; }
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error("登录状态暂时无法检查，请刷新重试。");
      if (body.data?.required && !body.data.authenticated) { goToLogin(); return; }
      const authenticated = Boolean(body.data?.required && body.data.authenticated);
      $("account-actions").hidden = !authenticated; $("logout").hidden = !authenticated;
      $("login-again").hidden = true; $("account-status").textContent = "";
    } catch (_) {
      $("account-actions").hidden = false; $("login-again").hidden = false;
      $("account-status").textContent = "登录状态暂时无法检查，请刷新重试。";
    } finally { sessionPending = false; }
  }
  async function logout() {
    if (logoutPending) return;
    logoutPending = true;
    const button = $("logout");
    button.disabled = true; button.textContent = "正在退出…"; button.setAttribute("aria-busy", "true");
    $("account-status").textContent = ""; $("login-again").hidden = true;
    try {
      const response = await fetch(api("logout"), {method: "POST", headers: {"Content-Type": "application/json"},
                                                  credentials: "same-origin", cache: "no-store", body: "{}"});
      if (response.status === 401) { goToLogin(); return; }
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || "请稍后重试。");
      goToLogin(body.data?.redirect);
    } catch (error) {
      $("account-status").textContent = `退出失败：${error.name === "TypeError" ? "网络连接失败，请重试。" : error.message}`;
      $("login-again").hidden = false;
    } finally {
      logoutPending = false; button.disabled = false; button.textContent = "退出登录"; button.removeAttribute("aria-busy");
    }
  }
  const CHANGE_NOTICE = "workbench.changeNotice";
  function deleteButton(kind, item) {
    const button = el("button", "text-button delete-action", "删除");
    button.type = "button";
    button.setAttribute("aria-label", `删除${kind === "material" ? "资料" : "题目"} ${item.title || item.id}`);
    button.addEventListener("click", (event) => { event.stopPropagation(); changeDeleted(kind, item, true, button); });
    return button;
  }
  async function changeDeleted(kind, item, deleted, button) {
    if (button.disabled) return;
    const action = deleted ? "删除" : "恢复";
    if (!served()) { showToast(`${action}需要通过工作台服务打开`, false); return; }
    const name = item.title || item.id;
    if (deleted && !window.confirm(`删除“${name}”？\n\n${kind === "material" ? "将从资料目录移除。" : "将从题库和选题中移除，并清理本机选题篮。"}原件和历史记录保留，可在“已删除”中恢复。`)) return;
    const label = button.textContent;
    button.disabled = true; button.textContent = `正在${action}…`; button.setAttribute("aria-busy", "true");
    try {
      const response = await fetch(api(`${kind}/${deleted ? "delete" : "restore"}`), {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(kind === "material" ? {path: item.path} : {id: item.id}),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      if (deleted && kind === "bank") window.Bank?.removeFromBasket(item.id);
      const message = `已${action}：${name}`;
      const warnings = body.warnings || [];
      if (warnings.length) window.alert(`${message}\n\n操作已保存，但页面更新未完成：\n${warnings.join("\n")}\n\n刷新后请核对显示结果。`);
      // ponytail: 服务端统一刷新目录与快照，整页重载避免多份前端缓存逐一同步。
      try { sessionStorage.setItem(CHANGE_NOTICE, JSON.stringify({message, trash: !deleted})); } catch (_) { /* 浏览器禁用存储不影响服务端结果 */ }
      location.reload();
    } catch (error) {
      window.alert(`${action}失败：${error.message}`);
    } finally {
      button.disabled = false; button.textContent = label; button.removeAttribute("aria-busy");
    }
  }
  async function openTrash() {
    const dialog = $("trash"), list = $("trash-list"), status = $("trash-status");
    if (!dialog.open) dialog.showModal();
    list.replaceChildren(); status.textContent = "正在载入…"; status.className = "muted-text";
    $("trash-retry").hidden = true;
    try {
      if (!served()) throw new Error("请通过工作台服务打开");
      const response = await fetch(api("trash"), {cache: "no-store"});
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      let total = 0;
      for (const [kind, title, entries] of [["material", "资料", body.data.materials], ["bank", "题目", body.data.questions]]) {
        if (!entries?.length) continue;
        total += entries.length;
        const section = el("section", "group"), rows = el("ul", "trash-items");
        section.append(el("h3", "group-header", `${title} · ${entries.length}`), rows);
        for (const item of entries) {
          const row = el("li", "trash-row"), text = el("div", "trash-item");
          text.append(el("p", "", item.title || item.id), el("small", "muted-text", item.path || item.id));
          const restore = el("button", "capsule secondary", "恢复"); restore.type = "button";
          restore.setAttribute("aria-label", `恢复${title} ${item.title || item.id}`);
          restore.addEventListener("click", () => changeDeleted(kind, item, false, restore));
          row.append(text, restore); rows.append(row);
        }
        list.append(section);
      }
      status.textContent = total ? `共 ${total} 项；恢复后会重新出现在目录或题库中。` : "没有已删除的资料或题目。";
    } catch (error) {
      status.textContent = `无法载入已删除项目：${error.message}`; status.className = "error";
      $("trash-retry").hidden = false;
    }
  }
  function fileName(item) { return item.path.split("/").pop(); }
  function pdfName(item) { return fileName(item).replace(/\.[^.]+$/, "") + ".pdf"; }
  function downloadLink(item) {
    // 带本地资源的 HTML 课件打成离线包；其他资料直接下载原件。
    if (item.assets?.length) {
      const button = el("button", "icon-button download-action"); button.type = "button";
      button.title = `下载离线包 ${item.title}`; button.setAttribute("aria-label", button.title);
      button.append(glyph("", DOWNLOAD_PATHS));
      button.addEventListener("click", () => downloadZip([item], item.title));
      return button;
    }
    const link = el("a", "icon-button download-action");
    link.href = item.href; link.setAttribute("download", fileName(item));
    link.title = `下载 ${item.title}`; link.setAttribute("aria-label", link.title);
    link.append(glyph("", DOWNLOAD_PATHS));
    return link;
  }
  function downloadZip(list, name) {
    if (!served()) { showToast("打包下载需要通过工作台服务打开", false); return false; }
    const form = el("form");
    form.method = "post"; form.action = api("zip"); form.target = "download-frame"; form.hidden = true;
    for (const [key, value] of [["paths", JSON.stringify(list.map((item) => item.path))], ["name", name]]) {
      const input = el("input"); input.type = "hidden"; input.name = key; input.value = value; form.append(input);
    }
    document.body.append(form); form.submit(); form.remove();
    showToast(list.length > 1 ? `正在打包 ${list.length} 份资料` : `正在下载 ${name}`, true);
    return true;
  }
  function sizeLabel(bytes) {
    if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
    return bytes >= 1048576 ? `${(bytes / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
  }
  function chapterName(n) { return `第${CN[n] || n}章`; }
  function cleanFolder(name) { return (name || "").replace(/^\d+[\s._-]*/, "").trim() || name; }
  function onVisible(target, callback) {
    if (!("IntersectionObserver" in window)) return;
    const watcher = new IntersectionObserver((entries) => { if (entries.some((entry) => entry.isIntersecting)) callback(); }, {rootMargin: "600px 0px"});
    watcher.observe(target);
    return watcher;
  }

  /* ---------------- 考次与考试类别 ---------------- */
  function cnNumber(text) {
    if (/^[0-9０-９]+$/.test(text)) return Number(text.replace(/[０-９]/g, (d) => String.fromCharCode(d.charCodeAt(0) - 0xFEE0)));
    const digit = (c) => "一二三四五六七八九".indexOf(c) + 1;
    if (text === "十") return 10;
    if (text.startsWith("十")) return 10 + digit(text[1]);
    return text.includes("十") ? digit(text[0]) * 10 + (text.length > 2 ? digit(text[2]) : 0) : digit(text);
  }
  // 考次统一写成“周考02”这样（两位序号），资料里的“周考 2”“周考二”与 qb 登记的考次归到一起。
  function sessionKey(name) {
    const match = SESSION.exec(name || "");
    if (!match) return name || "";
    const kind = match[1].startsWith("单元测") ? "单元测" : match[1];
    return match[2] ? `${kind}${String(cnNumber(match[2])).padStart(2, "0")}` : kind;
  }
  function examLevel(name) {
    const kind = SESSION.exec(name || "")?.[1] || "";
    return {周考: "周考", 月考: "月考", 期中: "期中考", 期末: "期末考"}[kind] || "其他考试";
  }
  function levelRank(level) { return (EXAM_LEVELS.indexOf(level) + 1) || 99; }
  function sessionOf(item) {
    const folder = item.folder.split(" / ")[0];
    if (item.shelf === "考试" && folder) return sessionKey(folder);
    const match = SESSION.exec(`${item.title} ${item.path}`);
    return match ? sessionKey(match[0]) : item.shelf;
  }
  function examItems(session) {
    return items.filter((item) => item.collections?.includes(EXAMS) && (!session || sessionOf(item) === session));
  }

  /* ---------------- 侧栏 ---------------- */
  const ICONS = {
    all: ["icon-gray", '<rect x="2.5" y="2.5" width="4.5" height="4.5" rx="1.2"/><rect x="9" y="2.5" width="4.5" height="4.5" rx="1.2"/><rect x="2.5" y="9" width="4.5" height="4.5" rx="1.2"/><rect x="9" y="9" width="4.5" height="4.5" rx="1.2"/>'],
    book: ["icon-orange", '<path d="M3 3.2c1.8-.7 3.6-.6 5 .6v9.4c-1.4-1.1-3.2-1.3-5-.6z"/><path d="M13 3.2c-1.8-.7-3.6-.6-5 .6v9.4c1.4-1.1 3.2-1.3 5-.6z"/>'],
    book2: ["icon-blue", '<path d="M3 3.2c1.8-.7 3.6-.6 5 .6v9.4c-1.4-1.1-3.2-1.3-5-.6z"/><path d="M13 3.2c-1.8-.7-3.6-.6-5 .6v9.4c1.4-1.1 3.2-1.3 5-.6z"/>'],
    shelf: ["icon-purple", '<path d="M2 5a1.5 1.5 0 0 1 1.5-1.5h2.7L7.7 5h4.8A1.5 1.5 0 0 1 14 6.5v5a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 11.5z"/>'],
    idea: ["icon-indigo", '<path d="M8 2.3a4 4 0 0 0-2.4 7.2c.5.4.8.9.8 1.5v.5h3.2V11c0-.6.3-1.1.8-1.5A4 4 0 0 0 8 2.3z"/><path d="M6.5 13.7h3"/>'],
    exams: ["icon-purple", TYPE_STYLE.试卷[1]],
  };
  const COLLECTION_ICON = {学科哲学备课稿: "idea"};
  function appIcon(kind) {
    const [tone, paths] = ICONS[kind];
    const span = el("span", `app-icon ${tone}`);
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = `<svg viewBox="0 0 16 16">${paths}</svg>`;
    return span;
  }
  // 考试类别用一个字的圆角方块（周、月、中、末），与侧栏其他图标同一尺寸。
  function letterIcon(level) {
    const span = el("span", "app-icon letter-icon icon-purple", {周考: "周", 月考: "月", 期中考: "中", 期末考: "末"}[level] || "考");
    span.setAttribute("aria-hidden", "true");
    return span;
  }
  function typeIcon(type) {
    const [tone, paths] = TYPE_STYLE[type] || ["gray", ICONS.all[1]];
    const span = el("span", `app-icon type-icon icon-${tone}`);
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = `<svg viewBox="0 0 16 16">${paths}</svg>`;
    return span;
  }
  function navItem({href, label, count, icon, level = 0, route, title, parent}) {
    const link = el("a", `nav-item level-${level}`);
    link.href = href; link.dataset.route = route; if (title) link.title = title;
    if (parent) link.dataset.parent = parent;
    const name = el("span", "nav-name");
    if (icon) name.append(icon);
    name.append(el("span", "nav-text", label));
    link.append(name);
    if (count !== undefined) link.append(el("span", "count", String(count)));
    return link;
  }
  // 可折叠的一行（教材 → 章、考试类别 → 考次）：父行是链接，右侧小箭头只管展开收起，状态记在本机。
  function navTree({key, open, row, children}) {
    const wrapper = el("div", "nav-tree");
    const line = el("div", "nav-row");
    const toggle = el("button", "disclosure");
    const list = el("div", "nav-children");
    const expanded = readExpanded();
    const shown = expanded[key] ?? open;
    const label = row.querySelector(".nav-text")?.textContent || key;
    list.id = `nav-${key.replace(/[^A-Za-z0-9_-]/g, (c) => c.charCodeAt(0).toString(36))}`;
    list.hidden = !shown; list.append(...children);
    toggle.type = "button"; toggle.setAttribute("aria-expanded", String(shown)); toggle.setAttribute("aria-controls", list.id);
    toggle.setAttribute("aria-label", `${shown ? "收起" : "展开"}${label}`);
    toggle.append(glyph("chevron", ["m6 3.5 4.5 4.5L6 12.5"]));
    toggle.addEventListener("click", () => {
      const next = list.hidden;
      list.hidden = !next; toggle.setAttribute("aria-expanded", String(next));
      toggle.setAttribute("aria-label", `${next ? "收起" : "展开"}${label}`);
      delete wrapper.dataset.filterOpen;   // 用户开合过就以用户为准，清空筛选时不再收回
      const state = readExpanded(); state[key] = next; writeExpanded(state);
    });
    line.append(row, toggle);
    wrapper.append(line, list);
    return wrapper;
  }
  function readExpanded() {
    try { return JSON.parse(localStorage.getItem("workbench.expanded") || "{}"); } catch (_) { return {}; }
  }
  function writeExpanded(value) {
    try { localStorage.setItem("workbench.expanded", JSON.stringify(value)); } catch (_) { /* 仅是界面偏好 */ }
  }
  function buildLibraryNav() {
    const container = $("nav-library");
    container.replaceChildren(navItem({href: "#/library", label: "全部资料", count: items.length, icon: appIcon("all"), route: "library"}));
    for (const collection of COLLECTION_ORDER) {
      const count = items.filter((item) => item.collections?.includes(collection)).length;
      if (count) container.append(navItem({href: `#/collection/${encodeURIComponent(collection)}`, label: collection, count,
                                           icon: appIcon(COLLECTION_ICON[collection] || "shelf"), route: `collection/${collection}`}));
    }
    books.forEach((book, index) => {
      const bookItems = items.filter((item) => item.book === book.id);
      if (!bookItems.length) return;
      const children = [];
      for (const chapter of book.chapters) {
        const count = bookItems.filter((item) => item.chapter === chapter.n && item.type !== PAPER).length;
        if (!count) continue;
        children.push(navItem({href: `#/library/${encodeURIComponent(book.id)}/${chapter.n}`, label: `${chapterName(chapter.n)} ${chapter.title}`, count, level: 1,
                               route: `library/${book.id}/${chapter.n}`, parent: `library/${book.id}`, title: `${chapterName(chapter.n)} ${chapter.title}`}));
      }
      const papers = bookItems.filter((item) => item.type === PAPER).length;
      if (papers) children.push(navItem({href: `#/library/${encodeURIComponent(book.id)}/${encodeURIComponent(PAPER)}`, label: PAPER, count: papers, level: 1,
                                         route: `library/${book.id}/${PAPER}`, parent: `library/${book.id}`, title: `${book.id} · ${PAPER}`}));
      const row = navItem({href: `#/library/${encodeURIComponent(book.id)}`, label: book.id, count: bookItems.length, icon: appIcon(index ? "book2" : "book"), route: `library/${book.id}`});
      container.append(navTree({key: book.id, open: index === 0, row, children}));
    });
    const general = items.filter((item) => !item.book).length;
    if (general) container.append(navItem({href: "#/library/综合", label: "综合资料", count: general, icon: appIcon("shelf"), route: "library/综合"}));
  }
  function markCurrent(routeKey) {
    let current = null;
    for (const link of document.querySelectorAll(".nav-item")) {
      link.classList.remove("is-parent-current");
      if (link.dataset.route === routeKey) { link.setAttribute("aria-current", "page"); current = current || link; }
      else link.removeAttribute("aria-current");
    }
    // 窄屏只剩一级胶囊：当前是章、题库分章或某次考试时，同时标出它所属的教材、题库概览或考试类别。
    const parent = current?.dataset.parent ? [...document.querySelectorAll(".nav-item")].find((link) => link.dataset.route === current.dataset.parent) : null;
    parent?.classList.add("is-parent-current");
    // 当前项在收起的分组里（如题库各章默认收起）时临时展开，不改记住的展开状态。
    const folded = current?.closest(".nav-children");
    if (folded?.hidden) {
      folded.hidden = false;
      const toggle = folded.parentElement.querySelector(":scope > .nav-row > .disclosure");
      toggle?.setAttribute("aria-expanded", "true");
      toggle?.setAttribute("aria-label", (toggle.getAttribute("aria-label") || "").replace(/^展开/, "收起"));
    }
    revealNav(current, parent);
  }
  // 当前一项不在视野里时只滚动侧栏（宽屏竖向、窄屏横向胶囊），不动页面本身。
  function revealNav(current, parent) {
    const sidebar = document.querySelector(".sidebar");
    if (!sidebar) return;
    if (getComputedStyle(sidebar).position === "sticky") {
      const target = current?.offsetParent ? current : null;
      if (!target) return;
      const box = sidebar.getBoundingClientRect(), rect = target.getBoundingClientRect();
      if (rect.top < box.top + 48 || rect.bottom > box.bottom - 16) sidebar.scrollTop += rect.top - box.top - sidebar.clientHeight / 3;
      return;
    }
    const nav = sidebar.querySelector(".nav");
    const pill = current?.offsetParent ? current : parent?.offsetParent ? parent : null;
    if (!nav || !pill) return;
    const box = nav.getBoundingClientRect(), rect = pill.getBoundingClientRect();
    if (rect.left < box.left || rect.right > box.right) nav.scrollLeft += rect.left - box.left - (nav.clientWidth - rect.width) / 2;
  }
  // 横向滚动的胶囊行：还能往哪边滚，就在那一边淡出，提示后面还有。
  function watchChips() {
    const update = (row) => {
      const more = row.scrollWidth - row.clientWidth > 2;
      const start = more && row.scrollLeft > 2, end = more && row.scrollLeft < row.scrollWidth - row.clientWidth - 2;
      row.dataset.fade = [start && "start", end && "end"].filter(Boolean).join(" ");
    };
    const rows = [...document.querySelectorAll(".chips:not(.chips-wrap)")];
    const resize = "ResizeObserver" in window ? new ResizeObserver((entries) => entries.forEach((entry) => update(entry.target))) : null;
    const mutate = new MutationObserver((records) => records.forEach((record) => update(record.target)));
    for (const row of rows) {
      row.addEventListener("scroll", () => update(row), {passive: true});
      resize?.observe(row);
      mutate.observe(row, {childList: true});
      update(row);
    }
  }

  /* ---------------- 侧栏收起（VSCode 式）：记忆 localStorage，移动端默认收起 ---------------- */
  const NAV_COLLAPSED_KEY = "workbench-nav-collapsed";
  const NAV_NARROW = window.matchMedia("(max-width: 800px)");
  function storedNavCollapsed() { try { return localStorage.getItem(NAV_COLLAPSED_KEY); } catch (_) { return null; } }
  function navCollapsed() {
    const stored = storedNavCollapsed();
    return stored === null ? NAV_NARROW.matches : stored === "1";
  }
  function applyNavCollapsed(collapsed, remember) {
    document.body.classList.toggle("nav-collapsed", collapsed);
    $("nav-collapse")?.setAttribute("aria-expanded", String(!collapsed));
    const expand = $("nav-expand");
    if (expand) expand.hidden = !collapsed;
    if (remember) { try { localStorage.setItem(NAV_COLLAPSED_KEY, collapsed ? "1" : "0"); } catch (_) { /* 仅是界面偏好 */ } }
  }
  function initNavCollapse() {
    $("nav-collapse")?.addEventListener("click", () => applyNavCollapsed(true, true));
    $("nav-expand")?.addEventListener("click", () => applyNavCollapsed(false, true));
    applyNavCollapsed(navCollapsed(), false);
    // 没存过偏好时跟随窗口宽窄；一旦用户手动切换过，以记忆为准。
    NAV_NARROW.addEventListener?.("change", () => { if (storedNavCollapsed() === null) applyNavCollapsed(NAV_NARROW.matches, false); });
  }

  /* ---------------- 侧栏搜索：按标题过滤四个导航分组（纯前端偏好，不落盘；窄屏输入框隐藏） ---------------- */
  const NAV_FILTER_GROUPS = ["nav-library", "nav-exams", "nav-bank", "nav-themes"];
  function navItemText(node) { return (node?.querySelector(".nav-text")?.textContent || "").toLowerCase(); }
  function applyNavFilter() {
    const input = $("nav-search");
    if (!input) return;
    const query = input.value.trim().toLowerCase();
    for (const id of NAV_FILTER_GROUPS) {
      const group = $(id);
      if (!group) continue;
      let visible = 0;
      for (const node of group.children) {
        if (node.classList.contains("nav-tree")) {
          const list = node.querySelector(":scope > .nav-children");
          const toggle = node.querySelector(":scope > .nav-row .disclosure");
          let anyChild = false;
          for (const child of list.children) {
            if (!child.classList?.contains("nav-item")) continue;
            const hit = !query || navItemText(child).includes(query);
            child.hidden = Boolean(query) && !hit;
            anyChild = anyChild || hit;
          }
          const rowHit = !query || navItemText(node.querySelector(":scope > .nav-row .nav-item")).includes(query);
          node.hidden = !(rowHit || anyChild);
          if (!node.hidden) visible++;
          // 筛选命中收起的分组时临时展开（记 filterOpen，清空后收回；用户手动开合后以用户为准）。
          if (query && anyChild && list.hidden) {
            list.hidden = false;
            toggle?.setAttribute("aria-expanded", "true");
            node.dataset.filterOpen = "1";
          } else if (!query && node.dataset.filterOpen) {
            list.hidden = true;
            toggle?.setAttribute("aria-expanded", "false");
            delete node.dataset.filterOpen;
          }
        } else if (node.classList.contains("nav-item")) {
          const hit = !query || navItemText(node).includes(query);
          node.hidden = Boolean(query) && !hit;
          if (hit) visible++;
        }
      }
      group.hidden = Boolean(query) && visible === 0;
      const label = group.previousElementSibling;
      if (label?.classList.contains("nav-label")) label.hidden = group.hidden;
    }
  }
  function initNavSearch() {
    const input = $("nav-search");
    if (!input) return;
    input.addEventListener("input", applyNavFilter);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { input.value = ""; applyNavFilter(); input.blur(); }
      event.stopPropagation();
    });
  }

  /* ---------------- 路由 ---------------- */
  function parseRoute() {
    const parts = location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map((part) => { try { return decodeURIComponent(part); } catch (_) { return part; } });
    const view = parts[0] || "library";
    // 考试页：#/exams 为全部考试，#/exams/<类别> 为周考、月考等；旧的 #/collection/周考/考试 仍然有效。
    const exams = (level) => ({view: "library", exams: true, level: level || "", collection: null, book: null, chapter: null, key: level ? `exams/${level}` : "exams"});
    if (view === "exams") return exams(parts[1]);
    if (view === "collection") {
      const collection = parts.slice(1).join("/") || null;
      if (collection === EXAMS) return exams("");
      return {view: "library", collection, book: null, chapter: null, key: collection ? `collection/${collection}` : "library"};
    }
    // 题库按册：#/bank/<册> 为本册概览，#/bank/<册>/<章> 为该册一章；旧的单段 #/bank/第N章 由 bank.js 重定向到必修第一册。
    if (view === "bank") return {view, book: parts[1] || null, chapter: parts[2] || null, key: ["bank", parts[1], parts[2]].filter(Boolean).join("/")};
    if (view === "basket") return {view, key: view};
    if (view === "label") return {view, scope: parts[1] || null, key: "label"};
    if (view === "exam") return {view, exam: parts.slice(1).join("/") || null, key: parts[1] ? `exam/${parts.slice(1).join("/")}` : "exams"};
    if (view === "themes") return {view, theme: parts[1] || null, key: "themes"};
    const book = parts[1] || null;
    if (book && parts[2] === PAPER) return {view: "library", book, chapter: null, papers: true, key: `library/${book}/${PAPER}`};
    const chapter = parts[2] ? Number(parts[2]) : null;
    return {view: "library", book, chapter, key: ["library", book, chapter].filter((x) => x !== null && x !== undefined).join("/")};
  }
  function showView(name) {
    for (const view of document.querySelectorAll(".view")) view.hidden = view.id !== `view-${name}`;
  }
  function setTitle(view) {
    document.title = `${document.querySelector(`#view-${view} h1`)?.textContent || "教学工作台"} · 教学工作台`;
  }
  function route() {
    const current = parseRoute();
    showView(current.view);
    markCurrent(current.key);
    applyNavFilter();
    if (current.view === "library") renderLibrary(current, true);
    else if (current.view === "bank" || current.view === "basket") window.Bank?.render(current);
    else if (current.view === "label") window.Label?.render(current);
    else if (current.view === "exam") window.Exam?.render(current);
    else if (current.view === "themes") window.Themes?.render(current);
    setTitle(current.view);
  }
  // 没有在 qb 登记的考次（只有讲评课件等资料）按资料库页面显示这一次考试的资料。
  function showSession(route, session) {
    showView("library");
    markCurrent(route.key);
    renderLibrary({view: "library", session, level: examLevel(session), collection: null, book: null, chapter: null, key: route.key}, true);
    setTitle("library");
  }

  /* ---------------- 资料库 ---------------- */
  function bookOf(id) { return books.find((book) => book.id === id); }
  function scope(current) {
    if (current.session) return examItems(current.session);
    if (current.exams) return examItems().filter((item) => !current.level || examLevel(sessionOf(item)) === current.level);
    if (current.collection) return items.filter((item) => item.collections?.includes(current.collection));
    if (current.book === "综合") return items.filter((item) => !item.book);
    if (current.papers) return items.filter((item) => item.book === current.book && item.type === PAPER);
    if (current.book) return items.filter((item) => item.book === current.book && (current.chapter === null || (item.chapter === current.chapter && item.type !== PAPER)));
    return items;
  }
  function heading(current) {
    if (current.session) return [current.level === "其他考试" ? "考试" : `考试 · ${current.level}`, current.session];
    if (current.exams) return ["考试", current.level || "全部考试"];
    if (current.collection) return ["资料库", current.collection];
    const book = bookOf(current.book);
    if (current.book === "综合") return ["资料库", "综合资料"];
    if (book && current.papers) return [book.id, PAPER];
    if (book && current.chapter) {
      const chapter = book.chapters.find((c) => c.n === current.chapter);
      return [book.id, chapter ? `${chapterName(chapter.n)} ${chapter.title}` : chapterName(current.chapter)];
    }
    if (book) return ["资料库", book.id];
    return ["资料库", "全部资料"];
  }
  function matches(item, query, format) {
    if (format && !FORMAT_FILTER[format].includes(item.format)) return false;
    if (!query) return true;
    return `${item.title} ${item.path} ${item.shelf} ${item.folder} ${item.type}`.toLocaleLowerCase().includes(query);
  }
  // 本册试卷按所考的章分组：单章的归那一章；跨章的（“[第一章~第三章]”）排在末章之后，跨满全册的记“全册”；
  // 名字里看不出章的按来源与顶层文件夹分组（学科网的日期文件夹改用最近一层）。
  function paperGroup(book, item) {
    const chapter = book.chapters.find((c) => c.n === item.chapter);
    if (chapter) return [`c${chapter.n}`, `${chapterName(chapter.n)} ${chapter.title}`, [0, chapter.n]];
    const span = item.chapters || [];
    if (span.length > 1) {
      const first = span[0], last = span.at(-1);
      const whole = first === book.chapters[0]?.n && last === book.chapters.at(-1)?.n;
      return [`r${first}-${last}`, `第${CN[first] || first}～${CN[last] || last}章 ${whole ? "全册" : "综合"}`, [0, last + .5, first]];
    }
    const parts = item.folder.split(" / ").filter(Boolean);
    const name = /^\d{4}-\d{2}-\d{2}$/.test(parts[0] || "") ? parts.slice(1).at(-1) : parts[0];
    const folder = name ? cleanFolder(name) : "";
    return [`o${item.shelf}/${folder}`, folder && folder !== item.shelf ? `${item.shelf} · ${folder}` : item.shelf, [1, item.shelf, folder]];
  }
  function groupsFor(current, list, filters = {}) {
    const book = bookOf(current.book);
    const singleBook = Boolean(current.collection) && new Set(scope(current).map((item) => item.book || "")).size === 1 && Boolean(list[0]?.book);
    const groups = new Map();
    const add = (key, label, order, item) => {
      if (!groups.has(key)) groups.set(key, {label, order, items: []});
      groups.get(key).items.push(item);
    };
    for (const item of list) {
      if (book && current.chapter) {
        const chapter = book.chapters.find((c) => c.n === current.chapter);
        const sectionIndex = chapter ? chapter.sections.findIndex(([id]) => id === item.section) : -1;
        if (sectionIndex >= 0) add(`s${item.section}`, `${item.section} ${chapter.sections[sectionIndex][1]}`, [0, sectionIndex], item);
        else {
          // 与本章同名的文件夹（如“02 第二章 …”）放的是跨节的全章资料，标题不再重复章名。
          let folder = cleanFolder(item.folder.split(" / ").pop());
          if (folder.startsWith(chapterName(current.chapter))) folder = "本章综合";
          add(`o${item.shelf}/${folder}`, folder && folder !== item.shelf ? `${item.shelf} · ${folder}` : item.shelf, [1, item.shelf, folder], item);
        }
      } else if (book && current.papers) {
        add(...paperGroup(book, item), item);
      } else if (book) {
        // 册首页与侧栏一致：各章（不含试卷）、本册试卷、其余不分章的资料。
        const chapter = item.type !== PAPER && book.chapters.find((c) => c.n === item.chapter);
        if (chapter) add(`c${chapter.n}`, `${chapterName(chapter.n)} ${chapter.title}`, [0, chapter.n], item);
        else if (item.type === PAPER) add("papers", PAPER, [1], item);
        else add(`o${item.shelf}`, `${item.shelf} · 全册`, [2, item.shelf], item);
      } else if (current.book === "综合") {
        const folder = cleanFolder(item.folder.split(" / ")[0]);
        add(`${item.shelf}/${folder}`, folder ? `${item.shelf} · ${folder}` : item.shelf, [0, item.shelf, folder], item);
      } else if (current.exams || current.session) {
        const session = sessionOf(item);
        add(`exam/${session}`, session, [levelRank(examLevel(session)), session], item);
      } else if (current.collection) {
        const book = bookOf(item.book);
        const chapter = book?.chapters.find((c) => c.n === item.chapter);
        const bookIndex = books.findIndex((b) => b.id === item.book);
        // 栏目里的资料都来自同一册时（如学科哲学备课稿），组标题只写章，目录显示“第一章 …”。
        const prefix = singleBook ? "" : `${item.book} · `;
        if (chapter) add(`${item.book}/${chapter.n}`, `${prefix}${chapterName(chapter.n)} ${chapter.title}`, [bookIndex < 0 ? 99 : bookIndex, chapter.n], item);
        else add(`${item.book || ""}/${item.shelf}`, item.book ? `${item.book} · ${item.shelf}` : item.shelf, [bookIndex < 0 ? 99 : bookIndex, item.shelf], item);
      } else {
        const bookIndex = books.findIndex((b) => b.id === item.book);
        add(`${item.book || ""}/${item.shelf}`, item.book ? `${item.book} · ${item.shelf}` : item.shelf, [bookIndex < 0 ? 99 : bookIndex, item.shelf], item);
      }
    }
    const compare = (a, b) => {
      for (let i = 0; i < Math.max(a.length, b.length); i++) {
        const x = a[i] ?? "", y = b[i] ?? "";
        const result = typeof x === "number" && typeof y === "number" ? x - y : collator.compare(String(x), String(y));
        if (result) return result;
      }
      return 0;
    };
    if (current.exams) {
      // qb 登记过的考次即使还没有讲评资料也单独成组；试卷分析不是某一类资料，按类型或格式筛选时不列。
      for (const entry of window.Exam?.entries() || []) {
        const session = sessionKey(entry.exam);
        if (current.level && examLevel(session) !== current.level) continue;
        const key = `exam/${session}`;
        if (!groups.has(key)) {
          if (filters.type || filters.format || (filters.query && !entry.exam.toLocaleLowerCase().includes(filters.query))) continue;
          groups.set(key, {label: entry.exam, order: [levelRank(examLevel(session)), session], items: []});
        }
        const group = groups.get(key);
        group.label = entry.exam;
        if (!filters.type && !filters.format) group.exam = entry;
      }
    }
    const sectionKey = (section) => (section || "").split(".").map((n) => n.padStart(3, "0")).join(".");
    // 组内先按类型排（每类成一块），同类再按细类、章（跨章的排在末章之后）、节、课时与路径。
    const itemKey = (item) => [typeRank(item.type), subtypeRank(item), item.chapter ?? (item.chapters?.length ? item.chapters.at(-1) + .5 : 99),
                               sectionKey(item.section), item.lesson ?? 0, item.path];
    return [...groups.values()].sort((a, b) => compare(a.order, b.order)).map((group) => ({...group, items: group.items.sort((a, b) => compare(itemKey(a), itemKey(b)))}));
  }
  function renderTypes(base) {
    // 同一组类型画两处：宽屏在列表左栏，窄屏在工具栏胶囊里（CSS 只显示其一）。份数随搜索与格式筛选变化。
    // 选中带细类的类型（课件、备课稿）时，它下面展开细类：左栏是缩进的子行，窄屏是第二排胶囊。
    const counts = new Map();
    for (const item of base) counts.set(item.type, (counts.get(item.type) || 0) + 1);
    const types = [...(catalog.types || [])].sort((a, b) => typeRank(a) - typeRank(b)).filter((type) => counts.has(type) || type === lib.type);
    const entries = [["", "全部", base.length], ...types.map((type) => [type, type, counts.get(type) || 0])];
    const pick = (value, subtype = "") => { lib.type = value; lib.subtype = subtype; renderLibrary(lib.route, false); };
    const ofType = base.filter((item) => item.type === lib.type);
    let subtypes = subtypeOrder(lib.type).map((kind) => [kind, ofType.filter((item) => item.subtype === kind).length]);
    // 只有一种细类有资料时展开没有意义（例如“学科哲学备课稿”栏目里全是同一细类）。
    if (subtypes.filter(([, n]) => n > 0).length < 2 && !lib.subtype) subtypes = [];
    const rail = [];
    for (const [value, label, count] of entries) {
      const open = Boolean(value) && lib.type === value && subtypes.length > 0;
      const button = el("button", "kind-item" + (open ? " is-open" : ""));
      button.type = "button"; button.setAttribute("aria-pressed", String(lib.type === value && !lib.subtype));
      if (open) button.setAttribute("aria-expanded", "true");
      const name = el("span", "nav-name");
      name.append(value ? typeIcon(value) : appIcon("all"), el("span", "nav-text", label));
      button.append(name, el("span", "count", String(count)));
      button.addEventListener("click", () => pick(value));
      rail.push(button);
      if (!open) continue;
      const group = el("div", "kind-sublist"); group.setAttribute("role", "group"); group.setAttribute("aria-label", `${value}细类`);
      for (const [kind, n] of subtypes) {
        const sub = el("button", "kind-item kind-sub");
        sub.type = "button"; sub.setAttribute("aria-pressed", String(lib.subtype === kind)); sub.disabled = n === 0 && lib.subtype !== kind;
        sub.append(el("span", "nav-text", kind), el("span", "count", String(n)));
        sub.addEventListener("click", () => pick(value, kind));
        group.append(sub);
      }
      rail.push(group);
    }
    $("library-kinds").replaceChildren(...rail);
    $("library-types").replaceChildren(...entries.map(([value, label, count]) => {
      const chip = el("button", "chip");
      chip.type = "button"; chip.setAttribute("aria-pressed", String(lib.type === value));
      if (value) chip.append(typeIcon(value));
      chip.append(el("span", "", label), el("span", "chip-count", String(count)));
      chip.addEventListener("click", () => pick(value));
      return chip;
    }));
    const subChips = $("library-subtypes");
    subChips.hidden = !subtypes.length;
    subChips.setAttribute("aria-label", `${lib.type}细类`);
    subChips.replaceChildren(...(subtypes.length ? [["", `全部${lib.type}`, ofType.length], ...subtypes.map(([kind, n]) => [kind, kind, n])] : []).map(([kind, label, n]) => {
      const chip = el("button", "chip");
      chip.type = "button"; chip.setAttribute("aria-pressed", String(lib.subtype === kind)); chip.disabled = n === 0 && lib.subtype !== kind;
      chip.append(el("span", "", label), el("span", "chip-count", String(n)));
      chip.addEventListener("click", () => pick(lib.type, kind));
      return chip;
    }));
  }
  function renderLibrary(current, fresh) {
    if (fresh && lib.route?.key !== current.key) window.scrollTo(0, 0);
    lib.route = current;
    const examScope = Boolean(current.exams || current.session);
    // 考试页要把 qb 登记的考次并进来：考试快照目录还没载入时先按资料画，载入后再画一次。
    if (current.exams && window.Exam && !window.Exam.entries()) window.Exam.load().then(() => { if (lib.route === current && !$("view-library").hidden) renderLibrary(current, false); });
    const [eyebrow, title] = heading(current);
    $("library-eyebrow").textContent = eyebrow;
    $("library-title").textContent = title;
    const inScope = scope(current);
    // 选中的类型与细类在切换章节、册与栏目时保留；新范围里根本没有这一类、或在资料库与考试之间切换时才回到“全部”。
    const area = examScope ? "exams" : "library";
    if (lib.area !== area) { lib.area = area; lib.type = ""; lib.subtype = ""; }
    if (lib.type && !inScope.some((item) => item.type === lib.type)) lib.type = "";
    if (lib.subtype && !inScope.some((item) => item.type === lib.type && item.subtype === lib.subtype)) lib.subtype = "";
    const query = $("library-search").value.trim().toLocaleLowerCase();
    const format = $("library-format").value;
    $("library-format").classList.toggle("is-set", Boolean(format));
    const base = inScope.filter((item) => matches(item, query, format));
    renderTypes(base);
    const list = base.filter((item) => (!lib.type || item.type === lib.type) && (!lib.subtype || item.subtype === lib.subtype));
    const word = inScope.filter((item) => OFFICE.includes(item.format));
    const officeLabel = [...new Set(word.map((item) => officeName(item.format)))].sort().reverse().join("/");
    const ready = word.filter((item) => item.preview_href).length;
    const filterName = [lib.type, lib.subtype].filter(Boolean).join(" · ");
    const groups = groupsFor(current, list, {query, format, type: lib.type});
    groups.forEach((group, index) => { group.index = index; });
    if (examScope) {
      const sessions = new Set(inScope.map(sessionOf));
      if (current.exams) for (const entry of window.Exam?.entries() || []) if (!current.level || examLevel(sessionKey(entry.exam)) === current.level) sessions.add(sessionKey(entry.exam));
      $("library-lead").textContent = current.session ? `${inScope.length} 份资料` : `${sessions.size} 次考试 · ${inScope.length} 份资料`;
    } else {
      $("library-lead").textContent = `${inScope.length} 份资料` + (word.length ? ` · ${officeLabel} ${word.length} 份，已可预览 ${ready} 份` : "");
    }
    $("library-count").textContent = (filterName ? `${filterName} · ` : "") + (list.length === inScope.length ? `${list.length} 份` : `${list.length} / ${inScope.length} 份`);
    updateZipButton(list, [...new Set([current.papers && eyebrow, title, lib.type, lib.subtype].filter(Boolean))].join(" "));
    const nothing = groups.length === 0;
    // 还没有任何资料的考试类别（如月考）不是“没搜到”：收起空的类型栏与计数，说明这一类会放什么。
    const idle = nothing && examScope && !inScope.length && !query && !format;
    $("library-empty").hidden = !nothing;
    $("view-library").classList.toggle("is-idle", idle);
    if (nothing) {
      $("library-empty-title").textContent = idle ? `还没有${current.level || "考试"}` : "没有找到匹配的资料";
      $("library-empty-text").textContent = idle ? `${current.level || "考试"}的讲评课件、试卷原件与试卷分析会按考次列在这里。` : "试试较短的关键词，或清除筛选条件。";
      $("library-reset").hidden = idle;
    }
    lib.list = groups.flatMap((group) => group.items);
    // 看“全部”时每组再按类型分块；选了带细类的类型、没选细类时按细类分块；只有一类时不分块。
    const byType = !lib.type && new Set(list.map((item) => item.type)).size > 1;
    const bySubtype = Boolean(lib.type) && !lib.subtype && new Set(list.map((item) => item.subtype || "")).size > 1;
    const blockKey = (item) => byType ? item.type : bySubtype ? item.subtype || "" : null;
    lib.units = groups.flatMap((group) => {
      const units = [{group}];
      let last = null;
      for (const item of group.items) {
        const key = blockKey(item);
        if (key !== null && key !== last) {
          const label = byType ? item.type : key || "未分细类", count = group.items.filter((x) => blockKey(x) === key).length;
          // 组名就是这一类、整组只有这一块时（册首页的“试卷”组）不再重复块标题。
          if (label !== group.label || count !== group.items.length) units.push({kind: item.type, label, count});
          last = key;
        }
        units.push({item});
      }
      return units;
    });
    // 行内细类标签只在看“全部”且列表里细类不止一种时显示（学科哲学备课稿栏目里每行都一样，就不再写）。
    lib.showSubtype = !lib.type && new Set(list.map(subtypeTag)).size > 1;
    lib.rendered = 0; lib.current = null; lib.section = null;
    $("library-list").replaceChildren();
    renderMoreFiles();
    renderToc(groups, current);
    measureToolbar();
    spy();
  }
  function updateZipButton(list, name) {
    const button = $("library-zip");
    const bytes = list.reduce((sum, item) => sum + (item.size || 0), 0);
    const tooMany = list.length > ZIP_LIMIT.files || bytes > ZIP_LIMIT.bytes;
    button.hidden = list.length === 0;
    button.disabled = tooMany;
    button.dataset.confirm = "";
    button.textContent = tooMany ? "资料太多，筛选后可打包下载" : `打包下载 · ${sizeLabel(bytes)}`;
    button.onclick = () => {
      if (bytes > ZIP_LIMIT.confirm && button.dataset.confirm !== "1") {
        button.dataset.confirm = "1"; button.textContent = `再点一次下载 ${sizeLabel(bytes)}`;
        setTimeout(() => { if (button.dataset.confirm === "1") { button.dataset.confirm = ""; button.textContent = `打包下载 · ${sizeLabel(bytes)}`; } }, 3000);
        return;
      }
      button.dataset.confirm = ""; button.textContent = `打包下载 · ${sizeLabel(bytes)}`;
      downloadZip(list, name || "教学资料");
    };
  }
  function renderMoreFiles() {
    const stack = $("library-list");
    let count = 0;
    while (lib.rendered < lib.units.length && count < PAGE) {
      const unit = lib.units[lib.rendered++];
      if (unit.group) {
        const section = el("section", "group");
        section.id = `library-group-${unit.group.index}`; section.dataset.group = unit.group.index;
        const header = el("h2", "group-header");
        header.tabIndex = -1;
        const [number, text] = splitLabel(unit.group.label);
        const name = el("span", "group-title");
        if (number) name.append(el("span", "group-number", number));
        name.append(el("span", "", text));
        header.append(name, el("span", "group-count", unit.group.items.length ? `${unit.group.items.length} 份` : ""));
        section.append(header);
        stack.append(section);
        lib.section = section; lib.current = null;
        if (unit.group.exam && window.Exam) {
          // 按考次分组时，qb 登记过的考次先放一行“试卷分析”，下面才是这次考试的讲评课件等资料。
          const block = el("div", "kind-block exam-block");
          const head = el("h3", "kind-header");
          head.append(typeIcon("试卷"), el("span", "", "试卷分析"));
          const row = el("ul", "grouped resource-list");
          row.append(window.Exam.analysisRow(unit.group.exam));
          block.append(head, row);
          section.append(block);
        }
      } else if (unit.kind) {
        const block = el("div", "kind-block");
        const header = el("h3", "kind-header");
        header.append(typeIcon(unit.kind), el("span", "", unit.label), el("span", "kind-count", `${unit.count} 份`));
        lib.current = el("ul", "grouped resource-list");
        block.append(header, lib.current);
        lib.section.append(block);
      } else {
        if (!lib.current) { lib.current = el("ul", "grouped resource-list"); lib.section.append(lib.current); }
        lib.current.append(fileRow(unit.item, {list: () => lib.list, subtype: lib.showSubtype}));
        count++;
      }
    }
    $("library-more").hidden = lib.rendered >= lib.units.length;
  }
  function fileRow(item, {list = () => [item], subtype = true} = {}) {
    const li = el("li", "file-row");
    li.dataset.path = item.path;
    const main = el("div", "file-main");
    const title = el("a", "resource-title", item.title);
    title.href = item.preview_href || item.href; title.target = "_blank"; title.rel = "noopener";
    title.addEventListener("click", (event) => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
      if (item.preview === "html") return;
      event.preventDefault(); openPreview(item, list());
    });
    main.append(title);
    const meta = el("div", "resource-meta");
    const tag = subtype && subtypeTag(item);
    if (tag) meta.append(el("span", "status-tag subtype-tag", tag));
    if (item.answer) meta.append(el("span", "status-tag", "含答案"));
    if (item.lesson) meta.append(el("span", "status-tag", `第${item.lesson}课时`));
    const path = el("span", "resource-path", [item.shelf, ...item.folder.split(" / ").filter(Boolean)].join(" › ")); path.title = item.path;
    meta.append(path); main.append(meta);
    const date = new Date(item.modified), valid = !Number.isNaN(date.getTime());
    const info = el("div", "file-info");
    const time = el("time", "file-date", valid ? date.toLocaleDateString("zh-CN", {year: "numeric", month: "long", day: "numeric"}) : "—");
    if (valid) time.dateTime = item.modified;
    info.append(time, el("span", "file-sub", `${item.status} · ${sizeLabel(item.size)}`));
    const actions = el("div", "file-actions");
    actions.append(copyButton(`复制路径 ${item.title}`, item.path, "已复制文件路径"), downloadLink(item), deleteButton("material", item));
    if (item.preview === "html") {
      const open = el("a", "capsule", "打开"); open.href = item.href; open.target = "_blank"; open.rel = "noopener";
      open.setAttribute("aria-label", `在新标签页打开 ${item.title}`); actions.append(open);
    } else if (item.preview) {
      const view = el("button", "capsule", "预览"); view.type = "button";
      view.setAttribute("aria-label", `预览 ${item.title}`);
      view.addEventListener("click", () => openPreview(item, list())); actions.append(view);
    } else {
      const pending = el("button", "capsule muted", "待转换"); pending.type = "button";
      pending.setAttribute("aria-label", `${item.title} 尚未转换为 PDF`);
      pending.addEventListener("click", () => openPreview(item, list())); actions.append(pending);
    }
    li.append(fileIcon(item.format, item.type), main, info, actions);
    return li;
  }

  /* ---------------- 本页目录：章内各节、册内各章等分组；宽屏在左栏“类型”之下，窄屏为“跳到”下拉 ---------------- */
  function tocHeading(current) {
    if (current.exams) return ["试卷目录", "跳到考次"];
    if (current.collection && new Set(scope(current).map((item) => item.book || "")).size === 1 && scope(current)[0]?.book) return ["本册目录", "跳到章"];
    if (bookOf(current.book) && current.chapter) return ["本章目录", "跳到节"];
    if (bookOf(current.book)) return ["本册目录", "跳到章"];
    return ["分组", "跳到分组"];
  }
  function splitLabel(label) {
    const match = /^(\d+(?:\.\d+)+|第\S+?章)\s+(.+)$/.exec(label);
    return match ? [match[1], match[2]] : ["", label];
  }
  function renderToc(groups, current) {
    const show = groups.length > 1;
    $("view-library").classList.toggle("has-toc", show);
    const list = $("library-toc-list"), jump = $("library-jump");
    list.replaceChildren(); jump.replaceChildren();
    lib.tocIndex = -1; lib.jumpY = -1;
    if (!show) return;
    const [label, jumpLabel] = tocHeading(current);
    $("library-toc-label").textContent = label;
    $("library-jump-label").textContent = jumpLabel;
    for (const group of groups) {
      const [number, text] = splitLabel(group.label);
      const button = el("button", "toc-item");
      button.type = "button"; button.dataset.group = group.index; button.title = group.label;
      button.setAttribute("aria-label", group.items.length ? `${group.label}，${group.items.length} 份` : `${group.label}，试卷分析`);
      if (number) button.append(el("span", "toc-number", number));
      button.append(el("span", "toc-text", text), el("span", "toc-count", group.items.length ? String(group.items.length) : ""));
      button.addEventListener("click", () => jumpToGroup(group.index));
      const row = el("li"); row.append(button); list.append(row);
      const option = el("option", "", group.items.length ? `${group.label}（${group.items.length} 份）` : group.label);
      option.value = String(group.index); jump.append(option);
    }
  }
  function groupSection(index) { return document.getElementById(`library-group-${index}`); }
  function jumpToGroup(index) {
    // 列表分批渲染：目标分组还没画出来时先补渲染到它。
    let target = groupSection(index);
    while (!target && lib.rendered < lib.units.length) { renderMoreFiles(); target = groupSection(index); }
    if (!target) return;
    target.scrollIntoView({block: "start"});
    target.querySelector(".group-header").focus({preventScroll: true});
    lib.jumpY = window.scrollY;
    markToc(index);
  }
  function markToc(index) {
    if (index === lib.tocIndex) return;
    lib.tocIndex = index;
    const rail = $("library-toc");
    for (const button of $("library-toc-list").querySelectorAll(".toc-item")) {
      if (Number(button.dataset.group) !== index) { button.removeAttribute("aria-current"); continue; }
      button.setAttribute("aria-current", "true");
      const top = button.offsetTop, bottom = top + button.offsetHeight;
      if (top < rail.scrollTop || bottom > rail.scrollTop + rail.clientHeight) rail.scrollTop = Math.max(0, top - rail.clientHeight / 3);
    }
    if (index >= 0) $("library-jump").value = String(index);
  }
  function toolbarHeight() {
    const toolbar = $("view-library").querySelector(".toolbar");
    return getComputedStyle(toolbar).position === "sticky" ? toolbar.offsetHeight : 0;
  }
  function measureToolbar() { $("view-library").style.setProperty("--toolbar-height", `${toolbarHeight()}px`); }
  function spy() {
    // 当前分组 = 标题已滚到吸顶工具栏下沿的最后一组；刚点目录跳转、位置未动时保持所点的那一组。
    lib.spyFrame = 0;
    const view = $("view-library");
    if (view.hidden || !view.classList.contains("has-toc")) return;
    if (lib.jumpY >= 0 && Math.abs(window.scrollY - lib.jumpY) < 2) return;
    lib.jumpY = -1;
    const sections = $("library-list").children;
    if (!sections.length) return;
    const line = toolbarHeight() + 24;
    let index = Number(sections[0].dataset.group);
    for (const section of sections) {
      if (section.getBoundingClientRect().top > line) break;
      index = Number(section.dataset.group);
    }
    const atBottom = window.scrollY > 0 && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
    if (atBottom && lib.rendered >= lib.units.length) index = Number(sections[sections.length - 1].dataset.group);
    markToc(index);
  }
  // 上传后整页重载：滚到新传的资料并短暂标出。当前页不列它们时（例如传到了别的章），先转到最后一份所在的册、章或本册试卷。
  function revealItems(paths) {
    const found = [].concat(paths).map((path) => byPath.get(path)).filter(Boolean);
    if (!found.length) return;
    if ($("view-library").hidden || !found.some((item) => lib.list.includes(item))) {
      const item = found.at(-1);
      const place = item.book ? [item.book, item.type === PAPER ? PAPER : item.chapter] : ["综合"];
      history.replaceState(null, "", "#/" + ["library", ...place.filter((part) => part !== null && part !== undefined)].map(encodeURIComponent).join("/"));
      route();
    }
    const last = Math.max(...found.map((item) => lib.units.findIndex((unit) => unit.item === item)));
    if (last < 0) return;
    while (lib.rendered <= last) renderMoreFiles();
    const rows = [...$("library-list").querySelectorAll(".file-row")].filter((row) => found.some((item) => item.path === row.dataset.path));
    rows[0]?.scrollIntoView({block: "center"});
    for (const row of rows) row.classList.add("is-new");
    setTimeout(() => { for (const row of rows) row.classList.remove("is-new"); }, 2400);
  }

  /* ---------------- 快速预览（PDF、Word/PPT 转 PDF、Markdown） ---------------- */
  function previewable(item) { return item.preview !== "html"; }
  function openPreview(item, list) {
    preview.list = (list || [item]).filter(previewable);
    preview.index = Math.max(0, preview.list.indexOf(item));
    if (preview.list[preview.index] !== item) { preview.list = [item]; preview.index = 0; }
    showPreview();
    const dialog = $("quicklook");
    if (!dialog.open) dialog.showModal();
  }
  async function showPreview() {
    const item = preview.list[preview.index];
    $("ql-icon").replaceChildren(fileIcon(item.format, item.type));
    $("ql-title").textContent = item.title;
    $("ql-path").textContent = `${item.type} · ${item.path}`;
    $("ql-delete").setAttribute("aria-label", `删除资料 ${item.title}`);
    $("ql-delete").onclick = () => changeDeleted("material", item, true, $("ql-delete"));
    $("ql-prev").disabled = preview.index <= 0;
    $("ql-next").disabled = preview.index >= preview.list.length - 1;
    const open = $("ql-open");
    open.href = item.preview_href || item.href;
    open.hidden = !item.preview_href && item.format !== "md";
    const download = $("ql-download");
    download.href = item.href; download.setAttribute("download", fileName(item));
    const pdf = $("ql-pdf");
    pdf.hidden = !(item.preview_href && OFFICE.includes(item.format));
    if (!pdf.hidden) { pdf.href = item.preview_href; pdf.setAttribute("download", pdfName(item)); }
    const body = $("ql-body");
    body.replaceChildren();
    body.scrollTop = 0;
    if (item.preview === "pdf") {
      const frame = el("iframe", "ql-frame");
      frame.title = item.title; frame.src = item.preview_href;
      body.append(frame);
    } else if (item.preview === "md") {
      const article = el("article", "prose");
      article.textContent = "正在载入…";
      body.append(article);
      try {
        const response = await fetch(item.href);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const text = await response.text();
        if (preview.list[preview.index] !== item) return;
        article.innerHTML = R.markdownToHtml(text, new URL(item.href, location.href).href);
      } catch (error) {
        article.replaceChildren(el("p", "error", `无法载入：${error.message}。请确认工作台由 python3 workspace.py serve 打开。`));
      }
    } else {
      const note = el("div", "ql-pending");
      note.append(fileIcon(item.format), el("h3", "", `这份 ${officeName(item.format)} 还没有转成 PDF`), el("p", "", "可以先下载原件；转换后即可在这里预览。"));
      body.append(note);
      if (served()) watchPreview(item, note);
    }
  }
  async function watchPreview(item, note) {
    const label = note.querySelector("h3");
    const active = () => note.isConnected && preview.list[preview.index] === item;
    for (let i = 0; i < 60 && active(); i++) {
      try {
        const response = await fetch(api("material/preview?id=" + encodeURIComponent(item.id)), {cache:"no-store"});
        if (!active()) return;
        if (response.status === 401) { loginExpired(); return; }
        if (!response.ok) throw new Error();
        const {data} = await response.json();
        if (!active()) return;
        if (data.state === "ready" && data.href) {
          item.preview = "pdf"; item.preview_href = data.href;
          if (lib.route) renderLibrary(lib.route, false);
          showPreview();
          return;
        }
        if (data.state === "disabled") { label.textContent = "服务器未启用 Office 预览"; return; }
        if (data.state === "failed") {
          label.textContent = "这份文件转换失败";
          note.querySelector("p").textContent = "请检查文件是否加密或损坏，再重新上传。也可以下载原件。";
          return;
        }
        label.textContent = "正在等待 PDF 预览，完成后自动打开";
      } catch {
        label.textContent = "暂时无法查询预览状态，请稍后重新打开";
        return;
      }
      await new Promise(resolve => setTimeout(resolve, i < 5 ? 1500 : 5000));
    }
    if (active()) label.textContent = "预览尚未完成，请稍后重新打开";
  }
  function step(delta) {
    const next = preview.index + delta;
    if (next < 0 || next >= preview.list.length) return;
    preview.index = next; showPreview();
  }

  /* ---------------- 初始化 ---------------- */
  function init() {
    window.Workbench = {el, svgNode, glyph, copyButton, copyText, showToast, loginExpired, fileIcon, onVisible, chapterName, openPreview, api, served, sizeLabel, deleteButton,
                        navItem, navTree, appIcon, letterIcon, typeIcon, typeRank, fileRow, markCurrent, currentRoute: parseRoute, showSession, subtypeTag,
                        downloadPaths: DOWNLOAD_PATHS, catalogItem: (path) => byPath.get(path), books,
                        examItems, sessionOf, sessionKey, examLevel, levelRank, examLevels: EXAM_LEVELS, collection: EXAMS};
    if (!catalog || !Array.isArray(catalog.items)) {
      $("catalog-error").hidden = false;
      $("catalog-error").textContent = "资料目录尚未生成。请在工作区运行 python3 workspace.py index，然后刷新页面。";
    }
    buildLibraryNav();
    window.Bank?.init();
    window.Exam?.init();
    initNavCollapse();
    initNavSearch();
    $("logout").addEventListener("click", logout);
    checkSession();
    window.addEventListener("focus", checkSession);
    window.addEventListener("pageshow", (event) => { if (event.persisted) checkSession(); });
    $("open-trash").addEventListener("click", openTrash);
    $("trash-close").addEventListener("click", () => $("trash").close());
    $("trash-retry").addEventListener("click", openTrash);
    watchChips();
    $("library-form").addEventListener("submit", (event) => event.preventDefault());
    $("library-search").addEventListener("input", () => renderLibrary(lib.route, false));
    $("library-format").addEventListener("change", () => renderLibrary(lib.route, false));
    $("library-reset").addEventListener("click", () => { $("library-search").value = ""; $("library-format").value = ""; lib.type = ""; lib.subtype = ""; renderLibrary(lib.route, false); $("library-search").focus(); });
    $("library-jump").addEventListener("change", (event) => jumpToGroup(Number(event.target.value)));
    window.addEventListener("scroll", () => { if (!lib.spyFrame) lib.spyFrame = requestAnimationFrame(spy); }, {passive: true});
    window.addEventListener("resize", () => { measureToolbar(); spy(); });
    onVisible($("library-more"), () => { if (!$("view-library").hidden) renderMoreFiles(); });
    $("ql-prev").addEventListener("click", () => step(-1));
    $("ql-next").addEventListener("click", () => step(1));
    $("ql-close").addEventListener("click", () => $("quicklook").close());
    $("ql-copy").addEventListener("click", () => { const item = preview.list[preview.index]; copyText(item.path, $("ql-copy"), "已复制文件路径"); });
    $("quicklook").addEventListener("keydown", (event) => {
      if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
      if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
    });
    $("quicklook").addEventListener("click", (event) => { if (event.target === $("quicklook")) $("quicklook").close(); });
    $("quicklook").addEventListener("close", () => $("ql-body").replaceChildren());
    const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
    for (const kbd of document.querySelectorAll(".search-kbd")) kbd.textContent = isMac ? "⌘K" : "Ctrl K";
    document.addEventListener("keydown", (event) => {
      if ((isMac ? event.metaKey : event.ctrlKey) && event.key.toLowerCase() === "k") {
        if ($("trash").open || $("label-editor").open || $("upload")?.open || $("analysis")?.open) return;
        const view = document.querySelector(".view:not([hidden])");
        const input = view?.querySelector("input[type=search]") || $("library-search");
        if ($("quicklook").open) $("quicklook").close();
        if ($("view-library").hidden && !view?.querySelector("input[type=search]")) location.hash = "#/library";
        event.preventDefault(); input.focus(); input.select();
      }
    });
    if ("IntersectionObserver" in window) {
      observer = new IntersectionObserver((entries) => {
        for (const entry of entries) entry.target.nextElementSibling?.classList.toggle("is-stuck", !entry.isIntersecting);
      });
      for (const sentinel of document.querySelectorAll(".sentinel")) observer.observe(sentinel);
    }
    window.addEventListener("hashchange", route);
    route();
    try {
      const notice = JSON.parse(sessionStorage.getItem(CHANGE_NOTICE) || "null");
      sessionStorage.removeItem(CHANGE_NOTICE);
      if (notice) { if (notice.trash) openTrash(); else showToast(notice.message); }
      if (notice?.reveal) revealItems(notice.reveal);
    } catch (_) { /* 仅本次操作反馈 */ }
    // 上传后的重载关掉了浏览器的滚动恢复（改为滚到新资料）；载入完成后改回，删除、恢复后的重载仍停在原处。
    if (history.scrollRestoration === "manual") window.addEventListener("load", () => setTimeout(() => { history.scrollRestoration = "auto"; }), {once: true});
  }
  document.addEventListener("DOMContentLoaded", init);
})();
