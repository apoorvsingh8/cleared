"use strict";
/* Fare-class expert guide — a long-form slide-out that layers ON TOP of the
   fare-class chart drawer (openFareClassInfo). The chart stays mounted
   underneath; this drawer sits above it with its own scrim, back affordance,
   and Escape/focus handling so closing it returns to the chart, not the page.

   Content is authored CommonMark in /static/guide.md, rendered by a small
   subset parser below (headings, paragraphs, GFM tables, fenced code,
   blockquote callouts, lists, inline bold + code). Fare codes carry the same
   color language as the chart: the six tracked buckets tint to their hue. */

/* --------------------------------------------------------------- markdown */

function guideSlug(text) {
  return text.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
}

/* Inline: **bold** and `code`. Fare codes we track get their hue. */
function mdInline(text) {
  const nodes = [];
  const re = /(`[^`]+`)|(\*\*[^*]+\*\*)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) nodes.push(document.createTextNode(text.slice(last, m.index)));
    if (m[1]) {
      const code = m[1].slice(1, -1);
      const tracked = typeof FARE_ORDER !== "undefined" && FARE_ORDER.includes(code);
      nodes.push(el("code", { class: `gcode${tracked ? ` gcode--${lower(code)}` : ""}` }, code));
    } else {
      nodes.push(el("strong", {}, m[2].slice(2, -2)));
    }
    last = re.lastIndex;
  }
  if (last < text.length) nodes.push(document.createTextNode(text.slice(last)));
  return nodes;
}

const CALLOUT_LABELS = new Set(["Takeaway", "Note", "Warning", "Changed"]);

function splitCells(row) {
  return row.replace(/^\s*\|/, "").replace(/\|\s*$/, "").split("|").map((c) => c.trim());
}

/* Parse the guide's CommonMark subset into a { title, headings, body } model.
   headings feeds the sticky table of contents. */
function renderGuide(md) {
  const lines = md.replace(/<!--[\s\S]*?-->/g, "").split("\n");
  const body = el("div", { class: "guide-prose" });
  const headings = [];
  let title = "Fare classes";
  let i = 0;

  const isTableSep = (s) => /^\s*\|?[\s:|-]*-[\s:|-]*\|?\s*$/.test(s) && s.includes("-");

  while (i < lines.length) {
    let line = lines[i];

    if (!line.trim()) { i++; continue; }

    // fenced code — verbatim, never reflowed
    if (line.trim().startsWith("```")) {
      const buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith("```")) { buf.push(lines[i]); i++; }
      i++; // closing fence
      body.append(el("div", { class: "gcode-scroll" },
        el("pre", { class: "gcode-block" }, el("code", {}, buf.join("\n")))));
      continue;
    }

    // heading
    const h = line.match(/^(#{1,3})\s+(.*)$/);
    if (h) {
      const level = h[1].length;
      const text = h[2].trim();
      if (level === 1) { title = text; i++; continue; } // H1 becomes the drawer title
      const id = guideSlug(text);
      headings.push({ level, text, id });
      body.append(el(`h${level}`, { class: `guide-h${level}`, id }, ...mdInline(text)));
      i++;
      continue;
    }

    // GFM table
    if (line.includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      const header = splitCells(line);
      i += 2; // header + separator
      const rows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) {
        rows.push(splitCells(lines[i])); i++;
      }
      const table = el("table", { class: "guide-table" },
        el("thead", {}, el("tr", {}, header.map((c) => el("th", {}, ...mdInline(c))))),
        el("tbody", {}, rows.map((r) => el("tr", {},
          r.map((c) => el("td", {}, ...mdInline(c)))))));
      body.append(el("div", { class: "table-scroll" }, table));
      continue;
    }

    // blockquote → callout
    if (line.trim().startsWith(">")) {
      const buf = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        buf.push(lines[i].replace(/^\s*>\s?/, "")); i++;
      }
      let content = buf.join(" ").trim();
      let variant = "note";
      const lbl = content.match(/^\*\*([A-Za-z]+)\*\*\s*/);
      let label = null;
      if (lbl && CALLOUT_LABELS.has(lbl[1])) {
        variant = lower(lbl[1]);
        label = lbl[1];
        content = content.slice(lbl[0].length);
      }
      body.append(el("div", { class: `gcallout gcallout--${variant}` },
        label ? el("span", { class: "gcallout-label" }, label) : null,
        el("span", { class: "gcallout-text" }, ...mdInline(content))));
      continue;
    }

    // ordered list
    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*\d+\.\s+/, "")); i++;
      }
      body.append(el("ol", { class: "guide-list" },
        items.map((t) => el("li", {}, ...mdInline(t)))));
      continue;
    }

    // unordered list
    if (/^\s*[-*]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) {
        items.push(lines[i].replace(/^\s*[-*]\s+/, "")); i++;
      }
      body.append(el("ul", { class: "guide-list" },
        items.map((t) => el("li", {}, ...mdInline(t)))));
      continue;
    }

    // paragraph — accumulate until a blank line or a new block
    const para = [line];
    i++;
    while (i < lines.length && lines[i].trim()
      && !/^(#{1,3}\s|>|\s*[-*]\s|\s*\d+\.\s|```)/.test(lines[i])
      && !(lines[i].includes("|") && i + 1 < lines.length && isTableSep(lines[i + 1]))) {
      para.push(lines[i]); i++;
    }
    body.append(el("p", { class: "guide-p" }, ...mdInline(para.join(" "))));
  }

  return { title, headings, body };
}

/* ------------------------------------------------------- stacked slide-out */

function closeFareGuide() {
  const scrim = document.querySelector(".scrim--guide");
  const drawer = document.querySelector(".drawer--guide");
  const opener = state.guideReturnFocus;
  state.guideReturnFocus = null;
  scrim?.remove();
  if (!drawer) return;
  drawer.classList.remove("drawer--open");
  const remove = () => {
    drawer.remove();
    if (opener?.isConnected) opener.focus();
  };
  if (motionAllowed()) setTimeout(remove, 180);
  else remove();
}

function guideKeydown(event) {
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();          // close only this layer, not the chart beneath
    closeFareGuide();
    return;
  }
  // reuse the shared focus trap, scoped to this drawer
  trapDrawerFocus(event);
}

async function openFareGuide() {
  state.guideReturnFocus = document.activeElement;

  const scrim = el("div", { class: "scrim scrim--open scrim--guide", onclick: () => closeFareGuide() });
  const drawer = el("aside", {
    class: "drawer drawer--guide",
    role: "dialog",
    "aria-modal": "true",
    "aria-label": "Fare class expert guide",
    tabindex: "-1",
    onkeydown: guideKeydown,
  });
  const bodyWrap = el("div", { class: "drawer-body" });
  drawer.append(bodyWrap);
  document.body.append(scrim, drawer);
  drawer.getBoundingClientRect();
  drawer.classList.add("drawer--open");

  bodyWrap.append(el("div", { class: "guide-loading t-caption text-dim" }, "Loading the guide…"));

  let md = null;
  try { md = await fetch("/static/guide.md").then((r) => (r.ok ? r.text() : null)); }
  catch (_) { md = null; }
  clear(bodyWrap);

  if (!md) {
    bodyWrap.append(
      el("div", { class: "drawer-head" },
        el("div", {},
          el("div", { class: "drawer-title" }, "Fare class guide"),
          el("div", { class: "drawer-sub" }, "Expert mode")),
        el("button", { class: "icon-btn", type: "button", "aria-label": "Close guide", onclick: () => closeFareGuide() }, "✕")),
      notice("The guide couldn't be loaded. Try again."));
    return;
  }

  const { title, headings, body } = renderGuide(md);

  // header: back to the chart, title, close
  bodyWrap.append(el("div", { class: "drawer-head drawer-head--guide" },
    el("div", { class: "guide-head-left" },
      el("button", { class: "guide-back", type: "button", onclick: () => closeFareGuide() },
        "← Chart"),
      el("div", {},
        el("div", { class: "drawer-title" }, title),
        el("div", { class: "drawer-sub" }, "Expert mode · what to do about each code"))),
    el("button", { class: "icon-btn", type: "button", "aria-label": "Close guide", onclick: () => closeFareGuide() }, "✕")));

  // two-column: sticky TOC rail + prose (rail collapses on narrow widths via CSS)
  const toc = el("nav", { class: "guide-toc", "aria-label": "Contents" },
    el("div", { class: "guide-toc-cap" }, "Contents"),
    headings.filter((x) => x.level === 2).map((x) =>
      el("a", {
        class: "guide-toc-link",
        href: `#${x.id}`,
        onclick: (e) => {
          e.preventDefault();
          drawer.querySelector(`#${CSS.escape(x.id)}`)?.scrollIntoView({ behavior: motionAllowed() ? "smooth" : "auto", block: "start" });
        },
      }, x.text)));

  bodyWrap.append(el("div", { class: "guide-layout" }, toc, body));

  requestAnimationFrame(() => {
    (drawer.querySelector(".guide-back") || drawer).focus();
  });
}
