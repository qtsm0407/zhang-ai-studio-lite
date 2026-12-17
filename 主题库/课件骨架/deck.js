/* 课件运行时：翻页、页型胶囊、答案与分步揭示、字号、全屏、主题切换、贴画与公式。
   构建时（python3 workspace.py theme build）写入两段 JSON：#deck-themes 是本课件带的主题（id、名称、深浅、贴画集、启动画面、
   各页型的图标/叫法/角色贴画 pages、通用轮换贴画 rotation），#deck-assets 是贴画地址 {贴画集: {键: 地址}}（单文件课件里是 data: 地址）。
   不联网，不依赖其他脚本；有 window.katex 时渲染公式。 */
(function () {
  "use strict";
  const root = document.documentElement;
  const read = (id, fallback) => {
    try { return JSON.parse(document.getElementById(id)?.textContent || "null") ?? fallback; } catch (_) { return fallback; }
  };
  const THEMES = read("deck-themes", []);
  const ASSETS = read("deck-assets", {});
  const byId = new Map(THEMES.map((theme) => [theme.id, theme]));
  const RESERVED = new Set(["banner", "wallpaper", "mascot"]);
  const REVEAL = {
    answer: ["example", "查看答案与解析", "收起答案与解析"],
    idea: ["method", "思路点拨", "收起思路点拨"],
    pitfall: ["pitfall", "易错提醒", "收起易错提醒"],
    proof: ["theorem", "证明", "收起证明"],
    note: ["summary", "拓展", "收起拓展"],
  };
  // 页型（主题库/页型规范.md）：胶囊上的字；例题、练习自动编号，data-part 的续页沿用上一页的号
  const PAGES = {intro: "引入", definition: "定义", theorem: "定理", method: "方法", example: "例", exercise: "练习",
                 pitfall: "易错辨析", summary: "小结", homework: "作业"};
  const NUMBERED = new Set(["example", "exercise"]);
  const reduced = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : {matches: false};
  const storeKey = "deck-theme:" + (document.title || location.pathname);
  const $ = (selector, scope = document) => scope.querySelector(selector);
  const slides = [...document.querySelectorAll(".deck-stage > .slide")];
  const stage = $(".deck-stage");
  const count = $(".deck-count");
  const dots = $(".deck-dots");
  const select = $("#deck-theme-select");
  const launch = $(".deck-launch");
  let current = 0;
  let scale = 1;
  let launchTimer = 0;
  let uid = 0;

  /* ---------- 公式：与 KaTeX auto-render 相同的分隔符规则（$$…$$、\[…\] 行间，$…$、\(…\) 行内） ---------- */
  const DELIMITERS = [["$$", "$$", true], ["\\[", "\\]", true], ["\\(", "\\)", false], ["$", "$", false]];
  const SKIP = new Set(["SCRIPT", "STYLE", "TEXTAREA", "PRE", "CODE", "OPTION", "SELECT"]);
  function endOfMath(text, delimiter, start) {
    let depth = 0;
    for (let index = start; index < text.length; index++) {
      if (depth <= 0 && text.startsWith(delimiter, index)) return index;
      const character = text[index];
      if (character === "\\") index++;
      else if (character === "{") depth++;
      else if (character === "}") depth--;
    }
    return -1;
  }
  function splitMath(text) {
    const parts = [];
    let buffer = "";
    for (let index = 0; index < text.length;) {
      if (text[index] === "\\" && text[index + 1] === "$") { buffer += "$"; index += 2; continue; }
      const delimiter = DELIMITERS.find(([left]) => text.startsWith(left, index));
      if (delimiter) {
        const end = endOfMath(text, delimiter[1], index + delimiter[0].length);
        if (end !== -1) {
          if (buffer) parts.push({text: buffer});
          buffer = "";
          parts.push({math: text.slice(index + delimiter[0].length, end), display: delimiter[2]});
          index = end + delimiter[1].length;
          continue;
        }
      }
      buffer += text[index];
      index++;
    }
    if (buffer) parts.push({text: buffer});
    return parts;
  }
  function renderMath(scope) {
    if (!window.katex) return;
    const walker = document.createTreeWalker(scope, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        for (let parent = node.parentElement; parent && parent !== scope.parentElement; parent = parent.parentElement) {
          if (SKIP.has(parent.tagName) || parent.classList.contains("katex") || parent.classList.contains("no-math")) return NodeFilter.FILTER_REJECT;
        }
        return /\$|\\\(|\\\[/.test(node.data) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
      },
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      const parts = splitMath(node.data);
      if (!parts.some((part) => "math" in part)) continue;
      const fragment = document.createDocumentFragment();
      for (const part of parts) {
        if (!("math" in part)) { fragment.append(part.text); continue; }
        const span = document.createElement("span");
        try {
          window.katex.render(part.math, span, {displayMode: part.display, throwOnError: false, strict: "ignore", output: "htmlAndMathml"});
        } catch (_) {
          span.textContent = part.math;
        }
        fragment.append(span);
      }
      node.replaceWith(fragment);
    }
  }

  /* ---------- 翻页 ---------- */
  function slideLabel(slide, index) {
    const chip = $(".page-chip-text", slide)?.textContent || "";
    const title = slide.dataset.title || $(".slide-title, .cover-title, .card-title", slide)?.textContent || "";
    const text = [chip, title.trim() === chip ? "" : title].filter((part) => part.trim()).join(" ");
    return `第 ${index + 1} 页` + (text.trim() ? `：${text.trim().replace(/\s+/g, " ").slice(0, 40)}` : "");
  }
  function pad(number) { return String(number).padStart(2, "0"); }
  function closeReveals(slide) {
    for (const panel of slide.querySelectorAll(".reveal.is-open")) toggleReveal(panel, false);
    for (const node of slide.querySelectorAll(".is-shown")) { node.classList.remove("is-shown"); node.setAttribute("aria-pressed", "false"); }
    setPageAnswer(slide, false);
  }
  // 没写答案块的页（只有填空、正确选项或辨析）：页里补的那个“查看答案”按钮与整页揭示状态一起变
  function setPageAnswer(slide, open) {
    slide.classList.toggle("is-answered", open);
    const button = slide.querySelector(".reveal-btn.is-page-answer");
    if (!button) return;
    button.setAttribute("aria-expanded", String(open));
    renderRevealButton(button);
  }

  /* ---------- 页型胶囊：写明这一页是什么；图标与叫法（flavor）随主题换 ---------- */
  function setupPages() {
    const counters = {};
    for (const slide of slides) {
      const type = slide.dataset.page;
      if (!(type in PAGES) || slide.classList.contains("cover")) continue;
      let text = slide.dataset.label || PAGES[type];
      if (NUMBERED.has(type)) {
        if (!slide.dataset.part || !counters[type]) counters[type] = (counters[type] || 0) + 1;
        text = `${text} ${counters[type]}`;
      }
      const chip = document.createElement("span");
      chip.className = "page-chip";
      chip.dataset.page = type;
      chip.innerHTML = '<span class="page-chip-icon" aria-hidden="true"></span><span class="page-chip-text"></span><span class="page-chip-part"></span><span class="page-chip-flavor"></span>';
      chip.querySelector(".page-chip-text").textContent = text;
      chip.querySelector(".page-chip-part").textContent = slide.dataset.part || "";
      const head = $(":scope > .slide-head", slide);
      if (head) head.prepend(chip);
      else {
        const holder = document.createElement("header");
        holder.className = "slide-head is-chip-only";
        holder.append(chip);
        slide.prepend(holder);
      }
    }
  }
  function applyPages(theme) {
    const config = theme?.pages || {};
    for (const chip of document.querySelectorAll(".page-chip")) {
      const page = config[chip.dataset.page] || {};
      chip.querySelector(".page-chip-icon").textContent = page.icon || "";
      chip.querySelector(".page-chip-flavor").textContent = page.flavor || "";
    }
  }
  function show(index) {
    if (!slides.length) return;
    index = Math.max(0, Math.min(slides.length - 1, index));
    // 防剧透：翻页时把所有答案、思路、易错都收起来
    for (const slide of slides) closeReveals(slide);
    slides[current]?.classList.remove("is-active");
    current = index;
    slides[current].classList.add("is-active");
    if (count) count.textContent = `${pad(current + 1)} / ${pad(slides.length)}`;
    for (const [number, dot] of [...(dots?.children || [])].entries()) dot.setAttribute("aria-current", String(number === current));
    // 只滚动页码条自己：scrollIntoView 在工作台的预览框里会连带滚动外层页面
    const dot = dots?.children[current];
    if (dot && (dot.offsetLeft < dots.scrollLeft || dot.offsetLeft + dot.offsetWidth > dots.scrollLeft + dots.clientWidth)) {
      dots.scrollLeft = dot.offsetLeft - (dots.clientWidth - dot.offsetWidth) / 2;
    }
    for (const button of document.querySelectorAll('[data-act="prev"]')) button.disabled = current === 0;
    for (const button of document.querySelectorAll('[data-act="next"]')) button.disabled = current === slides.length - 1;
    if (stage) stage.scrollTop = 0;
  }

  /* ---------- 答案与分步揭示 ---------- */
  function renderRevealButton(button) {
    const kind = button.dataset.kind in REVEAL ? button.dataset.kind : "answer";
    const open = button.getAttribute("aria-expanded") === "true";
    const theme = byId.get(root.dataset.theme) || THEMES[0];
    const glyph = theme?.pages?.[REVEAL[kind][0]]?.icon || "";
    const panel = document.getElementById(button.getAttribute("aria-controls") || "");
    const label = panel?.dataset.label;
    const text = button.classList.contains("is-page-answer") ? (open ? "收起答案" : "查看答案")
      : open ? (label ? `收起${label}` : REVEAL[kind][2]) : (label || REVEAL[kind][1]);
    const icon = document.createElement("span");
    icon.className = "reveal-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = glyph;
    icon.hidden = !glyph;
    button.replaceChildren(icon, document.createTextNode(text));
  }
  function toggleReveal(panel, open) {
    const button = document.getElementById(panel.dataset.button || "");
    const kind = panel.dataset.kind in REVEAL ? panel.dataset.kind : "answer";
    const next = open ?? !panel.classList.contains("is-open");
    panel.classList.toggle("is-open", next);
    if (button) {
      button.setAttribute("aria-expanded", String(next));
      renderRevealButton(button);
    }
    const slide = panel.closest(".slide");
    if (slide && kind === "answer") {
      slide.classList.toggle("is-answered", [...slide.querySelectorAll(".reveal")].some((item) => (item.dataset.kind || "answer") === "answer" && item.classList.contains("is-open")));
    }
  }
  function revealButton(panel) {
    const kind = panel.dataset.kind in REVEAL ? panel.dataset.kind : "answer";
    panel.dataset.kind = kind;
    panel.id ||= `deck-reveal-${++uid}`;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "reveal-btn";
    button.id = `${panel.id}-button`;
    button.dataset.kind = kind;
    button.setAttribute("aria-controls", panel.id);
    button.setAttribute("aria-expanded", "false");
    panel.dataset.button = button.id;
    renderRevealButton(button);
    button.addEventListener("click", () => toggleReveal(panel));
    if (!panel.hasAttribute("data-notitle") && !panel.querySelector(":scope > .reveal-title")) {
      const title = document.createElement("span");
      title.className = "reveal-title";
      title.textContent = panel.dataset.label || REVEAL[kind][1].replace(/^查看/, "");
      panel.prepend(title);
    }
    return button;
  }
  function setupReveals() {
    for (const slide of slides) {
      const panels = [...slide.querySelectorAll(".reveal")];
      let bar = null;
      let previous = null;
      for (const panel of panels) {
        // 相邻的几块揭示内容共用一排按钮
        if (!bar || previous.nextElementSibling !== panel) {
          bar = document.createElement("div");
          bar.className = "reveal-bar";
          panel.before(bar);
        }
        bar.append(revealButton(panel));
        previous = panel;
      }
      // 有填空、标了正确选项或辨析判断、却没写答案块的页：补一个只负责揭示的按钮
      const needsAnswer = slide.querySelector(".blank, [data-correct], .judge > li[data-verdict]") && !panels.some((panel) => panel.dataset.kind === "answer");
      if (needsAnswer) {
        const host = [...slide.querySelectorAll(".card")].pop() || slide;
        const holder = document.createElement("div");
        holder.className = "reveal-bar";
        const button = document.createElement("button");
        button.type = "button"; button.className = "reveal-btn is-page-answer"; button.dataset.kind = "answer";
        button.setAttribute("aria-expanded", "false");
        renderRevealButton(button);
        button.addEventListener("click", () => setPageAnswer(slide, !slide.classList.contains("is-answered")));
        holder.append(button);
        host.append(holder);
      }
    }
  }
  // 填空与辨析可以一条一条地揭：点一下这一空（这一条）只揭开它，再点收起；整页揭示仍用答案按钮或 A 键
  function setupSingles() {
    for (const node of document.querySelectorAll(".deck-stage .blank, .deck-stage .judge > li[data-verdict]")) {
      node.tabIndex = 0;
      node.setAttribute("role", "button");
      node.setAttribute("aria-label", node.classList.contains("blank") ? "揭开这一空" : "揭开这一条的判断");
      const flip = (event) => {
        if (event.target.closest("a, button, input, select, textarea")) return;
        if (node.closest(".slide")?.classList.contains("is-answered")) return;
        node.classList.toggle("is-shown");
        node.setAttribute("aria-pressed", String(node.classList.contains("is-shown")));
      };
      node.addEventListener("click", flip);
      node.addEventListener("keydown", (event) => {
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); event.stopPropagation(); flip(event); }
      });
    }
  }
  function toggleAnswer() {
    const slide = slides[current];
    if (!slide) return;
    const panel = [...slide.querySelectorAll(".reveal")].find((item) => item.dataset.kind === "answer");
    if (panel) toggleReveal(panel);
    else slide.querySelector('.reveal-btn[data-kind="answer"]')?.click();
  }

  /* ---------- 主题、贴画与主题专属文字 ---------- */
  function assetUrl(set, key) { return (ASSETS[set] && ASSETS[set][key]) || ""; }
  function stickerKeys(set) { return Object.keys(ASSETS[set] || {}).filter((key) => !RESERVED.has(key)); }
  function applyStickers(theme) {
    const set = theme?.stickers || "";
    // 通用轮换用构建时定下的 rotation（与 workspace_themes.sticker_plan 同一算法），旧课件没有就用全部已嵌入的贴画
    const keys = (theme?.rotation || stickerKeys(set)).filter((key) => assetUrl(set, key));
    const roleUsed = {};
    let slot = 0;
    for (const image of document.querySelectorAll("img[data-sticker]")) {
      const wanted = image.dataset.sticker || "auto";
      let url = "";
      if (wanted.includes("/")) {
        const [fixedSet, key] = wanted.split("/");
        url = assetUrl(fixedSet, key);
      } else if (wanted === "auto") {
        // 页型有指定角色（主题 pages.<页型>.stickers）就按角色轮流，否则走通用轮换
        const type = image.closest(".slide")?.dataset.page || "";
        const roles = ((theme?.pages || {})[type]?.stickers || []).filter((key) => assetUrl(set, key));
        if (roles.length) {
          url = assetUrl(set, roles[(roleUsed[type] || 0) % roles.length]);
          roleUsed[type] = (roleUsed[type] || 0) + 1;
        } else {
          url = keys.length ? assetUrl(set, keys[slot % keys.length]) : "";
          slot++;
        }
      } else if (wanted === "mascot") {
        url = assetUrl(set, "mascot") || (keys.length ? assetUrl(set, keys[0]) : "");
      } else {
        url = assetUrl(set, wanted);
      }
      if (!image.hasAttribute("alt")) image.alt = "";
      image.setAttribute("aria-hidden", "true");
      if (url) { image.src = url; image.hidden = false; } else { image.removeAttribute("src"); image.hidden = true; }
    }
    root.classList.toggle("has-stickers", !!document.querySelector(".deck-stage .sticker:not([hidden])"));
    const wallpaper = assetUrl(set, "wallpaper");
    if (wallpaper) { root.style.setProperty("--wallpaper", `url("${wallpaper.replace(/"/g, "%22")}")`); root.dataset.wallpaper = ""; }
    else { root.style.removeProperty("--wallpaper"); delete root.dataset.wallpaper; }
  }
  function applyOnly(theme) {
    const names = new Set([theme?.id, theme?.stickers, theme?.mode].filter(Boolean));
    const hit = (value) => value.split(/[\s,，]+/).filter(Boolean).some((name) => names.has(name));
    for (const node of document.querySelectorAll("[data-only]")) node.classList.toggle("is-off", !hit(node.dataset.only));
    for (const node of document.querySelectorAll("[data-except]")) node.classList.toggle("is-off", hit(node.dataset.except));
  }
  function starSvg(colors, glow) {
    const [a, b, c, d] = colors || ["#ffffff", "#dddddd", "#999999", "#555555"];
    return `<svg viewBox="0 0 100 100" width="88" height="88" aria-hidden="true"><defs>
      <linearGradient id="deckStar" x1="0%" y1="0%" x2="100%" y2="100%"><stop offset="0%" stop-color="${a}"/><stop offset="35%" stop-color="${b}"/><stop offset="70%" stop-color="${c}"/><stop offset="100%" stop-color="${d}"/></linearGradient>
      <radialGradient id="deckGlow" cx="50%" cy="50%" r="50%"><stop offset="0%" stop-color="${glow || "rgba(255,255,255,.8)"}"/><stop offset="100%" stop-color="rgba(255,255,255,0)"/></radialGradient></defs>
      <circle cx="50" cy="50" r="48" fill="url(#deckGlow)"/>
      <path d="M 50,4 Q 50,42 8,50 Q 50,58 50,96 Q 50,58 92,50 Q 50,42 50,4 Z" fill="url(#deckStar)"/>
      <path d="M 50,22 Q 50,45 27,50 Q 50,55 50,78 Q 50,55 73,50 Q 50,45 50,22 Z" fill="#ffffff" opacity="0.9"/>
      <polygon points="50,38 58,50 50,62 42,50" fill="#ffffff"/></svg>`;
  }
  const safe = (value) => String(value || "").replace(/[<>"&]/g, "");
  function showLaunch(theme) {
    const config = theme?.launch;
    if (!launch || !config || reduced.matches) return;
    const gradient = (config.title_gradient || []).map(safe).join(", ");
    const line = (config.line || []).map(safe);
    launch.style.background = safe(config.background) || "#ffffff";
    launch.innerHTML = `<div class="deck-launch-box">${starSvg((config.star || []).map(safe), safe(config.glow))}
      <div class="deck-launch-title" style="background-image: linear-gradient(135deg, ${gradient || "#111, #555"})"></div>
      <div class="deck-launch-line" style="background: linear-gradient(90deg, transparent, ${line[0] || "#999"} 30%, ${line[1] || "#ddd"} 50%, ${line[0] || "#999"} 70%, transparent)"></div>
      <div class="deck-launch-sub" style="color: ${safe(config.subtitle_color) || "#555"}"></div></div>`;
    launch.querySelector(".deck-launch-title").textContent = config.title || "";
    launch.querySelector(".deck-launch-sub").textContent = config.subtitle || "";
    launch.classList.add("is-on");
    clearTimeout(launchTimer);
    launchTimer = setTimeout(hideLaunch, 1100);
  }
  function hideLaunch() {
    clearTimeout(launchTimer);
    launch?.classList.remove("is-on");
  }
  function setTheme(id, {announce = false, remember = true} = {}) {
    const theme = byId.get(id) || byId.get(root.dataset.theme) || THEMES[0];
    if (!theme) return;
    const changed = root.dataset.theme !== theme.id;
    root.dataset.theme = theme.id;
    root.style.colorScheme = theme.mode === "dark" ? "dark" : "light";
    if (select) select.value = theme.id;
    applyStickers(theme);
    applyOnly(theme);
    applyPages(theme);
    for (const button of document.querySelectorAll(".reveal-btn")) renderRevealButton(button);
    if (remember) { try { localStorage.setItem(storeKey, theme.id); } catch (_) { /* 只是偏好 */ } }
    if (announce && changed) showLaunch(theme);
  }
  function stepTheme() {
    if (THEMES.length < 2) return;
    const index = THEMES.findIndex((theme) => theme.id === root.dataset.theme);
    setTheme(THEMES[(index + 1) % THEMES.length].id, {announce: true});
  }

  /* ---------- 字号与全屏 ---------- */
  function resize(delta) {
    scale = Math.round(Math.max(0.85, Math.min(1.4, scale + delta)) * 100) / 100;
    root.style.setProperty("--scale", String(scale));
  }
  function fullscreen() {
    if (!document.fullscreenElement) root.requestFullscreen?.().catch(() => {});
    else document.exitFullscreen?.();
  }

  /* ---------- 启动 ---------- */
  function hashParams() {
    const params = new URLSearchParams(location.hash.replace(/^#/, ""));
    return {theme: params.get("theme"), slide: Number(params.get("slide")) || 0};
  }
  function init() {
    setupPages();
    renderMath(stage || document.body);
    setupReveals();
    setupSingles();
    if (dots) {
      for (const [index, slide] of slides.entries()) {
        const dot = document.createElement("button");
        dot.type = "button"; dot.className = "deck-dot";
        dot.setAttribute("aria-label", slideLabel(slide, index)); dot.title = slideLabel(slide, index);
        dot.addEventListener("click", () => show(index));
        dots.append(dot);
      }
    }
    if (select) {
      for (const theme of THEMES) select.append(new Option(theme.name, theme.id));
      select.hidden = THEMES.length < 2;
      select.addEventListener("change", () => setTheme(select.value, {announce: true}));
    }
    for (const button of document.querySelectorAll("[data-act]")) {
      button.addEventListener("click", () => ({prev: () => show(current - 1), next: () => show(current + 1), bigger: () => resize(0.05),
                                               smaller: () => resize(-0.05), full: fullscreen}[button.dataset.act] || (() => {}))());
    }
    launch?.addEventListener("click", hideLaunch);
    // 封面开始按钮：不在封面时先回封面；在封面时放启动画面（主题没有就跳过），然后进入下一页
    for (const start of document.querySelectorAll(".cover-start")) {
      start.addEventListener("click", () => {
        if (current !== 0) { show(0); return; }
        const theme = byId.get(root.dataset.theme) || THEMES[0];
        showLaunch(theme);
        setTimeout(() => show(1), theme?.launch && !reduced.matches ? 1120 : 0);
      });
    }
    const params = hashParams();
    let saved = null;
    try { saved = localStorage.getItem(storeKey); } catch (_) { saved = null; }
    setTheme(params.theme && byId.has(params.theme) ? params.theme : (saved && byId.has(saved) ? saved : root.dataset.theme), {remember: false});
    show(params.slide ? params.slide - 1 : 0);
    window.addEventListener("hashchange", () => {
      const next = hashParams();
      if (next.theme && byId.has(next.theme)) setTheme(next.theme, {remember: false});
      if (next.slide) show(next.slide - 1);
    });
    document.addEventListener("keydown", (event) => {
      if (launch?.classList.contains("is-on")) { hideLaunch(); event.preventDefault(); return; }
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      const target = event.target;
      const typing = target instanceof HTMLElement && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName));
      if (typing) return;
      const onButton = target instanceof HTMLElement && /^(BUTTON|A|SUMMARY)$/.test(target.tagName);
      const key = event.key;
      if (key === "ArrowRight" || key === "PageDown" || (key === " " && !onButton)) { event.preventDefault(); show(current + 1); }
      else if (key === "ArrowLeft" || key === "PageUp") { event.preventDefault(); show(current - 1); }
      else if (key === "Home") { event.preventDefault(); show(0); }
      else if (key === "End") { event.preventDefault(); show(slides.length - 1); }
      else if (key === "a" || key === "A") toggleAnswer();
      else if (key === "f" || key === "F") fullscreen();
      else if (key === "t" || key === "T") stepTheme();
      else if (key === "+" || key === "=") resize(0.05);
      else if (key === "-" || key === "_") resize(-0.05);
    });
  }
  window.Deck = {show: (index) => show(index), next: () => show(current + 1), prev: () => show(current - 1), setTheme, themes: THEMES};
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
