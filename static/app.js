"use strict";
/* Cleared — redesign v2 shell.
   Nav: Today · Search · Watching · Trips · Wallet · Settings (+ Expert,
   reached only from Search). Every tile, row, and card opens something:
   a page, a right slide-out (~420px), a popover, or an inline expand. */

const EMDASH = "—";
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
  "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const CABINS = {
  economy: "Economy",
  premium_plus: "Premium Plus",
  business: "Business / Polaris",
  first: "First",
};
/* Fare value order — PZ>IN>PN>RN>XN>ZN — every list renders in this order. */
const FARE_ORDER = ["PZ", "IN", "PN", "RN", "XN", "ZN"];
const FARE_MEANINGS = {
  PZ: "Business (Polaris) upgrade bucket — the important one",
  IN: "Saver business award",
  PN: "Global Services / premier upgrade bucket",
  RN: "Premium Plus upgrade bucket",
  XN: "Saver economy award",
  ZN: "Everyday economy award — dimmest, least useful",
};

const state = {
  view: "today",
  health: null,
  display: { fresh_hours: 24, density: "comfortable" },
  fareClasses: {},
  classOrder: [],
  revenueClasses: {},
  carriers: {},
  multicity: {},
  serpStatus: null,
  renderToken: 0,
  drawerReturnFocus: null,
};

/* ------------------------------------------------------------- transport */

async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      message = body.detail || body.message || message;
    } catch (_) { /* status line is already a complete error */ }
    const error = new Error(message);
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return null;
  const type = response.headers.get("content-type") || "";
  return type.includes("json") ? response.json() : response.text();
}

async function apiOptional(path) {
  try {
    return await api(path);
  } catch (error) {
    if ([404, 405, 501].includes(error.status)) return null;
    throw error;
  }
}

function request(path, body, method = "POST") {
  return api(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
}

async function requestFirst(paths, body, method = "POST") {
  let last = null;
  for (const path of paths) {
    try {
      return await request(path, body, method);
    } catch (error) {
      last = error;
      if (![404, 405, 501].includes(error.status)) throw error;
    }
  }
  throw last || new Error("This action is not available yet.");
}

/* -------------------------------------------------------------- DOM kit */

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "style" && typeof value === "string") node.style.cssText = value;
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else if (value === true) node.setAttribute(key, "");
    else node.setAttribute(key, value);
  }
  append(node, children);
  return node;
}

function append(node, children) {
  for (const child of children.flat(4)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.firstChild.remove();
  return node;
}

const lower = (value) => String(value || "").toLowerCase();
const motionAllowed = () => !matchMedia("(prefers-reduced-motion: reduce)").matches;

function announce(message) {
  const live = document.getElementById("live");
  live.textContent = "";
  requestAnimationFrame(() => { live.textContent = message; });
}

/* ------------------------------------------------------------ formatting */

function number(value, digits = 0) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return EMDASH;
  return Number(value).toLocaleString("en-US", { maximumFractionDigits: digits });
}

function money(value, currency = "USD", digits = 0) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return EMDASH;
  return new Intl.NumberFormat("en-US", {
    style: "currency", currency, maximumFractionDigits: digits,
  }).format(Number(value));
}

function compactMiles(value) {
  if (value === null || value === undefined) return EMDASH;
  const n = Number(value);
  if (n >= 1000) return `${number(n / 1000, n % 1000 ? 1 : 0)}k`;
  return number(n);
}

function parseDay(iso) {
  if (!iso) return null;
  const [year, month, day] = String(iso).slice(0, 10).split("-").map(Number);
  if (!year || !month || !day) return null;
  return new Date(year, month - 1, day);
}

function fmtDate(iso) {
  const day = parseDay(iso);
  return day ? `${day.getDate()} ${MONTHS[day.getMonth()]}` : EMDASH;
}

function fmtDateFull(iso) {
  const day = parseDay(iso);
  return day ? `${WEEKDAYS[day.getDay()]} ${day.getDate()} ${MONTHS[day.getMonth()]}` : EMDASH;
}

function fmtStamp(iso) {
  if (!iso) return EMDASH;
  const stamp = new Date(iso);
  if (Number.isNaN(stamp.getTime())) return String(iso);
  return `${stamp.getDate()} ${MONTHS[stamp.getMonth()]} ${String(stamp.getHours()).padStart(2, "0")}:${String(stamp.getMinutes()).padStart(2, "0")}`;
}

function hoursSince(iso) {
  if (!iso) return null;
  const stamp = new Date(iso).getTime();
  return Number.isNaN(stamp) ? null : (Date.now() - stamp) / 3600000;
}

function ago(iso) {
  const hours = hoursSince(iso);
  if (hours === null) return EMDASH;
  if (hours < 1) return `${Math.max(0, Math.round(hours * 60))}m`;
  if (hours < 48) return `${Math.round(hours)}h`;
  return `${Math.round(hours / 24)}d`;
}

function daysUntil(iso) {
  const day = parseDay(iso);
  if (!day) return null;
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  return Math.round((day - today) / 86400000);
}

function isoPlusDays(count) {
  const day = new Date();
  day.setDate(day.getDate() + count);
  return day.toISOString().slice(0, 10);
}

function plural(value, one, many = `${one}s`) {
  return `${number(value)} ${Number(value) === 1 ? one : many}`;
}

function durationText(minutes) {
  if (minutes === null || minutes === undefined) return EMDASH;
  const m = Math.round(Number(minutes));
  return `${Math.floor(m / 60)}h ${String(m % 60).padStart(2, "0")}m`;
}

function valueOf(row, ...keys) {
  for (const key of keys) {
    if (row && row[key] !== undefined && row[key] !== null) return row[key];
  }
  return null;
}

/* A booked segment's award_fallback carries its numbers on awards[0]
   (canonically ordered by the API); earlier shapes had them top-level. */
function fallbackAward(f) {
  return (f && Array.isArray(f.awards) && f.awards[0]) || f || null;
}

/* ------------------------------------------------------------ primitives */

function mark(size = 26) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 26 26");
  svg.setAttribute("width", size);
  svg.setAttribute("height", size);
  svg.setAttribute("class", "mark");
  svg.setAttribute("aria-hidden", "true");
  const frame = document.createElementNS(ns, "rect");
  frame.setAttribute("x", 1.5); frame.setAttribute("y", 1.5);
  frame.setAttribute("width", 23); frame.setAttribute("height", 23);
  frame.setAttribute("rx", 7);
  frame.setAttribute("fill", "none");
  frame.setAttribute("stroke", "currentColor");
  frame.setAttribute("stroke-width", 2);
  const chevron = document.createElementNS(ns, "path");
  chevron.setAttribute("d", "M7.5 17 L13 9.5 L18.5 17");
  chevron.setAttribute("fill", "none");
  chevron.setAttribute("stroke", "currentColor");
  chevron.setAttribute("stroke-width", 2.6);
  chevron.setAttribute("stroke-linecap", "round");
  chevron.setAttribute("stroke-linejoin", "round");
  svg.append(frame, chevron);
  return svg;
}

function eyebrow(label, ...trailing) {
  return el("div", { class: "eyebrow" },
    el("span", {}, label),
    trailing.length ? el("span", { class: "eyebrow-spacer" }, trailing) : null);
}

function link(label, onclick, cls = "link") {
  return el("button", { class: cls, type: "button", onclick }, label);
}

function button(label, { variant = "secondary", onclick, disabled = false, title = null, small = false } = {}) {
  return el("button", {
    class: `btn btn--${variant}${small ? " btn--sm" : ""}`,
    type: "button", onclick, disabled, title,
  }, label);
}

function field(label, control, grow = false) {
  return el("label", { class: `field${grow ? " field--grow" : ""}` },
    el("span", { class: "label" }, label), control);
}

function section(label, ...children) {
  return el("section", { class: "section" }, label ? eyebrow(label) : null, children);
}

function notice(text, tone = "") {
  return el("div", { class: `notice${tone ? ` notice--${tone}` : ""}` }, text);
}

function kvRow(key, value) {
  return el("div", { class: "kv-row" },
    el("span", { class: "k" }, key),
    el("span", { class: "v" }, value));
}

function emptyState(line, action = null, { inline = false } = {}) {
  const content = el("div", { class: "empty" },
    el("div", { class: "empty-line" }, line), action);
  return inline ? content : el("div", { class: "empty-wrap" }, content);
}

function inlineError(host, error) {
  let box = host.querySelector(".inline-error");
  if (!box) {
    box = el("div", { class: "notice notice--neg inline-error" });
    host.append(box);
  }
  box.textContent = error instanceof Error ? error.message : String(error);
  announce(box.textContent);
  return box;
}

function inlineConfirm(host, sentence, action, confirmLabel = "Confirm") {
  host.querySelector(".inline-confirm")?.remove();
  const prompt = el("div", { class: "inline-confirm" },
    el("span", {}, sentence),
    el("div", { class: "row" },
      button(confirmLabel, { variant: "danger", small: true, onclick: async () => {
        try { await action(); prompt.remove(); } catch (error) { inlineError(host, error); }
      } }),
      button("Cancel", { variant: "quiet", small: true, onclick: () => prompt.remove() })));
  host.append(prompt);
  prompt.querySelector("button")?.focus();
  return prompt;
}

function toast(message, undoFn = null) {
  document.querySelector(".toast")?.remove();
  const node = el("div", { class: "toast" },
    el("span", {}, message),
    undoFn ? button("Undo", { variant: "quiet", small: true, onclick: async () => {
      try { await undoFn(); node.remove(); } catch (error) { announce(error.message); }
    } }) : null);
  document.body.append(node);
  setTimeout(() => node.remove(), 8000);
  announce(message);
}

function chip(cls, ...content) {
  return el("span", { class: `chip chip-${cls}` }, content);
}

function fareChip(code, ...content) {
  /* Any fare chip opens the fare-class glossary slide-out. */
  return el("button", {
    class: `chip chip-${lower(code)} chip--btn`,
    type: "button",
    title: FARE_MEANINGS[code] || code,
    onclick: (event) => { event.stopPropagation(); openFareClassInfo(code); },
  }, content.length ? content : [code]);
}

/* hat-capped dashboard tile; onclick makes it a lift-on-hover link */
function tile({ cap = null, span = 6, label, chevron = true, onclick = null, body = [], caption = null }) {
  const tag = onclick ? "button" : "div";
  return el(tag, {
    class: `tile${cap ? ` tile--cap cap-${cap}` : ""}${onclick ? " tile--link" : ""} span-${span}`,
    type: onclick ? "button" : null,
    onclick,
  },
  el("div", { class: "tile-label" },
    el("span", { class: "lead" }, label),
    onclick && chevron ? el("span", { class: "chev", "aria-hidden": "true" }, "→") : null),
  body,
  caption ? el("div", { class: "tile-cap" }, caption) : null);
}

function sparklineSvg(values, { tone = "info", width = 80, height = 22 } = {}) {
  const nums = values.map(Number).filter(Number.isFinite);
  if (nums.length < 2) return null;
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const span = max - min || 1;
  const points = nums.map((v, i) => {
    const x = Math.round(i * (width - 4) / (nums.length - 1)) + 2;
    const y = height - 3 - Math.round((v - min) * (height - 6) / span);
    return `${x},${y}`;
  }).join(" ");
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("class", "spark");
  svg.setAttribute("width", width);
  svg.setAttribute("height", height);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `${nums.length}-point trend`);
  const line = document.createElementNS(ns, "polyline");
  line.setAttribute("points", points);
  line.setAttribute("stroke", `var(--${tone})`);
  svg.append(line);
  return svg;
}

/* ------------------------------------------------- slide-out + popover */

function closeDrawer(restoreFocus = true) {
  const drawer = document.querySelector(".drawer");
  const scrim = document.querySelector(".scrim");
  const returnFocus = state.drawerReturnFocus;
  state.drawerReturnFocus = null;
  scrim?.remove();
  if (!drawer) return;
  drawer.classList.remove("drawer--open");
  const remove = () => {
    drawer.remove();
    if (restoreFocus && returnFocus?.isConnected) returnFocus.focus();
  };
  if (motionAllowed()) setTimeout(remove, 180);
  else remove();
}

/* The right slide-out (~420px, --elev-3): the default surface for
   "more about this one thing". */
function openSlideOut(title, builder, { sub = null, wide = false } = {}) {
  const active = document.activeElement;
  if (!state.drawerReturnFocus && active && !active.closest?.(".drawer")) {
    state.drawerReturnFocus = active;
  }
  document.querySelector(".drawer")?.remove();
  document.querySelector(".scrim")?.remove();
  const scrim = el("div", { class: "scrim scrim--open", onclick: () => closeDrawer() });
  const drawer = el("aside", {
    class: `drawer${wide ? " drawer--wide" : ""}`,
    role: "dialog",
    "aria-modal": "true",
    "aria-label": title,
    tabindex: "-1",
    onkeydown: trapDrawerFocus,
  });
  const body = el("div", { class: "drawer-body" });
  body.append(el("div", { class: "drawer-head" },
    el("div", {},
      el("div", { class: "drawer-title" }, title),
      sub ? el("div", { class: "drawer-sub" }, sub) : null),
    el("button", { class: "icon-btn", type: "button", "aria-label": `Close ${title}`, onclick: () => closeDrawer() }, "✕")));
  drawer.append(body);
  document.body.append(scrim, drawer);
  drawer.getBoundingClientRect();
  drawer.classList.add("drawer--open");
  builder(body, drawer);
  requestAnimationFrame(() => {
    const first = drawer.querySelector("button, input, select, textarea, a[href]");
    (first || drawer).focus();
  });
  return drawer;
}

function trapDrawerFocus(event) {
  const drawer = event.currentTarget;
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    closeDrawer();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = [...drawer.querySelectorAll(
    'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])'
  )].filter((node) => !node.hidden && node.getClientRects().length);
  if (!focusable.length) { event.preventDefault(); drawer.focus(); return; }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault(); last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault(); first.focus();
  }
}

/* Small anchored popover for "a few facts / one quick action". */
function openPopover(anchor, builder) {
  document.querySelector(".popover")?.remove();
  const pop = el("div", { class: "popover", role: "dialog" });
  builder(pop);
  document.body.append(pop);
  const rect = anchor.getBoundingClientRect();
  const width = pop.offsetWidth;
  pop.style.top = `${rect.bottom + 8 + window.scrollY}px`;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - width - 8, rect.left + window.scrollX))}px`;
  const close = (event) => {
    if (event && (pop.contains(event.target) || anchor.contains(event.target))) return;
    pop.remove();
    document.removeEventListener("click", close, true);
    document.removeEventListener("keydown", onKey, true);
  };
  const onKey = (event) => { if (event.key === "Escape") close(); };
  setTimeout(() => {
    document.addEventListener("click", close, true);
    document.addEventListener("keydown", onKey, true);
  }, 0);
  return pop;
}

/* ------------------------------------------------- reference slide-outs */

/* Codes Cleared tracks render as their colored chips; every other United
   code as a quiet mono tag. O is contextual: partner-booked award in
   First/Business, high cash fare in Premium Plus. */
const TRACKED_CLASSES = new Set(FARE_ORDER);

function fkRow(codes, desc) {
  return el("div", { class: "fk-row" },
    el("span", { class: "fk-codes" }, codes.map((code) =>
      TRACKED_CLASSES.has(code)
        ? el("span", { class: `chip chip-${lower(code)}` }, code)
        : el("span", { class: "fk-code" }, code))),
    el("span", { class: "fk-desc" }, desc));
}

function openFareClassInfo(highlight = null) {
  openSlideOut("Fare classes", (body, drawer) => {
    drawer.classList.add("drawer--fare");
    /* Expert mode: opens the long-form guide layered on top of this chart. */
    body.append(el("button", { class: "guide-entry", type: "button", onclick: () => openFareGuide() },
      el("span", { class: "guide-entry-main" },
        el("span", { class: "guide-entry-title" }, "Expert mode"),
        el("span", { class: "guide-entry-sub" }, "The full guide — what to actually do about each code")),
      el("span", { class: "guide-entry-arrow" }, "→")));
    /* ---- the six tracked buckets, first: what the app's numbers mean */
    body.append(el("div", { class: "t-caption text-dim" },
      "The six tracked inventory classes, in fare value order. PZ/PN/RN are upgrade buckets; IN/XN/ZN are award buckets."));
    const list = el("div", { class: "kv", style: "margin-top:12px" });
    FARE_ORDER.forEach((code) => {
      list.append(el("div", { class: "kv-row", style: highlight === code ? "background:var(--surface-2);border-radius:6px;padding-inline:8px" : "" },
        el("span", { class: "k" }, chip(lower(code), code)),
        el("span", { class: "v", style: "font-family:var(--sans);text-align:right" }, FARE_MEANINGS[code])));
    });
    body.append(list,
      el("div", { class: "t-caption text-faint", style: "margin-top:16px" },
        "A number is seats seen in that bucket at the last check. — means never observed; 0 means observed empty; n/a means partner metal United does not publish."));

    /* ---- the full United chart, by cabin */
    const group = (label) => el("div", { class: "fk-group" }, label);
    const cabin = (label) => el("div", { class: "fk-cabin" }, label);
    const note = (text) => el("div", { class: "fk-note" }, text);
    body.append(el("div", { class: "fare-key", style: "margin-top:24px" },
      el("div", { class: "fk-cabin", style: "border-top:none;padding-top:0;margin-top:0" }, "Full United chart"),
      note("Every booking class United publishes, by cabin. Cash classes set upgrade eligibility; award classes set what a redemption costs and who can see it."),
      cabin("First / Business"),
      group("Cash ticket"),
      fkRow(["J"], "full fare"),
      fkRow(["C", "D"], "high fare"),
      fkRow(["Z"], "discounted fare"),
      fkRow(["P"], "deep-discounted fare"),
      group("Upgrades"),
      fkRow(["PN"], "Global Services mileage + PlusPoints upgrades"),
      fkRow(["PZ"], "Platinum & 1K PlusPoints; all mileage upgrade awards (except GS); CPUs"),
      note("Instant upgrades at ticketing (Y/B/M) ended Aug 21, 2025 — CPUs, PlusPoints and mileage upgrades only."),
      group("Award travel"),
      fkRow(["JN"], "everyday — elites & credit cardholders"),
      fkRow(["ZN"], "everyday — all other customers"),
      fkRow(["IN"], "saver — elites"),
      fkRow(["I"], "saver — all others & partner redemptions"),
      fkRow(["O"], "award booked through partner airline"),
      cabin("Premium Plus"),
      group("Cash ticket"),
      fkRow(["O"], "high fare"),
      fkRow(["A"], "discounted fare"),
      fkRow(["R"], "deep-discounted fare"),
      group("Upgrades"),
      fkRow(["RN"], "upgrades for all members"),
      group("Award travel"),
      fkRow(["ON"], "all awards (variable pricing)"),
      cabin("Economy"),
      group("Cash ticket"),
      fkRow(["Y"], "highest full fare"),
      fkRow(["B"], "full fare"),
      fkRow(["M"], "high fare"),
      fkRow(["E", "U", "H"], "high fare"),
      fkRow(["Q", "V", "W"], "discounted fare"),
      note("↑ W and above: 40 PlusPoints for Polaris upgrade"),
      fkRow(["S", "T", "L", "K"], "deep-discounted fare"),
      note("↓ S and below: 80 PlusPoints for Polaris upgrade"),
      fkRow(["G"], "lowest discounted fare"),
      fkRow(["N"], "basic economy (domestic only — varies for long-haul intl)"),
      group("Award travel"),
      fkRow(["YN"], "everyday — elites & credit cardholders"),
      fkRow(["HN"], "everyday — all other customers"),
      fkRow(["XN"], "saver — elites & credit cardholders"),
      fkRow(["X"], "saver — all others & partner redemptions")));
  }, { sub: "PZ > IN > PN > RN > XN > ZN" });
}

function openCppInfo(threshold = null) {
  openSlideOut("How cpp is computed", (body) => {
    body.append(
      el("div", { class: "t-caption" }, "cpp — cents per point — compares an award against the cash fare for the same flight:"),
    el("div", { class: "mono t-caption", style: "background:var(--surface-3);border-radius:8px;padding:12px;margin:12px 0" },
      "cpp = (cash $ − award taxes $) ÷ miles × 100"),
    el("div", { class: "t-caption text-dim" },
      "Awards with unknown taxes never get a cpp — an unknown is not a zero. With 5+ logged redemptions in a program, your personal median replaces the generic bands."),
    el("div", { class: "kv", style: "margin-top:12px" },
      kvRow("Your floor", threshold !== null ? `${number(threshold, 1)} cpp` : "1.5 cpp (default)"),
      kvRow("Verdict", "award wins when cpp clears your floor")));
  });
}

function openMulticityInfo() {
  openSlideOut("Multi-city codes", (body) => {
    body.append(el("div", { class: "t-caption text-dim" },
      "Seats.aero region codes. Award searches pass the code straight through — one call, expanded server-side. Cash searches fan out one call per airport, and warn with the exact count first."));
    const search = el("input", { class: "input", placeholder: "Filter codes…", style: "margin:12px 0" });
    const list = el("div", { class: "kv" });
    const paint = (q = "") => {
      clear(list);
      Object.values(state.multicity)
        .filter((c) => !q || c.code.includes(q.toUpperCase())
          || lower(c.name).includes(lower(q))
          || c.airports.some((a) => a.includes(q.toUpperCase())))
        .forEach((c) => list.append(el("div", { class: "kv-row" },
          el("span", { class: "k" }, chip("region", c.code), ` ${c.name}`),
          el("span", { class: "v", style: "max-width:180px;overflow-wrap:anywhere;white-space:normal" },
            `${c.airports.join(" · ")}`))));
      if (!list.childElementCount) list.append(notice("No code matches."));
    };
    search.addEventListener("input", () => paint(search.value));
    body.append(search, list);
    paint();
  }, { sub: `${Object.keys(state.multicity).length} codes` });
}

/* --------------------------------------------------------------- header */

function renderHeader() {
  const lockup = clear(document.getElementById("lockup"));
  lockup.append(mark(26), el("span", { class: "brand-name" }, "CLEARED"));
  lockup.onclick = () => setView("today");

  const middle = document.getElementById("header-search");
  if (middle && !middle.childElementCount) {
    const quick = el("input", {
      class: "input--header",
      placeholder: "⌕  Search a route · SFO FRA",
      autocomplete: "off",
      spellcheck: "false",
      "aria-label": "Search a route",
    });
    quick.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      const match = quick.value.trim().toUpperCase()
        .match(/^([A-Z]{3,5})[\s\-→>]+([A-Z]{3,5})$/);
      if (!match) { setView("search"); return; }
      const s = searchState();
      s.origin = match[1];
      s.dest = match[2];
      s.results = null;
      quick.value = "";
      setView("search");
    });
    middle.append(quick);
  }

  const right = clear(document.getElementById("header-right"));
  const health = state.health;
  const pending = health?.pending_files || 0;
  if (pending > 0 || state.ingesting) {
    right.append(el("button", {
      class: "pill pill--btn",
      type: "button",
      disabled: state.ingesting,
      onclick: runIngest,
    }, state.ingesting ? "Ingesting…" : `${plural(pending, "file")} ready`));
  }
  const alive = Boolean(health?.watcher?.alive);
  const tone = !health ? "neg" : state.ingesting ? "warn" : alive ? "" : "neg";
  const quota = health?.award_quota;
  const quotaPct = quota?.limit ? Math.min(100, Math.round(100 * quota.used / quota.limit)) : 0;
  const sync = el("div", { class: "sync" },
    el("button", { class: "pill pill--btn", type: "button", "aria-haspopup": "true" },
      el("span", { class: `dot${tone ? ` dot--${tone}` : ""}` }),
      health ? (health.last_ingest_at == null ? "No imports yet" : `Synced ${ago(health.last_ingest_at)} ago`) : "Offline"),
    el("div", { class: "sync-pop" },
      el("h4", {}, "Data status"),
      kvSync("Observations", health ? number(health.observation_count) : EMDASH),
      kvSync("Snapshots", health ? number(health.snapshot_count) : EMDASH),
      kvSync("Last ingest", health?.last_ingest_at ? fmtStamp(health.last_ingest_at) : "never"),
      kvSync("Award rows", health?.award_row_count !== null && health?.award_row_count !== undefined
        ? number(health.award_row_count) : EMDASH),
      /* §5 quota meter — used / limit from Bundle 2's quota_status() */
      quota
        ? el("div", { class: "sync-quota" },
          el("div", { class: "sync-row" },
            el("span", {}, "Award quota"),
            el("span", { class: quotaPct >= 85 ? "c-neg" : quotaPct >= 60 ? "c-warn" : "" },
              `${number(quota.used)} / ${number(quota.limit)}`)),
          el("div", {
            class: "meter", role: "meter",
            "aria-label": "Daily award quota used",
            "aria-valuenow": String(quota.used), "aria-valuemin": "0",
            "aria-valuemax": String(quota.limit),
          }, el("i", {
            class: quotaPct >= 85 ? "meter--neg" : quotaPct >= 60 ? "meter--warn" : "",
            style: `width:${quotaPct}%`,
          })),
          /* v1.4: the figure is an observation, not a live read — health
             caches this block 60s, so the stamp is the only honest label. */
          el("div", { class: "sync-row" },
            el("span", {}, "Observed"),
            el("span", {}, quota.observed_at ? `${ago(quota.observed_at)} ago` : "never")))
        : kvSync("Award quota", EMDASH),
      kvSync("Next sync", health?.next_sync_hours !== null && health?.next_sync_hours !== undefined
        ? `~${health.next_sync_hours < 1 ? "1" : Math.round(health.next_sync_hours)}h`
        : EMDASH),
      kvSync("Watcher", alive ? "live" : "stopped")));
  right.append(sync);

  const foot = document.getElementById("rail-foot");
  if (foot && !foot.childElementCount) startTidbitRotation(foot);
}

/* Nav-footer aviation texture: a fare-class hint plus a rotating tidbit. */
const TIDBITS = [
  "Upgrade space can change at any time. Recheck United before you book or request.",
  "Saver awards (IN) and upgrades (PZ) draw from different buckets — one can open without the other.",
  "Partner metal can price the same seat thousands of miles apart by program.",
  "Waitlists clear in fare-value order: PZ before RN, Global Services (PN) first of all.",
  "An award taxes quote in the low hundreds usually means fuel surcharges — check another program.",
];

function startTidbitRotation(foot) {
  let index = 0;
  const line = el("span", {}, TIDBITS[0]);
  foot.append(el("div", { class: "tidbit", "aria-live": "off" },
    el("b", {}, "PZ"), " = the business-class upgrade bucket. A number above 0 is space seen at the last check. Confirm it on United.",
    el("br"), el("br"),
    el("b", {}, "Did you know:"), " ", line));
  setInterval(() => {
    index = (index + 1) % TIDBITS.length;
    line.textContent = TIDBITS[index];
  }, 30000);
}

function kvSync(k, v) {
  return el("div", { class: "sync-row" }, el("span", {}, k), el("span", {}, v));
}

async function pollHealth() {
  try { state.health = await api("/api/health"); }
  catch (_) { state.health = null; }
  renderHeader();
}

async function runIngest() {
  if (state.ingesting) return;
  state.ingesting = true;
  renderHeader();
  try {
    const result = await request("/api/ingest/scan");
    announce(result?.message || "Scan complete.");
  } catch (error) {
    announce(`Ingest failed: ${error.message}`);
  } finally {
    state.ingesting = false;
    await pollHealth();
    render();
  }
}

/* ------------------------------------------------------------------ nav */

const VIEWS = [
  { id: "today", label: "Today", glyph: "◈", render: (...a) => renderToday(...a) },
  { id: "search", label: "Search", glyph: "⌕", render: (...a) => renderSearch(...a) },
  { id: "routemaxx", label: "RouteMaxx", glyph: "⟿", pro: true, render: (...a) => renderRouteMaxx(...a) },
  { id: "watching", label: "Watching", glyph: "◉", render: (...a) => renderWatching(...a) },
  { id: "trips", label: "Trips", glyph: "✈", render: (...a) => renderTrips(...a) },
  { id: "wallet", label: "Wallet", glyph: "◆", render: (...a) => renderWallet(...a) },
  { id: "settings", label: "Settings", glyph: "⚙", render: (...a) => renderSettings(...a), sep: true },
  /* Expert mode is deliberately not in the nav — reached from Search only. */
  { id: "expert", label: "Raw Inventory", glyph: "⌥", render: (...a) => renderExpert(...a), hidden: true },
];

function renderNav() {
  const nav = clear(document.getElementById("nav"));
  VIEWS.filter((view) => !view.hidden).forEach((view) => {
    if (view.sep) nav.append(el("div", { class: "nav-sep" }));
    nav.append(el("button", {
      class: `nav-item${state.view === view.id ? " nav-item--active" : ""}`,
      type: "button",
      "aria-current": state.view === view.id ? "page" : null,
      onclick: () => setView(view.id),
    },
    el("span", { class: "nav-glyph", "aria-hidden": "true" }, view.glyph),
    el("span", { class: "nav-label" }, view.label),
    view.pro ? el("span", { class: "pro-tag" }, "PRO") : null));
  });
}

function setView(id) {
  state.view = id;
  closeDrawer(false);
  document.querySelector(".popover")?.remove();
  renderNav();
  render();
  window.scrollTo(0, 0);
}

async function render() {
  const token = ++state.renderToken;
  const root = clear(document.getElementById("content"));
  const view = VIEWS.find((item) => item.id === state.view) || VIEWS[0];
  const container = el("div", { class: "view" });
  root.append(container);
  try {
    await view.render(container, token);
  } catch (error) {
    if (token !== state.renderToken) return;
    clear(container).append(emptyState(`Failed to load. ${error.message}`,
      button("Retry", { variant: "primary", onclick: render })));
  }
}

/* ==================================================================== TODAY
   Tiled dashboard + right rail. Every tile deep-links; empty tiles show a
   one-line prompt, never a $0 wall. */

async function renderToday(root, token) {
  const page = el("div", { class: "page page--rail" });
  const main = el("div");
  const rail = el("aside", { class: "rrail" });
  page.append(main, rail);
  root.append(page);

  const today = new Date();
  main.append(el("div", { class: "page-head" },
    el("div", {},
      el("h1", {}, "Today"),
      el("div", { class: "sub" },
        `${WEEKDAYS[today.getDay()]} ${today.getDate()} ${MONTHS[today.getMonth()]} · everything that needs your attention`)),
    button("+ Search a route", { variant: "primary", onclick: () => setView("search") })));

  const grid = el("div", { class: "grid" },
    el("span", { class: "skel skel--tile span-6" }),
    el("span", { class: "skel skel--tile span-6" }));
  main.append(grid);

  const [walletStatus, todayData, alertsData, watchingData, devalData, summary, dealsData] = await Promise.all([
    apiOptional("/api/wallet/status").catch(() => null),
    api("/api/today"),
    apiOptional("/api/alerts").catch(() => null),
    apiOptional("/api/watching").catch(() => null),
    apiOptional("/api/awards/devaluations").catch(() => null),
    apiOptional("/api/wallet/summary").catch(() => null),
    apiOptional("/api/discover/cached?limit=1").catch(() => null),
  ]);
  if (token !== state.renderToken) return;
  clear(grid);

  /* -- 1 · Status hero tile → Wallet ----------------------------------- */
  if (walletStatus?.target) {
    const gap = walletStatus.surfaced_pqp_gap;
    const path = walletStatus.surfaced_path || "B";
    const req = path === "A" ? walletStatus.target.pqp_required
      : walletStatus.target.pqp_only_required;
    const pct = req ? Math.round(100 * (walletStatus.current_pqp || 0) / req) : 0;
    const perMonth = walletStatus.paths?.[path]?.required_pqp_per_month;
    grid.append(tile({
      cap: "pz", span: 6,
      label: `PQP to ${walletStatus.target.tier} · path ${path}`,
      onclick: () => setView("wallet"),
      body: [
        el("div", { class: "tile-num", style: "color:var(--primary)" }, number(gap)),
        el("div", { class: "tile-cap" },
          `${number(walletStatus.current_pqp)} of ${number(req)} · ${plural(walletStatus.days_remaining, "day")} left`,
          perMonth ? el("span", { class: "mono" }, ` · ${number(perMonth)}/mo`) : null),
        el("div", { class: "progress" }, el("i", { style: `width:${Math.min(100, pct)}%` })),
      ],
      caption: walletStatus.reason ? el("span", { class: "text-faint" }, walletStatus.reason) : null,
    }));
  } else {
    grid.append(tile({
      span: 6, label: "Status",
      onclick: () => setView("settings"),
      body: [el("div", { class: "tile-cap", style: "margin-top:12px" },
        "No status target set — add your 1K paths in Settings.")],
    }));
  }

  /* -- 2 · Next flight tile → Trips ------------------------------------ */
  const segments = todayData.upcoming_segments || [];
  const next = segments[0] || null;
  if (next) {
    const upgrade = next.upgrade || {};
    const days = daysUntil(next.departure_date);
    const stateChip = next.card?.state === "cleared" ? chip("pos", "cleared")
      : ["confirmable", "space_open"].includes(next.card?.state) ? chip("pos", "space open")
        : next.card?.state === "partner" ? el("span", { class: "state-na" }, "n/a partner metal")
          : chip("warn", "waitlisted");
    grid.append(tile({
      cap: "rn", span: 6, label: "Next flight",
      onclick: () => setView("trips"),
      body: [el("div", { style: "display:flex;align-items:baseline;gap:12px;margin:12px 0 4px;flex-wrap:wrap" },
        el("span", { class: "mono", style: "font-size:26px;font-weight:600;color:var(--text-hi)" }, next.flight_number),
        el("span", { class: "mono text-dim" }, `${next.origin} → ${next.destination}`),
        stateChip)],
      caption: [
        upgrade.display || segmentUpgradeSummary(upgrade),
        days !== null ? ` · ${plural(days, "day")} out` : "",
      ],
    }));
  } else {
    grid.append(tile({
      span: 6, label: "Next flight",
      onclick: () => setView("trips"),
      body: [el("div", { class: "tile-cap", style: "margin-top:12px" },
        "No upcoming segments — paste a confirmation in Trips.")],
    }));
  }

  /* -- 3 · Alerts row (rendered only when fired) → popover / Watching --- */
  const fired = alertsData?.alerts || [];
  const expiring = (todayData.expiring_assets || [])
    .filter((a) => a.expiry_bucket === "critical" || Number(a.days_left) < 30);
  const devals = devalData?.devaluations || [];
  if (fired.length || expiring.length || devals.length) {
    const wrap = el("div", { class: "span-12" }, eyebrow("Alerts"));
    fired.forEach((alert) => {
      wrap.append(el("div", { class: "alert" },
        el("span", { class: "route" },
          alert.label || [alert.origin, alert.destination].filter(Boolean).join(" → ")),
        el("span", { class: "msg" }, alertSentence(alert)),
        el("span", { class: "act" },
          link("view", () => setView("watching")),
          link("dismiss", async () => {
            await request(`/api/alerts/${alert.id}/ack`);
            render();
          }))));
    });
    expiring.forEach((asset) => {
      wrap.append(el("div", { class: "alert" },
        el("span", { class: "route" }, asset.label),
        el("span", { class: "msg" },
          `${number(asset.amount)} ${asset.unit} expires ${fmtDate(asset.expires_on)} · ${plural(asset.days_left, "day")}`),
        el("span", { class: "act" }, link("wallet", () => setView("wallet")))));
    });
    devals.slice(0, 2).forEach((event) => {
      wrap.append(el("div", { class: "alert alert--warn" },
        el("span", { class: "route" }, String(event.source || "").toUpperCase()),
        el("span", { class: "msg" },
          `devaluation · ${number(event.median_shift_pct, 1)}% median shift across ${plural(event.routes_affected, "route")}`),
        el("span", { class: "act" }, link("view", () => setView("watching")))));
    });
    grid.append(wrap);
  }

  /* -- 4 · Top movers → Watching --------------------------------------- */
  const watches = watchingData?.watches || [];
  const movers = watches
    .map((watch) => {
      const best = ["cash", "award", "upgrade"]
        .map((axis) => ({ axis, ...watch.axes?.[axis] }))
        .filter((a) => a.delta !== null && a.delta !== undefined && Number(a.delta) !== 0)
        .sort((a, b) => Math.abs(b.delta) - Math.abs(a.delta))[0];
      return { watch, best };
    })
    .filter((m) => m.best)
    .sort((a, b) => Math.abs(b.best.delta) - Math.abs(a.best.delta))
    .slice(0, 3);
  grid.append(tile({
    cap: "in", span: 6, label: "Top movers",
    onclick: () => setView("watching"),
    body: [movers.length
      ? el("div", { style: "margin-top:14px;display:flex;flex-direction:column;gap:12px" },
        movers.map(({ watch, best }) => {
          const falling = Number(best.delta) < 0;
          const good = best.axis === "upgrade" ? !falling : falling;
          const series = (best.sparkline || []).map((p) => p.value);
          return el("div", { style: "display:flex;align-items:center;justify-content:space-between;gap:10px" },
            el("span", { class: "mono text-hi" }, watchLabel(watch)),
            sparklineSvg(series, { tone: good ? "pos" : "neg" }),
            el("span", { class: `mono ${good ? "c-pos" : "c-neg"}` },
              `${falling ? "▼" : "▲"} ${best.axis === "cash" ? money(Math.abs(best.delta)) : number(Math.abs(best.delta))}`));
        }))
      : el("div", { class: "tile-cap", style: "margin-top:12px" },
        watches.length ? "No movement since the watches were saved." : "Nothing watched yet — save a search.")],
  }));

  /* -- 5 · Best award opportunity → Search ------------------------------ */
  const bestAward = watches
    .map((watch) => ({ watch, detail: watch.axes?.award?.detail, miles: watch.axes?.award?.current }))
    .filter((x) => x.detail && x.detail.cpp !== null && x.detail.cpp !== undefined)
    .sort((a, b) => b.detail.cpp - a.detail.cpp)[0];
  grid.append(tile({
    cap: bestAward ? "pos" : null, span: 6, label: "Best award opportunity",
    onclick: () => {
      if (bestAward) {
        const s = searchState();
        s.origin = bestAward.watch.origin;
        s.dest = bestAward.watch.destination;
        s.date = bestAward.watch.departure_date || s.date;
        s.results = null;
      }
      setView("search");
    },
    body: [bestAward
      ? el("div", { class: "tile-num tile-num--sm", style: "color:var(--in);margin-top:14px" },
        `${number(bestAward.detail.cpp, 1)} `,
        el("span", { style: "font-size:15px;color:var(--text-dim)" }, "cpp"))
      : el("div", { class: "tile-cap", style: "margin-top:12px" },
        "No cpp yet — watches without both a cash and an award check can't rank."),
    ],
    caption: bestAward
      ? [`${watchLabel(bestAward.watch)} · `,
        el("span", { class: "mono" }, `${compactMiles(bestAward.miles)}${bestAward.detail.taxes !== undefined && bestAward.detail.taxes !== null ? ` + ${money(bestAward.detail.taxes)}` : ""}`),
        ` · ${String(bestAward.detail.source || "").toUpperCase()}`]
      : null,
  }));

  /* -- 6 · Deals highlight → Search › Discover -------------------------- */
  const topDeal = (dealsData?.rows || [])[0] || null;
  grid.append(tile({
    cap: topDeal ? "in" : null, span: 6, label: "Deals highlight",
    onclick: () => { searchState().tab = "discover"; setView("search"); },
    body: [topDeal
      ? el("div", { style: "display:flex;align-items:baseline;gap:12px;margin-top:12px;flex-wrap:wrap" },
        el("span", { style: "font: var(--t-h3);color:var(--text-hi)" },
          topDeal.destination_city || topDeal.destination),
        el("span", { class: "mono", style: "font-size:24px;font-weight:600;color:var(--text-hi)" },
          money(topDeal.price_usd)),
        topDeal.discount_pct
          ? el("span", { class: "mono c-pos", style: "font-weight:600" },
            `▼${number(topDeal.discount_pct)}%`)
          : null)
      : el("div", { class: "tile-cap", style: "margin-top:12px" },
        "No cached deals yet — run Discover once and the best drop lands here.")],
    caption: topDeal
      ? [el("span", { class: "mono" }, `${topDeal.origin} → ${topDeal.destination}`),
        topDeal.average_price_usd ? ` · typical ${money(topDeal.average_price_usd)}` : "",
        el("span", { class: "text-faint" }, ` · cached ${ago(topDeal.fetched_at)} ago`)]
      : null,
  }));

  /* -- 7 · Inventory movement strip → Search › Upgrades ------------------ */
  const changes = todayData.changes || {};
  const changeRows = (changes.changes || []).slice(0, 3);
  grid.append(tile({
    cap: changeRows.length ? "pn" : null, span: 6, label: "Inventory movement",
    onclick: () => { searchState().tab = "upgrades"; setView("search"); },
    body: [changeRows.length
      ? el("div", { style: "margin-top:14px;display:flex;flex-direction:column;gap:10px" },
        changeRows.map((c) => el("div", { style: "display:flex;align-items:center;gap:10px;justify-content:space-between" },
          el("span", { class: "mono text-hi" }, `${c.flight_number} ${c.origin} → ${c.destination}`),
          el("span", { class: "row", style: "gap:8px;flex-wrap:nowrap" },
            fareChip(c.fare_class, `${c.fare_class} ${number(c.seats)}`),
            el("span", { class: `mono ${c.change === "gone" || Number(c.delta) < 0 ? "c-neg" : "c-pos"}`, style: "font-size:13px" },
              c.change === "new" ? "new"
                : c.change === "gone" ? "gone"
                  : c.delta !== null && c.delta !== undefined
                    ? `${Number(c.delta) > 0 ? "▲" : "▼"} ${number(Math.abs(c.delta))}` : c.change),
            el("span", { class: "text-faint t-caption mono" }, c.last_seen_raw || "")))))
      : el("div", { class: "tile-cap", style: "margin-top:12px" },
        changes.comparable === false || changes.comparable === undefined
          ? "Two comparable exports needed to diff movement."
          : changes.total_changed_flights === 0
            ? el("span", {}, el("span", { class: "state-zero" }, "0"), " changes — a quiet export.")
            : `${number(changes.total_changed_flights)} flight-dates moved network-wide — none on your ${changes.scope || "tracked flights"}.`),
    ],
    caption: changeRows.length
      ? `${number(changes.total_changed_flights)} flight-dates moved in the last export · scope: ${changes.scope}`
      : null,
  }));

  /* -- 8-11 · Wallet quartet → Wallet ----------------------------------- */
  const assets = summary?.assets || [];
  const pluspoints = assets.filter((a) => a.kind === "pluspoints");
  const ppTotal = pluspoints.reduce((sum, a) => sum + Number(a.amount || 0), 0);
  const ppExpiry = pluspoints.map((a) => a.expires_on).filter(Boolean).sort()[0];
  const ppDays = ppExpiry ? daysUntil(ppExpiry) : null;
  const credits = assets.filter((a) => ["ffc", "etc", "cash"].includes(a.kind));
  const creditTotal = credits.reduce((sum, a) => sum + Number(a.amount || 0), 0);
  const net = summary?.net_position;

  const quartet = [
    {
      label: "PlusPoints", cap: ppDays !== null && ppDays < 30 ? "neg" : null,
      value: pluspoints.length ? number(ppTotal) : null,
      caption: pluspoints.length
        ? (ppExpiry ? `expires ${fmtDate(ppExpiry)} · ${plural(ppDays, "day")}` : "no expiry recorded")
        : "none tracked — add in Wallet",
    },
    {
      label: "Travel credit",
      value: credits.length ? money(creditTotal) : null,
      caption: credits.length ? `${plural(credits.length, "credit")}` : "none tracked — add in Wallet",
    },
    {
      label: "At risk 90d", cap: net && Number(net.at_risk_90_days_usd) > 0 ? "neg" : null,
      value: net && Number(net.at_risk_90_days_usd) > 0 ? money(net.at_risk_90_days_usd) : null,
      valueClass: "c-neg",
      caption: net && (net.programs || []).length
        ? (Number(net.at_risk_90_days_usd) > 0 ? "expiring value" : "nothing expiring inside 90 days")
        : "no valuation yet",
    },
    {
      /* never a dead $0: with no programs valued, this is a prompt tile */
      label: "Net position",
      value: net && (net.programs || []).length ? money(net.total_value_usd) : null,
      caption: net && (net.programs || []).length
        ? `${plural((net.programs || []).length, "program")}`
        : "add balances in Wallet to value them",
    },
  ];
  quartet.forEach((q) => grid.append(tile({
    cap: q.cap, span: 3, label: q.label, chevron: false,
    onclick: () => setView("wallet"),
    body: [q.value !== null
      ? el("div", { class: `tile-num tile-num--sm${q.valueClass ? ` ${q.valueClass}` : ""}` }, q.value)
      : null],
    caption: q.caption,
  })));

  /* ------------------------------ right rail --------------------------- */
  if (next) {
    rail.append(el("button", { class: "boarding", type: "button", onclick: () => setView("trips") },
      el("div", { class: "bt" },
        el("span", { class: "apt" }, next.origin),
        el("span", { class: "arr" }, "→"),
        el("span", { class: "apt" }, next.destination)),
      el("div", { class: "bb" },
        el("div", {}, el("div", { class: "k" }, "Flight"), el("div", { class: "v" }, next.flight_number)),
        el("div", {}, el("div", { class: "k" }, "Date"), el("div", { class: "v" }, fmtDate(next.departure_date).toUpperCase())),
        el("div", {}, el("div", { class: "k" }, "Cabin"), el("div", { class: "v" }, (CABINS[next.cabin] || next.cabin || EMDASH).toString().split(" ")[0].toUpperCase())),
        el("div", {}, el("div", { class: "k" }, "Seat"),
          el("div", { class: `v${next.card?.state === "cleared" ? " c-pos" : " c-warn"}` },
            next.seat || (next.upgrade_status === "waitlisted" ? "WAITLIST" : EMDASH))))));
  }
  if (walletStatus?.target) {
    const path = walletStatus.surfaced_path || "B";
    const perMonth = walletStatus.paths?.[path]?.required_pqp_per_month;
    const earned = walletStatus.projected?.estimated_pqp_per_month
      ?? walletStatus.earned_per_month ?? null;
    const short = perMonth !== null && perMonth !== undefined && earned !== null
      ? Number(earned) < Number(perMonth) : null;
    rail.append(el("button", { class: "rr-card rr-card--link", type: "button", onclick: () => setView("wallet") },
      el("h4", {}, "Requalification pace"),
      el("div", { class: "rr-stat" }, el("span", { class: "l" }, "Need / month"), el("span", { class: "n" }, number(perMonth))),
      el("div", { class: "rr-stat" }, el("span", { class: "l" }, "Earned / month"),
        el("span", { class: `n${short ? " c-neg" : ""}` }, earned === null ? EMDASH : `~${number(earned)}`)),
      el("div", { class: "rr-stat" }, el("span", { class: "l" }, "On current pace"),
        el("span", { class: `n ${short === null ? "text-faint" : short ? "c-neg" : "c-pos"}` },
          short === null ? "unknown" : short ? "short" : "on track")),
      el("div", { class: "rr-stat" }, el("span", { class: "l" }, "Days left"), el("span", { class: "n" }, number(walletStatus.days_remaining)))));
  }
  rail.append(fareKeyCard());

  /* recent activity: scoped inventory moves + the sync heartbeat */
  const activity = (todayData.changes?.changes || []).slice(0, 3);
  rail.append(el("button", { class: "rr-card rr-card--link", type: "button", onclick: () => setView("watching") },
    el("h4", {}, "Recent activity"),
    el("div", { style: "display:flex;flex-direction:column;gap:11px;font:var(--t-caption);text-align:left" },
      activity.length
        ? activity.map((c) => el("div", { style: "display:flex;justify-content:space-between;gap:8px" },
          el("span", { class: "text-dim", style: "overflow:hidden;text-overflow:ellipsis;white-space:nowrap" },
            `${c.flight_number} ${c.fare_class} ${c.origin}→${c.destination}`),
          el("span", { class: `mono ${c.change === "gone" || Number(c.delta) < 0 ? "c-neg" : "c-pos"}`, style: "flex-shrink:0" },
            c.change === "new" ? `+${number(c.seats)}`
              : c.change === "gone" ? "gone"
                : c.delta !== null && c.delta !== undefined
                  ? `${Number(c.delta) > 0 ? "▲" : "▼"}${number(Math.abs(c.delta))}` : c.change)))
        : el("div", { class: "text-dim" }, "No tracked movement in the last export."),
      el("div", { style: "display:flex;justify-content:space-between;gap:8px" },
        el("span", { class: "text-dim" }, "Nightly sync"),
        el("span", { class: "mono text-dim" },
          state.health?.last_ingest_at ? `ok · ${ago(state.health.last_ingest_at)}` : EMDASH)))));

  /* aviation texture: quiet tidbit card → fare-class glossary */
  rail.append(el("button", { class: "rr-card rr-card--link", type: "button", style: "text-align:center",
    onclick: () => openFareClassInfo() },
    el("div", { class: "mono", style: "font-size:11px;color:var(--text-faint);line-height:1.6" },
      "✈ TIDBIT", el("br"),
      el("span", { style: "color:var(--text-dim)" },
        "Look for PN or PZ space for PlusPoints upgrades. Counts are snapshots, so confirm on United."))));
}

/* Fare-class key, rail snapshot: just the six tracked buckets, one line
   each. The full United chart lives in the slide-out (openFareClassInfo). */
function fareKeyCard() {
  return el("div", { class: "rr-card" },
    el("h4", {}, "Fare class key"),
    el("div", { style: "display:flex;flex-direction:column;gap:9px;font:var(--t-caption)" },
      FARE_ORDER.map((code) => el("div", {},
        fareChip(code), " ",
        el("span", { class: "text-dim" }, FARE_MEANINGS[code].split("—")[0].trim().toLowerCase()))),
      el("div", {}, link("full United chart →", () => openFareClassInfo(), "link link--accent"))));
}

function segmentUpgradeSummary(upgrade) {
  if (!upgrade || !upgrade.state) return "";
  if (upgrade.state === "confirmable") return `space open · ${plural(upgrade.seats, "seat")}`;
  if (upgrade.state === "zero") return `${upgrade.target_class || "PZ"} 0 · waitlist`;
  return upgrade.display || "";
}

/* ==================================================================== TRIPS
   Paste-to-create AND paste-into-existing; per-trip stat strip; Upcoming
   and Past sections; itinerary rows with live upgrade state + fallback. */

/* renderTrips now lives in static/trips.js (Bundle 1 rebuild: Planning /
   Upcoming / Past state tabs over live saved-object options). The shared
   helpers below (statCell, segState, pastePanel, tripForm, bookingBlock,
   segmentRow, …) are still used by it. */

function statCell(k, v) {
  return el("div", {},
    el("div", { class: "cell-k" }, k),
    el("div", { class: "cell-v" }, v));
}

function segState(segment) {
  const carrier = (segment.operating_carrier || "UA").toUpperCase();
  if (segment.upgrade_status === "cleared") return "cleared";
  if (carrier !== "UA") return "partner";
  const st = segment.upgrade?.state;
  if (st === "confirmable") return "confirmable";
  if (st === "zero" || segment.upgrade_status === "waitlisted") return "waitlisted";
  return "other";
}

function pastePanel(tripsData, scopedTrip = null, done = null) {
  const disclosure = "Parsing sends all of the pasted text to Anthropic. "
    + "Cleared does not redact it, so first remove anything you don't want to share, "
    + "such as traveler names, ticket or loyalty numbers, contact and payment details. "
    + "Parsing may count against your Claude plan limits or incur API charges.";
  const textarea = el("textarea", {
    class: "input input--paste",
    rows: "4",
    placeholder: scopedTrip
      ? `Paste a confirmation to append to ${scopedTrip.name}…`
      : "Paste a united.com confirmation email or page here…",
  });
  const result = el("div");
  const wrap = el("div", { class: `tile tile--cap paste-panel${scopedTrip ? " form-panel" : ""}` },
    el("div", { class: "tile-label" },
      el("span", { class: "lead" }, scopedTrip ? `Paste into ${scopedTrip.name}` : "Paste to create a trip")),
    el("div", { style: "margin:12px 0" }, textarea),
    el("p", { style: "margin:0 0 12px;font-size:12px;line-height:1.5" }, disclosure),
    el("div", { class: "row" },
      button("Parse", { variant: "primary", small: true, onclick: parse }),
      scopedTrip ? button("Cancel", { variant: "quiet", small: true, onclick: () => wrap.remove() }) : null),
    result);

  async function parse() {
    const text = textarea.value;
    // Ask every time. Cancelling sends nothing and leaves the pasted text in place.
    if (text && !window.confirm(`Send this text to Anthropic?\n\n${disclosure}`)) return;
    clear(result).append(el("span", { class: "skel skel--line" }));
    let parsed;
    try {
      parsed = await request("/api/trips/parse", { text });
    } catch (error) {
      clear(result);
      inlineError(result, error);
      return;
    }
    clear(result);
    const segments = parsed.segments || [];
    if (!segments.length) {
      result.append(notice("No segments found in the pasted text."));
      return;
    }
    const review = el("div", { class: "kv" });
    segments.forEach((seg) => {
      const flagged = seg.unparsed_fields || [];
      review.append(el("div", { class: "kv-row" },
        el("span", { class: "k" }, `${seg.flight_number || "?"} · ${seg.departure_date || "?"}`),
        el("span", { class: "v" },
          `${seg.origin || "?"} → ${seg.destination || "?"}`
          + (seg.cabin ? ` · ${CABINS[seg.cabin] || seg.cabin}` : "")
          + (seg.seat ? ` · ${seg.seat}` : ""),
          seg.duplicate ? el("span", { class: "c-warn" }, " · already tracked") : null,
          flagged.length ? el("span", { class: "c-warn" }, ` · unparsed: ${flagged.join(", ")}`) : null)));
    });
    const tripSelect = el("select", { class: "input" },
      scopedTrip
        ? el("option", { value: scopedTrip.id, selected: true }, scopedTrip.name)
        : [el("option", { value: "" }, "New trip from this booking"),
          (tripsData.trips || []).map((trip) => el("option", { value: trip.id }, trip.name))]);
    if (scopedTrip) tripSelect.disabled = true;
    result.append(
      notice(`${plural(segments.length, "segment")} parsed via ${parsed.engine}. Review, then save.`),
      review,
      el("div", { class: "row row--end" },
        field("Into trip", tripSelect),
        button("Save booking + segments", { variant: "primary", small: true, onclick: async () => {
          try {
            let tripId = scopedTrip ? scopedTrip.id
              : (tripSelect.value ? Number(tripSelect.value) : null);
            if (!scopedTrip && !tripId) {
              const created = await request("/api/trips", {
                name: `Trip · ${segments[0]?.origin || ""} → ${segments[0]?.destination || ""}`,
                start_date: segments[0]?.departure_date || null,
                end_date: segments[segments.length - 1]?.departure_date || null,
                party_size: 1,
              });
              tripId = created.id;
            }
            const booking = await request("/api/bookings", {
              trip_id: tripId,
              confirmation: parsed.confirmation,
              total_paid: parsed.total_paid,
            });
            for (const seg of segments) {
              if (!seg.departure_date || !seg.flight_number || !seg.origin
                  || !seg.destination) continue;
              await request("/api/segments", {
                booking_id: booking.id,
                departure_date: seg.departure_date,
                flight_number: seg.flight_number,
                operating_carrier: seg.operating_carrier,
                origin: seg.origin,
                destination: seg.destination,
                depart_time: seg.depart_time,
                arrive_time: seg.arrive_time,
                cabin: seg.cabin,
                fare_class: seg.fare_class,
                seat: seg.seat,
              });
            }
            announce("Booking saved from pasted confirmation.");
            done ? done() : render();
          } catch (error) { inlineError(result, error); }
        } })));
  }
  return wrap;
}

function tripForm(host, existing = null) {
  const name = el("input", { class: "input input--wide", value: existing?.name || "", placeholder: "Europe September" });
  const start = el("input", { class: "input input--date", type: "date", value: existing?.start_date || "" });
  const end = el("input", { class: "input input--date", type: "date", value: existing?.end_date || "" });
  const party = el("input", { class: "input input--narrow", type: "number", min: "1", max: "20", value: existing?.party_size || 1 });
  const form = el("div", { class: "form-panel" },
    el("div", { class: "row row--end" },
      field("Name", name, true), field("Start", start), field("End", end), field("Party", party)),
    el("div", { class: "row" },
      button(existing ? "Save trip" : "Add trip", { variant: "primary", small: true, onclick: async () => {
        if (!name.value.trim()) { inlineError(form, "Trip name is required."); return; }
        const body = {
          name: name.value.trim(),
          start_date: start.value || null,
          end_date: end.value || null,
          party_size: Math.max(1, Number(party.value) || 1),
        };
        try {
          if (existing) await request(`/api/trips/${existing.id}`, body, "PATCH");
          else await request("/api/trips", body);
          render();
        } catch (error) { inlineError(form, error); }
      } }),
      button("Cancel", { variant: "quiet", small: true, onclick: () => form.remove() })));
  return form;
}

function bookingBlock(booking, insideTrip = false) {
  const wrap = el("div", { style: insideTrip ? "" : "background:var(--surface-1);border:1px solid var(--border);border-radius:12px;padding:16px;box-shadow:var(--elev-1);margin-bottom:10px" });
  const head = el("div", { class: "row row--between", style: "padding:6px 0" },
    el("span", { class: "row" },
      el("span", { class: "mono text-hi" }, booking.confirmation || `booking ${booking.id}`),
      booking.total_paid !== null && booking.total_paid !== undefined
        ? el("span", { class: "t-caption text-dim" }, money(booking.total_paid, booking.currency || "USD")) : null),
    el("span", { class: "row" },
      link("+ segment", () => segmentFormLite(wrap, booking.id)),
      link("delete", () => inlineConfirm(wrap, "Delete this booking and its segments?", async () => {
        await api(`/api/bookings/${booking.id}`, { method: "DELETE" });
        render();
      }), "link link--neg")));
  wrap.append(head);
  (booking.segments || []).forEach((segment, index) => {
    wrap.append(segmentRow(segment, booking, index));
  });
  return wrap;
}

function segmentRow(segment, booking, index) {
  const carrier = (segment.operating_carrier || "UA").toUpperCase();
  const upgrade = segment.upgrade || {};
  const st = segState(segment);
  const stateNode = st === "cleared" ? chip("pos", "cleared")
    : st === "partner" ? el("span", { class: "state-na" }, "n/a partner metal")
      : st === "confirmable" ? chip("pos", `${upgrade.target_class || "PZ"} ${number(upgrade.seats)} open`)
        : st === "waitlisted" ? chip("warn", "waitlisted")
          : upgrade.state === "never_observed"
            ? el("span", { class: "state-absent mono" }, `${upgrade.target_class || "PZ"} ${EMDASH}`)
            : el("span", { class: "text-faint t-caption" }, upgrade.display || "no upgrade path");
  const fallback = segment.award_fallback;
  const row = el("div", {
    style: `display:flex;align-items:center;gap:16px;padding:10px 0;flex-wrap:wrap;cursor:pointer${index > 0 ? ";border-top:1px solid var(--border)" : ""}`,
    role: "button", tabindex: "0",
    onclick: () => openSegmentSlideOut(segment, booking),
    onkeydown: (event) => {
      if (["Enter", " "].includes(event.key)) { event.preventDefault(); openSegmentSlideOut(segment, booking); }
    },
  },
  el("span", { class: "mono text-hi", style: "width:70px" }, segment.flight_number),
  el("span", { class: "mono text-dim" }, `${segment.origin} → ${segment.destination}`),
  el("span", { class: "text-dim t-caption" }, fmtDate(segment.departure_date)),
  el("span", { style: "margin-left:auto" }, stateNode),
  fallback ? chip("in", `award ${compactMiles(valueOf(fallbackAward(fallback), "mileage_cost", "miles"))} fallback`) : null);
  return row;
}

/* Segment slide-out: upgrade state, inventory history, fallback detail. */
function openSegmentSlideOut(segment, booking) {
  openSlideOut(segment.flight_number, async (body) => {
    const upgrade = segment.upgrade || {};
    body.append(el("div", { class: "drawer-section" },
      el("div", { class: "kv" },
        kvRow("Route", `${segment.origin} → ${segment.destination}`),
        kvRow("Date", fmtDateFull(segment.departure_date)),
        segment.cabin ? kvRow("Cabin", CABINS[segment.cabin] || segment.cabin) : null,
        segment.fare_class ? kvRow("Fare class", segment.fare_class) : null,
        segment.seat ? kvRow("Seat", segment.seat) : null,
        kvRow("Upgrade", upgrade.display || segment.upgrade_status || EMDASH),
        upgrade.pluspoints !== null && upgrade.pluspoints !== undefined
          ? kvRow("Cost", `${number(upgrade.pluspoints)} PP · you hold ${number(upgrade.balance)}`) : null)));
    if (segment.award_fallback) {
      const f = segment.award_fallback;
      body.append(el("div", { class: "drawer-section" },
        eyebrow("Award fallback"),
        el("div", { class: "kv" },
          kvRow("Miles", compactMiles(valueOf(fallbackAward(f), "mileage_cost", "miles"))),
          valueOf(f, "credit_return", "revenue_credit") !== null
            ? kvRow("Credit returns", money(valueOf(f, "credit_return", "revenue_credit"))) : null,
          kvRow("PQP", valueOf(f, "forfeited_pqp_estimate", "forfeited_pqp", "pqp_forfeited") === null
            ? "earns zero PQP"
            : `forfeits ~${number(valueOf(f, "forfeited_pqp_estimate", "forfeited_pqp", "pqp_forfeited"))}`))));
    }
    const actions = el("div", { class: "drawer-section row" },
      button("⌕ Search this route", { small: true, onclick: () => {
        const s = searchState();
        s.origin = segment.origin;
        s.dest = segment.destination;
        s.date = segment.departure_date;
        s.results = null;
        closeDrawer(false);
        setView("search");
      } }),
      button("Watch this flight", { small: true, onclick: async () => {
        try {
          const watch = await request("/api/watches", {
            origin: segment.origin, destination: segment.destination,
            departure_date: segment.departure_date,
            cabin: segment.cabin || "business",
            label: `${segment.flight_number} · ${segment.origin} → ${segment.destination}`,
            upgrade_alert_any: true,
          });
          toast(`Watching ${segment.flight_number}.`, async () => {
            await api(`/api/watches/${watch.id}`, { method: "DELETE" });
          });
        } catch (error) { announce(`Watch failed: ${error.message}`); }
      } }));
    body.append(actions);

    /* inventory history for the segment's upgrade class */
    const target = upgrade.target_class || "PZ";
    const historyHost = el("div", { class: "drawer-section" },
      eyebrow(`${target} history`), el("span", { class: "skel skel--line" }));
    body.append(historyHost);
    const key = [segment.departure_date, segment.flight_number, segment.origin,
      segment.destination, target].join("|");
    const history = await api(`/api/observations/${encodeURIComponent(key)}/history`).catch(() => null);
    historyHost.querySelector(".skel")?.remove();
    if (!history) {
      historyHost.append(el("div", { class: "t-caption" },
        el("span", { class: "state-absent mono" }, EMDASH),
        el("span", { class: "text-dim" }, ` ${target} never observed for this flight.`)));
    } else {
      const values = (history.series || []).map((cell) => Number(cell.seats || 0));
      historyHost.append(
        values.length >= 2 ? sparklineSvg(values, { tone: lower(target) === "pz" ? "pz" : "info", width: 220, height: 40 }) : null,
        el("div", { class: "kv" },
          kvRow("Now", number(history.current_seats)),
          kvRow("Peak", `${number(history.peak_seats)} across ${plural((history.series || []).length, "export")}`),
          kvRow("Last seen", history.last_seen_raw || EMDASH)));
    }
  }, { sub: `${segment.origin} → ${segment.destination} · ${fmtDate(segment.departure_date)}` });
}

function segmentFormLite(host, bookingId) {
  host.querySelector(".segment-form")?.remove();
  const flight = el("input", { class: "input input--narrow", placeholder: "UA58" });
  const date = el("input", { class: "input input--date", type: "date" });
  const origin = el("input", { class: "input input--narrow", placeholder: "SFO" });
  const destination = el("input", { class: "input input--narrow", placeholder: "FRA" });
  const cabin = el("select", { class: "input" },
    el("option", { value: "" }, "Cabin…"),
    Object.entries(CABINS).map(([value, label]) => el("option", { value }, label)));
  const form = el("div", { class: "form-panel segment-form" },
    el("div", { class: "row row--end" },
      field("Flight", flight), field("Date", date), field("From", origin),
      field("To", destination), field("Cabin", cabin)),
    el("div", { class: "row" },
      button("Add segment", { variant: "primary", small: true, onclick: async () => {
        if (!flight.value.trim() || !date.value || !origin.value.trim() || !destination.value.trim()) {
          inlineError(form, "Flight, date, origin, and destination are required.");
          return;
        }
        try {
          await request("/api/segments", {
            booking_id: bookingId,
            departure_date: date.value,
            flight_number: flight.value.trim().toUpperCase(),
            origin: origin.value.trim().toUpperCase(),
            destination: destination.value.trim().toUpperCase(),
            cabin: cabin.value || null,
          });
          render();
        } catch (error) { inlineError(form, error); }
      } }),
      button("Cancel", { variant: "quiet", small: true, onclick: () => form.remove() })));
  host.append(form);
  flight.focus();
}

function bookingForm(host, tripId) {
  host.querySelector(".booking-form")?.remove();
  const pnr = el("input", { class: "input input--narrow", placeholder: "N5MLZE" });
  const paid = el("input", { class: "input input--narrow", type: "number", min: "0", step: "0.01", placeholder: "1240" });
  const form = el("div", { class: "form-panel booking-form" },
    el("div", { class: "row row--end" },
      field("PNR", pnr), field("Paid USD", paid),
      button("Add booking", { variant: "primary", small: true, onclick: async () => {
        try {
          await request("/api/bookings", {
            trip_id: tripId,
            confirmation: pnr.value.trim() || null,
            total_paid: paid.value === "" ? null : Number(paid.value),
          });
          render();
        } catch (error) { inlineError(form, error); }
      } }),
      button("Cancel", { variant: "quiet", small: true, onclick: () => form.remove() })));
  host.append(form);
  pnr.focus();
}

/* =================================================================== WALLET
   Visual net-position header with allocation bar; status cards; balance
   cards with sparklines + expiry chips; collapsible sections. */

const ALLOC_TONES = ["rn", "in", "pn", "pz", "xn", "zn"];

async function renderWallet(root, token) {
  /* Two-column: position/balances left, at-a-glance rail right, so the
     collapsibles never trail into a right-side void (the #1 review finding). */
  const page = el("div", { class: "page page--rail" });
  root.append(page);
  const main = el("div");
  const rail = el("aside", { class: "rrail" });
  page.append(main, rail);
  main.append(el("div", { class: "page-head" },
    el("div", {}, el("h1", {}, "Wallet"), el("div", { class: "sub" }, "Where you stand"))));
  const slot = el("div", {}, el("span", { class: "skel skel--tile" }));
  main.append(slot);

  let rich = true;
  let summary = await apiOptional("/api/wallet/summary");
  if (!summary) {
    rich = false;
    const [legacy, progress] = await Promise.all([api("/api/assets"), api("/api/status-progress")]);
    summary = { assets: legacy.assets || [], archive: legacy.expired || [],
      net_position: null, status: progress, cards: [], redemptions: [],
      redemption_statistics: {} };
  }
  if (token !== state.renderToken) return;
  clear(slot);

  /* -- position header -------------------------------------------------- */
  const net = summary.net_position;
  if (net && (net.programs || []).length) {
    const programs = [...net.programs].sort((a, b) => b.value_usd - a.value_usd);
    const total = Math.max(1, Number(net.total_value_usd) || 0);
    const bar = el("div", { class: "alloc" });
    const legend = el("div", { class: "legend" });
    programs.forEach((program, index) => {
      const tone = ALLOC_TONES[index % ALLOC_TONES.length];
      const pct = Math.max(1, Math.round(100 * Number(program.value_usd) / total));
      bar.append(el("i", { style: `width:${pct}%;background:var(--${tone})`, title: `${program.program_code} · ${money(program.value_usd)}` }));
      legend.append(el("span", {},
        el("span", { class: "sw", style: `background:var(--${tone})` }),
        `${program.program_code} · ${money(program.value_usd)}`,
        el("span", { class: "text-faint" }, ` · ${program.basis}`)));
    });
    slot.append(el("div", { class: "position" },
      el("div", { class: "tile-label" }, el("span", { class: "lead" }, "Net position · total value")),
      el("div", { class: "big" }, money(net.total_value_usd)),
      Number(net.at_risk_90_days_usd) > 0
        ? el("div", { class: "t-caption c-neg", style: "margin-top:6px" },
          `${money(net.at_risk_90_days_usd)} at risk inside 90 days`)
        : null,
      bar, legend));
  } else {
    slot.append(el("div", { class: "position" },
      el("div", { class: "tile-label" }, el("span", { class: "lead" }, "Net position")),
      el("div", { class: "t-caption text-dim", style: "margin-top:10px" },
        "Add balances below to see total value, allocation, and what's at risk.")));
  }

  /* -- status ------------------------------------------------------------ */
  const status = summary.status;
  slot.append(eyebrow("Status"));
  if (status?.target) {
    const surfacedPath = status.surfaced_path || "B";
    const req = surfacedPath === "A" ? status.target.pqp_required : status.target.pqp_only_required;
    const pct = req ? Math.min(100, Math.round(100 * (status.current_pqp || 0) / req)) : 0;
    slot.append(el("div", { class: "grid", style: "margin-bottom:24px" },
      tile({ span: 4, label: "Current", chevron: false, onclick: () => openStatusSlideOut(status),
        body: [el("div", { class: "tile-num tile-num--sm" }, `${number(status.current_pqp)} `,
          el("span", { style: "font-size:14px", class: "text-dim" }, "PQP"))],
        caption: `${number(status.current_pqf)} PQF` }),
      tile({ cap: "pz", span: 4, label: `Path ${surfacedPath} gap`, chevron: false, onclick: () => openStatusSlideOut(status),
        body: [el("div", { class: "tile-num tile-num--sm", style: "color:var(--primary)" }, number(status.surfaced_pqp_gap)),
          el("div", { class: "progress" }, el("i", { style: `width:${pct}%` }))] }),
      tile({ span: 4, label: "Time remaining", chevron: false, onclick: () => openStatusSlideOut(status),
        body: [el("div", { class: "tile-num tile-num--sm" }, `${number(status.days_remaining)} `,
          el("span", { style: "font-size:14px", class: "text-dim" }, "days"))],
        caption: status.reason || null })));
  } else {
    slot.append(el("div", { class: "tile", style: "margin-bottom:24px" },
      el("div", { class: "tile-cap" }, "No status target recorded."),
      el("div", { style: "margin-top:10px" },
        button("Set target in Settings", { small: true, onclick: () => setView("settings") }))));
  }

  /* -- balances (soonest expiry first, no-expiry last) ------------------- */
  const active = [...(summary.assets || [])].sort((a, b) =>
    (a.expires_on || "9999-12-31").localeCompare(b.expires_on || "9999-12-31")
    || Number(b.amount || 0) - Number(a.amount || 0));
  const addHost = el("div");
  slot.append(eyebrow("Balances · sorted by expiry",
    link("+ add balance", () => {
      addHost.querySelector(".form-panel")?.remove();
      addHost.append(assetForm(addHost, null, rich));
    }, "link link--accent")));
  slot.append(addHost);
  if (!active.length) {
    slot.append(notice("No balances tracked — add miles, PlusPoints, or credits to see position."));
  } else {
    const balGrid = el("div", { class: "grid", style: "margin-bottom:8px" });
    active.forEach((asset) => balGrid.append(balanceCard(asset, rich)));
    slot.append(balGrid);
  }

  /* -- collapsible sections --------------------------------------------- */
  slot.append(collapsibleSection(`Cards · ${plural((summary.cards || []).length, "card")} · fees vs credits`,
    (body) => body.append(cardsSection(summary.cards || [], rich)),
    (summary.cards || []).length > 0));
  slot.append(collapsibleSection("Redemptions · median cpp per program",
    (body) => body.append(redemptionsSection(summary.redemptions || [], summary.redemption_statistics || {}, rich)),
    false));
  slot.append(collapsibleSection("Transfer coverage · can my points reach a program?",
    (body) => body.append(transferSection()), false));

  /* -- at-a-glance rail --------------------------------------------------- */
  const netGlance = summary.net_position;
  const valued = (netGlance?.programs || []).length;
  const atRisk = netGlance ? Number(netGlance.at_risk_90_days_usd) : null;
  rail.append(el("div", { class: "rr-card" },
    el("h4", {}, "At a glance"),
    el("div", { class: "rr-stat" }, el("span", { class: "l" }, "Total value"),
      el("span", { class: valued ? "n" : "n state-absent" }, valued ? money(netGlance.total_value_usd) : EMDASH)),
    el("div", { class: "rr-stat" }, el("span", { class: "l" }, "At risk 90d"),
      el("span", { class: `n${atRisk > 0 ? " c-neg" : ""}${valued ? "" : " state-absent"}` },
        valued ? money(atRisk || 0) : EMDASH)),
    el("div", { class: "rr-stat" }, el("span", { class: "l" }, "Balances tracked"),
      el("span", { class: "n" }, number(active.length))),
    el("div", { class: "rr-stat" }, el("span", { class: "l" }, "Programs valued"),
      el("span", { class: valued ? "n" : "n state-absent" }, valued ? number(valued) : EMDASH)),
    status?.target
      ? el("div", { class: "rr-stat" }, el("span", { class: "l" }, `Path ${status.surfaced_path || "B"} gap`),
        el("span", { class: "n", style: "color:var(--primary)" }, number(status.surfaced_pqp_gap)))
      : null));

  const soonest = active.find((a) => a.expires_on);
  rail.append(el("button", {
    class: "rr-card rr-card--link", type: "button",
    onclick: () => soonest ? openBalanceSlideOut(soonest, rich) : null,
    disabled: !soonest,
  },
  el("h4", {}, "Next expiry"),
  soonest
    ? el("div", { style: "text-align:left" },
      el("div", { class: "cell-v", style: "margin-bottom:6px" }, soonest.label),
      el("div", { class: "row", style: "gap:8px" },
        chip(daysUntil(soonest.expires_on) < 30 ? "neg" : daysUntil(soonest.expires_on) < 90 ? "warn" : "dim",
          `expires ${fmtDate(soonest.expires_on)}`),
        el("span", { class: "mono text-dim t-caption" }, plural(daysUntil(soonest.expires_on), "day"))))
    : el("div", { class: "t-caption text-dim", style: "text-align:left" },
      el("span", { class: "state-absent mono" }, EMDASH), " nothing tracked has an expiry date.")));

  const medians = Object.entries(summary.redemption_statistics || {})
    .filter(([, info]) => info.median_available)
    .sort((a, b) => b[1].median_cpp - a[1].median_cpp)
    .slice(0, 3);
  rail.append(el("button", { class: "rr-card rr-card--link", type: "button",
    onclick: () => openCppInfo() },
  el("h4", {}, "Your cpp medians"),
  el("div", { style: "text-align:left;display:flex;flex-direction:column;gap:8px" },
    medians.length
      ? medians.map(([program, info]) => el("div", { class: "rr-stat", style: "padding:4px 0;border:none" },
        el("span", { class: "l" }, program),
        el("span", { class: "n" }, `${number(info.median_cpp, 2)} cpp`)))
      : el("div", { class: "t-caption text-dim" },
        "Log 3+ redemptions with cash alternatives to earn a personal median. Until then the generic ",
        el("span", { class: "mono" }, "1.5cpp"), " floor applies."))));
}

function collapsibleSection(labelText, build, open = false) {
  const host = el("div", { hidden: !open });
  const head = el("button", {
    class: "collapse-head", type: "button", "aria-expanded": String(open),
    onclick: () => {
      host.hidden = !host.hidden;
      head.setAttribute("aria-expanded", String(!host.hidden));
      head.firstChild.textContent = host.hidden ? "▸" : "▾";
    },
  }, el("span", {}, open ? "▾" : "▸"), ` ${labelText}`);
  build(host);
  return el("div", {}, head, host);
}

function balanceCard(asset, rich) {
  const bucket = asset.expiry_state || asset.expiry_bucket || "normal";
  const tone = bucket === "critical" || bucket === "expired" ? "neg"
    : bucket === "warning" ? "warn" : null;
  const history = asset.sparkline || asset.history || [];
  const values = history.map((p) => Number(p.amount)).filter(Number.isFinite);
  const cppLine = asset.value_usd !== undefined && asset.value_usd !== null
    ? `~${money(asset.value_usd)}` : null;
  return el("button", {
    class: "balcard span-6",
    type: "button",
    onclick: () => openBalanceSlideOut(asset, rich),
  },
  el("div", { style: "display:flex;align-items:flex-start;justify-content:space-between;gap:10px" },
    el("div", {},
      el("div", { class: "cell-k" }, asset.label),
      el("div", { class: "tile-num tile-num--sm" }, number(asset.amount, 2)),
      el("div", { class: "t-caption text-dim" },
        [asset.program_code || asset.program || asset.kind, cppLine].filter(Boolean).join(" · ")),
      values.length >= 3 ? el("div", { style: "margin-top:8px" }, sparklineSvg(values.slice(-12), { tone: "info", width: 120, height: 24 })) : null),
    el("div", { style: "text-align:right;display:flex;flex-direction:column;gap:6px;align-items:flex-end" },
      asset.expires_on
        ? chip(tone || "dim", `expires ${fmtDate(asset.expires_on)}`)
        : chip("dim", "no expiry"),
      asset.non_replenishable ? chip("warn", "idle") : null)));
}

function openBalanceSlideOut(asset, rich) {
  openSlideOut(asset.label, (body) => {
    body.append(el("div", { class: "drawer-section" },
      el("div", { class: "kv" },
        kvRow("Balance", `${number(asset.amount, 2)} ${asset.unit || ""}`),
        kvRow("Program", asset.program_code || asset.program || asset.kind),
        kvRow("Expires", asset.expires_on
          ? `${fmtDate(asset.expires_on)} · ${plural(asset.days_to_expiry ?? asset.days_left ?? daysUntil(asset.expires_on), "day")}`
          : "no expiry recorded"),
        rich && Number(asset.burn_rate_monthly) > 0
          ? kvRow("Burn rate", `${number(asset.burn_rate_monthly, 1)}/mo`) : null,
        rich && asset.runway_months !== null && asset.runway_months !== undefined
          ? kvRow("Runway", `${number(asset.runway_months, 1)} months`) : null)));
    const editHost = el("div", { class: "drawer-section" });
    body.append(el("div", { class: "drawer-section row" },
      button("Adjust balance", { small: true, onclick: () => {
        editHost.querySelector(".form-panel")?.remove();
        editHost.append(adjustmentForm(editHost, asset, rich));
      } }),
      button("Edit", { small: true, onclick: () => {
        editHost.querySelector(".form-panel")?.remove();
        editHost.append(assetForm(editHost, asset, rich));
      } }),
      button("Delete", { variant: "danger", small: true, onclick: () => {
        inlineConfirm(editHost, `Delete ${asset.label} and its history?`, async () => {
          await api(`${rich ? "/api/wallet/assets" : "/api/assets"}/${asset.id}`, { method: "DELETE" });
          closeDrawer(false);
          render();
        });
      } })), editHost);
  }, { sub: "balance detail" });
}

function openStatusSlideOut(status) {
  openSlideOut("Requalification", (body) => {
    const target = status.target || {};
    body.append(el("div", { class: "drawer-section" },
      el("div", { class: "kv" },
        kvRow("Target", `${target.program || "united"} · ${target.tier || "1K"} · ${target.qualification_year || ""}`),
        kvRow("Path A", `${number(target.pqp_required)} PQP + ${number(target.pqf_required)} PQF`),
        kvRow("Path B", `${number(target.pqp_only_required)} PQP only`),
        kvRow("Current", `${number(status.current_pqp)} PQP · ${number(status.current_pqf)} PQF`),
        kvRow("Surfaced path", status.surfaced_path || "B"),
        kvRow("Projection", `${number(status.projected?.estimated_pqp)} PQP booked`))),
    status.reason ? notice(status.reason, "warn") : null,
    el("div", { class: "drawer-section" },
      button("Edit targets in Settings", { small: true, onclick: () => { closeDrawer(false); setView("settings"); } })));
  });
}

function assetForm(host, existing = null, rich = true) {
  const program = el("input", { class: "input input--narrow", value: existing?.program_code || existing?.program || "", placeholder: "united" });
  const kind = el("select", { class: "input" },
    ["miles", "points", "pluspoints", "ffc", "etc", "pqp", "pqf", "cash"].map((value) =>
      el("option", { value, selected: existing?.kind === value }, value)));
  const labelInput = el("input", { class: "input input--wide", value: existing?.label || "", placeholder: "MileagePlus" });
  const amount = el("input", { class: "input input--narrow", type: "number", min: "0", step: "0.01", value: existing?.amount ?? "", placeholder: "60000" });
  const unit = el("input", { class: "input input--narrow", value: existing?.unit || "points", placeholder: "points" });
  const expiry = el("input", { class: "input input--date", type: "date", value: existing?.expires_on || "" });
  const form = el("div", { class: "form-panel" },
    el("div", { class: "row row--end" },
      field("Program", program), field("Kind", kind), field("Label", labelInput, true),
      field("Amount", amount), field("Unit", unit), field("Expires", expiry)),
    el("div", { class: "row" },
      button(existing ? "Save" : "Add balance", { variant: "primary", small: true, onclick: async () => {
        if (!labelInput.value.trim() || amount.value === "" || !program.value.trim()) {
          inlineError(form, "Program, label, and amount are required.");
          return;
        }
        const body = {
          program_code: program.value.trim().toLowerCase(),
          program: program.value.trim().toLowerCase(),
          kind: kind.value,
          label: labelInput.value.trim(),
          amount: Number(amount.value),
          unit: unit.value.trim() || "points",
          expires_on: expiry.value || null,
          reason: "manual",
        };
        try {
          const base = rich ? "/api/wallet/assets" : "/api/assets";
          if (existing) await request(`${base}/${existing.id}`, body, "PATCH");
          else await request(base, body);
          closeDrawer(false);
          render();
        } catch (error) { inlineError(form, error); }
      } }),
      button("Cancel", { variant: "quiet", small: true, onclick: () => form.remove() })));
  return form;
}

function adjustmentForm(host, asset, rich) {
  const amount = el("input", { class: "input input--narrow", type: "number", step: "0.01", value: asset.amount });
  const reason = el("select", { class: "input" },
    ["manual", "earn", "redemption", "transfer_in", "transfer_out", "expiry"].map((value) => el("option", { value }, value)));
  const form = el("div", { class: "form-panel" },
    el("div", { class: "row row--end" }, field("New balance", amount), field("Reason", reason),
      button("Record", { variant: "primary", small: true, onclick: async () => {
        try {
          if (rich) await request(`/api/wallet/assets/${asset.id}/adjustments`, { amount: Number(amount.value), reason: reason.value });
          else await request(`/api/assets/${asset.id}`, { ...asset, amount: Number(amount.value) }, "PATCH");
          closeDrawer(false);
          render();
        } catch (error) { inlineError(form, error); }
      } })));
  return form;
}

function cardsSection(cards, rich) {
  const wrap = el("div", { style: "padding:8px 0 16px" });
  if (!rich) { wrap.append(notice("No cards recorded.")); return wrap; }
  const formHost = el("div");
  wrap.append(formHost, el("div", { style: "margin-bottom:10px" },
    button("Add card", { small: true, onclick: () => cardForm(formHost) })));
  if (!cards.length) {
    wrap.append(notice("No cards recorded — track annual fees against credits used."));
    return wrap;
  }
  cards.forEach((card) => {
    const body = el("div", { class: "tile", style: "margin-bottom:10px" },
      el("div", { class: "row row--between" },
        el("div", {},
          el("div", { class: "cell-v" }, `${card.issuer} · ${card.name}`),
          el("div", { class: "t-caption text-dim" },
            `${money(card.annual_fee || 0)} fee · ${money(card.credits_used_trailing_12m || 0)} credits used · ${money(card.net_annual_cost || 0)} net`)),
        el("div", { class: "row" },
          card.renewal_alert ? chip("warn", `renews ${fmtDate(card.next_renewal)}`) : null,
          link("edit", () => cardForm(body, card)),
          link("delete", () => inlineConfirm(body, `Delete ${card.name}?`, async () => {
            await api(`/api/wallet/cards/${card.id}`, { method: "DELETE" });
            render();
          }), "link link--neg"))));
    wrap.append(body);
  });
  return wrap;
}

function cardForm(host, existing = null) {
  host.querySelector(".form-panel")?.remove();
  const issuer = el("input", { class: "input input--narrow", value: existing?.issuer || "", placeholder: "Chase" });
  const name = el("input", { class: "input input--wide", value: existing?.name || "", placeholder: "Sapphire Reserve" });
  const fee = el("input", { class: "input input--narrow", type: "number", min: "0", value: existing?.annual_fee ?? "", placeholder: "550" });
  const renews = el("input", { class: "input input--date", type: "date", value: existing?.renews_on || "" });
  const form = el("div", { class: "form-panel" },
    el("div", { class: "row row--end" },
      field("Issuer", issuer), field("Card", name, true), field("Annual fee", fee), field("Renews", renews)),
    el("div", { class: "row" },
      button(existing ? "Save card" : "Add card", { variant: "primary", small: true, onclick: async () => {
        if (!issuer.value.trim() || !name.value.trim()) {
          inlineError(form, "Issuer and card name are required.");
          return;
        }
        const body = {
          issuer: issuer.value.trim(), name: name.value.trim(),
          annual_fee: fee.value === "" ? null : Number(fee.value),
          renews_on: renews.value || null,
          status: existing?.status || "open",
        };
        try {
          if (existing) await request(`/api/wallet/cards/${existing.id}`, body, "PATCH");
          else await request("/api/wallet/cards", body);
          render();
        } catch (error) { inlineError(form, error); }
      } }),
      button("Cancel", { variant: "quiet", small: true, onclick: () => form.remove() })));
  host.append(form);
}

function redemptionsSection(redemptions, statistics, rich) {
  const wrap = el("div", { style: "padding:8px 0 16px" });
  if (!rich) { wrap.append(notice("No redemptions recorded.")); return wrap; }
  const statRows = Object.entries(statistics || {});
  if (statRows.length) {
    wrap.append(el("div", { class: "kv", style: "margin-bottom:12px" }, statRows.map(([program, info]) =>
      kvRow(program, info.median_available
        ? `${number(info.median_cpp, 2)} cpp median · ${plural(info.known_cpp_count, "redemption")} · ${money(info.lifetime_value_extracted)} extracted`
        : `${plural(info.count, "redemption")} · need 3 with cash alternatives for a median`))));
  }
  if (!redemptions.length) {
    wrap.append(notice("No redemptions logged — log them to earn a personal cpp median."));
  } else {
    redemptions.slice(0, 20).forEach((r) => {
      wrap.append(el("div", { class: "kv-row" },
        el("span", { class: "k" }, `${fmtDate(r.redeemed_on)} · ${r.description}`),
        el("span", { class: "v" },
          `${compactMiles(r.miles_spent)} mi`,
          r.cpp !== null && r.cpp !== undefined
            ? el("span", { class: Number(r.cpp) >= 1.5 ? " c-pos" : " c-neg" }, ` · ${number(r.cpp, 2)} cpp`)
            : el("span", { class: "state-absent" }, ` · ${EMDASH}`))));
    });
  }
  return wrap;
}

function transferSection() {
  const wrap = el("div", { style: "padding:8px 0 16px" });
  const target = el("input", { class: "input input--narrow", placeholder: "aeroplan" });
  const amount = el("input", { class: "input input--narrow", type: "number", min: "1", placeholder: "75000" });
  const result = el("div");
  wrap.append(el("div", { class: "row row--end", style: "margin-bottom:10px" },
    field("Target program", target), field("Miles needed", amount),
    button("Resolve paths", { variant: "primary", small: true, onclick: async () => {
      if (!target.value.trim() || !(Number(amount.value) > 0)) {
        inlineError(result, "Target program and miles needed are required.");
        return;
      }
      clear(result).append(el("span", { class: "skel skel--line" }));
      try {
        const data = await api(`/api/wallet/transfer-paths?target_program=${encodeURIComponent(target.value.trim())}&amount=${encodeURIComponent(amount.value)}`);
        clear(result).append(
          notice(`${data.status} · ${compactMiles(data.amount)} ${data.target_program}`,
            data.status === "short" ? "warn" : "pos"),
          el("div", { class: "kv" }, (data.paths || []).map((path) => kvRow(
            path.kind === "direct" ? data.target_program : `${path.from_program} → ${path.to_program}`,
            path.covered ? "covered" : `short ${number(path.source_shortfall ?? path.shortfall)}`))));
      } catch (error) { clear(result); inlineError(result, error); }
    } })), result);
  return wrap;
}

/* ================================================================= SETTINGS
   A full page: Integrations (both keys), Ingest, Status target, Display,
   Data. */

async function renderSettings(root, token) {
  const page = el("div", { class: "page page--two-col" });
  root.append(page);
  page.append(el("div", { class: "page-head" },
    el("div", {}, el("h1", {}, "Settings"),
      el("div", { class: "sub" }, "Integrations, ingest, and display"))));
  const slot = el("div", {}, el("span", { class: "skel skel--tile" }));
  const right = el("div");
  page.append(slot, right);

  const [settings, snapshots, stats, walletStatus, awardStatus, serpStatus, display] = await Promise.all([
    api("/api/settings"),
    api("/api/snapshots"),
    api("/api/db-stats"),
    apiOptional("/api/wallet/status").catch(() => null),
    apiOptional("/api/awards/status").catch(() => null),
    apiOptional("/api/serp/status").catch(() => null),
    apiOptional("/api/display").catch(() => null),
  ]);
  if (token !== state.renderToken) return;
  clear(slot);

  /* -- Integrations: the two key fields, visually identical -------------- */
  const integrations = el("div", { class: "tile", style: "margin-bottom:16px" });
  integrations.append(
    keyFieldRow({
      label: "Seats.aero key",
      configured: Boolean(settings.seatsaero_enabled),
      envOverride: Boolean(settings.seatsaero_env_override),
      envVar: "CLEARED_SEATSAERO_KEY",
      hint: settings.seatsaero_key_hint || settings.api_key_hint || "",
      extra: awardStatus && valueOf(awardStatus, "quota_remaining", "remaining") !== null
        ? `quota ${number(valueOf(awardStatus, "quota_remaining", "remaining"))} today`
          + (awardStatus.observed_at ? ` · as of ${ago(awardStatus.observed_at)} ago` : "")
        : null,
      save: (value) => request("/api/awards/key", { api_key: value }, "PUT"),
    }),
    el("div", { style: "height:16px" }),
    keyFieldRow({
      label: "SerpApi key",
      configured: Boolean(settings.serpapi_enabled),
      envOverride: Boolean(settings.serpapi_env_override),
      envVar: "CLEARED_SERPAPI_KEY",
      hint: settings.serpapi_key_hint || "",
      extra: serpStatus && !serpStatus.enabled ? "cash, deals, and live autocomplete are dormant" : null,
      save: (value) => request("/api/serp/key", { api_key: value }, "PUT"),
    }));
  slot.append(section("Integrations", integrations));

  /* -- Ingest ------------------------------------------------------------ */
  const snaps = snapshots.snapshots || [];
  const last = snaps[0];
  const ingest = el("div", { class: "tile", style: "margin-bottom:16px" });
  const watchDirInput = el("input", { class: "input", value: settings.watch_dir || "" });
  const folderResult = el("div");
  const scanResult = el("div");        /* gets margin only when populated */
  const historyHost = el("div");
  const showScanResult = (node) => {
    scanResult.style.marginTop = "12px";
    clear(scanResult).append(node);
  };

  const paintHistory = (rows) => {
    clear(historyHost);
    if (!rows.length) {
      historyHost.append(el("div", { class: "hint", style: "margin-top:12px" }, "No ingest events yet."));
      return;
    }
    const newest = rows[0];
    historyHost.append(
      el("div", { class: "hint", style: "margin-top:12px" },
        `Last updated ${ago(newest.ingested_at)} ago · ${plural(newest.file_count, "file")} · ${number(newest.row_count)} rows added`),
      el("div", { class: "kv", style: "margin-top:6px" },
        rows.slice(0, 6).map((s) => kvRow(
          `${fmtStamp(s.ingested_at)} · ${plural(s.file_count, "file")}`,
          `+${number(s.row_count)} rows${s.skipped_count ? ` · ${number(s.skipped_count)} skipped` : ""}`))),
      rows.length > 6 ? el("div", { class: "hint", style: "margin-top:6px" },
        `${plural(rows.length, "ingest")} recorded · showing latest 6`) : null);
  };
  paintHistory(snaps);

  const scanBtn = button("Scan now", { small: true, disabled: state.ingesting, onclick: async () => {
    if (state.ingesting) return;
    state.ingesting = true;
    scanBtn.disabled = true;
    scanBtn.textContent = "Scanning…";
    renderHeader();
    clear(scanResult);
    scanResult.style.marginTop = "0";
    try {
      const result = await request("/api/ingest/scan");
      if (result?.snapshot_ids?.length) {
        showScanResult(notice(
          `Ingested ${plural(result.files, "file")} · ${number(result.rows)} rows added`
          + (result.skipped ? ` · ${number(result.skipped)} rows skipped` : ""), "pos"));
      } else {
        showScanResult(notice(result?.message || "Nothing new to ingest.", ""));
      }
      announce(result?.message || "Scan complete.");
      const refreshed = await api("/api/snapshots");
      paintHistory(refreshed.snapshots || []);
    } catch (error) {
      scanResult.style.marginTop = "12px";
      inlineError(scanResult, error);
    } finally {
      state.ingesting = false;
      scanBtn.disabled = false;
      scanBtn.textContent = "Scan now";
      await pollHealth();
    }
  } });

  append(ingest, [
    el("div", { class: "row row--between" },
      el("div", {},
        el("div", { class: "cell-k" }, "Watch folder"),
        el("div", { class: "cell-v mono" }, settings.resolved_watch_dir || EMDASH)),
      el("div", { class: "row" },
        scanBtn,
        button("Change folder", { small: true, variant: "quiet", onclick: () => {
          ingest.querySelector(".form-panel")?.remove();
          ingest.append(el("div", { class: "form-panel" },
            el("div", { class: "row row--end" },
              field("Folder", watchDirInput, true),
              button("Validate and save", { variant: "primary", small: true, onclick: async () => {
                try {
                  const saved = await request("/api/settings", { watch_dir: watchDirInput.value.trim() });
                  clear(folderResult).append(notice(`Watching ${saved.resolved_watch_dir}`, "pos"));
                  await pollHealth();
                } catch (error) { inlineError(folderResult, error); }
              } })), folderResult));
        } }))),
    scanResult,
    historyHost,
    settings.env_override ? el("div", { class: "hint", style: "margin-top:6px" }, "CLEARED_WATCH_DIR overrides the saved folder.") : null,
  ]);
  slot.append(section("Ingest", ingest));

  /* -- Status target ----------------------------------------------------- */
  const target = walletStatus?.target || {};
  const pathA = el("input", { class: "input mono", value: target.pqp_required !== undefined && target.pqf_required !== undefined ? `${target.pqp_required} + ${target.pqf_required}` : "", placeholder: "22000 + 60" });
  const pathB = el("input", { class: "input mono", value: target.pqp_only_required ?? "", placeholder: "28000" });
  const year = el("input", { class: "input mono", value: target.qualification_year ?? "", placeholder: "2026" });
  const currentPqp = el("input", { class: "input mono", value: walletStatus?.current_pqp ?? "", placeholder: "0" });
  const currentPqf = el("input", { class: "input mono", value: walletStatus?.current_pqf ?? "", placeholder: "7" });
  const statusResult = el("div");
  right.append(section("Status target", el("div", { class: "tile" },
    el("div", { style: "display:flex;gap:20px;flex-wrap:wrap" },
      el("div", { class: "field", style: "flex:1;min-width:140px" }, el("span", { class: "label" }, "Path A · PQP + PQF"), pathA),
      el("div", { class: "field", style: "flex:1;min-width:140px" }, el("span", { class: "label" }, "Path B · PQP"), pathB),
      el("div", { class: "field", style: "flex:1;min-width:100px" }, el("span", { class: "label" }, "Year"), year),
      el("div", { class: "field", style: "flex:1;min-width:100px" }, el("span", { class: "label" }, "Current PQP"), currentPqp),
      el("div", { class: "field", style: "flex:1;min-width:100px" }, el("span", { class: "label" }, "Current PQF"), currentPqf)),
    el("div", { class: "row", style: "margin-top:12px" },
      button("Save target", { variant: "primary", small: true, onclick: async () => {
        const [pqpA, pqfA] = pathA.value.split("+").map((v) => Number.parseInt(v.trim(), 10));
        try {
          await requestFirst(["/api/wallet/status", "/api/status-target"], {
            program: "united", tier: target.tier || "1K",
            qualification_year: Number.parseInt(year.value, 10) || null,
            pqp_required: pqpA || null, pqf_required: pqfA || null,
            pqp_only_required: Number.parseInt(pathB.value, 10) || null,
            current_pqp: Number.parseInt(currentPqp.value, 10) || null,
            current_pqf: Number.parseInt(currentPqf.value, 10) || null,
          }, walletStatus?.target ? "PUT" : "POST");
          clear(statusResult).append(notice("Status target saved.", "pos"));
        } catch (error) { inlineError(statusResult, error); }
      } })), statusResult)));

  /* -- Award programs: enabled sources + the daily quota meter ----------- */
  const sources = settings.enabled_sources || [];
  const quota = awardStatus?.quota;
  const quotaPct = quota?.limit ? Math.min(100, Math.round(100 * quota.used / quota.limit)) : 0;
  const shown = sources.slice(0, 7);
  const moreCount = sources.length - shown.length;
  const moreChip = moreCount > 0
    ? el("button", { class: "chip chip-dim chip--btn", type: "button" }, `+${moreCount}`)
    : null;
  if (moreChip) {
    moreChip.onclick = () => openPopover(moreChip, (pop) => {
      pop.append(el("h4", { class: "sync-pop-h4" }, `All ${sources.length} enabled programs`),
        el("div", { style: "display:flex;gap:6px;flex-wrap:wrap;max-width:320px;padding:4px" },
          sources.map((code) => chip("in", code))));
    });
  }
  right.append(section("Award programs", el("div", { class: "tile" },
    el("div", { class: "cell-k", style: "margin-bottom:10px" },
      awardStatus?.enabled === false
        ? "Dormant — no Seats.aero key"
        : `Enabled · ${number(sources.length)} of ${number(sources.length)}`),
    el("div", { style: "display:flex;gap:6px;flex-wrap:wrap" },
      shown.map((code) => chip("in", code)), moreChip),
    quota
      ? el("div", { style: "margin-top:14px" },
        el("div", { class: "row row--between", style: "font:var(--t-caption)" },
          el("span", { class: "text-dim" }, "Daily quota"),
          el("span", { class: `mono ${quotaPct >= 85 ? "c-neg" : quotaPct >= 60 ? "c-warn" : "text-hi"}` },
            `${number(quota.used)} / ${number(quota.limit)} used`)),
        el("div", {
          class: "meter", role: "meter", "aria-label": "Daily award quota used",
          "aria-valuenow": String(quota.used), "aria-valuemin": "0", "aria-valuemax": String(quota.limit),
        }, el("i", {
          class: quotaPct >= 85 ? "meter--neg" : quotaPct >= 60 ? "meter--warn" : "",
          style: `width:${quotaPct}%`,
        })),
        el("div", { class: "hint", style: "margin-top:6px" },
          quota.observed_at
            ? `as of ${ago(quota.observed_at)} ago`
            : "no provider response observed yet"),
        quota.backoff_until ? el("div", { class: "hint", style: "margin-top:6px" },
          `backing off until ${quota.backoff_until}`) : null)
      : el("div", { class: "hint", style: "margin-top:12px" }, `Daily quota · ${EMDASH} (client not initialised)`),
    el("div", { class: "hint", style: "margin-top:10px" },
      "Program list is settings.toml [seatsaero].sources — nightly sweeps honour it."))));

  /* -- Display ----------------------------------------------------------- */
  const fresh = el("input", { class: "input input--narrow mono", type: "number", min: "1", max: "720", value: settings.fresh_hours ?? 24 });
  const density = el("select", { class: "input" },
    ["comfortable", "compact"].map((value) =>
      el("option", { value, selected: (settings.density || "comfortable") === value }, value)));
  let cppBonus = display?.cpp_shows_bonus === true;   /* default OFF = raw cpp */
  const cppToggle = el("button", {
    class: "chip chip--btn", type: "button", role: "switch",
    "aria-checked": String(cppBonus), "aria-label": "cpp shows transfer bonuses",
  });
  const paintToggle = () => {
    cppToggle.className = `chip chip--btn ${cppBonus ? "chip-pos" : "chip-dim"}`;
    cppToggle.textContent = cppBonus ? "on" : "off";
    cppToggle.setAttribute("aria-checked", String(cppBonus));
  };
  paintToggle();
  cppToggle.onclick = () => { cppBonus = !cppBonus; paintToggle(); };
  const displayResult = el("div");
  right.append(section("Display", el("div", { class: "tile" },
    el("div", { class: "row row--between", style: "margin-bottom:12px" },
      el("span", { class: "text-dim" }, "cpp shows transfer bonuses"), cppToggle),
    el("div", { class: "row row--between", style: "margin-bottom:14px" },
      el("span", { class: "text-dim" }, "Point valuation basis"),
      el("span", { class: "mono text-hi" },
        `${number(display?.valuation_default_cpp ?? 1.5, 1)}¢ default`,
        el("span", { class: "text-faint" }, " · settings.toml [valuation]"))),
    el("div", { class: "row row--end" },
      field("Fresh-only hours", fresh), field("Density", density),
      button("Apply", { small: true, onclick: async () => {
        try {
          await request("/api/settings", { fresh_hours: Number(fresh.value) || 24, density: density.value });
          await request("/api/display", { fresh_hours: Number(fresh.value) || 24, density: density.value, cpp_shows_bonus: cppBonus });
          clear(displayResult).append(notice("Display preferences saved.", "pos"));
        } catch (error) { inlineError(displayResult, error); }
      } })), displayResult)));

  /* -- Data -------------------------------------------------------------- */
  /* Every stats.storage size is in bytes, including the *_mib fields. */
  const dataStorage = stats.storage && typeof stats.storage === "object" ? stats.storage : {};
  const isByteCount = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0;
  const byteText = (value) => {
    if (!isByteCount(value)) return EMDASH;
    return value >= 1073741824
      ? `${number(value / 1073741824, 1)} GiB`
      : `${number(value / 1048576, 1)} MiB`;
  };
  const usageText = (used, limit) => {
    if (!isByteCount(limit) || limit === 0) return byteText(used);
    const percent = isByteCount(used) ? ` (${number((used / limit) * 100, 0)}%)` : "";
    return `${byteText(used)} of ${byteText(limit)}${percent}`;
  };
  const databaseUsed = isByteCount(dataStorage.database_used)
    ? dataStorage.database_used : stats.db_bytes;
  const freeText = isByteCount(dataStorage.free) && isByteCount(dataStorage.reserve_mib)
    ? `${byteText(dataStorage.free)} (${byteText(dataStorage.reserve_mib)} reserve)`
    : byteText(dataStorage.free);
  const storageHint = el("p", { class: "muted" });
  storageHint.textContent = "Limits are set in MiB under [storage] in the settings TOML: "
    + "database_mib, archive_mib and reserve_mib. Restart the app to apply changes.";
  const storageWarning = dataStorage.warning === true
    ? [notice("Storage is near a limit. Free up disk space if it is low, or raise the "
        + "relevant [storage] limit in the settings TOML and restart.", "warn")]
    : [];
  right.append(section("Data", el("div", { class: "tile" },
    ...storageWarning,
    el("div", { class: "kv" },
      kvRow("Observations", number(stats.observations)),
      kvRow("Snapshots", number(stats.snapshots)),
      kvRow("Database", usageText(databaseUsed, dataStorage.database_mib)),
      kvRow("Archive", usageText(dataStorage.archive, dataStorage.archive_mib)),
      kvRow("Write-ahead log", byteText(dataStorage.wal)),
      kvRow("Free space", freeText),
      kvRow("Reconciliation", last ? "run recorded" : EMDASH)),
    storageHint)));
}

/* One key row: field + status pill + save + clear. Mirrors for both keys. */
function keyFieldRow({ label, configured, envOverride, envVar, hint, extra, save }) {
  const input = el("input", {
    class: "input mono",
    type: "password",
    autocomplete: "off",
    placeholder: envOverride ? `set via ${envVar}` : (hint ? `saved · ${hint}` : "paste key…"),
    readonly: envOverride,
    "aria-label": label,
  });
  const status = envOverride
    ? chip("warn", "env override")
    : configured ? chip("pos", `● configured ${hint}`) : chip("dim", "not configured");
  const result = el("div", { style: "flex-basis:100%" });
  const saveBtn = button("Save", {
    variant: configured ? "secondary" : "primary", small: true,
    disabled: envOverride,
    onclick: async () => {
      const value = input.value.trim();
      if (!value) { inlineError(result, "Paste a key first."); return; }
      try {
        const saved = await save(value);
        input.value = "";
        clear(result).append(notice(saved.message || "Key saved.", saved.enabled === false ? "warn" : "pos"));
        setTimeout(() => setView("settings"), 600);
      } catch (error) { clear(result); inlineError(result, error); }
    },
  });
  const clearBtn = configured && !envOverride
    ? button("Clear", { variant: "quiet", small: true, onclick: () => {
      inlineConfirm(result.parentElement, `Clear the saved ${label}? Dependent features return to dormant.`, async () => {
        await save("");
        setView("settings");
      }, "Clear key");
    } })
    : null;
  return el("div", { style: "display:flex;gap:16px;align-items:flex-end;flex-wrap:wrap" },
    el("div", { class: "field", style: "flex:1;min-width:240px" },
      el("span", { class: "label" }, label), input),
    el("div", { style: "padding-bottom:9px" }, status),
    saveBtn, clearBtn,
    extra ? el("div", { class: "hint", style: "flex-basis:100%" }, extra) : null,
    envOverride ? el("div", { class: "hint", style: "flex-basis:100%" }, `set via ${envVar} — the environment wins over the saved file value`) : null,
    result);
}

/* ================================================================== EXPERT
   Raw inventory — reached only from Search. Unstyled tables, no scoping. */

async function renderExpert(root, token) {
  const page = el("div", { class: "page page--wide" });
  root.append(page);
  page.append(el("div", { class: "page-head" },
    el("div", {}, el("h1", {}, "Raw Inventory"),
      el("div", { class: "sub" }, "Unstyled tables · upgrade, award, cash")),
    link("← back to Search", () => setView("search"), "link link--accent")));
  page.append(el("div", { class: "expert-band" },
    el("span", { class: "tag" }, "Expert mode"),
    "Direct table access to every observation. No scoping, no default filters. Dollars in cash; award taxes converted from cents once at ingest; United-only for upgrade."));

  const tabs = el("div", { class: "tabs" });
  const host = el("div");
  page.append(tabs, host);
  const defs = [
    { id: "upg", label: "Upgrade (UA)", render: expertUpgrade },
    { id: "award", label: "Award", render: expertAward },
    { id: "cash", label: "Cash", render: expertCash },
  ];
  let active = "upg";
  const paint = async () => {
    clear(tabs);
    defs.forEach((def) => tabs.append(el("button", {
      class: `tab${active === def.id ? " tab--active" : ""}`,
      type: "button",
      onclick: () => { active = def.id; paint(); },
    }, def.label)));
    clear(host).append(el("span", { class: "skel skel--line" }));
    const def = defs.find((d) => d.id === active);
    const table = await def.render();
    if (token !== state.renderToken) return;
    clear(host).append(table);
  };
  paint();
}

function expertTable(headers, rows, note) {
  return el("div", {},
    el("div", { class: "hint", style: "margin-bottom:8px" }, note),
    el("div", { class: "table-scroll" },
      el("table", { class: "data" },
        el("thead", {}, el("tr", {}, headers.map((h) =>
          el("th", { class: h.num ? "num" : null }, h.label)))),
        el("tbody", {}, rows))));
}

async function expertUpgrade() {
  const data = await api("/api/observations?sort=-last_seen&page=1");
  const rows = (data.rows || []).slice(0, 200).map((r) => el("tr", {},
    el("td", {}, el("span", { class: "apt" }, r.flight_number)),
    el("td", {}, r.origin), el("td", {}, r.destination),
    el("td", {}, r.departure_date),
    el("td", {}, r.fare_class),
    el("td", { class: "num" }, r.seats === null || r.seats === undefined
      ? el("span", { class: "state-absent" }, EMDASH)
      : el("span", { class: r.seats === 0 ? "state-zero" : `c-${lower(r.fare_class)}` }, number(r.seats))),
    el("td", { class: "text-faint" }, r.last_seen_raw || ago(r.last_seen_at))));
  return expertTable(
    [{ label: "flight" }, { label: "orig" }, { label: "dest" }, { label: "date" },
      { label: "class" }, { label: "seats", num: true }, { label: "last_seen" }],
    rows, `${number(data.total)} observation rows · showing 200 newest`);
}

async function expertAward() {
  const data = await api("/api/expert/awards?limit=200");
  const rows = (data.rows || []).map((r) => el("tr", {},
    el("td", {}, r.source),
    el("td", {}, r.origin), el("td", {}, r.destination),
    el("td", {}, r.departure_date),
    el("td", {}, r.cabin),
    el("td", { class: "num" }, number(r.mileage_cost)),
    el("td", { class: "num" }, Number(r.taxes_known) === 1
      ? money(r.total_taxes, "USD", 2)
      : el("span", { class: "c-warn" }, "unknown")),
    el("td", { class: "num" }, r.remaining_seats === null || r.remaining_seats === undefined
      ? el("span", { class: "state-absent" }, EMDASH) : number(r.remaining_seats)),
    el("td", { class: "text-faint" }, ago(r.ingested_at))));
  return expertTable(
    [{ label: "program" }, { label: "orig" }, { label: "dest" }, { label: "date" },
      { label: "cabin" }, { label: "miles", num: true }, { label: "taxes", num: true },
      { label: "seats", num: true }, { label: "seen" }],
    rows, `${number(data.total)} award rows · showing ${Math.min(200, (data.rows || []).length)} · taxes in DOLLARS (converted once at ingest)`);
}

async function expertCash() {
  const data = await api("/api/expert/cash?limit=200");
  const rows = (data.rows || []).map((r) => el("tr", {},
    el("td", {}, r.origin), el("td", {}, r.destination),
    el("td", {}, r.departure_date),
    el("td", {}, r.cabin),
    el("td", { class: "num" }, r.price_usd === null
      ? el("span", { class: "state-absent" }, EMDASH) : money(r.price_usd, "USD", 2)),
    el("td", {}, r.price_level
      ? el("span", { class: r.price_level === "low" ? "c-pos" : r.price_level === "high" ? "c-warn" : "text-dim" }, r.price_level)
      : el("span", { class: "state-absent" }, EMDASH)),
    el("td", {}, r.booking_method || el("span", { class: "state-absent" }, EMDASH)),
    el("td", { class: "text-faint" }, ago(r.fetched_at))));
  return expertTable(
    [{ label: "orig" }, { label: "dest" }, { label: "date" }, { label: "cabin" },
      { label: "price", num: true }, { label: "level" }, { label: "method" }, { label: "fetched" }],
    rows, `${number(data.total)} cash rows · showing ${Math.min(200, (data.rows || []).length)} · prices in DOLLARS, verbatim from SerpApi`);
}

/* ----------------------------------------------------------------- boot */

function setupKeyboard() {
  document.addEventListener("keydown", (event) => {
    const tag = document.activeElement?.tagName || "";
    const typing = ["INPUT", "SELECT", "TEXTAREA"].includes(tag);
    if (event.key === "Escape") {
      if (typing) document.activeElement.blur();
      else { closeDrawer(); document.querySelector(".popover")?.remove(); }
      return;
    }
    if (typing || event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.key === "/") {
      event.preventDefault();
      document.querySelector(".input--header")?.focus();
    }
  });
}

async function boot() {
  const results = await Promise.allSettled([
    api("/api/fare-classes"),
    api("/api/revenue-classes"),
    api("/api/carriers"),
    api("/api/display"),
    api("/api/multicity-codes"),
    api("/api/serp/status"),
  ]);
  if (results[0].status === "fulfilled") {
    state.fareClasses = results[0].value;
    state.classOrder = Object.entries(state.fareClasses)
      .filter(([, info]) => Number.isFinite(info?.priority))
      .sort((a, b) => a[1].priority - b[1].priority)
      .map(([code]) => code);
  }
  if (!state.classOrder.length) state.classOrder = [...FARE_ORDER];
  if (results[1].status === "fulfilled") state.revenueClasses = results[1].value;
  if (results[2].status === "fulfilled") state.carriers = results[2].value;
  if (results[3].status === "fulfilled") state.display = results[3].value;
  if (results[4].status === "fulfilled") state.multicity = results[4].value.codes || {};
  if (results[5].status === "fulfilled") state.serpStatus = results[5].value;
  await pollHealth();
  renderNav();
  render();
  setupKeyboard();
  setInterval(pollHealth, 10000);
}

/* app.js loads FIRST (it defines the shared core the page scripts use);
   boot must not run until every page script has registered its renderer. */
if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => boot());
} else {
  boot();
}
