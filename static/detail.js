"use strict";
/* The ONE shared detail slide-out (Bundle 1 §2.6): Search rows and anchors,
   Watching detail, and Trips options all open THIS component — no divergence.

   It renders a canonical `detail` payload (the same shape saved objects
   persist): flight facts, award/program detail, "can you book it" from the
   Wallet, cash price history, on-time flag, seat-map link — plus, when the
   caller passes `snapshots`, the saved object's history table.

   Loaded before app.js; helpers (el, api, openSlideOut, …) resolve at call
   time. */

/* Distinct data states (hard rule): — = never observed · 0 = observed empty
   · n/a = not applicable. These helpers are the ONLY way cells render. */
function stateAbsent(text = EMDASH) {
  return el("span", { class: "state-absent mono" }, text);
}
function stateZero(text = "0") {
  return el("span", { class: "state-zero" }, text);
}
function stateNa(text = "n/a") {
  return el("span", { class: "state-na" }, text);
}

function detailCabinLabel(cabin) {
  return CABINS[cabin] || cabin || EMDASH;
}

/* One snapshot-history table — used verbatim by Watching and Trips. */
function snapshotTable(snapshots, { limit = 8 } = {}) {
  const table = el("table", { class: "htable" },
    el("thead", {}, el("tr", {},
      ["When", "Cash", "Award", "PZ", "Note"].map((h) => el("th", {}, h)))));
  const tbody = el("tbody", {});
  const cell = (snap, axis) => {
    if (!(axis in snap)) return stateAbsent();          // axis never ran here
    const value = snap[axis];
    if (value === null || value === undefined) {
      /* the axis RAN and observed nothing — that is a zero-fact, not a gap */
      if (axis === "award") return stateZero("no space");
      if (axis === "cash") return stateZero("no fare");
      return stateAbsent();                             // upgrade unobserved
    }
    if (axis === "cash") return el("span", {}, money(value));
    if (axis === "award") {
      const src = snap.award_detail?.source;
      return el("span", { class: "c-in" },
        compactMiles(value),
        snap.award_detail?.taxes !== undefined && snap.award_detail?.taxes !== null
          ? el("span", { class: "text-dim" }, ` +${money(snap.award_detail.taxes)}`) : null,
        src ? el("span", { class: "text-faint" }, ` ${String(src).slice(0, 2).toUpperCase()}`) : null);
    }
    const pz = snap.upgrade_detail?.pz;
    if (pz === null || pz === undefined) return Number(value) === 0 ? stateZero() : el("span", {}, number(value));
    return Number(pz) === 0 ? stateZero() : el("span", { class: "c-pz" }, number(pz));
  };
  snapshots.slice(0, limit).forEach((snap) => {
    tbody.append(el("tr", {},
      el("td", { class: "t" }, `${ago(snap.at)} ago`),
      el("td", {}, cell(snap, "cash")),
      el("td", {}, cell(snap, "award")),
      el("td", {}, cell(snap, "upgrade")),
      el("td", { class: snap.note?.includes("alert") ? "c-pos" : "text-dim" },
        snap.note || EMDASH)));
  });
  table.append(tbody);
  return table;
}

/* Build the shared detail SECTIONS into a container node. This one builder
   feeds the Search/Trips slide-out AND Watching's inline detail pane — the
   single-component rule is structural, not aspirational. */
function buildSavedDetailNodes(opts) {
  const d = opts.detail || {};
  const body = el("div", { class: "saved-detail" });
  {
    const award = d.award || null;
    const cash = d.cash || null;
    const upgrade = d.upgrade || null;
    const marketing = (d.flight_numbers || [])[0] || "";
    const isUA = /^UA/i.test(marketing);

    /* ------------------------------------------------ flight & timetable */
    const seatLink = el("span");
    body.append(el("div", { class: "drawer-section" },
      el("div", { class: "kv" },
        kvRow("Route", `${d.origin || EMDASH} → ${d.destination || EMDASH}`),
        kvRow("Date", d.date ? fmtDateFull(d.date) : EMDASH),
        kvRow("Cabin", detailCabinLabel(d.cabin)),
        d.airlines?.length ? kvRow("Airline", d.airlines.join(", ")) : null,
        d.aircraft ? kvRow("Aircraft", el("span", {}, d.aircraft, " ", seatLink)) : null,
        d.departs_at ? kvRow("Times",
          `${String(d.departs_at).slice(-5)} → ${String(d.arrives_at || "").slice(-5)}`) : null,
        d.duration_minutes ? kvRow("Duration", durationText(d.duration_minutes)) : null,
        d.stops !== undefined && d.stops !== null
          ? kvRow("Stops", Number(d.stops) === 0 ? "nonstop" : plural(d.stops, "stop"))
          : null,
        kvRow("On-time", d.often_delayed === true
          ? el("span", { class: "c-warn" }, "often delayed ⚠")
          : d.often_delayed === false
            ? el("span", { class: "c-pos" }, "no delay flag")
            : stateAbsent()))));
    if (marketing && d.aircraft) {
      apiOptional(`/api/seatmap-url?flight=${encodeURIComponent(marketing)}&aircraft=${encodeURIComponent(d.aircraft)}`)
        .then((r) => {
          if (r?.url) {
            seatLink.append(el("a", {
              class: "link link--accent", href: r.url, target: "_blank",
              rel: "noopener",
            }, "seat map ↗"));
          }
        }).catch(() => {});
    }

    /* --------------------------------------------------- award detail */
    if (award && award.mileage_cost !== undefined && award.mileage_cost !== null) {
      const taxesKnown = Boolean(Number(award.taxes_known ?? award.taxes_known === true));
      const awardKv = el("div", { class: "kv" });
      body.append(el("div", { class: "drawer-section" },
        eyebrow(`Award · ${String(award.source || "").toUpperCase()}`),
        awardKv));
      awardKv.append(
          kvRow("Points", el("span", { class: "c-in mono" }, number(award.mileage_cost))),
          kvRow("Fees & taxes", taxesKnown
            ? el("span", { class: "c-pos mono" }, money(award.total_taxes, "USD", 2))
            : el("span", { class: "c-warn" }, "unknown — not zero")),
          kvRow("cpp vs cash", award.cpp !== undefined && award.cpp !== null
            ? el("span", { class: `mono ${award.cpp >= 1.5 ? "c-pos" : "c-warn"}` },
              `${number(award.cpp, 2)} · cabin-matched`
              + (award.cpp_bonus_adjusted
                ? ` · incl. ▲${Math.round(award.cpp_bonus_pct * 100)}% bonus` : ""))
            : stateAbsent(`${EMDASH} no same-cabin cash`)),
          kvRow("Seats", award.remaining_seats !== undefined && award.remaining_seats !== null
            ? (Number(award.remaining_seats) === 0 ? stateZero("0 · observed empty")
              : el("span", {}, number(award.remaining_seats)))
            : stateAbsent()),
      );
      if (award.tiebreak) {
        awardKv.append(kvRow("Ranking", award.tiebreak.winner
          ? el("span", { class: "c-pos" }, "wins its miles tie — lowest fees")
          : el("span", { class: "c-warn" }, award.tiebreak.reason || "")));
      }
      /* Surcharge reputation (Bundle 2 data, first surfaced v1.1). Rides in
         async; the row only appears when the state is meaningful. */
      apiOptional(`/api/enrichment/surcharge/${encodeURIComponent(award.source || "")}`)
        .then((rep) => {
          if (!rep) return;
          let node = null;
          if (rep.state === "computed" && rep.level) {
            const tone = rep.level === "high" ? "c-neg"
              : rep.level === "medium" ? "c-warn" : "c-pos";
            node = el("span", { class: `${tone} tt` },
              rep.level === "low" ? "low" : `▲ ${rep.level}`);
            node.dataset.tt = `median ${money(rep.median_fees_usd)} fees across `
              + `${plural(rep.sample, "observation")} — our own award-taxes data`;
          } else if (rep.state === "n/a") {
            node = el("span", { class: "text-dim" }, "n/a — source never reports taxes");
          }
          if (node) awardKv.append(kvRow("Surcharges", node));
        }).catch(() => {});

      /* ------------------------------------- transfer partners (Wallet) */
      /* v1.2 removed the balance-only "can you book this" verdict: it ignored
         transferable points and misled on the highest-stakes line. The
         transfer-partners list is correct and stays; a real verdict returns
         only when it is transfer-graph aware, and then built once for all. */
      const bookHost = el("div", { class: "drawer-section" }, eyebrow("Transfer partners"));
      body.append(bookHost);
      apiOptional(`/api/wallet/transfer-paths?target_program=${encodeURIComponent(award.source || "")}&amount=${award.mileage_cost}`)
        .then((paths) => {
          if (!paths) {
            /* endpoint unavailable — unknown is not "none" (FQ-11) */
            bookHost.append(el("div", { class: "state-na" },
              "transfer-partner data n/a for this program"));
            return;
          }
          const routes = (paths.paths || []).filter((p) => p.kind !== "direct");
          if (!routes.length) {
            /* FQ-11: the honest empty, same wording as RouteMaxx — a
               section that silently disappears is indistinguishable from
               one that failed to load */
            bookHost.append(el("div", { class: "state-na" },
              "no transfer partners reach this program"));
            return;
          }
          const chips = el("div", { class: "partners" });
          routes.forEach((p) => {
            const have = (p.available || 0) > 0;
            chips.append(el("span", {
              class: `partner${have ? " partner--have" : ""}`,
              title: `${p.from_program} → ${p.to_program} at ${p.ratio ?? 1}:1`
                + (p.bonus_pct ? ` · ${Math.round(p.bonus_pct * 100)}% bonus live` : ""),
            }, `${p.from_program}${have ? " ✓" : ""}`,
            p.bonus_pct ? el("span", { class: "c-warn" }, ` ▲${Math.round(p.bonus_pct * 100)}%`) : null));
          });
          bookHost.append(el("div", { class: "t-caption text-dim", style: "margin-top:2px" },
            "reachable from your transferable currencies"), chips);
          const bonus = routes.find((p) => p.bonus_pct);
          if (bonus) {
            bookHost.append(el("div", { style: "margin-top:8px" },
              chip("warn", `▲ ${Math.round(bonus.bonus_pct * 100)}% transfer bonus live · ${bonus.from_program}`)));
          }
        }).catch(() => {
          bookHost.append(el("div", { class: "state-na" },
            "transfer-partner data n/a for this program"));
        });
    } else if (d.award_no_space) {
      body.append(el("div", { class: "drawer-section" },
        eyebrow("Award"),
        stateZero("no space observed on the last search")));
    }

    /* ------------------------------------------------------- cash axis */
    const cashHost = el("div", { class: "drawer-section" },
      eyebrow("Cash"),
      el("div", { class: "kv" },
        kvRow("Price", cash && cash.price_usd !== null && cash.price_usd !== undefined
          ? el("span", { class: "c-rn mono" }, money(cash.price_usd))
          : stateAbsent()),
        cash?.price_level ? kvRow("Google signal", el("span", {
          class: cash.price_level === "low" ? "c-pos"
            : cash.price_level === "high" ? "c-warn" : "text-dim",
        }, String(cash.price_level).toUpperCase())) : null,
        cash?.booking_method ? kvRow("Booking", cash.booking_method) : null));
    body.append(cashHost);
    if (d.origin && d.destination) {
      apiOptional(`/api/cash/history?origin=${d.origin}&dest=${d.destination}&cabin=${encodeURIComponent(d.cabin || "business")}&date=${encodeURIComponent(d.date || "")}`)
        .then((history) => {
          const series = (history?.series || []).map((p) => p.price_usd);
          if (series.length >= 2) {
            cashHost.append(
              el("div", { class: "t-caption text-dim", style: "margin-top:10px" },
                `Price history · ${plural(series.length, "observation")}`),
              sparklineSvg(series, { tone: "rn", width: 340, height: 44 }));
          } else if (series.length === 1) {
            cashHost.append(el("div", { class: "t-caption text-faint", style: "margin-top:8px" },
              `1 stored observation (${money(series[0])}) — history builds as it re-prices.`));
          }
        }).catch(() => {});
    }

    /* ---------------------------------------------------- upgrade axis */
    let upgradeNode;
    if (!isUA && marketing) {
      upgradeNode = stateNa("n/a partner metal");
    } else if (!upgrade || (upgrade.pz === undefined && upgrade.pn === undefined)) {
      upgradeNode = stateAbsent();
    } else {
      upgradeNode = el("span", { class: "row", style: "gap:8px" },
        ["pz", "pn"].map((code) => {
          const seats = upgrade[code];
          if (seats === null || seats === undefined) {
            return stateAbsent(`${code.toUpperCase()} ${EMDASH}`);
          }
          if (Number(seats) === 0) return stateZero(`${code.toUpperCase()} 0`);
          return chip(code === "pz" ? "solid-pz" : "pn", `${code.toUpperCase()} ${number(seats)}`);
        }));
    }
    body.append(el("div", { class: "drawer-section" },
      eyebrow("Upgrade"), upgradeNode));

    /* ------------------------------------------- history (saved object) */
    if (opts.snapshots?.length) {
      body.append(el("div", { class: "drawer-section" },
        eyebrow(`History · ${plural(opts.snapshots.length, "snapshot")}`),
        snapshotTable(opts.snapshots)));
    }

    /* ------------------------------------------------------- actions */
    if (opts.actions?.length) {
      body.append(el("div", { class: "drawer-section row", style: "gap:10px" },
        opts.actions));
    }
  }
  return body;
}

/* The shared slide-out. opts:
   { title, sub, detail, snapshots?, actions?: [node…], context } */
function openSavedDetail(opts) {
  const d = opts.detail || {};
  openSlideOut(opts.title || (d.flight_numbers || []).join(" ") || "Detail",
    (body) => { body.append(buildSavedDetailNodes(opts)); },
    /* wide: the ONE 520px drawer — same width as RouteMaxx (PRD 2.0 §6);
       changed once here so Search, Watching and Trips all follow */
    { sub: opts.sub || `${d.origin || ""} → ${d.destination || ""} · ${d.date ? fmtDate(d.date) : ""}`,
      wide: true });
}

/* ------------------------------------------- save-to-trips dialog (shared)
   Same pattern RouteMaxx uses: pick an existing planning trip or create one,
   pick a direction, save. Used from Search detail and Watching promote. */
function openSaveToTripsDialog(detailPayload, originalQuery, onDone = null) {
  openSlideOut("Save to Trips", async (body) => {
    const trips = await apiOptional("/api/trips").catch(() => null);
    const planning = (trips?.trips || []).filter((t) => t.status === "unconfirmed");
    const select = el("select", { class: "input" },
      el("option", { value: "" }, "＋ New planning trip"),
      planning.map((t) => el("option", { value: t.id }, t.name)));
    const name = el("input", {
      class: "input input--wide",
      placeholder: `${detailPayload.origin} → ${detailPayload.destination}`,
    });
    const direction = el("select", { class: "input" },
      ["outbound", "return", "oneway"].map((dir) =>
        el("option", { value: dir, selected: dir === "outbound" }, dir)));
    const host = el("div", { class: "drawer-section" },
      field("Into trip", select),
      el("div", { style: "margin-top:10px" }, field("New trip name", name)),
      el("div", { style: "margin-top:10px" }, field("Direction", direction)),
      el("div", { class: "row", style: "margin-top:16px" },
        button("Save option", { variant: "primary", onclick: async () => {
          try {
            const result = await request("/api/trips/options", {
              trip_id: select.value ? Number(select.value) : null,
              trip_name: name.value.trim() || null,
              direction: direction.value,
              detail: detailPayload,
              original_query: originalQuery || null,
            });
            closeDrawer(false);
            toast(`Saved to Trips — option ${result.option_count} on “${result.trip.name}”.`);
            onDone?.(result);
          } catch (error) { inlineError(host, error); }
        } }),
        button("Cancel", { variant: "quiet", onclick: () => closeDrawer() })));
    body.append(host);
  }, { sub: `${detailPayload.origin} → ${detailPayload.destination} · ${fmtDate(detailPayload.date)}` });
}
