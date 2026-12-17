"use strict";
/* 标签管理：默认落「标签词表管理」（管理标签本身：按课时看探究点的小标签词表，直接新增/改名/删除）；
   另一个页签「给题目标注」= 探究点卡片墙 + 小标签多选，浏览自动标注，发现错误时修改。
   保存经服务端 qb classify review --import 写回（by=teacher），小标签随标注一起落盘；
   词表维护经 /api/label/subs 转调 qb classify subs，全词表只认服务器文件。 */
(function () {
  const $ = (id) => document.getElementById(id);
  /* 标注范围按书分组：必修一 dx:1-5、必修二 b2:6-10、选必一 xb1:1-3、选必二 xb2:4-5、选必三 xb3:6-8、工作站题 gz；
     旧的单数字深链与本机记忆（必修一各章）归一为 dx:N。 */
  const BOOK_GROUPS = [
    ["必修一", "必修第一册", [["dx:1", "第一章"], ["dx:2", "第二章"], ["dx:3", "第三章"], ["dx:4", "第四章"], ["dx:5", "第五章"]]],
    ["必修二", "必修第二册", [["b2:6", "第六章"], ["b2:7", "第七章"], ["b2:8", "第八章"], ["b2:9", "第九章"], ["b2:10", "第十章"]]],
    ["选必一", "选择性必修第一册", [["xb1:1", "第一章"], ["xb1:2", "第二章"], ["xb1:3", "第三章"]]],
    ["选必二", "选择性必修第二册", [["xb2:4", "第四章"], ["xb2:5", "第五章"]]],
    ["选必三", "选择性必修第三册", [["xb3:6", "第六章"], ["xb3:7", "第七章"], ["xb3:8", "第八章"]]],
    ["", null, [["gz", "工作站题"]]],
  ];
  const SCOPES = BOOK_GROUPS.flatMap(([, , scopes]) => scopes);
  const BOOK_ID_OF_PREFIX = {dx: "必修第一册", b2: "必修第二册", xb1: "选择性必修第一册", xb2: "选择性必修第二册", xb3: "选择性必修第三册", cx: "综合分类"};
  const BOOK_SHORT_OF_PREFIX = {dx: "必修一", b2: "必修二", xb1: "选必一", xb2: "选必二", xb3: "选必三", cx: "综合"};
  const SHELF_BOOKS = [["dx", "必修一"], ["b2", "必修二"], ["xb1", "选必一"], ["xb2", "选必二"], ["xb3", "选必三"], ["cx", "综合分类"], ["", "全部教材"]];
  const SHELF_CHAPTERS_BY_BOOK = {
    dx: [["1", "第一章"], ["2", "第二章"], ["3", "第三章"], ["4", "第四章"], ["5", "第五章"], ["gz", "其他"]],
    b2: [["6", "第六章"], ["7", "第七章"], ["8", "第八章"], ["9", "第九章"], ["10", "第十章"], ["gz", "其他"]],
    xb1: [["1", "第一章"], ["2", "第二章"], ["3", "第三章"], ["gz", "其他"]],
    xb2: [["4", "第四章"], ["5", "第五章"], ["gz", "其他"]],
    xb3: [["6", "第六章"], ["7", "第七章"], ["8", "第八章"], ["gz", "其他"]],
    // 综合分类使用 cx-comprehensive，支持网页新建不限定教材的标签。
    cx: [["gz", "综合分类"]],
  };
  const STATES = [["machine", "自动标注"], ["none", "未标注"], ["teacher", "教师修改"]];
  const BY = {rule: "规则标注", agent: "AI 标注", knn: "相似度标注", teacher: "教师修改", source: "原书"};
  const TABS = [["subs", "标签词表管理"], ["tag", "给题目标注"]];
  const SCOPE_KEY = "workbench.labelScope";
  const TAB_KEY = "workbench-label-tab";
  let W = null;
  /* 词表卡片入场动画：只在整页载入/翻页/换筛选时播一次；打字搜索（每次击键都重绘）不播，避免闪。
     装饰角标：按 lesson_id 散列一枚数学符号，挂在卡片右上角的淡色水印。 */
  let shelfAnimateOnce = false;
  const GLYPHS = ["∈", "⊆", "∪", "∩", "∅", "ƒ", "∑", "∞", "π", "Δ"];
  function glyphFor(text) {
    let sum = 0;
    for (const ch of text || "") sum += ch.codePointAt(0);
    return GLYPHS[sum % GLYPHS.length];
  }
  const L = {scope: null, state: "machine", data: null, error: null, loading: false, list: [], index: 0, items: new Map(),
             selection: null, saving: false, query: "", showAnswer: false, token: 0,
             vocab: new Map(), vocabError: null, addingSub: false, subBusy: false,
             tab: "tag", lessons: null, shelfLoading: false, shelfError: null, shelfToken: 0,
             shelfSel: null, shelfPage: 0, shelfAdding: false, shelfEditing: false, subDraft: "", shelfQuery: "", shelfChapter: "1", shelfOnlyTagged: false, shelfBook: "dx"};

  function normScope(scope) {
    return typeof scope === "string" && /^\d$/.test(scope) ? `dx:${scope}` : scope;
  }
  function readScope() {
    try { const value = normScope(localStorage.getItem(SCOPE_KEY)); return SCOPES.some(([key]) => key === value) ? value : "dx:1"; } catch (_) { return "dx:1"; }
  }
  function scopeName(scope) { return (SCOPES.find(([key]) => key === normScope(scope)) || [null, scope])[1]; }
  function scopeLead(scope) {
    const group = BOOK_GROUPS.find(([, , scopes]) => scopes.some(([key]) => key === scope));
    return group && group[0] ? `${group[0]} · ${scopeName(scope)}` : scopeName(scope);
  }
  // 标注范围 → 题库快照里的分册（快照 shelf key 是「书/章名」，只用来优先搜那一册，找不到也会搜其他册）。
  function scopeShelf(scope) {
    const [prefix, chapter] = (scope || "").split(":");
    return prefix && chapter && BOOK_ID_OF_PREFIX[prefix] ? `${BOOK_ID_OF_PREFIX[prefix]}/第${Number(chapter)}章` : null;
  }
  function lessonLabel(lid, lessons = L.data?.lessons) {
    const lesson = lessons?.[lid];
    const period = /^dx-\d+(?:\.\d+)+-(\d+)$/.exec(lid);
    const title = lesson ? [lesson.section, lesson.title].filter(Boolean).join(" ") : lid;
    return period ? `${title} · 第${period[1]}课时` : title;
  }
  function summaryOf(lid, topic) {
    return (L.data?.lessons[lid]?.topics || []).find((t) => t.topic === topic)?.summary || "";
  }
  function current() { return L.list[L.index] || null; }

  /* ---------------- 页签与词表的纯逻辑（node 测试经末尾导出覆盖到这些函数） ---------------- */
  function readTab() {
    try { return localStorage.getItem(TAB_KEY) === "tag" ? "tag" : "subs"; } catch (_) { return "subs"; }
  }
  // hash → 页签：#/label/subs 落词表页；显式范围 #/label/dx:1（旧 #/label/1 已归一）一律标注页；#/label 按上次停留。
  function tabFor(scope, stored) {
    if (scope === "subs") return "subs";
    if (typeof scope === "string" && scope) return "tag";   // 范围深链 #/label/dx:1、#/label/b2:6 等落标注页
    return stored === "tag" ? "tag" : "subs";               // 无深链：记起上次，首次默认词表管理页
  }
  // 词表 lessons[] → 按课时分组的视图数据（含无 subs 的探究点；坏行跳过、subs 兜底）。
  function lessonGroups(lessons) {
    const groups = [];
    for (const lesson of lessons || []) {
      if (!lesson || typeof lesson.lesson_id !== "string" || !lesson.lesson_id) continue;
      const topics = [];
      for (const row of lesson.topics || []) {
        if (!row || typeof row.topic !== "string" || !row.topic.trim()) continue;
        topics.push({lesson_id: lesson.lesson_id, topic: row.topic,
                     subs: Array.isArray(row.subs) ? row.subs.filter((s) => typeof s === "string" && s.trim()).map((s) => s.trim()) : []});
      }
      groups.push({lesson_id: lesson.lesson_id,
                   section: typeof lesson.section === "string" ? lesson.section : "",
                   title: typeof lesson.title === "string" ? lesson.title : "", topics});
    }
    return groups;
  }
  // 新增小标签输入的可提交性：去空白、≤30 字、未与词表重复。
  function addSubDraft(name, existing) {
    const value = String(name ?? "").trim();
    if (!value) return {ok: false, reason: "empty"};
    if (value.length > 30) return {ok: false, reason: "too-long", name: value};
    if ((existing || []).includes(value)) return {ok: false, reason: "dupe", name: value};
    return {ok: true, name: value};
  }
  function vocabKey(lid, topic) { return `${lid}\n${topic}`; }
  // /api/label/topics 的课时数组按课时分组为 (lesson_id, topic) 索引；条目无 subs 或脏值一律空数组兜底。
  function vocabIndex(lessons) {
    const map = new Map();
    for (const lesson of lessons || []) {
      if (!lesson || typeof lesson.lesson_id !== "string" || !lesson.lesson_id) continue;
      for (const row of lesson.topics || []) {
        if (!row || typeof row.topic !== "string" || !row.topic.trim()) continue;
        const subs = Array.isArray(row.subs)
          ? [...new Set(row.subs.filter((sub) => typeof sub === "string" && sub.trim()).map((sub) => sub.trim()))]
          : [];
        map.set(vocabKey(lesson.lesson_id, row.topic), {subs});
      }
    }
    return map;
  }
  // ws5 契约：题条目 subs（无则空数组）；兼容条目放在 current 下的旧形状。
  function entrySubs(entry) {
    if (Array.isArray(entry?.subs)) return entry.subs.slice();
    if (Array.isArray(entry?.current?.subs)) return entry.current.subs.slice();
    return [];
  }
  function subsFor(lid, topic) { return L.vocab.get(vocabKey(lid, topic))?.subs || []; }
  // chips 多选：点按在选入/取消之间切换，不改传入数组。
  function toggleSub(list, sub) {
    return list.includes(sub) ? list.filter((item) => item !== sub) : [...list, sub];
  }
  function sameSubs(a, b) {
    return a.length === b.length && a.every((sub) => b.includes(sub));
  }
  function topicCount(lid, topic) {
    return (L.data?.items || []).filter((entry) => entry.current && entry.current.lesson_id === lid && entry.current.topic === topic).length;
  }
  function subCount(lid, topic, sub) {
    return (L.data?.items || []).filter((entry) => entry.current && entry.current.lesson_id === lid && entry.current.topic === topic
                                                  && entrySubs(entry).includes(sub)).length;
  }

  /* ---------------- 载入 ---------------- */
  async function load(scope) {
    const token = ++L.token;
    L.scope = scope; L.loading = true; L.error = null; L.data = null; L.vocab = new Map(); L.vocabError = null;
    L.list = []; L.index = 0; L.addingSub = false;
    try { localStorage.setItem(SCOPE_KEY, scope); } catch (_) { /* 仅是界面偏好 */ }
    renderChrome(); renderStage();
    if (!W.served()) {
      L.loading = false; L.error = "标注需要通过工作台服务打开：双击“打开工作台.command”。";
      renderStage(); return;
    }
    // 词表载入失败不阻断标注队列：小标签墙退化为只读一句提示。
    const shelf = fetch(W.api("label/topics"), {cache: "no-store"}).then(async (response) => {
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      return body;
    });
    try {
      const [queueBody, shelfBody] = await Promise.all([
        fetch(W.api(`label/queue?scope=${encodeURIComponent(scope)}&confirmed=1`), {cache: "no-store"})
          .then(async (response) => {
            const body = await response.json().catch(() => null);
            if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
            return body;
          }),
        shelf.catch((error) => ({ok: false, errors: [error.message]})),
      ]);
      if (token !== L.token) return;
      L.vocab = shelfBody.ok ? vocabIndex(shelfBody.data.lessons) : new Map();
      L.vocabError = shelfBody.ok ? null : (shelfBody.errors?.[0] || "词表无法载入");
      if (shelfBody.ok) { L.lessons = shelfBody.data.lessons; shelfEnsureSel(); }
      const found = await window.Bank.findItems(queueBody.data.items.map((entry) => entry.id), scopeShelf(scope));
      if (token !== L.token) return;
      L.data = queueBody.data; L.items = found;
    } catch (error) {
      if (token !== L.token) return;
      L.error = `标注队列无法载入（${error.message}）。`;
    }
    L.loading = false;
    filter();
  }
  async function refetchShelf() {
    try {
      const response = await fetch(W.api("label/topics"), {cache: "no-store"});
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      L.vocab = vocabIndex(body.data.lessons); L.vocabError = null;
      L.lessons = body.data.lessons; shelfEnsureSel();
    } catch (error) {
      L.vocabError = error.message;
    }
  }
  /* ---------------- 词表页载入 ---------------- */
  function shelfTopic(lid, topic) {
    const lesson = (L.lessons || []).find((row) => row.lesson_id === lid);
    return lesson ? {lesson, row: (lesson.topics || []).find((entry) => entry.topic === topic)} : null;
  }
  // 选中探究点失效（首次进入或词表变动后不存在）时，落回词表里第一个探究点。
  function shelfEnsureSel() {
    if (L.shelfSel && shelfTopic(L.shelfSel.lesson_id, L.shelfSel.topic)?.row) return;
    for (const lesson of L.lessons || []) {
      const topic = (lesson.topics || [])[0];
      if (topic) { L.shelfSel = {lesson_id: lesson.lesson_id, topic: topic.topic}; return; }
    }
    L.shelfSel = null;
  }
  async function loadShelf() {
    const token = ++L.shelfToken;
    L.shelfLoading = true; L.shelfError = null; L.shelfAdding = false;
    renderChrome(); renderStage();
    if (!W.served()) {
      L.shelfLoading = false; L.shelfError = "词表维护需要通过工作台服务打开：双击“打开工作台.command”。";
      renderStage(); return;
    }
    try {
      const response = await fetch(W.api("label/topics"), {cache: "no-store"});
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      if (token !== L.shelfToken) return;
      L.lessons = body.data.lessons || [];
      L.vocab = vocabIndex(L.lessons); L.vocabError = null;
      shelfEnsureSel();
      shelfAnimateOnce = true;
    } catch (error) {
      if (token !== L.shelfToken) return;
      L.shelfError = `小标签词表无法载入（${error.message}）。`;
    }
    L.shelfLoading = false;
    renderChrome(); renderStage();
  }
  function filter(keepId) {
    L.list = (L.data?.items || []).filter((entry) => entry.state === L.state);
    const index = keepId ? L.list.findIndex((entry) => entry.id === keepId) : -1;
    L.index = index >= 0 ? index : 0;
    select();
    renderChrome(); renderStage();
  }
  function select() {
    const entry = current();
    L.selection = entry?.current ? {lesson_id: entry.current.lesson_id, topic: entry.current.topic, subs: entrySubs(entry)} : null;
    L.query = ""; L.showAnswer = false; L.addingSub = false;
  }

  /* ---------------- 页面框架 ---------------- */
  function renderChrome() {
    const shelf = L.tab === "subs";
    const totals = {machine: 0, none: 0, teacher: 0};
    for (const entry of L.data?.items || []) totals[entry.state] = (totals[entry.state] || 0) + 1;
    $("label-lead").textContent = shelf
      ? "按教材、章节浏览课时卡片，查看探究点，维护小标签。"
      : L.data
        ? `${scopeLead(L.scope)} · 自动标注 ${totals.machine} 题 · 未标注 ${totals.none} 题 · 教师修改 ${totals.teacher} 题。无需逐题确认，发现错误时修改即可；探究点在下方卡片墙里选，小标签可多选。`
        : "";
    const chip = (label, pressed, onClick, count) => {
      const button = W.el("button", "chip"); button.type = "button"; button.setAttribute("aria-pressed", String(pressed));
      button.disabled = L.saving || L.subBusy;
      button.append(W.el("span", "", label));
      if (count !== undefined) button.append(W.el("span", "chip-count", String(count)));
      button.addEventListener("click", onClick);
      return button;
    };
    // 页签行第一次渲染时插到范围筛选前面（不动 index.html 的结构登记）。
    let tabs = $("label-tabs");
    if (!tabs) {
      tabs = W.el("div", "chips label-tabs"); tabs.id = "label-tabs";
      tabs.setAttribute("role", "group"); tabs.setAttribute("aria-label", "标签管理视图");
      $("label-scopes").before(tabs);
    }
    tabs.replaceChildren(...TABS.map(([key, label]) => chip(label, key === L.tab, () => switchTab(key))));
    $("label-scopes").hidden = shelf;
    $("label-states").hidden = shelf;
    if (!shelf) {
      $("label-scopes").replaceChildren(...BOOK_GROUPS.flatMap(([short, , scopes]) => [
        ...(short ? [W.el("span", "chip-group-label", short)] : []),
        ...scopes.map(([key, label]) => chip(label, key === L.scope, () => { if (key !== L.scope) location.hash = `#/label/${key}`; })),
      ]));
      $("label-states").replaceChildren(...STATES.map(([key, label]) => chip(label, key === L.state, () => { L.state = key; filter(); }, L.data ? totals[key] : undefined)));
    }
  }
  // 页签只认用户点选：记上次停留，落到对应的二级 hash（后退可回）。
  function switchTab(key) {
    if (key === L.tab) return;
    try { localStorage.setItem(TAB_KEY, key); } catch (_) { /* 仅是界面偏好 */ }
    location.hash = key === "subs" ? "#/label/subs" : `#/label/${L.scope || readScope()}`;
  }
  function renderShelfStage() {
    const stage = $("label-stage");
    if (L.shelfLoading) { stage.replaceChildren(W.el("p", "loading", "正在载入小标签词表…")); return; }
    if (L.shelfError) {
      const retry = W.el("button", "capsule secondary", "重新载入"); retry.type = "button";
      retry.addEventListener("click", loadShelf);
      stage.replaceChildren(W.el("p", "error", L.shelfError), retry); return;
    }
    const active = document.activeElement;
    const focusKey = active?.dataset?.shelfFocus;
    const caret = active?.type === "search" ? [active.selectionStart, active.selectionEnd] : null;
    const view = shelfView(L.lessons, {book: L.shelfBook, chapter: L.shelfChapter, query: L.shelfQuery, onlyTagged: L.shelfOnlyTagged, page: L.shelfPage}, L.shelfSel);
    L.shelfSel = view.selection; L.shelfPage = view.page;
    if (!L.shelfSel) L.shelfAdding = false;
    const fresh = shelfAnimateOnce; shelfAnimateOnce = false;
    const cards = W.el("div", "shelf-cards" + (fresh ? " is-fresh" : ""));
    cards.append(...(view.visible.length ? view.visible.map(shelfBody) : [shelfBody(null)]));
    stage.replaceChildren(shelfToolbar(), shelfPager(view, fresh), cards);
    // ponytail: 保留原生控件焦点和光标，无需额外的界面状态库。
    if (focusKey) {
      const next = [...stage.querySelectorAll("[data-shelf-focus]")].find((node) => node.dataset.shelfFocus === focusKey);
      next?.focus({preventScroll: true});
      if (caret && next) next.setSelectionRange(...caret);
    }
  }
  function renderStage() {
    if (L.tab === "subs") { renderShelfStage(); return; }
    const stage = $("label-stage");
    if (L.loading) { stage.replaceChildren(W.el("p", "loading", "正在载入标注队列…")); return; }
    if (L.error) { stage.replaceChildren(W.el("p", "error", L.error)); return; }
    const entry = current();
    if (!entry) {
      const empty = W.el("div", "empty");
      empty.append(W.el("h2", "", "这一组没有题目"), W.el("p", "", `${scopeName(L.scope)}的“${STATES.find(([key]) => key === L.state)[1]}”为空。`));
      stage.replaceChildren(empty); return;
    }
    const layout = W.el("div", "label-layout");
    layout.append(questionColumn(entry), topicPanel(entry));
    stage.replaceChildren(layout);
  }

  /* ---------------- 左栏：题目 ---------------- */
  function questionColumn(entry) {
    const column = W.el("div", "label-question");
    const bar = W.el("div", "label-progress");
    const position = W.el("span", "", `第 ${L.index + 1} / ${L.list.length} 题`);
    const nav = W.el("div", "label-nav");
    const move = (delta, label, path) => {
      const button = W.el("button", "icon-button"); button.type = "button"; button.title = label; button.setAttribute("aria-label", label);
      button.disabled = L.index + delta < 0 || L.index + delta >= L.list.length;
      button.append(W.glyph("", [path]));
      button.addEventListener("click", () => go(delta));
      return button;
    };
    nav.append(move(-1, "上一题（←）", "M10 3.5 5.5 8l4.5 4.5"), move(1, "下一题（→）", "m6 3.5 4.5 4.5L6 12.5"));
    bar.append(position, nav);
    column.append(bar);
    const item = L.items.get(entry.id);
    if (!item) {
      const missing = W.el("article", "q-card is-unusable");
      missing.append(W.el("p", "", `${entry.id} 不在当前题库快照中，请运行 python3 workspace.py index 后刷新。`));
      column.append(missing);
      return column;
    }
    const card = window.Bank.questionCard(item);
    const toggle = card.querySelector(".disclosure-text");
    if (L.showAnswer) toggle?.click();
    toggle?.addEventListener("click", () => { L.showAnswer = toggle.getAttribute("aria-expanded") === "true"; });
    column.append(card);
    return column;
  }

  /* ---------------- 右栏：探究点卡片墙 + 小标签词表 ---------------- */
  function topicCard(choice, index, note) {
    const selected = L.selection && L.selection.lesson_id === choice.lesson_id && L.selection.topic === choice.topic;
    const card = W.el("button", "topic-card"); card.type = "button";
    card.disabled = L.saving;
    card.setAttribute("role", "radio"); card.setAttribute("aria-checked", String(Boolean(selected)));
    const top = W.el("span", "topic-card-top");
    top.append(W.el("span", "keycap", index === null ? "" : String(index + 1)), W.el("span", "topic-card-name", choice.topic));
    card.append(top, W.el("span", "topic-card-lesson", lessonLabel(choice.lesson_id)));
    const meta = W.el("span", "topic-card-meta");
    if (note) meta.append(W.el("span", "topic-note", note));
    const count = topicCount(choice.lesson_id, choice.topic);
    if (count) meta.append(W.el("span", "topic-card-count", `${count} 题`));
    if (meta.children.length) card.append(meta);
    const summary = summaryOf(choice.lesson_id, choice.topic);
    if (summary) {
      const text = W.el("span", "topic-card-summary");
      text.innerHTML = window.WorkspaceRender.latexToHtml(summary.replace(/\s+/g, " "), "").replace(/^<p>|<\/p>$/g, "");
      card.append(text);
    }
    card.addEventListener("click", () => choose(choice));
    return card;
  }
  function choices(entry) {
    const list = entry.candidates.map((c) => ({lesson_id: c.lesson_id, topic: c.topic}));
    if (entry.current && !list.some((c) => c.lesson_id === entry.current.lesson_id && c.topic === entry.current.topic)) {
      list.unshift({lesson_id: entry.current.lesson_id, topic: entry.current.topic});
    }
    // 从搜索中选中的探究点接在候选末尾，已有编号保持不变。
    if (L.selection && !list.some((c) => c.lesson_id === L.selection.lesson_id && c.topic === L.selection.topic)) list.push(L.selection);
    return list.slice(0, 9);
  }
  function topicPanel(entry) {
    const panel = W.el("section", "label-panel");
    panel.setAttribute("aria-label", "探究点与小标签");
    const head = W.el("div", "label-panel-head");
    const title = W.el("div", "label-panel-title");
    title.append(W.el("h2", "", "探究点"));
    const status = entry.state === "none" ? "未标注 · agent 待处理" : BY[entry.current?.by] || "来源未注明";
    title.append(W.el("span", `label-status state-${entry.state}`, status));
    head.append(title, actionsRow());
    panel.append(head);
    const wall = W.el("div", "topic-wall"); wall.setAttribute("role", "radiogroup"); wall.setAttribute("aria-label", "候选探究点");
    choices(entry).forEach((choice, index) => {
      const isCurrent = entry.current && entry.current.lesson_id === choice.lesson_id && entry.current.topic === choice.topic;
      wall.append(topicCard(choice, index, isCurrent ? "当前标签" : ""));
    });
    panel.append(wall);

    const searchBox = W.el("div", "search-field topic-search");
    const input = W.el("input"); input.type = "search"; input.id = "label-topic-search"; input.placeholder = "搜索其他探究点"; input.autocomplete = "off";
    input.value = L.query; input.disabled = L.saving;
    const label = W.el("label", "sr-only", "搜索其他探究点"); label.htmlFor = input.id;
    const icon = W.svgNode("svg", {class: "search-icon", viewBox: "0 0 16 16", "aria-hidden": "true"});
    W.svgNode("circle", {cx: 7, cy: 7, r: 4.6}, icon); W.svgNode("path", {d: "m10.4 10.4 3.1 3.1"}, icon);
    searchBox.append(icon, label, input);
    const results = W.el("div", "topic-results topic-wall");
    const renderResults = () => {
      const query = input.value.trim().toLocaleLowerCase();
      L.query = input.value;
      if (!query) { results.replaceChildren(); return; }
      const found = [];
      for (const lid of Object.keys(L.data.lessons)) {
        for (const topic of L.data.lessons[lid]?.topics || []) {
          if (`${topic.topic} ${lessonLabel(lid)}`.toLocaleLowerCase().includes(query)) found.push({lesson_id: lid, topic: topic.topic});
        }
      }
      results.replaceChildren(...(found.length ? found.slice(0, 20).map((choice) => topicCard(choice, null, ""))
                                                : [W.el("p", "topic-empty", "没有匹配的探究点")]));
    };
    input.addEventListener("input", renderResults);
    panel.append(searchBox, results);
    if (L.query) renderResults();

    panel.append(subBook());
    return panel;
  }

  /* 小标签卡片墙：多选 chips + 词表维护（新增/改名/删除）。 */
  function subBook() {
    const section = W.el("section", "sub-book");
    section.setAttribute("aria-label", "小标签");
    const head = W.el("div", "sub-book-head");
    const title = W.el("div", "sub-book-title");
    title.append(W.el("h3", "", "小标签"));
    if (L.selection) {
      const peek = subsFor(L.selection.lesson_id, L.selection.topic);
      const badge = W.el("span", "sub-book-count", `${L.selection.subs.length}/${peek.length}`);
      badge.title = `已选 ${L.selection.subs.length} 个，词表共 ${peek.length} 个`;
      title.append(badge);
    }
    head.append(title);
    head.append(W.el("span", "sub-book-note", L.selection ? "点按多选，随保存一起写回" : "先在上方选探究点"));
    section.append(head);
    if (!L.selection) return section;
    const wall = W.el("div", "sub-wall");
    const shelf = subsFor(L.selection.lesson_id, L.selection.topic);
    const selected = new Set(L.selection.subs);
    for (const sub of shelf) wall.append(subCard(sub, selected.has(sub)));
    // 词表外的存量小标签照实显示，可点按取消；不给词表操作，避免把脏数据当词条。
    for (const sub of L.selection.subs) {
      if (!shelf.includes(sub)) {
        const card = W.el("div", "sub-card is-extra is-on"); card.dataset.sub = sub;
        const toggle = W.el("button", "sub-toggle"); toggle.type = "button"; toggle.setAttribute("aria-pressed", "true");
        toggle.disabled = L.saving || L.subBusy;
        toggle.title = "词表里没有这个小标签（可能是旧数据），点按从这道题上取消";
        toggle.append(W.el("span", "sub-name", sub), W.el("span", "sub-meta", "词表外"));
        toggle.addEventListener("click", () => toggleSelectedSub(sub));
        card.append(toggle);
        wall.append(card);
      }
    }
    const add = W.el("div", "sub-card is-add");
    const addButton = W.el("button", "sub-toggle"); addButton.type = "button";
    addButton.disabled = L.saving || L.subBusy || Boolean(L.vocabError) || L.addingSub;
    addButton.title = L.vocabError ? "词表没载进来，暂不能新增" : "给这个探究点新增一个小标签";
    addButton.append(W.el("span", "sub-name", "+ 新增小标签"));
    addButton.addEventListener("click", () => { L.addingSub = true; L.subDraft = ""; renderPanel(); document.querySelector("#label-stage .sub-add-input")?.focus(); });
    add.append(addButton);
    wall.append(add);
    section.append(wall);
    if (L.addingSub) section.append(addRow());
    else if (!shelf.length && !selected.size) section.append(W.el("p", "sub-book-note", "这个探究点还没有细分小标签。"));
    if (L.vocabError) section.append(W.el("p", "sub-book-error", `小标签词表暂时不可用（${L.vocabError}），新增/改名/删除已禁用；标注做题不受影响。`));
    else {
      const help = W.el("p", "label-help");
      const kbd = (text) => W.el("kbd", "", text);
      help.append(kbd("1–9"), " 选探究点 · 点按小标签多选 · ", kbd("Tab"), " 后 ", kbd("↑↓←→"), " 在卡片间移动 · ", kbd("/"), " 搜索 · ", kbd("←"), " ", kbd("→"), " 切题");
      section.append(help);
    }
    return section;
  }
  function subCard(sub, on) {
    const card = W.el("div", "sub-card" + (on ? " is-on" : "")); card.dataset.sub = sub;
    const toggle = W.el("button", "sub-toggle"); toggle.type = "button"; toggle.setAttribute("aria-pressed", String(on));
    toggle.disabled = L.saving || L.subBusy;
    toggle.title = on ? "已挂到这道题，点按取消" : "点按挂到这道题";
    const count = subCount(L.selection.lesson_id, L.selection.topic, sub);
    toggle.append(W.el("span", "sub-name", sub));
    if (count) toggle.append(W.el("span", "sub-meta", `${count} 题`));
    toggle.addEventListener("click", () => toggleSelectedSub(sub));
    const ops = subOps(sub, L.saving || Boolean(L.vocabError));
    card.append(toggle, ops);
    return card;
  }
  function addRow() {
    const row = W.el("div", "sub-add-row");
    const input = W.el("input", "sub-add-input"); input.type = "text"; input.maxLength = 30;
    input.placeholder = "小标签名（≤30 字，回车添加，可连加）"; input.autocomplete = "off";
    input.setAttribute("aria-label", "新增小标签名");
    input.value = L.subDraft; input.disabled = L.subBusy; input.dataset.shelfFocus = "draft";
    input.addEventListener("input", () => { L.subDraft = input.value; });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); addSub(input); }
      else if (event.key === "Escape") { event.preventDefault(); closeAddRow(); }
      event.stopPropagation();
    });
    const confirm = W.el("button", "capsule compact primary", "添加"); confirm.type = "button";
    confirm.disabled = L.subBusy;
    confirm.addEventListener("click", () => addSub(input));
    const cancel = W.el("button", "capsule compact secondary", "取消"); cancel.type = "button";
    cancel.disabled = L.subBusy;
    cancel.addEventListener("click", closeAddRow);
    row.append(input, confirm, cancel);
    return row;
  }
  /* ---------------- 词表浏览：每组两张课时卡片，就地维护小标签 ---------------- */
  function shelfLessonLabel(lesson) {
    const period = /^(?:dx|b2|xb[123])-\d+(?:\.\d+)+-(\d+)$/.exec(lesson.lesson_id);
    const title = [lesson.section, lesson.title].filter(Boolean).join(" ") || lesson.lesson_id;
    return period ? `${title} · 第${period[1]}课时` : title;
  }
  function chapterOf(lessonId) {
    const section = (lessonId || "").split("-")[1] || "";
    const digit = /^(\d+)/.exec(section);
    if (digit) return digit[1];
    const zj = /^zj(\d+)$/.exec(section.split(".")[0]);
    return zj ? zj[1] : "gz";
  }
  function bookOf(lessonId) { return (lessonId || "").split("-")[0]; }
  const BOOK_RANK = {dx: 0, b2: 1, xb1: 2, xb2: 3, xb3: 4, cx: 5};
  function shelfFiltered(lessons, opts) {
    const query = (opts.query || "").trim().toLocaleLowerCase();
    const out = [];
    for (const lesson of lessonGroups(lessons)) {
      if (opts.book && bookOf(lesson.lesson_id) !== opts.book) continue;
      if (opts.chapter && chapterOf(lesson.lesson_id) !== opts.chapter) continue;
      const label = shelfLessonLabel(lesson);
      const topics = lesson.topics.filter((row) => (!opts.onlyTagged || row.subs.length)
        && (!query || [row.topic, label, lesson.lesson_id, ...row.subs].join("\n").toLocaleLowerCase().includes(query)));
      if (topics.length) out.push({...lesson, topics});
    }
    return out.sort((a, b) => (BOOK_RANK[bookOf(a.lesson_id)] ?? 9) - (BOOK_RANK[bookOf(b.lesson_id)] ?? 9)
      || (Number(chapterOf(a.lesson_id)) || 99) - (Number(chapterOf(b.lesson_id)) || 99)
      || a.lesson_id.localeCompare(b.lesson_id, "zh-CN", {numeric: true}));
  }
  // 搜索覆盖全部教材；选择始终落在可见结果中，空结果不显示旧课时的编辑区。
  function shelfView(lessons, opts, selection) {
    const groups = shelfFiltered(lessons, opts.query?.trim() ? {...opts, book: "", chapter: ""} : opts);
    const pages = Math.max(1, Math.ceil(groups.length / 2));
    const page = Math.max(0, Math.min(opts.page || 0, pages - 1));
    const visible = groups.slice(page * 2, page * 2 + 2);
    const group = visible.find((row) => row.lesson_id === selection?.lesson_id) || visible[0];
    const topic = group?.topics.find((row) => row.topic === selection?.topic) || group?.topics[0];
    return {groups, visible, page, pages, group, selection: topic ? {lesson_id: group.lesson_id, topic: topic.topic} : null};
  }
  function changeShelf(patch) {
    if (L.subBusy) return;
    if (!(Object.keys(patch).length === 1 && patch.shelfQuery !== undefined)) shelfAnimateOnce = true;
    Object.assign(L, {shelfPage: 0}, patch, {shelfAdding: false, subDraft: ""});
    renderShelfStage();
  }
  function shelfToolbar() {
    const bar = W.el("div", "shelf-toolbar");
    const books = W.el("div", "shelf-books"); books.setAttribute("role", "group"); books.setAttribute("aria-label", "按教材浏览");
    for (const [key, label] of SHELF_BOOKS) {
      const button = W.el("button", "", label); button.type = "button"; button.dataset.shelfFocus = `book:${key}`;
      button.disabled = L.subBusy;
      button.setAttribute("aria-pressed", String(!L.shelfQuery.trim() && (L.shelfBook || "") === key));
      button.addEventListener("click", () => changeShelf({shelfBook: key, shelfChapter: SHELF_CHAPTERS_BY_BOOK[key]?.[0][0] || null, shelfQuery: ""}));
      books.append(button);
    }
    const search = W.el("input", "shelf-search"); search.type = "search"; search.placeholder = "搜索全部教材：课时 / 探究点 / 小标签";
    search.value = L.shelfQuery; search.disabled = L.subBusy; search.dataset.shelfFocus = "search";
    search.setAttribute("aria-label", "搜索全部教材的课时、探究点或小标签");
    search.addEventListener("input", (event) => { if (!event.isComposing) changeShelf({shelfQuery: search.value}); });
    search.addEventListener("compositionend", () => changeShelf({shelfQuery: search.value}));
    bar.append(books, search);
    const filters = W.el("div", "shelf-filters");
    if (L.shelfBook && !L.shelfQuery.trim()) {
      const chapters = W.el("div", "shelf-chapters"); chapters.setAttribute("role", "group"); chapters.setAttribute("aria-label", "按章节浏览");
      for (const [key, label] of [["", "全部章节"], ...SHELF_CHAPTERS_BY_BOOK[L.shelfBook]]) {
        const button = W.el("button", "", label); button.type = "button"; button.dataset.shelfFocus = `chapter:${key}`;
        button.disabled = L.subBusy;
        button.setAttribute("aria-pressed", String((L.shelfChapter || "") === key));
        button.addEventListener("click", () => changeShelf({shelfChapter: key}));
        chapters.append(button);
      }
      filters.append(chapters);
    } else filters.append(W.el("span", "shelf-scope-note", L.shelfQuery.trim() ? "正在搜索全部教材" : "全部教材 · 按章节排列"));
    const tagged = W.el("label", "shelf-tagged");
    const box = W.el("input"); box.type = "checkbox"; box.checked = L.shelfOnlyTagged; box.disabled = L.subBusy;
    box.dataset.shelfFocus = "tagged";
    box.addEventListener("change", () => changeShelf({shelfOnlyTagged: box.checked}));
    tagged.append(box, W.el("span", "", "只看有小标签"));
    filters.append(tagged);
    const manage = W.el("button", "text-button"); manage.type = "button";
    const manageIcon = W.svgNode("svg", {class: "btn-glyph", viewBox: "0 0 16 16", "aria-hidden": "true"});
    W.svgNode("path", {d: "M3.2 11.6 9.7 5.1a1.7 1.7 0 0 1 2.4 0l.8.8a1.7 1.7 0 0 1 0 2.4l-6.5 6.5-3.3.7z"}, manageIcon);
    W.svgNode("path", {d: "m9 5.8 3.2 3.2"}, manageIcon);
    manage.append(manageIcon, L.shelfEditing ? "完成管理" : "管理小标签");
    manage.disabled = L.subBusy; manage.dataset.shelfFocus = "manage"; manage.setAttribute("aria-pressed", String(L.shelfEditing));
    manage.addEventListener("click", () => { L.shelfEditing = !L.shelfEditing; renderShelfStage(); });
    filters.append(manage);
    if (L.shelfQuery.trim() || L.shelfOnlyTagged) {
      const clear = W.el("button", "text-button", "清除筛选"); clear.type = "button"; clear.disabled = L.subBusy;
      clear.addEventListener("click", () => { changeShelf({shelfQuery: "", shelfOnlyTagged: false}); $("label-stage").querySelector(".shelf-search").focus(); });
      filters.append(clear);
    }
    bar.append(filters);
    return bar;
  }
  function shelfPager(view, fresh = false) {
    const bar = W.el("div", "shelf-navigation" + (fresh ? " is-fresh" : ""));
    const jump = W.el("label", "shelf-jump"); jump.append(W.el("span", "", "跳到课时"));
    const select = W.el("select"); select.dataset.shelfFocus = "jump"; select.disabled = L.subBusy || !view.groups.length;
    for (const group of view.groups) {
      const book = L.shelfQuery.trim() || !L.shelfBook ? `${BOOK_SHORT_OF_PREFIX[bookOf(group.lesson_id)] || bookOf(group.lesson_id)} · ` : "";
      const option = W.el("option", "", book + shelfLessonLabel(group)); option.value = group.lesson_id; select.append(option);
    }
    select.value = L.shelfSel?.lesson_id || "";
    select.addEventListener("change", () => {
      changeShelf({shelfSel: {lesson_id: select.value}, shelfPage: Math.floor(view.groups.findIndex(group => group.lesson_id === select.value) / 2)});
      const card = [...document.querySelectorAll("#label-stage .shelf-panel")].find(node => node.dataset.lesson === select.value);
      card?.focus({preventScroll: true}); card?.scrollIntoView({block: "start"});
    });
    jump.append(select); bar.append(jump);
    const pages = W.el("div", "shelf-pages");
    const count = W.el("span", "shelf-result-count", view.groups.length ? `${view.page * 2 + 1}–${view.page * 2 + view.visible.length} / ${view.groups.length} 个课时` : "0 个课时");
    count.setAttribute("role", "status");
    pages.append(count);
    for (const [delta, label, arrow] of [[-1, "上一组", "‹"], [1, "下一组", "›"]]) {
      const button = W.el("button", "capsule secondary"); button.type = "button"; button.dataset.shelfFocus = `page:${delta}`;
      const glyph = W.el("span", "shelf-page-arrow", arrow); glyph.setAttribute("aria-hidden", "true");
      if (delta < 0) button.append(glyph, ` ${label}`); else button.append(`${label} `, glyph);
      button.disabled = L.subBusy || view.page + delta < 0 || view.page + delta >= view.pages;
      button.setAttribute("aria-label", `${label}课时`);
      button.addEventListener("click", () => changeShelf({shelfPage: view.page + delta}));
      pages.append(button);
    }
    bar.append(pages);
    return bar;
  }
  function shelfBody(group) {
    const panel = W.el("article", "shelf-panel" + (L.shelfEditing ? " is-editing" : ""));
    panel.setAttribute("aria-label", group ? shelfLessonLabel(group) : "搜索结果");
    if (group) { panel.dataset.lesson = group.lesson_id; panel.dataset.book = bookOf(group.lesson_id); panel.tabIndex = -1; }
    if (group) {
      const glyph = W.el("span", "shelf-glyph", glyphFor(group.lesson_id)); glyph.setAttribute("aria-hidden", "true");
      panel.append(glyph);
    }
    if (!group) {
      const emptyGlyph = W.el("span", "shelf-glyph is-empty-glyph", "∅"); emptyGlyph.setAttribute("aria-hidden", "true");
      const comprehensive = L.shelfBook === "cx" && !L.shelfQuery.trim() && !L.shelfOnlyTagged;
      panel.append(emptyGlyph,
        W.el("h2", "", comprehensive ? "还没有综合探究点" : "没有找到匹配的探究点"),
        W.el("p", "muted-text", comprehensive
          ? "在题卡“修改标签”或原卷题“本题标签”中，选择“综合／拓展知识”即可新建。"
          : "试试其他关键词，或清除筛选后重新选择课时。"));
      return panel;
    }
    const head = W.el("header", "shelf-head");
    const book = BOOK_ID_OF_PREFIX[bookOf(group.lesson_id)] || bookOf(group.lesson_id);
    const chapter = chapterOf(group.lesson_id) === "gz" ? "其他" : `第 ${chapterOf(group.lesson_id)} 章`;
    const crumbSep = W.el("span", "shelf-crumb-sep", "›"); crumbSep.setAttribute("aria-hidden", "true");
    const breadcrumb = W.el("p", "shelf-breadcrumb");
    const bookIcon = W.svgNode("svg", {class: "shelf-crumb-icon", viewBox: "0 0 16 16", "aria-hidden": "true"});
    W.svgNode("path", {d: "M8 3.4C7 2.6 5.7 2.3 3.4 2.3c-.5 0-.8.3-.8.8v9.2c0 .5.3.8.8.8 2.3 0 3.6.3 4.6 1.1 1-.8 2.3-1.1 4.6-1.1.5 0 .8-.3.8-.8V3.1c0-.5-.3-.8-.8-.8-2.3 0-3.6.3-4.6 1.1z"}, bookIcon);
    W.svgNode("path", {d: "M8 3.4v9.8"}, bookIcon);
    breadcrumb.append(bookIcon, W.el("span", "", book), crumbSep, W.el("span", "shelf-crumb-chapter", chapter));
    const topicTotal = W.el("span", "shelf-meta-item is-topics"); topicTotal.append(W.el("b", "", String(group.topics.length)), " 个探究点");
    const subTotal = W.el("span", "shelf-meta-item is-subs"); subTotal.append(W.el("b", "", String(group.topics.reduce((sum, row) => sum + row.subs.length, 0))), " 个小标签");
    const metaDot = W.el("span", "shelf-meta-sep"); metaDot.setAttribute("aria-hidden", "true");
    const meta = W.el("p", "shelf-meta"); meta.append(topicTotal, metaDot, subTotal);
    head.append(breadcrumb, W.el("h2", "", shelfLessonLabel(group)), meta);
    panel.append(head);
    group.topics.forEach((row, index) => {
      const target = {lesson_id: group.lesson_id, topic: row.topic};
      const block = W.el("section", "shelf-topic");
      const top = W.el("div", "shelf-topic-head");
      const title = W.el("h3", ""); title.append(W.el("span", "shelf-topic-number", String(index + 1).padStart(2, "0")), W.el("span", "", row.topic));
      const add = W.el("button", "text-button shelf-add"); add.type = "button";
      const plus = W.el("span", "shelf-add-plus", "+"); plus.setAttribute("aria-hidden", "true");
      add.append(plus, " 小标签");
      const editing = L.shelfAdding && L.shelfSel?.lesson_id === group.lesson_id && L.shelfSel?.topic === row.topic;
      if (editing) block.classList.add("is-adding");
      add.disabled = L.subBusy || editing; add.dataset.shelfFocus = `add:${group.lesson_id}:${row.topic}`;
      add.setAttribute("aria-label", `为“${row.topic}”新增小标签`);
      add.addEventListener("click", () => {
        L.shelfSel = target; L.shelfAdding = true; L.subDraft = "";
        renderShelfStage(); document.querySelector("#label-stage .sub-add-input")?.focus();
      });
      top.append(title, add); block.append(top);
      if (row.subs.length) {
        const subs = W.el("div", "shelf-subs");
        for (const sub of row.subs) {
          const item = W.el("div", "shelf-sub"); item.dataset.sub = sub;
          const ops = subOps(sub, false, target); ops.hidden = !L.shelfEditing;
          item.append(W.el("span", "shelf-sub-name", sub), ops); subs.append(item);
        }
        block.append(subs);
      } else if (!editing) block.append(W.el("p", "shelf-no-subs", "暂无小标签"));
      if (editing) block.append(addRow());
      panel.append(block);
    });
    return panel;
  }
  function subOps(sub, extraDisabled = false, target = null) {
    const ops = W.el("span", "sub-ops");
    const rename = W.el("button", "sub-op", "改名"); rename.type = "button"; rename.title = `给“${sub}”改名（已挂的题同步改）`;
    rename.setAttribute("aria-label", `给“${sub}”改名`);
    rename.disabled = L.subBusy || extraDisabled; rename.dataset.shelfFocus = `rename:${target?.lesson_id}:${target?.topic}:${sub}`;
    rename.addEventListener("click", () => { if (target) { L.shelfSel = target; L.shelfAdding = false; } renameSub(sub); });
    const remove = W.el("button", "sub-op danger", "删除"); remove.type = "button"; remove.title = `从词表里删除“${sub}”`;
    remove.setAttribute("aria-label", `删除小标签“${sub}”`);
    remove.disabled = L.subBusy || extraDisabled; remove.dataset.shelfFocus = `remove:${target?.lesson_id}:${target?.topic}:${sub}`;
    remove.addEventListener("click", () => { if (target) { L.shelfSel = target; L.shelfAdding = false; } removeSub(sub); });
    ops.append(rename, remove);
    return ops;
  }
  function actionsRow() {
    const actions = W.el("div", "label-actions");
    const confirm = W.el("button", "capsule primary"); confirm.type = "button"; confirm.id = "label-confirm";
    confirm.disabled = !changed(current(), L.selection) || L.saving;
    confirm.append(W.el("span", "", L.saving ? "正在保存…" : "保存修改"));
    confirm.addEventListener("click", save);
    actions.append(confirm);
    return actions;
  }

  /* ---------------- 操作 ---------------- */
  function renderPanel() {
    const panel = document.querySelector("#label-stage .label-panel");
    const entry = current();
    if (panel && entry) panel.replaceWith(topicPanel(entry)); else renderStage();
  }
  function choose(choice) {
    if (L.saving) return;
    const entry = current();
    const keep = entry?.current && entry.current.lesson_id === choice.lesson_id && entry.current.topic === choice.topic;
    L.selection = {lesson_id: choice.lesson_id, topic: choice.topic, subs: keep ? entrySubs(entry) : []};
    L.addingSub = false;
    renderPanel();
    document.querySelector('#label-stage .topic-card[aria-checked="true"]')?.scrollIntoView({block: "nearest"});
    $("label-confirm")?.focus({preventScroll: true});
  }
  function toggleSelectedSub(sub) {
    if (L.saving || L.subBusy || !L.selection) return;
    L.selection = {...L.selection, subs: toggleSub(L.selection.subs, sub)};
    renderPanel();
  }
  function go(delta) {
    if (L.saving) return;
    const next = L.index + delta;
    if (next < 0 || next >= L.list.length) return;
    L.index = next; select(); renderStage();
    window.scrollTo({top: 0});
  }
  async function save() {
    const entry = current();
    if (!entry || !changed(entry, L.selection) || L.saving) return;
    const choice = L.selection;
    L.saving = true; renderChrome(); renderPanel();
    try {
      const body = await writeLabel(entry.id, choice);
      saved(entry.id, choice, body);
    } catch (error) {
      L.saving = false; renderChrome(); renderPanel();
      W.showToast(`没有保存：${error.message}`, false);
    }
  }
  function wallsFrom(node) {
    return node?.closest?.(".topic-wall, .sub-wall") || null;
  }
  // 卡片墙内的方向键移动：Tab 进入墙后 ↑↓←→ 在卡之间走焦点；不在墙里时 ← → 仍是切题。
  function moveInWall(event) {
    const wall = wallsFrom(document.activeElement);
    if (!wall) return false;
    const cards = [...wall.querySelectorAll("button:not(:disabled)")];
    const at = cards.indexOf(document.activeElement);
    if (at < 0) return false;
    const columns = getComputedStyle(wall).gridTemplateColumns?.split(" ").filter(Boolean).length || 1;
    const delta = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -columns, ArrowDown: columns}[event.key];
    if (delta === undefined) return false;
    const next = cards[at + delta];
    if (!next || (event.key === "ArrowUp" && at - columns < 0)) return false;
    event.preventDefault();
    next.focus();
    return true;
  }
  function onKey(event) {
    if ($("view-label").hidden || event.metaKey || event.ctrlKey || event.altKey || document.querySelector("dialog[open]")) return;
    const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement?.tagName || "");
    if (typing) {
      if (event.key === "Escape") document.activeElement.blur();
      return;
    }
    // 词表页：方向键只用于卡片墙内走焦点，切题/数字键等标注快捷键不生效。
    if (L.tab === "subs") {
      if (event.key.startsWith("Arrow")) moveInWall(event);
      return;
    }
    const entry = current();
    if (!entry || L.loading || L.saving) return;
    if (event.key.startsWith("Arrow") && moveInWall(event)) return;
    if (/^[1-9]$/.test(event.key)) {
      const choice = choices(entry)[Number(event.key) - 1];
      if (choice) { event.preventDefault(); choose(choice); }
    } else if (event.key === "ArrowRight") { event.preventDefault(); go(1); }
    else if (event.key === "ArrowLeft") { event.preventDefault(); go(-1); }
    else if (event.key.toLowerCase() === "a") {
      event.preventDefault(); L.showAnswer = !L.showAnswer;
      document.querySelector("#label-stage .disclosure-text")?.click();
    } else if (event.key === "/") { event.preventDefault(); $("label-topic-search")?.focus(); }
  }

  /* ---------------- 小标签词表维护（标注页与词表页共用；目标取当前页签的选区） ---------------- */
  function subsTarget() { return L.tab === "subs" ? L.shelfSel : L.selection; }
  function refresh() {
    renderChrome();
    if (L.tab === "subs") { renderShelfStage(); return; }
    renderPanel();
  }
  function closeAddRow() {
    const target = subsTarget();
    L.subDraft = "";
    if (L.tab === "subs") { L.shelfAdding = false; renderShelfStage(); }
    else { L.addingSub = false; renderPanel(); }
    const button = L.tab === "subs"
      ? [...document.querySelectorAll("#label-stage .shelf-add")].find((node) => node.dataset.shelfFocus === `add:${target?.lesson_id}:${target?.topic}`)
      : document.querySelector("#label-stage .sub-card.is-add button");
    button?.focus({preventScroll: true});
  }
  async function callSubs(payload) {
    const response = await fetch(W.api("label/subs"), {method: "POST", headers: {"Content-Type": "application/json"}, cache: "no-store",
                                                       body: JSON.stringify(payload)});
    const body = await response.json().catch(() => null);
    if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
    return body.data;
  }
  async function addSub(input) {
    const target = subsTarget();
    if (!target || L.subBusy) return;
    const draft = addSubDraft(input.value, subsFor(target.lesson_id, target.topic));
    if (!draft.ok) {
      if (draft.reason === "empty") input.focus();
      else if (draft.reason === "too-long") { W.showToast("小标签最多 30 字", false); input.focus(); }
      else { W.showToast(`小标签“${draft.name}”已在这个探究点下`, false); input.select(); }
      return;
    }
    L.subDraft = input.value;
    L.subBusy = true; refresh();
    try {
      await callSubs({action: "add", lesson_id: target.lesson_id, topic: target.topic, subs: [draft.name]});
      L.subDraft = "";
      await refetchShelf();
      if (L.tab !== "subs") L.addingSub = false;  // 词表页留在输入态连加，Esc/取消退出
      W.showToast(`已把“${draft.name}”加进小标签（词表已更新）`, true);
    } catch (error) {
      W.showToast(`没有新增：${error.message}`, false);
    } finally {
      L.subBusy = false; refresh();
      if (L.tab === "subs" && L.shelfAdding) document.querySelector("#label-stage .sub-add-input")?.focus();
    }
  }
  async function renameSub(sub) {
    const target = subsTarget();
    if (!target || L.subBusy) return;
    const next = window.prompt(`把小标签“${sub}”改名为：`, sub);
    if (next === null) return;
    const name = next.trim();
    if (!name || name === sub) return;
    if (name.length > 30) { window.alert("小标签最多 30 字，没有改名。"); return; }
    L.subBusy = true; refresh();
    try {
      const data = await callSubs({action: "rename", lesson_id: target.lesson_id, topic: target.topic, subs: [sub, name]});
      await refetchShelf();
      migrateSubLocal(sub, name);
      const moved = Number.isInteger(data?.migrated) ? `，已挂的 ${data.migrated} 处一并改名` : "";
      W.showToast(`已把“${sub}”改名为“${name}”${moved}`, true);
    } catch (error) {
      W.showToast(`没有改名：${error.message}`, false);
    } finally {
      L.subBusy = false; refresh();
    }
  }
  async function removeSub(sub) {
    const target = subsTarget();
    if (!target || L.subBusy) return;
    if (!window.confirm(`删除小标签“${sub}”？只从词表里删除；没挂它的题不受影响。`)) return;
    let prune = false;
    for (;;) {
      L.subBusy = true; refresh();
      try {
        await callSubs({action: "remove", lesson_id: target.lesson_id, topic: target.topic, subs: [sub], ...(prune ? {prune: true} : {})});
        await refetchShelf();
        dropLocalSub(sub);
        W.showToast(`已删除小标签“${sub}”`, true);
        break;
      } catch (error) {
        if (prune) { W.showToast(`没有删除：${error.message}`, false); break; }
        if (!window.confirm(`${error.message}\n\n是否一并摘除：把题上挂着的这个小标签也一起清掉？`)) break;
        prune = true;
      }
    }
    L.subBusy = false; refresh();
  }
  // 词表改动已落盘：把页面里缓存的队列与当前选择里的旧名同步掉（不整块重载页面）。
  function migrateSubLocal(from, to) {
    for (const entry of L.data?.items || []) {
      if (Array.isArray(entry.subs) && entry.subs.includes(from)) entry.subs = entry.subs.map((sub) => sub === from ? to : sub);
    }
    if (L.selection?.subs.includes(from)) L.selection = {...L.selection, subs: L.selection.subs.map((sub) => sub === from ? to : sub)};
  }
  function dropLocalSub(sub) {
    for (const entry of L.data?.items || []) {
      if (Array.isArray(entry.subs)) entry.subs = entry.subs.filter((item) => item !== sub);
    }
    if (L.selection) L.selection = {...L.selection, subs: L.selection.subs.filter((item) => item !== sub)};
  }

  /* ---------------- 共用的章节 → 标签选择（题卡与原卷题） ---------------- */
  const COMPREHENSIVE_LESSON_ID = "cx-comprehensive";
  function chapterKey(lid) { return `${bookOf(lid)}:${chapterOf(lid)}`; }
  function createPicker(host, {id, onChange, onBusy}) {
    const ui = window.Workbench;
    let lessons = [], choices = new Map(), disabled = true, creating = false;
    const field = (name, node) => {
      const label = ui.el("label", "tag-picker-field", name);
      label.htmlFor = node.id; host.append(label, node);
    };
    host.classList.add("tag-picker");
    const chapter = ui.el("select"); chapter.id = `${id}-chapter`; field("1. 选择章节或知识范围", chapter);
    const search = ui.el("input"); search.type = "search"; search.id = `${id}-search`;
    search.placeholder = "搜索当前范围的标签"; search.autocomplete = "off"; field("搜索标签", search);
    const topics = ui.el("select"); topics.id = `${id}-topics`; topics.size = 6; field("2. 选择标签", topics);
    const note = ui.el("p", "muted-text"); note.setAttribute("role", "status"); host.append(note);
    const details = ui.el("details", "tag-picker-create");
    details.append(ui.el("summary", "", "没有合适的？新建标签"));
    const lesson = ui.el("select"); lesson.id = `${id}-new-lesson`;
    const lessonLabel = ui.el("label", "tag-picker-field", "所属课时"); lessonLabel.htmlFor = lesson.id;
    const name = ui.el("input"); name.id = `${id}-new-name`; name.maxLength = 60; name.autocomplete = "off";
    name.placeholder = "例如：利用导数比较大小";
    const nameLabel = ui.el("label", "tag-picker-field", "标签名称"); nameLabel.htmlFor = name.id;
    const add = ui.el("button", "capsule secondary", "创建并选用"); add.type = "button";
    const result = ui.el("p", "muted-text"); result.setAttribute("role", "status");
    details.append(lessonLabel, lesson, nameLabel, name, add, result); host.append(details);
    const comprehensive = () => chapter.value === chapterKey(COMPREHENSIVE_LESSON_ID);
    const inChapter = () => lessons.filter(row => chapterKey(row.lesson_id) === chapter.value);
    const choice = () => choices.get(topics.value) || null;
    function updateDisabled() {
      const busy = disabled || creating;
      chapter.disabled = busy;
      search.disabled = topics.disabled = busy || !chapter.value;
      lesson.disabled = name.disabled = busy || !chapter.value;
      add.disabled = busy || !lesson.value || !name.value.trim();
      add.textContent = creating ? "正在创建…" : "创建并选用";
    }
    function paintTopics(pick) {
      const query = search.value.trim().toLocaleLowerCase();
      choices = new Map(); topics.replaceChildren();
      for (const row of inChapter()) {
        const group = ui.el("optgroup"); group.label = shelfLessonLabel(row);
        for (const tag of row.topics) {
          if (query && !`${tag.topic} ${group.label}`.toLocaleLowerCase().includes(query)) continue;
          const value = JSON.stringify([row.lesson_id, tag.topic]);
          choices.set(value, {lesson_id: row.lesson_id, topic: tag.topic});
          group.append(new Option(tag.topic, value));
        }
        if (group.children.length) topics.append(group);
      }
      topics.value = pick ? JSON.stringify([pick.lesson_id, pick.topic]) : "";
      note.textContent = !chapter.value ? "先选择章节或综合／拓展知识，再选择标签。" : comprehensive()
        ? (choices.size ? `可选 ${choices.size} 个综合／拓展标签，不限定教材。` : "没有匹配的标签，可直接新建，不需要选择教材或课时。")
        : choices.size ? `本章可选 ${choices.size} 个标签，按课时分组。` : "没有匹配的标签，可换个关键词或新建标签。";
      updateDisabled(); onChange();
    }
    function paintLessons(pick) {
      lesson.replaceChildren(new Option("请选择本章课时", ""), ...inChapter().map(row => new Option(shelfLessonLabel(row), row.lesson_id)));
      lessonLabel.hidden = lesson.hidden = comprehensive();
      lesson.value = comprehensive() ? COMPREHENSIVE_LESSON_ID : pick?.lesson_id || "";
      name.placeholder = comprehensive() ? "例如：权方和不等式、柯西不等式" : "例如：利用导数比较大小";
    }
    chapter.onchange = () => {
      search.value = ""; details.open = false; name.value = ""; result.textContent = "";
      paintLessons(); paintTopics();
      if (comprehensive() && !choices.size) { details.open = true; name.focus(); }
    };
    search.oninput = () => paintTopics(choice());
    topics.onchange = () => { if (choice()) lesson.value = choice().lesson_id; updateDisabled(); onChange(); };
    lesson.onchange = name.oninput = updateDisabled;
    name.onkeydown = (event) => {
      if (event.key === "Enter") { event.preventDefault(); event.stopPropagation(); if (!event.isComposing) add.click(); }
    };
    add.onclick = async () => {
      if (add.disabled) return;
      const target = lessons.find(row => row.lesson_id === lesson.value), topic = name.value.trim();
      if (!target || chapterKey(target.lesson_id) !== chapter.value) return;
      if (target.topics.some(row => row.topic === topic)) {
        result.textContent = "这个课时已有同名标签，请直接选择。"; return;
      }
      creating = true; updateDisabled(); onBusy(true); result.textContent = "正在创建标签…";
      try {
        const response = await fetch(ui.api("label/topics"), {method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({lesson_id: target.lesson_id, topic})});
        const body = await response.json().catch(() => null);
        if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
        target.topics.push({topic, subs: []});
        L.lessons = null; L.data = null; // 下次进入标签本重新读取新增的词表项。
        search.value = ""; paintTopics({lesson_id: target.lesson_id, topic});
        name.value = ""; details.open = false;
        note.textContent = `已新建并选中“${topic}”，保存后应用到本题。`;
        result.textContent = "";
      } catch (error) {
        result.textContent = `没有创建：${error.message}。输入已保留，可重试。`;
      } finally {
        creating = false; updateDisabled(); onBusy(false);
        if (!details.open) topics.focus();
      }
    };
    updateDisabled();
    return {
      choice,
      setDisabled(value) { disabled = value; updateDisabled(); },
      setLessons(rows, pick) {
        lessons = shelfFiltered(rows, {});
        if (!lessons.some(row => row.lesson_id === COMPREHENSIVE_LESSON_ID)) {
          lessons.push({lesson_id: COMPREHENSIVE_LESSON_ID, section: "", title: "综合／拓展知识", topics: []});
        }
        const general = chapterKey(COMPREHENSIVE_LESSON_ID);
        const chapters = [...new Set([general, ...lessons.map(row => chapterKey(row.lesson_id))])];
        chapter.replaceChildren(new Option("请选择章节或知识范围", ""), ...chapters.map(key => {
          if (key === general) return new Option("综合／拓展知识（不限定教材）", key);
          const [prefix, number] = key.split(":");
          const title = (ui.books || []).find(book => book.id === BOOK_ID_OF_PREFIX[prefix])?.chapters.find(row => String(row.n) === number)?.title;
          const label = number === "gz" ? (prefix === "cx" ? "综合分类" : "其他") : `第 ${number} 章${title ? ` ${title}` : ""}`;
          return new Option(`${BOOK_SHORT_OF_PREFIX[prefix] || prefix} · ${label}`, key);
        }));
        chapter.value = pick?.lesson_id ? chapterKey(pick.lesson_id) : "";
        search.value = ""; name.value = ""; details.open = false; result.textContent = "";
        paintLessons(pick); paintTopics(pick);
      },
      focus() { chapter.focus(); },
    };
  }

  /* ---------------- 就地修改单题（题卡“修改标签”弹层，不含小标签） ---------------- */
  function changed(entry, choice) {
    if (!choice) return false;
    if (entry?.current?.lesson_id !== choice.lesson_id || entry?.current?.topic !== choice.topic) return true;
    return !sameSubs(Array.isArray(choice.subs) ? choice.subs : [], entrySubs(entry));
  }
  // 选区 → POST /api/label 的请求体；subs 不是数组（题卡弹层没有小标签选择）时不带这个字段，行为与旧版一致。
  function labelBody(id, choice) {
    const body = {id, lesson_id: choice.lesson_id, topic: choice.topic};
    if (Array.isArray(choice.subs)) body.subs = choice.subs;
    return body;
  }
  async function writeLabel(id, choice) {
    const response = await fetch(W.api("label"), {method: "POST", headers: {"Content-Type": "application/json"}, cache: "no-store",
                                                   body: JSON.stringify(labelBody(id, choice))});
    const body = await response.json().catch(() => null);
    if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
    return body;
  }
  function saved(id, choice, body) {
    const subs = Array.isArray(choice.subs) && choice.subs.length ? ` · ${choice.subs.join("、")}` : "";
    const message = `已修改 ${id} · ${choice.topic}${subs}`;
    if (body.warnings?.length) window.alert(`${message}\n\n标签已保存，页面更新未完成：\n${body.warnings.join("\n")}`);
    // ponytail: 服务端重建全部相关快照，沿用删除操作的重载与提示，避免前端缓存漏更新。
    try { sessionStorage.setItem("workbench.changeNotice", JSON.stringify({message})); } catch (_) { W.showToast(message, true); }
    location.reload();
  }
  let editToken = 0;
  async function edit(id) {
    W = window.Workbench;
    const dialog = $("label-editor");
    if (dialog.open) return;
    const token = ++editToken;
    const status = $("label-editor-status"), host = $("label-editor-picker");
    const saveButton = $("label-editor-save"), cancel = $("label-editor-cancel");
    let entry = null, saving = false;
    host.replaceChildren();
    const updateSave = () => { saveButton.disabled = saving || !changed(entry, picker.choice()); };
    const picker = createPicker(host, {id: "label-editor", onChange: updateSave,
      onBusy(value) { saving = value; cancel.disabled = value; updateSave(); }});
    $("label-editor-title").textContent = `修改标签 · ${id}`;
    $("label-editor-current").textContent = "正在载入当前标签…";
    status.textContent = "正在载入可选标签…"; status.className = "muted-text";
    saveButton.disabled = true;
    cancel.disabled = false; saveButton.textContent = "保存修改";
    cancel.onclick = () => { if (!saving) dialog.close(); };
    dialog.oncancel = (event) => { if (saving) event.preventDefault(); };
    $("label-editor-form").onsubmit = async (event) => {
      event.preventDefault();
      const choice = picker.choice();
      if (saving || !changed(entry, choice)) return;
      saving = true; picker.setDisabled(true); cancel.disabled = saveButton.disabled = true;
      dialog.setAttribute("aria-busy", "true"); saveButton.textContent = "正在保存…";
      status.textContent = "正在保存修改…"; status.className = "muted-text";
      try {
        const body = await writeLabel(id, choice);
        dialog.close(); saved(id, choice, body);
      } catch (error) {
        status.textContent = `没有保存：${error.message}。可重试或取消。`; status.className = "error";
      } finally {
        saving = false; picker.setDisabled(false); cancel.disabled = false;
        dialog.removeAttribute("aria-busy"); saveButton.textContent = "保存修改"; updateSave();
      }
    };
    dialog.showModal();
    try {
      if (!W.served()) throw new Error("请通过工作台服务打开");
      const response = await fetch(W.api(`label/item?id=${encodeURIComponent(id)}`), {cache: "no-store"});
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      if (!dialog.open || token !== editToken) return;
      entry = body.data.items.find((item) => item.id === id);
      if (!entry) throw new Error("这道题目不在当前题库中");
      const lessons = body.data.lessons || {};
      $("label-editor-current").textContent = entry.current?.topic
        ? `当前：${entry.current.topic} · ${lessonLabel(entry.current.lesson_id, lessons)} · ${BY[entry.current.by] || "来源未注明"}`
        : "当前未标注，agent 待处理；也可在此直接设置。";
      picker.setLessons(Object.entries(lessons).map(([lesson_id, lesson]) => ({...lesson, lesson_id})), entry.current);
      picker.setDisabled(false); status.textContent = ""; picker.focus();
    } catch (error) {
      if (!dialog.open || token !== editToken) return;
      $("label-editor-current").textContent = "标签暂时无法载入。";
      status.textContent = `无法载入：${error.message}。关闭后可重试。`; status.className = "error";
    }
  }

  /* ---------------- 入口 ---------------- */
  function render(route) {
    W = window.Workbench;
    const rawScope = normScope(route.scope);
    L.tab = tabFor(rawScope, readTab());
    document.title = L.tab === "subs" ? "小标签词表 · 教学工作台" : "标签本 · 教学工作台";
    if (L.tab === "subs") {
      if (!L.lessons && !L.shelfLoading) loadShelf();
      else { renderChrome(); renderStage(); }
      return;
    }
    const scope = SCOPES.some(([key]) => key === rawScope) ? rawScope : readScope();
    if (scope !== L.scope || (!L.data && !L.loading)) load(scope);
    else { renderChrome(); renderStage(); }
  }
  document.addEventListener("keydown", onKey);
  window.Label = {render, edit, createPicker};
  // 测试探针（只读）：让冒烟测试判定 add/更名按钮的禁用推导，不暴露写入通道。
  window.__wbLabelState = () => ({tab: L.tab, shelfSel: L.shelfSel, subBusy: L.subBusy, shelfAdding: L.shelfAdding,
    query: L.shelfQuery, chapter: L.shelfChapter, onlyTagged: L.shelfOnlyTagged, book: L.shelfBook});
})();
