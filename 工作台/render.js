"use strict";
/* 渲染：题库 LaTeX 文本 → 安全 HTML；Markdown（含公式）→ 安全 HTML。只生成白名单标签，数据中的其余 HTML 一律转义。 */
(function (global) {
  const ESCAPES = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};
  const escapeHtml = (value) => String(value).replace(/[&<>"']/g, (c) => ESCAPES[c]);
  const CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳";
  const ENTITIES = new Set(["lt", "gt", "amp", "quot", "apos", "nbsp", "le", "ge", "times", "divide", "deg", "plusmn", "minus", "middot", "hellip", "ldquo", "rdquo", "lsquo", "rsquo", "mdash", "ndash", "ne", "infin", "alpha", "beta", "pi", "theta"]);
  const TAGS = new Set(["table", "thead", "tbody", "tr", "td", "th", "br", "p", "div", "span", "b", "strong", "i", "em", "u", "sub", "sup", "img"]);
  const SPACES = {quad: " ", qquad: "  ", enspace: " ", enskip: " ", ",": " ", ";": " ", ":": " ", " ": " ", "!": ""};
  const DROP = new Set(["noindent", "indent", "medskip", "smallskip", "bigskip", "centering", "raggedright", "raggedleft", "hfill", "vfill", "scriptsize", "tiny", "footnotesize", "small", "normalsize", "large", "Large", "LARGE", "huge", "Huge", "bf", "it", "rm", "sf", "tt", "bfseries", "itshape", "relax", "protect", "leavevmode", "nopagebreak", "newpage", "clearpage", "allowbreak", "selectfont", "displaystyle", "vspace", "vskip", "hline"]);
  const WRAP = {textbf: "strong", textit: "em", emph: "em", textsubscript: "sub", textsuperscript: "sup"};
  const PLAIN = new Set(["text", "textrm", "textnormal", "mbox", "textsf", "texttt", "textup", "textmd", "heiti", "kaishu", "songti", "fangsong"]);
  const MATH_ENVS = new Set(["align", "align*", "aligned", "equation", "equation*", "gather", "gather*", "gathered", "multline", "multline*", "eqnarray", "eqnarray*", "cases", "array", "split", "matrix", "pmatrix", "bmatrix", "vmatrix"]);
  const KATEX = {throwOnError: false, strict: "ignore", output: "html", trust: false};
  const known = new Map();

  function math(tex, display) {
    if (!global.katex) return `<code class="tex">${escapeHtml(tex)}</code>`;
    try {
      return global.katex.renderToString(tex, {...KATEX, displayMode: display});
    } catch (_) {
      return `<code class="tex">${escapeHtml(tex)}</code>`;
    }
  }

  function knownSymbol(name) {
    if (!known.has(name)) {
      let html = null;
      if (global.katex) {
        try { html = global.katex.renderToString("\\" + name, {...KATEX, throwOnError: true}); } catch (_) { html = null; }
      }
      known.set(name, html);
    }
    return known.get(name);
  }

  /* 资源路径：只接受不含协议、不越级的相对路径，相对题库章目录或 Markdown 所在目录解析。 */
  function assetUrl(base, path) {
    if (!path || /^[a-z][a-z0-9+.-]*:/i.test(path) || path.startsWith("/") || path.includes("\\")) return null;
    const parts = [];
    for (const part of (base ? base + "/" + path : path).split("/")) {
      if (!part || part === ".") continue;
      if (part === "..") { if (!parts.length) return null; parts.pop(); continue; }
      parts.push(part);
    }
    return "../" + parts.map(encodeURIComponent).join("/");
  }

  function readGroup(s, i) {
    let depth = 0;
    for (let j = i; j < s.length; j++) {
      const c = s[j];
      if (c === "\\") { j++; continue; }
      if (c === "{") depth++;
      else if (c === "}" && --depth === 0) return [s.slice(i + 1, j), j + 1];
    }
    return [s.slice(i + 1), s.length];
  }

  function readOptional(s, i) {
    if (s[i] !== "[") return [null, i];
    const j = s.indexOf("]", i);
    return j < 0 ? [null, i] : [s.slice(i + 1, j), j + 1];
  }

  function closing(s, i, token) {
    for (let j = i; j < s.length; j++) {
      if (s[j] === "\\" && !s.startsWith(token, j)) { j++; continue; }
      if (s.startsWith(token, j)) return j;
    }
    return -1;
  }

  function length(value) {
    const m = /^\s*(\d+(?:\.\d+)?)\s*(cm|mm|em|ex|pt)\s*$/.exec(value || "");
    return m ? `${m[1]}${m[2]}` : null;
  }

  function sanitizeTag(raw, resolve) {
    const m = /^<(\/?)([a-zA-Z][a-zA-Z0-9]*)([^<>]*?)(\/?)>$/.exec(raw);
    if (!m || !TAGS.has(m[2].toLowerCase())) return null;
    const tag = m[2].toLowerCase();
    if (m[1]) return tag === "br" || tag === "img" ? "" : `</${tag}>`;
    const attrs = {};
    for (const a of m[3].matchAll(/([a-zA-Z-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))/g)) attrs[a[1].toLowerCase()] = a[2] ?? a[3] ?? a[4];
    if (tag === "img") {
      const url = /^data:image\/(png|jpe?g|gif|webp);base64,[a-z0-9+/=]+$/i.test(attrs.src || "") ? attrs.src : resolve(attrs.src);
      return url ? `<img class="q-inline-figure" src="${escapeHtml(url)}" alt="">` : `<span class="missing-figure">［图片未转换］</span>`;
    }
    const span = ["colspan", "rowspan"].filter((k) => /^\d{1,2}$/.test(attrs[k] || "")).map((k) => ` ${k}="${attrs[k]}"`).join("");
    return `<${tag}${(tag === "td" || tag === "th") ? span : ""}>`;
  }

  function tabular(body, base) {
    const rows = body.replace(/\\hline/g, "").split(/\\\\/).map((row) => row.trim()).filter(Boolean);
    return "<table class=\"q-table\">" + rows.map((row) => "<tr>" + row.split(/(?<!\\)&/).map((cell) => `<td>${inline(cell.trim(), base)}</td>`).join("") + "</tr>").join("") + "</table>";
  }

  /* 文本模式 LaTeX → HTML；\par 与空行分段，其余命令按白名单转换，未知命令交给 KaTeX 识别符号。 */
  function inline(s, base) {
    let out = "";
    let i = 0;
    while (i < s.length) {
      const c = s[i];
      if (c === "$") {
        const display = s[i + 1] === "$";
        const start = i + (display ? 2 : 1);
        const end = closing(s, start, display ? "$$" : "$");
        if (end > start) {
          i = end + (display ? 2 : 1);
          // 行内公式后面紧跟的标点不能单独落到下一行行首（“，G=…”），与公式包成不断行的一段。
          const punct = !display && /^[，。、；：？！）」』】,.;:?!)]/.test(s[i] || "") ? s[i++] : "";
          out += punct ? `<span class="nobr">${math(s.slice(start, end), false)}${escapeHtml(punct)}</span>` : math(s.slice(start, end), display);
          continue;
        }
        out += "$"; i++; continue;
      }
      if (c === "\\") {
        const next = s[i + 1];
        if (next === "(" || next === "[") {
          const end = closing(s, i + 2, next === "(" ? "\\)" : "\\]");
          if (end > 0) { out += math(s.slice(i + 2, end), next === "["); i = end + 2; continue; }
        }
        if (next === "\\") { out += "<br>"; i += 2; continue; }
        if (next !== undefined && "_{}#%&$^~".includes(next)) {
          out += escapeHtml(next); i += 2;
          if (s.startsWith("{}", i)) i += 2;
          continue;
        }
        if (next !== undefined && next in SPACES) { out += SPACES[next]; i += 2; continue; }
        const m = /^[A-Za-z]+\*?/.exec(s.slice(i + 1));
        if (!m) { out += "\\"; i++; continue; }
        const name = m[0];
        i += 1 + name.length;
        if (s.startsWith("{}", i)) i += 2;
        if (name === "par") { out += "\u0000"; continue; }
        if (name === "newline" || name === "linebreak") { out += "<br>"; continue; }
        if (name in SPACES) { out += SPACES[name]; continue; }
        if (name === "textbackslash") { out += "\\"; continue; }
        if (DROP.has(name)) {
          if (name === "vspace" || name === "vskip") { const [, j] = s[i] === "{" ? readGroup(s, i) : [null, i]; i = j; }
          continue;
        }
        if (name === "hspace" || name === "hspace*") {
          const [value, j] = s[i] === "{" ? readGroup(s, i) : ["", i];
          const width = length(value);
          out += width ? `<span class="hspace" style="width:${width}"></span>` : " ";
          i = j; continue;
        }
        if (name === "ensuremath" && s[i] === "{") { const [body, j] = readGroup(s, i); out += math(body, false); i = j; continue; }
        if (name === "underline" && s[i] === "{") {
          const [body, j] = readGroup(s, i);
          const blank = /^\s*\\hspace\*?\{([^}]*)\}\s*$/.exec(body);
          out += blank ? `<span class="blank" style="width:${length(blank[1]) || "3em"}"></span>` : `<u>${inline(body, base)}</u>`;
          i = j; continue;
        }
        if (name === "textcircled" && s[i] === "{") {
          const [body, j] = readGroup(s, i);
          const digit = body.replace(/\\[A-Za-z]+/g, "").replace(/[{}\s]/g, "");
          out += /^\d+$/.test(digit) && +digit >= 1 && +digit <= 20 ? CIRCLED[+digit - 1] : `<span class="circled">${inline(body, base)}</span>`;
          i = j; continue;
        }
        if (name in WRAP && s[i] === "{") { const [body, j] = readGroup(s, i); out += `<${WRAP[name]}>${inline(body, base)}</${WRAP[name]}>`; i = j; continue; }
        if (PLAIN.has(name) && s[i] === "{") { const [body, j] = readGroup(s, i); out += inline(body, base); i = j; continue; }
        if (name === "includegraphics") {
          const [, afterOpt] = readOptional(s, i);
          const [path, j] = s[afterOpt] === "{" ? readGroup(s, afterOpt) : ["", afterOpt];
          const url = assetUrl(base, path.trim());
          out += url ? `<img class="q-inline-figure" src="${escapeHtml(url)}" alt="题图" loading="lazy">` : `<span class="missing-figure">［图片缺失］</span>`;
          i = j; continue;
        }
        if (name === "begin" && s[i] === "{") {
          const [env, j] = readGroup(s, i);
          const endToken = `\\end{${env}}`;
          const end = s.indexOf(endToken, j);
          if (end < 0) { i = j; continue; }
          if (env === "tabular") {
            const [, bodyStart] = s[j] === "{" ? readGroup(s, j) : [null, j];
            out += tabular(s.slice(bodyStart, end), base);
          } else if (MATH_ENVS.has(env)) {
            out += math(s.slice(i - 6, end + endToken.length), true);
          } else {
            out += inline(s.slice(j, end), base);
          }
          i = end + endToken.length; continue;
        }
        if (name === "end" && s[i] === "{") { const [, j] = readGroup(s, i); i = j; continue; }
        const symbol = knownSymbol(name);
        if (symbol) { out += symbol; continue; }
        if (s[i] === "{") { const [body, j] = readGroup(s, i); out += inline(body, base); i = j; }
        continue;
      }
      if (c === "<") {
        const close = s.indexOf(">", i);
        const tag = close > 0 && close - i < 2000 ? sanitizeTag(s.slice(i, close + 1), (path) => assetUrl(base, path)) : null;
        if (tag !== null) { out += tag; i = close + 1; continue; }
        out += "&lt;"; i++; continue;
      }
      if (c === "&") {
        const m = /^&(#\d{1,6}|#x[0-9a-f]{1,6}|[a-z]{2,8});/i.exec(s.slice(i, i + 12));
        if (m && (m[1][0] === "#" || ENTITIES.has(m[1]))) { out += m[0]; i += m[0].length; continue; }
        out += "&amp;"; i++; continue;
      }
      if (c === "~") { out += " "; i++; continue; }
      if (c === "{" || c === "}") { i++; continue; }
      if (c === "\n") { out += s[i + 1] === "\n" ? "\u0000" : " "; i += s[i + 1] === "\n" ? 2 : 1; continue; }
      if (c === "_" && s.startsWith("___", i)) {
        let j = i; while (s[j] === "_") j++;
        out += `<span class="blank" style="width:${Math.min(8, (j - i) * 0.6).toFixed(1)}em"></span>`;
        i = j; continue;
      }
      out += escapeHtml(c); i++;
    }
    return out;
  }

  /* 选项写在 align* 里（“\text{A. }…\qquad\text{B. }…”）时整行不能换行，窄处会被截掉；拆成 [题干, [[A, latex], …]]，
     由调用方按题库的选项网格排。找不到连续的 A、B、C… 标签就原样返回。 */
  function splitOptions(src) {
    const text = String(src || "");
    const block = /\\begin\{(align\*?|aligned|gather\*?)\}([\s\S]*?)\\end\{\1\}/g;
    for (let match; (match = block.exec(text));) {
      const parts = match[2].split(/\\text\{\s*([A-H])\s*[.．、]\s*\}/);
      if (parts.length < 5 || parts[0].replace(/\\\\|&|\\q?quad|\s/g, "")) continue;
      const options = [];
      for (let k = 1; k < parts.length; k += 2) options.push([parts[k], parts[k + 1]]);
      if (!options.every(([label], index) => label === "ABCDEFGH"[index])) continue;
      const clean = (latex) => latex.replace(/\\\\/g, " ").replace(/(?<!\\)&/g, " ").replace(/\\q?quad/g, " ").replace(/\s+/g, " ").trim();
      return [(text.slice(0, match.index) + text.slice(block.lastIndex)).trim(), options.map(([label, latex]) => [label, `$${clean(latex)}$`])];
    }
    return [text, []];
  }

  function latexToHtml(src, base) {
    if (!src) return "";
    return inline(String(src), base).split("\u0000").map((part) => part.trim()).filter(Boolean).map((part) => {
      const heading = /^(#{1,6})\s*(.*)$/.exec(part);
      return heading ? `<p class="q-heading">${heading[2]}</p>` : `<p>${part}</p>`;
    }).join("");
  }

  /* ---------------- Markdown ---------------- */
  let markdownParser = null;
  let markdownBase = "";

  function safeHref(href, url) {
    if (!href) return null;
    if (/^(https?:|mailto:)/i.test(href)) return href;
    if (/^[a-z][a-z0-9+.-]*:/i.test(href)) return null;
    try { return new URL(href, url).href; } catch (_) { return null; }
  }

  function parser() {
    if (markdownParser || !global.marked) return markdownParser;
    markdownParser = new global.marked.Marked({
      gfm: true,
      breaks: false,
      renderer: {
        html({text}) {
          const resolve = (path) => { const url = safeHref(path, markdownBase); return url && !/^mailto:/i.test(url) ? url : null; };
          return text.split(/(<[^<>]*>)/).map((part, index) => (index % 2 ? sanitizeTag(part, resolve) ?? escapeHtml(part) : escapeHtml(part))).join("");
        },
        link({href, title, tokens}) {
          const target = safeHref(href, markdownBase);
          const text = this.parser.parseInline(tokens);
          return target ? `<a href="${escapeHtml(target)}" target="_blank" rel="noopener"${title ? ` title="${escapeHtml(title)}"` : ""}>${text}</a>` : text;
        },
        image({href, title, text}) {
          const target = safeHref(href, markdownBase);
          return target && !/^mailto:/i.test(target) ? `<img src="${escapeHtml(target)}" alt="${escapeHtml(text || "")}" loading="lazy"${title ? ` title="${escapeHtml(title)}"` : ""}>` : escapeHtml(text || "");
        },
      },
    });
    return markdownParser;
  }

  function markdownToHtml(src, url) {
    const md = parser();
    if (!md) return `<pre>${escapeHtml(src)}</pre>`;
    const formulas = [];
    const protect = (text) => text.replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]|\\\(([\s\S]+?)\\\)|(?<![\\$\w])\$(?!\s)((?:\\.|[^$\\\n])+?)(?<!\s)\$(?![\w$])/g,
      (whole, block, bracket, paren, dollar) => {
        formulas.push([block ?? bracket ?? paren ?? dollar, block !== undefined || bracket !== undefined]);
        return `MATHSLOT${formulas.length - 1}X`;
      });
    const guarded = String(src).split(/(```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]*`)/g).map((part, index) => (index % 2 ? part : protect(part))).join("");
    markdownBase = url;
    const html = md.parse(guarded);
    return html.replace(/MATHSLOT(\d+)X/g, (_, n) => math(formulas[+n][0], formulas[+n][1]));
  }

  global.WorkspaceRender = {escapeHtml, latexToHtml, markdownToHtml, assetUrl, math, splitOptions};
})(window);
