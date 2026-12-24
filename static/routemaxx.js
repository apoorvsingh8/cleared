"use strict";
/* RouteMaxx 2.0 — the bidirectional hub solver (PRO).

   Two independently-searched hub categories — DEPARTURE hubs near the
   origin (purple), ARRIVAL hubs near the destination (pink) — and four
   journey shapes: direct, departure-hub, arrival-hub, both-ends. Legs are
   configured by ROLE (long-haul vs connector hops); the long-haul is the
   greatest-distance leg wherever it sits.

   Page: three numbered sections → go bar → distinct results zone with a
   sortable/filterable table; row click opens the 520px drawer.
   rmxOpenDetail(journey, opts) stays the shared journey drawer — trips.js
   opens saved options through it (1.x journeys are normalised on entry).

   Loaded before app.js; globals (el, api, state, …) resolve at call time. */

function r2State() {
  if (!state.rmx2) {
    state.rmx2 = {
      origin: "", originName: "", dest: "", destName: "", date: isoPlusDays(45),
      longHaul: { cash: true, award: true, cabins: ["business", "first"] },
      connector: { cash: true, award: true, cabins: ["economy"] },
      cats: {
        dep: { on: true, hubs: null, wider: false, error: null },
        arr: { on: true, hubs: null, wider: false, error: null },
      },
      hubsFor: "",              // `${origin}|${dest}` the lists were ranked for
      maxStops: 2,
      result: null, searching: false, lastQuery: null,
      q: "", sort: "pocket",
      filters: { pay: { aw: 1, bl: 1, ca: 1 }, hub: { dep: 1, arr: 1, both: 1, dir: 1 }, stops: null },
      tab: "solve",
    };
  }
  return state.rmx2;
}

const R2_PROGRAMS = {
  united: "United", lufthansa: "Miles & More", aeroplan: "Aeroplan",
  turkish: "Miles&Smiles", singapore: "KrisFlyer", lifemiles: "LifeMiles",
};
const R2_PAY_LABEL = { aw: "All award", bl: "Blended", ca: "All cash" };
const R2_HUB_LABEL = { dir: "★ Direct", dep: "Departure hub", arr: "Arrival hub", both: "Both ends" };

function r2Program(code) { return R2_PROGRAMS[code] || code || EMDASH; }
function r2Cabin(word) { return word ? word.charAt(0).toUpperCase() + word.slice(1) : EMDASH; }
function r2Dur(minutes) {
  if (minutes == null) return EMDASH;
  return `${Math.floor(minutes / 60)}h${String(minutes % 60).padStart(2, "0")}`;
}
function r2Hm(v) { return v ? String(v).slice(11, 16) : null; }
function r2Ts(v) {
  if (!v) return null;
  const d = new Date(String(v).replace(" ", "T").replace(/Z$/i, ""));
  return Number.isNaN(+d) ? null : +d;
}
function r2DayLabel(v) {
  const ts = r2Ts(String(v || "").slice(0, 10) + "T12:00");
  if (ts == null) return "";
  const d = new Date(ts);
  const DN = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const MN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${DN[d.getDay()]} ${d.getDate()} ${MN[d.getMonth()]}`;
}
function r2DayDiff(fromLocal, toLocal) {
  const a = r2Ts(String(fromLocal || "").slice(0, 10) + "T00:00");
  const b = r2Ts(String(toLocal || "").slice(0, 10) + "T00:00");
  if (a == null || b == null) return 0;
  return Math.round((b - a) / 86400000);
}

/* ------------------------------------------------- journey view helpers */

/* Normalise a 1.x saved journey (positioning/trunk, singular connection)
   into the 2.0 shape so the one drawer serves both. */
function r2Normalize(j) {
  if (j.shape && j.hubs) return j;
  const legs = (j.legs || []).map((leg) => ({
    ...leg,
    role: leg.role === "trunk" ? "long_haul"
      : leg.role === "positioning" ? "connector" : (leg.role || "long_haul"),
    hop_end: leg.role === "positioning" ? "departure" : leg.hop_end,
  }));
  return {
    ...j,
    legs,
    shape: j.hub ? "dep" : "direct",
    hubs: { dep: j.hub || null, arr: null },
    connections: j.connections || (j.connection ? [j.connection] : []),
  };
}

function r2PayType(j) {
  const kinds = (j.legs || []).map((l) => l.priced_as);
  if (kinds.every((k) => k === "award")) return "aw";
  if (kinds.every((k) => k === "cash")) return "ca";
  return "bl";
}
function r2HubKind(j) {
  return { direct: "dir", dep: "dep", arr: "arr", both: "both" }[j.shape] || "dir";
}
function r2LongHaulLeg(j) {
  return (j.legs || []).find((l) => l.role === "long_haul") || (j.legs || [])[0];
}
function r2AwardLegs(j) {
  return (j.legs || []).filter((l) => l.priced_as === "award");
}

/* Which cpp headlines: blended when a cabin-matched baseline exists, else a
   single award leg's own cabin-matched per-leg cpp, else nothing. */
function r2HeadlineCpp(j) {
  const t = j.totals || {};
  const awardLegs = r2AwardLegs(j);
  if (t.blended_cpp != null) {
    return { cpp: t.blended_cpp, label: awardLegs.length > 1 ? "blended cpp" : "cpp vs all-cash" };
  }
  const withCpp = awardLegs.filter((l) => l.cost?.cpp != null);
  if (withCpp.length === 1) {
    return { cpp: withCpp[0].cost.cpp, label: "cpp on the award leg", perLeg: withCpp[0] };
  }
  return null;
}

/* ★ Fixed-field subline: cabin · flights · carriers · aircraft, always in
   that order; a missing value renders a dimmed — in its slot (E1). */
function r2Subline(j) {
  const legs = j.legs || [];
  const cabins = legs.map((l) => r2Cabin(l.cabin)).filter((c) => c !== EMDASH);
  const segs = legs.flatMap((l) => l.segments || []);
  const flights = segs.map((s) => (s.flight_number || "").replace(/\s+/g, "")).filter(Boolean);
  const carriers = [...new Set(segs.map((s) => s.marketing_carrier || s.operating_carrier).filter(Boolean))];
  const aircraft = [...new Set(segs.map((s) => s.aircraft).filter(Boolean))]
    .map((a) => String(a).replace(/^(Boeing|Airbus)\s+/i, ""));
  const slot = (arr, joiner) => (arr.length
    ? el("span", { class: "f" }, arr.join(joiner))
    : el("span", { class: "na" }, EMDASH));
  const sep = () => el("span", { class: "na" }, " · ");
  return el("div", { class: "r2-msub mono" },
    slot(cabins, " / "), sep(), slot(flights, "+"), sep(),
    slot(carriers, ", "), sep(), slot(aircraft, " / "));
}

function r2SearchText(j) {
  const segs = (j.legs || []).flatMap((l) => l.segments || []);
  const bits = [
    j.origin, j.destination, j.hubs?.dep, j.hubs?.arr,
    ...segs.map((s) => s.flight_number), ...segs.map((s) => (s.flight_number || "").replace(/\s+/g, "")),
    ...segs.map((s) => s.marketing_carrier), ...segs.map((s) => s.operating_carrier),
    ...segs.map((s) => s.aircraft), ...segs.map((s) => s.dep_airport), ...segs.map((s) => s.arr_airport),
    ...(j.legs || []).map((l) => l.cost?.program), ...(j.legs || []).map((l) => r2Program(l.cost?.program)),
  ];
  return bits.filter(Boolean).join(" ").toLowerCase();
}

function r2SortValue(j, key) {
  const t = j.totals || {};
  const first = (j.legs || [])[0] || {};
  const last = (j.legs || [])[(j.legs || []).length - 1] || {};
  switch (key) {
    case "pocket": return t.out_of_pocket ?? Infinity;
    case "value": return t.value_saved_ranked ?? -Infinity;
    case "miles": return t.miles_used ?? Infinity;
    case "dur": return t.elapsed_min ?? Infinity;
    case "dep": return r2Ts(first.dep_time_local) ?? Infinity;
    case "arr": return r2Ts(last.arr_time_local) ?? Infinity;
    case "stops": return t.total_stops ?? Infinity;
    case "cpp": return r2HeadlineCpp(j)?.cpp ?? -Infinity;
    default: return t.out_of_pocket ?? Infinity;
  }
}
const R2_SORT_DESC = { value: true, cpp: true };

/* ------------------------------------------------------------------ page */

async function renderRouteMaxx(root, token) {
  const s = r2State();
  const page = el("div", { class: "page page--wide r2" });
  root.append(page);

  page.append(el("div", { class: "rmx-hero" },
    el("div", { class: "rmx-title-row" },
      el("h1", {}, "RouteMaxx"),
      el("span", { class: "pro-tag" }, "PRO")),
    el("div", { class: "tagline" },
      "Bridge the gap between where you are and where the award is — connect through a hub near your ",
      el("b", { style: "color:var(--dep)" }, "departure"),
      " or near your ",
      el("b", { style: "color:var(--arr)" }, "arrival"),
      ", priced across cash and points.")));

  /* Solve | History (History feature): the solve view is untouched; the
     History tab is the store's browse surface — zero API cost. */
  s.tab = s.tab || "solve";
  const tabs = el("div", { class: "tabs" });
  const host = el("div", {});
  page.append(tabs, host);
  let builderSlot = null;
  let resultsSlot = null;
  const defs = [{ id: "solve", label: "Solve" }, { id: "history", label: "History" }];
  const paintTabs = () => {
    clear(tabs);
    defs.forEach((def) => tabs.append(el("button", {
      class: `tab${s.tab === def.id ? " tab--active" : ""}`, type: "button",
      onclick: () => { s.tab = def.id; paintTabs(); paintTab(); },
    }, def.label)));
  };
  const paintTab = () => {
    clear(host);
    builderSlot = resultsSlot = null;
    if (s.tab === "history") {
      const indexHost = el("div", {});
      host.append(indexHost);
      hxRenderHistory(indexHost, token);
      return;
    }
    builderSlot = el("div", {});
    resultsSlot = el("div", {});
    host.append(builderSlot, resultsSlot);
    r2PaintBuilder(builderSlot, resultsSlot);
    r2PaintResults(resultsSlot);
  };
  paintTabs();
  paintTab();

  if (s.tab === "solve" && (s.origin || s.dest)
      && s.hubsFor !== `${s.origin}|${s.dest}`) {
    await r2LoadHubs();
    if (token !== state.renderToken) return;
    if (!builderSlot) return;   // the user switched to History mid-load
    /* This deferred repaint REPLACES the endpoint inputs. If the user has
       already started typing in one (seeded endpoints + a slow hubs fetch),
       repainting destroys their keystrokes and the open suggest drop —
       a lost-typing race the v1.5 acceptance runs caught. Skip it: their
       eventual pick re-runs load+repaint via syncEndpoint (item 37 path). */
    const active = document.activeElement;
    if (builderSlot.contains(active)
        && active.matches(".ac-wrap input")) return;
    r2PaintBuilder(builderSlot, resultsSlot);
  }
}

/* Auto hub discovery (item 37 — never regress): fires the moment an
   endpoint RESOLVES, including the type-city-then-CLICK-suggestion path.
   Departure hubs need only the origin; arrival hubs rank once the
   destination is known. No manual step, no "select a hub" error. */
async function r2LoadHubs() {
  const s = r2State();
  if (!s.origin && !s.dest) return;
  const key = `${s.origin}|${s.dest}`;
  try {
    const params = new URLSearchParams();
    if (s.origin) params.set("origin", s.origin);
    if (s.dest) params.set("destination", s.dest);
    const data = await api(`/api/routemaxx/hubs2?${params}`);
    const takeover = (cat, payload) => {
      const held = new Map((cat.hubs || []).map((h) => [h.iata, h]));
      /* auto-selection (top-N by rank) stays authoritative until the user
         toggles a chip themselves; after that their picks survive re-ranks */
      cat.hubs = (payload.hubs || []).map((h) => ({
        ...h,
        selected: cat.touched && cat.hubs && held.has(h.iata)
          ? held.get(h.iata).selected : Boolean(h.preselected),
      }));
      // manual adds survive a re-rank
      for (const h of held.values()) {
        if (h.manual && !cat.hubs.some((x) => x.iata === h.iata)) cat.hubs.push(h);
      }
      cat.error = null;
    };
    takeover(s.cats.dep, data.departure || { hubs: [] });
    takeover(s.cats.arr, data.arrival || { hubs: [] });
    if (s.origin && !(data.departure?.hubs || []).length) {
      s.cats.dep.error = `couldn't rank departure hubs for ${s.origin}`;
    }
    if (s.dest && !(data.arrival?.hubs || []).length) {
      s.cats.arr.error = `couldn't rank arrival hubs for ${s.dest}`;
    }
    s.hubsFor = key;
  } catch (err) {
    s.cats.dep.error = s.cats.arr.error = `hub ranking failed — ${err.message || err}`;
    s.hubsFor = key;
  }
}

function r2SelectedHubs(catKey) {
  const cat = r2State().cats[catKey];
  if (!cat.on) return [];
  return (cat.hubs || []).filter((h) => h.selected).map((h) => h.iata);
}

/* resolved airport display name for the sub-line under an endpoint field */
async function r2ResolveName(code) {
  try {
    const data = await api(`/api/airports/suggest?q=${encodeURIComponent(code)}`);
    for (const sug of data.suggestions || []) {
      if (sug.type === "region" && sug.code === code) {
        return `${sug.name} · ${(sug.airports || []).length} airports`;
      }
      for (const ap of sug.airports || []) {
        if (ap.iata === code) return ap.name || sug.name || "";
      }
    }
  } catch (_) { /* cosmetic only */ }
  return "";
}

/* --------------------------------------------------------------- builder */

function r2PaintBuilder(slot, resultsSlot) {
  const s = r2State();
  clear(slot);
  const repaint = () => {
    /* Never rebuild the form while the user is typing an ENDPOINT: an
       async hub load finishing mid-type destroys keystrokes and the open
       suggest drop — the typing twin of the 1.0 mid-click regression
       documented below (v1.5). Scoped to the autocomplete inputs only:
       other controls (manual +hub Enter, chips, steppers) repaint as the
       direct response to their own gesture. */
    const active = document.activeElement;
    if (slot.contains(active) && active.matches(".ac-wrap input")) return;
    r2PaintBuilder(slot, resultsSlot);
  };

  /* -------------------------------------------- ① WHERE AND WHEN */
  /* Endpoint resolution (the auto-hub-discovery trigger):
     - Picking a suggestion always wins and syncs immediately.
     - A typed value only counts if it is exactly 3 letters or a known
       multicity code — "MILAN" must never be treated as a code.
     - The blur-driven change sync is DELAYED and yields to a suggestion
       click: blur fires before the dropdown's onclick, and repainting in
       between would destroy the button mid-click (the 1.0 regression). */
  let pickedAt = 0;
  const resolvedCode = (wrap) => {
    const code = wrap.iata();
    if (!code) return null;
    return (/^[A-Z]{3}$/.test(code) || wrap.isMulticity()) ? code : null;
  };
  const syncEndpoint = async (which, wrap) => {
    const code = resolvedCode(wrap);
    if (!code || code === s[which]) return;
    s[which] = code;
    s[which === "origin" ? "originName" : "destName"] = "";
    r2ResolveName(code).then((name) => {
      s[which === "origin" ? "originName" : "destName"] = name;
      const sub = slot.querySelector(`.r2-sub-${which}`);
      if (sub) sub.textContent = name || " ";
    });
    await r2LoadHubs();
    repaint();
  };
  const originIn = airportInput("Milan or MXP…", s.origin, () => {
    pickedAt = Date.now(); syncEndpoint("origin", originIn);
  });
  const destIn = airportInput("Frankfurt or FRA…", s.dest, () => {
    pickedAt = Date.now(); syncEndpoint("dest", destIn);
  });
  const deferToPick = (which, wrap) => () => setTimeout(() => {
    if (Date.now() - pickedAt > 400) syncEndpoint(which, wrap);
  }, 300);
  originIn.input.addEventListener("change", deferToPick("origin", originIn));
  destIn.input.addEventListener("change", deferToPick("dest", destIn));

  const fld = (label, control, subText, subClass = "") => el("div", { class: "r2-fld" },
    el("div", { class: "k" }, label),
    el("div", { class: "ctl" }, control),
    el("div", { class: `sub ${subClass}` }, subText || " "));

  const sect1 = el("div", { class: "r2-sect r2-sect--primary" },
    el("div", { class: "r2-sh" },
      el("span", { class: "n" }, "1"), el("span", { class: "t" }, "Where and when")),
    el("div", { class: "r2-qrow" },
      fld("From", originIn, s.originName, "r2-sub-origin"),
      el("div", { class: "r2-swapwrap" },
        el("div", { class: "k" }, " "),
        el("div", {
          class: "r2-swap", role: "button", tabindex: "0", title: "swap endpoints",
          onclick: async () => {
            [s.origin, s.dest] = [s.dest, s.origin];
            [s.originName, s.destName] = [s.destName, s.originName];
            await r2LoadHubs(); repaint();
          },
        }, "⇄")),
      fld("To", destIn, s.destName, "r2-sub-dest"),
      fld("Date", r2DatePicker(s, repaint), "departure date")));

  /* -------------------------------------------- ② HOW TO PRICE IT */
  const rolePanel = (key, title, hint) => {
    const role = s[key];
    const check = (cls, label, prop) => el("div", {
      class: `r2-opt ${cls}${role[prop] ? " on" : ""}`,
      role: "checkbox", "aria-checked": String(Boolean(role[prop])), tabindex: "0",
      onclick: () => {
        role[prop] = !role[prop];
        if (!role.cash && !role.award) { role[prop] = true; toast("At least one of Cash/Award per role."); }
        repaint();
      },
    }, el("span", { class: "bx" }, role[prop] ? "✓" : ""), label);
    const cab = (word) => el("div", {
      class: `r2-opt cb${role.cabins.includes(word) ? " on" : ""}`,
      role: "checkbox", "aria-checked": String(role.cabins.includes(word)), tabindex: "0",
      onclick: () => {
        const at = role.cabins.indexOf(word);
        if (at >= 0) {
          if (role.cabins.length > 1) role.cabins.splice(at, 1);
          else toast("At least one cabin per role.");
        } else role.cabins.push(word);
        repaint();
      },
    }, el("span", { class: "bx" }, role.cabins.includes(word) ? "✓" : ""), r2Cabin(word));
    return el("div", { class: "r2-role" },
      el("div", { class: "rh" }, el("span", { class: "t" }, title), el("span", { class: "d" }, hint)),
      el("div", { class: "mk" }, "Price with"),
      el("div", { class: "r2-opts" }, check("ca", "Cash", "cash"), check("aw", "Award", "award")),
      el("div", { class: "mk" }, "Cabin"),
      el("div", { class: "r2-opts" }, cab("economy"), cab("premium"), cab("business"), cab("first")));
  };
  const sect2 = el("div", { class: "r2-sect" },
    el("div", { class: "r2-sh" },
      el("span", { class: "n" }, "2"), el("span", { class: "t" }, "How to price it"),
      el("span", { class: "hint" }, "roles apply wherever the leg sits")),
    el("div", { class: "r2-roles" },
      rolePanel("longHaul", "Long-haul leg", "the main flight"),
      rolePanel("connector", "Connector hops", "the short bridging flights")));

  /* -------------------------------------------- ③ WHERE TO CONNECT */
  const catPanel = (catKey, title, near) => {
    const cat = s.cats[catKey];
    const other = s.cats[catKey === "dep" ? "arr" : "dep"];
    const toggle = el("span", {
      class: `r2-tgl${cat.on ? " on" : ""}`, role: "switch",
      "aria-checked": String(cat.on), tabindex: "0", "aria-label": `${title} on/off`,
      onclick: () => {
        if (cat.on && !other.on) { toast("At least one hub category must stay on."); return; }
        cat.on = !cat.on; repaint();
      },
    });
    const chips = el("div", { class: "r2-hubs" });
    const tier1 = (cat.hubs || []).filter((h) => h.tier !== 2);
    const tier2 = (cat.hubs || []).filter((h) => h.tier === 2);
    const shown = cat.wider ? (cat.hubs || []) : tier1;
    shown.forEach((h) => chips.append(el("button", {
      class: `r2-hub${h.selected ? "" : " off"}`, type: "button",
      title: `${h.city || h.iata}${h.gateway ? " · intercontinental gateway" : ""} · ${number(h.distance_km)} km`,
      onclick: () => { h.selected = !h.selected; cat.touched = true; repaint(); },
    }, h.iata, el("span", { class: "t" }, h.est_label || EMDASH))));
    /* + hub — manual IATA add into THIS category */
    const addBtn = el("button", { class: "r2-hub add", type: "button" }, "+ hub");
    addBtn.onclick = () => {
      const input = el("input", { placeholder: "IATA", maxlength: "3", "aria-label": `add ${title}` });
      addBtn.replaceWith(el("span", { class: "r2-hub add" }, input));
      input.focus();
      input.onkeydown = async (ev) => {
        if (ev.key !== "Enter") return;
        const code = input.value.trim().toUpperCase();
        if (!/^[A-Z]{3}$/.test(code)) return;
        try {
          const anchor = catKey === "dep" ? s.origin : s.dest;
          const hub = await api(`/api/routemaxx/hub2?anchor=${encodeURIComponent(anchor)}&iata=${code}`
            + `&origin=${encodeURIComponent(s.origin)}&destination=${encodeURIComponent(s.dest)}`);
          cat.touched = true;
          const held = (cat.hubs || []).find((h) => h.iata === hub.iata);
          if (held) {
            /* already a (possibly hidden tier-2) candidate: adding it by
               hand means "use this one" — select it and surface it */
            held.selected = true;
            held.tier = 1;
          } else {
            cat.hubs = cat.hubs || [];
            cat.hubs.push({ ...hub, selected: true, manual: true });
            cat.hubs.sort((a, b) => (a.distance_km ?? 1e9) - (b.distance_km ?? 1e9));
          }
          repaint();
        } catch (err) { toast(String(err.message || err)); }
      };
      input.onblur = () => setTimeout(repaint, 150);
    };
    chips.append(addBtn);
    if (tier2.length && !cat.wider) {
      chips.append(el("button", {
        class: "r2-wider", type: "button",
        onclick: () => { cat.wider = true; repaint(); },
      }, `⋮ wider (${tier2.length})`));
    }
    const count = (cat.hubs || []).filter((h) => h.selected).length;
    const body = [];
    if (!cat.hubs && near) body.push(el("span", { class: "r2-fresh" }, "ranking hubs…"));
    if (!near) body.push(el("span", { class: "r2-fresh" }, catKey === "dep" ? "set an origin" : "set a destination"));
    if (cat.error) body.push(el("span", { class: "r2-fresh", style: "color:var(--warn)" }, cat.error));
    return el("div", { class: `r2-hcat ${catKey}${cat.on ? "" : " r2-off"}` },
      el("div", { class: "hch" },
        toggle,
        el("span", { class: "t" }, title),
        el("span", { class: "d" }, near ? `near ${near}` : ""),
        el("span", { class: "cnt mono" }, cat.hubs ? `${count} on` : "")),
      ...body, chips);
  };

  const shapeText = () => {
    if (s.maxStops === 0) {
      return el("span", {}, "nonstop only — ", el("span", { class: "faint" }, "no hubs can be used"));
    }
    if (s.maxStops === 1) {
      return el("span", {}, "allows ", el("b", {}, "1 departure hub"), " or ",
        el("i", {}, "1 arrival hub"), " — not both");
    }
    return el("span", {}, "allows ", el("b", {}, "1 departure hub"), " + ",
      el("i", {}, "1 arrival hub"), ", or either alone with an internal stop");
  };
  const sect3 = el("div", { class: "r2-sect" },
    el("div", { class: "r2-sh" },
      el("span", { class: "n" }, "3"), el("span", { class: "t" }, "Where to connect"),
      el("span", { class: "hint" }, "at least one category on · searched independently")),
    el("div", { class: "r2-hubcats" },
      catPanel("dep", "Departure hubs", s.origin),
      catPanel("arr", "Arrival hubs", s.dest)),
    el("div", { class: "r2-tune" },
      el("span", { class: "tk" }, "Max total stops"),
      stepper(s.maxStops, 0, 4, (v) => { s.maxStops = v; repaint(); }),
      el("span", { class: "r2-shape mono" }, shapeText())));

  /* ------------------------------------------------------- GO BAR */
  const depCount = r2SelectedHubs("dep").length;
  const arrCount = r2SelectedHubs("arr").length;
  const cabinsTxt = (role) => role.cabins.map((c) => c === "premium" ? "premium" : c).join("/");
  /* 2.1 A4: cost is INFORMATION, never a gate. Estimate the provider
     calls this solve can fire (in-solve reuse makes it an upper bound),
     show remaining quota beside it, and let the button fire regardless. */
  const pairEst = depCount && arrCount && s.maxStops >= 2
    ? depCount * arrCount : 0;
  const axesLH = (s.longHaul.cash ? 1 : 0) + (s.longHaul.award ? 1 : 0);
  const axesConn = (s.connector.cash ? 1 : 0) + (s.connector.award ? 1 : 0);
  const estCalls = axesLH * (1 + depCount + arrCount + pairEst)
    + axesConn * (depCount + arrCount + pairEst);
  const quota = state.health?.award_quota;
  const quotaLeft = (quota?.limit != null && quota?.used != null)
    ? Math.max(0, quota.limit - quota.used) : null;
  const summary = el("div", { class: "summary mono" },
    el("b", {}, `${s.origin || "?"} → ${s.dest || "?"}`),
    ` · ${r2DayLabel(s.date)} ${s.date.slice(0, 4)}`,
    el("br", {}),
    el("span", { class: "faint" },
      `long-haul ${cabinsTxt(s.longHaul)} · hops ${cabinsTxt(s.connector)}`
      + ` · ${depCount} departure + ${arrCount} arrival hubs · max ${s.maxStops} stop${s.maxStops === 1 ? "" : "s"}`),
    el("br", {}),
    el("span", { class: "faint" },
      `⚡ up to ~${plural(estCalls, "call")}`
      + (pairEst ? ` · all ${pairEst} hub pairs evaluated` : "")
      + " · in-solve reuse lowers it"
      /* v1.4: the remaining figure rides the 60s-cached health block — the
         observation stamp keeps a stale number from presenting as live. */
      + (quotaLeft != null
        ? ` · ${number(quotaLeft)} award calls left today`
          + (quota?.observed_at ? ` (as of ${ago(quota.observed_at)} ago)` : "")
        : "")));
  const goBtn = el("button", {
    class: "r2-gobtn", type: "button",
    onclick: () => r2Solve(resultsSlot, slot),
  }, "RouteMaxx →");
  const gobar = el("div", { class: "r2-gobar" }, summary, goBtn);

  slot.append(sect1, sect2, sect3, gobar);
}

/* ------------------------------------------------------- date picker */

const R2_MONTHS = ["January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December"];

function r2DatePicker(s, onPick) {
  const wrap = el("div", { class: "r2-dpwrap" });
  const label = el("span", {}, `${r2DayLabel(s.date)} ${s.date.slice(0, 4)}`);
  const drop = el("div", { class: "r2-dp", role: "dialog", "aria-label": "pick a date" });
  let cur = new Date(`${s.date}T12:00`);
  if (Number.isNaN(+cur)) cur = new Date();

  const draw = () => {
    clear(drop);
    const head = el("div", { class: "r2-dphd" },
      el("button", { type: "button", "aria-label": "previous month", onclick: (ev) => { ev.stopPropagation(); cur = new Date(cur.getFullYear(), cur.getMonth() - 1, 1); draw(); } }, "‹"),
      el("span", { class: "mo" }, `${R2_MONTHS[cur.getMonth()]} ${cur.getFullYear()}`),
      el("button", { type: "button", "aria-label": "next month", onclick: (ev) => { ev.stopPropagation(); cur = new Date(cur.getFullYear(), cur.getMonth() + 1, 1); draw(); } }, "›"));
    const grid = el("div", { class: "r2-dpg" });
    ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"].forEach((d) => grid.append(el("div", { class: "dow" }, d)));
    const first = new Date(cur.getFullYear(), cur.getMonth(), 1);
    const days = new Date(cur.getFullYear(), cur.getMonth() + 1, 0).getDate();
    const prev = new Date(cur.getFullYear(), cur.getMonth(), 0).getDate();
    for (let i = first.getDay() - 1; i >= 0; i -= 1) {
      grid.append(el("div", { class: "d mute" }, String(prev - i)));
    }
    const sel = s.date;
    for (let d = 1; d <= days; d += 1) {
      const iso = `${cur.getFullYear()}-${String(cur.getMonth() + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
      grid.append(el("button", {
        class: `d${iso === sel ? " sel" : ""}`, type: "button",
        onclick: (ev) => {
          ev.stopPropagation();
          s.date = iso;
          drop.classList.remove("open");
          onPick?.();
        },
      }, String(d)));
    }
    drop.append(head, grid);
  };

  const btn = el("button", {
    class: "r2-dpbtn mono", type: "button", "aria-haspopup": "dialog",
    onclick: (ev) => {
      ev.stopPropagation();
      const opening = !drop.classList.contains("open");
      document.querySelectorAll(".r2-dp.open").forEach((d) => d.classList.remove("open"));
      if (opening) { draw(); drop.classList.add("open"); }
    },
  }, label, el("span", { class: "cal" }, "▾"));
  wrap.append(btn, drop);
  if (!state.r2DpCloser) {
    state.r2DpCloser = true;
    document.addEventListener("click", (ev) => {
      if (!ev.target.closest?.(".r2-dpwrap")) {
        document.querySelectorAll(".r2-dp.open").forEach((d) => d.classList.remove("open"));
      }
    });
  }
  return wrap;
}

/* ----------------------------------------------------------------- solve */

async function r2Solve(resultsSlot, builderSlot) {
  const s = r2State();
  if (!s.origin || !s.dest) { toast("Set both endpoints first."); return; }
  if (!s.date) { toast("Pick a date."); return; }
  const depHubs = r2SelectedHubs("dep");
  const arrHubs = r2SelectedHubs("arr");
  if (s.maxStops > 0 && !depHubs.length && !arrHubs.length) {
    toast("Select at least one hub (or set max stops to 0 for direct-only).");
    return;
  }
  s.searching = true;
  s.result = null;
  r2PaintResults(resultsSlot, depHubs.length + arrHubs.length);
  try {
    const body = {
      origin: s.origin, destination: s.dest, date: s.date,
      long_haul: { cash: s.longHaul.cash, award: s.longHaul.award, cabins: s.longHaul.cabins },
      connector: { cash: s.connector.cash, award: s.connector.award, cabins: s.connector.cabins },
      dep_hubs: depHubs, arr_hubs: arrHubs,
      use_dep: s.cats.dep.on, use_arr: s.cats.arr.on,
      max_total_stops: s.maxStops,
    };
    s.lastQuery = body;
    s.result = await request("/api/routemaxx/solve2", body);
  } catch (err) {
    s.result = { error: String(err.message || err) };
  }
  s.searching = false;
  r2PaintResults(resultsSlot);
}

/* --------------------------------------------------------------- results */

/* Renders a solve RESULT PAYLOAD — live (from state) or stored (History /
   cache re-view via `ctx`). ONE render path for both (F6): ctx supplies the
   stored payload plus its own filter/sort state so browsing a stored solve
   never disturbs the live view. Integrity comes from INSIDE the payload
   (award_status, hub_notes) — captured at solve time, never re-derived. */
function r2PaintResults(slot, skeletonCount = 0, ctx = null) {
  const s = r2State();
  const fs = ctx ? ctx.fs : s;         // query/sort/filter state
  const repaint = () => r2PaintResults(slot, 0, ctx);
  clear(slot);
  const zone = el("div", { class: "r2-zone" });
  slot.append(zone);

  if (!ctx && s.searching) {
    zone.append(el("div", { class: "r2-zh" },
      el("h2", {}, "Journeys"),
      el("span", { class: "m" }, `searching ${skeletonCount} hubs · ${s.origin} → ${s.dest} · ${r2DayLabel(s.date)}`)));
    for (let i = 0; i < Math.max(2, Math.min(5, skeletonCount)); i += 1) {
      zone.append(el("div", { class: "skel skel--tile" }));
    }
    return;
  }
  if (!ctx && !s.result) {
    zone.append(el("div", { class: "r2-zh" }, el("h2", {}, "Journeys")),
      el("div", { class: "empty-wrap" }, el("div", { class: "empty" },
        el("div", { class: "empty-line" }, "How RouteMaxx 2.0 works"),
        el("div", { style: "color:var(--text-dim);max-width:620px;margin:8px auto 0;font:var(--t-caption)" },
          "The gap between where the award is and where you need to be can sit at either end. ",
          "RouteMaxx searches hubs near your ", el("b", { style: "color:var(--dep)" }, "departure"),
          " and near your ", el("b", { style: "color:var(--arr)" }, "arrival"),
          ", then assembles every shape the stop budget allows — direct, one hub either side, or both ends — ",
          "priced across cash and points. Unchecked is never queried."))));
    return;
  }
  const r = ctx ? ctx.result : s.result;
  if (r.error) {
    zone.append(el("div", { class: "r2-zh" }, el("h2", {}, "Journeys")),
      notice(`Search failed: ${r.error}`, "neg"));
    return;
  }

  const journeys = (r.journeys || []).map(r2Normalize);
  zone.append(el("div", { class: "r2-zh" },
    el("h2", {}, "Journeys"),
    el("span", { class: "m" },
      `${plural(journeys.length, "journey")} found · ${r.origin} → ${r.destination} · ${r2DayLabel(r.date)}`,
      ` · solved ${ago(r.solved_at)} ago`)));

  /* re-search cache banner (F3, live results only): solve time, calls
     saved, Refresh. An incomplete stored result LEADS with its
     incompleteness and Refresh becomes the primary CTA (D2). */
  if (!ctx && r.served_from_cache) zone.append(hxCacheBanner(r, slot));

  /* controls: search / sort / filter chips */
  const searchIn = el("input", {
    value: fs.q, placeholder: "filter by airline, flight, or airport...",
    "aria-label": "filter journeys",
    oninput: () => { fs.q = searchIn.value; applyNow(); },
  });
  const sortSel = el("select", { "aria-label": "sort journeys", onchange: () => { fs.sort = sortSel.value; applyNow(); } },
    el("option", { value: "pocket" }, "Out of pocket ↑"),
    el("option", { value: "value" }, "By value ↓"),
    el("option", { value: "miles" }, "Miles ↑"),
    el("option", { value: "dur" }, "Duration ↑"),
    el("option", { value: "dep" }, "Departure ↑"),
    el("option", { value: "arr" }, "Arrival ↑"),
    el("option", { value: "stops" }, "Stops ↑"),
    el("option", { value: "cpp" }, "cpp ↓"));
  sortSel.value = fs.sort;

  const chip = (group, val, label, cls = "") => el("button", {
    class: `r2-chip ${cls}${fs.filters[group][val] ? " on" : ""}`, type: "button",
    "data-f": group, "data-v": val,
    onclick: () => {
      if (group === "stops") {
        fs.filters.stops = fs.filters.stops === val ? null : val;
      } else {
        fs.filters[group][val] = fs.filters[group][val] ? 0 : 1;
      }
      repaint();
    },
  }, label);
  const stopChip = (val, label) => el("button", {
    class: `r2-chip${fs.filters.stops === val ? " on" : ""}`, type: "button",
    "data-f": "stops", "data-v": String(val),
    onclick: () => { fs.filters.stops = fs.filters.stops === val ? null : val; repaint(); },
  }, label);

  const controls = el("div", { class: "r2-controls" },
    el("div", { class: "cr1" },
      el("div", { class: "r2-search" }, el("span", { class: "ic" }, "⌕"), searchIn),
      el("div", { class: "sg" }, el("label", {}, "Sort"), sortSel)),
    el("div", { class: "cr2" },
      el("div", { class: "fg" }, el("span", { class: "fl" }, "Pay"),
        chip("pay", "aw", "Award", "aw"), chip("pay", "bl", "Blended", "bl"), chip("pay", "ca", "Cash", "ca")),
      el("span", { class: "vsep" }),
      el("div", { class: "fg" }, el("span", { class: "fl" }, "Hub"),
        chip("hub", "dep", "Departure", "dep"), chip("hub", "arr", "Arrival", "arr"),
        chip("hub", "both", "Both"), chip("hub", "dir", "Direct")),
      el("span", { class: "vsep" }),
      el("div", { class: "fg" }, el("span", { class: "fl" }, "Stops"),
        stopChip(0, "Nonstop"), stopChip(1, "≤1"), stopChip(2, "≤2")),
      el("button", {
        class: "r2-clr", type: "button",
        onclick: () => {
          fs.q = ""; fs.filters = { pay: { aw: 1, bl: 1, ca: 1 }, hub: { dep: 1, arr: 1, both: 1, dir: 1 }, stops: null };
          repaint();
        },
      }, "Clear")));
  zone.append(controls);

  const cnt = el("div", { class: "r2-cnt" });
  zone.append(cnt);

  /* table head — clickable sort keys with an active indicator */
  const th = (key, label, right = true) => el("div", {
    class: `s${right ? " r" : ""}${fs.sort === key ? " act" : ""}`,
    role: "button", tabindex: "0",
    onclick: () => { fs.sort = key; repaint(); },
  }, label, fs.sort === key ? (R2_SORT_DESC[key] ? " ▼" : " ▲") : "");
  zone.append(el("div", { class: "r2-thead" },
    el("div", {}, "Pay · hub"),
    el("div", {}, "Route · cabin · flights · carriers · aircraft"),
    th("dep", "Depart"), th("arr", "Arrive"), th("dur", "Duration"),
    th("pocket", "You pay"), th("cpp", "cpp"), el("div", {})));

  const rowsHost = el("div", { class: "r2-rows" });
  zone.append(rowsHost);

  /* footer: coverage is stated as COMPLETENESS (2.1 A1) */
  const quiet = [];
  /* v1.6: an award axis that did not complete leads the footer — an
     all-cash result under a skipped axis is NOT "no award space" */
  if (r.award_status && !["searched", "not_requested"].includes(r.award_status.overall)) {
    quiet.push(`award axis ${r.award_status.overall}`
      + (r.award_status.reason ? ` — ${r.award_status.reason}` : ""));
  }
  if (r.excluded_over_cap) {
    quiet.push(`${plural(r.excluded_over_cap, "journey")} over the ${r.max_total_stops}-stop cap excluded`);
  }
  if (r.both_ends?.total) {
    quiet.push(r.both_ends.skipped
      ? `both-ends pairs capped (opt-in): ${r.both_ends.considered} of ${r.both_ends.total} evaluated`
      : `all ${plural(r.both_ends.total, "both-ends pair")} evaluated`);
  }
  (r.hub_notes || []).forEach((n) => quiet.push(n.note));
  if (quiet.length) zone.append(el("div", { class: "r2-foot mono" }, quiet.join(" · ")));

  const applyNow = () => {
    const q = fs.q.toLowerCase().trim();
    const visible = journeys.filter((j) => {
      if (!fs.filters.pay[r2PayType(j)]) return false;
      if (!fs.filters.hub[r2HubKind(j)]) return false;
      if (fs.filters.stops != null && (j.totals?.total_stops ?? 99) > fs.filters.stops) return false;
      if (q && !r2SearchText(j).includes(q)) return false;
      return true;
    });
    const desc = Boolean(R2_SORT_DESC[fs.sort]);
    visible.sort((a, b) => {
      const x = r2SortValue(a, fs.sort); const y = r2SortValue(b, fs.sort);
      return desc ? y - x : x - y;
    });
    cnt.textContent = `${visible.length} of ${journeys.length} journeys`;
    clear(rowsHost);
    if (!journeys.length) {
      rowsHost.append(emptyState("No assembled journey fits. "
        + (r.excluded_over_cap ? `${r.excluded_over_cap} exceeded the ${r.max_total_stops}-stop cap. ` : "")
        + (r.hub_notes || []).slice(0, 4).map((n) => n.note).join(" · ")));
      return;
    }
    if (!visible.length) {
      rowsHost.append(el("div", { class: "r2-foot", style: "padding:14px 0" },
        "No journeys match the current filters."));
      return;
    }
    visible.forEach((j) => rowsHost.append(r2Row(j, ctx)));
  };
  applyNow();
}

function r2RouteStrip(j) {
  const nodes = [[j.origin, ""]];
  if (j.shape === "dep" || j.shape === "both") nodes.push([j.hubs.dep, "dp"]);
  if (j.shape === "arr" || j.shape === "both") nodes.push([j.hubs.arr, "ar"]);
  nodes.push([j.destination, ""]);
  const strip = el("div", { class: "r2-mr mono" });
  (j.legs || []).forEach((leg, i) => {
    strip.append(el("span", { class: `c ${nodes[i][1]}` }, nodes[i][0] || EMDASH));
    strip.append(el("span", { class: `l${leg.priced_as === "cash" ? " ca" : ""}` }));
  });
  const lastNode = nodes[nodes.length - 1];
  strip.append(el("span", { class: `c ${lastNode[1]}` }, lastNode[0] || EMDASH));
  return strip;
}

function r2Row(j, ctx = null) {
  /* Stored-solve rows (History / cache re-view) open the SAME detail drawer
     (F7); capturedAt keeps the freshness line honest about the snapshot. */
  const detailOpts = ctx ? { capturedAt: ctx.capturedAt } : {};
  const t = j.totals || {};
  const type = r2PayType(j);
  const hubKind = r2HubKind(j);
  const first = (j.legs || [])[0] || {};
  const last = (j.legs || [])[(j.legs || []).length - 1] || {};
  const plusDays = r2DayDiff(first.dep_time_local, last.arr_time_local);
  const headline = r2HeadlineCpp(j);
  const cppText = type === "ca" ? EMDASH : (headline ? String(headline.cpp) : EMDASH);
  const cppClass = type === "ca" || !headline ? "faint"
    : headline.cpp >= 1.0 ? "in" : "warn";
  const stopsLabel = (t.total_stops ?? 0) === 0 ? "nonstop"
    : `${t.total_stops} stop${t.total_stops > 1 ? "s" : ""}`;

  const row = el("div", {
    class: `r2-rowc t-${type}`, role: "button", tabindex: "0",
    "data-jid": j.id, "data-shape": j.shape,
    onclick: () => rmxOpenDetail(j, detailOpts),
    onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); rmxOpenDetail(j, detailOpts); } },
  },
  el("div", { class: "r2-rsum" },
    el("div", {},
      el("span", { class: `r2-tb ${type}` }, R2_PAY_LABEL[type]), el("br", {}),
      el("span", { class: `r2-hb ${hubKind}` }, R2_HUB_LABEL[hubKind])),
    el("div", { class: "r2-routecell" }, r2RouteStrip(j), r2Subline(j)),
    el("div", { class: "r2-tc" }, r2Hm(first.dep_time_local) || EMDASH,
      el("div", { class: "d" }, r2DayLabel(first.dep_time_local))),
    el("div", { class: "r2-tc" }, r2Hm(last.arr_time_local) || EMDASH,
      plusDays > 0 ? el("span", { class: "p" }, `+${plusDays}`) : null,
      el("div", { class: "d" }, r2DayLabel(last.arr_time_local))),
    el("div", { class: "r2-du" }, r2Dur(t.elapsed_min),
      el("div", { class: "st" }, stopsLabel)),
    el("div", { class: "r2-py" },
      t.miles_used ? el("div", { class: "m" }, `${number(t.miles_used)} mi`) : null,
      el("div", { class: `c${t.miles_used ? "" : " only"}` },
        `${t.miles_used ? "+ " : ""}$${number(Math.round(t.out_of_pocket ?? 0))}`)),
    el("div", { class: `r2-cp ${cppClass}` }, cppText),
    el("div", { class: "chv" }, "›")));
  return row;
}

/* ================================================================ drawer
   The ONE journey detail surface (row click here; saved options from
   trips.js call rmxOpenDetail too). 520px, scrim, full detail set. */

function r2PayHero(j) {
  const t = j.totals || {};
  const type = r2PayType(j);
  const dollars = Math.round(t.out_of_pocket ?? 0);
  const v = el("div", { class: "v" });
  if (type === "ca") {
    v.append(el("span", { class: "c only" }, `$${number(dollars)}`));
  } else {
    v.append(
      el("span", { class: "m" }, number(t.miles_used), el("span", { class: "u" }, " mi")),
      el("span", { class: "pl" }, "+"),
      el("span", { class: "c" }, `$${number(dollars)}`));
  }
  return el("div", { class: "r2-dpay" }, el("div", { class: "k" }, "You pay"), v);
}

function r2SplitBar(j) {
  const t = j.totals || {};
  const cash = t.cash_dollars || 0;
  const fees = t.fees_dollars || 0;
  const pointsVal = Math.max(0, (t.dollars_equiv ?? (cash + fees)) - cash - fees);
  const total = cash + fees + pointsVal || 1;
  return el("div", { class: "r2-dcs" },
    el("i", { style: `width:${(pointsVal / total * 100).toFixed(1)}%;background:var(--in)` }),
    el("i", { style: `width:${(cash / total * 100).toFixed(1)}%;background:var(--rn)` }),
    el("i", { style: `width:${(fees / total * 100).toFixed(1)}%;background:var(--warn)` }));
}

function r2LegShort(leg) {
  if (leg.role === "long_haul") return "long-haul";
  return leg.hop_end === "arrival" ? "arrival hop"
    : leg.hop_end === "departure" ? "departure hop" : "connector";
}

function r2BreakdownRows(j) {
  const t = j.totals || {};
  const rows = el("div", {});
  const crow = (color, label, value, cls = "") => rows.append(
    el("div", { class: "r2-dcr" },
      el("span", { class: "l" }, el("span", { class: "sw", style: `background:${color}` }), label),
      el("span", { class: `a ${cls}` }, value)));
  (j.legs || []).forEach((leg) => {
    if (leg.priced_as === "cash") {
      crow("var(--rn)", `Cash · ${r2LegShort(leg)}`,
        money(leg.cost?.cash_dollars, "USD", 2), "rn");
    } else {
      crow("var(--in)", `Points · ${r2LegShort(leg)} (${r2Program(leg.cost?.program)})`,
        leg.cost?.miles != null ? `${number(leg.cost.miles)} mi` : EMDASH, "in");
    }
  });
  const hasAward = (j.legs || []).some((l) => l.priced_as === "award");
  if (hasAward) {
    const unknown = (j.legs || []).some((l) => l.priced_as === "award" && l.cost?.taxes_known === false);
    crow("var(--warn)", "Fees & taxes",
      unknown ? `$${(t.fees_dollars ?? 0).toFixed(2)} + unknown` : money(t.fees_dollars, "USD", 2), "warn");
  }
  rows.append(el("div", { class: "r2-dcr total" },
    el("span", { class: "l hi" }, "Total out of pocket"),
    el("span", { class: "a hi" }, money(t.out_of_pocket, "USD", 2))));
  return rows;
}

/* full-route overview strip: origin → each hub (colored + labeled by
   category) → destination; physical stops from real segments when known */
function r2Overview(j) {
  const t = j.totals || {};
  const conns = j.connections || [];
  const hubLabels = [];
  if (j.shape === "dep" || j.shape === "both") hubLabels.push([j.hubs.dep, "dp", "departure hub"]);
  if (j.shape === "arr" || j.shape === "both") hubLabels.push([j.hubs.arr, "ar", "arrival hub"]);

  const strip = el("div", { class: "r2-ovs" });
  const node = (code, kind) => el("div", { class: "r2-ovn" },
    el("span", { class: "cd" }, code || EMDASH), el("span", { class: "lb" }, kind));
  const legLabel = (leg) => {
    const cost = leg.cost || {};
    if (leg.priced_as === "cash") return `$${Math.round(cost.cash_dollars ?? 0)}`;
    const miles = cost.miles != null ? `${Math.round(cost.miles / 1000 * 10) / 10}k` : EMDASH;
    const fees = cost.taxes_dollars != null ? ` + $${Math.round(cost.taxes_dollars)}` : "";
    return `${miles}${fees}`;
  };
  strip.append(node(j.origin, "origin"));
  (j.legs || []).forEach((leg, i) => {
    strip.append(el("div", { class: "r2-ovl" },
      el("div", { class: `ln ${leg.priced_as === "cash" ? "ca" : "aw"}` }),
      el("div", { class: "lb" }, legLabel(leg))));
    if (i < (j.legs || []).length - 1) {
      const [code, cls, kind] = hubLabels[i] || [conns[i]?.airport, "", "hub"];
      const conn = conns[i] || {};
      const risky = conn.risk_level && conn.risk_level !== "ok";
      strip.append(el("div", { class: "r2-ovh" },
        el("span", { class: `cd ${cls}` }, code || EMDASH),
        el("span", { class: `ly${risky ? " warn" : ""}` },
          `${conn.label || EMDASH}${risky ? " ⚠" : " ✓"}`),
        el("span", { class: `kd ${cls}` }, kind)));
    }
  });
  strip.append(node(j.destination, "dest"));

  const parts = t.stop_parts || {};
  const legStops = parts.legs || (j.legs || []).map((l) => l.leg_stops ?? 0);
  const compounding = legStops.join("+conn+");
  const segsKnown = (j.legs || []).every((l) => (l.segments || []).length);
  const physical = segsKnown
    ? (j.legs || []).reduce((n, l) => n + (l.segments || []).length, 0) - 1
    : t.total_stops;
  const item = (k, v, warn) => el("div", {},
    el("div", { class: "k" }, k),
    el("div", { class: `v${warn ? " warn" : ""}` }, v));
  return el("div", { class: "r2-dsec" },
    el("div", { class: "dst" }, el("span", {}, "Full route"),
      el("span", { class: "n2" }, plural(Math.max(0, physical), "physical stop"))),
    strip,
    el("div", { class: "r2-ovsum" },
      item("Total stops", `${t.total_stops ?? EMDASH} (${compounding})`, (t.total_stops ?? 0) >= 3),
      item("Elapsed", r2Dur(t.elapsed_min)),
      item("In-air", r2Dur(t.in_air_min)),
      item("On-ground", r2Dur(t.on_ground_min),
        t.on_ground_min != null && t.on_ground_min > 240)));
}

/* -------- segments: collapsible summary → full detail (F3) -------- */

function r2SegRow(seg) {
  const cabCls = seg.cabin === "business" ? "biz" : seg.cabin === "first" ? "first" : "eco";
  const detail = el("div", { class: "segd" });
  const sd = (k, v) => (v == null || v === "" ? null
    : el("div", { class: "sdr" }, el("span", {}, k), el("span", { class: "v" }, v)));
  detail.append(...[
    sd("Aircraft", seg.aircraft),
    sd("Operated by", seg.operating_carrier),
    (seg.also_sold_by || []).length ? sd("Also sold by", seg.also_sold_by.join(", ")) : null,
    seg.fare_class ? sd("Booked class", seg.fare_class) : null,
    sd("Depart", seg.dep_time_local
      ? `${r2Hm(seg.dep_time_local)} ${seg.dep_tz?.abbr || ""} · ${seg.dep_tz?.offset || ""}`.trim() : null),
    sd("Arrive", seg.arr_time_local
      ? `${r2Hm(seg.arr_time_local)} ${seg.arr_tz?.abbr || ""} · ${seg.arr_tz?.offset || ""}`.trim() : null),
    seg.often_delayed === true
      ? el("div", { class: "sdr" }, el("span", {}, "On-time"),
        el("span", { class: "v", style: "color:var(--warn)" }, "often delayed 30m+ ⚠"))
      : seg.often_delayed == null
        ? el("div", { class: "sdr" }, el("span", {}, "On-time"), el("span", { class: "v state-na" }, "n/a"))
        : el("div", { class: "sdr" }, el("span", {}, "On-time"), el("span", { class: "v" }, "ok")),
    seg.overnight === true
      ? el("div", { class: "sdr" }, el("span", {}, "Overnight"),
        el("span", { class: "v", style: "color:var(--warn)" }, "yes")) : null,
    seg.aerolopa_url ? el("div", { class: "sdr" }, el("span", {}, "Seat map"),
      el("span", { class: "v" }, el("a", {
        href: seg.aerolopa_url, target: "_blank", rel: "noopener",
        onclick: (ev) => ev.stopPropagation(),
      }, "aeroLOPA ↗"))) : null,
  ].filter(Boolean));
  const row = el("div", { class: "r2-seg" },
    el("div", {
      class: "segs", role: "button", tabindex: "0",
      onclick: (ev) => { ev.stopPropagation(); row.classList.toggle("open"); },
      onkeydown: (ev) => {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); ev.stopPropagation(); row.classList.toggle("open"); }
      },
    },
    el("div", { class: "segt" }, r2Hm(seg.dep_time_local) || EMDASH,
      el("span", { class: "ar" }, "↓"), r2Hm(seg.arr_time_local) || EMDASH),
    el("div", { class: "segm" },
      el("div", { class: "segf" }, seg.flight_number || EMDASH,
        el("span", { class: `rmx-cab ${cabCls}` }, r2Cabin(seg.cabin)),
        seg.often_delayed === true ? el("span", { class: "delayflag" }, "⚠") : null),
      el("div", { class: "segr" },
        `${seg.dep_airport || EMDASH} → ${seg.arr_airport || EMDASH}`
        + (seg.duration_min != null ? ` · ${r2Dur(seg.duration_min)}` : ""))),
    el("span", { class: "segc" }, "›")),
    detail);
  return row;
}

/* ★ Two DISTINCT connection kinds (D/C6): a self-transfer between separate
   tickets is cautionary and risk-colored; a layover INSIDE one ticket is
   neutral, tagged "same ticket", and noted as protected. Both labeled. */
function r2ConnBlock(conn) {
  const bits = [
    `${conn.label || EMDASH} at ${conn.airport}`,
    conn.cross_airport
      ? `airport change ${conn.airport} → ${conn.to_airport} (same metro)`
      : "same airport",
    "separate tickets — no through-protection if the first flight is late",
    `threshold ${conn.threshold_min}m (${conn.threshold_basis})`,
  ];
  const headText = conn.risk_level === "compound"
    ? "⚠⚠ Compound risk — delay-prone flight into a tight window"
    : conn.risk_level === "risk" ? "⚠⚠ Very tight connection"
      : conn.risk_level === "tight" ? "⚠ Watch this connection"
        : "✓ Comfortable connection";
  return el("div", { class: `r2-conn xfer ${conn.risk_level || "ok"}` },
    el("div", { class: "ch" }, el("span", {}, headText),
      el("span", { class: "tg xfer" }, "self-transfer")),
    el("div", { class: "cbody" }, bits.join(" · ")));
}

function r2LayoverBlock(airport, minutes) {
  return el("div", { class: "r2-conn lay" },
    el("div", { class: "ch" }, el("span", {}, `Layover at ${airport}`),
      el("span", { class: "tg lay" }, "same ticket")),
    el("div", { class: "cbody" },
      `${minutes != null ? r2Dur(minutes) : EMDASH} · protected connection · one booking covers both segments.`));
}

function r2GapMinutes(prevSeg, nextSeg) {
  const arr = prevSeg?.arr_time_local; const dep = nextSeg?.dep_time_local;
  const arrOff = prevSeg?.arr_tz?.offset_hours; const depOff = nextSeg?.dep_tz?.offset_hours;
  if (!arr || !dep || arrOff == null || depOff == null) return null;
  const a = r2Ts(arr); const d = r2Ts(dep);
  if (a == null || d == null) return null;
  return Math.round((d - a) / 60000 - (depOff - arrOff) * 60);
}

function r2LegTitle(leg) {
  const route = `${leg.origin || EMDASH} → ${leg.destination || EMDASH}`;
  if (leg.role === "long_haul") return `Long-haul · ${route}`;
  const end = leg.hop_end === "arrival" ? "Arrival hop"
    : leg.hop_end === "departure" ? "Departure hop" : "Connector";
  return `${end} · ${route}`;
}

function r2LegGroup(j, leg, drawerRepaint) {
  const cost = leg.cost || {};
  const badge = leg.priced_as === "cash"
    ? el("span", { class: "bg ca" }, "Cash")
    : el("span", { class: "bg aw" }, "Award");
  let title = r2LegTitle(leg);
  if (leg.priced_as === "award") {
    const miles = cost.miles != null ? `${Math.round(cost.miles / 1000 * 10) / 10}k` : "";
    title += ` · ${r2Program(cost.program)}${miles ? ` · ${miles}` : ""}`;
  } else if (cost.cash_dollars != null) {
    title += ` · $${Math.round(cost.cash_dollars)}`;
  }
  const group = el("div", { class: "r2-leggroup" },
    el("div", { class: "lgh" }, badge, el("span", { class: "tt" }, title)));
  const segs = leg.segments || [];
  segs.forEach((seg, i) => {
    group.append(r2SegRow(seg));
    if (i < segs.length - 1) {
      group.append(r2LayoverBlock(seg.arr_airport || EMDASH, r2GapMinutes(seg, segs[i + 1])));
    }
  });
  if (!segs.length) {
    group.append(el("div", { class: "state-na", style: "padding:2px 0 8px" },
      "n/a — itinerary detail not published for this option"));
  }
  /* /search has no per-segment times; the exact timetable is one lazy
     Seats.aero /trips call away — disclosed, never silent. */
  const needTimes = segs.some((seg, i) => i < segs.length - 1 && !seg.arr_time_local);
  const availId = cost.availability_id;
  if (leg.priced_as === "award" && needTimes && availId) {
    const loader = button("Load exact segment times (+1 award call)", {
      variant: "tertiary", small: true,
      onclick: async (ev) => {
        ev.stopPropagation();
        loader.disabled = true; loader.textContent = "loading…";
        try {
          const detail = await api(`/api/routemaxx/trip-detail/${encodeURIComponent(availId)}?cabin=${leg.cabin}`);
          const match = (detail.trips || []).find((x) => x.trip_id === cost.trip_id)
            || (detail.trips || []).find((x) => x.cabin === leg.cabin);
          if (match && match.segments?.length) {
            leg.segments = match.segments;
            drawerRepaint();
          } else { loader.textContent = "no per-segment data published"; }
        } catch (err) { loader.textContent = String(err.message || err); }
      },
    });
    group.append(el("div", { style: "padding:2px 0 8px" }, loader));
  }
  return group;
}

/* subordinate redemption block; all-cash gets the no-points note (D2 ★) */
function r2RedemptionSection(j) {
  const t = j.totals || {};
  if (r2PayType(j) === "ca") {
    return el("div", { class: "r2-dsec" },
      el("div", { class: "dst" }, el("span", {}, "Redemption value")),
      el("div", { class: "r2-cashnote" },
        "Paid in full · no points used — nothing redeemed, so no cpp."));
  }
  const sec = el("div", { class: "r2-dsec" },
    el("div", { class: "dst" }, el("span", {}, "Redemption value"),
      el("span", { class: "trk" }, "used for ranking")));
  const headline = r2HeadlineCpp(j);
  if (!headline) {
    sec.append(el("div", { class: "state-absent" },
      `${EMDASH} no cabin-matched cash baseline · cpp not computable`));
    return sec;
  }
  sec.append(el("div", { class: "rhr" },
    el("span", { class: "n in" }, String(headline.cpp)),
    el("span", { class: "s" }, headline.label)));
  const rr = (label, value, cls = "") => el("div", { class: "rr" },
    el("span", { class: "l" }, label), el("span", { class: `v ${cls}` }, value));
  r2AwardLegs(j).forEach((leg) => {
    if (leg.cost?.cpp != null) {
      sec.append(rr(`per-leg · ${r2LegShort(leg)} award`, String(leg.cost.cpp), "in"));
    }
  });
  if (t.all_cash_baseline != null) {
    sec.append(rr("all-cash equivalent", money(t.all_cash_baseline, "USD", 2)));
  }
  if (t.value_saved != null) {
    sec.append(rr("value saved", money(t.value_saved, "USD", 2), "pos"));
  }
  if (t.all_cash_baseline != null && t.baseline_cabin) {
    sec.append(el("div", { class: "r2-fresh", style: "margin-top:7px" },
      `Baseline is cabin-matched: ${t.baseline_cabin} journey vs ${t.baseline_cabin} cash.`));
  } else {
    sec.append(el("div", { class: "r2-fresh", style: "margin-top:7px" },
      "No cabin-matched all-cash baseline for this journey — baseline and value-saved dropped rather than shown wrong."));
  }
  return sec;
}

function r2WalletSection(j) {
  const awardLeg = r2AwardLegs(j).find((l) => l.cost?.wallet) || r2AwardLegs(j)[0];
  if (!awardLeg) return null;
  const cost = awardLeg.cost || {};
  const wallet = cost.wallet;
  /* v1.2 removed the balance-only booking verdict (it ignored transferable
     points); the transfer-partners list below is correct and stays. */
  const sec = el("div", { class: "r2-dsec" },
    el("div", { class: "dst" }, el("span", {}, "Transfer partners")));
  if (wallet) {
    const partners = el("div", { class: "rmx-partners" });
    (wallet.partners || []).forEach((p) => {
      partners.append(el("span", { class: `rmx-partner${p.have ? " have" : ""}` },
        `${p.name}${p.have ? " ✓" : ""}`));
    });
    if (!(wallet.partners || []).length) {
      partners.append(el("span", { class: "state-na" }, "no transfer partners reach this program"));
    }
    sec.append(el("div", { style: "font:var(--t-caption);color:var(--text-dim);margin-bottom:6px" },
      `${wallet.program_name || r2Program(cost.program)} is reachable from:`), partners);
  } else {
    sec.append(el("div", { class: "state-na" }, "transfer-partner data n/a for this program"));
  }
  if (cost.release_note) {
    sec.append(el("div", { class: "rmx-release" }, el("b", {}, "Release note: "), cost.release_note));
  }
  return sec;
}

function rmxOpenDetail(journey, opts = {}) {
  const s = r2State();
  const j = r2Normalize(journey);
  const t = j.totals || {};
  const type = r2PayType(j);
  const hubKind = r2HubKind(j);
  const routeText = [j.origin,
    ...(j.shape === "dep" || j.shape === "both" ? [j.hubs.dep] : []),
    ...(j.shape === "arr" || j.shape === "both" ? [j.hubs.arr] : []),
    j.destination].filter(Boolean).join(" → ");

  openSlideOut(routeText, (body) => {
    const repaint = () => { closeDrawer(false); rmxOpenDetail(journey, opts); };

    body.append(el("div", { class: "drawer-sub", style: "margin-top:-8px;display:flex;align-items:center;gap:7px;flex-wrap:wrap" },
      el("span", {}, r2DayLabel(j.date) + " " + String(j.date || "").slice(0, 4)),
      el("span", { class: `r2-tb ${type}` }, R2_PAY_LABEL[type]),
      el("span", { class: `r2-hb ${hubKind}` }, R2_HUB_LABEL[hubKind])));

    /* 2 · you pay — the cost hero */
    body.append(r2PayHero(j));

    /* 3 · full route */
    body.append(r2Overview(j));

    /* 4 · cost breakdown */
    body.append(el("div", { class: "r2-dsec" },
      el("div", { class: "dst" }, el("span", {}, "Cost breakdown")),
      r2SplitBar(j), r2BreakdownRows(j)));

    /* 5+6 · legs grouped by role with connection blocks between */
    (j.legs || []).forEach((leg, i) => {
      body.append(r2LegGroup(j, leg, repaint));
      const conn = (j.connections || [])[i];
      if (conn) body.append(r2ConnBlock(conn));
    });

    /* 7 · redemption value (or the all-cash note) */
    body.append(r2RedemptionSection(j));

    /* price context for cash legs when Google published a level */
    const levels = (j.legs || []).filter((l) => l.cost?.price_level);
    if (levels.length) {
      const sec = el("div", { class: "r2-dsec" },
        el("div", { class: "dst" }, el("span", {}, "Price context")));
      levels.forEach((leg) => sec.append(el("div", { class: "rr" },
        el("span", { class: "l" }, `${r2LegShort(leg)} vs typical`),
        el("span", { class: "v", style: leg.cost.price_level === "high" ? "color:var(--warn)" : "" },
          leg.cost.price_level))));
      body.append(sec);
    }

    /* 8 · transfer partners (the booking verdict was removed in v1.2) */
    const walletSec = r2WalletSection(j);
    if (walletSec) body.append(walletSec);

    /* 9 · timezone */
    const firstLeg = (j.legs || [])[0];
    const lastLeg = (j.legs || [])[(j.legs || []).length - 1];
    const tzDep = firstLeg?.segments?.[0]?.dep_tz?.offset_hours;
    const lastSegs = lastLeg?.segments || [];
    const tzArr = lastSegs[lastSegs.length - 1]?.arr_tz?.offset_hours;
    const plusDays = r2DayDiff(firstLeg?.dep_time_local, lastLeg?.arr_time_local);
    if (tzDep != null && tzArr != null) {
      const crossing = tzArr - tzDep;
      body.append(el("div", { class: "r2-dsec" },
        el("div", { class: "dst" }, el("span", {}, "Timezone")),
        el("div", { class: "r2-ovsum", style: "border:none;padding:0" },
          el("div", {}, el("div", { class: "k" }, "Crosses"),
            el("div", { class: "v" }, crossing === 0 ? "same offset"
              : `${crossing > 0 ? "+" : "−"}${Math.abs(crossing)}h TZ`)),
          el("div", {}, el("div", { class: "k" }, "Arrives"),
            el("div", { class: "v" }, plusDays > 0 ? (plusDays === 1 ? "next day" : `+${plusDays} days`) : "same day")))));
    }

    /* 10 · footer: freshness + FX + save */
    const fxUsed = (j.legs || []).some((l) => l.cost?.fx_converted && l.cost?.taxes_currency && l.cost.taxes_currency !== "USD");
    body.append(el("div", { class: "r2-dsec", style: "border-bottom:none" },
      el("div", { class: "r2-fresh mono" },
        `Snapshot: prices, miles & space as seen ${opts.capturedAt ? ago(opts.capturedAt) : ago(s.result?.solved_at)} ago — refreshable.`,
        fxUsed ? ` FX: static rates dated ${s.result?.fx?.last_updated || "on file"}.` : ""),
      opts.readOnly ? null : el("div", { style: "margin-top:12px" }, r2SaveControl(j))));
  }, { sub: null, wide: true });
}

/* ------------------------------------------------------- save as option */

function r2SaveControl(journey) {
  const host = el("div", {});
  const saveBtn = button("Save as trip option", {
    variant: "primary",
    onclick: async () => {
      clear(host).append(el("div", { class: "r2-fresh" }, "loading trips…"));
      let unconfirmed = [];
      try {
        const data = await api("/api/trips");
        unconfirmed = (data.trips || []).filter((t) => t.status === "unconfirmed");
      } catch (_) { /* new trip only */ }
      clear(host).append(r2SaveForm(journey, unconfirmed, host));
    },
  });
  host.append(saveBtn);
  return host;
}

function r2SaveForm(journey, unconfirmed, host) {
  const s = r2State();
  const tripSel = el("select", { class: "input" },
    el("option", { value: "" }, "＋ new trip"),
    ...unconfirmed.map((t) => el("option", { value: String(t.id) },
      `${t.name} (${plural((t.options || []).length, "option")})`)));
  const nameIn = el("input", { class: "input", placeholder: "trip name (auto if blank)" });
  const dirSel = el("select", { class: "input" },
    el("option", { value: "outbound" }, "outbound"),
    el("option", { value: "return" }, "return"),
    el("option", { value: "oneway" }, "one-way"));
  tripSel.onchange = () => { nameIn.hidden = Boolean(tripSel.value); };
  return el("div", { class: "form-panel", style: "display:flex;flex-direction:column;gap:8px" },
    field("Save into", tripSel), el("div", {}, nameIn), field("Direction", dirSel),
    el("div", { class: "row" },
      button("Save option", {
        variant: "primary",
        onclick: async () => {
          try {
            /* the exact solve, narrowed to this journey's hubs — Refresh on
               the saved option re-prices precisely these legs */
            const narrowed = s.lastQuery ? {
              ...s.lastQuery,
              dep_hubs: journey.hubs?.dep ? [journey.hubs.dep] : [],
              arr_hubs: journey.hubs?.arr ? [journey.hubs.arr] : [],
              use_dep: Boolean(journey.hubs?.dep),
              use_arr: Boolean(journey.hubs?.arr),
            } : null;
            const payload = {
              journey: { ...journey, solved_at: s.result?.solved_at },
              direction: dirSel.value,
              original_query: narrowed,
            };
            if (tripSel.value) payload.trip_id = Number(tripSel.value);
            else if (nameIn.value.trim()) payload.trip_name = nameIn.value.trim();
            const saved = await request("/api/routemaxx/save-option", payload);
            clear(host).append(el("div", { class: "rmx-canbook" },
              el("b", {}, "Saved. "),
              `Option ${saved.option_count} on `,
              link(saved.trip.name, () => { closeDrawer(); setView("trips"); }, "link link--accent"),
              ` (unconfirmed).`));
            toast(`Saved as trip option — ${saved.trip.name}`);
          } catch (err) { toast(String(err.message || err)); }
        },
      }),
      button("Cancel", { variant: "quiet", onclick: () => { clear(host).append(r2SaveControl(journey)); } })));
}

/* ===================================================== History (hx-) ====
   The solve-history store's browse surface + the re-search cache banner.
   ONE storage layer, two consumers; both render through r2PaintResults /
   rmxOpenDetail — no parallel path. The list slideout deliberately does NOT
   use the .drawer class: openSlideOut()/closeDrawer() target the first
   .drawer/.scrim in the document, and the journey detail drawer must stack
   OVER this surface without destroying it (the guide.js layering lesson,
   inverted: this layer sits BELOW the standard drawer, z 50 vs 60). */

let hxIndexHost = null;   // repainted after a Refresh stores a new row

const HX_BADGE = {
  searched: ["complete", "ok"],
  not_requested: ["cash only", "ok"],
  partial: ["partial", "warn"],
  skipped: ["skipped", "warn"],
  failed: ["failed", "neg"],
};

function hxBadge(status) {
  const [label, tone] = HX_BADGE[status] || [status, "warn"];
  return el("span", { class: `hx-badge ${tone}` }, label);
}

function hxTime(iso) {
  const d = new Date(iso);
  return Number.isNaN(+d) ? String(iso).slice(11, 16)
    : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function hxCalls(spend) {
  return (spend?.seats_network_calls ?? 0) + (spend?.serp_network_calls ?? 0);
}

function hxParamsSummary(p) {
  const bits = [];
  bits.push((p.long_haul?.cabins || []).map(r2Cabin).join("/") || "—");
  const hubs = (p.dep_hubs?.length || 0) + (p.arr_hubs?.length || 0);
  bits.push(hubs ? `${p.dep_hubs.length}+${p.arr_hubs.length} hubs` : "direct only");
  bits.push(`≤${p.max_total_stops} stops`);
  return bits.join(" · ");
}

/* ------------------------------------------------------- history index */

async function hxRenderHistory(host, token) {
  hxIndexHost = host;
  clear(host);
  host.append(el("div", { class: "skel skel--tile" }));
  let data;
  try {
    data = await api("/api/routemaxx/history");
  } catch (err) {
    clear(host).append(notice(`History failed to load — ${err.message || err}`, "neg"));
    return;
  }
  if (token != null && token !== state.renderToken) return;
  if (!host.isConnected) return;
  clear(host);
  const solves = data.solves || [];
  if (!solves.length) {
    host.append(emptyState("No solves recorded yet. Every completed RouteMaxx "
      + "solve lands here automatically — browsable later at zero API cost."));
    return;
  }
  const groups = new Map();   // insertion order = solved_at DESC from the API
  for (const sv of solves) {
    const d = new Date(sv.solved_at);
    const key = Number.isNaN(+d) ? String(sv.solved_at).slice(0, 10)
      : d.toLocaleDateString(undefined, {
        weekday: "short", month: "short", day: "numeric", year: "numeric",
      });
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(sv);
  }
  const zone = el("div", { class: "r2-zone" });
  zone.append(el("div", { class: "r2-zh" },
    el("h2", {}, "History"),
    el("span", { class: "m" },
      `${plural(solves.length, "stored solve")} · re-viewable at zero API cost`)));
  for (const [day, rows] of groups) {
    zone.append(el("div", { class: "hx-date" }, day));
    rows.forEach((sv) => zone.append(hxIndexRow(sv)));
  }
  host.append(zone);
}

function hxIndexRow(sv) {
  const p = sv.request_params;
  const open = () => hxOpenSolve(sv.id);
  return el("div", {
    class: "hx-row", role: "button", tabindex: "0", "data-hid": sv.id,
    onclick: open,
    onkeydown: (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); } },
  },
  el("div", { class: "hx-route mono" }, `${p.origin} → ${p.destination}`),
  el("div", { class: "hx-meta" },
    el("div", { class: "t" }, `travel ${r2DayLabel(p.date)}`),
    el("div", { class: "d" }, hxParamsSummary(p))),
  el("div", { class: "hx-when" }, hxTime(sv.solved_at),
    sv.source === "refresh" ? el("span", { class: "hx-src" }, "refresh") : null),
  el("div", { class: "hx-spend mono" },
    `${plural(hxCalls(sv.spend), "call")}`,
    el("div", { class: "d" }, plural(sv.journey_count, "journey"))),
  hxBadge(sv.award_status),
  el("div", { class: "chv" }, "›"));
}

/* --------------------------------------------- stored-solve list slideout */

function hxCloseSlideout() {
  const drawer = document.querySelector(".hx-drawer");
  document.querySelector(".hx-scrim")?.remove();
  if (!drawer) return;
  drawer.classList.remove("open");
  if (motionAllowed()) setTimeout(() => drawer.remove(), 180);
  else drawer.remove();
}

function hxTrap(event) {
  const drawer = event.currentTarget;
  if (event.key === "Escape") {
    event.preventDefault();
    event.stopPropagation();
    hxCloseSlideout();
    return;
  }
  if (event.key !== "Tab") return;
  const focusable = [...drawer.querySelectorAll(
    'button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])'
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

function hxOpenSolve(id) {
  api(`/api/routemaxx/history/${id}`)
    .then((row) => hxOpenListSlideout(row))
    .catch((err) => toast(`Could not open stored solve — ${err.message || err}`));
}

function hxOpenListSlideout(row) {
  document.querySelector(".hx-drawer")?.remove();
  document.querySelector(".hx-scrim")?.remove();
  const scrim = el("div", { class: "hx-scrim", onclick: () => hxCloseSlideout() });
  const drawer = el("aside", {
    class: "hx-drawer", role: "dialog", "aria-modal": "true",
    "aria-label": "stored solve", tabindex: "-1", onkeydown: hxTrap,
  });
  const body = el("div", { class: "drawer-body" });
  drawer.append(body);
  document.body.append(scrim, drawer);
  drawer.getBoundingClientRect();
  drawer.classList.add("open");
  hxPaintSlideout(body, row);
  requestAnimationFrame(() => {
    const first = drawer.querySelector("button");
    (first || drawer).focus();
  });
}

function hxPaintSlideout(body, row) {
  clear(body);
  const p = row.request_params;
  const r = row.result;
  const status = row.award_status;
  const incomplete = !["searched", "not_requested"].includes(status);

  const refreshBtn = button("Refresh — live calls", {
    variant: incomplete ? "primary" : "secondary", small: true,
    onclick: () => hxRefreshStored(row, body, refreshBtn),
  });
  body.append(el("div", { class: "drawer-head" },
    el("div", {},
      el("div", { class: "drawer-title" },
        `${p.origin} → ${p.destination}`, " ", hxBadge(status)),
      el("div", { class: "drawer-sub" },
        `travel ${r2DayLabel(p.date)} · ${hxParamsSummary(p)} · solved `
        + `${hxTime(row.solved_at)} (${ago(row.solved_at)} ago) · `
        + `${plural(hxCalls(row.spend), "call")} spent`
        + (row.source === "refresh" ? " · refresh" : ""))),
    el("div", { class: "hx-headbtns" },
      refreshBtn,
      el("button", {
        class: "icon-btn", type: "button", "aria-label": "Close stored solve",
        onclick: () => hxCloseSlideout(),
      }, "✕"))));

  /* F8/D2: incompleteness LEADS — before any journey renders. The wording
     comes from the payload's own stored status, never from emptiness. */
  if (incomplete) {
    const reason = r.award_status?.reason;
    body.append(notice(
      `This stored result is incomplete — award axis ${status}`
      + (reason ? ` (${reason})` : "")
      + ". Refresh to complete it once quota allows.", "warn"));
  }

  const slot = el("div", {});
  body.append(slot);
  r2PaintResults(slot, 0, {
    result: r,
    capturedAt: row.solved_at,
    fs: {
      q: "", sort: "pocket",
      filters: { pay: { aw: 1, bl: 1, ca: 1 }, hub: { dep: 1, arr: 1, both: 1, dir: 1 }, stops: null },
    },
  });

  /* A repaint (Refresh) disconnects the previously-focused node, dropping
     focus to <body> — where the drawer's own Escape handler can't hear it.
     Restore focus into the drawer whenever it doesn't already hold it.
     setTimeout, not rAF: rAF never fires in an occluded/embedded pane. */
  const drawer = body.closest(".hx-drawer");
  setTimeout(() => {
    if (drawer && drawer.isConnected
        && !drawer.contains(document.activeElement)) {
      (drawer.querySelector("button") || drawer).focus();
    }
  }, 0);
}

async function hxRefreshStored(row, body, btn) {
  btn.disabled = true;
  btn.textContent = "Refreshing — live calls…";
  try {
    const fresh = await request("/api/routemaxx/solve2",
      { ...row.request_params, force_refresh: true });
    const newRow = {
      id: fresh.history_id,
      request_params: row.request_params,
      award_status: fresh.award_status?.overall || "not_requested",
      solved_at: fresh.solved_at,
      spend: fresh.fired,
      source: "refresh",
      result: fresh,
    };
    hxPaintSlideout(body, newRow);
    if (hxIndexHost?.isConnected) hxRenderHistory(hxIndexHost);
    toast("Refreshed — stored as a new history row.");
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "Refresh — live calls";
    toast(`Refresh failed — ${err.message || err}`);
  }
}

/* ------------------------------------------- cache banner (live results) */

function hxCacheBanner(r, slot) {
  const c = r.served_from_cache;
  const status = r.award_status?.overall || "not_requested";
  const incomplete = !["searched", "not_requested"].includes(status);
  const reason = r.award_status?.reason;
  const text = incomplete
    ? `Result from ${hxTime(c.solved_at)} is incomplete — award axis ${status}`
      + (reason ? ` (${reason})` : "") + ". Refresh to complete."
    : `Result from ${hxTime(c.solved_at)} today · `
      + `${plural(c.calls_saved, "API call")} saved · stored result, no quota spent.`;
  return el("div", { class: `hx-banner${incomplete ? " warn" : ""}` },
    el("span", { class: "t" }, text),
    button("Refresh", {
      variant: incomplete ? "primary" : "secondary", small: true,
      onclick: () => hxRefreshLive(slot),
    }));
}

async function hxRefreshLive(slot) {
  const s = r2State();
  if (!s.lastQuery) return;
  s.searching = true;
  s.result = null;
  r2PaintResults(slot,
    (s.lastQuery.dep_hubs || []).length + (s.lastQuery.arr_hubs || []).length);
  try {
    s.result = await request("/api/routemaxx/solve2",
      { ...s.lastQuery, force_refresh: true });
  } catch (err) {
    s.result = { error: String(err.message || err) };
  }
  s.searching = false;
  r2PaintResults(slot);
}
