"use strict";
/* 题库浏览与选题篮：数据来自 workspace.py index 经 qb bank show 导出的快照（工作台/题库/）；选题篮经 qb bank tex 导出 PDF/LaTeX。 */
(function () {
  const R = window.WorkspaceRender;
  const $ = (id) => document.getElementById(id);
  const collator = new Intl.Collator("zh-CN", {numeric: true});
  const PARTS = ["导学案", "练习册", "备用题库", "教师备用习题", "测评卷", "学科网", "工作站"];
  const TYPES = ["单选题", "多选题", "填空题", "解答题", "综合题"];
  const DIFFICULTY = ["基础", "中档", "较难"];
  const KIND = {例: "例题", 变式: "变式", 训练: "训练", 易错: "易错"};
  const TOPIC_BY = {source: "原书", teacher: "教师修改", agent: "AI 标注", rule: "规则标注", knn: "相似度标注"};
  const PAGE = 24;
  const COMPREHENSIVE_ROUTE = "comprehensive";
  const COMPREHENSIVE_LESSON_ID = "cx-comprehensive";
  const BASKET_KEY = "workbench.basket";
  const MODE_KEY = "workbench.basketMode";
  // 导出设置（本机偏好）：LaTeX 主题、标题、副标题、是否隐藏题目来源
  const EXPORT_KEY = "workbench.basketExport";
  const DEFAULT_TEMPLATE = {id: "dailytest3", default_title: ""};
  let W = null;
  let directory = null;
  let directoryError = null;
  let directoryRequest = null;
  const shelves = new Map();
  const loading = new Map();
  const state = {shelf: null, units: [], rendered: 0, current: null, filtersFor: null, comprehensiveTopics: null};
  let basketRenderToken = 0;

  /* ---------------- 数据 ---------------- */
  async function loadDirectory() {
    if (directory) return directory;
    if (directoryRequest) return directoryRequest;
    directoryError = null;
    directoryRequest = fetch("题库/目录.json", {cache: "no-store"})
      .then((response) => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
      .then((data) => { directory = data; return directory; })
      .catch((error) => {
        directoryError = location.protocol === "file:" ? "题库需要通过本地服务打开：双击“打开工作台.command”。" : `题库快照无法载入（${error.message}）。请运行 python3 workspace.py index。`;
        directoryRequest = null;
        return null;
      });
    return directoryRequest;
  }
  function loadShelf(key) {
    if (shelves.has(key)) return Promise.resolve(shelves.get(key));
    if (!loading.has(key)) {
      const shelf = directory.shelves.find((s) => s.key === key);
      loading.set(key, fetch("题库/" + encodeURIComponent(shelf.file), {cache: "no-store"})
        .then((response) => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); })
        .then((data) => { data.items.forEach((item, order) => { item.shelf = key; item.order = order; }); shelves.set(key, data.items); return data.items; })
        .catch((error) => { loading.delete(key); throw error; }));
    }
    return loading.get(key);
  }
  function shelfTitle(shelf) {
    return shelf.chapter ? `${W.chapterName(shelf.chapter)} ${shelf.title}` : "外部题源与未归章";
  }

  /* ---------------- 选题篮（本机浏览器偏好，不同步） ---------------- */
  function basket() {
    try { const value = JSON.parse(localStorage.getItem(BASKET_KEY) || "[]"); return Array.isArray(value) ? value.filter((entry) => entry && entry.id && entry.shelf) : []; }
    catch (_) { return []; }
  }
  function saveBasket(entries) {
    try { localStorage.setItem(BASKET_KEY, JSON.stringify(entries)); } catch (_) { W.showToast("浏览器禁止保存选题篮", false); }
    updateBasketCount();
  }
  function inBasket(id) { return basket().some((entry) => entry.id === id); }
  function removeFromBasket(id) { saveBasket(basket().filter((entry) => entry.id !== id)); }
  function toggleBasket(item, button) {
    const entries = basket();
    const index = entries.findIndex((entry) => entry.id === item.id);
    if (index >= 0) entries.splice(index, 1); else entries.push({id: item.id, shelf: item.shelf});
    saveBasket(entries);
    const added = index < 0;
    if (button) setBasketButton(button, added);
    W.showToast(added ? `已加入选题篮：${item.id}` : `已移出选题篮：${item.id}`, true);
  }
  function setBasketButton(button, added) {
    button.setAttribute("aria-pressed", String(added));
    button.setAttribute("aria-label", `${added ? "移出" : "加入"}选题篮`);
    button.title = added ? "移出选题篮" : "加入选题篮";
  }
  function updateBasketCount() {
    const count = document.querySelector('[data-route="basket"] .count');
    if (count) count.textContent = String(basket().length);
  }

  /* ---------------- 侧栏 ---------------- */
  function navItem(href, label, count, route, level, icon, parent) {
    const link = W.el("a", `nav-item level-${level}`);
    link.href = href; link.dataset.route = route; link.title = label;
    if (level) link.dataset.parent = parent || "bank";
    const name = W.el("span", "nav-name");
    if (icon) name.append(icon);
    name.append(W.el("span", "nav-text", label));
    link.append(name);
    if (count !== null) link.append(W.el("span", "count", String(count)));
    return link;
  }
  function icon(tone, paths) {
    const span = W.el("span", `app-icon ${tone}`);
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = `<svg viewBox="0 0 16 16">${paths}</svg>`;
    return span;
  }
  const BOOK_ICON = '<path d="M3 3.2c1.8-.7 3.6-.6 5 .6v9.4c-1.4-1.1-3.2-1.3-5-.6z"/><path d="M13 3.2c-1.8-.7-3.6-.6-5 .6v9.4c1.4-1.1 3.2-1.3 5-.6z"/>';
  const BOOK_TONES = ["icon-orange", "icon-blue", "icon-purple", "icon-teal", "icon-indigo"];
  function shelfRoute(shelf) { return `#/bank/${encodeURIComponent(shelf.book)}/${encodeURIComponent(shelf.name)}`; }
  async function buildNav() {
    const container = $("nav-bank");
    await loadDirectory();
    const parts = [];
    if (directory) {
      // 题库按五册分组：默认收起（侧栏里资料库与考试已占大半屏），只随当前访问的一册临时展开；展开状态记在本机。
      const shelvesByBook = new Map();
      for (const shelf of directory.shelves) {
        if (!shelvesByBook.has(shelf.book)) shelvesByBook.set(shelf.book, []);
        shelvesByBook.get(shelf.book).push(shelf);
      }
      directory.books.forEach((book, index) => {
        const bookShelves = shelvesByBook.get(book.id) || [];
        const count = bookShelves.reduce((sum, shelf) => sum + shelf.count, 0);
        const row = navItem(`#/bank/${encodeURIComponent(book.id)}`, book.id, count, `bank/${book.id}`, 0,
                            icon(BOOK_TONES[index % BOOK_TONES.length], BOOK_ICON));
        const children = bookShelves.map((shelf) => navItem(shelfRoute(shelf), shelfTitle(shelf), shelf.count, `bank/${shelf.key}`, 1, null, `bank/${book.id}`));
        parts.push(children.length ? W.navTree({key: `题库/${book.id}`, open: false, row, children}) : row);
      });
    } else {
      parts.push(navItem("#/bank", "题库概览", "—", "bank", 0, icon("icon-teal", '<path d="M3 3.5h10v9H3z"/><path d="M5.5 6.5h5M5.5 9.5h3"/>')));
    }
    // 综合分类由 agent 经 MCP classify_topic_add 写入词表；题库页从现有快照汇总，不改快照结构。
    parts.push(navItem("#/bank/comprehensive", "综合分类", null, "bank/comprehensive", 0,
                       icon("icon-teal", '<path d="M2.5 3.5h11v9h-11z"/><path d="M5 6.5h6M5 9h4"/>')));
    parts.push(navItem("#/basket", "选题篮", basket().length, "basket", 0, icon("icon-green", '<path d="M3 6h10l-1.2 6.2a1.5 1.5 0 0 1-1.5 1.3H5.7a1.5 1.5 0 0 1-1.5-1.3z"/><path d="M6 6l1.5-3M10 6 8.5 3"/>')));
    parts.push(navItem("#/label", "标签管理", null, "label", 0, icon("icon-purple", '<path d="M2.5 3.5h5.2l5.8 5.8-4.2 4.2-5.8-5.8z"/><circle class="solid" cx="5.6" cy="6.6" r="1.1"/>')));
    container.replaceChildren(...parts);
    W.markCurrent(W.currentRoute().key);
  }

  /* ---------------- 概览与列表 ---------------- */
  function setHeader(eyebrow, title, lead) {
    $("bank-eyebrow").textContent = eyebrow;
    $("bank-title").textContent = title;
    $("bank-lead").textContent = lead;
    document.title = `${title} · 教学工作台`;
  }
  function showError(message) {
    $("bank-toolbar").hidden = true;
    $("bank-overview").hidden = true;
    $("bank-list").replaceChildren();
    $("bank-count").textContent = "";
    $("bank-empty").hidden = false;
    $("bank-empty-title").textContent = "题库暂时无法显示";
    $("bank-empty-text").textContent = message;
    $("bank-reset").hidden = true;
  }
  function renderBookOverview(bookId) {
    const bookShelves = directory.shelves.filter((shelf) => shelf.book === bookId);
    const count = bookShelves.reduce((sum, shelf) => sum + shelf.count, 0);
    const usable = bookShelves.reduce((sum, shelf) => sum + shelf.usable, 0);
    setHeader("题库", bookId, `${count} 题，可用 ${usable} 题 · 快照生成于 ${new Date(directory.generated_at).toLocaleString("zh-CN", {month: "long", day: "numeric", hour: "2-digit", minute: "2-digit"})}`);
    $("bank-toolbar").hidden = true;
    $("bank-list").replaceChildren();
    $("bank-more").hidden = true;
    $("bank-empty").hidden = true;
    $("bank-count").textContent = `${bookShelves.length} 个分册`;
    $("bank-order").textContent = "按章排列";
    const grid = $("bank-overview");
    grid.hidden = false;
    grid.replaceChildren(...bookShelves.map((shelf) => {
      const card = W.el("a", "shelf-card");
      card.href = shelfRoute(shelf);
      card.append(W.el("span", "shelf-kicker", shelf.chapter ? W.chapterName(shelf.chapter) : "其他"), W.el("span", "shelf-title", shelfTitle(shelf)));
      const bar = W.el("span", "meter"); const fill = W.el("span", "meter-fill");
      fill.style.width = `${Math.round((shelf.usable / Math.max(1, shelf.count)) * 100)}%`; bar.append(fill);
      card.append(bar, W.el("span", "shelf-stats", `${shelf.count} 题 · 可用 ${shelf.usable}`));
      return card;
    }));
  }
  function simpleType(type) { return type.startsWith("综合题") ? "综合题" : type; }
  function sectionKey(section) { return (section || "").split(".").map((n) => n.padStart(3, "0")).join("."); }
  function groupOf(item) {
    if (item.section) {
      const lesson = item.lesson ? ` · 第${item.lesson}课时` : "";
      return [`s${item.section}/${item.lesson || 0}`, `${item.section} ${item.lesson_title}${lesson}`, [0, sectionKey(item.section), item.lesson || 0]];
    }
    if (item.prefix === "gz") {
      const module = item.module || (item.chapter ? "本章综合" : "未分模块");
      return [`gz/${module}`, item.chapter ? module : `工作站 · ${module}`, [item.chapter ? 1 : 2, module]];
    }
    return [`o${item.lesson_title}`, item.lesson_title || (item.chapter ? "本章综合" : "其他"), [1, item.order]];
  }
  function searchText(item) {
    if (!item.search) item.search = `${item.id} ${item.source} ${item.topic || ""} ${item.stem} ${item.subparts.map((part) => part.latex).join(" ")} ${item.options.map((option) => option[1]).join(" ")}`
      .replace(/\\[A-Za-z]+/g, " ").replace(/[$\\{}]/g, "").toLocaleLowerCase();
    return item.search;
  }
  function fillSelect(select, values, label, format) {
    const current = select.value;
    select.replaceChildren(new Option(label, ""), ...values.map(([value, count]) => new Option(`${format ? format(value) : value}（${count}）`, value)));
    select.value = values.some(([value]) => value === current) ? current : "";
  }
  function counted(list, key, order) {
    const counts = new Map();
    for (const item of list) { const value = key(item); if (value) counts.set(value, (counts.get(value) || 0) + 1); }
    const values = [...counts.entries()];
    if (order) values.sort((a, b) => (order.indexOf(a[0]) + 1 || 99) - (order.indexOf(b[0]) + 1 || 99));
    return values;
  }
  function prepareFilters(items, key) {
    if (state.filtersFor === key) return;
    state.filtersFor = key;
    fillSelect($("bank-part"), counted(items, (item) => item.part, PARTS), "所有来源");
    fillSelect($("bank-type"), counted(items, (item) => simpleType(item.type), TYPES), "所有题型");
    fillSelect($("bank-difficulty"), counted(items, (item) => item.difficulty, DIFFICULTY), "所有难度");
    const topics = counted(items, (item) => item.topic);
    fillSelect($("bank-topic"), topics, "所有探究点");
  }
  async function loadComprehensive() {
    if (!W.served()) throw new Error("综合分类需要通过工作台服务打开：双击“打开工作台.command”。");
    const response = await fetch(W.api("label/topics"), {cache: "no-store"});
    const body = await response.json().catch(() => null);
    if (!response.ok || !body?.ok) throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
    const lesson = (body.data?.lessons || []).find((row) => row.lesson_id === COMPREHENSIVE_LESSON_ID);
    const topics = new Set((lesson?.topics || []).map((row) => row?.topic).filter((topic) => typeof topic === "string" && topic.trim()));
    const all = (await Promise.all(directory.shelves.map((shelf) => loadShelf(shelf.key)))).flat();
    // ponytail: 只复制命中的题，避免把虚拟 shelf 写回原始快照对象的 shelf 字段。
    const items = all.filter((item) => topics.has(item.topic)).map((item) => ({...item, shelf: COMPREHENSIVE_ROUTE}));
    state.comprehensiveTopics = topics;
    shelves.set(COMPREHENSIVE_ROUTE, items);
    return items;
  }
  async function renderComprehensive() {
    const key = COMPREHENSIVE_ROUTE;
    state.shelf = key;
    state.filtersFor = null;
    state.comprehensiveTopics = null;
    for (const id of ["bank-part", "bank-type", "bank-difficulty", "bank-topic"]) $(id).value = "";
    $("bank-search").value = "";
    $("bank-overview").hidden = true;
    $("bank-toolbar").hidden = false;
    $("bank-reset").hidden = false;
    $("bank-order").textContent = "按综合分类排列";
    setHeader("题库 · 综合", "综合分类", "不限定教材的知识点，例如权方和不等式、极坐标；在题卡“修改标签”中选择或新建。");
    $("bank-list").replaceChildren(W.el("p", "loading", "正在载入综合分类…"));
    $("bank-count").textContent = "";
    try { await loadComprehensive(); }
    catch (error) { showError(`综合分类无法载入（${error.message}）。`); return; }
    if (state.shelf !== key || $("view-bank").hidden) return;
    prepareFilters(shelves.get(key) || [], key);
    renderList();
    if (!state.comprehensiveTopics?.size) {
      $("bank-empty-text").textContent = "还没有综合探究点；请让 agent 通过 classify_topic_add 新建后刷新。";
    }
  }
  async function renderShelf(shelf) {
    const key = shelf.key;
    $("bank-overview").hidden = true;
    $("bank-toolbar").hidden = false;
    $("bank-reset").hidden = false;
    $("bank-order").textContent = shelf.chapter ? "按课时排列" : "按来源与模块排列";
    setHeader(`题库 · ${shelf.book}`, shelfTitle(shelf), `${shelf.count} 题，可用 ${shelf.usable} 题${shelf.chapter ? "" : " · 本册以外或尚未确定归属的题目"}`);
    if (state.shelf !== key) {
      state.shelf = key;
      for (const id of ["bank-part", "bank-type", "bank-difficulty", "bank-topic"]) $(id).value = "";
      $("bank-search").value = "";
    }
    if (!shelves.has(key)) {
      $("bank-list").replaceChildren(W.el("p", "loading", "正在载入题目…"));
      $("bank-count").textContent = "";
    }
    let items;
    try { items = await loadShelf(key); } catch (error) { showError(`分册无法载入（${error.message}）。请运行 python3 workspace.py index。`); return; }
    if (state.shelf !== key || $("view-bank").hidden) return;
    prepareFilters(items, key);
    renderList();
  }
  function filtered() {
    const items = shelves.get(state.shelf) || [];
    const query = $("bank-search").value.trim().toLocaleLowerCase();
    const part = $("bank-part").value, type = $("bank-type").value, difficulty = $("bank-difficulty").value, topic = $("bank-topic").value;
    const usableOnly = $("bank-usable").getAttribute("aria-pressed") === "true";
    for (const id of ["bank-part", "bank-type", "bank-difficulty", "bank-topic"]) $(id).classList.toggle("is-set", Boolean($(id).value));
    const base = items.filter((item) => (!part || item.part === part) && (!type || simpleType(item.type) === type) && (!difficulty || item.difficulty === difficulty)
      && (!topic || item.topic === topic) && (!query || searchText(item).includes(query)));
    return {items, base, list: usableOnly ? base.filter((item) => item.usable) : base, usableOnly};
  }
  function renderList() {
    const {items, base, list, usableOnly} = filtered();
    const hidden = base.length - list.length;
    $("bank-count").textContent = `${list.length} / ${items.length} 题` + (usableOnly && hidden ? ` · 已隐藏 ${hidden} 道不可用题` : "");
    $("bank-empty").hidden = list.length !== 0;
    $("bank-empty-title").textContent = "没有找到匹配的题目";
    $("bank-empty-text").textContent = usableOnly && hidden ? "当前条件下只有不可用题；关闭“只看可用”可以查看。" : "试试较短的关键词，或清除筛选条件。";
    const groups = new Map();
    for (const item of list) {
      const [key, label, order] = groupOf(item);
      if (!groups.has(key)) groups.set(key, {label, order, items: []});
      groups.get(key).items.push(item);
    }
    const compare = (a, b) => {
      for (let i = 0; i < Math.max(a.length, b.length); i++) {
        const x = a[i] ?? "", y = b[i] ?? "";
        const result = typeof x === "number" && typeof y === "number" ? x - y : collator.compare(String(x), String(y));
        if (result) return result;
      }
      return 0;
    };
    const partOrder = (item) => (PARTS.indexOf(item.part) + 1 || 99) * 100000 + item.order;
    const sorted = [...groups.values()].sort((a, b) => compare(a.order, b.order));
    state.units = sorted.flatMap((group) => [{group}, ...group.items.sort((a, b) => partOrder(a) - partOrder(b)).map((item) => ({item}))]);
    state.rendered = 0; state.current = null;
    $("bank-list").replaceChildren();
    renderMore();
  }
  function renderMore() {
    const stack = $("bank-list");
    let count = 0;
    while (state.rendered < state.units.length && count < PAGE) {
      const unit = state.units[state.rendered++];
      if (unit.group) {
        const section = W.el("section", "group");
        const header = W.el("h2", "group-header");
        header.append(W.el("span", "", unit.group.label), W.el("span", "group-count", `${unit.group.items.length} 题`));
        state.current = W.el("div", "question-stack");
        section.append(header, state.current);
        stack.append(section);
      } else {
        state.current.append(questionCard(unit.item));
        count++;
      }
    }
    $("bank-more").hidden = state.rendered >= state.units.length;
  }

  /* ---------------- 题目卡片 ---------------- */
  function plainLength(latex) {
    return latex.replace(/\\[A-Za-z]+/g, "x").replace(/[${}\\^_]/g, "").length;
  }
  function optionsBlock(options, base) {
    if (!options.length) return null;
    const longest = Math.max(...options.map(([, latex]) => plainLength(latex)));
    const block = W.el("ol", `q-options cols-${longest <= 10 ? 4 : longest <= 24 ? 2 : 1}`);
    for (const [label, latex] of options) {
      const li = W.el("li", "q-option");
      li.append(W.el("span", "q-option-label", `${label}.`));
      const body = W.el("span", "q-option-body");
      body.innerHTML = R.latexToHtml(latex, base).replace(/^<p>|<\/p>$/g, "");
      li.append(body); block.append(li);
    }
    return block;
  }
  function figuresBlock(figures, base) {
    const urls = figures.map((figure) => R.assetUrl(base, figure)).filter(Boolean);
    if (!urls.length) return null;
    const block = W.el("div", "q-figures");
    for (const url of urls) {
      const img = W.el("img", "q-figure"); img.src = url; img.alt = "题图"; img.loading = "lazy";
      block.append(img);
    }
    return block;
  }
  function html(className, latex, base) {
    const node = W.el("div", className);
    node.innerHTML = R.latexToHtml(latex, base);
    return node;
  }
  function answerPanel(item) {
    const panel = W.el("div", "q-answer");
    const answer = item.answer || item.subparts.filter((part) => part.answer).map((part) => `${part.label || ""} ${part.answer}`).join("\\par ");
    const row = (label, latex, empty) => {
      const block = W.el("div", "q-answer-row");
      block.append(W.el("span", "q-answer-label", label));
      if (latex) block.append(html("q-answer-body", latex, item.base)); else block.append(W.el("div", "q-answer-body muted", empty));
      return block;
    };
    if (answer) panel.append(row("答案", answer, ""));
    panel.append(row("解析", item.solution, "原书未给出"));
    return panel;
  }
  function questionCard(item, options = {}) {
    const card = W.el("article", "q-card" + (item.usable ? "" : " is-unusable"));
    card.setAttribute("aria-label", `题目 ${item.id}`);
    const head = W.el("header", "q-head");
    const chips = W.el("div", "q-chips");
    const id = W.el("button", "q-id", item.id); id.type = "button"; id.title = "复制题号";
    id.addEventListener("click", () => W.copyText(item.id, null, `已复制题号 ${item.id}`));
    chips.append(id, W.el("span", "q-chip", simpleType(item.type)));
    if (KIND[item.kind]) chips.append(W.el("span", "q-chip", KIND[item.kind]));
    if (item.difficulty) { const d = W.el("span", `q-chip level-${DIFFICULTY.indexOf(item.difficulty)}`, item.difficulty); d.title = item.difficulty_by === "rule" ? "难度由规则推断" : "难度"; chips.append(d); }
    if (item.topic) {
      const source = TOPIC_BY[item.topic_by] || "来源未注明";
      const topic = W.el("span", "q-chip topic", item.topic);
      topic.title = `探究点（${source}）`;
      topic.append(W.el("span", "q-chip-note", source));
      chips.append(topic);
    }
    for (const sub of item.subs || []) {
      if (typeof sub !== "string" || !sub.trim()) continue;
      const chip = W.el("span", "q-chip sub", sub);
      chip.title = `小标签：${sub}`;
      chips.append(chip);
    }
    if (item.curriculum_provisional === true) {
      const curriculum = W.el("span", "q-chip", "章节推定");
      curriculum.title = "按原知识点归类，未新增探究点标签";
      chips.append(curriculum);
    }
    if (!item.usable) { const bad = W.el("span", "q-chip warn", "不可用"); bad.title = item.reasons.join("；"); chips.append(bad); }
    head.append(chips);
    const tools = W.el("div", "q-tools");
    const edit = W.el("button", "text-button", "修改标签"); edit.type = "button";
    edit.setAttribute("aria-label", `修改题目 ${item.id} 的标签`); edit.setAttribute("aria-haspopup", "dialog");
    edit.addEventListener("click", (event) => { event.stopPropagation(); window.Label?.edit(item.id); });
    tools.append(edit);
    tools.append(W.deleteButton("bank", item));
    if (options.basket) {
      tools.append(options.basket);
    } else {
      const add = W.el("button", "icon-button basket-toggle"); add.type = "button";
      add.append(W.glyph("glyph-add", ["M8 3.5v9M3.5 8h9"]), W.glyph("glyph-added", ["m3.5 8.5 3 3 6-7"]));
      setBasketButton(add, inBasket(item.id));
      add.addEventListener("click", () => toggleBasket(item, add));
      tools.append(add);
    }
    head.append(tools);
    card.append(head);
    const body = W.el("div", "q-body");
    if (item.stem) body.append(html("q-stem", item.stem, item.base));
    const opts = optionsBlock(item.options, item.base); if (opts) body.append(opts);
    for (const part of item.subparts) {
      const sub = W.el("div", "q-subpart");
      if (part.label) sub.append(W.el("span", "q-subpart-label", part.label));
      sub.append(html("q-subpart-body", part.latex, item.base));
      const subOptions = optionsBlock(part.options, item.base); if (subOptions) sub.append(subOptions);
      const subFigures = figuresBlock(part.figures, item.base); if (subFigures) sub.append(subFigures);
      body.append(sub);
    }
    const figs = figuresBlock(item.figures, item.base); if (figs) body.append(figs);
    card.append(body);
    const foot = W.el("footer", "q-foot");
    foot.append(W.el("span", "q-source", item.source));
    if (!item.usable && item.reasons.length) foot.append(W.el("span", "q-reason", item.reasons[0]));
    const actions = W.el("div", "q-actions");
    const original = item.original && W.catalogItem("教学资料/" + item.original);
    if (original) {
      const link = W.el("button", "text-button", "原件"); link.type = "button";
      link.title = `预览原件：${original.title}`;
      link.addEventListener("click", () => W.openPreview(original, [original]));
      actions.append(link);
    }
    const toggle = W.el("button", "text-button disclosure-text", "答案与解析"); toggle.type = "button";
    const showAll = $("bank-answers").getAttribute("aria-pressed") === "true";
    toggle.setAttribute("aria-expanded", String(showAll));
    let panel = null;
    const setOpen = (open) => {
      toggle.setAttribute("aria-expanded", String(open));
      if (open && !panel) { panel = answerPanel(item); card.append(panel); }
      if (panel) panel.hidden = !open;
    };
    toggle.addEventListener("click", () => setOpen(toggle.getAttribute("aria-expanded") !== "true"));
    actions.append(toggle);
    foot.append(actions);
    card.append(foot);
    if (showAll) setOpen(true);
    return card;
  }

  /* ---------------- 选题篮视图 ---------------- */
  let latexThemes = null;
  function exportSettings() {
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(EXPORT_KEY) || "{}") || {}; } catch (_) { saved = {}; }
    return {template: typeof saved.template === "string" ? saved.template : "dailytest3", title: saved.title || "", subtitle: saved.subtitle || "",
            hideSource: saved.hideSource !== false};
  }
  function saveExportSettings(patch) {
    try { localStorage.setItem(EXPORT_KEY, JSON.stringify({...exportSettings(), ...patch})); } catch (_) { /* 仅是界面偏好 */ }
  }
  async function loadLatexThemes() {
    if (latexThemes) return latexThemes;
    try { latexThemes = (await window.Themes?.load())?.latex || []; }
    catch (_) { latexThemes = []; }
    return latexThemes;
  }
  function currentTemplate() {
    const wanted = exportSettings().template;
    return (latexThemes || []).find((theme) => theme.id === wanted)
      || (latexThemes || []).find((theme) => theme.id === "dailytest3") || DEFAULT_TEMPLATE;
  }
  function renderExportSettings() {
    const settings = exportSettings();
    const template = currentTemplate();
    const group = $("basket-template");
    group.replaceChildren(...(latexThemes || []).map((theme) => {
      const button = W.el("button", "", theme.name);
      button.type = "button";
      button.setAttribute("aria-pressed", String(theme.id === template.id));
      if (theme.summary) button.title = theme.summary;
      button.addEventListener("click", () => { saveExportSettings({template: theme.id}); renderExportSettings(); });
      return button;
    }));
    for (const [id, value] of [["basket-title", settings.title], ["basket-subtitle", settings.subtitle]]) {
      const input = $(id);
      if (document.activeElement !== input) input.value = value;
    }
    $("basket-title").placeholder = template.default_title;
    $("basket-subtitle").placeholder = "可不填";
    $("basket-hide-source").setAttribute("aria-pressed", String(settings.hideSource));
  }
  function exportOptions() {
    const settings = exportSettings();
    const template = currentTemplate();
    return {template: template.id, title: settings.title.trim(), subtitle: settings.subtitle.trim(),
            hideSource: settings.hideSource};
  }
  function shellQuote(text) { return /^[\w\u4e00-\u9fff（）·.:：-]+$/.test(text) ? text : `'${text.replace(/'/g, "'\\''")}'`; }
  function command(entries, mode) {
    const options = exportOptions();
    const version = mode === "teacher" ? "教师版" : "学生版";
    const parts = ["python3 qb bank tex", ...entries.map((entry) => entry.id), "--mode", mode];
    parts.push("--template", options.template);
    if (options.title) parts.push(`--title=${shellQuote(options.title)}`);
    if (options.subtitle) parts.push(`--subtitle=${shellQuote(options.subtitle)}`);
    parts.push(options.hideSource ? "--strip-origin" : "--source", "--out", `scratch/选题篮_${version}.tex`);
    return parts.join(" ");
  }
  function basketMode() {
    try { return localStorage.getItem(MODE_KEY) === "teacher" ? "teacher" : "student"; } catch (_) { return "student"; }
  }
  function setBasketMode(mode) {
    try { localStorage.setItem(MODE_KEY, mode); } catch (_) { /* 仅是界面偏好 */ }
    for (const value of ["student", "teacher"]) $(`basket-mode-${value}`).setAttribute("aria-pressed", String(value === mode));
  }
  function dispositionName(header) {
    const match = /filename\*=UTF-8''([^;]+)/i.exec(header || "");
    try { return match ? decodeURIComponent(match[1]) : null; } catch (_) { return null; }
  }
  async function exportBasket(entries, format, button) {
    if (!W.served()) { W.showToast("导出需要通过工作台服务打开：双击“打开工作台.command”", false); return; }
    const label = button.textContent;
    button.disabled = true; button.textContent = format === "pdf" ? "正在生成 PDF…" : "正在导出…";
    try {
      const options = exportOptions();
      const query = new URLSearchParams({ids: entries.map((entry) => entry.id).join(","), mode: basketMode(), format, source: options.hideSource ? "0" : "1"});
      query.set("template", options.template);
      if (options.title) query.set("title", options.title);
      if (options.subtitle) query.set("subtitle", options.subtitle);
      const response = await fetch(W.api(`basket?${query}`), {cache: "no-store"});
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(body?.errors?.[0] || `HTTP ${response.status}`);
      }
      const blob = await response.blob();
      const name = dispositionName(response.headers.get("Content-Disposition")) || `选题篮.${format}`;
      const link = document.createElement("a");
      link.href = URL.createObjectURL(blob); link.download = name;
      document.body.append(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(link.href), 5000);
      W.showToast(`已下载 ${name}`, true);
    } catch (error) {
      W.showToast(`导出失败：${error.message}`, false);
    } finally {
      button.disabled = false; button.textContent = label;
    }
  }
  async function renderBasket() {
    const token = ++basketRenderToken;
    const entries = basket();
    $("basket-lead").textContent = entries.length ? `${entries.length} 道题` : "";
    setBasketMode(basketMode());
    await loadLatexThemes();
    if (token !== basketRenderToken) return;
    renderExportSettings();
    $("basket-empty").hidden = entries.length !== 0;
    $("basket-actions").hidden = entries.length === 0;
    const list = $("basket-list");
    // 题目载入前按钮还没有绑定处理函数，先禁用，避免慢网络下点了没反应。
    const actions = ["basket-pdf", "basket-tex", "basket-copy-ids", "basket-copy-command"];
    for (const id of actions) $(id).disabled = true;
    list.replaceChildren(W.el("p", "loading", "正在载入…"));
    if (!entries.length) { list.replaceChildren(); return; }
    await loadDirectory();
    if (token !== basketRenderToken) return;
    if (!directory) { list.replaceChildren(W.el("p", "error", directoryError)); return; }
    const found = [];
    for (const entry of entries) {
      try {
        const items = await findItems([entry.id], entry.shelf);
        found.push([entry, items.get(entry.id) || null]);
      } catch (error) { found.push([entry, null, error.message]); }
      if (token !== basketRenderToken) return;
    }
    const moved = new Map(found.filter(([entry, item]) => item && entry.shelf !== item.shelf).map(([entry, item]) => [entry.id, item.shelf]));
    if (moved.size) saveBasket(basket().map((entry) => moved.has(entry.id) ? {...entry, shelf: moved.get(entry.id)} : entry));
    if (token !== basketRenderToken || $("view-basket").hidden) return;
    const stack = W.el("div", "question-stack");
    found.forEach(([entry, item, error], index) => {
      const controls = W.el("div", "basket-controls");
      const move = (delta, label, path) => {
        const button = W.el("button", "icon-button"); button.type = "button"; button.setAttribute("aria-label", label); button.title = label;
        button.disabled = index + delta < 0 || index + delta >= found.length;
        button.append(W.glyph("", [path]));
        button.addEventListener("click", () => { const next = basket(); const [moved] = next.splice(index, 1); next.splice(index + delta, 0, moved); saveBasket(next); renderBasket(); });
        return button;
      };
      const remove = W.el("button", "icon-button"); remove.type = "button"; remove.setAttribute("aria-label", `移出 ${entry.id}`); remove.title = "移出选题篮";
      remove.append(W.glyph("", ["m4 4 8 8M12 4l-8 8"]));
      remove.addEventListener("click", () => { saveBasket(basket().filter((e) => e.id !== entry.id)); renderBasket(); });
      controls.append(move(-1, "上移", "M8 12.5v-9M4 7.5l4-4 4 4"), move(1, "下移", "M8 3.5v9M4 8.5l4 4 4-4"), remove);
      if (item) stack.append(questionCard(item, {basket: controls}));
      else {
        const missing = W.el("article", "q-card is-unusable");
        const head = W.el("header", "q-head");
        head.append(W.el("div", "q-chips", `${entry.id} · ${error ? `暂时无法载入（${error}）` : "当前题库快照中不存在"}`), controls);
        missing.append(head); stack.append(missing);
      }
    });
    list.replaceChildren(stack);
    const usable = found.filter(([, item]) => item && item.usable).map(([entry]) => entry);
    const excluded = entries.length - usable.length;
    $("basket-copy-ids").onclick = () => W.copyText(entries.map((entry) => entry.id).join(" "), null, `已复制 ${entries.length} 个题号`);
    const needUsable = () => { if (!usable.length) W.showToast("选题篮里没有可用题", false); return usable.length > 0; };
    $("basket-copy-command").onclick = () => {
      if (needUsable()) W.copyText(command(usable, basketMode()), null, excluded ? `已复制命令，排除 ${excluded} 道不可用题` : "已复制 qb 命令");
    };
    for (const format of ["pdf", "tex"]) {
      $(`basket-${format}`).onclick = () => { if (needUsable()) exportBasket(usable, format, $(`basket-${format}`)); };
    }
    for (const id of actions) $(id).disabled = false;
    $("basket-clear").onclick = () => {
      const button = $("basket-clear");
      if (button.dataset.confirm !== "1") {
        button.dataset.confirm = "1"; button.textContent = "再点一次清空";
        setTimeout(() => { button.dataset.confirm = ""; button.textContent = "清空"; }, 3000);
        return;
      }
      button.dataset.confirm = ""; button.textContent = "清空";
      saveBasket([]); renderBasket();
    };
  }

  /* ---------------- 入口 ---------------- */
  async function render(route) {
    if (route.view === "basket") return renderBasket();
    await loadDirectory();
    if (route.view !== "bank" || $("view-bank").hidden) return;
    if (!directory) { setHeader("题库", "题库", ""); showError(directoryError); return; }
    if (route.book === COMPREHENSIVE_ROUTE) return route.chapter ? location.replace("#/bank/comprehensive") : renderComprehensive();
    if (!directory.books.length) { setHeader("题库", "题库", ""); showError("题库快照缺少书册信息，请运行 python3 workspace.py index。"); return; }
    const home = directory.books[0].id;
    // 空 hash 与未知册落必修第一册概览；旧的单段 #/bank/第N章（含外部题源）重定向到必修第一册对应行，书签不失效。
    if (!route.book || !directory.books.some((book) => book.id === route.book)) {
      const legacy = route.book && directory.shelves.find((shelf) => shelf.book === home && shelf.name === route.book);
      location.replace(legacy ? `#/bank/${encodeURIComponent(legacy.book)}/${encodeURIComponent(legacy.name)}` : `#/bank/${encodeURIComponent(home)}`);
      return;
    }
    if (!route.chapter) return renderBookOverview(route.book);
    const shelf = directory.shelves.find((entry) => entry.book === route.book && entry.name === route.chapter);
    if (!shelf) { location.replace(`#/bank/${encodeURIComponent(route.book)}`); return; }
    await renderShelf(shelf);
  }
  function init() {
    W = window.Workbench;
    buildNav();
    $("bank-form").addEventListener("submit", (event) => event.preventDefault());
    let timer = 0;
    $("bank-search").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(renderList, 160); });
    for (const id of ["bank-part", "bank-type", "bank-difficulty", "bank-topic"]) $(id).addEventListener("change", renderList);
    for (const id of ["bank-usable", "bank-answers"]) {
      $(id).addEventListener("click", () => { const button = $(id); button.setAttribute("aria-pressed", String(button.getAttribute("aria-pressed") !== "true")); renderList(); });
    }
    $("bank-reset").addEventListener("click", () => {
      for (const id of ["bank-part", "bank-type", "bank-difficulty", "bank-topic"]) $(id).value = "";
      $("bank-search").value = ""; renderList(); $("bank-search").focus();
    });
    W.onVisible($("bank-more"), () => { if (!$("view-bank").hidden && state.units.length) renderMore(); });
    window.addEventListener("storage", (event) => {
      if (event.key !== null && event.key !== BASKET_KEY) return;
      updateBasketCount();
      if (!$("view-basket")?.hidden) renderBasket();
    });
    for (const mode of ["student", "teacher"]) $(`basket-mode-${mode}`).addEventListener("click", () => setBasketMode(mode));
    $("basket-title").addEventListener("input", () => saveExportSettings({title: $("basket-title").value}));
    $("basket-subtitle").addEventListener("input", () => saveExportSettings({subtitle: $("basket-subtitle").value}));
    $("basket-hide-source").addEventListener("click", () => { saveExportSettings({hideSource: !exportSettings().hideSource}); renderExportSettings(); });
  }
  /* 标签页复用：按题号在已导出的分册里找题；修改后同步本页内存中的探究点。 */
  async function findItems(ids, preferred) {
    await loadDirectory();
    if (!directory) throw new Error(directoryError);
    const wanted = new Set(ids), found = new Map();
    const errors = [];
    const keys = directory.shelves.map((shelf) => shelf.key).sort((a, b) => (b === preferred) - (a === preferred));
    for (const key of keys) {
      if (found.size === wanted.size) break;
      try {
        for (const item of await loadShelf(key)) if (wanted.has(item.id)) found.set(item.id, item);
      } catch (error) { errors.push(error.message); }
    }
    if (found.size < wanted.size && errors.length) throw new Error(`部分题库快照无法载入：${[...new Set(errors)].join("；")}`);
    return found;
  }
  function patchTopic(id, topic, by) {
    for (const items of shelves.values()) {
      const item = items.find((entry) => entry.id === id);
      if (item) { item.topic = topic; item.topic_by = by; item.search = null; }
    }
    state.filtersFor = null;
  }
  window.Bank = {init, render, findItems, patchTopic, optionsBlock, removeFromBasket, questionCard: (item, options) => questionCard(item, options)};
})();
