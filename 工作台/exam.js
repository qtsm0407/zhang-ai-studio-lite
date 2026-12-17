"use strict";
/* 考试：侧栏“考试”（全部考试，周考、月考、期中考、期末考及其下各次考试）、考次分组里的“试卷分析”行与试卷分析页。
   考次首页（#exam/<考次>，题型分组列表，右侧“入选 n · 池 N”）、题页（#exam/<考次>/<题号>，原卷题卡 + 已入选 + 候选池）、
   整卷总览页（#exam/<考次>/全部，一滚到底：每题题卡 + 已入选 + 待复核 + “全部候选”折叠行，吸顶题号导航，j/k/e/Enter/Esc 快捷键）、
   待复核清单页（冲突可通过 #exam/<考次>/冲突 直达，同页读原卷与候选并裁决）、反馈页（#exam/<考次>/反馈，集中补原因与查看处理回执）。
   数据来自 workspace.py index 经 qb exam list / show 导出的快照（工作台/考试/）；
   题池的确认、排除、恢复与打星经服务端 qb exam decide 写回，页面不直接写考试或题库文件。 */
(function () {
  const R = window.WorkspaceRender;
  const $ = (id) => document.getElementById(id);
  const collator = new Intl.Collator("zh-CN", {numeric: true});
  const SCHEMA = "workbench-exam/v0.1";
  const PAGE = 8;
  const BY = {rule: "规则标注", agent: "AI 标注", knn: "相似度标注", teacher: "教师修改", source: "原书"};
  const LEVEL = {基础: 0, 中档: 1, 较难: 2, 压轴: 2};
  const CHEVRON = ["m6 3.5 4.5 4.5L6 12.5"];
  // 左栏“题目”筛选：与资料库的“类型”同一种列表，窄屏改为工具栏胶囊。
  const FILTERS = [
    {key: "", label: "全部题目", icon: ["icon-gray", '<rect x="2.5" y="2.5" width="4.5" height="4.5" rx="1.2"/><rect x="9" y="2.5" width="4.5" height="4.5" rx="1.2"/><rect x="2.5" y="9" width="4.5" height="4.5" rx="1.2"/><rect x="9" y="9" width="4.5" height="4.5" rx="1.2"/>'], test: () => true},
    {key: "shortage", label: "题池不足", icon: ["icon-orange", '<path d="M8 2.6 14 13H2z"/><path d="M8 6.6v3M8 11.3v.2"/>'], test: (item) => Boolean(item.pool?.shortage)},
    {key: "unconfirmed", label: "自动标注", icon: ["icon-purple", '<path d="M2.5 3.5h5.2l5.8 5.8-4.2 4.2-5.8-5.8z"/><circle class="solid" cx="5.6" cy="6.6" r="1.1"/>'], test: (item) => ["agent", "rule", "knn"].includes(item.topic_by)},
    {key: "unmatched", label: "未匹配", icon: ["icon-gray", '<circle cx="8" cy="8" r="5.3"/><path d="M6.1 6.5a2 2 0 1 1 2.8 1.8c-.6.3-.9.8-.9 1.3v.4M8 11.7v.2"/>'], test: (item) => item.topic_state === "unmatched"},
  ];
  let W = null;
  let directory = null, directoryError = "", directoryRequest = null;
  const snapshots = new Map(), pending = new Map();
  // page：list（考次首页）/ item（题页）/ review（待复核清单页）/ label-review（AI 标签审核页）/ all（整卷总览页）/ feedback（集中原因页）。
  // excludedOpen/allShown/restOpen 按题号成 Map：题页只看当前题那条（与原先单值语义一致），整卷页每题各一条互不影响。
  // groupOpen 按大题 key（多问解答题的展开状态），逐题列表重建时不丢。
  const V = {name: null, snap: null, filter: "", token: 0, tocIndex: -1, jumpY: -1, spyFrame: 0,
             page: "list", item: null, focus: null, located: null, scrollLocated: false, cards: new Map(),
             excludedOpen: new Map(), allShown: new Map(), restOpen: new Map(), groupOpen: new Map(),
             allIndex: -1, allBuild: 0, allObserver: null, allVisible: new Set()};
  // 按题的折叠/分页状态读写：题页的“当前题”与整卷页的每一题都经同一组入口。
  function allShownOf(item) { return V.allShown.get(item.id) || PAGE; }
  function setAllShown(item, value) { V.allShown.set(item.id, value); }
  function excludedOpenOf(item) { return V.excludedOpen.get(item.id) === true; }
  function setExcludedOpen(item, open) { V.excludedOpen.set(item.id, open); }
  function restOpenOf(item) { return V.restOpen.get(item.id) === true; }
  function setRestOpen(item, open) { V.restOpen.set(item.id, open); }
  let tip = null;

  /* ---------------- 数据 ---------------- */
  function loadDirectory() {
    if (!directoryRequest) {
      directoryRequest = fetch("考试/目录.json", {cache: "no-store"})
        .then((response) => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
        .then((data) => { directory = {...data, exams: Array.isArray(data?.exams) ? data.exams : []}; return directory; })
        .catch((error) => {
          directoryError = location.protocol === "file:" ? "试卷分析需要通过本地服务打开：双击“打开工作台.command”。"
            : `考试快照无法载入（${error.message}）。请运行 python3 workspace.py index。`;
          return null;
        });
    }
    return directoryRequest;
  }
  function entries() { return directory ? directory.exams : null; }
  function entryFor(name) {
    const key = W.sessionKey(name);
    return directory?.exams.find((exam) => exam.exam === name) || directory?.exams.find((exam) => W.sessionKey(exam.exam) === key) || null;
  }
  function loadSnapshot(entry) {
    if (snapshots.has(entry.exam)) return Promise.resolve(snapshots.get(entry.exam));
    if (!pending.has(entry.exam)) {
      pending.set(entry.exam, fetch("考试/" + encodeURIComponent(entry.file), {cache: "no-store"})
        .then((response) => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
        .then((snap) => {
          if (snap?.schema !== SCHEMA || !snap.exam || !Array.isArray(snap.exam.items)) throw new Error("快照格式无效");
          snap.bank_items = snap.bank_items || {};
          snapshots.set(entry.exam, snap);
          return snap;
        })
        .finally(() => pending.delete(entry.exam)));
    }
    return pending.get(entry.exam);
  }
  const cardKey = (itemId, candId) => JSON.stringify([itemId, candId]);

  /* ---------------- 格式 ---------------- */
  function scopeText(scope) { return Array.isArray(scope) && scope.length ? scope.join("、") : ""; }
  function dateText(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    return match ? `${Number(match[2])}月${Number(match[3])}日` : "";
  }
  function number(value) { return typeof value === "number" && Number.isFinite(value); }
  function scoreText(value) { return Number.isInteger(value) ? String(value) : String(Math.round(value * 10) / 10); }
  function percent(rate) { return `${Math.round(rate * 100)}%`; }
  function sumFull(items) { return items.reduce((sum, item) => sum + (number(item.full) ? item.full : 0), 0); }
  function shortLabel(item) {
    const match = /第\s*(\d+)\s*题(?:\s*第\s*(\(\s*\d+\s*\))\s*问)?/.exec(item.label || "");
    return match ? match[1] + (match[2] ? match[2].replace(/\s+/g, "") : "") : item.id;
  }
  // 分组已写明题型，行标题只写题号：“第 5 题”“第 15 题 第(1)问”。
  function itemTitle(item) {
    const match = /第\s*(\d+)\s*题(?:\s*第\s*(\(\s*\d+\s*\))\s*问)?/.exec(item.label || "");
    return match ? `第 ${match[1]} 题` + (match[2] ? ` 第${match[2].replace(/\s+/g, "")}问` : "") : item.label || item.id;
  }
  function partLabel(item) {
    const explicit = String(item.part_group || "").match(/^[（(]\s*\d+\s*[）)]$/);
    if (explicit) return explicit[0].replace(/[（）]/g, (char) => char === "（" ? "(" : ")").replace(/\s+/g, "");
    const match = /第\s*([（(]\s*\d+\s*[）)])/.exec(item.label || "");
    return match ? match[1].replace(/[（）]/g, (char) => char === "（" ? "(" : ")").replace(/\s+/g, "") : "";
  }
  // 显示层按顶层小问合并嵌套标签：第(1)(i)/(ii) 都属于第(1)问；底层题池仍保留原小题粒度。
  function displayParts(group, items = group.items) {
    const parts = [], byNo = new Map();
    for (const [index, item] of (items || []).entries()) {
      const no = partLabel(item) || `(${index + 1})`;
      let part = byNo.get(no);
      if (!part) { part = {no, items: []}; byNo.set(no, part); parts.push(part); }
      part.items.push(item);
    }
    return parts;
  }

  /* ---------------- 整题分组（纯视图层）：解答题小问 item.parent → 大题。
     数据、题池、决定、反馈与小题分全部保持小问粒度；只有逐题列表、整卷总览和题页切换条按大题合并显示。
     groupIndex 按当前快照的 items 数组建一次缓存，数组更换（重新载入/新快照）即失效重算。 */
  let groupCache = null;
  function questionGroups(items) {
    const groups = [], byKey = new Map();
    for (const item of items || []) {
      const key = item.parent || item.id;
      let group = byKey.get(key);
      if (!group) { group = {key, type: item.type || "题型未定", items: [], summary: null}; byKey.set(key, group); groups.push(group); }
      if (item.container) { group.summary = item; continue; }
      group.items.push(item);
    }
    return groups;
  }
  function groupIndex() {
    const items = V.snap?.exam.items || [];
    if (!groupCache || groupCache.items !== items) {
      groupCache = {items, keyOf: new Map(), byKey: new Map()};
      for (const group of questionGroups(items)) {
        groupCache.byKey.set(group.key, group);
        for (const item of group.items) groupCache.keyOf.set(item.id, group.key);
      }
    }
    return groupCache;
  }
  function groupKeyOf(itemId) {
    const index = groupIndex();
    return index.keyOf.get(itemId) || itemId;
  }
  function groupOf(itemId) {
    const index = groupIndex();
    return index.byKey.get(index.keyOf.get(itemId) || itemId) || null;
  }
  function allGroups() { return questionGroups(V.snap?.exam.items || []); }
  // 大题号取首问的题号（“第 15 题”）；小问号一律用组内序号“(1)(2)…”——原卷标签带 (i)(ii) 层级的
  // （如第 19 题）partLabel 正则摘不出，逐问走旧正则还会把各问徽标都渲染成重复的大题号。
  function bigNo(group) {
    const match = /第\s*(\d+)\s*题/.exec(group.items[0]?.label || "");
    return match ? match[1] : group.key;
  }
  function groupTitle(group) { return `第 ${bigNo(group)} 题`; }
  function partNo(group, item) {
    return displayParts(group).find((part) => part.items.includes(item))?.no || `(${group.items.indexOf(item) + 1})`;
  }
  function leafPartNo(group, item) {
    const match = /第\s*[（(]\s*\d+\s*[）)]\s*[（(]\s*([^（）()]+?)\s*[）)]\s*问/.exec(item.label || "");
    return match ? `(${match[1]})` : partNo(group, item);
  }
  function partChips(items) {
    const chips = W.el("span", "q-chips exam-item-chips");
    const total = sumFull(items);
    chips.append(W.el("span", "q-chip", total ? `${scoreText(total)} 分` : "分值未定"));
    const levels = [...new Set(items.map((item) => item.difficulty).filter(Boolean))];
    if (levels.length === 1) chips.append(difficultyChip(items[0]));
    else if (levels.length > 1) chips.append(W.el("span", "q-chip", "难度不一"));
    const seen = new Set();
    for (const item of items) {
      if (item.topic && !seen.has(item.topic)) { seen.add(item.topic); chips.append(topicChip(item, false)); }
      else if (!item.topic && item.topic_state === "unmatched") chips.append(W.el("span", "q-chip", "未匹配探究点"));
      else if (!item.topic) chips.append(W.el("span", "q-chip warn", "探究点未定"));
      for (const chip of subChips(item.subs)) if (!seen.has(`sub:${chip.textContent}`)) { seen.add(`sub:${chip.textContent}`); chips.append(chip); }
    }
    return chips;
  }
  // 大题合计 chips：合计分值 + 顶层小问“(n)”及其探究点；嵌套小问只占一个顶层号。
  function groupChips(group) {
    const chips = W.el("span", "q-chips exam-item-chips");
    const total = sumFull(group.items);
    const full = W.el("span", "q-chip", total ? `${scoreText(total)} 分` : "分值未定");
    full.title = "本大题各问分值合计";
    chips.append(full);
    for (const part of displayParts(group)) {
      chips.append(W.el("span", "exam-part-tick", part.no));
      for (const chip of [...partChips(part.items).children].slice(1)) chips.append(chip);
    }
    return chips;
  }
  function partFigures(items) {
    const box = W.el("span", "exam-figures");
    const chosen = metric(String(items.reduce((sum, item) => sum + selectedCount(item), 0)), "入选");
    const shortage = items.some((item) => item.pool?.shortage);
    const pool = metric(String(items.reduce((sum, item) => sum + (item.pool?.usable ?? 0), 0)), shortage ? "题池不足" : "题池",
                        "exam-pool" + (shortage ? " is-short" : ""));
    box.append(chosen, pool);
    return box;
  }
  // 大题合计指标：入选与各问题池按小问求和（各问各自的实测得分率不合并，故不显示 measured）。
  function groupFigures(group) {
    const box = W.el("span", "exam-figures");
    const stale = group.items.some((item) => item._stale);
    const short = group.items.some((item) => item.pool?.shortage);
    const chosen = metric(stale ? "待刷新" : String(group.items.reduce((sum, item) => sum + selectedCount(item), 0)), "入选");
    chosen.title = "本大题各问入选合计";
    const pool = metric(stale ? "待刷新" : String(group.items.reduce((sum, item) => sum + (item.pool?.usable ?? 0), 0)),
                        short ? "题池不足" : "题池", "exam-pool" + (short ? " is-short" : ""));
    pool.title = "本大题各问题池可用合计";
    box.append(chosen, pool);
    return box;
  }
  function html(className, latex, base) {
    const node = W.el("div", className);
    node.innerHTML = R.latexToHtml(latex, base);
    return node;
  }

  /* ---------------- 进度 ---------------- */
  // 服务器上没有私有根，qb 只给出 pool/stats；本机进度未知时显示“–”而不是“未完成”。
  function stageRows(exam, stages) {
    const s = stages || {};
    const has = (key) => s[key] !== undefined && s[key] !== null;
    const rows = [
      ["已登记", has("registered") ? Boolean(s.registered) : (exam.public === false ? null : true)],
      ["已建题池", Boolean(s.pool)],
      ["已录答题卡", has("answers") ? Boolean(s.answers || s.stats) : (s.stats ? true : null)],
      ["已出卷", has("rendered") ? Boolean(s.rendered) : null],
    ];
    if ("checked" in s) rows.push(s.checked === true ? ["核对通过", true] : s.checked === false ? ["核对未通过", "fail"] : ["未核对", false]);
    else rows.push(["qb check", null]);
    return rows;
  }
  function stageItems(exam, stages) {
    return stageRows(exam, stages).map(([label, state]) => {
      const kind = state === true ? "done" : state === "fail" ? "fail" : state === false ? "todo" : "unknown";
      const li = W.el("li", `stage is-${kind}`);
      const paths = {done: ["m4 8.4 2.6 2.6L12 5.4"], fail: ["M8 4.5v4.2", "M8 11.2v.3"], todo: [], unknown: ["M5.5 8h5"]}[kind];
      const glyph = W.glyph("stage-glyph", paths);
      if (kind === "todo") W.svgNode("circle", {cx: 8, cy: 8, r: 4}, glyph);
      li.append(glyph, W.el("span", "", label));
      li.append(W.el("span", "sr-only", {done: "：已完成", fail: "", todo: "：未完成", unknown: "：本机进度不可见"}[kind]));
      if (kind === "unknown") li.title = "服务器上没有本机进度";
      return li;
    });
  }

  /* ---------------- 侧栏：全部考试 → 考试类别 → 各次考试 ---------------- */
  // 考次 = 资料里出现的考次（讲评课件、试卷原件）并上 qb 登记过的考次；同一考次两边写法不同时按 sessionKey 归并。
  function sessions() {
    const map = new Map();
    const add = (key, entry) => {
      if (!map.has(key)) map.set(key, {key, name: key, level: W.examLevel(key), entry: null, files: 0});
      const session = map.get(key);
      if (entry) { session.entry = entry; session.name = entry.exam; }
      return session;
    };
    for (const item of W.examItems()) add(W.sessionOf(item)).files++;
    for (const entry of directory?.exams || []) add(W.sessionKey(entry.exam), entry);
    return [...map.values()].sort((a, b) => W.levelRank(a.level) - W.levelRank(b.level) || collator.compare(a.key, b.key));
  }
  function buildNav() {
    const container = $("nav-exams");
    if (!container) return;
    const all = sessions();
    const levels = [...W.examLevels, ...new Set(all.map((session) => session.level).filter((level) => !W.examLevels.includes(level)))];
    const rows = [W.navItem({href: "#/exams", label: "全部考试", count: all.length, icon: W.appIcon("exams"), route: "exams"})];
    for (const level of levels) {
      const list = all.filter((session) => session.level === level);
      const row = W.navItem({href: `#/exams/${encodeURIComponent(level)}`, label: level, count: list.length || undefined, icon: W.letterIcon(level), route: `exams/${level}`});
      if (!list.length) { row.classList.add("is-empty"); rows.push(row); continue; }
      const children = list.map((session) => W.navItem({href: `#/exam/${encodeURIComponent(session.name)}`, label: session.name, level: 1,
                                                       route: `exam/${session.name}`, parent: `exams/${level}`,
                                                       title: session.entry?.file ? `${session.name} 试卷分析` : `${session.name} 资料`}));
      rows.push(W.navTree({key: `考试:${level}`, open: true, row, children}));
    }
    container.replaceChildren(...rows);
    W.markCurrent(W.currentRoute().key);
  }
  // 考次分组里的“试卷分析”一行：与资料行同一版式，第二行是进度胶囊，右侧是日期与题池状况。
  function analysisRow(entry) {
    const li = W.el("li", "file-row analysis-row");
    const main = W.el("div", "file-main");
    const title = W.el(entry.file ? "a" : "span", "resource-title", `${entry.exam} 试卷分析`);
    if (entry.file) title.href = `#/exam/${encodeURIComponent(entry.exam)}`;
    const facts = [scopeText(entry.scope) && `范围 ${scopeText(entry.scope)}`, entry.full_total ? `满分 ${entry.full_total}` : "满分待定", `${entry.items ?? 0} 题`];
    const meta = W.el("div", "resource-meta");
    meta.append(W.el("span", "resource-path", facts.filter(Boolean).join(" · ")));
    const stages = W.el("ol", "stages is-compact"); stages.setAttribute("aria-label", "进度");
    stages.append(...stageItems(entry, entry.stages));
    main.append(title, meta, stages);
    const info = W.el("div", "file-info");
    info.append(W.el("span", "file-date" + (entry.date ? "" : " is-missing"), dateText(entry.date) || "日期未登记"));
    const pool = !entry.file ? (entry.error ? "快照未生成" : "题池尚未发布") : entry.shortage ? `题池不足 ${entry.shortage} 题` : `题池无缺 · 已确认 ${entry.confirmed || 0} 道`;
    info.append(W.el("span", "file-sub" + (entry.shortage || entry.error ? " is-warn" : ""), pool));
    const actions = W.el("div", "file-actions");
    if (entry.file) {
      const open = W.el("a", "capsule", "查看"); open.href = title.href;
      open.setAttribute("aria-label", `查看 ${entry.exam} 试卷分析`); actions.append(open);
    } else actions.append(W.el("span", "capsule muted", "未发布"));
    li.append(W.fileIcon("exam", "试卷"), main, info, actions);
    return li;
  }

  /* ---------------- 试卷分析页：页头 ---------------- */
  function showMessage(title, text, action) {
    teardownAll();
    $("exam-stats").hidden = true;
    $("exam-groups").replaceChildren();
    $("exam-groups").hidden = false;
    RV.active = false;
    const entry = $("exam-review-entry");
    if (entry) entry.hidden = true;
    const labelReview = $("exam-label-review");
    if (labelReview) labelReview.hidden = true;
    const labelReviewEntry = $("exam-label-review-entry");
    if (labelReviewEntry) labelReviewEntry.hidden = true;
    const switcher = $("exam-view-switch");
    if (switcher) switcher.hidden = true;
    $("exam-count").textContent = "";
    $("view-exam").classList.remove("has-toc", "has-filters");
    $("exam-empty").hidden = false;
    $("exam-empty-title").textContent = title;
    $("exam-empty-text").textContent = text;
    $("exam-empty-action").hidden = action === false;
  }
  function renderHeader() {
    const exam = V.snap.exam, summary = exam.summary || {};
    const level = W.examLevel(W.sessionKey(exam.exam));
    $("exam-eyebrow").textContent = [level === "其他考试" ? "考试" : `考试 · ${level}`, dateText(exam.date)].filter(Boolean).join(" · ");
    $("exam-title").textContent = `${exam.exam} 试卷分析`;
    const leafItems = exam.items.filter((item) => !item.container);
    const items = leafItems.length;
    const facts = [scopeText(exam.scope) && `范围 ${scopeText(exam.scope)}`,
                   exam.full_total ? `满分 ${exam.full_total} 分 · ${items} 题` : `满分待定 · 已登记 ${items} 题共 ${scoreText(sumFull(leafItems))} 分`,
                   `同类题候选 ${summary.candidates ?? 0} 道`];
    $("exam-lead").textContent = facts.filter(Boolean).join(" · ");
    const entry = entryFor(exam.exam) || {public: true};
    $("exam-stages").replaceChildren(...stageItems(entry, summary.stages || entry.stages));
    $("exam-note").hidden = !exam.note;
    $("exam-note").textContent = exam.note || "";
    renderStale(summary.pool_stale);
    paintViewSwitch();
  }

  /* ---------------- 考次首页：左栏筛选与试卷结构 ---------------- */
  function filterIcon([tone, paths]) {
    const span = W.el("span", `app-icon ${tone}`);
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = `<svg viewBox="0 0 16 16">${paths}</svg>`;
    return span;
  }
  function renderFilters() {
    const items = (V.snap?.exam.items || []).filter((item) => !item.container);
    const pick = (key) => { if (V.filter === key) return; V.filter = key; renderList(); };
    const counted = FILTERS.map((filter) => ({...filter, count: items.filter(filter.test).length}));
    $("exam-filters").replaceChildren(...counted.map((filter) => {
      const button = W.el("button", "kind-item");
      button.type = "button"; button.setAttribute("aria-pressed", String(V.filter === filter.key));
      button.disabled = !filter.count && V.filter !== filter.key;
      const name = W.el("span", "nav-name");
      name.append(filterIcon(filter.icon), W.el("span", "nav-text", filter.label));
      button.append(name, W.el("span", "count", String(filter.count)));
      button.addEventListener("click", () => pick(filter.key));
      return button;
    }));
    $("exam-filter-chips").replaceChildren(...counted.map((filter) => {
      const chip = W.el("button", "chip");
      chip.type = "button"; chip.setAttribute("aria-pressed", String(V.filter === filter.key));
      chip.disabled = !filter.count && V.filter !== filter.key;
      chip.append(W.el("span", "", filter.label), W.el("span", "chip-count", String(filter.count)));
      chip.addEventListener("click", () => pick(filter.key));
      return chip;
    }));
  }
  function tocTargets() {
    const targets = [];
    if (!$("exam-stats").hidden) targets.push($("exam-stats"));
    targets.push(...$("exam-groups").querySelectorAll(":scope > section.group"));
    return targets;
  }
  function renderToc() {
    const targets = tocTargets();
    const show = targets.length > 1;
    $("view-exam").classList.toggle("has-toc", show);
    const list = $("exam-toc-list"), jump = $("exam-jump");
    list.replaceChildren(); jump.replaceChildren();
    V.tocIndex = -1; V.jumpY = -1;
    if (!show) return;
    targets.forEach((target, index) => {
      target.dataset.toc = String(index);
      const label = target.dataset.label, count = target.dataset.count, amount = count ? `${count} ${target.dataset.unit || ""}`.trim() : "";
      const button = W.el("button", "toc-item");
      button.type = "button"; button.dataset.toc = String(index); button.title = label;
      button.setAttribute("aria-label", amount ? `${label}，${amount}` : label);
      button.append(W.el("span", "toc-text", label), W.el("span", "toc-count", count || ""));
      button.addEventListener("click", () => jumpTo(index));
      const row = W.el("li"); row.append(button); list.append(row);
      const option = W.el("option", "", amount ? `${label}（${amount}）` : label);
      option.value = String(index); jump.append(option);
    });
  }
  function toolbarHeight() {
    const toolbar = $("view-exam").querySelector(".toolbar");
    return getComputedStyle(toolbar).position === "sticky" ? toolbar.offsetHeight : 0;
  }
  // 左栏吸顶位置与分组滚动留白都按工具栏实际高度（宽屏没有工具栏为 0），渲染与改窗口大小时量一次。
  function measureToolbar() { $("view-exam").style.setProperty("--toolbar-height", `${toolbarHeight()}px`); }
  function jumpTo(index) {
    const target = tocTargets()[index];
    if (!target) return;
    measureToolbar();
    target.scrollIntoView({block: "start"});
    target.querySelector(".group-header")?.focus({preventScroll: true});
    V.jumpY = window.scrollY;
    markToc(index);
  }
  function markToc(index) {
    if (index === V.tocIndex) return;
    V.tocIndex = index;
    const rail = $("exam-toc");
    for (const button of $("exam-toc-list").querySelectorAll(".toc-item")) {
      if (Number(button.dataset.toc) !== index) { button.removeAttribute("aria-current"); continue; }
      button.setAttribute("aria-current", "true");
      const top = button.offsetTop, bottom = top + button.offsetHeight;
      if (top < rail.scrollTop || bottom > rail.scrollTop + rail.clientHeight) rail.scrollTop = Math.max(0, top - rail.clientHeight / 3);
    }
    if (index >= 0) $("exam-jump").value = String(index);
  }
  function spy() {
    // 与资料库目录相同：当前一组 = 标题已滚到工具栏下沿的最后一组；刚点目录、位置未动时保持所点的一组。
    V.spyFrame = 0;
    const view = $("view-exam");
    if (view.hidden || !view.classList.contains("has-toc")) return;
    if (V.jumpY >= 0 && Math.abs(window.scrollY - V.jumpY) < 2) return;
    V.jumpY = -1;
    const targets = tocTargets();
    if (!targets.length) return;
    const line = toolbarHeight() + 24;
    let index = 0;
    targets.forEach((target, i) => { if (target.getBoundingClientRect().top <= line) index = i; });
    const atBottom = window.scrollY > 0 && window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 4;
    if (atBottom) index = targets.length - 1;
    markToc(index);
  }

  /* ---------------- 考次首页：按题型分组的逐题列表（点行进题页） ---------------- */
  // 题型按在试卷里首次出现的顺序成组（单选、多选、填空、解答），组内保持试卷题号顺序；逐题列表与整卷导航条共用。
  function typeGroups(list) {
    const groups = [];
    for (const item of list) {
      const type = item.type || "题型未定";
      let group = groups.find((entry) => entry.type === type);
      if (!group) groups.push(group = {type, items: []});
      group.items.push(item);
    }
    return groups;
  }
  function renderList() {
    // The list may contain read-only aggregate previews; discard contexts from a prior page.
    V.cards = new Map();
    // 总题容器只用于整题标题；列表行与分值/题池统计仍以叶子小问为准。
    const items = V.snap.exam.items.filter((item) => !item.container);
    const filter = FILTERS.find((entry) => entry.key === V.filter) || FILTERS[0];
    const list = items.filter(filter.test);
    $("view-exam").classList.add("has-filters");
    renderFilters();
    // 默认视图把多问大题合并成一行（只合并展示，进题页仍指各小问）；筛选激活时退回逐问行，针尖对具体小问。
    const merge = !V.filter;
    $("exam-count").textContent = merge ? `${questionGroups(items).length} 题 · 按试卷题号`
                                        : `${filter.label} · ${list.length} / ${items.length} 题`;
    document.title = `${V.snap.exam.exam} 试卷分析 · 教学工作台`;
    // 始终从完整考次分组，筛选只控制子行；这样筛选时仍保留父题总行与上下文。
    const groups = typeGroups(items).map((group) => {
      const visible = group.items.filter(filter.test);
      return visible.length ? {...group, visibleItems: visible} : null;
    }).filter(Boolean);
    const sections = groups.map((group) => {
      const questions = questionGroups(group.items);
      const visibleQuestions = questions.filter((question) => question.items.some(filter.test));
      const amount = V.filter ? visibleQuestions.length : questions.length;
      const section = W.el("section", "group exam-group");
      section.dataset.label = group.type; section.dataset.count = String(amount); section.dataset.unit = "题";
      const header = W.el("h2", "group-header"); header.tabIndex = -1;
      header.append(W.el("span", "group-title", group.type), W.el("span", "group-count", `${amount} 题 · ${scoreText(sumFull(group.items.filter((item) => !item.container)))} 分`));
      const rows = W.el("ul", "grouped exam-items");
      for (const question of visibleQuestions) {
        const visibleItems = question.items.filter(filter.test);
        rows.append(question.items.length > 1 ? groupRow(question, {visibleItems}) : itemRow(question.items[0]));
      }
      section.append(header, rows);
      return section;
    });
    if (!list.length) {
      const empty = W.el("div", "exam-empty-row");
      empty.append(W.el("span", "", V.filter ? `没有${filter.label}的题` : "这次考试还没有登记题目"));
      if (V.filter) {
        const all = W.el("button", "text-button", "显示全部"); all.type = "button";
        all.addEventListener("click", () => { V.filter = ""; renderList(); });
        empty.append(all);
      }
      sections.push(empty);
    }
    const materials = V.filter ? [] : sessionMaterials();
    if (materials.length) sections.push(materialsSection(materials));
    $("exam-groups").replaceChildren(...sections);
    renderToc();
    measureToolbar();
    ensureReviewEntry();
    ensureLabelReviewEntry();
    spy();
  }
  function sessionMaterials() {
    return W.examItems(W.sessionKey(V.snap.exam.exam)).sort((a, b) => W.typeRank(a.type) - W.typeRank(b.type) || collator.compare(a.path, b.path));
  }
  // 这次考试的讲评课件、讲稿与试卷原件，与资料库同一种行，可预览、下载。
  function materialsSection(materials) {
    const section = W.el("section", "group exam-materials");
    section.dataset.label = "本次资料"; section.dataset.count = String(materials.length); section.dataset.unit = "份";
    const header = W.el("h2", "group-header"); header.tabIndex = -1;
    header.append(W.el("span", "group-title", "本次资料"), W.el("span", "group-count", `${materials.length} 份`));
    section.append(header);
    const types = [...new Set(materials.map((item) => item.type))];
    for (const type of types) {
      const block = W.el("div", "kind-block");
      const rows = W.el("ul", "grouped resource-list");
      rows.append(...materials.filter((item) => item.type === type).map((item) => W.fileRow(item, {list: () => materials})));
      if (types.length > 1) {
        const head = W.el("h3", "kind-header");
        head.append(W.typeIcon(type), W.el("span", "", type), W.el("span", "kind-count", `${rows.children.length} 份`));
        block.append(head);
      }
      block.append(rows);
      section.append(block);
    }
    return section;
  }
  function topicChip(item, editable) {
    const source = BY[item.topic_by] || "来源未注明";
    const chip = W.el("span", "q-chip topic" + (editable ? " is-editable" : ""), item.topic);
    const lesson = item.lesson_id ? ` · ${item.lesson_id}` : "";
    chip.title = editable ? `探究点（${source}）${lesson}，点我改标签` : `探究点（${source}）${lesson}`;
    chip.append(W.el("span", "q-chip-note", editable ? `${source} · 点我改标签` : source));
    if (editable) {
      chip.setAttribute("role", "button");
      chip.tabIndex = 0;
      const open = () => openLabelDialog(item);
      chip.addEventListener("click", (event) => { event.preventDefault(); event.stopPropagation(); open(); });
      chip.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); event.stopPropagation(); open(); } });
    }
    return chip;
  }
  function difficultyChip(item) {
    if (!item.difficulty) return W.el("span", "q-chip", "难度未定");
    const chip = W.el("span", `q-chip level-${LEVEL[item.difficulty] ?? 1}`, item.difficulty);
    const source = item.difficulty_source;
    if (source === "实测") { chip.append(W.el("span", "q-chip-note", "实测")); chip.title = "难度按全班得分率实测"; }
    else if (source === "预估") {
      const confirmed = item.difficulty_by === "teacher";
      chip.append(W.el("span", "q-chip-note", confirmed ? "预估" : "预估 · 待确认"));
      chip.title = confirmed ? "预估难度（教师确认）" : "预估难度，待教师确认";
    } else if (source === "压轴") chip.title = "压轴题";
    return chip;
  }
  function itemChips(item, editableTopic) {
    const chips = W.el("span", "q-chips exam-item-chips");
    const full = W.el("span", "q-chip", number(item.full) ? `${scoreText(item.full)} 分` : "分值未定");
    if (item.full_note) { full.append(W.el("span", "q-chip-note", "待核对")); full.title = item.full_note; }
    chips.append(full, difficultyChip(item));
    if (item.topic) chips.append(topicChip(item, editableTopic));
    else if (item.topic_state === "unmatched") {
      // 未匹配探究点：灰色，与「探究点未定」的橙色区分；可编辑时同样进标签弹层。
      const chip = W.el("span", "q-chip" + (editableTopic ? " is-editable" : ""), "未匹配探究点");
      chip.title = "词表里没有合适的探究点：题池用题干相似度兜底候选（需教师确认）" + (editableTopic ? "；点我改标签" : "");
      if (editableTopic) {
        chip.setAttribute("role", "button"); chip.tabIndex = 0;
        const open = () => openLabelDialog(item);
        chip.addEventListener("click", (event) => { event.preventDefault(); event.stopPropagation(); open(); });
        chip.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); event.stopPropagation(); open(); } });
      }
      chips.append(chip);
    } else if (editableTopic) {
      const none = W.el("span", "q-chip warn is-editable", "探究点未定 · 点我补标");
      none.setAttribute("role", "button"); none.tabIndex = 0;
      const open = () => openLabelDialog(item);
      none.addEventListener("click", (event) => { event.preventDefault(); event.stopPropagation(); open(); });
      none.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); event.stopPropagation(); open(); } });
      chips.append(none);
    } else chips.append(W.el("span", "q-chip warn", "探究点未定"));
    chips.append(...subChips(item.subs));
    return chips;
  }
  /* 小标签灰 chip（只读显示）：值来自快照里的 subs，缺省/空数组不是错误，什么都不显示。 */
  function subChips(subs) {
    return (Array.isArray(subs) ? subs : []).filter((sub) => typeof sub === "string" && sub.trim())
      .map((sub) => { const chip = W.el("span", "q-chip sub", sub); chip.title = `小标签：${sub}`; return chip; });
  }
  function metric(value, caption, className) {
    const node = W.el("span", "exam-metric" + (className ? " " + className : ""));
    node.append(W.el("span", "exam-metric-value", value), W.el("span", "exam-metric-caption", caption));
    return node;
  }
  function figures(item) {
    const box = W.el("span", "exam-figures");
    const measured = item.measured;
    if (measured && number(measured.rate)) {
      box.append(metric(percent(measured.rate), "得分率"));
      if (number(measured.discrimination)) {
        box.append(metric(measured.discrimination.toFixed(2), measured.small_sample ? "区分度 · 样本过小" : "区分度", measured.small_sample ? "is-muted" : ""));
      }
    }
    box.append(metric(item._stale ? "待刷新" : String(selectedCount(item)), "入选"));
    box.append(poolCount(item));
    return box;
  }
  function poolCount(item) {
    const pool = item.pool || {};
    return metric(item._stale ? "待刷新" : String(pool.usable ?? 0), pool.shortage ? "题池不足" : "题池", "exam-pool" + (pool.shortage ? " is-short" : ""));
  }
  // 行 = 链接，点行进本题题页；右侧是「入选 n · 池 N」（入选 = 生效 confirmed + added）。
  // overrides.items 用于把一个顶层小问下的嵌套叶子（如 q19-1/q19-2）合成一行，叶子仍按原 id 进入题池。
  function itemRow(item, overrides = {}) {
    const rowItems = overrides.items || [item];
    const linkItem = rowItems[0] || item;
    const li = W.el("li", "exam-item" + (overrides.sub ? " exam-sub-item" : ""));
    const head = W.el("a", "exam-item-head");
    head.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/${encodeURIComponent(linkItem.id)}`;
    head.title = rowItems.length > 1 ? "打开本小问首个叶子题页" : "打开本题的同类题页";
    const label = overrides.badge || shortLabel(linkItem);
    const no = W.el("span", "exam-no" + (label.length > 3 ? " is-long" : ""), label);
    no.setAttribute("aria-hidden", "true");
    const main = W.el("span", "exam-item-main");
    const title = W.el("span", "exam-item-title", overrides.title || itemTitle(linkItem));
    title.title = linkItem.label || linkItem.id;
    main.append(title, rowItems.length > 1 ? partChips(rowItems) : itemChips(linkItem));
    head.append(no, main, rowItems.length > 1 ? partFigures(rowItems) : figures(linkItem), W.glyph("exam-chevron", CHEVRON));
    li.append(head);
    return li;
  }
  /* 多问大题的整题组行：父题总行始终显示，默认展开各顶层小问子行；嵌套小问在同一子行合计。 */
  function groupRow(group, overrides = {}) {
    const li = W.el("li", "exam-item exam-group");
    const head = W.el("button", "exam-item-head exam-group-row");
    head.type = "button";
    head.title = "展开/收起本大题各小问；收起后显示三问已收录题预览";
    const no = W.el("span", "exam-no", bigNo(group));
    no.setAttribute("aria-hidden", "true");
    const main = W.el("span", "exam-item-main");
    const title = W.el("span", "exam-item-title", groupTitle(group));
    const parts = displayParts(group);
    title.title = `${groupTitle(group)}，共 ${parts.length} 问`;
    main.append(title, groupChips(group));
    head.append(no, main, groupFigures(group), W.glyph("exam-chevron", CHEVRON));
    li.append(head);
    let sub = null, preview = null, previewShown = false;
    const selectedPreview = () => {
      const box = W.el("div", "exam-group-preview");
      box.setAttribute("aria-label", `${groupTitle(group)} 全部题目与小问预览`);
      const first = group.items[0];
      const all = W.el("section", "exam-group-preview-part");
      all.append(W.el("h3", "exam-group-preview-title", "全部题目"));
      const allCard = W.el("div", "grouped all-question exam-group-preview-card");
      const allBlock = W.el("div", "exam-question");
      const allText = W.el("div", "q-body");
      if (first?.stem_latex) allText.append(...questionFragment("q-stem", first.stem_latex));
      else allText.append(W.el("p", "muted-text", "公共题干未登记"));
      allBlock.append(allText); allCard.append(allBlock); all.append(allCard); box.append(all);
      const visible = overrides.visibleItems || group.items;
      for (const part of displayParts(group, visible)) {
        const partBox = W.el("section", "exam-group-preview-part");
        partBox.append(W.el("h3", "exam-group-preview-title", `${part.no} 小问`));
        for (const item of part.items) {
          const card = W.el("div", "grouped all-question exam-group-preview-card");
          const block = W.el("div", "exam-question");
          const text = W.el("div", "q-body");
          if (item.part_latex) {
            const sub = W.el("div", "q-subpart");
            sub.append(W.el("span", "q-subpart-label", item.subpart_key || part.no));
            const [body, options] = questionFragment("q-subpart-body", item.part_latex);
            sub.append(body); if (options) sub.append(options); text.append(sub);
          } else if (item.stem_latex) text.append(...questionFragment("q-stem", item.stem_latex));
          else text.append(W.el("p", "muted-text", "小问题干未登记"));
          block.append(text); card.append(block); partBox.append(card);
        }
        box.append(partBox);
      }
      return box;
    };
    const setOpen = (open) => {
      V.groupOpen.set(group.key, open);
      head.setAttribute("aria-expanded", String(open));
      if (open && !sub) {
        sub = W.el("ul", "exam-sub-items");
        const visible = overrides.visibleItems || group.items;
        for (const part of displayParts(group, visible)) sub.append(itemRow(part.items[0], {sub: true, badge: part.no, items: part.items}));
        li.append(sub);
      }
      if (sub) sub.hidden = !open;
      if (preview) preview.hidden = !previewShown;
    };
    // 用户需要总题与小问同时可见；保留手动收起状态。
    setOpen(V.groupOpen.has(group.key) ? Boolean(V.groupOpen.get(group.key)) : true);
    head.addEventListener("click", () => {
      const open = !V.groupOpen.get(group.key);
      setOpen(open);
      // The first click switches from the usual one-question rows to an aggregate preview.
      // Clicking again restores the child rows; their links remain available in the same DOM.
      if (!open) {
        if (!preview) { preview = selectedPreview(); li.append(preview); }
        previewShown = true;
        preview.hidden = false;
      } else {
        previewShown = false;
        if (preview) preview.hidden = true;
      }
    });
    return li;
  }

  /* ---------------- 原卷题卡：题页、整卷总览与题号路由共用 ---------------- */
  // 考卷的选项常写在一行 align* 里，窄处会被截掉；拆出来按题库的选项网格排，能自动换成两列或一列。
  // 返回 [正文, 选项块?] 不挂 DOM：题卡的题干/小问、整题分组的共享题干与各问正文都从这里出。
  function questionFragment(className, latex, base = V.snap.base) {
    const [stem, options] = R.splitOptions(latex);
    const nodes = [html(className, stem, base)];
    if (options.length && window.Bank?.optionsBlock) nodes.push(window.Bank.optionsBlock(options, base));
    else if (options.length) nodes[0] = html(className, latex, base);
    return nodes;
  }
  function generationPrompt(item, items) {
    const family = questionGroups(items).find(group => group.key === (item.parent || item.id)) || {items: [item]};
    const stems = [...new Set(family.items.map(row => row.stem_latex).filter(Boolean))];
    if (!stems.length && !family.items.some(row => row.part_latex)) return "";
    const code = stems.map(stem => `% 题干\n${stem}`);
    for (const row of family.items) {
      if (row.part_latex) code.push(`% ${itemTitle(row)}\n${row.part_latex}`);
    }
    for (const row of family.items) {
      for (const [label, field] of [["答案", "answer_latex"], ["解析", "solution_latex"]]) {
        code.push(`% ${itemTitle(row)} · ${label}\n${row[field] || "% 原书未给出"}`);
      }
    }
    const latex = code.join("\n\n");
    const tags = [item.topic_state === "unmatched" ? "未匹配" : item.topic || "未标注"];
    if (item.lesson_id) tags.push(`课时：${item.lesson_id}`);
    if (item.subs?.length) tags.push(`小标签：${item.subs.join("、")}`);
    return [`补题目标：${itemTitle(item)}`, family.items.length > 1 ? "以下为该大题的公共题干与全部小问。" : "",
      /\\includegraphics\b/.test(latex) ? "本题含外部题图，请同时附上图片。" : "",
      "```latex\n" + latex + "\n```", "帮我根据这个题目命制一些同类型题目", `标签：${tags.join("；")}`].filter(Boolean).join("\n\n");
  }
  function copyGenerationButton(item, snap) {
    const button = W.el("button", "text-button exam-copy-generation", "复制命题请求"); button.type = "button";
    button.disabled = Boolean(item._stale) || !generationPrompt(item, snap.exam.items);
    button.title = item._stale ? "数据未刷新，刷新后再复制" : button.disabled ? "题干未登记，无法复制命题请求"
      : "复制原题 LaTeX、命题要求与当前标签，可直接粘贴给 AI";
    button.addEventListener("click", () => {
      const current = snap.exam.items.find(row => row.id === item.id);
      if (!current || !reviewReady(snap, [item.id])) return;
      const text = generationPrompt(current, snap.exam.items);
      if (text) W.copyText(text, button, "已复制题目代码、命题要求和标签");
    });
    return button;
  }
  // “答案与解析”折叠：面板第一次点开才生成，挂在宿主题块末尾（题页题卡与整题分组里的各问题块共用）。
  function answerFoot(item, host, base = V.snap.base) {
    const foot = W.el("div", "q-foot");
    const actions = W.el("div", "q-actions");
    const toggleButton = W.el("button", "text-button disclosure-text", "答案与解析"); toggleButton.type = "button";
    toggleButton.setAttribute("aria-expanded", "false");
    let panel = null;
    toggleButton.addEventListener("click", () => {
      const next = toggleButton.getAttribute("aria-expanded") !== "true";
      toggleButton.setAttribute("aria-expanded", String(next));
      if (next && !panel) { panel = answerPanel(item, base); host.append(panel); }
      if (panel) panel.hidden = !next;
    });
    actions.append(toggleButton);
    if (V.snap?.exam.items.includes(item)) actions.append(copyGenerationButton(item, V.snap));
    foot.append(actions);
    return foot;
  }
  function questionBlock(item, base = V.snap.base) {
    const block = W.el("div", "exam-question");
    const text = W.el("div", "q-body");
    if (item.stem_latex) text.append(...questionFragment("q-stem", item.stem_latex, base));
    if (item.part_latex) {
      const sub = W.el("div", "q-subpart");
      const label = partLabel(item);
      if (label) sub.append(W.el("span", "q-subpart-label", label));
      const [body, options] = questionFragment("q-subpart-body", item.part_latex, base);
      sub.append(body);
      if (options) sub.append(options);
      text.append(sub);
    }
    if (!item.stem_latex && !item.part_latex) text.append(W.el("p", "muted-text", "题干未登记"));
    block.append(text);
    if (item.full_note) block.append(W.el("p", "exam-flag", `分值待核对：${item.full_note}`));
    block.append(answerFoot(item, block, base));
    return block;
  }
  function answerPanel(item, base) {
    const panel = W.el("div", "q-answer");
    for (const [label, latex] of [["答案", item.answer_latex], ["解析", item.solution_latex]]) {
      const row = W.el("div", "q-answer-row");
      row.append(W.el("span", "q-answer-label", label));
      row.append(latex ? html("q-answer-body", latex, base) : W.el("div", "q-answer-body muted", "原书未给出"));
      panel.append(row);
    }
    return panel;
  }
  function poolStatsText(item) {
    if (item._stale) return "数据未刷新，刷新后继续审核";
    const pool = item.pool || {};
    const stats = [`同探究点 ${pool.layer1 ?? 0}`, `扩展候选 ${pool.layer2 ?? 0}`, `已确认 ${pool.confirmed ?? 0}`, `已排除 ${pool.excluded ?? 0}`];
    if (pool.stars) stats.push(`打星 ${pool.stars}`);
    if (pool.added) stats.push(`手动挂载 ${pool.added}`);
    if (pool.agent) stats.push(`AI 生效 ${pool.agent}`);
    return stats.join(" · ");
  }

  /* ---------------- 候选题卡片：收录 / 排除 / 恢复 + 优先级下拉 ---------------- */
  function candidateCard(ctx) {
    const bank = ctx.snap.bank_items[ctx.cand.id];
    let card;
    if (bank) card = window.Bank.questionCard(bank);
    else {
      card = W.el("article", "q-card is-unusable");
      card.setAttribute("aria-label", `题目 ${ctx.cand.id}`);
      const head = W.el("header", "q-head");
      head.append(W.el("div", "q-chips", `${ctx.cand.id} · 当前题库中没有这道题`));
      card.append(head);
    }
    card.classList.add("pool-card");
    card.dataset.item = ctx.item.id;
    card.dataset.cand = ctx.cand.id;
    // 候选的小标签 chips：插在紫探究点标签旁；新鲜度以候选（WS5 题池契约）为准，快照题卡 subs 兜底。
    const subs = (Array.isArray(ctx.cand.subs) && ctx.cand.subs.length ? ctx.cand.subs : (bank && Array.isArray(bank.subs) ? bank.subs : []));
    if (bank && subs.length) {
      const chips = subChips(subs);
      const topicNode = card.querySelector(".q-head .q-chip.topic");
      if (topicNode) topicNode.after(...chips);
      else card.querySelector(".q-head .q-chips")?.append(...chips);
    }
    const bar = W.el("div", "pool-bar");
    card.prepend(bar);
    ctx.card = card; ctx.bar = bar;
    ctx.cand._ctx = ctx;  // 同一候选在多个区块里各有 ctx；_ctx 指最后渲染的一张
    const key = cardKey(ctx.item.id, ctx.cand.id);
    if (!V.cards.has(key)) V.cards.set(key, []);
    V.cards.get(key).push(ctx);
    if (ctx.preview) {
      // Aggregate previews are intentionally read-only; decisions stay on the per-question page.
      card.classList.toggle("is-confirmed", selectedHere(ctx.cand));
      bar.replaceChildren(W.el("span", "pool-status is-confirmed", "已收录"));
      return card;
    }
    paintCandidate(ctx);
    return card;
  }
  function needsLabel({cand}) {
    return cand.target_mismatch || cand.layer !== 1 || !(cand.label_accepted || cand.label_confirmed);
  }
  // 状态收敛成一行小字：层 tag · 匹配分 · ✓已收录/✕已排除 · by教师/AI · AI 意见一句话（含置信），加分量明细只在审核定位的卡上。
  function paintCandidate(ctx) {
    const {cand} = ctx;
    if (!cand) return;  // 真值调和后候选已离场（如 unadd），等漂移重画不用这张旧卡
    if (ctx.leaving) return;  // 淡出/粉碎中的卡冻结正常视觉；再上排除灰态或按钮就是“闪”（回滚时恢复重画）
    const {item, card, bar} = ctx;
    if (item._stale) {
      card.classList.remove("is-confirmed", "is-excluded");
      bar.replaceChildren(snapshotNotice(ctx.snap, [item]));
      return;
    }
    const focused = bar.contains(document.activeElement) ? document.activeElement.dataset.action : null;
    card.classList.toggle("is-confirmed", selectedHere(cand));
    const conflict = candidateState(cand) === "conflict";
    const teacherExcluded = teacherStatus(cand) === "excluded";
    card.classList.toggle("is-excluded", cand.status === "excluded" || teacherExcluded);
    card.classList.toggle("is-located", Boolean(V.located && V.located.item === item.id && V.located.cand === cand.id));
    const facts = W.el("div", "pool-facts");
    const layer = W.el("span", "pool-tag" + (cand.layer === 2 ? " is-extra" : ""), cand.layer === 2 ? "扩展候选" : "同探究点");
    if (cand.layer === 2) layer.title = cand.label_topic ? `原探究点：${cand.label_topic}；确认后才进题池` : "探究点未标；确认后才进题池";
    facts.append(layer, W.el("span", "pool-score", `匹配分 ${number(cand.score) ? scoreText(cand.score) : "—"}`));
    if (selectedHere(cand)) {
      const status = W.el("span", "pool-status is-confirmed");
      status.append(W.glyph("", ["m4 8.4 2.6 2.6L12 5.4"]), W.el("span", "", "已收录"));
      facts.append(status);
    }
    if (needsEligibilityReview(cand)) facts.append(W.el("span", "q-chip warn", cand.target_mismatch ? "标签已变，待复核" : "收录未生效，待复核"));
    if (cand.status === "excluded" || teacherExcluded) facts.append(W.el("span", "pool-status", "✕ 教师已排除"));
    if (cand.added) {
      const unknown = !cand.added_by && !selectedHere(cand);
      const mounted = W.el("span", "q-chip", unknown ? "挂载来源待核对" : "手动挂载");
      mounted.title = cand.added_effective ? "挂载依据已生效" : "保留挂载记录；是否入选以当前审核与题池资格为准";
      facts.append(mounted);
    }
    if (cand.by) facts.append(W.el("span", `q-chip by-badge is-${cand.by}`, decisionByText(cand)));
    if (cand.stars) facts.append(W.el("span", "pool-score", `${cand.stars} 星`));
    const review = cand.agent_review;
    if (review) {
      const status = agentStatus(cand);
      const historical = teacherStatus(cand) ? "AI 历史建议" : "AI 建议";
      const ai = W.el("span", "pool-agent", historical + (status === "confirmed" ? "收录" : status === "excluded" ? "排除" : review.stars ? `打 ${review.stars} 星` : ""));
      if (review.confidence) ai.append(W.el("span", `q-chip-note${review.confidence === "低" ? " is-low" : ""}`, `${review.confidence}置信`));
      ai.title = [review.reason, review.confidence && `${review.confidence}置信`].filter(Boolean).join(" · ") || "AI 审核意见";
      if (candidateState(cand) === "conflict") { ai.classList.add("is-conflict"); ai.title = `与教师决定相反 · ${ai.title}`; }
      facts.append(ai);
    }
    if (cand._pending) facts.append(W.el("span", "pool-saving", "正在保存…"));
    const actions = W.el("div", "pool-actions");
    const button = (action, label, className, title) => {
      const node = W.el("button", className, label); node.type = "button"; node.dataset.action = action;
      node.disabled = conflict && Boolean(cand._pending);
      if (title) node.title = title;
      node.addEventListener("click", () => decide(ctx, action));
      actions.append(node);
    };
    if (!teacherExcluded && (conflict || cand.status !== "confirmed" || !selectedHere(cand))) {
      const label = needsLabel(ctx);
      button("confirm", label && !conflict ? "收录并改标签" : "收录", "capsule compact",
             label && item.topic ? `收录后同时把这道题的探究点改为“${item.topic}”（教师修改）` : "收录这道候选题进本题题池");
    }
    if (!teacherExcluded && (conflict || cand.status !== "excluded")) button("exclude", conflict ? "不收录" : "排除", "capsule compact secondary");
    if (cand.status === "confirmed" || cand.status === "excluded" || cand.stars) button("reset", "恢复", "text-button", "清除确认、排除与星级");
    const priority = W.el("label", "pool-star");
    const select = W.el("select");
    select.dataset.action = "star";
    select.disabled = conflict && Boolean(cand._pending);
    select.title = "优先级只影响选题时的挑选顺序，1–5 越大越先被选中；不选也行";
    select.setAttribute("aria-label", cand.stars ? `优先级：${cand.stars} 星` : "优先级：无星");
    const noStar = W.el("option", "", "无星"); noStar.value = ""; select.append(noStar);
    for (let n = 1; n <= 5; n++) { const option = W.el("option", "", `${n} 星`); option.value = String(n); select.append(option); }
    select.value = cand.stars ? String(cand.stars) : "";
    select.addEventListener("change", () => {
      const value = Number(select.value || 0);
      if ((cand.stars || 0) !== value) decide(ctx, "star", value);
    });
    priority.append(select);
    actions.append(priority);
    bar.replaceChildren(facts, actions);
    if (ctx.detail) bar.append(candidateDetail(ctx));
    card.setAttribute("aria-busy", String(Boolean(cand._pending)));
    if (focused) (bar.querySelector(`[data-action="${focused}"]`) || bar.querySelector("[data-action]"))?.focus({preventScroll: true});
  }
  // 从待复核清单定位过来的那张卡才给：匹配分五分量、关键词命中高亮、难度差、AI 理由全文。
  function candidateDetail(ctx) {
    const {item, cand} = ctx;
    const detail = W.el("div", "pool-detail");
    const parts = cand.score_parts || {};
    const partRow = W.el("div", "score-parts");
    partRow.setAttribute("aria-label", "匹配分构成");
    for (const [key, label] of SCORE_PARTS) partRow.append(W.el("span", "sp", `${label} ${number(parts[key]) ? scoreText(parts[key]) : "—"}`));
    detail.append(partRow);
    if (Array.isArray(cand.keywords) && cand.keywords.length) {
      const kws = W.el("div", "review-kws");
      const stem = `${item.stem_latex || ""} ${item.part_latex || ""}`;
      for (const keyword of cand.keywords.slice(0, 8)) {
        const hit = Boolean(keyword) && stem.includes(keyword);
        const chip = W.el("span", `kw${hit ? " is-hit" : ""}`, keyword);
        chip.title = hit ? "原卷题干命中" : "原卷题干未命中";
        kws.append(chip);
      }
      detail.append(kws);
    }
    const examDifficulty = item.difficulty || item.difficulty_est || null;
    const gap = difficultyGap(examDifficulty, cand.difficulty);
    const gapText = gap === null ? "难度差未知" : gap === 0 ? "与原卷同难度" : gap > 0 ? `比原卷难 ${gap} 档` : `比原卷易 ${-gap} 档`;
    detail.append(W.el("p", "review-gap", `难度：原卷 ${examDifficulty || "未知"} · 候选 ${cand.difficulty || "未知"} · ${gapText}`));
    if (cand.match_basis || cand.match_reason) {
      const basisText = ({same_topic_same_type: "同探究点 + 同题型", same_topic_cross_type: "同探究点 + 跨题型",
        same_section_text_similarity: "同小节 + 题干相似", legacy_topic: "历史题池（依据缺失）", added_mount: "人工挂载"})[cand.match_basis]
        || cand.match_basis || "未记录";
      detail.append(W.el("p", "review-gap", `匹配口径：${basisText}${cand.method_verified === false ? "；解法未结构化核验" : ""}`));
      if (cand.match_reason) detail.append(W.el("p", "review-reason", `匹配理由：${cand.match_reason}`));
    }
    const review = cand.agent_review;
    if (review?.reason) {
      const box = W.el("div", "review-agent");
      box.append(W.el("span", "review-reason", `AI 意见：${review.reason}`));
      detail.append(box);
    }
    if (candidateState(cand) === "conflict") {
      detail.append(W.el("p", "review-gap", `教师当前意见：${teacherStatus(cand) === "confirmed" ? "收录" : "不收录"}`));
      detail.append(W.el("p", "exam-flag", "选择收录或不收录完成本轮裁决；全部裁决后再集中填写原因。"));
    }
    return detail;
  }
  function localPool(item) {
    // 新快照直接消费后端资格；旧快照只保留已有第一层/确认资格，不能从裸 added 放行。
    const candidates = item.candidates || [];
    const active = candidates.filter((c) => !c.target_mismatch && (typeof c.active === "boolean" ? c.active
      : c.status !== "excluded" && (c.layer === 1 || c.status === "confirmed")));
    return {...item.pool,
            usable: active.length,
            confirmed: active.filter((c) => c.status === "confirmed").length,
            added: active.filter((c) => c.added_effective).length,
            excluded: candidates.filter((c) => c.status === "excluded").length,
            stars: candidates.filter((c) => c.stars).length};
  }
  // 候选卡动作（收录 / 排除 / 恢复 / 星级 0–5）：点击立即乐观呈终态并局部重画，写入进串行队列；
  // 同一试卷题 300ms 防抖合并成一个 decisions[] 批量，后台一条条写，失败只回滚本批并 toast。
  function decide(ctx, action, stars) {
    const {item, cand} = ctx;
    if (!W.served()) { W.showToast("题池操作需要通过工作台服务打开", false); return; }
    const refocus = document.activeElement?.closest?.(".pool-bar") ? document.activeElement.dataset.action : null;
    const entry = {item: item.id, id: cand.id, action};
    if (action === "star") entry.stars = stars;
    queueDecide(item, cand, entry, {
      snap: ctx.snap,
      message: (data) => {
        const row = (data.results || []).find((result) => result.id === cand.id && result.action === action) || {};
        if (action === "confirm" && row.label_written) return `已收录 ${cand.id}，并写入教师标注`;
        return {confirm: `已收录 ${cand.id}`, exclude: `已排除 ${cand.id}`, reset: `已恢复 ${cand.id}`,
                star: stars ? `${cand.id} 已打 ${stars} 星` : `已清除 ${cand.id} 的星级`}[action];
      },
      after: () => { if (refocus) refocusCard(item.id, cand.id, refocus); },
    });
  }
  function paintAll(item, cand) {
    for (const ctx of V.cards.get(cardKey(item.id, cand.id)) || []) paintCandidate(ctx);
  }
  function refocusCard(itemId, candId, action) {
    const card = cardOf(itemId, candId);
    if (!card) return;
    (card.querySelector(`.pool-actions [data-action="${action}"]`) || card.querySelector(".pool-actions [data-action]"))?.focus({preventScroll: true});
  }

  /* ---------------- 待复核清单与题页分组（§4.5 展示契约） ----------------
     冲突优先使用后端 conflict 真值；旧快照才按教师与 AI 方向推定。排序：冲突 → 仅 AI 建议（低置信在前）→ 未决定 → 其余。
     所有写入经 /api/exam/decide 批量契约与 /api/exam/pool-add 落 teacher，页面不直接写考试或题库文件。 */
  const REVIEW_FILTERS = [
    {key: "", label: "全部"},
    {key: "conflict", label: "冲突"},
    {key: "agent", label: "仅 AI 建议"},
    {key: "undecided", label: "未决定"},
  ];
  const REVIEW_STATE = {conflict: "冲突", agent: "仅 AI 建议", undecided: "未决定", decided: "已决定"};
  const REVIEW_STATE_RANK = {conflict: 0, agent: 1, undecided: 2, decided: 3};
  const CONFIDENCE_RANK = {"低": 0, "中": 1, "高": 2};
  const DIFFICULTY_ORDER = ["基础", "中档", "较难", "压轴"];
  const SCORE_PARTS = [["text", "题干"], ["type", "题型"], ["difficulty", "难度"], ["tag", "标签"], ["source", "来源"]];
  const RV = {active: false, filter: "", index: 0, rows: []};
  const ADD = {dialog: null, item: null, snap: null, tab: "bank", bankDir: null, shelves: new Map(), searchToken: 0};

  /* 以下纯函数同时被 node 侧 tests/test_workbench_exam_review.js 走查；改动时同步该测试。 */
  function teacherStatus(cand) {
    const status = cand?.teacher?.status || cand?.status;
    return cand && (cand.by === "teacher" || cand.teacher) && (status === "confirmed" || status === "excluded") ? status : null;
  }
  function agentStatus(cand) {
    const review = cand && cand.agent_review;
    return review && (review.status === "confirmed" || review.status === "excluded") ? review.status : null;
  }
  function needsEligibilityReview(cand) {
    return cand.status !== "excluded" && (cand.target_mismatch || (cand.status === "confirmed" && cand.active === false));
  }
  function decisionByText(cand) {
    const inactive = needsEligibilityReview(cand);
    return `${(teacherStatus(cand) || cand.by === "teacher") ? "教师" : "AI"}${inactive ? "历史决定" : "已生效"}`;
  }
  function candidateState(cand) {
    if (cand._stale) return "undecided";
    const teacher = teacherStatus(cand), agent = agentStatus(cand);
    if (typeof cand.conflict === "boolean" ? cand.conflict : teacher && agent && teacher !== agent) return "conflict";
    if (needsEligibilityReview(cand)) return "undecided";
    if (!teacher && agent) return "agent";
    if (!teacher && cand.agent_review && cand.agent_review.stars) return "agent";
    if (!teacher && cand.added && !selectedHere(cand) && cand.status !== "excluded") return "undecided";
    if (!teacher && !agent && !cand.stars && cand.status !== "confirmed" && cand.status !== "excluded" && !cand.added_effective) return "undecided";
    return "decided";
  }
  function needsAdoption(cand) {
    const agent = agentStatus(cand);
    if (teacherStatus(cand) && cand.conflict === false) return false;
    return Boolean(agent && teacherStatus(cand) !== agent);
  }
  function reviewCounts(items) {
    const counts = {"": 0, conflict: 0, agent: 0, undecided: 0};
    for (const item of items || []) {
      for (const cand of item.candidates || []) {
        const state = candidateState(cand);
        if (state in counts) counts[state]++;
        counts[""]++;
      }
    }
    return counts;
  }
  function buildQueue(items, filter) {
    if (!REVIEW_FILTERS.some((entry) => entry.key === filter)) return undefined;
    const rows = [];
    (items || []).forEach((item, itemOrder) => {
      (item.candidates || []).forEach((cand, candOrder) => {
        const state = candidateState(cand);
        if (filter && state !== filter) return;
        const confidence = state === "agent" ? (CONFIDENCE_RANK[cand.agent_review?.confidence] ?? 3) : 0;
        rows.push({item, cand, state, key: [REVIEW_STATE_RANK[state], confidence, itemOrder, candOrder]});
      });
    });
    rows.sort((a, b) => {
      for (let i = 0; i < a.key.length; i++) if (a.key[i] !== b.key[i]) return a.key[i] - b.key[i];
      return 0;
    });
    return rows;
  }
  function adoptDecision(itemId, cand) {
    const status = agentStatus(cand);
    if (!status || !cand || !cand.id || !itemId) return null;
    const entry = {item: itemId, id: cand.id, action: status === "confirmed" ? "confirm" : "exclude"};
    if (cand.agent_review?.stars != null) entry.stars = cand.agent_review.stars;
    return entry;
  }
  function keyCommand(key) {
    if (key === "j" || key === "ArrowDown") return {move: 1};
    if (key === "k" || key === "ArrowUp") return {move: -1};
    if (key === "Enter") return {action: "confirm"};
    if (key === "x" || key === "X") return {action: "exclude"};
    if (key === "Escape") return {action: "exit"};
    if (/^[1-5]$/.test(key)) return {action: "star", stars: Number(key)};
    return null;
  }
  function difficultyGap(examDifficulty, candDifficulty) {
    const from = DIFFICULTY_ORDER.indexOf(examDifficulty), to = DIFFICULTY_ORDER.indexOf(candDifficulty);
    return from >= 0 && to >= 0 ? to - from : null;
  }
  function confirmLayer1(item) {
    return (item.candidates || [])
      .filter((cand) => cand.layer === 1 && candidateState(cand) !== "conflict"
        && (cand.status !== "confirmed" || !selectedHere(cand)) && cand.status !== "excluded")
      .map((cand) => ({item: item.id, id: cand.id, action: "confirm"}));
  }
  function resetItem(item) {
    return (item.candidates || [])
      .filter((cand) => cand.by || cand.status !== "auto" || cand.stars || cand.added || cand.agent_review)
      .map((cand) => ({item: item.id, id: cand.id, action: "reset-all"}));
  }
  // 已入选展示明确收录/有效挂载；自动第一层资格只计入池，不等同于教师已收录。
  function selectedHere(cand) {
    return !cand._stale && !cand.target_mismatch && cand.active !== false && cand.status !== "excluded"
      && (cand.status === "confirmed" || cand.added_effective === true);
  }
  function selectedCount(item) {
    if (item._stale) return 0;
    return (item.candidates || []).filter(selectedHere).length;
  }
  // 题页两区块分组：已入选 / 候选池（待复核：未决定+仅 AI 建议含冲突置顶 · 已排除 · 全部候选）。
  function poolGroups(item) {
    if (item._stale) return {selected: [], excluded: [], review: [], all: []};
    const all = item.candidates || [];
    const selected = all.filter(selectedHere);
    const excluded = all.filter((cand) => cand.status === "excluded");
    const review = (buildQueue([item], "") || []).filter((row) => row.state !== "decided").map((row) => row.cand);
    return {selected, excluded, review, all};
  }
  // 题页“其他候选”只保留未在上面三个区块出现的题，避免收录题在“全部候选”里再次出现。
  function remainingCandidates(groups) {
    const taken = new Set([...groups.selected, ...groups.review, ...groups.excluded]);
    return groups.all.filter((cand) => !taken.has(cand));
  }
  // 整卷总览页“全部候选”折叠行的内容：还没在已入选/待复核两个区块出现过的候选（已排除、只打星未收录等）。
  function restCandidates(groups) {
    const taken = new Set([...groups.selected, ...groups.review]);
    return groups.all.filter((cand) => !taken.has(cand));
  }

  /* 乐观写入队列的纯核心（node 走查）：同题 300ms 防抖合并成一个批量、串行按序、失败只回滚本批。 */
  const MERGE_WINDOW = 300;
  const DECISION_FIELDS = ["status", "stars", "active", "by"];
  function applyDecision(cand, entry) {
    const action = entry.action;
    if (action === "confirm" || action === "exclude") {
      cand.status = action === "confirm" ? "confirmed" : "excluded";
      cand.active = action === "confirm"; cand.by = "teacher";
      if (entry.stars !== undefined) cand.stars = entry.stars || null;
    }
    else if (action === "reset") { cand.status = "auto"; cand.stars = null; }
    else if (action === "star") cand.stars = entry.stars || null;
  }
  function rollbackDecision(cand, before) {
    for (const key of DECISION_FIELDS) {
      if (Object.hasOwn(before, key)) cand[key] = before[key];
      else delete cand[key];
    }
  }
  function optimisticChange(cand, entry) {
    const before = Object.fromEntries(DECISION_FIELDS.filter((key) => Object.hasOwn(cand, key)).map((key) => [key, cand[key]]));
    applyDecision(cand, entry);
    return before;
  }
  // open = {exam, item, tasks, stamp}；同题且距上一次动作不超窗口就续窗合并，换题/换考次立即交出旧批次。
  function coalescePush(open, exam, task, stamp, window = MERGE_WINDOW) {
    if (open && open.exam === exam && open.snap === task.snap && open.item === task.item && stamp - open.stamp <= window) {
      return {open: {exam, snap: task.snap, item: open.item, tasks: open.tasks.concat(task), stamp}, flushed: null};
    }
    return {open: {exam, snap: task.snap, item: task.item, tasks: [task], stamp}, flushed: open || null};
  }
  // 串行写入队列：按提交顺序一条条执行；一条失败不影响后面排队的。
  function createWriteQueue() {
    let chain = Promise.resolve();
    return (task) => { const run = chain.then(() => task()); chain = run.catch(() => {}); return run; };
  }
  // 乐观搬迁的目标区（与 renderItem/poolGroups 的展示契约一致）：进入终态的卡立即搬进目标区。
  // 待复核（未决定/仅 AI/冲突：教师方向与 AI 相反，即使已排除也置顶留待复核）> 已排除 > 已入选 > 其余。
  // confirmed/excluded 乐观态下 by 尚未落回快照：以当前 status 作教师方向判冲突（落盘后 by=teacher 口径相同）。
  function moveTarget(cand) {
    if (candidateState(cand) === "conflict") return "review";
    if (teacherStatus(cand) === "excluded") return "excluded";
    if (needsEligibilityReview(cand)) return "review";
    const agent = agentStatus(cand);
    const decided = candidateState(cand) === "decided"
      || (agent && (cand.status === "confirmed" || cand.status === "excluded") && cand.status === agent);
    const conflict = typeof cand.conflict === "boolean" ? cand.conflict
      : agent && (cand.status === "confirmed" || cand.status === "excluded") && cand.status !== agent;
    if (!decided || conflict) return "review";
    if (cand.status === "excluded") return "excluded";
    if (selectedHere(cand)) return "selected";
    return "all";
  }
  // 收录/排除让清单行立刻走出待复核清单；星级不动，恢复（reset）反而要回到未决定。
  function dismissalFor(action) {
    return action === "confirm" || action === "exclude";
  }
  /* 粉碎动画的瓦片几何（node 走查）：cols×rows 块，每块裁原卡一格并随机飞出；只动 transform/opacity。
     时长限 180–260ms、位移与旋转幅度克制，列越靠外水平分量越大。 */
  const SHATTER_COLS = 4, SHATTER_ROWS = 2;
  function shatterPlan(cols = SHATTER_COLS, rows = SHATTER_ROWS, rand = Math.random) {
    const tiles = [];
    for (let row = 0; row < rows; row++) {
      for (let col = 0; col < cols; col++) {
        tiles.push({
          left: (col / cols) * 100, top: (row / rows) * 100,
          right: 100 - ((col + 1) / cols) * 100, bottom: 100 - ((row + 1) / rows) * 100,
          dx: (rand() - 0.5) * 100 + (col - (cols - 1) / 2) * 16,
          dy: -(24 + rand() * 56) + (row - (rows - 1) / 2) * 12,
          rot: (rand() - 0.5) * 60,
          dur: 180 + rand() * 80,
        });
      }
    }
    return tiles;
  }

  /* ---------------- 过期提示（§4.3：只做提示，网页本期没有出卷执行接口） ---------------- */
  function renderStale(poolStale) {
    let banner = $("exam-stale-banner");
    const stale = poolStale && poolStale.stale === true;
    if (!stale) { if (banner) banner.hidden = true; return; }
    if (!banner) {
      banner = W.el("p", "exam-flag exam-stale"); banner.id = "exam-stale-banner"; banner.setAttribute("role", "status");
      $("exam-note").insertAdjacentElement("afterend", banner);
    }
    banner.hidden = false;
    banner.textContent = "题池在出卷后有改动，请重跑出卷"
      + (poolStale.stored_at ? `（上次出卷 ${poolStale.stored_at}）` : "")
      + "；本机运行 qb select → render → check 通过后提示自动消失。";
  }

  /* ---------------- 批量写入与快照合并 ---------------- */
  function mergeExamData(snap, data) {
    for (const [itemId, candidates] of Object.entries(data.candidates || {})) {
      const item = snap.exam.items.find((row) => row.id === itemId);
      if (item && Array.isArray(candidates)) item.candidates = candidates;
    }
    for (const [itemId, pool] of Object.entries(data.pools || {})) {
      const item = snap.exam.items.find((row) => row.id === itemId);
      if (item && pool) item.pool = pool;
    }
    if (data.bank_items) Object.assign(snap.bank_items, data.bank_items);
    if (data.summary) snap.exam.summary = data.summary;
    if (Array.isArray(data.feedback)) snap.exam.feedback = data.feedback;
    if (data.feedback_counts) snap.exam.feedback_counts = data.feedback_counts;
    if (data.entry && directory) {
      const index = directory.exams.findIndex((entry) => entry.exam === data.entry.exam);
      if (index >= 0) directory.exams[index] = data.entry;
    }
  }
  /* ---------------- 乐观写入队列：同题防抖合并 → 串行写盘 → 服务端真值调和 ---------------- */
  const WR = {open: null, timer: 0, enqueue: createWriteQueue(), active: 0, pending: []};
  function writingNow() { return WR.active > 0 || Boolean(WR.open); }
  function paintBusy() {
    const value = String(writingNow());
    for (const node of document.querySelectorAll("#exam-review, #exam-label-review, #exam-detail, #exam-all")) node.setAttribute("aria-busy", value);
  }
  async function postApi(path, payload, options = {}) {
    const response = await fetch(W.api(path), {method: "POST", headers: {"Content-Type": "application/json"}, cache: "no-store",
      body: JSON.stringify(payload), ...(options.keepalive ? {keepalive: true} : {})});
    const body = await response.json().catch(() => null);
    if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
    return body.data;
  }
  function snapshotNotice(snap, items) {
    const box = W.el("div", "exam-flag"); box.setAttribute("role", "status");
    box.append(W.el("span", "", "数据未刷新，刷新后继续审核"));
    if (items.some((item) => item._stale)) {
      const retry = W.el("button", "capsule compact secondary", "刷新数据"); retry.type = "button";
      retry.addEventListener("click", () => refreshExamSnapshot(snap));
      box.append(retry);
    }
    return box;
  }
  function refreshExamSnapshot(snap) {
    if (snap._refresh) return snap._refresh;
    flushOpen();
    // ponytail: 每次失败只自动重取一次；之后由“刷新数据”重试，避免轮询覆盖审核节奏。
    snap._refresh = WR.enqueue(async () => {
      try {
        const data = await postApi(snap._poolRebuildNeeded ? "exam/pool-rebuild" : "exam/refresh", {exam: snap.exam.exam});
        if (!data.snapshot?.ok || snap.exam.items.some((item) => item._stale && !Array.isArray(data.candidates?.[item.id])))
          throw new Error(data.snapshot?.reason || "快照仍未刷新");
        snap._poolRebuildNeeded = false;
        harmonize(data, snap);
      } catch (error) {
        W.showToast(`数据未刷新，刷新后继续审核：${error.message}`, false);
      } finally { snap._refresh = null; maybeOpenFeedback(snap); }
    });
    return snap._refresh;
  }
  function reviewReady(snap, itemIds) {
    if (!snap || snap.exam.items.some((item) => itemIds.includes(item.id) && item._stale)) {
      W.showToast("数据未刷新，刷新后继续审核", false); return false;
    }
    return true;
  }
  function resolutionEntry(snap, cand, entry) {
    if (!cand || candidateState(cand) !== "conflict" || !dismissalFor(entry.action)) return entry;
    if (!/^[a-f0-9]{64}$/.test(cand.review_revision || "")) {
      W.showToast("审核依据需要刷新，刷新后再裁决", false);
      refreshExamSnapshot(snap);
      return null;
    }
    return {...entry, resolve: true, review_revision: cand.review_revision};
  }
  function noteResolvedFeedback(snap, entries, data) {
    if (entries.some((entry, index) => entry.resolve && data.results?.[index]?.result === "ok" && data.results[index].feedback_id))
      snap._feedbackReady = true;
  }
  function maybeOpenFeedback(snap) {
    if (!snap?._feedbackReady || V.snap !== snap || $("view-exam")?.hidden || snap._writing || snap._refresh
      || WR.pending.some((task) => task.snap === snap) || WR.open?.snap === snap
      || snap.exam.items.some((item) => item._stale) || reviewCounts(snap.exam.items).conflict) return;
    snap._feedbackReady = false;
    if (V.page !== "feedback") location.hash = `#/exam/${encodeURIComponent(snap.exam.exam)}/反馈`;
  }
  // 点击立即呈终态：只重画该卡（多处渲染的每一处）、该题计数与（清单页的）清单行；
  function paintOptimistic(item, cand) {
    if (V.page === "review") renderReviewList();
    else {
      paintAll(item, cand);
      if ((V.page === "item" && currentItem() === item) || V.page === "all") paintItemCounts(item);
    }
  }
  // 不重建整页：向渲染时加了 js- 钩子的计数填新数（已入选/待复核/已排除/池总量/统计行/顶部计数）。
  function paintItemCounts(item) {
    if (item._stale) {
      if (V.page === "item" && currentItem() === item) $("exam-count").textContent = `${itemTitle(item)} · 数据待刷新`;
      else if (V.page === "all") $("exam-count").textContent = allCountText();
      return;
    }
    const groups = poolGroups(item);
    if (V.page === "item" && currentItem() === item) {
      $("exam-count").textContent = `${itemTitle(item)} · 入选 ${groups.selected.length} · 池 ${item.pool?.usable ?? 0}`;
    }
    if (V.page === "all") $("exam-count").textContent = allCountText();
    const root = hostRootFor(item);
    if (!root) return;
    const fill = (selector, text) => { for (const node of root.querySelectorAll(selector)) node.textContent = text; };
    fill(".js-selected-count", `${groups.selected.length} 道`);
    fill(".js-review-count", `${groups.review.length} 道`);
    fill(".js-fold-label", `已排除 ${groups.excluded.length} 道`);
    fill(".pool-total", `${item.pool?.usable ?? 0} 道`);
    if (V.page === "all") fill(".js-rest-label", `还有 ${restCandidates(groups).length} 道候选 · ${restOpenOf(item) ? "收起" : "展开"}`);
    const stats = root.querySelector(".pool-stats");
    if (stats) stats.textContent = poolStatsText(item);
  }

  /* 乐观搬迁：卡片点击后立即搬进终态区块；写入失败时清动画，再按结算后的状态重建本题。 */
  // 题页的候选卡挂在整页根下；整卷页每题的卡只在本题 section 的容器里（骨架未建成视为还没有容器）。
  function hostRootFor(item) {
    const wrap = $("exam-groups");
    if (!wrap || !V.snap) return null;
    if (V.page === "item") return currentItem() === item ? wrap : null;
    if (V.page === "all") {
      // 多问大题合并成一个 section：计数填充与卡片搬动的容器要精确到本小问的 all-part，不能波及同题其他问。
      const section = wrap.querySelector(`.all-item[data-item="${CSS.escape(groupKeyOf(item.id))}"]`);
      if (!section || section.classList.contains("is-skeleton")) return null;
      return section.querySelector(`.all-leaf[data-item="${CSS.escape(item.id)}"]`)
        || section.querySelector(`.all-part[data-item="${CSS.escape(item.id)}"], .all-part[data-items~="${CSS.escape(item.id)}"]`)
        || section;
    }
    return null;
  }
  function fixEmpties(item) {
    const root = hostRootFor(item);
    if (!root) return;
    const selectedList = root.querySelector('.pool-list[data-list="selected"]');
    const selectedEmpty = root.querySelector(".js-selected-empty");
    if (selectedList && selectedEmpty) selectedEmpty.hidden = Boolean(selectedList.children.length);
    const reviewList = root.querySelector('.pool-list[data-list="review"]');
    const reviewEmpty = root.querySelector(".js-review-empty");
    const reviewHead = root.querySelector(".js-review-head");
    if (reviewList && reviewEmpty) reviewEmpty.hidden = Boolean(reviewList.children.length);
    if (reviewHead) reviewHead.hidden = !reviewList || !reviewList.children.length;
  }
  // 按候选池组内顺序（跟随快照候选顺序）插入；已在目标容器里就跳过（幂等）。
  function insertCardOrdered(list, card, item, cand) {
    if (!list) return;
    if (card.parentNode === list && card.dataset.cand === cand.id) return;
    const rank = (id) => (item.candidates || []).findIndex((row) => row.id === id);
    const mine = rank(cand.id);
    for (const other of list.querySelectorAll(".pool-card")) {
      if (rank(other.dataset.cand) > mine) { list.insertBefore(card, other); return; }
    }
    list.append(card);
  }
  /* 粉碎摘除：点排除后卡片克隆成 cols×rows 瓦片飞出（只动 transform/opacity），原卡立即移出布局，
     紧邻下一张卡 transform 上移补位；reduced-motion 或量不出尺寸时回落 90ms 快速淡出。 */
  function reducedMotionNow() {
    return Boolean(window.matchMedia?.("(prefers-reduced-motion: reduce)").matches);
  }
  function clearShift(node) {
    if (!node || !node._shift) return;
    node.removeEventListener("transitionend", node._shiftDone);
    node._shiftDone();
  }
  // 洞形成时紧邻卡上移补位：先无过渡把下一张顶回旧位，再过渡回 0；样式落位后自动清。
  function shiftUpOnRemoval(next, delta) {
    if (!next || !delta) return;
    clearShift(next);
    next.style.transition = "none";
    next.style.transform = `translateY(${-delta}px)`;
    next.getBoundingClientRect();  // 强制一帧让无过渡位移先生效，再上过渡
    next.style.transition = "transform .2s var(--ease)";
    next.style.transform = "";
    next._shift = true;
    next._shiftDone = () => {
      next.style.transition = "";
      next.style.transform = "";
      next._shift = false;
    };
    next.addEventListener("transitionend", next._shiftDone, {once: true});
  }
  // 通用粉碎搬除：克隆 4×2 瓦片各自飞出（只碰 transform/opacity 合成器属性），原节点立即移出布局、邻节点上移补位。
  // 题页候选卡与待复核清单行共用；reduced-motion 或量不到尺寸时返回 null 走淡出/直接重建通路。
  function shardNode(node) {
    if (reducedMotionNow() || !node || !node.isConnected) return null;
    const rect = node.getBoundingClientRect();
    if (!(rect.width > 0 && rect.height > 0)) return null;
    const parent = node.parentNode;
    const style = getComputedStyle(parent);
    const gap = parseFloat(style.rowGap || style.columnGap || style.gap) || 0;
    const next = node.nextElementSibling;
    const overlay = W.el("div", "shatter");
    overlay.style.cssText = `width:${rect.width}px;height:${rect.height}px;left:${rect.left + window.scrollX}px;top:${rect.top + window.scrollY}px;`;
    const anims = [];
    for (const tile of shatterPlan()) {
      const clone = node.cloneNode(true);
      clone.classList.add("shatter-tile");
      clone.classList.remove("is-leaving", "is-focus", "is-located", "is-current");
      clone.removeAttribute("id");
      clone.style.cssText = `position:absolute;inset:0;margin:0;clip-path:inset(${tile.top}% ${tile.right}% ${tile.bottom}% ${tile.left}%);`;
      overlay.append(clone);
      anims.push(clone.animate(
        [{transform: "translate(0px, 0px) rotate(0deg)", opacity: 1},
         {transform: `translate(${tile.dx.toFixed(1)}px, ${tile.dy.toFixed(1)}px) rotate(${tile.rot.toFixed(1)}deg)`, opacity: 0}],
        {duration: tile.dur, easing: "cubic-bezier(.3,.5,.6,1)", fill: "forwards"}));
    }
    document.body.append(overlay);
    node.remove();                         // 原节点立即移出布局形成洞
    shiftUpOnRemoval(next, rect.height + gap);
    const removal = {purge: () => {
      for (const anim of anims) anim.cancel();
      overlay.remove();
      clearShift(next);
    }};
    setTimeout(() => { overlay.remove(); }, 380);    // 最长 260ms 动画 + 余量内清场
    return removal;
  }
  function beginRemove(ctx) {
    ctx.leaving = true;
    const card = ctx.card;
    const removal = card ? shardNode(card) : null;
    if (removal) { ctx._removal = removal; return; }
    if (!card || !card.isConnected) { ctx.leaving = false; return; }
    // 快速淡出通路（reduced-motion / 量不到尺寸）
    card.classList.add("is-leaving");
    const timer = setTimeout(() => { if (card.classList.contains("is-leaving")) card.remove(); }, 90);
    ctx._removal = {purge: () => {
      clearTimeout(timer);
      card.classList.remove("is-leaving");
    }};
  }
  function purgeRemoval(ctx) {
    if (!ctx._removal) return;
    ctx._removal.purge();
    ctx._removal = null;
  }
  function moveCardNodes(item, cand) {
    const root = hostRootFor(item);
    if (!root) return [];
    const lists = {};
    for (const node of root.querySelectorAll(".pool-list[data-list]")) lists[node.dataset.list] = node;
    const target = moveTarget(cand);
    const moves = [];
    for (const ctx of V.cards.get(cardKey(item.id, cand.id)) || []) {
      if (!ctx.card) continue;
      if (ctx.item !== item || !root.contains(ctx.card)) continue;  // 卡已不在本题容器（重建/离场）
      if (ctx.host === target) continue;             // 已到目标区：幂等跳过
      if (target === "selected" && lists.selected) {
        purgeRemoval(ctx); ctx.leaving = false;
        insertCardOrdered(lists.selected, ctx.card, item, cand);
        ctx.host = "selected";
      } else if (target === "review" && lists.review) {
        purgeRemoval(ctx); ctx.leaving = false;
        insertCardOrdered(lists.review, ctx.card, item, cand);
        ctx.host = "review";
      } else if (target === "excluded" && lists.excluded && excludedOpenOf(item)) {
        purgeRemoval(ctx); ctx.leaving = false;
        insertCardOrdered(lists.excluded, ctx.card, item, cand);
        ctx.host = "excluded";
      } else {
        beginRemove(ctx);  // 目标没有可见容器（已排除折叠/整卷页无已排除区等）：粉碎摘除，瓦片道具挂 ctx._removal
        ctx.host = target;
      }
      moves.push(ctx);
    }
    fixEmpties(item);
    return moves;
  }
  function queueDecide(item, cand, entry, options = {}) {
    const snap = options.snap || V.snap;
    if (!snap || !cand || !reviewReady(snap, [item.id])) return false;
    if (candidateState(cand) === "conflict" && cand._pending) return false;
    entry = resolutionEntry(snap, cand, entry);
    if (!entry) return false;
    const examId = snap.exam.exam;
    const before = optimisticChange(cand, entry);
    cand._pending = (cand._pending || 0) + 1;
    item.pool = localPool(item);
    const task = {snap, item: item.id, cand, before, entry, message: options.message,
                  moves: [], dismissedBefore: cand._dismissed || false};
    WR.pending.push(task);
    if (dismissalFor(entry.action) && !entry.resolve) cand._dismissed = true;
    if (V.snap === snap) task.moves = moveCardNodes(item, cand);
    // 待复核清单页：收录/排除的行同样粉碎飞走（此前只有题页卡会碎，清单页是“瞬没”）
    if (V.snap === snap && V.page === "review" && dismissalFor(entry.action) && !entry.resolve) {
      const li = $("exam-groups")?.querySelector(`.review-rows li[data-item="${CSS.escape(item.id)}"][data-cand="${CSS.escape(cand.id)}"]`);
      task.rowRemoval = li ? shardNode(li) : null;
    }
    const {open, flushed} = coalescePush(WR.open, examId, task, Date.now());
    WR.open = open;
    if (flushed) flushBatch(flushed);
    if (WR.timer) clearTimeout(WR.timer);
    WR.timer = setTimeout(() => { WR.timer = 0; flushOpen(); }, MERGE_WINDOW);
    if (V.snap === snap) paintOptimistic(item, cand);
    paintBusy();
    if (V.snap === snap && options.after) options.after();
    return true;
  }
  function flushOpen() {
    if (WR.timer) { clearTimeout(WR.timer); WR.timer = 0; }
    const batch = WR.open;
    WR.open = null;
    flushBatch(batch);
  }
  function flushBatch(batch) {
    if (!batch || !batch.tasks.length) return;
    WR.active++;
    batch.snap._writing = (batch.snap._writing || 0) + 1;
    paintBusy();
    WR.enqueue(async () => {
      try {
        await postDecisions(batch);
      } finally {
        WR.active--;
        batch.snap._writing--;
        paintBusy();
        maybeOpenFeedback(batch.snap);
      }
    });
  }
  async function postDecisions(batch) {
    const tasks = batch.tasks, entries = tasks.map((task) => task.entry);
    try {
      const data = await postApi("exam/decide", {exam: batch.exam, decisions: entries}, {keepalive: true});
      harmonize(data, batch.snap, tasks);
      noteResolvedFeedback(batch.snap, entries, data);
      const failed = (data.results || []).filter((row) => row.result !== "ok");
      const stale = batch.snap.exam.items.some((item) => item._stale && tasks.some((task) => task.item === item.id));
      const bits = [stale ? "决定已保存，数据未刷新，刷新后继续审核"
        : !failed.length && tasks.length === 1 && tasks[0].message ? tasks[0].message(data) : `已写入 ${data.applied ?? 0} 条决定`];
      if (failed.length) bits.push(`${failed.length} 条未应用：${failed[0].detail || "失败"}`);
      if (data.shortage_warnings?.length) bits.push(data.shortage_warnings[0]);
      if (data.snapshot && !data.snapshot.ok) bits.push("页面快照未刷新");
      W.showToast(bits.join("；"), !failed.length);
      return data;
    } catch (error) {
      harmonize({}, batch.snap, tasks);
      W.showToast(`没有保存：${error.message}`, false);
      return null;
    }
  }
  // mergeExamData 换掉候选数组后，把渲染 ctx 重新绑到新的候选对象上；找不到的标 null，由漂移重画兜底。
  function rebindCtxs() {
    if (!V.snap) return;
    const byId = new Map();
    for (const item of V.snap.exam.items) for (const cand of item.candidates || []) byId.set(cardKey(item.id, cand.id), {item, cand});
    for (const [id, ctxs] of V.cards) {
      const found = byId.get(id) || null;
      for (const ctx of ctxs) { ctx.item = found ? found.item : ctx.item; ctx.cand = found ? found.cand : null; }
    }
  }
  // 回执只合并进请求的快照；先撤回待完成操作，再按顺序重放，后一次失败才能回到新的基础态。
  function harmonize(data, snap, settled = [], changed = []) {
    if (!snap) return;
    const touched = new Set([...Object.keys(data.candidates || {}), ...Object.keys(data.pools || {}),
      ...(data.results || []).map((row) => row.item), ...settled.map((task) => task.item), ...changed]);
    // 候选对象带着指回 DOM 的 _ctx 循环引用：打包比较时剔除下划线字段，只比服务端字段。
    const pack = (item) => JSON.stringify([Boolean(item._stale), item.candidates || [], item.pool || {}],
                                          (key, value) => (key.startsWith("_") ? undefined : value));
    const before = new Map();
    for (const itemId of touched) {
      const item = snap.exam.items.find((row) => row.id === itemId);
      before.set(itemId, item ? pack(item) : null);
    }
    const awaiting = WR.pending.filter((task) => task.snap === snap && touched.has(task.item));
    for (const task of [...awaiting].reverse()) {
      if (!task.cand) continue;
      rollbackDecision(task.cand, task.before);
      task.cand._pending = Math.max(0, (task.cand._pending || 0) - 1);
      task.cand._dismissed = task.dismissedBefore;
    }
    WR.pending = WR.pending.filter((task) => !settled.includes(task));
    // results 的 status/stars 只是写入侧字段，不能代替教师/AI合并后的资格；没有候选真值就停用旧状态。
    const changedItems = new Set([...changed, ...(data.results || []).filter((row) => row.result === "ok").map((row) => row.item)]);
    const stale = new Set([...changedItems].filter((itemId) => !Array.isArray(data.candidates?.[itemId])));
    mergeExamData(snap, data);
    for (const itemId of touched) {
      const item = snap.exam.items.find((row) => row.id === itemId);
      if (!item) continue;
      if (stale.has(itemId)) item._stale = true;
      else if (Array.isArray(data.candidates?.[itemId])) delete item._stale;
      for (const cand of item.candidates || []) {
        if (item._stale) cand._stale = true;
        else delete cand._stale;
      }
    }
    for (const task of awaiting) {
      if (settled.includes(task)) continue;
      task.cand = snap.exam.items.find((item) => item.id === task.item)?.candidates?.find((cand) => cand.id === task.entry.id) || null;
      if (!task.cand) continue;
      task.before = optimisticChange(task.cand, task.entry);
      task.dismissedBefore = task.cand._dismissed || false;
      task.cand._pending = (task.cand._pending || 0) + 1;
      if (dismissalFor(task.entry.action) && !task.entry.resolve) task.cand._dismissed = true;
    }
    const drifted = new Set();
    for (let index = 0; index < settled.length; index++) {
      const task = settled[index];
      if ((data.results || [])[index]?.result === "ok") continue;
      drifted.add(task.item);  // 失败重建本题，不能按旧 DOM 移动记录覆盖后续操作的终态。
      if (task.rowRemoval) task.rowRemoval.purge();
      for (const ctx of task.moves) purgeRemoval(ctx);
    }
    for (const itemId of touched) {
      const item = snap.exam.items.find((row) => row.id === itemId);
      if (item && (!data.pools?.[itemId] || WR.pending.some((task) => task.snap === snap && task.item === itemId))) item.pool = localPool(item);
      if (!item || before.get(itemId) !== pack(item)) drifted.add(itemId);
    }
    if (stale.size && !snap._poolRebuildNeeded) refreshExamSnapshot(snap);
    if (V.snap !== snap) return;
    rebindCtxs();
    if (V.page !== "review")
      for (const ctxs of V.cards.values()) for (const ctx of ctxs) if (touched.has(ctx.item.id)) paintCandidate(ctx);
    renderHeader();
    if (!drifted.size) return;
    if (V.page === "review") renderReviewList();
    else if (V.page === "feedback") renderFeedback();
    else if (V.page === "item" && drifted.has(V.item)) renderItem();
    else if (V.page === "all") { for (const itemId of drifted) rebuildAllItem(itemId); }
    else if (V.page === "list") { renderStats(); renderList(); }
  }
  // 批量写入（工具行整题操作与手动挂载）：不乐观、连成串行队列；响应合并只重画漂移处。
  async function applyBatch(entries, options = {}) {
    const snap = options.snap || V.snap;
    if (!snap || !entries.length || !reviewReady(snap, entries.map((entry) => entry.item))) return null;
    if (!W.served()) { W.showToast("题池操作需要通过工作台服务打开", false); return null; }
    entries = entries.map((entry) => resolutionEntry(snap,
      snap.exam.items.find((item) => item.id === entry.item)?.candidates?.find((cand) => cand.id === entry.id), entry));
    if (entries.some((entry) => !entry)) return null;
    flushOpen();  // 先发掉防抖窗里的待写批量，串行顺序与操作顺序一致
    const examId = snap.exam.exam;
    WR.active++;
    snap._writing = (snap._writing || 0) + 1;
    paintBusy();
    try {
      return await WR.enqueue(async () => {
        try {
          const data = await postApi("exam/decide", {exam: examId, decisions: entries});
          harmonize(data, snap);
          noteResolvedFeedback(snap, entries, data);
          const failed = (data.results || []).filter((row) => row.result !== "ok");
          const stale = snap.exam.items.some((item) => item._stale && entries.some((entry) => entry.item === item.id));
          const bits = [stale ? "决定已保存，数据未刷新，刷新后继续审核"
            : !failed.length && options.done ? options.done(data) : `已写入 ${data.applied ?? 0} 条决定`];
          if (failed.length) bits.push(`${failed.length} 条未应用：${failed[0].detail || "失败"}`);
          if (data.shortage_warnings?.length) bits.push(data.shortage_warnings[0]);
          if (data.snapshot && !data.snapshot.ok) bits.push("页面快照未刷新");
          W.showToast(bits.join("；"), !failed.length);
          if (V.snap === snap && options.after) options.after(data);
          return data;
        } catch (error) {
          W.showToast(`没有保存：${error.message}`, false);
          return null;
        }
      });
    } finally {
      WR.active--;
      snap._writing--;
      paintBusy();
      maybeOpenFeedback(snap);
    }
  }

  /* ---------------- 待复核清单页：冲突 → 仅 AI 建议（低置信在前）→ 未决定 → 已决定 ---------------- */
  function openReviewList() {
    if (!V.snap) return;
    if (!W.served()) { W.showToast("待复核清单需要通过工作台服务打开", false); return; }
    RV.active = true;
    // 教师只复核残差：默认落在冲突，无冲突落仅 AI 建议，不要把全部候选怼到老师面前
    const counts = reviewCounts(V.snap.exam.items);
    RV.filter = counts.conflict ? "conflict" : (counts.agent ? "agent" : "");
    RV.index = 0;
    if (RV.filter === "conflict") {
      location.hash = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/冲突`;
      return;
    }
    const prev = V.page;
    V.page = "review";
    applyPage(prev);
  }
  function renderReviewList(restoreFocus = true) {
    if (!V.snap) return;
    const active = document.activeElement, focused = active?.closest?.(".review-row");
    const refocus = restoreFocus && focused ? {item: focused.dataset.item, cand: focused.dataset.cand, action: active.dataset.action} : null;
    V.cards = new Map();
    const wrap = W.el("div", "exam-review");
    wrap.id = "exam-review";
    wrap.setAttribute("aria-busy", String(writingNow()));
    const bar = W.el("div", "review-bar");
    bar.append(W.el("strong", "", "待复核清单"));
    const filters = W.el("div", "segmented review-filters"); filters.setAttribute("role", "group"); filters.setAttribute("aria-label", "审核过滤器");
    const counts = reviewCounts(V.snap.exam.items);
    for (const filter of REVIEW_FILTERS) {
      const button = W.el("button", "", `${filter.label} ${filter.key ? counts[filter.key] : counts[""]}`);
      button.type = "button"; button.dataset.filter = filter.key;
      button.setAttribute("aria-pressed", String(RV.filter === filter.key));
      button.addEventListener("click", () => {
        RV.filter = filter.key; RV.index = 0;
        history.replaceState(null, "", `#/exam/${encodeURIComponent(V.snap.exam.exam)}${filter.key === "conflict" ? "/冲突" : ""}`);
        renderReviewList(); paintViewSwitch();
      });
      filters.append(button);
    }
    bar.append(filters);
    const decidedByAgent = (V.snap.exam.items || []).reduce((total, item) =>
      total + (item.candidates || []).filter((cand) => cand.by === "agent").length, 0);
    if (decidedByAgent) {
      bar.append(W.el("span", "review-hint",
        `AI 已预审并生效 ${decidedByAgent} 条，无需逐条全看：先看冲突 ${counts.conflict} 条，再按需抽查“仅 AI 建议”`));
    }
    const quit = W.el("button", "text-button", "返回题目"); quit.type = "button";
    quit.addEventListener("click", backToList);
    bar.append(quit);
    const feedback = W.el("a", "capsule compact secondary", "集中填写原因");
    feedback.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/反馈`;
    bar.append(feedback);
    wrap.append(bar);
    const staleItems = V.snap.exam.items.filter((item) => item._stale);
    if (staleItems.length) wrap.append(snapshotNotice(V.snap, staleItems));
    RV.rows = reviewRows();
    RV.index = RV.rows.length ? Math.max(0, Math.min(RV.index, RV.rows.length - 1)) : 0;
    $("exam-count").textContent = "待复核清单" + (RV.rows.length ? ` · ${RV.index + 1} / ${RV.rows.length} 条` : "");
    document.title = `待复核清单 · ${V.snap.exam.exam} 试卷分析 · 教学工作台`;
    const list = W.el("ol", "review-rows" + (RV.filter === "conflict" ? " conflict-rows" : " grouped"));
    if (RV.rows.length) RV.rows.forEach((row, index) => list.append(row.state === "conflict" ? conflictRow(row, index === RV.index) : reviewRow(row, index === RV.index)));
    else {
      const empty = W.el("li", "exam-empty-row");
      empty.append(W.el("span", "", RV.filter ? `没有${REVIEW_FILTERS.find((entry) => entry.key === RV.filter).label}的候选` : "这次考试还没有题池候选"));
      list.append(empty);
    }
    wrap.append(list);
    wrap.append(W.el("p", "review-kbd", RV.filter === "conflict"
      ? "j/k 上下 · Enter 收录 · x 不收录 · Tab 逐项操作 · Esc 返回题目；全部裁决保存后自动进入集中原因页"
      : "j/k 上下 · Enter 收录 · x 排除 · 1–5 设优先级 · 点一行进题页定位该候选 · Esc 返回题目"));
    $("exam-groups").replaceChildren(wrap);
    if (refocus) {
      const row = list.querySelector(`li[data-item="${CSS.escape(refocus.item)}"][data-cand="${CSS.escape(refocus.cand)}"]`)
        || list.querySelector(".is-current");
      (row?.querySelector(`[data-action="${refocus.action}"]:not(:disabled)`) || row?.querySelector("h3, button"))?.focus({preventScroll: true});
    }
  }
  function conflictRow(row, current) {
    const {item, cand} = row;
    const li = W.el("li", "review-row review-conflict" + (current ? " is-current" : ""));
    li.dataset.item = item.id; li.dataset.cand = cand.id;
    const title = W.el("h3", "conflict-title", `${itemTitle(item)} · 候选 ${cand.id}`); title.tabIndex = -1;
    li.append(title);
    const pair = W.el("div", "conflict-pair");
    const paper = W.el("section", "conflict-paper");
    paper.append(W.el("h4", "pool-block-head", "原卷题"), questionBlock(item));
    const candidate = W.el("section", "conflict-candidate");
    candidate.append(W.el("h4", "pool-block-head", "候选题与裁决"),
      candidateCard({snap: V.snap, item, cand, host: "conflict", detail: true}));
    pair.append(paper, candidate); li.append(pair);
    li.addEventListener("focusin", () => {
      const index = RV.rows.findIndex((entry) => entry.item.id === item.id && entry.cand.id === cand.id);
      if (index >= 0) {
        RV.index = index;
        for (const node of $("exam-groups").querySelectorAll(".review-row"))
          node.classList.toggle("is-current", node.dataset.item === item.id && node.dataset.cand === cand.id);
        $("exam-count").textContent = `待复核清单 · ${index + 1} / ${RV.rows.length} 条`;
      }
    });
    return li;
  }
  function reviewRow(row, current) {
    const {item, cand, state} = row;
    const li = W.el("li", "review-row" + (current ? " is-current" : ""));
    li.dataset.item = item.id;
    li.dataset.cand = cand.id;
    const button = W.el("button", "review-row-btn");
    button.type = "button";
    button.addEventListener("click", () => openCandidate(row));
    const no = W.el("span", "exam-no" + (shortLabel(item).length > 3 ? " is-long" : ""), shortLabel(item));
    no.setAttribute("aria-hidden", "true");
    const main = W.el("span", "review-row-main");
    const top = W.el("span", "review-row-top");
    top.append(W.el("span", "review-row-item", itemTitle(item)), W.el("span", "q-id", cand.id),
               W.el("span", `q-chip review-state is-${state}`, REVIEW_STATE[state]));
    if (cand.by) top.append(W.el("span", `q-chip by-badge is-${cand.by}`, decisionByText(cand)));
    main.append(top);
    const sub = W.el("span", "review-row-sub");
    const review = cand.agent_review;
    if (review) {
      const status = agentStatus(cand);
      const ai = W.el("span", "review-reason",
        "AI 建议" + (status === "confirmed" ? "收录" : status === "excluded" ? "排除" : review.stars ? `打 ${review.stars} 星` : "")
        + (review.confidence ? ` · ${review.confidence}置信` : "") + (review.reason ? `：${review.reason}` : ""));
      ai.title = ai.textContent;
      sub.append(ai);
    }
    if (cand.stars) sub.append(W.el("span", "", `${cand.stars} 星`));
    if (cand.status === "excluded") sub.append(W.el("span", "", "已排除"));
    else if (cand.target_mismatch) sub.append(W.el("span", "", "标签已变，待复核"));
    else if (selectedHere(cand)) sub.append(W.el("span", "", "已收录"));
    else if (cand.status === "confirmed") sub.append(W.el("span", "", "收录未生效，待复核"));
    if (!review && !sub.children.length) sub.append(W.el("span", "review-reason", "还没有 AI 意见与教师决定"));
    main.append(sub);
    button.append(no, main, W.glyph("exam-chevron", CHEVRON));
    li.append(button);
    if (item._stale) {
      const title = W.el("span", "review-row-item", itemTitle(item));
      li.replaceChildren(title, snapshotNotice(V.snap, [item]));
    }
    return li;
  }
  // 点清单行进题页并定位到这条候选（滚动 + 高亮闪烁一次）
  function openCandidate(row) {
    RV.active = true;
    V.focus = {item: row.item.id, cand: row.cand.id};
    const target = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/${encodeURIComponent(row.item.id)}`;
    if (location.hash === target) {
      V.located = {item: row.item.id, cand: row.cand.id};
      applyPage(V.page);
    } else location.hash = target;
  }
  function backToList() {
    if (!V.snap) return;
    RV.active = false;
    const root = `#/exam/${encodeURIComponent(V.snap.exam.exam)}`;
    if (location.hash === root) { const prev = V.page; V.page = "list"; applyPage(prev); }
    else location.hash = root;
  }
  function backToReview() {
    if (!V.snap) return;
    if (RV.filter === "conflict") { location.hash = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/冲突`; return; }
    const root = `#/exam/${encodeURIComponent(V.snap.exam.exam)}`;
    if (location.hash !== root) history.replaceState(null, "", root);
    const prev = V.page;
    V.page = "review";
    applyPage(prev);
  }
  function moveReview(delta) {
    const rows = reviewRows();
    if (!rows.length) return;
    RV.index = Math.max(0, Math.min(RV.index + delta, rows.length - 1));
    renderReviewList(false);
    const current = $("exam-groups").querySelector(".review-row.is-current");
    current?.scrollIntoView({block: "nearest"});
    current?.querySelector("h3, button")?.focus({preventScroll: true});
  }
  function actOnRow(action, stars) {
    const rows = reviewRows();
    const row = rows[RV.index];
    if (!row) return;
    if (!reviewReady(V.snap, [row.item.id])) return;
    if (candidateState(row.cand) !== "conflict") {
      if (action === "confirm" && row.cand.status === "confirmed" && selectedHere(row.cand)) return moveReview(1);
      if (action === "exclude" && row.cand.status === "excluded") return moveReview(1);
    }
    const entry = {item: row.item.id, id: row.cand.id, action};
    if (action === "star") entry.stars = stars;
    const done = {confirm: `已收录 ${row.cand.id}`, exclude: `已排除 ${row.cand.id}`}[action] || `${row.cand.id} 已打 ${stars} 星`;
    // 收录/排除的行立刻走出清单（RV.index 不动，剩下的行自然顶上）；写盘在后台串行跑。
    return queueDecide(row.item, row.cand, entry, {message: () => done});
  }
  // 列表上方的大入口：用户看的是每行「入选 n · 池 N」（候选池计数），必须解释那不是待审数量
  function reviewRows() {
    return (buildQueue(V.snap.exam.items, RV.filter) || []).filter((row) => row.state === "conflict" || !row.cand._dismissed);
  }
  // AI 题目标签与题池裁决是两条独立审核线。教师把题目标为未匹配后，旧 AI 标签不再显示在这张清单里；
  // 仍是 topic_by=agent 的题先在这里确认，确认后才变成教师标签并参与后续重建。
  function aiLabelRows() {
    return (V.snap?.exam.items || []).filter((item) => !item.container && item.topic_by === "agent" && item.topic);
  }
  function mergeApprovedLabel(snap, item, data) {
    const source = data?.item || data?.items?.[item.id] || data?.labels?.[item.id];
    if (source && typeof source === "object") {
      for (const key of ["lesson_id", "topic", "topic_by", "topic_state", "subs"]) {
        if (Object.hasOwn(source, key)) item[key] = source[key];
      }
      // 审核动作的语义固定是教师确认；回执若只回显原 AI 来源，也不能让审核区再次出现。
      item.topic_by = "teacher";
      delete item.topic_state;
    } else {
      // 兼容只返回 applied/ok 的旧服务：当前 AI 标签就是教师要确认的标签。
      item.topic_by = "teacher";
      delete item.topic_state;
    }
    if (data?.snapshot?.exam?.items) {
      const fresh = data.snapshot.exam.items.find((row) => row.id === item.id);
      if (fresh) Object.assign(item, fresh);
    }
    // Snapshot may be generated from the old AI label before the teacher write is reflected.
    item.topic_by = "teacher";
    delete item.topic_state;
    mergeExamData(snap, data || {});
  }
  async function approveAiLabel(item) {
    if (!V.snap || item._labelReviewPending || !reviewReady(V.snap, [item.id])) return;
    const snap = V.snap, exam = snap.exam.exam;
    item._labelReviewPending = true;
    if (V.page === "label-review") renderLabelReview(); else renderList();
    flushOpen();
    try {
      const data = await WR.enqueue(() => postApi("exam/label-approve", {exam, item: item.id}));
      mergeApprovedLabel(snap, item, data);
      if (data?.pool_rebuilt === false || data?.snapshot?.ok === false
          || (data?.pool_rebuilt !== true && !data?.candidates && !data?.pools)) {
        item._stale = true; snap._poolRebuildNeeded = true;
      }
      W.showToast(`已确认 ${itemTitle(item)} 的 AI 标签「${item.topic || "未匹配"}」`, true);
    } catch (error) {
      W.showToast(`AI 标签未保存：${error.message}`, false);
    } finally {
      delete item._labelReviewPending;
      if (V.snap === snap && V.page === "list") renderList();
      else if (V.snap === snap && V.page === "label-review") renderLabelReview();
    }
  }
  function aiLabelReviewEntry() {
    const rows = aiLabelRows();
    const entry = W.el("button", "review-entry ai-label-review-entry"); entry.type = "button";
    entry.id = "exam-label-review-entry";
    entry.setAttribute("aria-label", "打开 AI 标签审核");
    entry.append(W.el("span", "review-entry-title", `AI 标签待审核 · ${rows.length} 题`),
                 W.el("span", "review-entry-sub", "打开题目后逐条判断 AI 标签是否正确"),
                 W.el("span", "review-entry-go", "进入审核 →"));
    entry.addEventListener("click", () => { location.hash = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/标签审核`; });
    return entry;
  }
  function ensureLabelReviewEntry() {
    let panel = $("exam-label-review-entry");
    const rows = aiLabelRows();
    const show = V.page === "list" && rows.length > 0;
    if (!show) { if (panel) panel.hidden = true; return; }
    const fresh = aiLabelReviewEntry();
    if (!panel) {
      panel = fresh;
      const anchor = $("exam-review-entry") || $("exam-groups");
      if (anchor?.insertAdjacentElement) anchor.insertAdjacentElement("beforebegin", panel);
      else anchor?.parentNode?.insertBefore(panel, anchor);
    } else {
      panel.replaceChildren(...fresh.children);
      panel.hidden = false;
    }
  }
  function labelReviewCard(item) {
    const card = W.el("article", "ai-label-review-card");
    card.dataset.item = item.id;
    const pending = Boolean(item._labelReviewPending);
    card.setAttribute("aria-busy", String(pending));
    const head = W.el("div", "ai-label-review-card-head");
    const title = W.el("div", "ai-label-review-card-title");
    title.append(W.el("h3", "", itemTitle(item)), W.el("span", "q-id", item.id));
    const suggestion = W.el("p", "ai-label-review-label", `AI 建议：${item.topic || "未匹配"}`);
    if (item.lesson_id) suggestion.append(W.el("span", "ai-label-review-lesson", ` · ${item.lesson_id}`));
    title.append(suggestion); head.append(title);
    const actions = W.el("div", "ai-label-review-actions");
    const approve = W.el("button", `capsule compact primary${pending ? " is-busy" : ""}`, pending ? "保存中…" : "正确，采用此标签");
    approve.type = "button"; approve.disabled = pending; approve.setAttribute("aria-busy", String(pending));
    approve.addEventListener("click", () => approveAiLabel(item));
    const edit = W.el("button", "capsule compact secondary", "错误，修改标签"); edit.type = "button";
    edit.disabled = Boolean(item._labelReviewPending); edit.addEventListener("click", () => openLabelDialog(item));
    const open = W.el("a", "text-button", "打开题目"); open.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/${encodeURIComponent(item.id)}`;
    actions.append(approve, edit, open); head.append(actions); card.append(head);
    card.append(questionBlock(item));
    return card;
  }
  function renderLabelReview() {
    const rows = aiLabelRows();
    const wrap = W.el("section", "exam-label-review-page");
    wrap.id = "exam-label-review";
    wrap.setAttribute("aria-label", "AI 标签审核");
    const bar = W.el("div", "label-review-page-bar");
    bar.append(W.el("strong", "ai-label-review-title", `AI 标签待审核 · ${rows.length} 题`),
      W.el("span", "ai-label-review-note", "请先看原题，再决定是否采用 AI 标签"));
    const back = W.el("a", "text-button", "返回题目"); back.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}`; bar.append(back);
    wrap.append(bar);
    if (!rows.length) wrap.append(W.el("div", "exam-empty-row", "没有待审核的 AI 标签"));
    else {
      const list = W.el("div", "ai-label-review-cards");
      rows.forEach((item) => list.append(labelReviewCard(item)));
      wrap.append(list);
    }
    $("exam-count").textContent = `AI 标签待审核 · ${rows.length} 题`;
    document.title = `AI 标签审核 · ${V.snap.exam.exam} 试卷分析 · 教学工作台`;
    $("exam-groups").replaceChildren(wrap);
  }
  function ensureReviewEntry() {
    const rows = V.snap?.exam.items || [];
    const hasCandidates = rows.some((item) => (item.candidates || []).length);
    const show = hasCandidates && V.page === "list";
    let entry = $("exam-review-entry");
    if (!entry) {
      entry = W.el("button", "review-entry"); entry.type = "button"; entry.id = "exam-review-entry";
      entry.addEventListener("click", openReviewList);
      $("exam-groups").insertAdjacentElement("beforebegin", entry);
    }
    entry.hidden = !show;
    if (!show) return;
    const counts = reviewCounts(rows);
    const decidedByAgent = rows.reduce((total, item) =>
      total + (item.candidates || []).filter((cand) => cand.by === "agent").length, 0);
    const title = W.el("span", "review-entry-title",
      counts.conflict ? `题池审核：${counts.conflict} 条冲突等你裁决` : "题池审核：没有冲突，可按需抽查");
    const parts = [];
    if (decidedByAgent) parts.push(`AI 已预审并生效 ${decidedByAgent} 条（不用逐条看）`);
    parts.push(`仅 AI 建议 ${counts.agent} · 未决定 ${counts.undecided}`);
    parts.push("每行的「池 N」是候选池总量，不是待审数量");
    entry.replaceChildren(title, W.el("span", "review-entry-sub", parts.join(" · ")),
      W.el("span", "review-entry-go", "打开待复核清单 ›"));
  }

  /* ---------------- 已保存裁决：集中补原因，再交给 agent 处理 ---------------- */
  const FEEDBACK_STATES = [["awaiting_reason", "待补原因"], ["pending", "待 agent"], ["done", "已处理"]];
  const FEEDBACK_REASONS = ["考查目标不同", "解题方法不同", "难度不合适", "题目条件或结论不同", "题干或解析有误", "同类题判断合理"];
  const FB = {drafts: new Map(), filters: new Map(), errors: new Map()};
  function feedbackDrafts(exam) {
    if (!FB.drafts.has(exam)) {
      let saved = {};
      try { saved = JSON.parse(sessionStorage.getItem(`exam-feedback-drafts:${exam}`) || "{}"); } catch (_) { /* 内存草稿仍可用。 */ }
      FB.drafts.set(exam, new Map(Object.entries(saved || {}).filter(([, row]) =>
        row && typeof row.value === "string" && Number.isInteger(row.revision))));
    }
    return FB.drafts.get(exam);
  }
  function persistFeedbackDrafts(exam) {
    try { sessionStorage.setItem(`exam-feedback-drafts:${exam}`, JSON.stringify(Object.fromEntries(feedbackDrafts(exam)))); }
    catch (_) { W.showToast("浏览器未能暂存草稿，请在离开页面前保存原因", false); }
  }
  function setFeedbackDraft(snap, record, value) {
    const drafts = feedbackDrafts(snap.exam.exam), previous = drafts.get(record.id);
    drafts.set(record.id, {value, revision: previous?.revision ?? record.revision});
    persistFeedbackDrafts(snap.exam.exam);
    paintFeedbackSave(snap);
  }
  function feedbackUpdates(snap) {
    const drafts = feedbackDrafts(snap.exam.exam);
    return (snap.exam.feedback || []).filter((record) => drafts.has(record.id) && drafts.get(record.id).value !== (record.teacher_reason || ""))
      .map((record) => ({id: record.id, action: "reason", expected_revision: drafts.get(record.id).revision,
        teacher_reason: drafts.get(record.id).value}));
  }
  function feedbackCounts(snap) {
    if (snap.exam.feedback_counts) return snap.exam.feedback_counts;
    const counts = {awaiting_reason: 0, pending: 0, done: 0};
    for (const record of snap.exam.feedback || []) if (record.state in counts) counts[record.state]++;
    return counts;
  }
  function paintFeedbackSave(snap) {
    if (V.snap !== snap || V.page !== "feedback") return;
    const button = $("feedback-save");
    if (!button) return;
    const dirty = feedbackUpdates(snap).length;
    button.disabled = Boolean(snap._feedbackSaving) || !dirty;
    button.textContent = snap._feedbackSaving ? "正在保存原因…" : `保存全部原因${dirty ? `（${dirty} 条）` : ""}`;
  }
  async function saveFeedback(snap = V.snap) {
    if (!snap || snap._feedbackSaving) return;
    if (!W.served()) { W.showToast("保存原因需要通过工作台服务打开", false); return; }
    const updates = feedbackUpdates(snap);
    if (!updates.length) return;
    snap._feedbackSaving = true; paintFeedbackSave(snap);
    flushOpen();
    try {
      await WR.enqueue(async () => {
        for (let start = 0; start < updates.length; start += 200) {
          const batch = updates.slice(start, start + 200);
          const data = await postApi("exam/feedback", {exam: snap.exam.exam, updates: batch});
          mergeExamData(snap, data);
          const drafts = feedbackDrafts(snap.exam.exam);
          for (const update of batch) {
            const key = cardKey(snap.exam.exam, update.id), result = data.results?.find((row) => row.id === update.id);
            const record = snap.exam.feedback?.find((row) => row.id === update.id);
            if (result?.result !== "ok" || !record || record.revision !== result.revision) {
              FB.errors.set(key, result?.detail || "原因未保存，请刷新记录后重试");
              continue;
            }
            FB.errors.delete(key);
            const draft = drafts.get(update.id);
            if (draft?.value === update.teacher_reason) drafts.delete(update.id);
            else if (draft) draft.revision = record.revision;
          }
          persistFeedbackDrafts(snap.exam.exam);
        }
      });
      const failed = updates.filter((row) => FB.errors.has(cardKey(snap.exam.exam, row.id))).length;
      snap._feedbackNotice = failed ? `${failed} 条原因未保存，草稿已保留` : "原因已保存；空白仍待补充，非空原因已交给 agent 待办";
      W.showToast(snap._feedbackNotice, !failed);
    } catch (error) {
      snap._feedbackNotice = `原因未全部保存，草稿已保留：${error.message}`;
      W.showToast(snap._feedbackNotice, false);
    } finally {
      snap._feedbackSaving = false;
      if (V.snap === snap) { paintViewSwitch(); if (V.page === "feedback") renderFeedback(); }
    }
  }
  async function refreshFeedback(snap = V.snap) {
    if (!snap || snap._feedbackLoading || !W.served()) return;
    snap._feedbackLoading = true; snap._feedbackLoadError = "";
    if (V.snap === snap && V.page === "feedback") renderFeedback();
    flushOpen();
    try {
      await WR.enqueue(async () => {
        const items = []; let offset = 0, counts;
        while (true) {
          const response = await fetch(W.api(`exam/feedback?exam=${encodeURIComponent(snap.exam.exam)}&state=all&limit=200&offset=${offset}`), {cache: "no-store"});
          const body = await response.json().catch(() => null);
          if (!response.ok || !body?.ok || !Array.isArray(body.data?.items)) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
          const data = body.data;
          items.push(...data.items); counts = data.counts;
          if (!data.has_more) break;
          if (!data.items.length) throw new Error("反馈分页未返回内容");
          offset += data.items.length;
        }
        mergeExamData(snap, {feedback: items, feedback_counts: counts});
      });
    } catch (error) { snap._feedbackLoadError = `反馈未刷新，已保存内容与草稿仍保留：${error.message}`; }
    finally {
      snap._feedbackLoading = false;
      if (V.snap === snap) { paintViewSwitch(); if (V.page === "feedback") renderFeedback(); }
    }
  }
  function feedbackPrompt(snap) {
    const ids = (snap.exam.feedback || []).filter((record) => record.state !== "done").map((record) => record.id);
    return `请调用 exam_feedback(exam=${JSON.stringify(snap.exam.exam)}, state="open", limit=200, offset=0) 读取已保存反馈，按 has_more 翻页。\n`
      + `本次反馈 ID：${ids.join("、")}。\n`
      + "部分原因可能尚未写全，我会在对话中补充。请结合保存时的原卷题、候选题、原 AI 理由与教师裁决逐条分析，先确认缺失的信息。\n"
      + "完成实际检查或修正后，用 exam_feedback_update 以当前 revision 作为 expected_revision，写回 action=done、处理摘要 summary 和核验依据 evidence；原因仍为空或尚未完成的记录继续保留待办。";
  }
  function feedbackTime(value) {
    const stamp = new Date(value || "");
    return Number.isNaN(stamp.getTime()) ? "时间未记录" : new Intl.DateTimeFormat("zh-CN",
      {month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23"}).format(stamp);
  }
  function feedbackCard(snap, record) {
    const card = W.el("article", "feedback-card"); card.dataset.feedback = record.id;
    const head = W.el("header", "feedback-head");
    head.append(W.el("h3", "", `${itemTitle(record.paper || {id: record.item})} · ${record.candidate_id}`),
      W.el("span", "q-chip", FEEDBACK_STATES.find(([state]) => state === record.state)?.[1] || record.state));
    const meta = W.el("p", "feedback-meta", `裁决时间：${feedbackTime(record.created_at)}`);
    meta.title = `反馈编号：${record.id}`;
    card.append(head, meta);
    const choice = (status) => status === "confirmed" ? "收录" : status === "excluded" ? "不收录" : "未决定";
    card.append(W.el("p", "feedback-decision", `教师裁决：${choice(record.teacher_status)}（原意见：${choice(record.teacher_before?.status)}）`));
    card.append(W.el("p", "feedback-ai", `原 AI 意见：${choice(record.agent_review?.status)}${record.agent_review?.confidence ? ` · ${record.agent_review.confidence}置信` : ""}；${record.agent_review?.reason || "未填写理由"}`));
    const context = W.el("details", "feedback-context");
    context.append(W.el("summary", "", "查看裁决时的原卷题与候选题"));
    context.append(W.el("p", "feedback-help", "题干与意见保留，题图沿用原引用。"));
    const pair = W.el("div", "conflict-pair");
    const paper = W.el("section", "conflict-paper");
    paper.append(W.el("h4", "pool-block-head", "裁决时的原卷题"), questionBlock(record.paper || {}, record.paper?.base || snap.base));
    const candidate = W.el("section", "conflict-candidate");
    candidate.append(W.el("h4", "pool-block-head", "裁决时的候选题"));
    const frozen = window.Bank.questionCard({usable: true, reasons: [], options: [], subparts: [], figures: [], ...record.candidate});
    frozen.querySelector(".q-tools")?.remove();
    candidate.append(frozen); pair.append(paper, candidate); context.append(pair); card.append(context);
    const input = W.el("textarea", "feedback-reason"); input.rows = 3; input.maxLength = 2000;
    input.id = `reason-${record.id}`; input.dataset.feedback = record.id;
    input.value = feedbackDrafts(snap.exam.exam).get(record.id)?.value ?? record.teacher_reason ?? "";
    input.placeholder = "可稍后补充；保存非空原因后进入待 agent。";
    input.addEventListener("input", () => setFeedbackDraft(snap, record, input.value));
    const label = W.el("label", "add-field-label", "裁决原因"); label.htmlFor = input.id;
    const shortcuts = W.el("select"); shortcuts.setAttribute("aria-label", `${record.candidate_id} 的常见原因`);
    const empty = W.el("option", "", "选择常见原因（可选）"); empty.value = ""; shortcuts.append(empty);
    for (const text of FEEDBACK_REASONS) { const option = W.el("option", "", text); option.value = text; shortcuts.append(option); }
    shortcuts.addEventListener("change", () => {
      if (!shortcuts.value) return;
      input.value = `${input.value}${input.value ? "\n" : ""}${shortcuts.value}：`.slice(0, 2000);
      shortcuts.value = ""; setFeedbackDraft(snap, record, input.value); input.focus();
    });
    const reason = W.el("div", "feedback-editor"); reason.append(label, shortcuts, input); card.append(reason);
    const error = FB.errors.get(cardKey(snap.exam.exam, record.id));
    const draft = feedbackDrafts(snap.exam.exam).get(record.id);
    if (error || draft && draft.revision !== record.revision) {
      const notice = W.el("div", "exam-flag"); notice.setAttribute("role", "status");
      notice.append(W.el("p", "", error || "这条记录已更新，当前草稿仍按开始编辑时的版本保存"));
      if (draft && draft.revision !== record.revision) {
        notice.append(W.el("p", "", `服务器已保存的原因：${record.teacher_reason || "尚未填写"}`));
        const retry = W.el("button", "capsule compact secondary", "保留草稿并采用当前版本"); retry.type = "button";
        retry.addEventListener("click", () => {
          draft.revision = record.revision; FB.errors.delete(cardKey(snap.exam.exam, record.id));
          persistFeedbackDrafts(snap.exam.exam); renderFeedback();
        });
        notice.append(retry);
      }
      card.append(notice);
    }
    if (record.receipts?.length) {
      const receipts = W.el("details", "feedback-receipts");
      receipts.append(W.el("summary", "", `处理回执 ${record.receipts.length} 条`));
      for (const receipt of record.receipts) {
        const row = W.el("div", "feedback-receipt");
        row.append(W.el("p", "feedback-meta", `${receipt.action === "done" ? "处理完成" : "重新打开"} · ${feedbackTime(receipt.at)} · ${receipt.by || "agent"}`),
          W.el("p", "", receipt.summary || ""), W.el("p", "", `核验依据：${receipt.evidence || "未填写"}`));
        receipts.append(row);
      }
      card.append(receipts);
    }
    return card;
  }
  function renderFeedback() {
    const snap = V.snap;
    if (!snap) return;
    const active = document.activeElement, focusId = active?.dataset?.feedback;
    const focusAction = active?.dataset?.feedbackAction;
    const selection = focusId ? [active.selectionStart, active.selectionEnd] : null;
    V.cards = new Map();
    const wrap = W.el("div", "exam-feedback"); wrap.id = "exam-feedback"; wrap.tabIndex = -1;
    const counts = feedbackCounts(snap), exam = snap.exam.exam;
    const filter = FB.filters.get(exam) || (counts.awaiting_reason ? "awaiting_reason" : counts.pending ? "pending" : "done");
    const bar = W.el("div", "feedback-bar");
    const back = W.el("a", "capsule compact secondary", `继续裁决（${reviewCounts(snap.exam.items).conflict} 条冲突）`);
    back.href = `#/exam/${encodeURIComponent(exam)}/冲突`;
    const save = W.el("button", "capsule compact", "保存全部原因"); save.type = "button"; save.id = "feedback-save";
    save.dataset.feedbackAction = "save";
    save.addEventListener("click", () => saveFeedback(snap));
    const copy = W.el("button", "capsule compact secondary", "复制给 agent"); copy.type = "button";
    copy.dataset.feedbackAction = "copy";
    copy.disabled = !(snap.exam.feedback || []).some((record) => record.state !== "done");
    copy.addEventListener("click", () => W.copyText(feedbackPrompt(snap), copy, "已复制反馈 ID 与读取方法"));
    const refresh = W.el("button", "text-button", snap._feedbackLoading ? "正在刷新…" : "刷新反馈"); refresh.type = "button";
    refresh.dataset.feedbackAction = "refresh";
    refresh.disabled = Boolean(snap._feedbackLoading); refresh.addEventListener("click", () => refreshFeedback(snap));
    bar.append(back, save, copy, refresh); wrap.append(bar);
    wrap.append(W.el("p", "feedback-help", "先完成全部裁决，再集中填写原因；也可先填写，稍后继续裁决。空白原因留待补充，复制给 agent 只包含已保存的反馈。"));
    const filters = W.el("div", "segmented feedback-filters"); filters.setAttribute("role", "group"); filters.setAttribute("aria-label", "反馈状态");
    for (const [state, label] of FEEDBACK_STATES) {
      const button = W.el("button", "", `${label} ${counts[state] || 0}`); button.type = "button";
      button.dataset.feedbackAction = `filter-${state}`;
      button.setAttribute("aria-pressed", String(filter === state));
      button.addEventListener("click", () => { FB.filters.set(exam, state); renderFeedback(); }); filters.append(button);
    }
    wrap.append(filters);
    if (snap._feedbackLoadError || snap._feedbackNotice) {
      const notice = W.el("p", snap._feedbackLoadError ? "exam-flag" : "feedback-help", snap._feedbackLoadError || snap._feedbackNotice);
      notice.setAttribute("role", "status"); wrap.append(notice);
    }
    const rows = (snap.exam.feedback || []).filter((record) => record.state === filter);
    for (const record of rows) wrap.append(feedbackCard(snap, record));
    if (!rows.length) wrap.append(W.el("p", "pool-empty", snap._feedbackLoading ? "正在读取已保存的反馈…"
      : snap._feedbackLoadError ? "暂时无法读取完整反馈，请点刷新反馈重试。" : "这个状态下没有反馈；原因与处理进度会保留在本考次。"));
    $("exam-count").textContent = `反馈待办 ${(counts.awaiting_reason || 0) + (counts.pending || 0)}`;
    document.title = `反馈待办 · ${exam} 试卷分析 · 教学工作台`;
    $("exam-groups").replaceChildren(wrap); paintFeedbackSave(snap);
    if (focusId) {
      const input = $("exam-groups").querySelector(`textarea[data-feedback="${CSS.escape(focusId)}"]`);
      input?.focus({preventScroll: true});
      if (input && selection.every(Number.isInteger)) input.setSelectionRange(...selection);
      else if (!input) wrap.focus({preventScroll: true});
    } else if (focusAction) {
      (wrap.querySelector(`[data-feedback-action="${CSS.escape(focusAction)}"]:not(:disabled)`) || wrap).focus({preventScroll: true});
    }
  }

  /* ---------------- 题页：原卷题卡、已入选、候选池 ---------------- */
  function currentItem() {
    return V.snap?.exam.items.find((row) => row.id === V.item) || null;
  }
  function hostOf(groups, cand) {
    if (groups.review.includes(cand)) return "review";
    if (groups.selected.includes(cand)) return "selected";
    if (cand.status === "excluded") return "excluded";
    return "all";
  }
  function cardOf(itemId, candId) {
    const ctxs = V.cards.get(cardKey(itemId, candId)) || [];
    return (ctxs.find((ctx) => ctx.detail) || ctxs[0])?.card || null;
  }
  // 定位候选落在折叠的已排除或分页之外时，先把那部分画出来再滚动定位
  function ensureLocatedVisible(item, cand) {
    if (cand.status === "excluded") setExcludedOpen(item, true);
    const index = (item.candidates || []).indexOf(cand);
    if (index >= 0 && index >= allShownOf(item)) setAllShown(item, Math.ceil((index + 1) / PAGE) * PAGE);
  }
  function renderItem() {
    const item = currentItem();
    if (!item) return;
    const flashCand = V.focus?.item === item.id ? V.focus.cand : null;
    if (flashCand) {
      const cand = (item.candidates || []).find((row) => row.id === flashCand);
      if (cand) ensureLocatedVisible(item, cand);
    } else if (V.scrollLocated && V.located?.item === item.id) {
      // 待复核/题池定位也可能指向默认折叠的已排除候选，先展开其所在区块再滚动。
      const cand = (item.candidates || []).find((row) => row.id === V.located.cand);
      if (cand) ensureLocatedVisible(item, cand);
    }
    V.focus = null;
    V.cards = new Map();
    const groups = poolGroups(item);
    const locatedCand = V.located && V.located.item === item.id ? (item.candidates || []).find((row) => row.id === V.located.cand) : null;
    const detailHost = locatedCand ? hostOf(groups, locatedCand) : null;
    const wrap = W.el("div", "exam-detail");
    wrap.id = "exam-detail";
    wrap.setAttribute("aria-busy", String(writingNow()));
    const back = W.el("p", "exam-back");
    const toList = W.el("a", "capsule compact secondary", "‹ 全部题目");
    toList.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}`;
    back.append(toList);
    const toAll = W.el("a", "capsule compact secondary", "整卷总览");
    toAll.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/全部`;
    toAll.title = "一滚到底看整卷每题的题卡与题池";
    back.append(toAll);
    if (RV.active) {
      const listBtn = W.el("button", "text-button back-to-review", "‹ 待复核清单"); listBtn.type = "button";
      listBtn.addEventListener("click", backToReview);
      back.append(listBtn);
    }
    wrap.append(back);
    const head = W.el("div", "exam-detail-head");
    head.append(W.el("h2", "", itemTitle(item)), itemChips(item, true));
    wrap.append(head);
    // 同一大题各小问的切换条（解答题小问页才有）：大题号前缀 + 各问胶囊，当前问实心并标 aria-current。
    const family = groupOf(item.id);
    if (family && family.items.length > 1) {
      const nav = W.el("div", "part-nav");
      nav.setAttribute("aria-label", `${groupTitle(family)}各小问`);
      nav.append(W.el("span", "part-nav-label", groupTitle(family)));
      for (const sibling of family.items) {
        const current = sibling.id === item.id;
        const capsule = W.el("a", "capsule compact" + (current ? "" : " secondary"), partNo(family, sibling));
        capsule.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/${encodeURIComponent(sibling.id)}`;
        capsule.title = sibling.label || sibling.id;
        if (current) capsule.setAttribute("aria-current", "true");
        nav.append(capsule);
      }
      wrap.append(nav);
    }
    wrap.append(questionBlock(item));
    if (item._stale) {
      wrap.append(snapshotNotice(V.snap, [item]));
      $("exam-count").textContent = `${itemTitle(item)} · 数据待刷新`;
      $("exam-groups").replaceChildren(wrap);
      return;
    }
    wrap.append(poolTools(item));
    $("exam-count").textContent = `${itemTitle(item)} · 入选 ${groups.selected.length} · 池 ${item.pool?.usable ?? 0}`;
    document.title = `${itemTitle(item)} · ${V.snap.exam.exam} 试卷分析 · 教学工作台`;
    // 已入选区（选题只从这里取）
    const selectedBlock = W.el("section", "pool-block");
    selectedBlock.setAttribute("aria-label", `${itemTitle(item)} 已入选的同类题`);
    const selectedHead = W.el("h3", "pool-block-head");
    selectedHead.append(W.el("span", "", "已入选的同类题"), W.el("span", "group-count js-selected-count", `${groups.selected.length} 道`),
                        W.el("span", "pool-block-note", "出卷选题从这里取"));
    selectedBlock.append(selectedHead);
    // 列表常建（可空），空态文案按有无卡切换；乐观搬迁直接往列表里插卡，无需重建区块。
    const selectedEmpty = W.el("p", "pool-empty js-selected-empty", "还没有入选的同类题：从下面候选池里收录，或用手动加入。");
    selectedEmpty.hidden = Boolean(groups.selected.length);
    const selectedList = W.el("div", "question-stack pool-list");
    selectedList.dataset.list = "selected";
    groups.selected.forEach((cand, index) => selectedList.append(candidateCard({snap: V.snap, item, cand, index, host: "selected", detail: detailHost === "selected" && locatedCand === cand})));
    selectedBlock.append(selectedEmpty, selectedList);
    wrap.append(selectedBlock);
    // 候选池区：待复核（含冲突置顶）→ 已排除（默认折叠）→ 其他未收录候选（分页）。
    const poolBlock = W.el("section", "pool-block");
    poolBlock.setAttribute("aria-label", `${itemTitle(item)} 的候选池`);
    const poolHead = W.el("div", "pool-head");
    const poolTitle = W.el("h3", "pool-title");
    poolTitle.append(W.el("span", "", "候选池"), W.el("span", "pool-total", `${item.pool?.usable ?? 0} 道`));
    if (item.pool?.shortage) poolTitle.append(W.el("span", "q-chip warn", "题池不足"));
    poolHead.append(poolTitle, W.el("p", "pool-stats", poolStatsText(item)));
    poolBlock.append(poolHead);
    if (item.pool_reason) poolBlock.append(W.el("p", "exam-flag", item.pool_reason));
    if (!groups.all.length) poolBlock.append(W.el("p", "pool-empty", "没有候选题"));
    const reviewHead = W.el("h4", "pool-block-head js-review-head");
    reviewHead.append(W.el("span", "", "待复核"), W.el("span", "group-count js-review-count", `${groups.review.length} 道`));
    reviewHead.hidden = !groups.review.length;
    const reviewEmpty = W.el("p", "pool-empty js-review-empty", "待复核清零：冲突与 AI 建议都处理完了");
    reviewEmpty.hidden = Boolean(groups.review.length);
    const reviewList = W.el("div", "question-stack pool-list");
    reviewList.dataset.list = "review";
    groups.review.forEach((cand, index) => reviewList.append(candidateCard({snap: V.snap, item, cand, index, host: "review", detail: detailHost === "review" && locatedCand === cand})));
    poolBlock.append(reviewHead, reviewEmpty, reviewList);
    if (groups.excluded.length) {
      const fold = W.el("div", "pool-fold");
      const foldBtn = W.el("button", "text-button disclosure-text pool-fold-btn js-fold-label", `已排除 ${groups.excluded.length} 道`);
      foldBtn.type = "button";
      let body = null;
      const setFold = (open) => {
        setExcludedOpen(item, open);
        foldBtn.setAttribute("aria-expanded", String(open));
        if (open && !body) {
          body = W.el("div", "question-stack pool-list");
          body.dataset.list = "excluded";
          groups.excluded.forEach((cand, index) => body.append(candidateCard({snap: V.snap, item, cand, index, host: "excluded", detail: detailHost === "excluded" && locatedCand === cand})));
          fold.append(body);
        }
        if (body) body.hidden = !open;
      };
      fold.append(foldBtn);
      poolBlock.append(fold);
      setFold(excludedOpenOf(item));
    }
    const remaining = remainingCandidates(groups);
    if (remaining.length) {
      const allHead = W.el("h4", "pool-block-head");
      allHead.append(W.el("span", "", "其他未收录候选"), W.el("span", "group-count", `${remaining.length} 道`));
      poolBlock.append(allHead);
      const list = W.el("div", "question-stack pool-list");
      list.dataset.list = "all";
      const shown = Math.min(allShownOf(item), remaining.length);
      for (let index = 0; index < shown; index++)
        list.append(candidateCard({snap: V.snap, item, cand: remaining[index], index, host: "all", detail: detailHost === "all" && locatedCand === remaining[index]}));
      poolBlock.append(list);
      if (remaining.length > shown) {
        const more = W.el("button", "capsule secondary pool-more");
        more.type = "button";
        const paint = () => {
          const start = list.children.length;
          const end = Math.min(remaining.length, start + PAGE);
          for (let index = start; index < end; index++)
            list.append(candidateCard({snap: V.snap, item, cand: remaining[index], index, host: "all", detail: detailHost === "all" && locatedCand === remaining[index]}));
          setAllShown(item, Math.max(allShownOf(item), end));
          const left = remaining.length - list.children.length;
          more.hidden = left <= 0;
          more.textContent = `再显示 ${Math.min(PAGE, left)} 道 · 还有 ${left} 道`;
        };
        more.textContent = "";
        more.addEventListener("click", () => { const next = list.children.length; paint(); list.children[next]?.querySelector("button")?.focus({preventScroll: true}); });
        poolBlock.append(more);
        const left0 = remaining.length - shown;
        more.textContent = `再显示 ${Math.min(PAGE, left0)} 道 · 还有 ${left0} 道`;
      }
    }
    wrap.append(poolBlock);
    $("exam-groups").replaceChildren(wrap);
    if (flashCand || V.scrollLocated) {
      V.scrollLocated = false;
      const token = V.token, snap = V.snap, cards = V.cards, candId = V.located?.cand;
      requestAnimationFrame(() => {
        if (V.token !== token || V.snap !== snap || V.cards !== cards || V.page !== "item" || V.item !== item.id) return;
        const card = cardOf(item.id, candId);
        if (!card) return;
        if (flashCand) card.classList.add("is-focus");
        card.scrollIntoView({block: "center"});
      });
    }
  }
  // 本题操作：确认全部 layer1、排除低于阈值、本题标签（改探究点并可重建题池）、全部排除、清零重做、手动加入
  function poolTools(item) {
    const tools = W.el("div", "pool-tools");
    tools.append(W.el("span", "pool-tools-item", "本题操作"));
    const confirmAll = W.el("button", "capsule compact secondary", "确认全部 layer1"); confirmAll.type = "button";
    confirmAll.title = "把本题尚未处理的第一层候选全部确认入池；冲突须逐条裁决，已排除的不受影响";
    confirmAll.addEventListener("click", () => confirmAllLayer1(item));
    const belowInput = W.el("input"); belowInput.type = "number"; belowInput.min = "0"; belowInput.max = "100"; belowInput.placeholder = "阈值";
    belowInput.setAttribute("aria-label", "排除匹配分低于此值的候选");
    const below = W.el("button", "capsule compact secondary", "排除低于阈值"); below.type = "button";
    below.title = "exclude-below：把本题匹配分低于阈值的候选全部排除（教师决定）";
    below.addEventListener("click", () => excludeBelow(item, belowInput.value));
    belowInput.addEventListener("keydown", (event) => { if (event.key === "Enter") { event.preventDefault(); excludeBelow(item, belowInput.value); } });
    const label = W.el("button", "capsule compact secondary", "本题标签…"); label.type = "button";
    label.setAttribute("aria-haspopup", "dialog");
    label.title = "改本题的课时与探究点（qb exam edit）；题源不动，题池随后按新标签重建";
    label.addEventListener("click", () => openLabelDialog(item));
    const excludeAllBtn = W.el("button", "capsule compact secondary", "全部排除"); excludeAllBtn.type = "button";
    excludeAllBtn.title = "把本题尚未排除的候选全部排除（教师决定）";
    excludeAllBtn.addEventListener("click", () => excludeAllCandidates(item));
    const reset = W.el("button", "text-button", "清零重做"); reset.type = "button";
    reset.title = "清除本题全部教师决定、AI 意见与手动挂载，从头复核";
    reset.addEventListener("click", () => resetWholeItem(item));
    const add = W.el("button", "capsule compact secondary pool-add-open", "手动加入"); add.type = "button";
    add.setAttribute("aria-haspopup", "dialog"); add.title = "从题库选一道题挂入，或直接录入新题";
    add.addEventListener("click", () => openAddDialog(item));
    tools.append(confirmAll, belowInput, below, label, excludeAllBtn, reset, add);
    return tools;
  }
  function confirmAllLayer1(item) {
    const entries = confirmLayer1(item);
    if (!entries.length) { W.showToast("本题没有待确认的第一层候选", false); return; }
    applyBatch(entries, {done: () => `已确认本题全部 layer1（${entries.length} 道）`});
  }
  function excludeBelow(item, value) {
    const below = Number(value);
    if (!Number.isFinite(below) || below < 0 || below > 100) { W.showToast("阈值须为 0–100 的数值", false); return; }
    const hits = (item.candidates || []).filter((cand) => (cand.status !== "excluded" || candidateState(cand) === "conflict") && (cand.score || 0) < below);
    if (!hits.length) { W.showToast(`没有匹配分低于 ${below} 的候选`, false); return; }
    const conflicts = hits.filter((cand) => candidateState(cand) === "conflict").length;
    if (!confirm(`把 ${itemTitle(item)} 匹配分低于 ${below} 的 ${hits.length} 道候选全部排除（教师决定）${conflicts ? `，其中 ${conflicts} 条冲突将按不收录裁决` : ""}？`)) return;
    applyBatch(hits.map((cand) => ({item: item.id, id: cand.id, action: "exclude", reason: "网页题目页批量排除：匹配分过低"})),
               {done: (data) => `已排除低于 ${below} 分的 ${data.applied ?? 0} 道候选`});
  }
  function resetWholeItem(item) {
    const entries = resetItem(item);
    if (!entries.length) { W.showToast("本题还没有决定可清除", false); return; }
    if (!confirm(`清除 ${itemTitle(item)} 全部 ${entries.length} 条教师决定、AI 意见与手动挂载？`)) return;
    applyBatch(entries, {done: () => `已清到未复核状态（清除 ${entries.length} 条决定）`});
  }
  function excludeAllCandidates(item) {
    const left = (item.candidates || []).filter((cand) => cand.status !== "excluded" || candidateState(cand) === "conflict");
    if (!left.length) { W.showToast("本题候选已全部排除", false); return; }
    if (!confirm(`排除本题全部 ${left.length} 条候选？已有冲突也将按不收录裁决。`)) return;
    applyBatch(left.map((cand) => ({item: item.id, id: cand.id, action: "exclude", reason: "网页题目页全部排除"})),
               {done: (data) => `已排除本题全部 ${data.applied ?? 0} 条候选`});
  }

  /* ---------------- 整卷总览页（#/exam/<考次>/全部）：一滚到底，题按原卷顺序，每个大题一个 section
     （多问解答题合并显示：共享题干一次 + 各问 all-part；单问题与原逐问版式一致）：
     紧凑题卡（进题页胶囊）→ 已入选（默认展开）→ 待复核（冲突优先，默认展开）→ “全部候选”折叠行（点开才生成）。
     首 3 题同步渲染，其余按帧分片追加（每片 5 题），未建成的位置先放骨架；折叠/分页/高亮状态按小问题号存 Map，重建不丢。 */
  // 计数按大题口径（多问合并展示）；入选/待复核/分值仍按小问求和，数据粒度不变。
  function allCountText() {
    const items = V.snap?.exam.items || [];
    const total = questionGroups(items).length;
    const stale = items.filter((item) => item._stale).length;
    if (stale) return `整卷总览 · ${total} 题 · ${stale} 题数据待刷新`;
    const selected = items.reduce((total, item) => total + selectedCount(item), 0);
    const counts = reviewCounts(items);
    return `整卷总览 · ${total} 题 · 已入选 ${selected} · 待复核 ${counts.conflict + counts.agent + counts.undecided}`;
  }
  function renderAll() {
    teardownAll();
    const groups = allGroups();
    V.cards = new Map();
    V.allIndex = -1;
    const wrap = W.el("div", "exam-all");
    wrap.id = "exam-all";
    wrap.setAttribute("aria-busy", String(writingNow()));
    // 吸顶题号导航条：按题型分组的大题号胶囊（一问一题与多问大题混排），点击平滑滚到对应 section
    const nav = W.el("nav", "all-nav");
    nav.setAttribute("aria-label", "整卷题号导航");
    nav.hidden = !groups.length;
    const navTypes = [];
    for (const group of groups) {
      let part = navTypes.find((entry) => entry.type === group.type);
      if (!part) navTypes.push(part = {type: group.type, groups: []});
      part.groups.push(group);
    }
    for (const part of navTypes) {
      const holder = W.el("span", "all-nav-group");
      holder.append(W.el("span", "all-nav-type", part.type));
      for (const group of part.groups) {
        const chip = W.el("button", "all-nav-chip", bigNo(group));
        chip.type = "button";
        chip.dataset.item = group.key;
        chip.title = group.items.length > 1 ? `${groupTitle(group)}，共 ${group.items.length} 问` : group.items[0].label || groupTitle(group);
        chip.setAttribute("aria-label", `${groupTitle(group)}，滚到本题`);
        chip.addEventListener("click", () => scrollToAllItem(group.key, true));
        holder.append(chip);
      }
      nav.append(holder);
    }
    const stack = W.el("div", "all-stack");
    wrap.append(nav, stack);
    $("exam-groups").replaceChildren(wrap);
    $("exam-count").textContent = allCountText();
    document.title = `整卷总览 · ${V.snap.exam.exam} 试卷分析 · 教学工作台`;
    if (!groups.length) {
      stack.append(W.el("div", "exam-empty-row", "这次考试还没有登记题目"));
      return;
    }
    const FIRST = 3, CHUNK = 5;
    const token = ++V.allBuild;
    const slots = new Map();
    for (const group of groups) {
      const slot = allSkeleton(group);
      slots.set(group.key, slot);
      stack.append(slot);
    }
    const build = (start, end) => {
      for (let index = start; index < end && index < groups.length; index++) {
        const section = allGroupSection(groups[index]);
        slots.get(groups[index].key).replaceWith(section);
        observeAllSection(section);
      }
    };
    build(0, FIRST);
    let cursor = FIRST;
    const step = () => {
      if (token !== V.allBuild || V.page !== "all" || $("view-exam").hidden) return;
      build(cursor, cursor + CHUNK);
      cursor += CHUNK;
      if (cursor < groups.length) requestAnimationFrame(step);
    };
    if (cursor < groups.length) requestAnimationFrame(step);
  }
  function teardownAll() {
    if (V.allObserver) { V.allObserver.disconnect(); V.allObserver = null; }
    V.allVisible = new Set();
    V.allBuild++;  // 作废还在排队的分片构建
  }
  function allSkeleton(group) {
    const section = W.el("section", "all-item is-skeleton");
    section.dataset.item = group.key;
    section.id = `exam-all-${group.key}`;
    section.setAttribute("aria-hidden", "true");
    section.append(W.el("div", "all-skel all-skel-head"), W.el("div", "all-skel all-skel-card"),
                   W.el("div", "all-skel all-skel-row"), W.el("div", "all-skel all-skel-row is-short"));
    return section;
  }
  // “进题页”小胶囊：题页有批量工具与手动加入；整题分组里链到对应小问的题页。
  function allOpenLink(item, caption = "打开本题的题页（批量工具与手动加入在题页）") {
    const openLink = W.el("a", "capsule compact secondary", "进题页");
    openLink.href = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/${encodeURIComponent(item.id)}`;
    openLink.title = caption;
    return openLink;
  }
  // 整卷总览只呈现已收录候选；待复核和其他候选留在逐题页处理。
  function allPoolBlocks(item, groups) {
    const nodes = [];
    // ② 已入选的同类题（默认展开）
    const selectedBlock = W.el("section", "pool-block");
    selectedBlock.setAttribute("aria-label", `${itemTitle(item)} 已入选的同类题`);
    const selectedHead = W.el("h3", "pool-block-head");
    selectedHead.append(W.el("span", "", "已入选的同类题"), W.el("span", "group-count js-selected-count", `${groups.selected.length} 道`),
                        W.el("span", "pool-block-note", "出卷选题从这里取"));
    const selectedEmpty = W.el("p", "pool-empty js-selected-empty", "还没有入选的同类题");
    selectedEmpty.hidden = Boolean(groups.selected.length);
    const selectedList = W.el("div", "question-stack pool-list");
    selectedList.dataset.list = "selected";
    groups.selected.forEach((cand, index) => selectedList.append(candidateCard({snap: V.snap, item, cand, index, host: "selected", detail: false})));
    selectedBlock.append(selectedHead, selectedEmpty, selectedList);
    nodes.push(selectedBlock);
    return nodes;
  }
  function allItemSection(item) {
    const groups = poolGroups(item);
    const section = W.el("section", "all-item");
    section.dataset.item = item.id;
    section.id = `exam-all-${item.id}`;
    section.setAttribute("aria-label", `${itemTitle(item)} 题池`);
    const title = W.el("div", "all-item-title");
    title.append(W.el("h2", "", itemTitle(item)), itemChips(item, false));
    const head = W.el("div", "all-item-head");
    head.append(title, figures(item));
    section.append(head);
    // ① 紧凑题卡：复用原卷题卡，操作行加“进题页”小胶囊
    const qcard = W.el("div", "grouped all-question");
    const qblock = questionBlock(item);
    qblock.querySelector(".q-actions")?.append(allOpenLink(item));
    qcard.append(qblock);
    section.append(qcard);
    if (item._stale) { section.append(snapshotNotice(V.snap, [item])); return section; }
    if (!groups.all.length) { section.append(W.el("p", "pool-empty", "没有候选题")); return section; }
    section.append(...allPoolBlocks(item, groups));
    return section;
  }
  /* 整题分组的大题 section：单问组与原逐问版式完全等价（直接复用 allItemSection）；
     多问组共享题干只渲染一次，各问一个 all-part 子块（问头 + 本问正文 + 本问题池②③④）。 */
  function allGroupSection(group) {
    if (group.items.length === 1) return allItemSection(group.items[0]);
    const section = W.el("section", "all-item");
    section.dataset.item = group.key;
    section.id = `exam-all-${group.key}`;
    section.setAttribute("aria-label", `${groupTitle(group)} 题池`);
    const title = W.el("div", "all-item-title");
    title.append(W.el("h2", "", groupTitle(group)), groupChips(group));
    const head = W.el("div", "all-item-head");
    head.append(title, groupFigures(group));
    section.append(head);
    // 共享题干只出现一次（各问的 stem_latex 是同一段共享题干的逐问重复登记）；“答案与解析”留在各问块里。
    const stem = group.items.find((item) => item.stem_latex);
    if (stem) {
      const qcard = W.el("div", "grouped all-question");
      const qblock = W.el("div", "exam-question");
      const text = W.el("div", "q-body");
      text.append(...questionFragment("q-stem", stem.stem_latex));
      qblock.append(text);
      qcard.append(qblock);
      section.append(qcard);
    }
    for (const part of displayParts(group)) section.append(allPartBlock(group, part));
    return section;
  }
  // 多问大题里每个顶层小问一个子块；嵌套叶子共用问头，正文与题池仍逐叶保留。
  function allPartBlock(group, part) {
    const items = part.items || [part];
    const partNode = W.el("div", "all-part");
    partNode.dataset.item = items[0].id;
    partNode.dataset.items = items.map((item) => item.id).join(" ");
    const head = W.el("div", "all-part-head");
    const caption = W.el("div", "all-part-title");
    caption.append(W.el("span", "all-part-no", `第${part.no || partNo(group, items[0])}问`), items.length > 1 ? partChips(items) : itemChips(items[0], false));
    head.append(caption, items.length > 1 ? partFigures(items) : figures(items[0]), allOpenLink(items[0], items.length > 1 ? "打开本小问首个叶子题页" : "打开本小问的题页（批量工具与手动加入在题页）"));
    partNode.append(head);
    for (const item of items) {
      const groups = poolGroups(item);
      const leaf = W.el("div", "all-leaf");
      leaf.dataset.item = item.id;
      const qcard = W.el("div", "grouped all-question");
      const qblock = W.el("div", "exam-question");
      const text = W.el("div", "q-body");
      if (item.part_latex) {
        const sub = W.el("div", "q-subpart");
        sub.append(W.el("span", "q-subpart-label", leafPartNo(group, item)));
        const [body, options] = questionFragment("q-subpart-body", item.part_latex);
        sub.append(body);
        if (options) sub.append(options);
        text.append(sub);
      } else if (item.stem_latex) text.append(...questionFragment("q-stem", item.stem_latex));
      else if (items.every((row) => !row.stem_latex)) text.append(W.el("p", "muted-text", "题干未登记"));
      qblock.append(text);
      if (item.full_note) qblock.append(W.el("p", "exam-flag", `分值待核对：${item.full_note}`));
      qblock.append(answerFoot(item, qblock));
      qcard.append(qblock);
      leaf.append(qcard);
      if (item._stale) leaf.append(snapshotNotice(V.snap, [item]));
      else if (!groups.all.length) leaf.append(W.el("p", "pool-empty", "没有候选题"));
      else leaf.append(...allPoolBlocks(item, groups));
      partNode.append(leaf);
    }
    return partNode;
  }

  function allRestFold(item) {
    if (!restCandidates(poolGroups(item)).length) return null;
    const fold = W.el("div", "pool-fold all-rest");
    const foldBtn = W.el("button", "text-button disclosure-text all-rest-btn js-rest-label");
    foldBtn.type = "button";
    let body = null, more = null;
    const paintMoreLabel = (rest) => {
      const left = rest.length - body.children.length;
      more.hidden = left <= 0;
      more.textContent = `再显示 ${Math.min(PAGE, left)} 道 · 还有 ${left} 道`;
    };
    const setFold = (open) => {
      setRestOpen(item, open);
      foldBtn.setAttribute("aria-expanded", String(open));
      // 文案与内容都按展开这一刻的真实值重算：决定之后首次展开能看到刚排除/刚收录后的候选
      const rest = restCandidates(poolGroups(item));
      foldBtn.textContent = `还有 ${rest.length} 道候选 · ${open ? "收起" : "展开"}`;
      if (open && !body) {
        body = W.el("div", "question-stack pool-list");
        body.dataset.list = "all";
        const shown = Math.min(allShownOf(item), rest.length);
        for (let index = 0; index < shown; index++)
          body.append(candidateCard({snap: V.snap, item, cand: rest[index], index, host: "all", detail: false}));
        if (rest.length > shown) {
          more = W.el("button", "capsule secondary pool-more");
          more.type = "button";
          const paint = () => {
            const start = body.children.length;
            const end = Math.min(rest.length, start + PAGE);
            for (let index = start; index < end; index++)
              body.append(candidateCard({snap: V.snap, item, cand: rest[index], index, host: "all", detail: false}));
            setAllShown(item, Math.max(allShownOf(item), end));
            paintMoreLabel(rest);
          };
          more.addEventListener("click", () => { const next = body.children.length; paint(); body.children[next]?.querySelector("button")?.focus({preventScroll: true}); });
          fold.append(more);
          paintMoreLabel(rest);
        }
        fold.append(body);
      }
      if (body) body.hidden = !open;
      if (more) more.hidden = !open || rest.length <= body.children.length;
    };
    foldBtn.addEventListener("click", () => setFold(!restOpenOf(item)));
    fold.append(foldBtn);
    setFold(restOpenOf(item));
    return fold;
  }
  // 写入回执让某题数据漂移时只重建所在大题的 section（折叠与分页状态按小问存 Map，重建不丢），不动整页与滚动位置。
  function rebuildAllItem(itemId) {
    if (V.page !== "all") return;
    const group = groupOf(itemId);
    if (!group) return;
    const old = $("exam-groups")?.querySelector(`.all-item[data-item="${CSS.escape(group.key)}"]`);
    if (!old || old.classList.contains("is-skeleton")) return;  // 骨架随后会用新数据正式生成
    for (const [key, ctxs] of V.cards) {
      if (!group.items.some((item) => item.id === ctxs[0]?.item.id)) continue;
      for (const ctx of ctxs) purgeRemoval(ctx);
      V.cards.delete(key);
    }
    const section = allGroupSection(group);
    old.replaceWith(section);
    observeAllSection(section);
    $("exam-count").textContent = allCountText();
  }
  // 导航条高亮“当前题”：IntersectionObserver 盯吸顶条下的阅读带，带内最上面那题算当前
  function observeAllSection(section) {
    if (!("IntersectionObserver" in window)) return;
    if (!V.allObserver) {
      V.allVisible = new Set();
      V.allObserver = new IntersectionObserver((entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) V.allVisible.add(entry.target.dataset.item);
          else V.allVisible.delete(entry.target.dataset.item);
        }
        const current = allGroups().find((group) => V.allVisible.has(group.key));
        if (current) setAllCurrent(current.key, false);
      }, {rootMargin: "-64px 0px -56% 0px", threshold: 0});
    }
    V.allObserver.observe(section);
  }
  function setAllCurrent(groupKey, fromNavClick) {
    const index = allGroups().findIndex((group) => group.key === groupKey);
    if (index < 0) return;
    V.allIndex = index;
    const nav = $("exam-all")?.querySelector(".all-nav");
    if (!nav) return;
    for (const chip of nav.querySelectorAll(".all-nav-chip")) {
      const on = chip.dataset.item === groupKey;
      chip.classList.toggle("is-current", on);
      if (!on) { chip.removeAttribute("aria-current"); continue; }
      chip.setAttribute("aria-current", "true");
      // 导航条横向放不下时，让当前胶囊保持在可视范围（滚轮滚出来的高亮也要看得到）
      if (!fromNavClick && chip.offsetLeft < nav.scrollLeft) nav.scrollTo({left: chip.offsetLeft - 8});
      else if (!fromNavClick && chip.offsetLeft + chip.offsetWidth > nav.scrollLeft + nav.clientWidth) nav.scrollTo({left: chip.offsetLeft + chip.offsetWidth - nav.clientWidth + 8});
    }
  }
  function scrollToAllItem(groupKey, smooth) {
    const section = $("exam-groups")?.querySelector(`.all-item[data-item="${CSS.escape(groupKey)}"]`);
    if (!section) return;
    section.scrollIntoView({behavior: smooth && !reducedMotionNow() ? "smooth" : "auto", block: "start"});
    setAllCurrent(groupKey, true);
  }
  /* 整卷页快捷键的动作对象都是大题：j/k 大题级上下（滚动+高亮，不展开）、e 展开/收起当前大题第一问的全部候选、
     Enter 进当前大题首问的题页（题页有同题小问切换条可再跳各问）、Esc 回逐题列表 */
  function currentAllGroup() {
    const groups = allGroups();
    if (!groups.length) return null;
    if (V.allIndex < 0) V.allIndex = 0;
    return groups[Math.min(V.allIndex, groups.length - 1)];
  }
  function moveAllItem(delta) {
    const groups = allGroups();
    if (!groups.length) return;
    V.allIndex = V.allIndex < 0 ? (delta > 0 ? 0 : groups.length - 1) : Math.max(0, Math.min(groups.length - 1, V.allIndex + delta));
    scrollToAllItem(groups[V.allIndex].key, true);
  }
  function openAllCurrent() {
    const group = currentAllGroup();
    if (!group) return;
    location.hash = `#/exam/${encodeURIComponent(V.snap.exam.exam)}/${encodeURIComponent(group.items[0].id)}`;
  }
  function toggleAllFold() {
    const group = currentAllGroup();
    if (!group) return;
    const section = $("exam-groups")?.querySelector(`.all-item[data-item="${CSS.escape(group.key)}"]`);
    section?.querySelector(".all-rest-btn")?.click();
  }
  // 考次首页头部“逐题列表 ｜ 整卷总览”切换：两个 URL 的当前态（清单页算逐题列表一侧的工作状态）。
  function paintViewSwitch() {
    const node = $("exam-view-switch");
    if (!node) return;
    const show = Boolean(V.snap);
    node.hidden = !show;
    if (!show) return;
    const exam = encodeURIComponent(V.snap.exam.exam);
    const list = $("exam-view-list"), all = $("exam-view-all");
    list.href = `#/exam/${exam}`;
    all.href = `#/exam/${exam}/全部`;
    list.setAttribute("aria-current", String(V.page === "list" || V.page === "review" && RV.filter !== "conflict"));
    all.setAttribute("aria-current", String(V.page === "all"));
    const conflict = $("exam-view-conflict"), feedback = $("exam-view-feedback");
    if (conflict) {
      conflict.href = `#/exam/${exam}/冲突`;
      conflict.textContent = `冲突裁决 ${reviewCounts(V.snap.exam.items).conflict}`;
      conflict.setAttribute("aria-current", String(V.page === "review" && RV.filter === "conflict"));
    }
    if (feedback) {
      const counts = feedbackCounts(V.snap);
      feedback.href = `#/exam/${exam}/反馈`;
      feedback.textContent = `反馈待办 ${(counts.awaiting_reason || 0) + (counts.pending || 0)}`;
      feedback.setAttribute("aria-current", String(V.page === "feedback"));
    }
  }

  /* ---------------- 本题标签弹层：章节 → 标签，共用题卡选择器，可就地新建 ---------------- */
  const LE = {dialog: null, item: null, snap: null, busy: false, unmatchedMode: false, token: 0};
  function ensureLabelDialog() {
    if (LE.dialog) return LE.dialog;
    const dialog = W.el("dialog", "trash-dialog exam-add");
    dialog.setAttribute("aria-labelledby", "exam-label-title");
    const box = W.el("div", "exam-add-inner");
    const title = W.el("h2", "", "本题标签"); title.id = "exam-label-title";
    LE.target = W.el("p", "muted-text", {title: "改整题的课时与探究点"});
    LE.pickerHost = W.el("div");
    LE.picker = window.Label.createPicker(LE.pickerHost, {id: "exam-label", onChange: updateLabelSave,
      onBusy(value) { LE.busy = value; setLabelBusy(value); }});
    LE.unmatchedBtn = W.el("button", "capsule compact secondary", "标为未匹配"); LE.unmatchedBtn.type = "button";
    LE.unmatchedBtn.title = "词表里确实没有合适的探究点：题池改用题干相似度兜底候选（需教师确认）";
    LE.unmatchedBtn.setAttribute("aria-pressed", "false");
    LE.unmatchedBtn.addEventListener("click", () => { LE.unmatchedMode = !LE.unmatchedMode; paintLabelMode(); });
    LE.status = W.el("p", "muted-text add-status"); LE.status.setAttribute("role", "status"); LE.status.setAttribute("aria-live", "polite");
    const actions = W.el("div", "label-editor-actions");
    LE.cancel = W.el("button", "capsule secondary", "关闭"); LE.cancel.type = "button";
    LE.cancel.addEventListener("click", () => { if (!LE.busy) dialog.close(); });
    LE.rebuild = W.el("button", "capsule compact secondary", "重试更新题池"); LE.rebuild.type = "button";
    LE.rebuild.title = "按新标签重建整份题池：不再匹配新探究点的候选离场，待复核计数联动更新";
    LE.rebuild.addEventListener("click", rebuildPool);
    LE.save = W.el("button", "capsule primary", "保存并更新题池"); LE.save.type = "button";
    LE.save.addEventListener("click", saveItemLabel);
    actions.append(LE.cancel, LE.rebuild, LE.save);
    box.append(title, LE.target, LE.pickerHost, LE.unmatchedBtn, LE.status, actions);
    dialog.append(box);
    dialog.addEventListener("cancel", (event) => { if (LE.busy) event.preventDefault(); });
    document.body.append(dialog);
    LE.dialog = dialog;
    return dialog;
  }
  function paintLabelMode() {
    const on = LE.unmatchedMode;
    if (LE.pickerHost) LE.pickerHost.hidden = on;
    if (LE.unmatchedBtn) {
      LE.unmatchedBtn.className = "capsule compact " + (on ? "primary" : "secondary");
      LE.unmatchedBtn.textContent = on ? "已标未匹配（点我取消）" : "标为未匹配";
      LE.unmatchedBtn.setAttribute("aria-pressed", on ? "true" : "false");
    }
    updateLabelSave();
  }
  function updateLabelSave() {
    const {lesson_id: lesson, topic} = LE.picker?.choice() || {};
    const changed = LE.unmatchedMode
      ? Boolean(LE.item && LE.item.topic_state !== "unmatched")
      : Boolean(lesson && topic && LE.item && (lesson !== LE.item.lesson_id || topic !== LE.item.topic || LE.item.topic_state === "unmatched"));
    if (LE.save) LE.save.disabled = LE.busy || !changed;
    if (changed && LE.save && LE.rebuild) { LE.save.hidden = false; LE.rebuild.hidden = true; }
  }
  function setLabelBusy(value) {
    LE.busy = value; LE.picker?.setDisabled(value);
    LE.dialog?.toggleAttribute?.("aria-busy", Boolean(value));
    LE.status?.classList?.toggle?.("is-busy", Boolean(value));
    if (LE.save) LE.save.textContent = value ? "保存中…" : "保存并更新题池";
    LE.cancel.disabled = LE.unmatchedBtn.disabled = LE.rebuild.disabled = value;
    updateLabelSave();
  }
  const LABEL_FIELDS = ["lesson_id", "topic", "topic_by", "topic_state"];
  function labelSaveState(item, snap) {
    return {
      fields: Object.fromEntries(LABEL_FIELDS.filter((key) => Object.hasOwn(item, key)).map((key) => [key, item[key]])),
      hasStale: Object.hasOwn(item, "_stale"), stale: item._stale,
      candidates: item.candidates, pool: item.pool,
      hasRebuild: Object.hasOwn(snap, "_poolRebuildNeeded"), rebuild: snap._poolRebuildNeeded,
    };
  }
  function restoreLabelSaveState(item, snap, before) {
    for (const key of LABEL_FIELDS) {
      if (Object.hasOwn(before.fields, key)) item[key] = before.fields[key];
      else delete item[key];
    }
    if (before.hasStale) item._stale = before.stale; else delete item._stale;
    item.candidates = before.candidates; item.pool = before.pool;
    if (before.hasRebuild) snap._poolRebuildNeeded = before.rebuild; else delete snap._poolRebuildNeeded;
  }
  // 标签写入先让当前页面看到教师选择；题池仍以后台回执为准，失败时由调用方恢复这份快照。
  function paintLabelSave(item, snap) {
    if (V.snap !== snap) return;
    if (V.page === "item" && currentItem() === item) renderItem();
    else if (V.page === "all") rebuildAllItem(item.id);
    else if (V.page === "review") renderReviewList();
    else if (V.page === "label-review") renderLabelReview();
    else if (V.page === "list") renderList();
  }
  async function openLabelDialog(item) {
    if (!V.snap || !reviewReady(V.snap, [item.id])) return;
    if (!W.served()) { W.showToast("修改标签需要通过工作台服务打开", false); return; }
    ensureLabelDialog();
    if (LE.busy) return;
    const token = ++LE.token;
    LE.item = item; LE.snap = V.snap;
    LE.picker.setLessons([], null);
    LE.picker.setDisabled(true);
    LE.unmatchedMode = item.topic_state === "unmatched";
    paintLabelMode();
    LE.target.textContent = `目标：${itemTitle(item)}${item.topic ? ` · 当前标签 ${item.topic}` : LE.unmatchedMode ? " · 未匹配探究点" : " · 标签未定"}`;
    LE.status.textContent = "";
    LE.status.className = "muted-text add-status";
    LE.rebuild.hidden = true;
    LE.save.hidden = false;
    LE.save.disabled = true;
    if (!LE.dialog.open) LE.dialog.showModal();
    LE.cancel.disabled = LE.unmatchedBtn.disabled = false;
    LE.status.textContent = "正在载入探究点词表…";
    LE.status.classList?.add?.("is-busy");
    try {
      const response = await fetch(W.api("label/topics"), {cache: "no-store"});
      const body = await response.json().catch(() => null);
      if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      if (!LE.dialog.open || token !== LE.token) return;
      LE.picker.setLessons(body.data?.lessons || [], item);
      LE.picker.setDisabled(false);
      LE.status.classList?.remove?.("is-busy");
      LE.status.textContent = "保存后自动按新标签更新下面的候选题。";
      if (!LE.unmatchedMode) LE.picker.focus();
    } catch (error) {
      if (LE.dialog.open && token === LE.token) { LE.status.classList?.remove?.("is-busy"); LE.status.textContent = `词表无法载入：${error.message}`; }
    }
  }
  async function saveItemLabel() {
    const item = LE.item;
    if (!item || LE.busy || LE.save.disabled) return;
    const snap = LE.snap, examId = snap?.exam.exam;
    if (!reviewReady(snap, [item.id])) return;
    const unmatched = LE.unmatchedMode;
    const {lesson_id, topic} = LE.picker.choice() || {};
    if (!examId || (!unmatched && (!lesson_id || !topic))) return;
    const token = LE.token, before = labelSaveState(item, snap), pending = {};
    let closedOptimistically = false;
    const current = () => LE.item === item && LE.snap === snap && LE.token === token;
    setLabelBusy(true);
    LE.status.textContent = "正在后台保存标签并更新题池…";
    flushOpen();
    item._labelPending = pending;
    if (unmatched) {
      item.lesson_id = null; item.topic = null; item.topic_by = "teacher"; item.topic_state = "unmatched";
    } else {
      item.lesson_id = lesson_id; item.topic = topic; item.topic_by = "teacher"; delete item.topic_state;
    }
    // 旧候选属于旧标签，后台回执回来前宁可显示待刷新，也不让用户误把旧题当新题池。
    item._stale = true; snap._poolRebuildNeeded = true;
    paintLabelSave(item, snap);
    if (unmatched) {
      LE.status.textContent = "已标为未匹配，题池正在后台更新…";
      LE.dialog?.close(); closedOptimistically = true;
      W.showToast("已标为未匹配，题池正在后台更新…", true);
    }
    try {
      let result;
      await WR.enqueue(async () => {
        const data = await postApi("exam/edit", unmatched ? {exam: examId, item: item.id, unmatched: true}
                                                         : {exam: examId, item: item.id, lesson_id, topic});
        result = data;
        snap._poolRebuildNeeded = data.pool_rebuilt !== true;
        harmonize(snap._poolRebuildNeeded ? {snapshot: data.snapshot} : data, snap, [],
                  data.pool_rebuilt ? snap.exam.items.map(row => row.id) : [item.id]);
      });
      delete item._labelPending;
      if (!current()) return;
      if (result.pool_rebuilt && !snap.exam.items.some(row => row._stale)) {
        if (!closedOptimistically) LE.dialog?.close();
        W.showToast(unmatched ? "已保存，题池已更新为待确认的相似题" : `已保存「${topic}」，题池已按新标签更新`, true);
      } else {
        LE.save.hidden = true; LE.rebuild.hidden = false;
        LE.status.textContent = result.pool_rebuilt === false
          ? `标签已保存，题池更新失败：${result.pool_error || "请重试"}`
          : "标签已保存，候选数据尚未刷新，请重试更新题池。";
        W.showToast(LE.status.textContent, false);
      }
    } catch (error) {
      // 只回滚这次请求的来源快照；后续标签写入若已接管同一题，不覆盖后者。
      if (item._labelPending === pending) {
        restoreLabelSaveState(item, snap, before);
        delete item._labelPending;
        paintLabelSave(item, snap);
      }
      if (!current()) return;
      LE.status.textContent = `保存失败，已恢复原标签：${error.message}`;
      W.showToast(LE.status.textContent, false);
    } finally {
      if (current()) setLabelBusy(false);
    }
  }
  async function rebuildPool() {
    const snap = LE.snap, item = LE.item, examId = snap?.exam.exam;
    if (!examId || LE.busy) return;
    setLabelBusy(true);
    LE.status.textContent = "正在重建整份题池（题干多时约十几秒）…";
    flushOpen();
    try {
      await WR.enqueue(async () => {
        const data = await postApi("exam/pool-rebuild", {exam: examId});
        snap._poolRebuildNeeded = false;
        harmonize(data, snap, [], snap.exam.items.map((row) => row.id));
      });
      if (LE.item !== item || LE.snap !== snap) return;
      LE.dialog.close();
      if (V.snap === snap) paintItemCountsSafe();
      W.showToast(snap.exam.items.some((row) => row._stale) ? "题池已重建，数据未刷新，刷新后继续审核" : "题池已按新标签重建，待复核计数已联动刷新", true);
    } catch (error) {
      if (LE.item !== item || LE.snap !== snap) return;
      LE.status.textContent = `题池重建失败：${error.message}`;
      LE.rebuild.disabled = false;
    }
    setLabelBusy(false);
  }
  function paintItemCountsSafe() {
    if (V.page === "item") { const item = currentItem(); if (item) paintItemCounts(item); }
  }
  /* 题页快捷键：j/k 在候选间移动定位，Enter 收录定位候选、x 排除、1–5 设优先级、Esc 返回（清单页或题目） */
  function moveLocated(delta) {
    const item = currentItem();
    if (!item) return;
    const cands = item.candidates || [];
    if (!cands.length) return;
    let index = cands.findIndex((cand) => V.located && V.located.item === item.id && cand.id === V.located.cand);
    index = index < 0 ? (delta > 0 ? 0 : cands.length - 1) : (index + delta + cands.length) % cands.length;
    V.located = {item: item.id, cand: cands[index].id};
    ensureLocatedVisible(item, cands[index]);
    V.scrollLocated = true;
    renderItem();
  }
  function actOnLocated(action, stars) {
    const item = currentItem();
    if (!item || !V.located || V.located.item !== item.id) return;
    const cand = (item.candidates || []).find((row) => row.id === V.located.cand);
    if (!cand) return;
    if (!reviewReady(V.snap, [item.id])) return;
    if (candidateState(cand) !== "conflict") {
      if (action === "confirm" && cand.status === "confirmed" && selectedHere(cand)) return moveLocated(1);
      if (action === "exclude" && cand.status === "excluded") return moveLocated(1);
    }
    const entry = {item: item.id, id: cand.id, action};
    if (action === "star") entry.stars = stars;
    const done = {confirm: `已收录 ${cand.id}`, exclude: `已排除 ${cand.id}`}[action] || `${cand.id} 已打 ${stars} 星`;
    // 乐观落终态后立即把定位顺到下一条待复核；没有了就停在原地
    const review = poolGroups(item).review;
    const next = review.slice((review.indexOf(cand) < 0 ? -1 : review.indexOf(cand)) + 1)[0];
    if (!queueDecide(item, cand, entry, {message: () => done})) return;
    if (next) { V.located = {item: item.id, cand: next.id}; V.scrollLocated = true; renderItem(); }
  }
  function onReviewKey(event) {
    if ($("view-exam").hidden || document.querySelector("dialog[open]")) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (V.page !== "review" && V.page !== "item" && V.page !== "all") return;
    const target = event.target;
    if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.tagName === "SELECT" || target.isContentEditable)) return;
    if (target?.closest?.("button, a, summary")) return;
    // 整卷总览：j/k 题级上下（滚动+高亮，不展开）、e 展开/收起当前题全部候选、Enter 进当前题题页、Esc 回逐题列表；不绑单卡动作。
    if (V.page === "all") {
      if (event.key === "e" || event.key === "E") { event.preventDefault(); toggleAllFold(); return; }
      const command = keyCommand(event.key);
      if (!command) return;
      event.preventDefault();
      if (command.move) moveAllItem(command.move);
      else if (command.action === "confirm") openAllCurrent();
      else if (command.action === "exit") backToList();
      return;
    }
    const command = keyCommand(event.key);
    if (!command) return;
    event.preventDefault();
    if (V.page === "review") {
      if (command.move) moveReview(command.move);
      else if (command.action === "exit") backToList();
      else actOnRow(command.action, command.stars);
    } else {
      if (command.move) moveLocated(command.move);
      else if (command.action === "exit") (RV.active ? backToReview() : backToList());
      else actOnLocated(command.action, command.stars);
    }
  }

  /* ---------------- 手动加入弹层：从题库选 / 录入新题 ---------------- */
  function field(labelText, node, wide) {
    const label = W.el("label", "add-field" + (wide ? " is-wide" : ""));
    label.append(W.el("span", "add-field-label", labelText), node);
    return label;
  }
  function ensureAddDialog() {
    if (ADD.dialog) return ADD.dialog;
    const dialog = W.el("dialog", "trash-dialog exam-add");
    dialog.setAttribute("aria-labelledby", "exam-add-title");
    const box = W.el("div", "exam-add-inner");
    const title = W.el("h2", "", "手动加入同类题"); title.id = "exam-add-title";
    ADD.target = W.el("p", "muted-text");
    const tabs = W.el("div", "segmented"); tabs.setAttribute("role", "group"); tabs.setAttribute("aria-label", "加入方式");
    ADD.tabBank = W.el("button", "", "从题库选"); ADD.tabBank.type = "button";
    ADD.tabNew = W.el("button", "", "录入新题"); ADD.tabNew.type = "button";
    ADD.tabBank.addEventListener("click", () => switchTab("bank"));
    ADD.tabNew.addEventListener("click", () => switchTab("new"));
    tabs.append(ADD.tabBank, ADD.tabNew);
    ADD.bankPane = W.el("div", "add-bank");
    ADD.search = W.el("input"); ADD.search.type = "search"; ADD.search.placeholder = "搜索题号、探究点或题干关键词"; ADD.search.autocomplete = "off";
    ADD.search.setAttribute("aria-label", "搜索题库");
    ADD.search.addEventListener("input", () => { clearTimeout(ADD.debounce); ADD.debounce = setTimeout(runSearch, 250); });
    ADD.results = W.el("div", "add-results");
    ADD.bankStatus = W.el("p", "muted-text add-status");
    ADD.bankPane.append(ADD.search, ADD.results, ADD.bankStatus);
    ADD.newPane = W.el("div", "add-new");
    const grid = W.el("div", "add-grid");
    ADD.type = W.el("select"); ADD.type.setAttribute("aria-label", "题型");
    for (const kind of ["单选题", "多选题", "填空题", "解答题", "综合题"]) ADD.type.append(W.el("option", "", kind));
    ADD.level = W.el("select"); ADD.level.setAttribute("aria-label", "难度");
    for (const level of ["基础", "中档", "较难"]) ADD.level.append(W.el("option", "", level));
    ADD.full = W.el("input"); ADD.full.type = "number"; ADD.full.min = "0.5"; ADD.full.max = "150"; ADD.full.step = "0.5"; ADD.full.placeholder = "可空";
    ADD.stem = W.el("textarea"); ADD.stem.rows = 4; ADD.stem.placeholder = "支持 $…$ 数学式，如：已知 $A=\\{1,2\\}$，求子集个数。";
    ADD.options = W.el("textarea"); ADD.options.rows = 4; ADD.options.placeholder = "A. $1$\nB. $2$\nC. $3$\nD. $4$";
    ADD.answer = W.el("input"); ADD.answer.placeholder = "可空";
    ADD.solution = W.el("textarea"); ADD.solution.rows = 2; ADD.solution.placeholder = "可空；留空渲染“原书未给出。”";
    ADD.note = W.el("input"); ADD.note.placeholder = "可空，单行";
    grid.append(field("题型", ADD.type), field("难度", ADD.level), field("满分", ADD.full), field("备注", ADD.note),
                field("题干 LaTeX（必填）", ADD.stem, true), field("选项 LaTeX（选择题必填，每行一个；其他题型留空）", ADD.options, true),
                field("答案 LaTeX（可空）", ADD.answer, false));
    const grid2 = W.el("div", "add-grid"); grid2.append(field("解析 LaTeX（可空）", ADD.solution, true));
    ADD.preview = W.el("div", "q-body add-preview"); ADD.preview.setAttribute("aria-label", "预览");
    ADD.newStatus = W.el("p", "muted-text add-status"); ADD.newStatus.setAttribute("role", "status");
    ADD.newPane.append(grid, grid2, ADD.preview, ADD.newStatus);
    for (const node of [ADD.stem, ADD.options, ADD.answer, ADD.solution]) {
      node.addEventListener("input", () => { clearTimeout(ADD.debouncePreview); ADD.debouncePreview = setTimeout(renderPreview, 250); });
    }
    const actions = W.el("div", "label-editor-actions");
    ADD.cancel = W.el("button", "capsule secondary", "关闭"); ADD.cancel.type = "button";
    ADD.cancel.addEventListener("click", () => dialog.close());
    ADD.submit = W.el("button", "capsule primary", "录入并挂入题池"); ADD.submit.type = "button";
    ADD.submit.addEventListener("click", submitNew);
    actions.append(ADD.cancel, ADD.submit);
    box.append(title, ADD.target, tabs, ADD.bankPane, ADD.newPane, actions);
    dialog.append(box);
    dialog.addEventListener("cancel", (event) => { if (ADD.submit.disabled) event.preventDefault(); });
    document.body.append(dialog);
    ADD.dialog = dialog;
    return dialog;
  }
  function switchTab(tab) {
    ADD.tab = tab;
    ADD.tabBank.setAttribute("aria-pressed", String(tab === "bank"));
    ADD.tabNew.setAttribute("aria-pressed", String(tab === "new"));
    ADD.bankPane.hidden = tab !== "bank";
    ADD.newPane.hidden = tab !== "new";
    ADD.submit.hidden = tab !== "new";
    (tab === "bank" ? ADD.search : ADD.stem).focus();
  }
  function openAddDialog(item) {
    if (!V.snap || !reviewReady(V.snap, [item.id])) return;
    if (!W.served()) { W.showToast("手动加入需要通过工作台服务打开", false); return; }
    ensureAddDialog();
    ADD.item = item; ADD.snap = V.snap;
    ADD.target.textContent = `目标：${itemTitle(item)}${item.topic ? ` · 探究点 ${item.topic}` : ""}`;
    ADD.search.value = "";
    ADD.results.replaceChildren();
    ADD.bankStatus.textContent = "输入题号、探究点或题干关键词";
    ADD.newStatus.textContent = "";
    renderPreview();
    if (!ADD.dialog.open) ADD.dialog.showModal();
    switchTab("bank");
  }
  async function searchBank(query) {
    if (!ADD.bankDir) {
      const response = await fetch("题库/目录.json", {cache: "no-store"});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      ADD.bankDir = await response.json();
    }
    const inPool = new Set((ADD.item?.candidates || []).map((cand) => cand.id));
    const found = [], parts = query.split(/\s+/).filter(Boolean);
    for (const shelf of ADD.bankDir.shelves || []) {
      if (found.length >= 30) break;
      let items = ADD.shelves.get(shelf.key);
      if (!items) {
        const response = await fetch("题库/" + encodeURIComponent(shelf.file), {cache: "no-store"});
        if (!response.ok) continue;
        items = (await response.json()).items || [];
        ADD.shelves.set(shelf.key, items);
      }
      for (const it of items) {
        if (found.length >= 30) break;
        if (it.usable === false || inPool.has(it.id)) continue;
        const stem = typeof it.stem === "string" ? it.stem : (it.stem?.plain || "");
        const hay = `${it.id} ${it.topic || ""} ${it.lesson_title || ""} ${stem}`.toLowerCase();
        if (parts.every((part) => hay.includes(part))) found.push(it);
      }
    }
    return found;
  }
  async function runSearch() {
    const token = ++ADD.searchToken;
    const query = ADD.search.value.trim().toLowerCase();
    ADD.results.replaceChildren();
    if (!query) { ADD.bankStatus.textContent = "输入题号、探究点或题干关键词"; return; }
    ADD.bankStatus.textContent = "正在搜索…";
    try {
      const found = await searchBank(query);
      if (token !== ADD.searchToken) return;
      ADD.bankStatus.textContent = found.length ? `命中前 ${found.length} 道（已跳过不可用与已入池的题）` : "没有命中的题";
      ADD.results.replaceChildren(...found.map(bankResultRow));
    } catch (error) {
      if (token === ADD.searchToken) ADD.bankStatus.textContent = `题库快照无法搜索：${error.message}`;
    }
  }
  function bankResultRow(it) {
    const item = ADD.item, snap = ADD.snap;
    const row = W.el("div", "add-result");
    const head = W.el("div", "add-result-head");
    head.append(W.el("span", "q-chip", it.id));
    if (it.type) head.append(W.el("span", "q-chip", it.type));
    if (it.topic) head.append(W.el("span", "q-chip topic", it.topic));
    head.append(...subChips(it.subs));
    const cross = ADD.item?.topic && it.topic && it.topic !== ADD.item.topic;
    if (cross) { const tag = W.el("span", "q-chip warn", "跨探究点"); tag.title = `挂入后标签改为“${ADD.item.topic}”（教师修改）`; head.append(tag); }
    const preview = W.el("button", "text-button disclosure-text", "预览"); preview.type = "button"; preview.setAttribute("aria-expanded", "false");
    const mount = W.el("button", "capsule compact", "挂入题池"); mount.type = "button";
    head.append(preview, mount);
    row.append(head);
    let panel = null;
    preview.addEventListener("click", () => {
      const open = preview.getAttribute("aria-expanded") !== "true";
      preview.setAttribute("aria-expanded", String(open));
      if (open && !panel) { panel = window.Bank.questionCard(it); row.append(panel); }
      if (panel) panel.hidden = !open;
    });
    mount.addEventListener("click", async () => {
      mount.disabled = true;
      const data = await applyBatch([{item: item.id, id: it.id, action: "add", relabel: true}], {snap,
        done: (result) => `已挂入 ${it.id}` + ((result.results || [])[0]?.label_written ? "，并把标签改到本题探究点（教师修改）" : "")});
      if (data?.results?.some((result) => result.id === it.id && result.result === "ok")) { row.classList.add("is-mounted"); mount.textContent = "已挂入"; }
      else mount.disabled = false;
    });
    return row;
  }
  function renderPreview() {
    if (!ADD.preview) return;
    ADD.preview.replaceChildren();
    const stem = ADD.stem.value.trim();
    if (!stem) { ADD.preview.append(W.el("p", "muted-text", "输入题干后在此实时预览")); return; }
    ADD.preview.append(html("q-stem", stem, null));
    for (const line of ADD.options.value.split("\n").map((row) => row.trim()).filter(Boolean)) ADD.preview.append(html("q-stem", line, null));
    const answer = ADD.answer.value.trim(), solution = ADD.solution.value.trim();
    if (answer || solution) {
      const panel = W.el("div", "q-answer");
      for (const [label, latex] of [["答案", answer], ["解析", solution]]) {
        const row = W.el("div", "q-answer-row");
        row.append(W.el("span", "q-answer-label", label));
        row.append(latex ? html("q-answer-body", latex, null) : W.el("div", "q-answer-body muted", "原书未给出"));
        panel.append(row);
      }
      ADD.preview.append(panel);
    }
  }
  async function submitNew() {
    const item = ADD.item, snap = ADD.snap;
    if (!item || !snap || ADD.submit.disabled) return;
    if (!reviewReady(snap, [item.id])) return;
    const stem = ADD.stem.value.trim();
    if (!stem) { ADD.newStatus.textContent = "题干 LaTeX 不能为空"; ADD.stem.focus(); return; }
    const fullText = ADD.full.value.trim();
    const full = fullText ? Number(fullText) : null;
    if (fullText && !(Number.isFinite(full) && full > 0 && full <= 150)) { ADD.newStatus.textContent = "满分须大于 0 且不超过 150"; return; }
    const options = ADD.options.value.split(/\r\n|\r|\n/).map((line) => line.trim()).filter(Boolean);
    const choice = ["单选题", "多选题", "选择题"].includes(ADD.type.value);
    if ((choice && (options.length !== 4 || options.some((line, index) => !line.replace(new RegExp(`^${"ABCD"[index]}[.．]\\s*`), "").trim()))) || (!choice && options.length)) {
      ADD.newStatus.textContent = choice ? "选择题须填写四个非空选项，每行一个" : "非选择题的选项须留空";
      ADD.options.focus(); return;
    }
    const payload = {exam: snap.exam.exam, item: item.id, stem_latex: stem, type: ADD.type.value, difficulty: ADD.level.value};
    if (full !== null) payload.full = full;
    if (ADD.options.value.trim()) payload.options_latex = ADD.options.value.trim();
    if (ADD.answer.value.trim()) payload.answer_latex = ADD.answer.value.trim();
    if (ADD.solution.value.trim()) payload.solution_latex = ADD.solution.value.trim();
    if (ADD.note.value.trim()) payload.note = ADD.note.value.trim();
    ADD.submit.disabled = true; ADD.submit.textContent = "正在录入…"; ADD.newStatus.textContent = "";
    flushOpen();
    try {
      const data = await WR.enqueue(async () => {
        const result = await postApi("exam/pool-add", payload);
        harmonize(result, snap, [], [item.id]);
        return result;
      });
      if (ADD.item !== item || ADD.snap !== snap) return;
      for (const node of [ADD.stem, ADD.options, ADD.answer, ADD.solution, ADD.note, ADD.full]) node.value = "";
      renderPreview();
      ADD.newStatus.textContent = `已录入 ${data.id || "新题"} 并挂入本题题池` + (data.snapshot && !data.snapshot.ok ? "（页面快照未刷新）" : "");
      W.showToast(`已录入 ${data.id || "新题"} 并挂入题池`, true);
    } catch (error) {
      if (ADD.item !== item || ADD.snap !== snap) return;
      ADD.newStatus.textContent = `没有保存：${error.message}`;
    } finally {
      if (ADD.item === item && ADD.snap === snap) {
        ADD.submit.disabled = false; ADD.submit.textContent = "录入并挂入题池";
      }
    }
  }

  /* ---------------- 班级统计（匿名计数与比率；图表规格见 design.md） ---------------- */
  function hideTip() { if (tip) tip.hidden = true; document.querySelector(".viz .is-hover")?.classList.remove("is-hover"); }
  function tooltip(node, content, anchor) {
    const show = () => {
      if (!tip) { tip = W.el("div", "viz-tooltip"); tip.setAttribute("role", "tooltip"); tip.id = "viz-tooltip"; document.body.append(tip); }
      hideTip();
      const [value, label] = content();
      tip.replaceChildren(W.el("strong", "", value), W.el("span", "", label));
      tip.hidden = false;
      const rect = (anchor || node).getBoundingClientRect(), box = tip.getBoundingClientRect();
      const left = Math.min(window.innerWidth - box.width - 8, Math.max(8, rect.left + rect.width / 2 - box.width / 2));
      const top = rect.top - box.height - 8 >= 8 ? rect.top - box.height - 8 : rect.bottom + 8;
      tip.style.left = `${left}px`; tip.style.top = `${top}px`;
      node.classList.add("is-hover");
    };
    node.addEventListener("pointerenter", show);
    node.addEventListener("focus", show);
    node.addEventListener("pointerleave", hideTip);
    node.addEventListener("blur", hideTip);
  }
  function table(head, rows) {
    const wrap = W.el("div", "viz-table-wrap");
    const node = W.el("table", "viz-table");
    const thead = W.el("thead"), tr = W.el("tr");
    head.forEach((label) => tr.append(W.el("th", "", label)));
    thead.append(tr);
    const tbody = W.el("tbody");
    for (const row of rows) { const line = W.el("tr"); row.forEach((cell) => line.append(W.el("td", "", cell))); tbody.append(line); }
    node.append(thead, tbody); wrap.append(node);
    return wrap;
  }
  function vizCard(title, chart, tableNode) {
    const card = W.el("figure", "viz");
    const head = W.el("figcaption", "viz-head");
    head.append(W.el("span", "viz-title", title));
    const views = W.el("div", "segmented viz-switch"); views.setAttribute("role", "group"); views.setAttribute("aria-label", `${title}：显示方式`);
    const body = W.el("div", "viz-body");
    body.append(chart, tableNode);
    tableNode.hidden = true;
    for (const [label, showTable] of [["图表", false], ["表格", true]]) {
      const button = W.el("button", "", label); button.type = "button"; button.setAttribute("aria-pressed", String(!showTable));
      button.addEventListener("click", () => {
        chart.hidden = showTable; tableNode.hidden = !showTable; hideTip();
        for (const other of views.children) other.setAttribute("aria-pressed", String(other === button));
      });
      views.append(button);
    }
    head.append(views);
    card.append(head, body);
    return card;
  }
  function niceTicks(max) {
    const step = [1, 2, 5, 10, 20, 50, 100].find((value) => max / value <= 4) || Math.ceil(max / 4);
    const top = Math.max(step, Math.ceil(max / step) * step);
    const ticks = [];
    for (let value = 0; value <= top; value += step) ticks.push(value);
    return ticks;
  }
  function histogram(stats) {
    const bins = (stats.histogram || []).filter((bin) => number(bin.from) && number(bin.to) && number(bin.count) && bin.to > bin.from);
    const fraction = bins.every((bin) => bin.to <= 1.0001);
    const full = number(stats.full_total) ? stats.full_total : null;
    const rangeText = (bin) => fraction
      ? `得分率 ${Math.round(bin.from * 100)}%–${Math.round(bin.to * 100)}%` + (full ? `（${scoreText(bin.from * full)}–${scoreText(bin.to * full)} 分）` : "")
      : `${scoreText(bin.from)}–${scoreText(bin.to)} 分`;
    const edgeText = (value) => fraction ? `${Math.round(value * 100)}%` : scoreText(value);
    const span = bins.length ? bins[bins.length - 1].to - bins[0].from : 1;
    const ticks = niceTicks(Math.max(1, ...bins.map((bin) => bin.count)));
    const top = ticks[ticks.length - 1];
    const plot = W.el("div", "hist");
    const area = W.el("div", "hist-plot");
    for (const tick of ticks) {
      const line = W.el("span", "hist-line"); line.style.bottom = `${(tick / top) * 100}%`;
      line.append(W.el("span", "hist-tick", String(tick)));
      area.append(line);
    }
    const columns = W.el("div", "hist-cols");
    for (const bin of bins) {
      const column = W.el("div", "hist-col"); column.tabIndex = 0; column.setAttribute("role", "img");
      column.style.flexGrow = String(((bin.to - bin.from) / span) * 100);
      column.setAttribute("aria-label", `${rangeText(bin)}：${bin.count} 人`);
      const bar = W.el("span", "hist-bar"); bar.style.height = `${(bin.count / top) * 100}%`;
      if (bin.count) bar.append(W.el("span", "hist-value", String(bin.count)));
      tooltip(column, () => [`${bin.count} 人`, rangeText(bin)], bar);
      columns.append(column);
    }
    area.append(columns);
    const axis = W.el("div", "hist-axis");
    if (bins.length) {
      const low = bins[0].from, high = bins[bins.length - 1].to;
      const edges = [...bins.map((bin) => bin.from), high];
      const every = edges.length > 7 ? 2 : 1;
      edges.forEach((edge, index) => {
        if (index % every && index !== edges.length - 1) return;
        const label = W.el("span", "hist-edge", edgeText(edge));
        label.style.left = `${((edge - low) / (high - low)) * 100}%`;
        axis.append(label);
      });
    }
    plot.append(area, axis);
    const rows = bins.map((bin) => [rangeText(bin), `${bin.count}`]);
    return {chart: plot, rows};
  }
  function bands(stats) {
    const entries = Object.entries(stats.bands || {}).filter(([, count]) => number(count));
    const total = entries.reduce((sum, [, count]) => sum + count, 0);
    const wrap = W.el("div", "bands");
    wrap.dataset.n = String(entries.length);
    const share = (count) => total ? `${Math.round((count / total) * 100)}%` : "—";
    if (entries.length >= 2 && entries.length <= 5 && total > 0) {
      const bar = W.el("div", "band-bar");
      entries.forEach(([name, count], index) => {
        if (!count) return;
        const segment = W.el("span", "band-seg"); segment.dataset.i = String(index + 1); segment.tabIndex = 0; segment.setAttribute("role", "img");
        segment.style.flexGrow = String(count);
        segment.setAttribute("aria-label", `${name} ${count} 人，${share(count)}`);
        tooltip(segment, () => [`${count} 人`, `${name} · ${share(count)}`]);
        bar.append(segment);
      });
      wrap.append(bar);
    }
    const legend = W.el("ul", "viz-legend");
    entries.forEach(([name, count], index) => {
      const row = W.el("li");
      const swatch = W.el("span", "swatch"); swatch.dataset.i = String(index + 1); swatch.setAttribute("aria-hidden", "true");
      row.append(swatch, W.el("span", "", name), W.el("span", "viz-legend-value", `${count} 人 · ${share(count)}`));
      legend.append(row);
    });
    wrap.append(legend);
    return {chart: wrap, rows: entries.map(([name, count]) => [name, `${count}`, share(count)])};
  }
  function barList(rows, className) {
    const list = W.el("ol", "bar-list" + (className ? " " + className : ""));
    for (const row of rows) {
      const li = W.el("li", "bar-row"); li.tabIndex = 0;
      li.setAttribute("aria-label", row.aria);
      const track = W.el("span", "bar-track"), fill = W.el("span", "bar-fill");
      fill.style.width = `${Math.max(0, Math.min(1, row.value)) * 100}%`;
      track.append(fill);
      li.append(W.el("span", "bar-label", row.label), track, W.el("span", "bar-value", row.text));
      tooltip(li, () => row.tip, fill);
      list.append(li);
    }
    return list;
  }
  function renderStats() {
    const box = $("exam-stats");
    const stats = V.snap.exam.stats;
    box.hidden = !stats;
    if (!stats) { box.replaceChildren(); return; }
    const header = W.el("h2", "group-header");
    header.append(W.el("span", "", "班级统计"), W.el("span", "group-count", number(stats.n) ? `匿名 · ${stats.n} 人` : "匿名"));
    const kpis = W.el("div", "kpi-row");
    const tile = (label, value, unit, note) => {
      const node = W.el("div", "kpi");
      node.append(W.el("span", "kpi-label", label));
      const line = W.el("span", "kpi-value", value);
      if (unit) line.append(W.el("span", "kpi-unit", unit));
      node.append(line);
      if (note) node.append(W.el("span", "q-chip warn kpi-note", note));
      return node;
    };
    const total = number(stats.full_total) ? ` / ${scoreText(stats.full_total)}` : "";
    kpis.append(tile("参考人数", number(stats.n) ? String(stats.n) : "—", " 人", stats.small_sample ? "样本过小" : ""),
                tile("平均分", number(stats.mean) ? scoreText(stats.mean) : "—", total),
                tile("中位数", number(stats.median) ? scoreText(stats.median) : "—", total));
    const grid = W.el("div", "viz-grid");
    const hist = histogram(stats), band = bands(stats);
    const distribution = W.el("div", "viz-stack");
    distribution.append(hist.chart, band.chart);
    const distributionTable = W.el("div", "viz-stack");
    distributionTable.append(table(["得分段", "人数"], hist.rows), table(["分数段", "人数", "占比"], band.rows));
    grid.append(vizCard("分数分布", distribution, distributionTable));
    const items = V.snap.exam.items.filter((item) => number(stats.items?.[item.id]?.rate));
    if (items.length) {
      const rows = items.map((item) => {
        const entry = stats.items[item.id];
        const discrimination = number(entry.discrimination) ? `区分度 ${entry.discrimination.toFixed(2)}${stats.small_sample ? "（样本过小）" : ""}` : "";
        return {label: shortLabel(item), value: entry.rate, text: percent(entry.rate), aria: `${item.label} 得分率 ${percent(entry.rate)}`,
                tip: [percent(entry.rate), [item.label, entry.difficulty, discrimination].filter(Boolean).join(" · ")],
                cells: [item.label, percent(entry.rate), entry.difficulty || "—", number(entry.discrimination) ? entry.discrimination.toFixed(2) : "—"]};
      });
      grid.append(vizCard("各题得分率", barList(rows, "is-compact"), table(["题目", "得分率", "实测难度", "区分度"], rows.map((row) => row.cells))));
    }
    const topics = (stats.topics_lost || []).filter((entry) => entry.topic && number(entry.lost)).sort((a, b) => b.lost - a.lost).slice(0, 8);
    if (topics.length) {
      const max = Math.max(...topics.map((entry) => entry.lost)) || 1;
      const rows = topics.map((entry) => {
        const share = number(entry.share) ? percent(entry.share) : "";
        const text = `${scoreText(entry.lost)} 分` + (share ? ` · ${share}` : "");
        return {label: entry.topic, value: entry.lost / max, text, aria: `${entry.topic} 失分 ${text}`,
                tip: [`${scoreText(entry.lost)} 分`, [entry.topic, share && `占全部失分 ${share}`, entry.lesson_id].filter(Boolean).join(" · ")],
                cells: [entry.topic, scoreText(entry.lost), share || "—"]};
      });
      grid.append(vizCard("失分最多的探究点", barList(rows, "is-stacked"), table(["探究点", "失分", "占全部失分"], rows.map((row) => row.cells))));
    }
    box.replaceChildren(header, kpis, grid);
  }

  /* ---------------- 页面应用与入口 ---------------- */
  function applyPage(prev) {
    if (!V.snap) return;
    renderHeader();
    const view = $("view-exam");
    if (V.page === "list") {
      teardownAll();
      view.classList.add("has-filters");
      renderStats();
      renderList();
    } else {
      if (V.page !== "all") teardownAll();
      view.classList.remove("has-toc", "has-filters");
      $("exam-stats").hidden = true;
      $("exam-groups").hidden = false;
      const entry = $("exam-review-entry");
      if (entry) entry.hidden = true;
      const labelReview = $("exam-label-review");
      if (labelReview) labelReview.hidden = true;
      const labelReviewEntry = $("exam-label-review-entry");
      if (labelReviewEntry) labelReviewEntry.hidden = true;
      if (V.page === "review") renderReviewList();
      else if (V.page === "label-review") renderLabelReview();
      else if (V.page === "feedback") renderFeedback();
      else if (V.page === "all") renderAll();
      else renderItem();
    }
    if (prev !== undefined && prev !== V.page) window.scrollTo(0, 0);
    W.markCurrent(`exam/${V.snap.exam.exam}`);
    paintViewSwitch();
  }
  // #/exam/<考次> 是考次首页，#/exam/<考次>/<题号> 是题页（题号形如 q05、q15-1，考次名现无 /），
  // #/exam/<考次>/全部 是整卷总览页（末段“全部”先识别，不抢题号规则；“全部”开头的考次名不受影响）。
  function splitExamRoute(text) {
    const match = /^(.*)\/([^/]+)$/.exec(text || "");
    if (match && match[2] === "全部" && match[1]) return {exam: match[1], item: null, all: true};
    if (match && match[2] === "标签审核" && match[1]) return {exam: match[1], item: null, labelReview: true};
    if (match && match[2] === "反馈" && match[1]) return {exam: match[1], item: null, feedback: true};
    if (match && match[2] === "冲突" && match[1]) return {exam: match[1], item: null, conflict: true};
    if (match && /^q\d/i.test(match[2])) return {exam: match[1], item: match[2]};
    return {exam: text || "", item: null};
  }
  async function render(route) {
    W = window.Workbench;
    const token = ++V.token;
    if (!route.exam) { location.replace("#/exams"); return; }
    $("exam-empty").hidden = true;
    $("exam-empty-action").textContent = "回到全部考试";
    $("exam-empty-action").href = "#/exams";
    await loadDirectory();
    if (token !== V.token) return;
    let {exam: examName, item: itemId, all, feedback, conflict, labelReview} = splitExamRoute(route.exam);
    let entry = entryFor(examName);
    // 末段像题号或“全部”但前缀不是已发布的考次（例如考次名本身带 q 开头或以“全部”结尾的段）时按整段考次名再找一次
    if ((itemId || all || feedback || conflict || labelReview) && !entry?.file) {
      examName = route.exam; itemId = null; all = feedback = conflict = labelReview = false; entry = entryFor(examName);
    }
    // 没有发布题池的考次（例如只有讲评课件的周考01）按资料页显示这一次考试的资料。
    if (!itemId && !entry?.file && W.examItems(W.sessionKey(examName)).length) { W.showSession(route, W.sessionKey(examName)); return; }
    if (!directory) { showMessage("试卷分析暂时无法显示", directoryError); return; }
    if (!entry) { showMessage("没有这次考试", `考试快照里没有“${examName}”。`); return; }
    if (!entry.file) {
      showMessage(`${examName} 还没有题池`, entry.error ? `快照未生成：${entry.error}` : "在本机运行 qb exam pool 发布题池后，再运行 python3 workspace.py index。");
      return;
    }
    if (V.name !== entry.exam) {
      V.name = entry.exam; V.snap = null; V.filter = ""; V.located = null; V.focus = null;
      V.excludedOpen = new Map(); V.allShown = new Map(); V.restOpen = new Map(); V.groupOpen = new Map(); V.cards = new Map();
      V.allIndex = -1; teardownAll();
      V.page = "list"; V.item = null;
      RV.active = false; RV.filter = ""; RV.index = 0;
      window.scrollTo(0, 0);
      $("exam-eyebrow").textContent = "考试";
      $("exam-title").textContent = `${entry.exam} 试卷分析`;
      $("exam-lead").textContent = ""; $("exam-note").hidden = true;
      $("exam-stages").replaceChildren();
      $("exam-stats").hidden = true;
      $("exam-count").textContent = "";
      // 载入期间保留左栏版式（只清空内容），标题不会在载入完成时左右跳动。
      $("view-exam").classList.remove("has-toc"); $("view-exam").classList.add("has-filters");
      $("exam-filters").replaceChildren(); $("exam-filter-chips").replaceChildren(); $("exam-toc-list").replaceChildren();
      const reviewEntry = $("exam-review-entry");
      if (reviewEntry) reviewEntry.hidden = true;
      const labelReviewEntry = $("exam-label-review-entry");
      if (labelReviewEntry) labelReviewEntry.hidden = true;
      $("exam-groups").hidden = false;
      $("exam-groups").replaceChildren(W.el("p", "loading", "正在载入试卷分析…"));
    }
    let snap;
    try { snap = await loadSnapshot(entry); }
    catch (error) { if (token === V.token) showMessage("试卷分析暂时无法显示", `快照无法载入（${error.message}）。请运行 python3 workspace.py index。`); return; }
    if (token !== V.token || $("view-exam").hidden) return;
    if (itemId && !snap.exam.items.some((row) => row.id === itemId)) {
      showMessage("没有这道题", `试卷“${entry.exam}”里没有“${itemId}”。`);
      $("exam-empty-action").textContent = "回到本次考试";
      $("exam-empty-action").href = `#/exam/${encodeURIComponent(entry.exam)}`;
      return;
    }
    V.snap = snap;
    if (V.item !== itemId) { V.located = null; }
    V.item = itemId;
    const prev = V.page;
    V.page = itemId ? "item" : all ? "all" : feedback ? "feedback" : conflict ? "review" : labelReview ? "label-review" : "list";
    if (conflict) { RV.active = true; RV.filter = "conflict"; RV.index = 0; }
    if (V.focus?.item === itemId) {
      V.located = {item: itemId, cand: V.focus.cand};
      const cand = snap.exam.items.find((row) => row.id === itemId)?.candidates?.find((row) => row.id === V.focus.cand);
      if (cand) ensureLocatedVisible(snap.exam.items.find((row) => row.id === itemId), cand);
    }
    applyPage(prev);
    if (feedback) refreshFeedback(snap);
  }
  function load() { W = W || window.Workbench; return loadDirectory().then(() => entries()); }
  function init() {
    W = window.Workbench;
    buildNav();
    loadDirectory().then(buildNav);
    $("exam-jump").addEventListener("change", (event) => jumpTo(Number(event.target.value)));
    // 待复核清单与考次首页同一 URL：清单上点“逐题列表”直接退清单，不靠 hash 变化
    $("exam-view-list")?.addEventListener("click", (event) => {
      if (V.page === "review") { event.preventDefault(); backToList(); }
    });
    document.addEventListener("keydown", onReviewKey);
    // 决定默认合并 300ms；页面刷新/关闭前先发出尚未提交的最后一批。
    window.addEventListener("pagehide", flushOpen);
    window.addEventListener("scroll", () => { hideTip(); if (!V.spyFrame) V.spyFrame = requestAnimationFrame(spy); }, {passive: true});
    window.addEventListener("resize", () => { hideTip(); if (!$("view-exam").hidden) measureToolbar(); spy(); });
  }
  window.Exam = {init, render, load, entries, analysisRow};
})();
