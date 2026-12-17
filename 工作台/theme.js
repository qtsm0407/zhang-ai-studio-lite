"use strict";
/* 课件主题（#/themes、#/themes/<id>）：静态 PPTX/POTX、PDF 样张、LaTeX 源码包、配色与素材。
   目录来自只读快照，下载来自预先构建的样张；网页预览继续使用 PDF。 */
(function () {
  const $ = (id) => document.getElementById(id);
  const W = () => window.Workbench;
  const SNAPSHOT = "主题/目录.json";
  const PALETTE = '<path d="M8 2.2a5.8 5.8 0 1 0 0 11.6c.9 0 1.4-.5 1.4-1.2 0-.8-.7-1.1-.7-1.9 0-.8.6-1.3 1.4-1.3h1.2a2.5 2.5 0 0 0 2.5-2.5C13.8 4.5 11.2 2.2 8 2.2z"/><circle class="solid" cx="5.2" cy="7.2" r=".9"/><circle class="solid" cx="7.4" cy="4.9" r=".9"/><circle class="solid" cx="10.3" cy="5.4" r=".9"/>';
  const MODE = {light: "浅色", dark: "深色"};
  const KIND = {banner: "横幅", wallpaper: "壁纸", mascot: "头像", sticker: "贴画"};
  const SAMPLE_PAGES = {cover: 1, intro: 2, definition: 3, theorem: 4, method: 15, example: 6, exercise: 10, pitfall: 12, summary: 15, homework: 16};
  // 缩略图用到的令牌：界面上的迷你页面直接用主题自己的颜色画出来
  const THUMB = {"--t-bg": "--bg", "--t-page": "--page-bg", "--t-header": "--header-bg", "--t-card": "--card-bg", "--t-border": "--card-border",
                 "--t-border-w": "--card-border-width", "--t-title": "--title-color", "--t-muted": "--muted-color", "--t-btn": "--btn-bg",
                 "--t-accent": "--accent-line", "--t-radius": "--card-radius"};
  const state = {data: null, loading: null, error: "", selected: null, url: ""};

  function el(tag, className, text) { return W().el(tag, className, text); }
  function snapshotUrl() { return new URL(SNAPSHOT, location.href).toString(); }
  function assetUrl(url) { return url ? new URL(url, state.url || snapshotUrl()).toString() : ""; }
  function load() {
    if (state.data) return Promise.resolve(state.data);
    if (state.loading) return state.loading;
    state.url = snapshotUrl();
    state.loading = fetch(state.url, {cache: "no-store"})
      .then((response) => {
        if (response.status === 401) { location.href = new URL("../login", location.href).toString(); throw new Error("需要登录"); }
        if (!response.ok) throw new Error(`主题目录读取失败（${response.status}）`);
        return response.json();
      })
      .then((data) => { state.data = data; state.error = ""; updateNav(); return data; })
      .catch((error) => { state.error = error.message || "主题目录读取失败"; state.loading = null; throw error; });
    return state.loading;
  }

  /* ---------- 侧栏 ---------- */
  function icon() {
    const span = el("span", "app-icon icon-pink");
    span.setAttribute("aria-hidden", "true");
    span.innerHTML = `<svg viewBox="0 0 16 16">${PALETTE}</svg>`;
    return span;
  }
  function ensureNav() {
    const container = $("nav-themes");
    if (!container || container.childElementCount || !W()) return;
    container.append(W().navItem({href: "#/themes", label: "课件主题", count: state.data ? state.data.themes.length : undefined, icon: icon(), route: "themes"}));
  }
  function updateNav() {
    if (!state.data) return;
    const link = $("nav-themes")?.querySelector('.nav-item[data-route="themes"]');
    if (!link) return;
    const count = link.querySelector(".count");
    if (count) count.textContent = String(state.data.themes.length);
    else link.append(el("span", "count", String(state.data.themes.length)));
  }

  /* ---------- 主题卡与缩略图 ---------- */
  function firstSticker(theme) {
    const set = state.data.asset_sets.find((item) => item.id === theme.stickers);
    return set?.items.find((item) => item.ok && item.kind === "sticker") || null;
  }
  function wallpaper(theme) {
    const set = state.data.asset_sets.find((item) => item.id === theme.stickers);
    return set?.items.find((item) => item.ok && item.kind === "wallpaper") || null;
  }
  function thumb(theme) {
    const frame = el("div", "theme-thumb");
    frame.setAttribute("aria-hidden", "true");
    for (const [name, token] of Object.entries(THUMB)) {
      const value = theme.tokens[token];
      if (value) frame.style.setProperty(name, value);
    }
    const paper = wallpaper(theme);
    if (paper) frame.style.setProperty("--t-wall", `url("${assetUrl(paper.url).replace(/"/g, "%22")}")`);
    const bar = el("div", "theme-thumb-bar");
    bar.append(el("span", "theme-thumb-dot"), el("span", "theme-thumb-dot"), el("span", "theme-thumb-dot"));
    const card = el("div", "theme-thumb-card");
    card.append(el("span", "theme-thumb-title"), el("span", "theme-thumb-text"), el("span", "theme-thumb-text short"), el("span", "theme-thumb-btn"));
    frame.append(bar, card);
    const sticker = firstSticker(theme);
    if (sticker) {
      const image = el("img", "theme-thumb-sticker");
      image.src = assetUrl(sticker.url); image.alt = ""; image.loading = "lazy"; image.decoding = "async";
      frame.append(image);
    }
    return frame;
  }
  function assetSummary(theme) {
    const parts = [MODE[theme.mode] || theme.mode];
    parts.push(theme.sticker_count ? `贴画 ${theme.sticker_count}` : "无贴画");
    if (theme.has_wallpaper) parts.push("壁纸");
    return parts.join(" · ");
  }
  function renderPicker() {
    const picker = $("theme-picker");
    picker.replaceChildren(...state.data.themes.map((theme) => {
      const card = el("a", "theme-card");
      card.href = `#/themes/${encodeURIComponent(theme.id)}`;
      card.dataset.theme = theme.id;
      card.setAttribute("aria-current", String(theme.id === state.selected));
      const text = el("span", "theme-card-text");
      text.append(el("span", "theme-card-name", theme.name), el("span", "theme-card-meta", assetSummary(theme)));
      card.append(thumb(theme), text);
      return card;
    }));
  }

  /* ---------- 所选主题 ---------- */
  function section(title, count) {
    const wrapper = el("section", "theme-section");
    const head = el("h2", "section-header");
    head.append(el("span", "", title));
    if (count !== undefined) head.append(el("span", "", count));
    wrapper.append(head);
    return wrapper;
  }
  function sampleUrl(theme, format = "pdf", inline = false) {
    const id = encodeURIComponent(theme.id);
    const files = {pdf: `Beamer/${id}/main.pdf`, zip: `Beamer/${id}/source.zip`,
                   pptx: `PPTX/${id}/main.pptx`, potx: `PPTX/${id}/template.potx`};
    return W().served() ? W().api(`theme/sample?id=${id}&format=${format}${inline ? "&inline=1" : ""}`)
      : assetUrl(files[format]);
  }
  function updateFrame(theme) {
    const frame = $("theme-frame");
    if (frame.dataset.theme === theme.id) return;
    frame.src = `${sampleUrl(theme, "pdf", true)}#page=1`;
    frame.dataset.theme = theme.id;
  }
  function actions(theme) {
    const bar = el("div", "theme-actions");
    const open = el("a", "capsule primary", "打开 PDF 样张");
    open.href = `${sampleUrl(theme, "pdf", true)}#page=1`; open.target = "_blank"; open.rel = "noopener";
    const pdf = el("a", "capsule", "下载 PDF 样张");
    pdf.href = sampleUrl(theme); pdf.setAttribute("download", "");
    pdf.title = "静态 16:9 课件，题目与解答分开呈现";
    const source = el("a", "capsule", "LaTeX 源码包");
    source.href = sampleUrl(theme, "zip"); source.setAttribute("download", "");
    source.title = "下载可编辑的 Beamer 源码、主题与素材";
    bar.append(open);
    if (theme.pptx?.available) {
      const pptx = el("a", "capsule", "PPT 设计示例");
      pptx.href = sampleUrl(theme, "pptx"); pptx.setAttribute("download", "");
      pptx.title = "下载设计参考；新 PPT 按教学内容逐页自主设计";
      bar.append(pptx);
    }
    if (theme.pptx?.template_available) {
      const potx = el("a", "capsule", "历史 PPT 模板");
      potx.href = sampleUrl(theme, "potx"); potx.setAttribute("download", "");
      potx.title = "仅供复现历史课件；新 PPT 不套此模板";
      bar.append(potx);
    }
    bar.append(pdf, source);
    if (W().served()) {
      const download = el("a", "text-button", "旧版 HTML");
      download.href = W().api(`theme/sample?id=${encodeURIComponent(theme.id)}&format=html`);
      download.setAttribute("download", "");
      download.title = "下载保留的旧版 HTML 示例";
      bar.append(download);
    }
    const copy = el("button", "capsule secondary", "复制主题名");
    copy.type = "button";
    copy.title = "做课件时告诉 AI：用这套主题";
    copy.addEventListener("click", () => W().copyText(`${theme.name}（素材 id：${theme.id}，默认交付静态 PPTX 与 LaTeX / Beamer PDF 双格式；PPT 从空白文稿逐页自主设计、不套主题模板，公式使用原生 OMML；LaTeX 可复用主题，无动画）`, null, `已复制：${theme.name}（${theme.id}）`));
    bar.append(copy);
    return bar;
  }
  /* 页型：每种页型在这套主题里的胶囊（用主题自己的颜色画在它的卡片底色上）、用途与出场角色；“看示例”把上面的示例课件翻到这一页 */
  function stickerUrl(theme, key) {
    const set = state.data.asset_sets.find((item) => item.id === theme.stickers);
    const found = set?.items.find((item) => item.key === key && item.ok);
    return found ? assetUrl(found.url) : "";
  }
  function showSlide(theme, slide) {
    const frame = $("theme-frame");
    frame.src = `${sampleUrl(theme, "pdf", true)}#page=${slide}`;
    frame.closest(".theme-stage")?.scrollIntoView({block: "nearest"});
  }
  function pageTypes(theme) {
    const types = state.data.page_types || [];
    if (!types.length) return null;
    const wrapper = section("页型", `${types.length} 种`);
    const list = el("ul", "grouped-list theme-pages");
    const configs = new Map((theme.pages || []).map((page) => [page.type, page]));
    for (const type of types) {
      const config = configs.get(type.type) || {};
      const row = el("li", "theme-page");
      const demo = el("span", "theme-page-demo");
      demo.style.background = theme.tokens["--card-bg"] || "";
      const chip = el("span", "theme-page-chip");
      const hue = type.hue === "primary" ? "--primary" : `--${type.hue}`;
      chip.style.color = theme.tokens[hue] || "";
      chip.style.background = theme.tokens[`${hue}-subtle`] || "";
      chip.style.borderColor = theme.tokens[`${hue}-border`] || "";
      const label = type.type === "example" ? "例 1" : type.type === "exercise" ? "练习 1" : type.name;
      chip.textContent = [config.icon, label].filter(Boolean).join(" ");
      if (config.flavor) chip.append(el("span", "theme-page-flavor", `· ${config.flavor}`));
      demo.append(chip);
      const text = el("span", "theme-page-text");
      text.append(el("span", "theme-page-name", type.name), el("span", "theme-page-use", type.use || ""));
      const cast = el("span", "theme-page-cast");
      for (const sticker of config.stickers || []) {
        const url = stickerUrl(theme, sticker.key);
        if (!url) continue;
        const image = el("img");
        image.src = url; image.alt = sticker.name; image.title = sticker.name; image.loading = "lazy"; image.decoding = "async";
        cast.append(image);
      }
      row.append(demo, text, cast);
      const samplePages = theme.beamer?.sample_pages || state.data.beamer?.sample_pages || SAMPLE_PAGES;
      const slide = samplePages[type.type];
      if (Number.isInteger(slide) && slide > 0) {
        const go = el("button", "text-button theme-page-go", "看示例");
        go.type = "button";
        go.setAttribute("aria-label", `在 PDF 样张里看${type.name}页，第 ${slide} 页`);
        go.addEventListener("click", () => showSlide(theme, slide));
        row.append(go);
      }
      list.append(row);
    }
    wrapper.append(list);
    return wrapper;
  }
  function swatches(theme) {
    const wrapper = section("配色", theme.contrast.ok ? "文字对比度都在 4.5:1 以上" : "有文字对比度不足");
    const card = el("div", "grouped theme-swatches");
    for (const swatch of theme.swatches) {
      if (!swatch.value) continue;
      const row = el("div", "theme-swatch");
      const chip = el("span", "theme-swatch-chip");
      chip.style.background = swatch.value;
      chip.setAttribute("aria-hidden", "true");
      const text = el("span", "theme-swatch-text");
      text.append(el("span", "theme-swatch-name", swatch.label), el("span", "theme-swatch-value", swatch.value));
      row.append(chip, text);
      card.append(row);
    }
    wrapper.append(card);
    const failing = theme.contrast.checks.filter((check) => !check.ok);
    const adjusted = Object.entries(theme.adjusted || {});
    if (failing.length || adjusted.length) {
      const notes = el("ul", "grouped-list theme-notes");
      for (const check of failing) notes.append(el("li", "theme-note is-warning", `${check.label}：${check.ratio ?? "?"}:1，低于 ${theme.contrast.min}:1`));
      for (const [token, info] of adjusted) {
        const note = el("li", "theme-note");
        note.append(el("span", "theme-note-token", `${token}  ${info.from} → ${theme.tokens[token]}`), el("span", "theme-note-why", info.why));
        notes.append(note);
      }
      const title = el("p", "theme-subhead", adjusted.length ? `为了投影看得清，按对比度调深了 ${adjusted.length} 处（色相不变，原值见下）` : "");
      if (adjusted.length) wrapper.append(title);
      wrapper.append(notes);
    }
    return wrapper;
  }
  function assetTile(item, set) {
    const tile = el("figure", `asset-tile${item.kind === "banner" || item.kind === "wallpaper" ? " wide" : ""}${item.ok ? "" : " is-missing"}`);
    const box = el("div", "asset-img");
    if (item.ok && item.url) {
      const image = el("img");
      image.src = assetUrl(item.url); image.alt = `${set.name} · ${item.name}`; image.loading = "lazy"; image.decoding = "async";
      box.append(image);
    } else {
      box.append(el("span", "asset-missing-text", item.problem || "未添加"));
    }
    const caption = el("figcaption", "asset-caption");
    const name = el("span", "asset-name", item.name === item.key ? item.key : `${item.name}`);
    const meta = [KIND[item.kind] || item.kind, item.key];
    if (item.width && item.height) meta.push(`${item.width}×${item.height}`);
    caption.append(name, el("span", "asset-meta", meta.join(" · ")));
    if (item.ok && item.url) {
      const link = el("a", "text-button asset-download", "下载");
      link.href = assetUrl(item.url); link.setAttribute("download", `${set.id}-${item.key}.${item.format || "webp"}`);
      link.setAttribute("aria-label", `下载 ${item.name}`);
      caption.append(link);
    }
    tile.append(box, caption);
    return tile;
  }
  function emptySlot(kind, set, size) {
    const tile = el("figure", "asset-tile wide is-missing");
    const box = el("div", "asset-img");
    box.append(el("span", "asset-missing-text", `放入 ${set.folder}/${kind}.png`));
    const caption = el("figcaption", "asset-caption");
    caption.append(el("span", "asset-name", `${KIND[kind]} · 未添加`), el("span", "asset-meta", size));
    tile.append(box, caption);
    return tile;
  }
  function assets(theme) {
    const set = state.data.asset_sets.find((item) => item.id === theme.stickers) || {id: theme.stickers, name: theme.name, folder: `${state.data.library}/贴画/${theme.stickers}`, items: [], rights: ""};
    const ok = set.items.filter((item) => item.ok);
    const wrapper = section("素材", ok.length ? `${ok.length} 张` : "还没有图片");
    const grid = el("div", "grouped asset-grid");
    const banner = set.items.find((item) => item.kind === "banner");
    const paper = set.items.find((item) => item.kind === "wallpaper");
    grid.append(banner ? assetTile(banner, set) : emptySlot("banner", set, "建议 2100×700"));
    grid.append(paper ? assetTile(paper, set) : emptySlot("wallpaper", set, "建议 2560×1440"));
    for (const item of set.items.filter((row) => row.kind !== "banner" && row.kind !== "wallpaper")) grid.append(assetTile(item, set));
    wrapper.append(grid);
    const foot = el("p", "theme-foot");
    foot.append(el("span", "", `贴画放进 ${set.folder}/，刷新目录后出现在这里和新做的课件里`));
    if (set.rights) foot.append(el("span", "theme-rights", set.rights));
    wrapper.append(foot);
    return wrapper;
  }
  function prompts(theme) {
    const text = [theme.prompts, state.data.prompts_common && `### 通用要求\n\n${state.data.prompts_common}`].filter(Boolean).join("\n\n");
    if (!text) return null;
    const wrapper = section("Q 版素材提示词");
    const details = el("details", "grouped theme-prompts");
    const summary = el("summary", "theme-prompts-summary", "展开提示词（壁纸、横幅、贴画，可逐段复制）");
    const body = el("div", "prompt-body");
    body.innerHTML = window.WorkspaceRender.markdownToHtml(text, state.url);
    for (const block of body.querySelectorAll("pre")) {
      const button = el("button", "copy-command prompt-copy", "复制");
      button.type = "button";
      button.addEventListener("click", () => W().copyText(block.querySelector("code")?.textContent || block.textContent, button, "已复制提示词"));
      block.append(button);
    }
    details.append(summary, body);
    wrapper.append(details);
    return wrapper;
  }
  function sources(theme) {
    const wrapper = section("来源课件", `${theme.sources.length} 份`);
    const list = el("ul", "grouped-list theme-sources");
    for (const source of theme.sources) {
      const row = el("li", "theme-source");
      const item = W().catalogItem(source.path);
      const title = el(item ? "a" : "span", "theme-source-title", item?.title || source.title);
      if (item) { title.href = `../${source.path.split("/").map(encodeURIComponent).join("/")}`; title.target = "_blank"; title.rel = "noopener"; }
      row.append(title, el("span", "theme-source-path", source.exists ? source.path : `${source.path}（本机没有）`));
      list.append(row);
    }
    wrapper.append(list);
    if (theme.origin) wrapper.append(el("p", "theme-foot", theme.origin));
    return wrapper;
  }
  function renderDetail(theme) {
    const head = el("div", "theme-detail-head");
    const title = el("div", "theme-detail-title");
    title.append(el("h2", "", theme.name));
    const meta = ["PPT 设计参考 · Beamer 主题 · 静态", MODE[theme.mode], theme.original_name && `原名：${theme.original_name}`, theme.suits.length && `适合${theme.suits.join("、")}`, theme.status].filter(Boolean);
    title.append(el("p", "theme-detail-meta", meta.join(" · ")));
    head.append(title, actions(theme));
    $("theme-detail-head").replaceChildren(head, el("p", "theme-summary", theme.summary));
    updateFrame(theme);
    $("theme-detail-body").replaceChildren(...[pageTypes(theme), swatches(theme), assets(theme), prompts(theme), sources(theme)].filter(Boolean));
    $("theme-detail").hidden = false;
    $("themes-lead").textContent = `${state.data.themes.length} 套主题 · 默认同时生成 PPTX 与 LaTeX / PDF · 静态无动画 · 素材 ${state.data.asset_sets.reduce((sum, set) => sum + set.items.filter((item) => item.ok).length, 0)} 张`;
  }

  function render(current) {
    ensureNav();
    W().markCurrent("themes");
    const view = $("view-themes");
    const empty = $("themes-empty");
    load().then((data) => {
      if (view.hidden) return;
      empty.hidden = true;
      const wanted = data.themes.find((theme) => theme.id === current.theme) || data.themes.find((theme) => theme.id === state.selected) || data.themes[0];
      state.selected = wanted.id;
      renderPicker();
      renderDetail(wanted);
      document.title = `${wanted.name} · 课件主题 · 教学工作台`;
    }).catch(() => {
      if (view.hidden) return;
      $("theme-picker").replaceChildren();
      $("theme-detail").hidden = true;
      $("themes-empty-text").textContent = `${state.error}。在工作区运行 python3 workspace.py index 后刷新。`;
      empty.hidden = false;
    });
  }
  window.Themes = {render, load};
  document.addEventListener("DOMContentLoaded", () => { ensureNav(); load().catch(() => {}); });
})();
