"use strict";
/* Discover — a tab of Search. Cheap destinations from an origin (SerpApi
   Deals), each card pairing the cash deal with award availability from
   LOCAL data plus a verdict. Card click → live drilldown slide-out. */

function discoverState() {
  if (!state.discover) {
    state.discover = { origin: "", rows: null, sort: "discount", tripType: 2,
      star: false };
  }
  return state.discover;
}

async function renderDiscoverTab(host, token) {
  const s = discoverState();
  const origin = el("input", {
    class: "input",
    value: s.origin,
    placeholder: "SFO or SFO,OAK,SJC",
    autocomplete: "off",
    spellcheck: "false",
    style: "width:170px",
  });
  const tripSelect = el("select", { class: "input" },
    el("option", { value: "2", selected: s.tripType === 2 }, "one-way"),
    el("option", { value: "1", selected: s.tripType === 1 }, "round trip"));
  const star = el("input", { type: "checkbox", checked: s.star });
  const sortSelect = el("select", { class: "input" }, [
    ["discount", "by discount"], ["price", "by price"],
    ["cpp", "by cpp"], ["award", "award available first"],
  ].map(([value, label]) => el("option", { value, selected: s.sort === value }, label)));
  const listHost = el("div", { style: "margin-top:20px" });

  host.append(
    el("div", { class: "form-row", style: "grid-template-columns:auto auto auto auto auto" },
      field("From", origin),
      field("Trip", tripSelect),
      el("label", { class: "check" }, star, "Star Alliance only"),
      field("Sort", sortSelect),
      button("Discover", { variant: "primary", onclick: load })),
    el("div", { class: "hint" },
      "1 deals call per origin · award badges from local data, no live award calls"),
    listHost);

  sortSelect.addEventListener("change", () => {
    s.sort = sortSelect.value;
    if (s.rows) paintList(s.rows);
  });

  if (s.rows) paintList(s.rows);
  else {
    listHost.append(emptyState("Where from? Default is SFO — press Discover.",
      button("Discover from SFO", { onclick: () => { origin.value = "SFO"; load(); } }),
      { inline: true }));
  }

  async function load() {
    s.origin = origin.value.trim().toUpperCase();
    s.tripType = Number(tripSelect.value);
    s.star = star.checked;
    clear(listHost).append(el("div", { class: "dgrid" },
      el("span", { class: "skel skel--tile" }),
      el("span", { class: "skel skel--tile" }),
      el("span", { class: "skel skel--tile" })));
    const params = new URLSearchParams({ type: String(s.tripType) });
    if (s.origin) params.set("origin", s.origin);
    if (s.star) params.set("include_airlines", "STAR_ALLIANCE");
    let data;
    try { data = await api(`/api/discover?${params}`); }
    catch (error) {
      clear(listHost).append(notice(`Discover failed: ${error.message}`, "neg"));
      return;
    }
    if (token !== state.renderToken) return;
    if (data.dormant) {
      clear(listHost).append(notice("Discover needs cash search configured — add a SerpApi key in Settings.", "warn"));
      return;
    }
    s.rows = data.rows || [];
    s.origins = data.origins;
    s.threshold = data.cpp_threshold;
    paintList(s.rows);
  }

  function sortedRows(rows) {
    const copy = [...rows];
    if (s.sort === "price") copy.sort((a, b) => a.price_usd - b.price_usd);
    else if (s.sort === "cpp") copy.sort((a, b) => (b.award?.cpp ?? -1) - (a.award?.cpp ?? -1));
    else if (s.sort === "award") copy.sort((a, b) =>
      (b.award?.state === "available") - (a.award?.state === "available")
      || (b.discount_pct || 0) - (a.discount_pct || 0));
    else copy.sort((a, b) => (b.discount_pct || 0) - (a.discount_pct || 0)
      || a.price_usd - b.price_usd);
    return copy;
  }

  function paintList(rows) {
    clear(listHost);
    if (!rows.length) {
      listHost.append(emptyState(`No deals from ${s.origin || "SFO"} right now. Try a wider window.`, null, { inline: true }));
      return;
    }
    const grid = el("div", { class: "dgrid" });
    sortedRows(rows).forEach((row) => grid.append(dealCard(row)));
    listHost.append(grid);
  }

  function dealCard(row) {
    const award = row.award || { state: "not_in_coverage" };
    /* three visually distinct award states */
    let awardNode;
    if (award.state === "available") {
      awardNode = chip("in",
        `${String(award.source).toUpperCase()} ${compactMiles(award.mileage_cost)}`
        + (award.taxes_known ? `+${money(Number(award.total_taxes || 0))}` : "+?"),
        el("span", { class: "text-faint", style: "font-weight:400" }, ` ${ago(award.seen_at)}`));
    } else if (award.state === "no_space") {
      awardNode = el("span", { class: "state-zero t-caption", style: "font-family:var(--sans);color:var(--text-dim)" },
        "no award space in data");
    } else {
      awardNode = el("span", { class: "state-absent t-caption mono" }, `${EMDASH} not in coverage`);
    }
    let verdictNode;
    if (award.state === "available" && award.cpp !== null && award.cpp !== undefined) {
      verdictNode = award.verdict === "award"
        ? chip("pos", `award ✓ ${number(award.cpp, 1)}`)
        : chip("dim", `cash · ${number(award.cpp, 1)}`);
    } else if (award.state === "no_space") {
      verdictNode = chip("warn", "cash only");
    } else {
      verdictNode = el("span", { class: "state-absent t-caption" }, "unknown");
    }
    return el("button", { class: "dcard", type: "button", onclick: () => openDealSlideOut(row) },
      el("div", { class: "city" }, row.destination_city || row.destination),
      el("div", { class: "cc" },
        [row.destination, row.airline,
          row.stops === 0 ? "nonstop" : row.stops ? plural(row.stops, "stop") : null]
          .filter(Boolean).join(" · ")),
      el("div", {},
        el("span", { class: "price" }, money(row.price_usd)),
        row.discount_pct !== null && row.discount_pct !== undefined
          ? el("span", { class: "disc" }, `▼${row.discount_pct}%`) : null),
      el("div", { class: "drow" }, awardNode, verdictNode));
  }

  /* Deal slide-out: live fare via the deal's embedded link + live award
     side by side, with the cash-or-award verdict. */
  function openDealSlideOut(row) {
    openSlideOut(row.destination_city || row.destination, async (body) => {
      body.append(el("div", { class: "drawer-section" },
        el("div", { class: "kv" },
          kvRow("Deal", money(row.price_usd)
            + (row.discount_pct !== null && row.discount_pct !== undefined ? ` · ▼${row.discount_pct}% vs average` : "")),
          row.airline ? kvRow("Airline", row.airline) : null,
          row.start_date ? kvRow("Dates", [row.start_date, row.end_date].filter(Boolean).map(fmtDate).join(" – ")) : null)));
      const live = el("div", { class: "drawer-section" },
        eyebrow("Live check"), el("span", { class: "skel skel--line" }));
      body.append(live);
      let data;
      try {
        data = await request("/api/discover/drilldown", {
          link: row.serpapi_flight_link,
          origin: row.origin || s.origins?.[0] || "SFO",
          destination: row.destination,
          cabin: "business",
          date: row.start_date || null,
          end_date: row.end_date || null,
        });
      } catch (error) {
        clear(live).append(eyebrow("Live check"), notice(`Drilldown failed: ${error.message}`, "neg"));
        return;
      }
      clear(live).append(eyebrow("Live check"));
      const cash = data.cash || {};
      if (!cash.enabled) live.append(notice(cash.message || "Cash search not configured.", "warn"));
      else if (cash.error) live.append(notice(cash.error, "neg"));
      else if (!(cash.rows || []).length) live.append(notice("No bookable fares returned."));
      else {
        const kv = el("div", { class: "kv" });
        (cash.rows || []).slice(0, 4).forEach((option) => {
          kv.append(kvRow((option.flight_numbers || []).join(" "),
            `${money(option.price_usd)}${option.booking_token ? " · bookable" : ""}`));
        });
        live.append(kv);
        const insights = cash.price_insights;
        if (insights) {
          live.append(el("div", { class: "t-caption text-dim" },
            `Google: ${String(insights.price_level).toUpperCase()}`
            + (insights.typical_low !== null && insights.typical_low !== undefined
              ? ` · typical ${money(insights.typical_low)}–${money(insights.typical_high)}` : "")));
        }
      }
      const award = data.award || {};
      const awardSection = el("div", { class: "drawer-section" }, eyebrow("Live award"));
      if (award.skipped) awardSection.append(notice(award.message || "Seats.aero unavailable.", "warn"));
      if (!(award.rows || []).length) {
        awardSection.append(notice("No award space — cash is the only option."));
      } else {
        awardSection.append(el("div", { style: "display:flex;flex-direction:column;gap:8px" },
          award.rows.map((option) => awardChipLine(option, data.verdict?.cash_usd ?? null))));
      }
      body.append(awardSection);

      const verdict = data.verdict || {};
      if (verdict.winner === "award" || verdict.winner === "cash") {
        body.append(notice(
          `Cash ${money(verdict.cash_usd)} vs ${compactMiles(verdict.award_miles)} + ${money(Number(verdict.award_taxes || 0))}. `
          + `At your ${number(verdict.threshold, 1)} cpp floor, ${verdict.winner} wins (${number(verdict.cpp, 1)} cpp).`,
          verdict.winner === "award" ? "pos" : ""));
      } else if (verdict.winner === "cash_only") {
        body.append(notice(`Cash ${money(verdict.cash_usd)} — no award comparison available.`));
      }
      body.append(el("div", { class: "drawer-section row" },
        button("Save search", { small: true, onclick: async () => {
          try {
            const watch = await request("/api/watches", {
              origin: row.origin || s.origins?.[0] || "SFO",
              destination: row.destination,
              departure_date: row.start_date || null,
              date_range_end: row.end_date || null,
              cabin: "business",
            });
            toast(`Watching ${row.origin || "SFO"} → ${row.destination}.`, async () => {
              await api(`/api/watches/${watch.id}`, { method: "DELETE" });
            });
          } catch (error) { announce(`Save failed: ${error.message}`); }
        } }),
        button("cpp basis ⓘ", { variant: "quiet", small: true, onclick: () => openCppInfo(s.threshold) })));
    }, { sub: `${row.origin || s.origins?.[0] || "SFO"} → ${row.destination}` });
  }
}
