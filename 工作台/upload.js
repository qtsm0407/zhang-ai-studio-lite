"use strict";
/* 资料库上传：工具栏“上传”打开对话框。把文件拖进来或点选（可多个），选好教材、章、类型后逐个上传：请求正文就是文件本身
   （大于 8 MB 的切成 8 MB 一片按顺序发），用 XMLHttpRequest 显示进度（fetch 没有上传进度）。格式和大小先在浏览器里查，
   不合规的不发请求；同名已在时逐个问替换，确认后带 replace=1 重传（目录里已有的先问再传，免得大文件传两遍）。关闭对话框时
   只要有传成的，就像删除、恢复那样整页重载刷新资料目录，重载后滚到新资料。接口：GET / POST api/material/upload（workspace.py）。 */
(function () {
  const $ = (id) => document.getElementById(id);
  const W = () => window.Workbench;
  const NOTICE = "workbench.changeNotice";
  const ROOT = "上传";
  const COURSEWARE = ["html", "htm", "ppt", "pptx"];
  const FORMAT_NAMES = [["PDF", ["pdf"]], ["Word", ["doc", "docx"]], ["PPT", ["ppt", "pptx"]], ["HTML", ["html", "htm"]], ["Markdown", ["md"]]];
  const BAD_CHARS = /[\x00-\x1f\x7f/\\:*?"<>|]/g;
  const CHUNK = 8 << 20;  // 大于 8 MB 的文件分片发：服务器反代只收 16 MB 的请求体，Cloudflare 每个请求最多 100 MB
  const RETRIES = 3;
  const up = {options: null, problem: "", login: false, files: [], busy: false, stopping: false, leaving: false, xhr: null,
              typeTouched: false, baseType: "", step: 0, total: 0};
  let asks = 0;

  /* ---------------- 选项：教材、章、类型 ---------------- */
  async function loadOptions() {
    const response = await fetch(W().api("material/upload"), {cache: "no-store", credentials: "same-origin"});
    const body = await response.json().catch(() => null);
    if (response.status === 401) throw Object.assign(new Error("请先登录"), {login: true});
    if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
    up.options = body.data;
  }
  // 默认值：停在某册、某章（或本册试卷）的目录下就用它，其余为第一册、全册；类型默认讲义（本册试卷页为试卷）。
  function fill() {
    const w = W(), options = up.options, route = w.currentRoute(), books = options.books || [];
    const shown = route.view === "library" ? books.find((book) => book.id === route.book) : null;
    const types = [...options.types].sort((a, b) => w.typeRank(a) - w.typeRank(b));
    const book = shown ? shown.id : route.view === "library" && route.book === "综合" ? options.bookless : books[0]?.id || options.bookless;
    const chapter = shown?.chapters.some((item) => item.n === route.chapter) ? String(route.chapter) : "";
    up.baseType = [shown && route.papers ? "试卷" : "讲义"].find((type) => types.includes(type)) || types[0] || "";
    $("upload-book").replaceChildren(...books.map((item) => new Option(item.id, item.id)), new Option(options.bookless, options.bookless));
    $("upload-book").value = book;
    fillChapters(chapter);
    $("upload-type").replaceChildren(...types.map((type) => new Option(type, type)));
    $("upload-type").value = up.baseType;
    $("upload-input").accept = options.formats.map((format) => `.${format}`).join(",");
    const known = new Set(FORMAT_NAMES.flatMap(([, list]) => list));
    const names = [...FORMAT_NAMES.filter(([, list]) => list.some((format) => options.formats.includes(format))).map(([name]) => name),
                   ...options.formats.filter((format) => !known.has(format)).map((format) => format.toUpperCase())];
    $("upload-hint").textContent = `${names.join("、")}，单个不超过 ${megabytes(options.max_bytes)}`;
  }
  function fillChapters(value) {
    const options = up.options, book = options.books.find((item) => item.id === $("upload-book").value), select = $("upload-chapter");
    select.replaceChildren(new Option(options.whole_book, ""),
                           ...(book?.chapters || []).map((item) => new Option(`${W().chapterName(item.n)} ${item.title}`.trim(), String(item.n))));
    select.value = book?.chapters.some((item) => String(item.n) === value) ? value : "";
    lock();
  }
  // 类型没手动改过时跟着文件走：待传的全是 HTML 或 PPT 就是课件，否则回到默认类型。
  function autoType() {
    if (up.typeTouched || !up.options) return;
    const ready = up.files.filter((entry) => entry.status === "ready");
    const courseware = ready.length > 0 && ready.every((entry) => COURSEWARE.includes(entry.ext)) && up.options.types.includes("课件");
    $("upload-type").value = courseware ? "课件" : up.baseType;
  }
  function lock() {
    const off = up.busy || !up.options || up.login;
    $("upload-book").disabled = $("upload-type").disabled = off;
    $("upload-chapter").disabled = off || $("upload-book").value === up.options?.bookless;
  }

  /* ---------------- 文件列表 ---------------- */
  function megabytes(bytes) { return `${Math.round(bytes / 1048576)} MB`; }
  function extension(name) { return (/\.([^./\\]+)$/.exec(name)?.[1] || "").toLowerCase(); }
  function problem(file, ext) {
    const {formats, max_bytes: max} = up.options;
    if (!formats.includes(ext)) return ext ? `不支持 .${ext} 文件` : "文件名没有扩展名";
    if (file.name.startsWith("~$")) return "这是 Office 的临时文件";
    if (file.name.toLowerCase().endsWith(".src.html")) return "课件源文件（.src.html）不收";
    if (!file.size) return "文件是空的";
    if (file.size > max) return `超过 ${megabytes(max)} 上限`;
    return "";
  }
  function canAdd() { return Boolean(up.options) && !up.login; }
  function addFiles(files) {
    if (!canAdd()) return;
    let last = null;
    for (const file of files) {
      const same = (entry) => entry.status === "ready" && entry.file.name === file.name && entry.file.size === file.size && entry.file.lastModified === file.lastModified;
      if (up.files.some(same)) continue;
      const ext = extension(file.name), message = problem(file, ext);
      const entry = {file, ext, status: message ? "rejected" : "ready", message};
      up.files.push(entry);
      last = row(entry);
      $("upload-list").append(last);
    }
    autoType(); update();
    last?.scrollIntoView({block: "nearest"});
  }
  function row(entry) {
    const w = W(), li = w.el("li", "upload-row"), main = w.el("div", "upload-main");
    const name = w.el("p", "upload-name", entry.file.name); name.title = entry.file.name;
    const meta = w.el("p", "upload-meta"), state = w.el("span", "upload-state");
    meta.append(w.el("span", "", entry.file.size ? w.sizeLabel(entry.file.size) : "0 KB"), state);
    const bar = w.el("progress", "upload-progress"); bar.max = 1; bar.value = 0;
    bar.setAttribute("aria-label", `${entry.file.name} 上传进度`);
    const actions = w.el("div", "upload-actions");
    main.append(name, meta, bar);
    li.append(w.fileIcon(entry.ext || "?"), main, actions);
    entry.ui = {li, main, state, bar, actions};
    paint(entry);
    return li;
  }
  function paint(entry) {
    const w = W(), {li, state, bar, actions} = entry.ui;
    li.dataset.state = entry.status;
    state.className = "upload-state"; state.replaceChildren();
    bar.hidden = entry.status !== "uploading";
    actions.replaceChildren();
    if (entry.status === "rejected" || entry.status === "failed") {
      state.classList.add("is-error"); state.textContent = entry.message;
    } else if (entry.status === "skipped") {
      state.textContent = "已跳过";
    } else if (entry.status === "done") {
      const ok = w.el("span", "upload-ok");
      ok.append(w.glyph("upload-check", ["m3.5 8.5 3 3 6-7"]), entry.result.replaced ? "已替换" : "已上传");
      state.append(ok);
      // Word、PPT 的预览在服务端后台转，这时还没有预览可开。
      if (entry.result.preview === "pending") state.append(w.el("span", "", "预览生成中"));
      else actions.append(openLink(entry));
    }
    if (["ready", "rejected", "failed", "skipped"].includes(entry.status)) actions.append(removeButton(entry));
  }
  function progress(entry, ratio) {
    entry.ui.bar.value = ratio;
    entry.ui.state.textContent = ratio >= 1 ? "正在保存…" : `${Math.floor(ratio * 100)}%`;
  }
  function settle(entry, status, message = "") {
    entry.status = status; entry.message = message;
    paint(entry); update();
  }
  function openLink(entry) {
    const link = W().el("a", "capsule compact", "打开");
    link.href = new URL("../" + entry.result.path.split("/").map(encodeURIComponent).join("/"), location.href).href;
    link.target = "_blank"; link.rel = "noopener";
    link.setAttribute("aria-label", `打开 ${entry.result.title || entry.file.name}`);
    return link;
  }
  function removeButton(entry) {
    const w = W(), button = w.el("button", "icon-button upload-remove");
    button.type = "button"; button.title = "移除"; button.setAttribute("aria-label", `移除 ${entry.file.name}`);
    button.append(w.glyph("", ["m4.5 4.5 7 7", "m11.5 4.5-7 7"]));
    button.addEventListener("click", () => remove(entry));
    return button;
  }
  function remove(entry) {
    const rows = [...$("upload-list").children], index = rows.indexOf(entry.ui.li);
    up.files = up.files.filter((item) => item !== entry);
    entry.ui.li.remove();
    const next = rows[index + 1] || rows[index - 1];
    (next?.querySelector("button, a") || $("upload-drop")).focus();
    autoType(); update();
  }

  /* ---------------- 按钮与状态行 ---------------- */
  function update() {
    const count = (status) => up.files.filter((entry) => entry.status === status).length;
    const ready = count("ready"), done = count("done"), failed = count("failed");
    const start = $("upload-start"), cancel = $("upload-cancel");
    $("upload-list").hidden = !up.files.length;
    $("upload-drop").disabled = !canAdd();
    lock();
    let action = "upload";
    if (up.busy) { start.textContent = "正在上传…"; start.disabled = true; cancel.textContent = "停止"; }
    else if (ready) { start.textContent = ready > 1 ? `上传 ${ready} 个文件` : "上传"; start.disabled = !canAdd(); cancel.textContent = done ? "完成" : "取消"; }
    else if (done) { start.textContent = "完成"; start.disabled = false; action = "close"; }
    else { start.textContent = "上传"; start.disabled = true; cancel.textContent = "取消"; }
    start.dataset.action = action;
    cancel.hidden = action === "close";
    const note = $("upload-summary"), w = W();
    note.classList.toggle("is-error", Boolean(up.login || up.problem));
    if (up.login) {
      const link = w.el("a", "text-button", "重新登录"); link.href = new URL("../login", location.href).href;
      note.replaceChildren("请先登录。", link);
    } else if (up.problem) {
      const retry = w.el("button", "text-button", "重试"); retry.type = "button";
      retry.addEventListener("click", () => load(true));
      note.replaceChildren(`上传选项没载入：${up.problem}`, retry);
    } else if (!up.options) {
      note.textContent = "正在载入…";
    } else if (up.busy) {
      note.textContent = up.total > 1 ? `正在上传第 ${up.step} 个，共 ${up.total} 个` : "";
    } else {
      note.textContent = [done && `已上传 ${done} 个`, failed && `${failed} 个失败`].filter(Boolean).join("，");
    }
  }

  /* ---------------- 上传 ---------------- */
  // 服务端存放的路径（与 workspace.py upload_name 同样清理文件名），用来在发送前查出目录里的同名资料。
  function expectedPath(entry, target) {
    let name = entry.file.name.normalize("NFC").replace(/\\/g, "/").split("/").pop();
    name = name.replace(BAD_CHARS, "_").replace(/\s+/g, " ").replace(/^[ .]+|[ .]+$/g, "");
    const dot = name.lastIndexOf(".");
    if (dot <= 0) return "";
    const stem = [...name.slice(0, dot)].slice(0, 120).join("").replace(/[ .]+$/, "");
    const folder = target.chapter ? `第${target.chapter}章` : up.options.whole_book;
    return [ROOT, target.book, folder, target.type, `${stem}.${name.slice(dot + 1).toLowerCase()}`].join("/");
  }
  function known(path) {
    return Boolean(path) && (Boolean(W().catalogItem(path)) || up.files.some((entry) => entry.status === "done" && entry.result.path === path));
  }
  function ask(entry, path) {
    if (up.stopping || !$("upload").open) return Promise.resolve("stop");
    const w = W(), id = `upload-ask-${++asks}`;
    settle(entry, "asking");
    const box = w.el("div", "upload-ask");
    const text = w.el("p", "", `已有同名资料「${path.split("/").pop()}」，替换吗？`); text.id = id;
    const yes = w.el("button", "capsule compact", "替换"), no = w.el("button", "capsule compact secondary", "跳过");
    for (const button of [yes, no]) { button.type = "button"; button.setAttribute("aria-describedby", id); }
    const buttons = w.el("div", "upload-ask-actions");
    buttons.append(yes, no); box.append(text, buttons); entry.ui.main.append(box);
    yes.focus();
    return new Promise((resolve) => {
      entry.answer = (answer) => {
        entry.answer = null;
        const focused = box.contains(document.activeElement);
        box.remove();
        if (focused && $("upload").open) $("upload-cancel").focus();
        resolve(answer);
      };
      yes.addEventListener("click", () => entry.answer?.(true));
      no.addEventListener("click", () => entry.answer?.(false));
    });
  }
  // 发一个请求，正文是整个文件或其中一片；sent(已发字节, 这一片发完了没有) 报告进度。
  function post(query, body, sent) {
    return new Promise((resolve) => {
      const xhr = new XMLHttpRequest();
      up.xhr = xhr;
      xhr.open("POST", W().api(`material/upload?${new URLSearchParams(query)}`));
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = (event) => { if (event.lengthComputable) sent(event.loaded, false); };
      xhr.upload.onload = () => sent(body.size, true);
      xhr.onload = () => {
        up.xhr = null;
        let reply = null;
        try { reply = JSON.parse(xhr.responseText); } catch (_) { /* 不是 JSON（如反代的错误页） */ }
        resolve({status: xhr.status, body: reply});
      };
      xhr.onerror = () => { up.xhr = null; resolve({offline: true}); };
      xhr.onabort = () => { up.xhr = null; resolve({aborted: true}); };
      xhr.send(body);
    });
  }
  function pause(ms) { return new Promise((resolve) => { setTimeout(resolve, ms); }); }
  // 不超过 8 MB 的一个请求发完；更大的切成 8 MB 一片按顺序发：第一片带 total（同名、类型等错误都在这一步回），
  // 之后每片带 upload 编号与 offset。某片断网就用同一 offset 重发；回 409 且服务端收到的字节数不同，就从那里接着发。
  // 返回最后一次响应：成功时 data 带 path（和整份上传一样），否则照原样交给调用方处理。
  async function transfer(entry, target, replace) {
    const file = entry.file, size = file.size;
    const fields = {name: file.name, book: target.book, chapter: target.chapter, type: target.type, ...(replace ? {replace: "1"} : {})};
    let upload = "", offset = 0, retries = 0;
    entry.sent = false;
    settle(entry, "uploading"); progress(entry, 0);
    for (;;) {
      if (up.stopping) return {aborted: true};  // 两片之间点了“停止”
      const piece = size > CHUNK ? file.slice(offset, offset + CHUNK) : file;
      const query = upload ? {upload, offset: String(offset)} : size > CHUNK ? {...fields, total: String(size)} : fields;
      const reply = await post(query, piece, (loaded, whole) => {
        if (whole && offset + piece.size >= size) entry.sent = true;
        progress(entry, (offset + loaded) / size);
      });
      // 最后一片（或整个文件）已经发完才停下的，服务端可能已经存好：关对话框时照样重载一次。
      if (reply.aborted) { if (entry.sent) entry.unsure = true; return reply; }
      if (reply.offline && upload && retries < RETRIES && !up.stopping) {
        retries += 1; await pause(1000 * retries);
        if (up.stopping) return {aborted: true};
        continue;
      }
      const data = reply.body?.data;
      if (upload && reply.status === 409 && Number.isInteger(data?.received) && data.received !== offset) { offset = data.received; continue; }
      if (reply.status !== 200 || !reply.body?.ok || data?.path || !data?.upload) return reply;
      if (!(data.received > offset)) return {status: 500, body: {ok: false, errors: ["服务端没有收下这一片，请重传"]}};
      upload = data.upload; offset = data.received; retries = 0;
    }
  }
  async function send(entry, target) {
    let replace = false;
    const path = expectedPath(entry, target);
    if (known(path)) {
      const answer = await ask(entry, path);
      if (answer !== true) return settle(entry, answer === "stop" ? "ready" : "skipped");
      replace = true;
    }
    for (;;) {
      const reply = await transfer(entry, target, replace);
      if (reply.aborted) return settle(entry, "ready");
      if (reply.offline) return settle(entry, "failed", "网络连接失败");
      const {status, body} = reply;
      if (status === 200 && body?.ok && body.data?.path) { entry.result = body.data; return settle(entry, "done"); }
      if (status === 409 && body?.data?.exists && !replace) {
        const answer = await ask(entry, body.data.path || path || entry.file.name);
        if (answer !== true) return settle(entry, answer === "stop" ? "ready" : "skipped");
        replace = true;
        continue;
      }
      if (status === 401) { up.login = true; W().loginExpired(); }
      return settle(entry, "failed", body?.errors?.[0] || (status === 401 ? "请先登录" : `没传成（HTTP ${status}）`));
    }
  }
  async function start() {
    if (up.busy || !canAdd()) return;
    const batch = up.files.filter((entry) => entry.status === "ready");
    if (!batch.length) return;
    const book = $("upload-book").value;
    const target = {book, chapter: book === up.options.bookless ? "" : $("upload-chapter").value, type: $("upload-type").value};
    up.busy = true; up.stopping = false; up.total = batch.length; up.step = 0;
    for (const entry of batch) {
      if (up.stopping || up.login || !$("upload").open) break;
      if (!up.files.includes(entry) || entry.status !== "ready") continue;
      up.step += 1; update();
      await send(entry, target);
    }
    up.busy = false; up.stopping = false;
    update();
    if ($("upload").open) ($("upload-start").disabled ? $("upload-drop") : $("upload-start")).focus();
  }
  function stop() {
    up.stopping = true;
    up.xhr?.abort();
    for (const entry of up.files) entry.answer?.("stop");
  }
  // 关对话框：停下没传完的；有传成的就整页重载刷新资料目录（同删除、恢复），重载后滚到新资料。
  function closed() {
    stop();
    const done = up.files.filter((entry) => entry.status === "done");
    if (!done.length && !up.files.some((entry) => entry.unsure)) return;
    const last = done.at(-1);
    if (last) {
      const message = done.length > 1 ? `已上传 ${done.length} 份资料` : `${last.result.replaced ? "已替换" : "已上传"}：${last.result.title || last.file.name}`;
      try { sessionStorage.setItem(NOTICE, JSON.stringify({message, reveal: done.map((entry) => entry.result.path)})); } catch (_) { /* 只少了重载后的提示 */ }
      try { history.scrollRestoration = "manual"; } catch (_) { /* 只影响重载后的滚动位置 */ }
    }
    up.leaving = true;
    location.reload();
  }

  /* ---------------- 打开对话框 ---------------- */
  async function load(retry) {
    up.problem = ""; update();
    try {
      await loadOptions();
      if (!$("upload").open) return;
      fill(); update();
      $("upload-drop").focus();
    } catch (error) {
      if (!$("upload").open) return;
      if (error.login) { up.login = true; W().loginExpired(); }
      else up.problem = error.name === "TypeError" ? "网络连接失败" : error.message;
      update();
      if (retry) $("upload-cancel").focus();
    }
  }
  function open() {
    const w = W(), dialog = $("upload");
    if (!w.served()) { w.showToast("上传需要通过工作台服务打开", false); return; }
    if (dialog.open) return;
    up.files = []; up.login = false; up.problem = ""; up.typeTouched = false; up.stopping = false;
    $("upload-list").replaceChildren();
    if (up.options) fill();
    update();
    dialog.showModal();
    if (!up.options) load(false);
  }

  function init() {
    const dialog = $("upload"), drop = $("upload-drop"), input = $("upload-input");
    if (!dialog) return;
    $("upload-open").addEventListener("click", open);
    drop.addEventListener("click", () => { if (canAdd()) input.click(); });
    input.addEventListener("change", () => { addFiles([...input.files]); input.value = ""; });
    $("upload-book").addEventListener("change", () => fillChapters(""));
    $("upload-type").addEventListener("change", () => { up.typeTouched = true; });
    $("upload-start").addEventListener("click", () => { if ($("upload-start").dataset.action === "close") dialog.close(); else start(); });
    $("upload-cancel").addEventListener("click", () => { if (up.busy) stop(); else dialog.close(); });
    dialog.addEventListener("close", closed);
    // 整个对话框（含背后的遮罩）都接住拖进来的文件，免得浏览器直接打开它；拖动时拖放区高亮。
    let depth = 0;
    const carriesFiles = (event) => [...(event.dataTransfer?.types || [])].includes("Files");
    dialog.addEventListener("dragenter", (event) => {
      if (!carriesFiles(event)) return;
      event.preventDefault(); depth += 1;
      drop.classList.toggle("is-over", canAdd());
    });
    dialog.addEventListener("dragover", (event) => {
      if (!carriesFiles(event)) return;
      event.preventDefault(); event.dataTransfer.dropEffect = canAdd() ? "copy" : "none";
    });
    dialog.addEventListener("dragleave", (event) => {
      if (!carriesFiles(event)) return;
      depth = Math.max(0, depth - 1);
      if (!depth) drop.classList.remove("is-over");
    });
    dialog.addEventListener("drop", (event) => {
      if (!carriesFiles(event)) return;
      event.preventDefault(); depth = 0; drop.classList.remove("is-over");
      addFiles([...event.dataTransfer.files]);
    });
    window.addEventListener("beforeunload", (event) => {
      if (up.busy && !up.leaving) { event.preventDefault(); event.returnValue = ""; }
    });
  }
  document.addEventListener("DOMContentLoaded", init);
})();
