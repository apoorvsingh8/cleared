"use strict";
/* Search — Bundle 1 rebuild. Three tabs: Route (the 3-MODE search),
   Upgrades (United-only PZ/PN/RN inventory), Discover (cheap destinations).
   Expert mode is reached only from the ⌥ View Raw Inventory link here.

   The MODE SELECTOR is the spine (PRD §2.1): Cash / Award / Both governs
   what the page leads with, how it ranks, and which API calls fire.
   - cash: ALL cash on the route (award-having or not); award section hides;
     cash calls only. Award badges on rows come from LOCAL data (0 calls).
   - award: ALL award space; each award shows its own flight's cash +
     a route best-cash REFERENCE (cached — no cash search fires).
   - both: everything, split anchor, both calls fire.

   Loaded before app.js; helpers (el, api, state, …) are globals resolved
   at call time. */

const AUTOCOMPLETE_CACHE = new Map();

function searchState() {
  if (!state.search) {
    state.search = {
      tab: "route", mode: "award",
      origin: "", originName: "", dest: "", destName: "",
      date: isoPlusDays(30), cabin: "business",
      results: null,
      /* QUERY-level controls only (PRD §2): route, date, cabin, mode live
         in their own fields; programs is the single extra query filter. */
      filters: { programs: [] },
      /* RESULT-level filters live in the results zone, applied instantly
         and locally — never an API call. */
      rf: defaultResultFilters("award"),
    };
  }
  if (!state.search.mode) state.search.mode = "award";
  if (!state.search.filters || !Array.isArray(state.search.filters.programs)) {
    state.search.filters = { programs: [] };
  }
  /* 2.1 D3: exclude_basic is QUERY state (it changes what the next search
     fetches), not a result filter. */
  if (state.search.filters.excludeBasic === undefined) {
    state.search.filters.excludeBasic = false;
  }
  if (!state.search.rf) state.search.rf = defaultResultFilters(state.search.mode);
  return state.search;
}

function defaultResultFilters(mode) {
  return {
    q: "", sort: mode === "cash" ? "cash" : "pts",
    stops: null, hasAward: false, hasUpg: false,
    exDelay: false, exOvernight: false,
    maxFees: null, maxPoints: null, maxCash: null,
    maxDuration: null, maxLayover: null, minSeats: 1,
    airline: "", aircraft: "", departWindow: "any", arriveWindow: "any",
    moreOpen: false,
  };
}

const SEARCH_PROGRAMS = ["united", "aeroplan", "lufthansa", "turkish", "singapore",
  "lifemiles", "aeromexico", "copa", "avianca", "eva", "ana", "asiana", "thai",
  "tap", "flyingblue", "virginatlantic", "alaska", "american", "delta",
  "emirates", "etihad", "qantas", "smiles", "velocity"];

const MODE_META = {
  award: {
    label: "Award", tone: "in",
    hint: "all award space · each shows its flight cash + route best-cash reference",
  },
  cash: {
    label: "Cash", tone: "rn",
    hint: "all cash on this route · every flight, award-having or not",
  },
  both: {
    label: "Both", tone: "warn",
    hint: "all cash AND all award · unified, split anchor",
  },
};

/* ------------------------------------------------------- airport picker */

/* Input + dropdown fed by /api/airports/suggest, with multi-city codes
   surfaced FIRST as distinct region chips (expansion shown inline + on
   hover). Selecting stores the IATA/code on input.dataset.iata. */
function airportInput(placeholder, initial = "", onPick = null) {
  const wrap = el("div", { class: "ac-wrap" });
  const input = el("input", {
    class: "input input--route",
    value: initial,
    placeholder,
    autocomplete: "off",
    spellcheck: "false",
    "aria-label": placeholder,
  });
  if (initial) input.dataset.iata = initial;
  const drop = el("div", { class: "ac-drop", hidden: true });
  wrap.append(input, drop);
  let timer = null;
  let token = 0;

  const pick = (iata, label, isRegion = false) => {
    input.dataset.iata = iata;
    if (isRegion) input.dataset.multicity = "1";
    else delete input.dataset.multicity;
    input.value = isRegion ? iata : `${iata} · ${label}`.slice(0, 34);
    drop.hidden = true;
    onPick?.(iata);
    input.dispatchEvent(new Event("change"));
  };

  async function fill(q) {
    const mine = ++token;
    let data = AUTOCOMPLETE_CACHE.get(q);
    if (!data) {
      try {
        data = await api(`/api/airports/suggest?q=${encodeURIComponent(q)}`);
        AUTOCOMPLETE_CACHE.set(q, data);
      } catch (_) {
        /* Transient failure: render nothing NOW but never cache it — a
           poisoned empty entry would kill this query's suggestions for
           the rest of the session (v1.5 acceptance finding). */
        data = { suggestions: [] };
      }
    }
    if (mine !== token || document.activeElement !== input) return;
    clear(drop);
    /* Server order IS the ranking (match quality, Bundle 5) — render as-is.
       Region entries interleave where their own match places them. */
    const suggestions = data.suggestions || [];
    if (!suggestions.length) { drop.hidden = true; return; }
    suggestions.slice(0, 8).forEach((sug) => {
      if (sug.type === "region") {
        const codes = sug.airports || [];
        drop.append(el("button", {
          class: "ac-item ac-item--region",
          type: "button",
          title: `${sug.code} = ${codes.join(" · ")}`,
          onclick: () => pick(sug.code, sug.name, true),
        },
        el("span", { class: "chip chip-region" }, sug.code),
        el("span", { class: "ac-name" }, `${sug.name} · ${plural(codes.length, "airport")}`),
        el("span", { class: "ac-dist" }, codes.slice(0, 3).join(" ") + (codes.length > 3 ? " …" : ""))));
        return;
      }
      (sug.airports || []).slice(0, 3).forEach((ap) => {
        drop.append(el("button", {
          class: "ac-item",
          type: "button",
          onclick: () => pick(ap.iata, sug.name || ap.name || ap.iata),
        },
        el("span", { class: "ac-iata" }, ap.iata),
        el("span", { class: "ac-name" }, ap.name || sug.name || ""),
        ap.distance
          ? el("span", { class: "ac-dist", title: data.anchor ? `from ${data.anchor}` : "" }, ap.distance)
          : null));
      });
    });
    drop.hidden = !drop.childElementCount;
  }

  input.addEventListener("input", () => {
    delete input.dataset.iata;
    delete input.dataset.multicity;
    const q = input.value.trim();
    clearTimeout(timer);
    if (q.length < 2) { drop.hidden = true; return; }
    const upper = q.toUpperCase();
    if (state.multicity?.[upper]) {
      input.dataset.iata = upper;
      input.dataset.multicity = "1";
    } else if (/^[A-Za-z]{3}$/.test(q)) {
      input.dataset.iata = upper;
    }
    timer = setTimeout(() => fill(q), 250);
  });
  input.addEventListener("blur", () => setTimeout(() => { drop.hidden = true; }, 150));
  input.addEventListener("focus", () => {
    if (drop.childElementCount) drop.hidden = false;
  });
  wrap.iata = () => input.dataset.iata
    || (/^[A-Za-z]{3,5}$/.test(input.value.trim()) ? input.value.trim().toUpperCase() : "");
  wrap.isMulticity = () => Boolean(
    input.dataset.multicity || state.multicity?.[wrap.iata()]);
  wrap.input = input;
  return wrap;
}

function expandCode(value) {
  const entry = state.multicity?.[String(value || "").toUpperCase()];
  return entry ? [...entry.airports] : [String(value || "").toUpperCase()];
}

/* ------------------------------------------------------------ page shell */

async function renderSearch(root, token) {
  const s = searchState();
  const page = el("div", { class: "page" });
  root.append(page);
  page.append(el("div", { class: "page-head" },
    el("div", {}, el("h1", {}, "Search"),
      el("div", { class: "sub" }, "What are you looking for?")),
    link("⌥ View Raw Inventory", () => setView("expert"), "link link--accent")));

  const tabs = el("div", { class: "tabs" });
  const host = el("div");
  page.append(tabs, host);
  const defs = [
    { id: "route", label: "Route" },
    { id: "upgrades", label: "Upgrades", badge: "UA" },
    { id: "discover", label: "Discover" },
  ];
  const paintTabs = () => {
    clear(tabs);
    defs.forEach((def) => tabs.append(el("button", {
      class: `tab${s.tab === def.id ? " tab--active" : ""}`,
      type: "button",
      onclick: () => { s.tab = def.id; paintTabs(); paintTab(); },
    }, def.label, def.badge ? el("span", { class: "badge" }, def.badge) : null)));
  };
  const paintTab = () => {
    clear(host);
    if (s.tab === "upgrades") renderUpgradesTab(host, token);
    else if (s.tab === "discover") renderDiscoverTab(host, token);
    else renderRouteTab(host, token);
  };
  paintTabs();
  paintTab();
}

/* ============================================================= ROUTE TAB */

function renderRouteTab(host, token) {
  const s = searchState();

  /* ------------------------------------- ① WHERE AND WHEN (shared kit)
     Same components as RouteMaxx 2.0: airportInput (click-to-resolve,
     metro chips), r2DatePicker, the r2-sect/r2-fld layout. A suggestion
     click always wins over the blur-driven change sync (the 1.0
     regression class — see routemaxx.js). */
  let pickedAt = 0;
  const resolvedCode = (wrap) => {
    const code = wrap.iata();
    if (!code) return null;
    return (/^[A-Z]{3}$/.test(code) || wrap.isMulticity()) ? code : null;
  };
  const syncEndpoint = (which, wrap) => {
    const code = resolvedCode(wrap);
    if (!code || code === s[which]) return;
    s[which] = code;
    const nameKey = which === "origin" ? "originName" : "destName";
    s[nameKey] = "";
    r2ResolveName(code).then((name) => {
      s[nameKey] = name;
      const sub = host.querySelector(`.sr-sub-${which}`);
      if (sub) sub.textContent = name || " ";
    });
    updateSummary();
  };
  const origin = airportInput("San Francisco or SFO…", s.origin, () => {
    pickedAt = Date.now(); syncEndpoint("origin", origin);
  });
  const dest = airportInput("Frankfurt or FRA…", s.dest, () => {
    pickedAt = Date.now(); syncEndpoint("dest", dest);
  });
  const deferToPick = (which, wrap) => () => setTimeout(() => {
    if (Date.now() - pickedAt > 400) syncEndpoint(which, wrap);
  }, 300);
  origin.input.addEventListener("change", deferToPick("origin", origin));
  dest.input.addEventListener("change", deferToPick("dest", dest));

  const cabinSelect = el("select", {
    class: "input", "aria-label": "Cabin",
    onchange: () => { s.cabin = cabinSelect.value; updateSummary(); },
  }, Object.entries(CABINS).map(([value, label]) =>
    el("option", { value, selected: s.cabin === value }, label)));

  const fld = (label, control, subText, subClass = "") => el("div", { class: "r2-fld" },
    el("div", { class: "k" }, label),
    el("div", { class: "ctl" }, control),
    el("div", { class: `sub ${subClass}` }, subText || " "));

  const sect1 = el("div", { class: "r2-sect r2-sect--primary" },
    el("div", { class: "r2-sh" },
      el("span", { class: "n" }, "1"), el("span", { class: "t" }, "Where and when"),
      el("button", {
        class: "link hint", type: "button", style: "margin-left:auto;text-transform:none",
        title: "Multi-city codes — EUR, TYO, QBA…",
        onclick: () => openMulticityInfo(),
      }, "ⓘ multi-city codes")),
    el("div", { class: "r2-qrow r2-qrow--sr" },
      fld("From", origin, s.originName, "sr-sub-origin"),
      el("div", { class: "r2-swapwrap" },
        el("div", { class: "k" }, " "),
        el("div", {
          class: "r2-swap", role: "button", tabindex: "0", title: "swap endpoints",
          onclick: () => {
            [s.origin, s.dest] = [s.dest, s.origin];
            [s.originName, s.destName] = [s.destName, s.originName];
            repaintBuilder();
          },
        }, "⇄")),
      fld("To", dest, s.destName, "sr-sub-dest"),
      fld("Date", r2DatePicker(s, () => { repaintBuilder(); }), "departure date"),
      fld("Cabin", cabinSelect, "applies to both currencies")));

  /* ------------------------------------- ② HOW TO PAY (mode = query) */
  const modeHint = el("span", { class: "mode-hint mono", id: "sr-modehint" });
  const modes = el("div", { class: "modes", role: "tablist" });
  const paintModes = () => {
    clear(modes);
    ["award", "cash", "both"].forEach((mode) => {
      const meta = MODE_META[mode];
      modes.append(el("button", {
        class: `mode mode--${mode}${s.mode === mode ? " mode--active" : ""}`,
        type: "button", role: "tab",
        "aria-selected": String(s.mode === mode),
        onclick: () => {
          s.mode = mode;
          paintModes();
          updateSummary();
          if (s.results) paintResults();
        },
      }, el("span", { class: "mode-dot", "aria-hidden": "true" }), meta.label));
    });
    modeHint.textContent = MODE_META[s.mode].hint;
  };
  paintModes();

  const programsPicker = multiSelect(SEARCH_PROGRAMS, s.filters.programs,
    (values) => { s.filters.programs = values; updateSummary(); });
  /* 2.1 D3: exclude_basic moved here from the result filters — it changes
     what the NEXT search fetches (its old local-filter half could never
     fire: fare_brand is NULL on every stored row). */
  const exBasicBox = el("input", { type: "checkbox", class: "sr-qcheck" });
  exBasicBox.checked = Boolean(s.filters.excludeBasic);
  exBasicBox.onchange = () => {
    s.filters.excludeBasic = exBasicBox.checked;
    updateSummary();
  };
  const sect2 = el("div", { class: "r2-sect" },
    el("div", { class: "r2-sh" },
      el("span", { class: "n" }, "2"), el("span", { class: "t" }, "How to pay"),
      el("span", { class: "hint" }, "this decides what the page leads with — and what gets queried")),
    el("div", { class: "sr-modes" }, modes, modeHint),
    el("div", { class: "sr-qfil" },
      el("div", { class: "sr-qf" },
        el("div", { class: "k" }, "Programs ", el("span", { class: "sr-qtag" }, "query")),
        programsPicker),
      el("div", { class: "sr-qf" },
        el("div", { class: "k" }, "Basic economy ", el("span", { class: "sr-qtag" }, "query")),
        el("label", {
          class: "sr-qbasic",
          title: "Asks Google to leave basic-economy fares out of the next cash search. Google honours it on US-domestic economy only; elsewhere it has no effect.",
        }, exBasicBox, " exclude from next search")),
      el("div", { class: "sr-qfnote" },
        "Only settings that change ", el("b", { class: "hi" }, "what gets fetched"),
        " live here. Everything else filters the results below, instantly and for free.")));

  /* ------------------------------------- GO BAR (button at the END) */
  const summary = el("div", { class: "summary mono" });
  const goBtn = el("button", {
    class: "r2-gobtn", type: "button", onclick: () => runSearch(),
  }, "Search →");
  const gobar = el("div", { class: "r2-gobar" }, summary, goBtn);
  const confirmHost = el("div");
  const results = el("div");
  host.append(sect1, sect2, gobar, confirmHost, results);

  function cashPairCount() {
    return expandCode(origin.iata() || s.origin).length
      * expandCode(dest.iata() || s.dest).length;
  }

  /* Go-bar summary = plain-language config + the exact calls this mode
     will fire (the spend line — runSearch fires exactly these). */
  let costToken = 0;
  async function updateSummary() {
    const o = origin.iata() || s.origin;
    const d = dest.iata() || s.dest;
    clear(summary);
    if (!o || !d) {
      summary.append(el("b", {}, "Pick a route"), " · ", r2DayLabel(s.date),
        ` ${s.date.slice(0, 4)} · ${CABINS[s.cabin] || s.cabin}`);
      return;
    }
    const pairs = cashPairCount();
    const multicity = origin.isMulticity() || dest.isMulticity()
      || Boolean(state.multicity?.[o]) || Boolean(state.multicity?.[d]);
    const cashEnabled = state.serpStatus?.enabled !== false;
    const cashText = cashEnabled ? plural(pairs, "cash call")
      : "0 cash (dormant — no SerpApi key)";
    const awardText = multicity ? "1 award call (code expands server-side)" : "1 award call";
    const spend = {
      award: `${awardText} · cash shown is cached reference`,
      cash: `${cashText} · no award search`,
      both: `${cashText} + ${awardText}`,
    }[s.mode];
    const progText = s.filters.programs.length
      ? plural(s.filters.programs.length, "program") : "all 24 programs";
    /* multi-city fan-out is never silent: name the expansion up front */
    const expansions = multicity && s.mode !== "award"
      ? [o, d].filter((code) => state.multicity?.[code])
        .map((code) => ` · ${code} = ${plural(expandCode(code).length, "airport")}`).join("")
      : "";
    summary.append(el("b", {}, `${o} → ${d}`),
      ` · ${r2DayLabel(s.date)} ${s.date.slice(0, 4)} · ${CABINS[s.cabin] || s.cabin}`,
      el("br", {}),
      el("span", { class: "faint" },
        `${s.mode} mode · ${progText} · ⚡ ${spend} · 0 upgrade (local)${expansions}`));
    const mine = ++costToken;
    try {
      const cost = await api(`/api/search/cost?origin=${expandCode(o)[0]}&dest=${expandCode(d)[0]}`);
      if (mine !== costToken || !cost.award_sources) return;
      const faint = summary.querySelector(".faint");
      if (faint && !s.filters.programs.length) {
        /* 2.1 F2: both denominators visible — N configured programs, of
           which M track this route (the rest are not_tracked for it). */
        const covered = cost.award_sources.length;
        const total = covered + (cost.not_tracked?.length || 0);
        faint.textContent = faint.textContent.replace(
          "all 24 programs",
          total > covered
            ? `${covered} of ${total} programs track this route`
            : `all ${covered} programs`);
      }
    } catch (_) { /* advisory only */ }
  }
  updateSummary();

  function repaintBuilder() {
    const parent = host;
    clear(parent);
    renderRouteTab(parent, token);
  }

  if (s.results) paintResults();
  else {
    results.append(el("div", { class: "empty-wrap" }, el("div", { class: "empty" },
      el("div", { class: "empty-line" },
        "Set the route, pick how to pay, hit Search. Every result filter lives with the results — free and instant."),
      el("div", { class: "t-caption text-faint", style: "margin-top:8px" },
        "The go bar shows the exact API calls before anything fires."))));
  }

  /* ------------------------------------------------------- run the mode */
  async function runSearch() {
    const o = origin.iata() || s.origin; const d = dest.iata() || s.dest;
    if (!o || !d || !s.date) {
      inlineError(confirmHost, "Origin, destination, and date are required.");
      return;
    }
    const multicity = origin.isMulticity() || dest.isMulticity();
    const pairs = cashPairCount();
    const cashEnabled = state.serpStatus?.enabled !== false;
    const firesCash = s.mode !== "award";
    /* 2.1 A4: the multi-city cash fan-out is NAMED, never gated — show
       the number and let it fire (warn, never block). */
    clear(confirmHost);
    if (firesCash && multicity && cashEnabled && pairs > 1) {
      const parts = [origin, dest].filter((w) => w.isMulticity())
        .map((w) => `${w.iata()} = ${plural(expandCode(w.iata()).length, "airport")}`);
      confirmHost.append(el("div", { class: "hint mono sr-fanout-note" },
        `⚡ ${parts.join(" · ")} · using ${pairs} cash calls (award stays 1 call).`));
    }
    Object.assign(s, { origin: o, dest: d, cabin: cabinSelect.value });
    s.multicity = multicity;
    s.expanded = { origin: expandCode(o), destination: expandCode(d) };
    clear(results).append(
      el("span", { class: "skel skel--tile" }),
      el("span", { class: "skel skel--line" }));

    const gathered = {
      mode: s.mode, cash: null, award: null, awardLocal: null,
      cashRef: null, upgrade: null, freshness: {},
      fired: { cash_calls: 0, award_calls: 0, upgrade_calls: 0 },
    };
    const oList = s.expanded.origin;
    const dList = s.expanded.destination;
    const jobs = [];

    /* Cash — fires in cash/both mode ONLY (one call per expanded pair). */
    if (s.mode !== "award") {
      jobs.push((async () => {
        if (!cashEnabled) {
          gathered.cash = { dormant: true, rows: [], message: "Cash search not configured — add a SerpApi key in Settings." };
          return;
        }
        const rows = [];
        let insights = null;
        let dormant = false;
        let message = null;
        await Promise.all(oList.flatMap((oneO) => dList.map(async (oneD) => {
          try {
            gathered.fired.cash_calls += 1;
            const data = await request("/api/cash/search", {
              origin: oneO, destination: oneD, date: s.date, cabin: s.cabin,
              exclude_basic: Boolean(s.filters.excludeBasic),
            });
            if (data.dormant) { dormant = true; message = data.message; return; }
            (data.rows || []).forEach((row) => rows.push({ ...row, origin: row.origin || oneO, destination: row.destination || oneD }));
            if (data.price_insights && (!insights || (data.price_insights.lowest_price || 1e9) < (insights.lowest_price || 1e9))) {
              insights = data.price_insights;
            }
          } catch (error) {
            message = error.message;
          }
        })));
        gathered.cash = { rows, price_insights: insights, dormant, message };
      })());
    }

    /* Award — fires in award/both mode ONLY. ONE call; a multi-city code
       passes straight through and Seats.aero expands it server-side. */
    if (s.mode !== "cash") {
      jobs.push(request("/api/awards/search", {
        origin: o, destination: d, date: s.date,
        cabins: cabinSelect.value === "premium_plus" ? "premium" : cabinSelect.value,
        sources: s.filters.programs.length ? s.filters.programs : null,
      }).then(async (data) => {
        gathered.fired.award_calls +=
          (data.enabled === false || data.status === "skipped") ? 0 : 1;
        gathered.award = data;
        /* multi-city read-back: pricing rows are stored per real airport
           pair — collect them across the expansion (local reads, 0 calls) */
        if (multicity) {
          const all = [];
          const allItins = [];
          await Promise.all(oList.flatMap((oneO) => dList.map(async (oneD) => {
            const local = await apiOptional(`/api/awards/pricing?date=${encodeURIComponent(s.date)}&origin=${oneO}&dest=${oneD}&cabin=${encodeURIComponent(s.cabin)}`).catch(() => null);
            (local?.rows || []).forEach((row) => all.push(row));
            (local?.itineraries || []).forEach((row) => allItins.push(row));
          })));
          sortAwards(all);
          gathered.award = { ...data, rows: all, itineraries: allItins };
        }
      }).catch((error) => {
        gathered.award = { rows: [], error: error.message,
                          status: "failed", status_reason: error.message };
      }));
    } else {
      /* cash mode: award badges on rows come from LOCAL data — 0 calls */
      jobs.push((async () => {
        const all = [];
        const allItins = [];
        await Promise.all(oList.flatMap((oneO) => dList.map(async (oneD) => {
          const local = await apiOptional(`/api/awards/pricing?date=${encodeURIComponent(s.date)}&origin=${oneO}&dest=${oneD}&cabin=${encodeURIComponent(s.cabin)}`).catch(() => null);
          (local?.rows || []).forEach((row) => all.push(row));
          (local?.itineraries || []).forEach((row) => allItins.push(row));
        })));
        sortAwards(all);
        gathered.awardLocal = { rows: all, itineraries: allItins };
      })());
    }

    /* Award mode: the cash shown is a CACHED REFERENCE — never a search. */
    if (s.mode === "award") {
      jobs.push(apiOptional(
        `/api/cash/reference?origin=${oList.join(",")}&dest=${dList.join(",")}&date=${encodeURIComponent(s.date)}&cabin=${encodeURIComponent(s.cabin)}`)
        .then((ref) => { gathered.cashRef = ref; }).catch(() => {}));
    }

    /* Upgrade — local read model, zero quota; expand locally. */
    jobs.push((async () => {
      const flights = [];
      let costs = {};
      let balance = null;
      await Promise.all(oList.flatMap((oneO) => dList.map(async (oneD) => {
        try {
          const data = await api(`/api/upgrade/route?origin=${oneO}&dest=${oneD}&date=${s.date}`);
          (data.flights || []).forEach((f) => flights.push(f));
          costs = { ...costs, ...(data.costs || {}) };
          if (data.pluspoints_balance !== undefined) balance = data.pluspoints_balance;
        } catch (_) { /* local axis is best-effort */ }
      })));
      gathered.upgrade = { flights, costs, pluspoints_balance: balance };
    })());

    /* Award freshness per row from the raw read model — local join. */
    if (s.mode !== "cash") {
      jobs.push((async () => {
        await Promise.all(oList.flatMap((oneO) => dList.map(async (oneD) => {
          const raw = await apiOptional(`/api/expert/awards?origin=${oneO}&dest=${oneD}&limit=500`).catch(() => null);
          (raw?.rows || []).forEach((row) => {
            gathered.freshness[`${row.source}|${row.departure_date}|${row.origin}|${row.destination}`] = row.ingested_at;
          });
        })));
      })());
    }

    await Promise.allSettled(jobs);
    if (token !== state.renderToken) return;
    s.results = { gathered, mode: s.mode, fetchedAt: new Date().toISOString() };
    /* fresh results → fresh exploration; result filters reset to the
       mode's default sort (they are post-search tools, not query state) */
    s.rf = defaultResultFilters(s.mode);
    paintResults();
  }

  /* --------------------------------------------------------- rendering */
  function paintResults() {
    clear(results);
    const gathered = s.results.gathered;
    if (s.results.mode !== s.mode) {
      results.append(notice(
        `These results were searched in ${s.results.mode} mode. ${MODE_META[s.mode].label} mode fires different calls — run the search again.`,
        "warn"));
    }
    results.append(searchResultsZone(s, gathered, () => paintResults()));
  }
}

/* ------------------------------------------------------- award ordering */

/* Client-side guarantee of the tiebreak (backend already orders this way):
   miles ascending, then fees ascending with unknown taxes LAST. */
function sortAwards(rows) {
  rows.sort((a, b) =>
    (a.mileage_cost || 1e12) - (b.mileage_cost || 1e12)
    || (Number(a.taxes_known) === 1 ? Number(a.total_taxes || 0) : 1e12)
       - (Number(b.taxes_known) === 1 ? Number(b.total_taxes || 0) : 1e12)
    || String(a.source).localeCompare(String(b.source)));
  return rows;
}

function multiSelect(options, selected, onchange) {
  const wrap = el("div", { class: "msel" });
  const btn = el("button", { class: "msel-btn", type: "button" });
  const drop = el("div", { class: "msel-drop", hidden: true });
  const paint = () => {
    btn.textContent = selected.length ? `${selected.length} selected` : "Any";
    btn.append(el("span", { class: "text-faint" }, "▾"));
  };
  options.forEach((option) => {
    const box = el("input", { type: "checkbox", checked: selected.includes(option) });
    box.addEventListener("change", () => {
      const index = selected.indexOf(option);
      if (box.checked && index < 0) selected.push(option);
      if (!box.checked && index >= 0) selected.splice(index, 1);
      paint();
      onchange([...selected]);
    });
    drop.append(el("label", { class: "msel-item" }, box, option));
  });
  btn.addEventListener("click", () => { drop.hidden = !drop.hidden; });
  btn.addEventListener("blur", () => setTimeout(() => {
    if (!drop.contains(document.activeElement)) drop.hidden = true;
  }, 150));
  paint();
  wrap.append(btn, drop);
  return wrap;
}

function sliderControl(min, max, value, prefix, onchange, format = null) {
  const val = el("span", { class: "slider-val mono" },
    value === null ? "any" : `${prefix}${format ? format(value) : number(value)}`);
  const range = el("input", { type: "range", min, max, step: Math.max(1, Math.round((max - min) / 60)), value: value ?? max });
  range.addEventListener("input", () => {
    const v = Number(range.value);
    const isMax = v >= max;
    val.textContent = isMax ? "any" : `${prefix}${format ? format(v) : number(v)}`;
    onchange(isMax ? null : v);
  });
  return el("div", { class: "slider-field" }, range, val);
}

function stepper(value, min, max, onchange) {
  const display = el("span", {}, String(value));
  let current = value;
  const set = (v) => {
    current = Math.max(min, Math.min(max, v));
    display.textContent = String(current);
    onchange(current);
  };
  return el("div", { class: "stepper" },
    el("button", { type: "button", "aria-label": "fewer", onclick: () => set(current - 1) }, "−"),
    display,
    el("button", { type: "button", "aria-label": "more", onclick: () => set(current + 1) }, "+"));
}

/* ==================================================== RESULTS ZONE (2.0)
   Everything below the divider: the anchor (the answer), the shared
   results-controls pattern (search · sort · filter chips · "+ more",
   same visual system as RouteMaxx 2.0), ONE unified flight table with a
   consistent subline, and route-level award space merged into the same
   table system under a labelled divider. Every control here is a RESULT
   filter — local, instant, zero API calls (PRD §2). */

const SR_SORTS = [
  ["pts", "Points ↑"], ["cash", "Cash ↑"], ["cpp", "cpp ↓"],
  ["dep", "Departure ↑"], ["arr", "Arrival ↑"],
  ["dur", "Duration ↑"], ["stops", "Stops ↑"],
];
const SR_SORT_DESC = { cpp: true };
const SR_CABIN_SHORT = {
  economy: "Economy", premium_plus: "Premium+", business: "Business", first: "First",
};

function srNorm(value) { return String(value || "").replace(/\s+/g, "").toUpperCase(); }
function srHm(stamp) {
  const m = String(stamp || "").match(/(\d{1,2}):(\d{2})/);
  return m ? `${m[1].padStart(2, "0")}:${m[2]}` : null;
}
function srMinOfDay(stamp) {
  const m = String(stamp || "").match(/(\d{1,2}):(\d{2})/);
  return m ? Number(m[1]) * 60 + Number(m[2]) : null;
}
/* Canonicalise an itinerary stamp to the cash-row shape ("YYYY-MM-DD
   HH:MM"). The value is already an airport-local wall clock — Seats.aero's
   trailing 'Z' is spurious (see app/routemaxx.py _parse_local) — so this
   changes the label only, never the time. */
function srLocalStamp(stamp) {
  const m = String(stamp || "").match(/^(\d{4}-\d{2}-\d{2})[T ](\d{1,2}:\d{2})/);
  return m ? `${m[1]} ${m[2].padStart(5, "0")}` : (stamp || null);
}

/* ★ Consistent subline — same fields, same order, on EVERY row:
   cabin · carriers · aircraft. A missing value renders a dimmed — in its
   slot; fields never shift or substitute (same rule as r2Subline). */
function srSubline(cabin, carriers, aircraft) {
  const slot = (arr, joiner) => ((arr || []).length
    ? el("span", { class: "f" }, arr.join(joiner))
    : el("span", { class: "na" }, EMDASH));
  const sep = () => el("span", { class: "na" }, " · ");
  return el("div", { class: "r2-msub mono" },
    slot(cabin ? [cabin] : [], ""), sep(),
    slot(carriers, ", "), sep(),
    slot(aircraft, " / "));
}

/* Parse a list field that may arrive as an array, a JSON-encoded array,
   or plain comma text ("LH, LX") — the three shapes the data layer emits. */
function srList(value) {
  if (Array.isArray(value)) return value.filter(Boolean).map(String);
  const text = String(value || "").trim();
  if (!text) return [];
  if (text.startsWith("[")) {
    try { return JSON.parse(text).filter(Boolean).map(String); } catch (_) { /* plain text */ }
  }
  return text.split(/,\s*/).filter(Boolean);
}

/* Merge cash rows, flight-tied award itineraries and local upgrade data
   into ONE row set. Row identity is the FULL itinerary (exact ordered
   flight-key join) — sharing one segment is not the same flight. Award
   summary rows are per-program route-level aggregates: they render under
   the route-level divider unless their program's itineraries already
   represent them in the flight table. */
function buildUnifiedRows(s, gathered) {
  const awardSource = gathered.award || gathered.awardLocal;
  const awardRows = sortAwards([...(awardSource?.rows || [])]);
  const awardItins = sortAwards([...(awardSource?.itineraries || [])]);
  /* "observed" at FLIGHT level = itineraries exist, or a live award search
     COMPLETED (only a completed search's empty is a real zero — v1.6).
     A skipped, failed, or interrupted search must never render as "no
     award space"; those states carry their own cell + banner. Local
     route-level summaries alone don't claim flight-level knowledge. */
  const liveAward = gathered.award;
  const awardStatus = liveAward
    ? (liveAward.status
      || (liveAward.skipped ? "skipped" : liveAward.error ? "failed" : "searched"))
    : null;
  const awardStatusReason = liveAward
    ? (liveAward.status_reason || liveAward.message || liveAward.error || null)
    : null;
  const awardObserved = awardStatus === "searched" || awardItins.length > 0;
  const routeAwards = awardRows.filter((row) => !awardItins.some((itin) =>
    itin.source === row.source && itin.origin === row.origin
    && itin.destination === row.destination));

  const flights = [];
  const byKey = new Map();
  const keyOf = (keys) => keys.join("+");
  (gathered.cash?.rows || []).forEach((cashRow) => {
    const keys = (cashRow.flight_numbers || []).map(srNorm).filter(Boolean);
    const row = { keys, cashRow, awardRow: null, awardAlt: 0, upg: null };
    flights.push(row);
    if (!byKey.has(keyOf(keys))) byKey.set(keyOf(keys), row);
  });
  awardItins.forEach((awardRow) => {
    const keys = awardFlightKeys(awardRow);
    if (!keys.length) return;
    const hit = byKey.get(keyOf(keys));
    if (!hit) {
      const row = { keys, cashRow: null, awardRow, awardAlt: 0, awardAlts: [], upg: null };
      flights.push(row);
      byKey.set(keyOf(keys), row);
    } else if (!hit.awardRow) hit.awardRow = awardRow;
    else { hit.awardAlt += 1; (hit.awardAlts = hit.awardAlts || []).push(awardRow); }
  });

  const upgFlights = gathered.upgrade?.flights || [];
  const routeBest = bestCashPrice(gathered);
  flights.forEach((row) => {
    const c = row.cashRow; const a = row.awardRow;
    row.upg = upgFlights.find((f) => srNorm(f.flight_number) === row.keys[0]) || null;
    row.origin = c?.origin || a?.origin || s.origin;
    row.destination = c?.destination || a?.destination || s.dest;
    row.stops = c ? (c.stops ?? null)
      : (a?.stops ?? (a && Number(a.direct) === 1 ? 0 : null));
    row.dep = c?.departs_at || a?.departs_at || null;
    row.arr = c?.arrives_at || a?.arrives_at || null;
    row.durMin = c?.duration_minutes ?? null;
    row.plusDays = r2DayDiff(row.dep, row.arr);
    row.cash = (c && c.price_usd !== null && c.price_usd !== undefined)
      ? { value: c.price_usd, source: "live" }
      : flightCash(gathered, row.keys);
    /* cpp is cabin-matched: this flight's own cash first, else the route
       best (same searched cabin). No baseline → no cpp (D2 ★). v1.3 FQ-06
       records WHICH baseline was used so route-best-derived values render
       marked — the numbers themselves are untouched. */
    const ownCashValue = row.cash?.value;
    const serverCpp = a ? a.cpp : null;
    row.cpp = a ? (serverCpp ?? computeCpp(ownCashValue ?? routeBest?.value, a)) : null;
    row.cppBasis = (row.cpp === null || row.cpp === undefined) ? null
      : (serverCpp !== null && serverCpp !== undefined)
        || (ownCashValue !== null && ownCashValue !== undefined) ? "own" : "route";
    const carriers = c?.airlines?.length ? c.airlines
      : [...new Set(srList(a?.carriers || a?.airlines).flatMap((x) => x.split(/,\s*/)))];
    row.carriers = carriers;
    row.aircraft = c?.aircraft ? [c.aircraft]
      : a?.aircraft
        ? srList(a.aircraft).map((x) => x.replace(/^(Boeing|Airbus)\s+/i, ""))
        : (row.upg?.aircraft ? [row.upg.aircraft] : []);
    /* Itinerary and cash times are BOTH airport-local wall clocks —
       Seats.aero merely serialises a spurious 'Z' suffix on what is still
       local time (see app/routemaxx.py _parse_local; 2.1 D1 removed the
       misleading UTC flag this used to set). */
    /* ★ Award tiebreak, per flight: equal miles across programs on the
       SAME itinerary rank by lower fees — winner and reason visible (B5) */
    const ties = (row.awardAlts || []).filter((alt) =>
      Number(alt.mileage_cost) === Number(a?.mileage_cost));
    if (a && ties.length) {
      const rival = ties[0];
      const delta = (Number(a.taxes_known) === 1 && Number(rival.taxes_known) === 1)
        ? Number(rival.total_taxes || 0) - Number(a.total_taxes || 0) : null;
      row.tiebreakLocal = {
        group: ties.length + 1,
        reason: delta !== null ? `${money(delta)} less fees than ${String(rival.source).toUpperCase()}`
          : "lowest known fees",
      };
    }
    row.searchText = [
      ...row.keys, ...(c?.flight_numbers || []), ...carriers, ...row.aircraft,
      a?.source || "",
    ].join(" ").toLowerCase();
    row.d = {
      pts: a?.mileage_cost ?? Infinity,
      cash: row.cash?.value ?? Infinity,
      cpp: row.cpp ?? -Infinity,
      dep: srMinOfDay(row.dep) ?? Infinity,
      arr: srMinOfDay(row.arr) ?? Infinity,
      dur: row.durMin ?? Infinity,
      stops: row.stops ?? Infinity,
    };
  });
  return { flights, routeAwards, awardObserved, routeBest,
           awardStatus, awardStatusReason };
}

/* Result filters: pure local predicates over the unified rows. */
function srApplyFilters(rows, rf) {
  const inWindow = (stamp, window) => {
    if (window === "any") return true;
    const minutes = srMinOfDay(stamp);
    if (minutes === null) return true;
    const hour = Math.floor(minutes / 60);
    if (window === "morning") return hour >= 5 && hour < 12;
    if (window === "afternoon") return hour >= 12 && hour < 18;
    return hour >= 18 || hour < 5;
  };
  const q = rf.q.toLowerCase().trim();
  return rows.filter((row) => {
    const a = row.awardRow; const c = row.cashRow;
    if (rf.stops !== null && (row.stops ?? 99) > rf.stops) return false;
    if (rf.hasAward && !a) return false;
    if (rf.hasUpg && !(row.upg && (row.upg.c_pz !== null || row.upg.c_pn !== null))) return false;
    if (rf.exDelay && c?.often_delayed) return false;
    if (rf.exOvernight && c?.overnight_layover) return false;
    if (rf.maxFees !== null && a && Number(a.taxes_known) === 1
        && Number(a.total_taxes || 0) > rf.maxFees) return false;
    if (rf.maxPoints !== null && a && Number(a.mileage_cost) > rf.maxPoints) return false;
    if (rf.maxCash !== null && row.cash && row.cash.value > rf.maxCash) return false;
    if (rf.maxDuration !== null && row.durMin && row.durMin > rf.maxDuration) return false;
    if (rf.maxLayover !== null && c?.layover_minutes !== null
        && c?.layover_minutes !== undefined && c.layover_minutes > rf.maxLayover) return false;
    if (rf.minSeats > 1 && a && a.remaining_seats !== null
        && a.remaining_seats !== undefined && Number(a.remaining_seats) < rf.minSeats) return false;
    if (rf.airline && !row.carriers.some((name) => name === rf.airline)) return false;
    if (rf.aircraft && !row.aircraft.some((name) => String(name).includes(rf.aircraft))) return false;
    if (!inWindow(row.dep, rf.departWindow)) return false;
    if (!inWindow(row.arr, rf.arriveWindow)) return false;
    if (q && !row.searchText.includes(q)) return false;
    return true;
  });
}

function srApplyRouteFilters(rows, rf) {
  const q = rf.q.toLowerCase().trim();
  return rows.filter((a) => {
    if (rf.stops !== null && Number(a.direct) !== 1 && rf.stops === 0) return false;
    if (rf.hasUpg) return false; /* upgrade never applies at route level */
    if (rf.maxFees !== null && Number(a.taxes_known) === 1
        && Number(a.total_taxes || 0) > rf.maxFees) return false;
    if (rf.maxPoints !== null && Number(a.mileage_cost) > rf.maxPoints) return false;
    if (rf.minSeats > 1 && a.remaining_seats !== null && a.remaining_seats !== undefined
        && Number(a.remaining_seats) < rf.minSeats) return false;
    if (q && !`${a.source} ${a.airlines || ""}`.toLowerCase().includes(q)) return false;
    return true;
  });
}


function searchResultsZone(s, gathered, repaint) {
  const rf = s.rf;
  const zone = el("div", { class: "r2-zone" });
  const built = buildUnifiedRows(s, gathered);
  const fetchedAt = s.results?.fetchedAt;

  zone.append(el("div", { class: "r2-zh" },
    el("h2", {}, "Results"),
    el("span", { class: "m" },
      `${plural(built.flights.length, "flight")} · ${s.origin} → ${s.dest}`
      + ` · ${fmtDate(s.date)} · fetched ${ago(fetchedAt)} ago`)));

  /* v1.6: an award side that did not complete announces itself — the rows
     below carry "—", never a fabricated zero */
  if (built.awardStatus && built.awardStatus !== "searched") {
    zone.append(notice(
      built.awardStatus === "partial"
        ? `Award search was interrupted — results may be incomplete. ${built.awardStatusReason || ""}`
        : `Award side not checked — ${built.awardStatusReason || "provider unavailable"}. Award cells show —, not zero.`,
      "warn"));
  }

  /* anchor(s) — the answer for the FULL result set, before any filtering */
  zone.append(anchorBlock(s, gathered));

  /* ---------------- controls (shared results-controls pattern) */
  const searchIn = el("input", {
    value: rf.q, placeholder: "filter by airline, flight, or aircraft...",
    "aria-label": "filter results",
    oninput: () => { rf.q = searchIn.value; applyNow(); },
  });
  const sortSel = el("select", { "aria-label": "sort results",
    onchange: () => { rf.sort = sortSel.value; paintHead(); applyNow(); } },
    SR_SORTS.map(([value, label]) => el("option", { value }, label)));
  sortSel.value = rf.sort;

  const chipBtn = (label, get, set, title = null) => {
    const node = el("button", {
      class: `r2-chip${get() ? " on" : ""}`, type: "button", title,
      "aria-pressed": String(Boolean(get())),
      onclick: () => {
        set();
        node.classList.toggle("on", Boolean(get()));
        node.setAttribute("aria-pressed", String(Boolean(get())));
        applyNow();
      },
    }, label);
    return node;
  };

  const adv = el("div", { class: `sr-adv${rf.moreOpen ? " open" : ""}` });
  const advField = (label, control) => el("div", { class: "sr-advf" },
    el("div", { class: "k" }, label), control);
  const windowSelect = (key) => el("select", {
    class: "input", "aria-label": key,
    onchange: (event) => { rf[key] = event.target.value; applyNow(); },
  }, [["any", "Any time"], ["morning", "Morning (05–12)"],
    ["afternoon", "Afternoon (12–18)"], ["evening", "Evening / red-eye"]]
    .map(([value, text]) => el("option", { value, selected: rf[key] === value }, text)));
  const airlineOptions = [...new Set(built.flights.flatMap((row) => row.carriers))].sort();
  const aircraftOptions = [...new Set(built.flights.flatMap((row) => row.aircraft))].sort();
  const pickSelect = (key, options) => el("select", {
    class: "input",
    onchange: (event) => { rf[key] = event.target.value; applyNow(); },
  }, el("option", { value: "" }, "Any"),
  options.map((option) => el("option", { value: option, selected: rf[key] === option }, option)));
  adv.append(
    advField("Max fees / taxes", sliderControl(0, 1200, rf.maxFees, "$",
      (value) => { rf.maxFees = value; applyNow(); })),
    advField("Max points", sliderControl(0, 300000, rf.maxPoints, "",
      (value) => { rf.maxPoints = value; applyNow(); }, compactMiles)),
    advField("Max cash price", sliderControl(0, 5000, rf.maxCash, "$",
      (value) => { rf.maxCash = value; applyNow(); })),
    advField("Max duration", sliderControl(300, 2400, rf.maxDuration, "",
      (value) => { rf.maxDuration = value; applyNow(); }, durationText)),
    advField("Max layover", sliderControl(30, 720, rf.maxLayover, "",
      (value) => { rf.maxLayover = value; applyNow(); }, durationText)),
    advField("Min award seats", stepper(rf.minSeats, 1, 9,
      (value) => { rf.minSeats = value; applyNow(); })),
    advField("Operating airline", pickSelect("airline", airlineOptions)),
    advField("Aircraft", pickSelect("aircraft", aircraftOptions)),
    advField("Depart time", windowSelect("departWindow")),
    advField("Arrive time", windowSelect("arriveWindow")));

  const moreBtn = el("button", {
    class: "sr-more", type: "button", "aria-expanded": String(rf.moreOpen),
    onclick: () => {
      rf.moreOpen = !rf.moreOpen;
      adv.classList.toggle("open", rf.moreOpen);
      moreBtn.setAttribute("aria-expanded", String(rf.moreOpen));
    },
  }, "+ more filters");

  const controls = el("div", { class: "r2-controls" },
    el("div", { class: "cr1" },
      el("div", { class: "r2-search" }, el("span", { class: "ic" }, "⌕"), searchIn),
      el("div", { class: "sg" }, el("label", {}, "Sort"), sortSel)),
    el("div", { class: "cr2" },
      el("div", { class: "fg" }, el("span", { class: "fl" }, "Stops"),
        chipBtn("Nonstop", () => rf.stops === 0,
          () => { rf.stops = rf.stops === 0 ? null : 0; }),
        chipBtn("≤1", () => rf.stops === 1,
          () => { rf.stops = rf.stops === 1 ? null : 1; })),
      el("span", { class: "vsep" }),
      el("div", { class: "fg" }, el("span", { class: "fl" }, "Show"),
        chipBtn("Has award", () => rf.hasAward, () => { rf.hasAward = !rf.hasAward; }),
        chipBtn("Has PZ/PN", () => rf.hasUpg, () => { rf.hasUpg = !rf.hasUpg; },
          "flights with an observed United upgrade bucket")),
      el("span", { class: "vsep" }),
      el("div", { class: "fg" }, el("span", { class: "fl" }, "Exclude"),
        chipBtn("Often delayed", () => rf.exDelay, () => { rf.exDelay = !rf.exDelay; }),
        chipBtn("Overnight layover", () => rf.exOvernight,
          () => { rf.exOvernight = !rf.exOvernight; })),
      moreBtn,
      el("button", {
        class: "r2-clr", type: "button",
        onclick: () => { s.rf = defaultResultFilters(s.mode); repaint(); },
      }, "Clear")),
    adv);
  zone.append(controls);

  const cnt = el("div", { class: "r2-cnt", "data-testid": "sr-count" });
  zone.append(cnt);

  /* ---------------- table head (headers sort, active indicator) */
  const thead = el("div", { class: "r2-thead sr-grid" });
  const paintHead = () => {
    clear(thead);
    const th = (label, key) => {
      if (!key) return el("div", { class: "r" }, label);
      const active = rf.sort === key;
      return el("div", {
        class: `s r${active ? " act" : ""}`, role: "button", tabindex: "0",
        onclick: () => { rf.sort = key; sortSel.value = key; paintHead(); applyNow(); },
        onkeydown: (event) => {
          if (["Enter", " "].includes(event.key)) {
            event.preventDefault();
            rf.sort = key; sortSel.value = key; paintHead(); applyNow();
          }
        },
      }, label, active ? (SR_SORT_DESC[key] ? " ▼" : " ▲") : "");
    };
    thead.append(
      el("div", {}, "Flight"),
      el("div", {}, "Route · cabin · carriers · aircraft"),
      th("Depart", "dep"), th("Arrive", "arr"), th("Duration", "dur"),
      th("Cash", "cash"), th("Award", "pts"),
      el("div", { class: "r" }, "Upgrade"), th("cpp", "cpp"), el("div", {}));
  };
  paintHead();
  zone.append(thead);

  const rowsHost = el("div", { "data-testid": "sr-rows" });
  zone.append(rowsHost);

  const rlvHead = el("div", { class: "sr-rlv" }, "Route-level award space ",
    el("span", { class: "nt" }, "not tied to a specific flight above"));
  const rlvHost = el("div", { "data-testid": "sr-route-rows" });
  zone.append(rlvHead, rlvHost);

  const foot = el("div", { class: "r2-foot mono" });
  zone.append(foot);
  zone.append(saveRow(s, gathered));

  /* the best row per mode gets the accent + badge (full set, not filtered) */
  const bestAwardKey = (() => {
    /* canonical award order: miles, then fees (unknown taxes last); a
       full tie keeps the first row — stable, matches AWARD_ORDER_SQL */
    const score = (a) => [Number(a.mileage_cost) || 1e12,
      Number(a.taxes_known) === 1 ? Number(a.total_taxes || 0) : 1e12];
    let best = null;
    built.flights.forEach((row) => {
      if (!row.awardRow) return;
      if (!best) { best = row; return; }
      const [m1, f1] = score(row.awardRow);
      const [m2, f2] = score(best.awardRow);
      if (m1 < m2 || (m1 === m2 && f1 < f2)) best = row;
    });
    return best ? best.keys.join("+") : null;
  })();
  const bestCashKey = (() => {
    const priced = built.flights.filter((row) => row.cash);
    if (!priced.length) return null;
    return priced.reduce((best, row) =>
      (row.cash.value < best.cash.value ? row : best)).keys.join("+");
  })();

  function applyNow() {
    const visible = srApplyFilters(built.flights, rf);
    const routeVisible = srApplyRouteFilters(built.routeAwards, rf);
    const desc = Boolean(SR_SORT_DESC[rf.sort]);
    visible.sort((a, b) => {
      const x = a.d[rf.sort]; const y = b.d[rf.sort];
      return desc ? y - x : x - y;
    });
    cnt.textContent = `${visible.length} of ${built.flights.length} flights`
      + (built.routeAwards.length
        ? ` · ${routeVisible.length} of ${built.routeAwards.length} route-level award`
        : "");
    clear(rowsHost);
    if (!built.flights.length) {
      rowsHost.append(emptyState(s.mode === "award"
        ? (gathered.award?.error
          ? `Award search failed: ${gathered.award.error}`
          : "No award space on this route-date — observed empty across the searched programs.")
        : (gathered.cash?.dormant
          ? (gathered.cash.message || "Cash search dormant.")
          : "No flights found on this route-date."), null, { inline: true }));
    } else if (!visible.length) {
      rowsHost.append(el("div", { class: "r2-foot", style: "padding:14px 0" },
        "No flights match the current filters."));
    } else {
      visible.forEach((row) => rowsHost.append(
        srFlightRow(s, gathered, row, built, bestAwardKey, bestCashKey)));
    }
    rlvHead.hidden = !built.routeAwards.length;
    clear(rlvHost);
    if (built.routeAwards.length && !routeVisible.length) {
      rlvHost.append(el("div", { class: "r2-foot", style: "padding:8px 0" },
        "Route-level award space hidden by the current filters."));
    }
    routeVisible.forEach((row) => rlvHost.append(srRouteRow(s, gathered, row, built)));
    const hidden = (built.flights.length - visible.length)
      + (built.routeAwards.length - routeVisible.length);
    const bits = [];
    if (built.routeBest) {
      bits.push(`route best cash ${money(built.routeBest.value)}`
        + (built.routeBest.source === "cached" ? ` (cached ${ago(built.routeBest.fetched_at)} ago)` : ""));
    }
    if (hidden) bits.push(`${hidden} hidden by filters`);
    bits.push(`prices as seen ${ago(fetchedAt)} ago`);
    clear(foot).append(bits.join(" · "));
  }
  applyNow();
  return zone;
}

/* one unified flight row — 10 fixed columns, three data states preserved */
function srFlightRow(s, gathered, row, built, bestAwardKey, bestCashKey) {
  const a = row.awardRow; const c = row.cashRow;
  const rowKey = row.keys.join("+");
  const isBestAward = bestAwardKey !== null && rowKey === bestAwardKey && s.mode !== "cash";
  const isBestCash = bestCashKey !== null && rowKey === bestCashKey && s.mode !== "award";
  const open = () => (c ? openCashDetail(s, c, gathered, a) : openAwardDetail(s, a, gathered));

  const flightLabel = (c?.flight_numbers || [])[0] || row.keys[0] || EMDASH;
  const extra = row.keys.length > 1 ? ` +${row.keys.length - 1}` : "";
  const routeText = row.stops
    ? `${row.origin} → ${plural(row.stops, "stop")} → ${row.destination}`
    : `${row.origin} → ${row.destination}`;

  const timeCell = (stamp, plus) => {
    const hm = srHm(stamp);
    return el("div", { class: "r2-tc" },
      hm || el("span", { class: "state-absent" }, EMDASH),
      plus > 0 ? el("span", { class: "p" }, `+${plus}`) : null,
      el("div", { class: "d" }, hm ? r2DayLabel(stamp) : " "));
  };

  /* cash cell */
  const cashCell = el("div", { class: "sr-cell" });
  if (row.cash) {
    cashCell.append(el("span", { class: "c-rn mono" }, money(row.cash.value)),
      el("div", { class: "sm" }, row.cash.source === "cached"
        ? `cached ${ago(row.cash.updated_at || row.cash.fetched_at)}`
        : (c?.often_delayed ? "often delayed ⚠" : "live")));
  } else {
    cashCell.append(el("span", { class: "state-absent mono" }, EMDASH),
      el("div", { class: "sm" }, "no fare seen"));
  }

  /* award cell — ★ three data states stay distinct */
  const awardCell = el("div", { class: "sr-cell" });
  if (a) {
    const taxesKnown = Number(a.taxes_known) === 1;
    const smBits = [taxesKnown ? `+${money(a.total_taxes)}` : "+taxes unknown",
      String(a.source).toUpperCase()];
    if (row.tiebreakLocal) {
      smBits.push(`✓ wins ${row.tiebreakLocal.group}-way miles tie · ${row.tiebreakLocal.reason}`);
    } else if (a.tiebreak?.winner) {
      smBits.push(`✓ wins ${a.tiebreak.equal_miles_group}-way tie · lowest fees`);
    } else if (a.tiebreak && !a.tiebreak.winner) smBits.push(`tie: ${a.tiebreak.reason}`);
    if (row.awardAlt) smBits.push(`+${row.awardAlt} more`);
    const freshness = gathered.freshness?.[`${a.source}|${a.departure_date}|${a.origin}|${a.destination}`];
    awardCell.append(
      el("span", { class: "c-in mono" }, compactMiles(a.mileage_cost)),
      el("div", { class: "sm", title: freshness ? `seen ${ago(freshness)} ago` : null },
        smBits.join(" · ")));
  } else if (built.awardStatus && built.awardStatus !== "searched") {
    /* v1.6: a skip/failure/interruption is ITS OWN state — never "0" */
    awardCell.append(el("span", { class: "state-absent mono" }, EMDASH),
      el("div", { class: "sm" },
        built.awardStatus === "partial"
          ? "search interrupted"
          : built.awardStatus === "failed"
            ? "award check failed"
            : "not checked — quota"));
  } else if (built.awardObserved) {
    awardCell.append(el("span", { class: "state-zero" }, "0"),
      el("div", { class: "sm" }, "no award space"));
  } else if (built.routeAwards.length) {
    awardCell.append(el("span", { class: "state-absent mono" }, EMDASH),
      el("div", { class: "sm" }, "route-level only ↓"));
  } else {
    awardCell.append(el("span", { class: "state-absent mono" }, EMDASH),
      el("div", { class: "sm" }, "not searched"));
  }

  /* upgrade cell — — / 0 / n / n-a partner metal, all distinct */
  const isUA = /^UA/.test(row.keys[0] || "");
  let upgradeCell;
  if (!isUA) {
    upgradeCell = el("span", { class: "state-na" }, "n/a partner");
  } else if (!row.upg) {
    upgradeCell = el("span", { class: "state-absent mono" }, `PZ ${EMDASH}`);
  } else {
    upgradeCell = el("span", { class: "sr-upg" },
      [["PZ", row.upg.c_pz], ["PN", row.upg.c_pn]].map(([code, seats]) => {
        if (seats === null || seats === undefined) {
          return el("span", { class: "state-absent mono" }, `${code} ${EMDASH}`);
        }
        if (Number(seats) === 0) return el("span", { class: "state-zero" }, `${code} 0`);
        return code === "PZ"
          ? el("span", { class: "chip chip-solid-pz" }, `PZ ${number(seats)}`)
          : fareChip(code, `${code} ${number(seats)}`);
      }));
  }

  /* cpp cell — raw cpp; a live transfer bonus is a separate ▲ flag (D4).
     FQ-06: a route-best-derived value dims and carries † — it is not
     comparable to a sibling's own-flight cpp. */
  const cppCell = el("div", { class: "sr-cell" });
  if (row.cpp !== null && row.cpp !== undefined) {
    const viaRouteBest = row.cppBasis === "route";
    cppCell.append(el("span", {
      class: viaRouteBest ? "mono cpp-rb"
        : `mono ${row.cpp >= 1.5 ? "c-pos" : "c-warn"}`,
      title: viaRouteBest
        ? `† vs route best ${s.cabin} cash — no fare seen for this flight`
        : `cabin-matched: vs ${s.cabin} cash on this flight`,
    }, number(row.cpp, 2) + (viaRouteBest ? "†" : "")));
    if (a?.cpp_bonus_adjusted) {
      cppCell.append(el("div", { class: "sm c-warn" }, `▲${Math.round(a.cpp_bonus_pct * 100)}% adj`));
    } else if (a?.transfer_bonus_live) {
      cppCell.append(el("div", { class: "sm", title: "live transfer bonus — cpp shown stays raw" }, "▲ bonus"));
    }
  } else {
    cppCell.append(el("span", { class: "state-absent mono" }, EMDASH));
  }

  const badge = isBestAward
    ? el("span", { class: "sr-fbadge" }, s.mode === "both" ? "best award" : "best")
    : isBestCash ? el("span", { class: "sr-fbadge sr-fbadge--ca" }, s.mode === "both" ? "best cash" : "best")
      : null;

  return el("div", {
    class: `r2-rowc sr-row${isBestAward ? " sr-best-aw" : ""}${isBestCash && !isBestAward ? " sr-best-ca" : ""}`,
    role: "button", tabindex: "0",
    onclick: open,
    onkeydown: (event) => {
      if (["Enter", " "].includes(event.key)) { event.preventDefault(); open(); }
    },
  }, el("div", { class: "r2-rsum sr-grid" },
    el("div", {},
      el("div", { class: "sr-fnum mono" }, flightLabel,
        extra ? el("span", { class: "text-faint" }, extra) : null),
      badge),
    el("div", { class: "r2-routecell" },
      el("div", { class: "sr-rt mono" }, routeText),
      srSubline(SR_CABIN_SHORT[s.cabin] || s.cabin, row.carriers, row.aircraft)),
    timeCell(row.dep, 0),
    timeCell(row.arr, row.plusDays),
    el("div", { class: "r2-du" },
      row.durMin ? durationText(row.durMin) : el("span", { class: "state-absent" }, EMDASH),
      el("div", { class: "st" },
        row.stops === null ? " " : (row.stops === 0 ? "nonstop" : plural(row.stops, "stop")))),
    cashCell, awardCell,
    el("div", { class: "sr-cell" }, upgradeCell),
    cppCell,
    el("div", { class: "chv" }, "›")));
}

/* route-level award space — SAME table system; unavailable columns are
   dimmed —, never restyled into a separate block (C7 ★) */
function srRouteRow(s, gathered, a, built) {
  const taxesKnown = Number(a.taxes_known) === 1;
  /* cabin-matched baseline: this program's own banked flight fare first
     (summaries may carry flight numbers), else route best — or no cpp.
     FQ-06: the route-best case renders marked, same as flight rows. */
  const ownFare = flightCash(gathered, awardFlightKeys(a));
  const cpp = a.cpp ?? computeCpp(ownFare?.value ?? built.routeBest?.value, a);
  const viaRouteBest = cpp !== null && cpp !== undefined
    && (a.cpp === null || a.cpp === undefined)
    && (ownFare?.value === null || ownFare?.value === undefined);
  const dim = () => el("div", { class: "r2-tc" }, el("span", { class: "state-absent" }, EMDASH));
  const open = () => openAwardDetail(s, a, gathered);
  const smBits = [taxesKnown ? `+${money(a.total_taxes)}` : "+taxes unknown"];
  if (a.remaining_seats !== null && a.remaining_seats !== undefined) {
    smBits.push(plural(a.remaining_seats, "seat"));
  }
  if (a.tiebreak?.winner) smBits.push(`✓ wins ${a.tiebreak.equal_miles_group}-way tie · lowest fees`);
  else if (a.tiebreak && !a.tiebreak.winner) smBits.push(`tie: ${a.tiebreak.reason}`);
  return el("div", {
    class: "r2-rowc sr-row sr-row--rl", role: "button", tabindex: "0",
    onclick: open,
    onkeydown: (event) => {
      if (["Enter", " "].includes(event.key)) { event.preventDefault(); open(); }
    },
  }, el("div", { class: "r2-rsum sr-grid" },
    el("div", {}, el("div", { class: "sr-fnum mono", style: "font-size:11px" },
      String(a.source).toUpperCase())),
    el("div", { class: "r2-routecell" },
      el("div", { class: "sr-rt mono" },
        `${a.origin || s.origin} → ${a.destination || s.dest}`
        + (Number(a.direct) === 1 ? " · nonstop" : "")),
      srSubline(SR_CABIN_SHORT[s.cabin] || s.cabin,
        a.airlines ? String(a.airlines).split(/,\s*/).filter(Boolean) : [], [])),
    dim(), dim(),
    el("div", { class: "r2-du" }, el("span", { class: "state-absent" }, EMDASH)),
    el("div", { class: "sr-cell" }, el("span", { class: "state-absent mono" }, EMDASH),
      el("div", { class: "sm" }, "any flight with space")),
    el("div", { class: "sr-cell" },
      el("span", { class: "c-in mono" }, compactMiles(a.mileage_cost)),
      el("div", { class: "sm" }, smBits.join(" · "))),
    el("div", { class: "sr-cell" }, el("span", { class: "state-na" }, "n/a")),
    el("div", { class: "sr-cell" }, cpp !== null && cpp !== undefined
      ? el("span", {
        class: viaRouteBest ? "mono cpp-rb"
          : `mono ${cpp >= 1.5 ? "c-pos" : "c-warn"}`,
        title: viaRouteBest
          ? "† vs route best cash — no fare banked for this program's flights"
          : "vs this program's banked flight fare — cabin-matched",
      }, number(cpp, 2) + (viaRouteBest ? "†" : ""))
      : el("span", { class: "state-absent mono" }, EMDASH)),
    el("div", { class: "chv" }, "›")));
}

/* ----------------------------------------------------- reference lookups */

function bestCashPrice(gathered) {
  const live = (gathered.cash?.rows || []).map((row) => row.price_usd)
    .filter((price) => price !== null && price !== undefined);
  if (live.length) return { value: Math.min(...live), source: "live" };
  const ref = gathered.cashRef?.route_best;
  if (ref?.price_usd !== null && ref?.price_usd !== undefined) {
    return { value: ref.price_usd, source: "cached", fetched_at: ref.fetched_at };
  }
  return null;
}

/* per-flight cabin-matched cash: live rows first, then the banked fares */
function flightCash(gathered, flightNumbers) {
  const keys = (flightNumbers || []).map((n) => String(n).replace(/\s+/g, "").toUpperCase());
  for (const row of gathered.cash?.rows || []) {
    const rowKeys = (row.flight_numbers || []).map((n) => String(n).replace(/\s+/g, "").toUpperCase());
    if (keys.length && rowKeys.length && keys.every((k) => rowKeys.includes(k))
        && row.price_usd !== null && row.price_usd !== undefined) {
      return { value: row.price_usd, source: "live" };
    }
  }
  const fares = gathered.cashRef?.flight_fares || {};
  for (const key of keys) {
    /* an unconverted (unknown-currency) banked fare is display-only —
       its face value must not stand in for USD in cpp maths (I2) */
    if (fares[key] && (fares[key].currency || "USD") === "USD") {
      return { value: fares[key].cash_fare, source: "cached", updated_at: fares[key].updated_at };
    }
  }
  return null;
}

function awardFlightKeys(row) {
  let raw = row.flight_numbers;
  if (typeof raw === "string" && raw.trim().startsWith("[")) {
    try { raw = JSON.parse(raw); } catch (_) { /* fall through as text */ }
  }
  const parts = Array.isArray(raw) ? raw : String(raw || "").split(/[,\s]+/);
  return parts.map((n) => String(n).replace(/\s+/g, "").toUpperCase()).filter(Boolean);
}

/* cabin-matched cpp — fees folded in; unknown taxes NEVER get a cpp */
function computeCpp(cashValue, row) {
  if (cashValue === null || cashValue === undefined) return null;
  if (Number(row.taxes_known) !== 1 || !row.mileage_cost) return null;
  return ((cashValue - Number(row.total_taxes || 0)) / row.mileage_cost) * 100;
}

/* -------------------------------------------------------------- anchors */

function anchorBlock(s, gathered) {
  const awardRows = gathered.award?.rows || [];
  const bestAward = awardRows[0] || null;
  const cashBest = bestCashPrice(gathered);
  const bestCashRow = (gathered.cash?.rows || []).find((r) => r.price_usd === cashBest?.value) || null;
  const insights = gathered.cash?.price_insights || null;

  if (s.mode === "both") {
    /* SPLIT ANCHOR — best cash and best award side by side, NEITHER
       leading, BOTH clickable into the detail slide-out (PRD §2.2). */
    return el("div", { class: "anchor-split" },
      cashAnchorCard(s, gathered, cashBest, bestCashRow, insights, true),
      awardAnchorCard(s, gathered, bestAward, cashBest, true));
  }
  if (s.mode === "cash") {
    return cashAnchorCard(s, gathered, cashBest, bestCashRow, insights, false);
  }
  return awardAnchorCard(s, gathered, bestAward, cashBest, false);
}

function awardAnchorCard(s, gathered, bestAward, cashBest, compact) {
  const card = el("div", {
    class: "anchor anchor--award", role: "button", tabindex: "0",
  });
  const open = () => {
    if (!bestAward) return;
    openAwardDetail(s, bestAward, gathered);
  };
  card.addEventListener("click", open);
  card.addEventListener("keydown", (event) => {
    if (["Enter", " "].includes(event.key)) { event.preventDefault(); open(); }
  });
  const inner = el("div", { class: "anchor-inner" });
  card.append(inner);
  const eyebrowRow = el("div", { class: "anchor-eyebrow c-in" },
    el("span", { class: "anchor-dot", style: "background:var(--in)" }),
    `Best award · ${s.origin} → ${s.dest}`);
  if (!bestAward) {
    inner.append(el("div", {}, eyebrowRow,
      el("div", { class: "anchor-main" },
        el("span", { class: "anchor-num state-absent" }, EMDASH)),
      el("div", { class: "t-caption text-dim", style: "margin-top:8px" },
        gathered.award?.error || "No award space found on this search — that is an observed empty, not a gap.")));
    return card;
  }
  const cpp = bestAward.cpp ?? computeCpp(
    flightCash(gathered, awardFlightKeys(bestAward))?.value ?? cashBest?.value, bestAward);
  const taxesKnown = Number(bestAward.taxes_known) === 1;
  const left = el("div", {},
    eyebrowRow,
    el("div", { class: "anchor-main" },
      el("span", { class: "anchor-num mono" }, compactMiles(bestAward.mileage_cost)),
      el("span", { class: "anchor-unit mono" },
        taxesKnown ? `+ ${money(bestAward.total_taxes)}` : "+ taxes unknown"),
      chip("solid-in", "✓ best value"),
      bestAward.tiebreak?.winner
        ? chip("pos", `wins ${bestAward.tiebreak.equal_miles_group}-way miles tie · lowest fees`) : null),
    el("div", { class: "anchor-tags" },
      (() => {
        /* cpp never rides without its cabin-matched baseline (v1.0.1) */
        const baseline = flightCash(gathered, awardFlightKeys(bestAward))?.value ?? cashBest?.value;
        const bonusTag = bestAward.cpp_bonus_adjusted
          ? ` ▲${Math.round(bestAward.cpp_bonus_pct * 100)}%` : "";
        const c = chip("in", `${String(bestAward.source).toUpperCase()}${cpp !== null ? ` · ${number(cpp, 1)} cpp${bonusTag}` : ""}`);
        if (cpp !== null && baseline != null) {
          c.classList.add("tt");
          c.dataset.tt = `cabin-matched: vs ${money(baseline)} ${s.cabin} cash · used for ranking`
            + (bestAward.cpp_bonus_adjusted ? ` · incl. live transfer bonus` : "");
        }
        return c;
      })(),
      bestAward.remaining_seats !== null && bestAward.remaining_seats !== undefined
        ? chip("zn", plural(bestAward.remaining_seats, "seat")) : null,
      Number(bestAward.direct) === 1 ? chip("zn", "nonstop") : null));
  /* transfer bonus chip rides in async — only shown when live */
  apiOptional(`/api/wallet/transfer-paths?target_program=${encodeURIComponent(bestAward.source)}&amount=${bestAward.mileage_cost}`)
    .then((paths) => {
      const bonus = (paths?.paths || []).find((p) => p.kind !== "direct" && p.bonus_pct);
      if (bonus) {
        left.querySelector(".anchor-main")?.append(
          chip("bonus", `▲ ${Math.round(bonus.bonus_pct * 100)}% transfer bonus live`));
      }
    }).catch(() => {});
  inner.append(left);
  if (!compact) {
    const saved = cashBest && taxesKnown
      ? cashBest.value - Number(bestAward.total_taxes || 0) : null;
    inner.append(el("div", { class: "anchor-side" },
      el("div", { class: "anchor-cmp mono" }, `vs ${s.cabin} cash `,
        cashBest ? el("b", { class: "c-rn" },
          money(cashBest.value), cashBest.source === "cached" ? el("span", { class: "text-faint" }, ` · cached ${ago(cashBest.fetched_at)}`) : null)
          : el("span", { class: "state-absent" }, EMDASH)),
      saved !== null
        ? el("div", { class: "anchor-cmp mono" }, "you keep ", el("b", { class: "c-pos" }, `~${money(saved)} in value`))
        : null,
      button("Full detail →", { small: true, onclick: (event) => {
        event.stopPropagation();
        openAwardDetail(s, bestAward, gathered);
      } })));
  }
  return card;
}

function cashAnchorCard(s, gathered, cashBest, bestCashRow, insights, compact) {
  const card = el("div", {
    class: "anchor anchor--cash", role: "button", tabindex: "0",
  });
  const open = () => {
    if (!bestCashRow && !cashBest) return;
    openCashDetail(s, bestCashRow, gathered);
  };
  card.addEventListener("click", open);
  card.addEventListener("keydown", (event) => {
    if (["Enter", " "].includes(event.key)) { event.preventDefault(); open(); }
  });
  const inner = el("div", { class: "anchor-inner" });
  card.append(inner);
  const eyebrowRow = el("div", { class: "anchor-eyebrow c-rn" },
    el("span", { class: "anchor-dot", style: "background:var(--rn)" }),
    `Best cash · ${s.origin} → ${s.dest}`);
  if (!cashBest) {
    inner.append(el("div", {}, eyebrowRow,
      el("div", { class: "anchor-main" },
        el("span", { class: "anchor-num state-absent" },
          gathered.cash?.dormant ? "dormant" : EMDASH)),
      el("div", { class: "t-caption text-dim", style: "margin-top:8px" },
        gathered.cash?.message || "No cash fare in this search.")));
    return card;
  }
  inner.append(el("div", {},
    eyebrowRow,
    el("div", { class: "anchor-main" },
      el("span", { class: "anchor-num mono" }, money(cashBest.value)),
      insights?.price_level
        ? chip(insights.price_level === "low" ? "pos" : insights.price_level === "high" ? "warn" : "zn",
          `Google ${String(insights.price_level).toUpperCase()}`) : null),
    el("div", { class: "anchor-tags" },
      bestCashRow ? chip("rn", (bestCashRow.flight_numbers || []).join(" ")) : null,
      bestCashRow ? chip("zn", Number(bestCashRow.stops) === 0 ? "nonstop" : plural(bestCashRow.stops, "stop")) : null,
      bestCashRow?.often_delayed ? chip("warn", "often delayed ⚠") : null,
      cashBest.source === "cached" ? chip("zn", `cached ${ago(cashBest.fetched_at)}`) : null)));
  if (!compact && bestCashRow) {
    inner.append(el("div", { class: "anchor-side" },
      el("div", { class: "anchor-cmp mono text-dim" },
        bestCashRow.departs_at
          ? `${String(bestCashRow.departs_at).slice(-5)} → ${String(bestCashRow.arrives_at || "").slice(-5)}` : ""),
      button("Full detail →", { small: true, onclick: (event) => {
        event.stopPropagation();
        openCashDetail(s, bestCashRow, gathered);
      } })));
  }
  return card;
}

/* -------------------------------------------------- canonical detail glue */

/* Build the ONE canonical detail payload (what saved objects persist) from
   whatever the row knows. This is the no-flattening contract: everything
   the row rendered rides into the slide-out, the watch, and the trip. */
function buildDetail(s, { cashRow = null, awardRow = null, gathered }) {
  const flightNumbers = cashRow?.flight_numbers
    || (awardRow ? awardFlightKeys(awardRow) : []);
  const upgradeLocal = (gathered.upgrade?.flights || []).find((f) =>
    flightNumbers.map((n) => String(n).replace(/\s+/g, "").toUpperCase())
      .includes(String(f.flight_number || "").replace(/\s+/g, "").toUpperCase()));
  const perFlightCash = flightCash(gathered, flightNumbers);
  const award = awardRow ? {
    source: awardRow.source,
    mileage_cost: awardRow.mileage_cost,
    total_taxes: awardRow.total_taxes,
    taxes_known: Number(awardRow.taxes_known) === 1,
    remaining_seats: awardRow.remaining_seats,
    cpp: awardRow.cpp ?? computeCpp(perFlightCash?.value ?? bestCashPrice(gathered)?.value, awardRow),
    tiebreak: awardRow.tiebreak || null,
  } : null;
  return {
    kind: "flight",
    origin: cashRow?.origin || awardRow?.origin || s.origin,
    destination: cashRow?.destination || awardRow?.destination || s.dest,
    date: s.date, cabin: s.cabin,
    flight_numbers: flightNumbers,
    airlines: cashRow?.airlines || (awardRow?.airlines ? [awardRow.airlines] : []),
    aircraft: cashRow?.aircraft || upgradeLocal?.aircraft || null,
    /* 2.1 D2: award-only rows fall back to the itinerary's times (both
       row types carry local wall clocks) so their drawer has a Times row */
    departs_at: cashRow?.departs_at || srLocalStamp(awardRow?.departs_at),
    arrives_at: cashRow?.arrives_at || srLocalStamp(awardRow?.arrives_at),
    duration_minutes: cashRow?.duration_minutes || null,
    stops: cashRow?.stops ?? (awardRow && Number(awardRow.direct) === 1 ? 0 : null),
    often_delayed: cashRow ? Boolean(cashRow.often_delayed) : null,
    cash: (cashRow && cashRow.price_usd !== null && cashRow.price_usd !== undefined)
      ? { price_usd: cashRow.price_usd,
          price_level: gathered.cash?.price_insights?.price_level || null,
          booking_method: cashRow.booking_token ? "booking_token" : null }
      : perFlightCash
        ? { price_usd: perFlightCash.value, price_level: null, booking_method: null }
        : null,
    award,
    upgrade: upgradeLocal
      ? { pz: upgradeLocal.c_pz, pn: upgradeLocal.c_pn } : null,
  };
}

function originalQueryOf(s) {
  return {
    mode: s.mode, origin: s.origin, destination: s.dest,
    date: s.date, cabin: s.cabin,
    is_multicity: Boolean(s.multicity),
    expanded: s.multicity ? s.expanded : null,
    filters: JSON.parse(JSON.stringify(s.filters)),
    result_filters: JSON.parse(JSON.stringify({ ...s.rf, moreOpen: undefined })),
  };
}

function trackedAxesOf(mode) {
  return { award: ["award"], cash: ["cash"], both: ["cash", "award"] }[mode];
}

function initialSnapshotFrom(detail) {
  const snap = {};
  if (detail.cash) {
    snap.cash = { value: detail.cash.price_usd,
      detail: { price_level: detail.cash.price_level } };
  }
  if (detail.award) {
    snap.award = { value: detail.award.mileage_cost,
      detail: { source: detail.award.source, taxes: detail.award.total_taxes,
        taxes_known: detail.award.taxes_known, cpp: detail.award.cpp } };
  }
  if (detail.upgrade) {
    const pz = detail.upgrade.pz;
    const pn = detail.upgrade.pn;
    snap.upgrade = {
      value: (pz !== null && pz !== undefined) || (pn !== null && pn !== undefined)
        ? Math.max(pz || 0, pn || 0) : null,
      detail: { pz, pn } };
  }
  return snap;
}

async function saveWatch(s, detail, { toastLabel = null } = {}) {
  const watch = await request("/api/watches", {
    origin: s.origin, destination: s.dest,
    departure_date: s.date, cabin: s.cabin,
    programs: s.filters.programs.length ? s.filters.programs.join(",") : null,
    is_multicity: Boolean(s.multicity),
    expanded_airports: s.multicity ? JSON.stringify(s.expanded) : null,
    original_query: originalQueryOf(s),
    detail,
    tracked_axes: trackedAxesOf(s.mode),
    initial_snapshot: initialSnapshotFrom(detail),
  });
  toast(toastLabel || `Saved to Watching — re-prices nightly (${s.mode} axis).`, async () => {
    await api(`/api/watches/${watch.id}`, { method: "DELETE" });
  });
  return watch;
}

function detailActions(s, detail) {
  return [
    button("✈ Save to Trips", { variant: "primary", small: true, onclick: () => {
      openSaveToTripsDialog(detail, originalQueryOf(s));
    } }),
    button("☆ Watch", { small: true, onclick: async () => {
      try { await saveWatch(s, detail); closeDrawer(false); }
      catch (error) { announce(`Watch failed: ${error.message}`); }
    } }),
  ];
}

function openAwardDetail(s, awardRow, gathered) {
  /* pair the award with the cash row for the SAME itinerary — the full
     flight set must match, or a 2-leg award sharing one leg with another
     itinerary inherits that itinerary's times and price wholesale */
  const keys = awardFlightKeys(awardRow);
  const cashRow = (gathered.cash?.rows || []).find((r) => {
    const rk = (r.flight_numbers || []).map((n) => String(n).replace(/\s+/g, "").toUpperCase());
    return rk.length === keys.length && rk.every((k) => keys.includes(k));
  }) || null;
  const detail = buildDetail(s, { cashRow, awardRow, gathered });
  openSavedDetail({
    title: `${String(awardRow.source).toUpperCase()} · ${compactMiles(awardRow.mileage_cost)}`,
    detail,
    context: "search",
    actions: detailActions(s, detail),
  });
}

function openCashDetail(s, cashRow, gathered, pairedAward = undefined) {
  /* the unified row passes ITS award (exact itinerary pairing); the
     legacy loose match only backstops anchor-card clicks. undefined =
     derive; null = explicitly no award for this flight. */
  let awardRow = pairedAward;
  if (awardRow === undefined) {
    const awardRows = gathered.award?.rows || [];
    const rowKeys = (cashRow?.flight_numbers || []).map((n) => String(n).replace(/\s+/g, "").toUpperCase());
    const rowKey = rowKeys.join("+");
    awardRow = (gathered.award?.itineraries || []).find((row) =>
      awardFlightKeys(row).join("+") === rowKey)
      || awardRows.find((row) => awardFlightKeys(row).some((k) => rowKeys.includes(k)))
      || null;
  }
  const detail = buildDetail(s, { cashRow, awardRow, gathered });
  openSavedDetail({
    title: (cashRow?.flight_numbers || []).join(" ") || "Flight",
    detail,
    context: "search",
    actions: detailActions(s, detail),
  });
}

/* ------------------------------------------------------------- save row */

function saveRow(s, gathered) {
  return el("div", { class: "row", style: "margin-top:20px" },
    button("☆ Save search", { variant: "primary", onclick: async () => {
      try {
        /* the saved detail is the current best option in this mode — full
           payload, nothing dropped (PRD §3) */
        const awardBest = (gathered.award?.rows || [])[0] || null;
        const cashRows = gathered.cash?.rows || [];
        const cashBestRow = [...cashRows].sort((a, b) =>
          (a.price_usd ?? Infinity) - (b.price_usd ?? Infinity))[0] || null;
        const detail = buildDetail(s, {
          cashRow: s.mode === "award" ? null : cashBestRow,
          awardRow: s.mode === "cash" ? null : awardBest,
          gathered,
        });
        await saveWatch(s, detail);
      } catch (error) { announce(`Save failed: ${error.message}`); }
    } }),
    el("span", { class: "hint" },
      s.multicity
        ? `Saved multi-city searches store their expansion (${(s.expanded?.origin || []).length}×${(s.expanded?.destination || []).length} airports) and re-run identically.`
        : `Saved searches live in Watching and re-price nightly on the ${trackedAxesOf(s.mode).join(" + ")} ${trackedAxesOf(s.mode).length > 1 ? "axes" : "axis"}.`));
}

/* ========================================================== UPGRADES TAB
   United-only upgrade inventory over the local read model — zero network
   quota. All six tracked classes are first-class here: filterable,
   sortable, totalled (with deltas) in the band, annotated with award
   overlap, and expandable to per-key history in the slide-out. Stays a
   TAB, not a mode (locked decision). */

const UPG_CLASS_SHORT = {
  PZ: "Polaris upgrade", IN: "Saver business", PN: "GS/premier upgrade",
  RN: "Premium Plus upgrade", XN: "Saver economy", ZN: "Everyday economy",
};
const UPG_FRESH = [["", "Any age"], ["24", "Seen ≤ 24 h"],
  ["48", "Seen ≤ 48 h"], ["168", "Seen ≤ 7 d"]];
/* Class columns and recency read best biggest/newest first. */
const UPG_DESC_FIRST = new Set(["seen", ...FARE_ORDER]);

function upgradesState() {
  if (!state.upgrades) {
    state.upgrades = { origin: "", dest: "", flight: "", from: "", to: "",
      cls: "", minSeats: 1, fresh: "", sort: "date", desc: false, page: 1 };
  }
  return state.upgrades;
}

function upgradesFilterCount(u) {
  return [u.origin, u.dest, u.flight, u.from, u.to, u.cls, u.fresh]
    .filter(Boolean).length + (u.minSeats > 1 ? 1 : 0);
}

/* ▲2 / ▼1 movement vs the previous comparable export; null/0 renders nothing. */
function upgDelta(value) {
  if (value === null || value === undefined || Number(value) === 0) return null;
  const up = Number(value) > 0;
  return el("span", { class: `upg-d ${up ? "c-pos" : "c-neg"}`,
    title: "Change vs the previous comparable export" },
  `${up ? "▲" : "▼"}${number(Math.abs(Number(value)))}`);
}

async function renderUpgradesTab(host, token) {
  const u = upgradesState();
  let bandData = null;
  let flightsTotal = null;

  /* — filters. Text inputs apply on Enter or the Apply button; selects,
     dates and the stepper apply themselves on change. */
  const onEnter = (event) => { if (event.key === "Enter") apply(); };
  const origin = el("input", { class: "input", value: u.origin, placeholder: "any", style: "width:86px", onkeydown: onEnter });
  const dest = el("input", { class: "input", value: u.dest, placeholder: "any", style: "width:86px", onkeydown: onEnter });
  const flight = el("input", { class: "input", value: u.flight, placeholder: "UA__", style: "width:86px", onkeydown: onEnter });
  /* 2.1 E4: from/to use the SHARED r2 date picker — query surfaces carry
     no native <input type=date>. Empty = any; × clears. A pick or clear
     re-renders the tab (the picker label is built from state). */
  const upgDateField = (key) => {
    const proxy = {
      get date() { return u[key] || new Date().toISOString().slice(0, 10); },
      set date(value) { u[key] = value; },
    };
    const wrap = el("span", { class: "row", style: "gap:4px;align-items:center" });
    const picker = r2DatePicker(proxy, () => { u.page = 1; render(); });
    if (!u[key]) {
      const lbl = picker.querySelector(".r2-dpbtn span");
      if (lbl) lbl.textContent = "any";
    }
    wrap.append(picker);
    if (u[key]) {
      wrap.append(el("button", {
        class: "link", type: "button", title: "clear this date",
        onclick: () => { u[key] = ""; u.page = 1; render(); },
      }, "×"));
    }
    return wrap;
  };
  const from = upgDateField("from");
  const to = upgDateField("to");
  const cls = el("select", { class: "input", style: "width:180px", onchange: () => apply() },
    [["", "All classes"], ...FARE_ORDER.map((code) => [code, `${code} · ${UPG_CLASS_SHORT[code]}`])]
      .map(([value, label]) => el("option", { value, selected: u.cls === value }, label)));
  const fresh = el("select", { class: "input", style: "width:130px", onchange: () => apply() },
    UPG_FRESH.map(([value, label]) => el("option", { value, selected: u.fresh === value }, label)));
  const minSeats = stepper(u.minSeats, 1, 9, (value) => { u.minSeats = value; u.page = 1; paintTable(); });
  const resetBtn = button("Reset", { small: true, onclick: resetAll, title: "Clear every filter" });

  const strip = el("div", { class: "stat-strip stat-strip--upg" },
    ...FARE_ORDER.map((code) => el("div", { class: `mini cap-${lower(code)}` },
      el("div", { class: "mk" }, `${code} open`),
      el("div", { class: "mv" }, el("span", { class: "skel skel--line" })))),
    el("div", { class: "mini cap-total" },
      el("div", { class: "mk" }, "Flight-dates"),
      el("div", { class: "mv" }, el("span", { class: "skel skel--line" }))));
  const stripNote = el("div", { class: "hint upg-strip-note", hidden: true });
  const summaryText = el("span", { class: "hint" }, el("span", { class: "skel skel--line" }));
  const pagerTop = el("span", { class: "row" });
  const tableHost = el("div", {}, el("span", { class: "skel skel--line" }));

  host.append(
    el("div", { class: "toolbar" },
      field("Origin", origin), field("Dest", dest), field("Flight", flight),
      field("From date", from), field("To date", to), field("Class", cls),
      field("Freshness", fresh), field("Min seats", minSeats),
      button("Apply", { variant: "primary", onclick: apply }),
      resetBtn),
    el("div", { class: "hint" },
      "United PlusPoints & upgrade inventory · local read model, zero API quota · ",
      el("span", { class: "tt", "data-tt": "PZ IN PN RN XN ZN — the six classes from the Seats.aero CSV export, shown in fare-value order", tabindex: "0" }, "6 tracked classes"),
      " · click a stat to filter it, a column header to sort"),
    strip, stripNote,
    el("div", { class: "row row--between upg-summary" }, summaryText, pagerTop),
    tableHost);

  /* stat strip from the precomputed band: one actionable cell per class */
  api("/api/band").then((band) => {
    if (token !== state.renderToken) return;
    bandData = band;
    paintStrip();
  }).catch(() => { strip.hidden = true; });

  function paintStrip() {
    if (!bandData) return;
    clear(strip);
    (bandData.cells || []).forEach((cell) => {
      const code = cell.fare_class;
      const on = u.cls === code;
      strip.append(el("button", {
        type: "button",
        class: `mini mini--btn cap-${lower(code)}${on ? " is-on" : ""}`,
        "aria-pressed": String(on),
        title: `${FARE_MEANINGS[code] || code} — click to ${on ? "clear the class filter" : "show only flight-dates with this class open"}`,
        onclick: () => {
          u.cls = on ? "" : code;
          cls.value = u.cls;
          u.page = 1;
          paintStrip();
          paintTable();
        },
      },
      el("div", { class: "mk" }, `${code} open`),
      el("div", { class: "mv" },
        cell.total === null || cell.total === undefined ? EMDASH : number(cell.total),
        upgDelta(cell.delta)),
      el("div", { class: "ms" }, UPG_CLASS_SHORT[code] || "")));
    });
    strip.append(el("div", { class: "mini cap-total" },
      el("div", { class: "mk" }, "Flight-dates"),
      el("div", { class: "mv", "data-flights": "1" },
        flightsTotal === null || flightsTotal === undefined ? EMDASH : number(flightsTotal)),
      el("div", { class: "ms" }, "tracked in the model")));
    stripNote.hidden = !(bandData.comparable === false && bandData.reason);
    if (!stripNote.hidden) stripNote.textContent = `Deltas hidden — ${bandData.reason}.`;
  }

  function apply() {
    Object.assign(u, {
      origin: origin.value.trim().toUpperCase(),
      dest: dest.value.trim().toUpperCase(),
      flight: flight.value.trim().toUpperCase(),
      /* u.from / u.to are maintained by the shared date pickers (E4) */
      cls: cls.value, fresh: fresh.value, page: 1,
    });
    paintStrip();
    paintTable();
  }

  function resetAll() {
    Object.assign(u, { origin: "", dest: "", flight: "", from: "", to: "",
      cls: "", minSeats: 1, fresh: "", page: 1 });
    render();
  }

  function sortLabel() {
    const names = { date: "date", flight: "flight", route: "route", seen: "last seen" };
    return `${names[u.sort] || u.sort} ${u.desc ? "↓" : "↑"}`;
  }

  function pager(data) {
    return el("span", { class: "row", style: "gap:8px" },
      button("← Prev", { small: true, disabled: u.page <= 1, onclick: () => { u.page -= 1; paintTable(); } }),
      el("span", { class: "hint mono" }, `${data.page} / ${data.pages}`),
      button("Next →", { small: true, disabled: data.page >= data.pages, onclick: () => { u.page += 1; paintTable(); } }));
  }

  /* Header cell that carries the server-side sort; class columns explain
     themselves via the fare-class glossary meanings. */
  function sortTh(labelText, key, { num = false, title = null } = {}) {
    if (!key) return el("th", { class: num ? "num" : null, title }, labelText);
    const active = u.sort === key;
    return el("th", {
      class: `${num ? "num " : ""}th-sort${active ? " is-on" : ""}`,
      "aria-sort": active ? (u.desc ? "descending" : "ascending") : null,
    }, el("button", {
      type: "button", class: "th-sort-btn", title: title || `Sort by ${labelText}`,
      onclick: () => {
        if (u.sort === key) u.desc = !u.desc;
        else { u.sort = key; u.desc = UPG_DESC_FIRST.has(key); }
        u.page = 1;
        paintTable();
      },
    }, labelText, el("span", { class: "th-arrow", "aria-hidden": "true" },
      active ? (u.desc ? "▼" : "▲") : "↕")));
  }

  async function paintTable() {
    resetBtn.hidden = upgradesFilterCount(u) === 0;
    clear(tableHost).append(el("span", { class: "skel skel--line" }));
    const params = new URLSearchParams({ page: String(u.page), sort: u.sort });
    if (u.desc) params.set("desc", "true");
    if (u.origin) params.set("origin", u.origin);
    if (u.dest) params.set("dest", u.dest);
    if (u.flight) params.set("flight", u.flight);
    if (u.from) params.set("date_from", u.from);
    if (u.to) params.set("date_to", u.to);
    if (u.cls) params.set("has_class", u.cls);
    if (u.fresh) params.set("fresh", u.fresh);
    if (u.minSeats > 1) params.set("min_seats", String(u.minSeats));
    let data;
    try { data = await api(`/api/inventory/flights?${params}`); }
    catch (error) {
      clear(tableHost).append(notice(`Inventory failed: ${error.message}`, "neg"));
      return;
    }
    if (token !== state.renderToken) return;
    flightsTotal = data.total_all;
    const flightsCell = strip.querySelector("[data-flights]");
    if (flightsCell) {
      flightsCell.textContent = flightsTotal === null || flightsTotal === undefined
        ? EMDASH : number(flightsTotal);
    }

    const filters = upgradesFilterCount(u);
    clear(summaryText).append(
      el("strong", { class: "text-hi" }, number(data.total)),
      ` flight-date${data.total === 1 ? "" : "s"}`,
      filters && data.total_all !== null && data.total !== data.total_all
        ? ` · filtered from ${number(data.total_all)}` : "",
      data.stale_hidden ? ` · ${number(data.stale_hidden)} stale hidden` : "",
      ` · sorted by ${sortLabel()}`);
    clear(pagerTop);
    if (data.pages > 1) pagerTop.append(pager(data));

    clear(tableHost);
    const rows = data.rows || [];
    if (!rows.length) {
      tableHost.append(emptyState(
        filters ? "No flight-dates match these filters."
          : "No inventory yet — run an ingest to load a Seats.aero export.",
        filters ? button("Reset filters", { small: true, onclick: resetAll }) : null,
        { inline: true }));
      return;
    }
    const tbody = el("tbody", {});
    rows.forEach((row) => {
      const cells = FARE_ORDER.map((code) => {
        const seats = row[`c_${lower(code)}`];
        let value;
        if (seats === null || seats === undefined) {
          value = el("span", { class: "state-absent" }, EMDASH);
        } else if (Number(seats) === 0) {
          value = el("span", { class: "state-zero" }, "0");
        } else {
          value = el("span", {
            class: code === "PZ" ? "chip chip-solid-pz" : `chip chip-${lower(code)}`,
          }, number(seats));
        }
        return el("td", { class: "num" }, value, upgDelta(row[`d_${lower(code)}`]));
      });
      const awards = row.awards || [];
      let awardCell;
      if (!awards.length) {
        awardCell = el("span", { class: "state-absent" }, EMDASH);
      } else {
        const best = awards[0];
        awardCell = el("span", {
          class: "chip chip-in",
          title: awards.map((a) =>
            `${a.source || "award"}${a.cabin ? ` ${a.cabin}` : ""}: ${compactMiles(a.mileage_cost)} mi`
            + (Number(a.taxes_known) === 1 ? ` + ${money(a.total_taxes, "USD", 0)}` : " + $?")).join("\n"),
        }, `${compactMiles(best.mileage_cost)}${awards.length > 1 ? ` +${awards.length - 1}` : ""}`);
      }
      const tr = el("tr", {
        onclick: () => openInventorySlideOut(row),
        tabindex: "0",
        onkeydown: (event) => {
          if (["Enter", " "].includes(event.key)) { event.preventDefault(); openInventorySlideOut(row); }
        },
      },
      el("td", {},
        el("div", { class: "apt" }, row.flight_number),
        row.aircraft ? el("div", { class: "upg-sub" }, row.aircraft) : null),
      el("td", { class: "mono" }, `${row.origin} → ${row.destination}`),
      el("td", {}, fmtDate(row.departure_date)),
      ...cells,
      el("td", { class: "num" }, awardCell),
      el("td", { class: "text-faint" }, row.last_seen_raw || ago(row.last_seen_at)));
      tbody.append(tr);
    });
    tableHost.append(
      el("div", { class: "table-scroll" },
        el("table", { class: "data" },
          el("thead", {}, el("tr", {},
            sortTh("Flight", "flight"),
            sortTh("Route", "route"),
            sortTh("Date", "date"),
            ...FARE_ORDER.map((code) => sortTh(code, code, { num: true, title: FARE_MEANINGS[code] })),
            el("th", { class: "num", title: "Cheapest award option on the same route & date, from the award overlay" }, "Award"),
            sortTh("Last seen", "seen"))),
          tbody)),
      el("div", { class: "row row--between", style: "margin-top:12px" },
        el("span", { class: "hint" },
          `${number(data.total)} flight-date${data.total === 1 ? "" : "s"} · page ${data.page} of ${data.pages}`),
        pager(data)));
  }

  await paintTable();
}

/* Upgrades row slide-out: overview, award overlap, and per-class rows that
   expand into the tracked history (sparkline + pattern stats) on demand. */
function openInventorySlideOut(row) {
  const naturalKey = (code) => [row.departure_date, row.flight_number,
    row.origin, row.destination, code].join("|");

  function classBlock(code) {
    const seats = row[`c_${lower(code)}`];
    const observed = seats !== null && seats !== undefined;
    const valueNode = !observed
      ? el("span", { class: "state-absent" }, `${EMDASH} never observed`)
      : Number(seats) === 0
        ? el("span", { class: "state-zero" }, "0 · observed empty")
        : el("span", { class: `c-${lower(code)}` }, plural(seats, "seat"));
    if (!observed) {
      return [el("div", { class: "upg-class-head" }, fareChip(code),
        el("span", { class: "upg-class-val" }, valueNode))];
    }
    const detail = el("div", { class: "upg-class-detail", hidden: true });
    let loaded = false;
    const head = el("button", {
      type: "button", class: "upg-class-head upg-class-head--btn",
      "aria-expanded": "false",
      onclick: async () => {
        const open = detail.hidden;
        detail.hidden = !open;
        head.setAttribute("aria-expanded", String(open));
        if (!open || loaded) return;
        loaded = true;
        clear(detail).append(el("span", { class: "skel skel--line" }));
        const qs = new URLSearchParams({ date: row.departure_date,
          flight: row.flight_number, origin: row.origin, dest: row.destination,
          fare_class: code });
        let history = null;
        let patterns = null;
        try {
          [history, patterns] = await Promise.all([
            apiOptional(`/api/observations/${encodeURIComponent(naturalKey(code))}/history`),
            apiOptional(`/api/patterns?${qs}`),
          ]);
        } catch (error) {
          clear(detail).append(el("div", { class: "hint" }, `History failed: ${error.message}`));
          loaded = false;
          return;
        }
        clear(detail);
        if (!history) {
          detail.append(el("div", { class: "hint" }, "No tracked history for this class."));
          return;
        }
        const spark = sparklineSvg((history.series || []).map((s) => s.seats),
          { tone: lower(code), width: 180, height: 26 });
        if (spark) {
          detail.append(el("div", { class: "upg-sparkwrap" }, spark,
            el("span", { class: "hint" }, "seats per snapshot")));
        }
        detail.append(el("div", { class: "kv" },
          kvRow("Current", plural(history.current_seats ?? 0, "seat")),
          history.previous_seats === null || history.previous_seats === undefined
            ? null
            : kvRow("Previous export", el("span", {}, number(history.previous_seats),
              " ", upgDelta(history.delta))),
          kvRow("Peak observed", plural(history.peak_seats ?? 0, "seat")),
          kvRow("First tracked", fmtStamp(history.first_seen_at)),
          kvRow("Snapshots", number((history.series || []).length))));
        if (patterns) {
          if (patterns.gated) {
            detail.append(el("div", { class: "hint" }, patterns.note));
          } else {
            const bits = [patterns.availability_label];
            if (patterns.zero_streak) {
              bits.push(`zero for the last ${plural(patterns.zero_streak, "snapshot")}`);
            }
            if (patterns.typical_days_before_departure !== undefined) {
              bits.push(`typically appears ~${patterns.typical_days_before_departure}d before departure`);
            }
            detail.append(el("div", { class: "hint" }, bits.join(" · ")));
          }
        }
      },
    }, fareChip(code),
    el("span", { class: "upg-class-val" }, valueNode, upgDelta(row[`d_${lower(code)}`])),
    el("span", { class: "upg-chev", "aria-hidden": "true" }, "▸"));
    return [head, detail];
  }

  openSlideOut(row.flight_number, async (body) => {
    body.append(el("div", { class: "drawer-section" },
      el("div", { class: "kv" },
        kvRow("Route", `${row.origin} → ${row.destination}`),
        kvRow("Date", fmtDateFull(row.departure_date)),
        row.aircraft ? kvRow("Aircraft", row.aircraft) : null,
        kvRow("Last seen", row.last_seen_raw || ago(row.last_seen_at)))));

    const awards = row.awards || [];
    if (awards.length) {
      const kv = el("div", { class: "kv" });
      awards.forEach((a) => kv.append(el("div", { class: "kv-row" },
        el("span", { class: "k" }, `${a.source || "award"}${a.cabin ? ` · ${a.cabin}` : ""}`),
        el("span", { class: "v" },
          el("span", { class: "mono" }, `${compactMiles(a.mileage_cost)} mi`),
          el("span", { class: "text-dim" }, Number(a.taxes_known) === 1
            ? ` + ${money(a.total_taxes, "USD", 2)}` : " + $?")))));
      body.append(el("div", { class: "drawer-section" },
        eyebrow("Award overlap · same route & date"), kv));
    }

    const classes = el("div", { class: "drawer-section" },
      eyebrow("Classes · fare value order"),
      el("div", { class: "hint", style: "margin:2px 0 6px" },
        "Click an observed class for its tracked history."));
    FARE_ORDER.forEach((code) => classes.append(...classBlock(code)));
    body.append(classes);
    body.append(el("div", { class: "drawer-section row" },
      button("⌕ Search this route", { small: true, onclick: () => {
        const s = searchState();
        s.origin = row.origin;
        s.dest = row.destination;
        s.date = row.departure_date;
        s.results = null;
        s.tab = "route";
        closeDrawer(false);
        setView("search");
      } }),
      button("Watch route", { small: true, onclick: async () => {
        try {
          await request("/api/watches", {
            origin: row.origin, destination: row.destination,
            departure_date: row.departure_date, cabin: "business",
            upgrade_alert_any: true,
          });
          announce("Added to Watching.");
        } catch (error) { announce(`Watch failed: ${error.message}`); }
      } })));
  }, { sub: `${row.origin} → ${row.destination} · ${fmtDate(row.departure_date)}` });
}
