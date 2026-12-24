"use strict";
/* Trips — Bundle 1 rebuild. Journeys the user has COMMITTED to (PRD §5);
   the question is how to book. Three states as tabs:
   - Planning (committed, comparing): 1..N LIVE options — each a saved
     object with history, Refresh, and other-currency. Confirm promotes one
     and ARCHIVES the rest.
   - Upcoming (confirmed, future): live upgrade tracking + award fallback.
   - Past (confirmed, completed): collapsed, always rendered.

   Shares pastePanel/tripForm/bookingBlock/segmentRow/statCell with app.js
   and the detail slide-out with Search/Watching (detail.js).

   Loaded before app.js; helpers resolve at call time. */

function tripsState() {
  if (!state.trips) state.trips = { tab: "plan" };
  return state.trips;
}

async function renderTrips(root, token) {
  const ts = tripsState();
  const page = el("div", { class: "page" });
  root.append(page);
  const formHost = el("div");
  page.append(el("div", { class: "page-head" },
    el("div", {},
      el("h1", {}, "Trips"),
      el("div", { class: "sub" }, "Trips you've committed to. Compare options, confirm the best, then track it.")),
    button("＋ New trip", { variant: "primary", onclick: () => {
      formHost.querySelector(".form-panel")?.remove();
      formHost.append(tripForm(formHost));
    } })));
  page.append(formHost);
  const slot = el("div", {}, el("span", { class: "skel skel--tile" }));
  page.append(slot);

  const [data, fallbackData] = await Promise.all([
    api("/api/trips"),
    apiOptional("/api/awards/fallbacks").catch(() => null),
  ]);
  if (token !== state.renderToken) return;
  clear(slot);

  const fallbacks = new Map((fallbackData?.fallbacks || [])
    .map((f) => [f.segment_id, f]));
  for (const trip of data.trips || []) {
    for (const booking of trip.bookings || []) {
      for (const segment of booking.segments || []) {
        segment.award_fallback = fallbacks.get(segment.id) || null;
      }
    }
  }

  const trips = data.trips || [];
  const unassigned = data.unassigned_bookings || [];
  const today = new Date().toISOString().slice(0, 10);
  const isPast = (trip) => {
    const end = trip.end_date || trip.start_date;
    return end ? end < today : false;
  };
  const planning = trips.filter((t) => t.status === "unconfirmed");
  const confirmed = trips.filter((t) => t.status !== "unconfirmed");
  const upcoming = confirmed.filter((t) => !isPast(t))
    .sort((a, b) => String(a.start_date || "9999").localeCompare(String(b.start_date || "9999")));
  const past = confirmed.filter(isPast);

  /* ------------------------------------------------------- state tabs */
  const tabs = el("div", { class: "tabs" });
  const host = el("div");
  slot.append(tabs, host);
  const defs = [
    { id: "plan", label: "Planning", count: planning.length },
    { id: "upcoming", label: "Upcoming", count: upcoming.length },
    { id: "past", label: "Past", count: past.length },
  ];
  const paintTabs = () => {
    clear(tabs);
    defs.forEach((def) => tabs.append(el("button", {
      class: `tab${ts.tab === def.id ? " tab--active" : ""}`,
      type: "button",
      onclick: () => { ts.tab = def.id; paintTabs(); paintTab(); },
    }, def.label, el("span", { class: "badge" }, String(def.count)))));
  };
  const paintTab = () => {
    clear(host);
    if (ts.tab === "plan") paintPlanning(host);
    else if (ts.tab === "upcoming") paintUpcoming(host);
    else paintPast(host);
  };
  paintTabs();
  paintTab();

  /* ========================================================== PLANNING */
  function paintPlanning(into) {
    if (!planning.length) {
      into.append(emptyState(
        "Nothing in planning. Promote a watch, save a Search result to Trips, or save a RouteMaxx journey — options land here for comparison.",
        button("Go to Search", { variant: "primary", onclick: () => setView("search") }),
        { inline: true }));
      return;
    }
    planning.forEach((trip) => into.append(planningCard(trip)));
  }

  function planningCard(trip) {
    const options = trip.options || [];
    const candidates = options.filter((o) => o.status === "candidate");
    const archived = options.filter((o) => o.status === "archived");
    const card = el("section", { class: "tile tile--cap cap-warn trip-card" });

    card.append(el("div", { class: "trip-head" },
      el("div", {},
        el("span", { style: "font:var(--t-h3);color:var(--text-hi)" }, trip.name),
        el("span", { class: "mono text-dim t-caption", style: "margin-left:10px" },
          [trip.start_date, trip.end_date].filter(Boolean).map(fmtDate).join(" – ")),
        el("span", { class: "text-faint t-caption", style: "margin-left:10px" },
          `${plural(trip.party_size || 1, "traveller")} · committed`)),
      el("div", { class: "row" },
        button("＋ Add option", { small: true, onclick: () => setView("search"),
          title: "Save an option from Search or RouteMaxx into this trip" }),
        link("edit", () => {
          card.querySelector(".form-panel")?.remove();
          card.append(tripForm(card, trip));
        }),
        link("delete", () => inlineConfirm(card,
          `Delete ${trip.name} and its ${plural(options.length, "option")} (history included)?`, async () => {
            await api(`/api/trips/${trip.id}`, { method: "DELETE" });
            render();
          }), "link link--neg"))));

    /* stat strip — three data states hold in every tile */
    const totals = candidates.map((o) => o.summary?.total_out_of_pocket)
      .filter((v) => v !== null && v !== undefined);
    const miles = candidates.map((o) => o.summary?.total_miles)
      .filter((v) => v !== null && v !== undefined && v > 0);
    const decisionBy = trip.start_date
      ? (() => {
        const day = parseDay(trip.start_date);
        day.setDate(day.getDate() - 10);
        return `~T-10 · ${fmtDate(day.toISOString().slice(0, 10))}`;
      })() : null;
    card.append(el("div", { class: "trip-stats" },
      statCell("Options", number(candidates.length)),
      statCell("Best out-of-pocket", totals.length
        ? el("span", { class: "c-pos mono" }, money(Math.min(...totals)))
        : el("span", { class: "state-absent mono" }, EMDASH)),
      statCell("Cheapest miles", miles.length
        ? el("span", { class: "mono" }, compactMiles(Math.min(...miles)))
        : candidates.some((o) => o.summary?.total_miles === 0)
          ? el("span", { class: "state-zero" }, "0 · all-cash options")
          : el("span", { class: "state-absent mono" }, EMDASH)),
      statCell("Decision by", decisionBy || el("span", { class: "state-absent mono" }, EMDASH))));

    const optsHost = el("div", { style: "padding-top:6px" });
    card.append(optsHost);
    optsHost.append(el("div", { class: "opt-head" },
      "Options · compare and confirm one",
      el("span", { class: "text-faint", style: "text-transform:none;letter-spacing:0;font-weight:400" },
        " · each is live — re-prices & keeps history")));
    if (!candidates.length) {
      optsHost.append(el("div", { class: "t-caption text-faint", style: "padding:6px 0" },
        "No live options — add one from Search, RouteMaxx, or a promoted watch."));
    }
    const bestTotal = totals.length ? Math.min(...totals) : null;
    candidates.forEach((option) => {
      optsHost.append(optionCard(trip, option,
        bestTotal !== null && option.summary?.total_out_of_pocket === bestTotal));
    });

    /* Options the user passed on stay VISIBLE — archived, never deleted. */
    if (archived.length) {
      const hostA = el("div", { hidden: true });
      optsHost.append(el("button", {
        class: "collapse-head", type: "button", "aria-expanded": "false",
        onclick: (event) => {
          hostA.hidden = !hostA.hidden;
          event.currentTarget.setAttribute("aria-expanded", String(!hostA.hidden));
          event.currentTarget.firstChild.textContent = hostA.hidden ? "▸" : "▾";
        },
      }, el("span", {}, "▸"), ` Passed on · ${plural(archived.length, "option")}`), hostA);
      archived.forEach((option) => {
        hostA.append(el("div", { class: "t-caption text-dim", style: "padding:4px 0" },
          `${option.direction} · ${optionRouteText(option)} · `,
          el("span", { class: "mono" }, optionTotalText(option)),
          " · ", link("view", () => viewOption(option))));
      });
    }
    return card;
  }

  function optionRouteText(option) {
    const su = option.summary || {};
    if (su.hub) return `${su.origin || EMDASH} → ${su.destination || EMDASH} via ${su.hub}`;
    const flights = (su.flight_numbers || []).join(" ");
    return `${flights ? `${flights} · ` : ""}${su.origin || EMDASH} → ${su.destination || EMDASH}`;
  }

  function optionTotalText(option) {
    const su = option.summary || {};
    return su.total_out_of_pocket !== null && su.total_out_of_pocket !== undefined
      ? money(su.total_out_of_pocket) : EMDASH;
  }

  function optionCard(trip, option, isBest) {
    const su = option.summary || {};
    const isJourney = option.source === "routemaxx";
    const conn = su.connection_risk;
    const connChip = conn
      ? chip(conn === "ok" ? "pos" : "warn",
        `${conn === "ok" ? "✓" : "⚠"} ${su.connection_minutes != null
          ? `${Math.floor(su.connection_minutes / 60)}h${String(su.connection_minutes % 60).padStart(2, "0")} conn`
          : conn}`)
      : null;
    /* the split: cash + points + fees, colored per stream */
    const splitParts = [];
    if (su.cash_usd !== null && su.cash_usd !== undefined) {
      splitParts.push(el("span", { class: "c-rn mono" }, money(su.cash_usd)));
    }
    if (su.total_miles) {
      if (splitParts.length) splitParts.push(" + ");
      splitParts.push(el("span", { class: "c-in mono" }, compactMiles(su.total_miles)));
    }
    if (su.award_fees !== null && su.award_fees !== undefined) {
      splitParts.push(" + ");
      splitParts.push(el("span", { class: "c-warn mono" }, money(su.award_fees)));
    }
    const cpp = su.blended_cpp;

    const om = (k, v) => el("div", { class: "om" },
      el("div", { class: "cell-k" }, k), el("div", { class: "cell-v" }, v));
    const busy = (btn, label) => { btn.disabled = true; btn.textContent = label; };
    const otherAxis = !isJourney
      ? (su.award_miles && (su.cash_usd === null || su.cash_usd === undefined) ? "cash"
        : (su.cash_usd !== null && !su.award_miles ? "award" : "cash"))
      : null;

    return el("div", { class: `opt${isBest ? " opt--best" : ""}` },
      el("div", {},
        el("div", { class: "oroute mono" },
          optionRouteText(option),
          isBest ? chip("solid-in", "best value") : null,
          connChip,
          option.watch_id ? chip("plan", "from watch") : null),
        el("div", { class: "ometa" },
          om("Total", el("span", { class: "mono", style: "font-size:15px" }, optionTotalText(option))),
          om("Split", splitParts.length ? el("span", {}, splitParts)
            : el("span", { class: "state-absent mono" }, EMDASH)),
          om("Stops", su.stops !== null && su.stops !== undefined
            ? String(su.stops) : el("span", { class: "state-absent mono" }, EMDASH)),
          om("cpp", cpp !== null && cpp !== undefined
            ? el("span", { class: `mono ${cpp >= 1.5 ? "c-in" : "c-warn"}` }, number(cpp, 1))
            : el("span", { class: "state-absent mono" }, EMDASH)),
          om("Source", el("span", { class: "osrc" }, isJourney ? "RouteMaxx" : "Search")))),
      el("div", { class: "oside" },
        el("div", { class: "opt-actions" },
          button("✓ Confirm", { variant: "primary", small: true, onclick: async (event) => {
            busy(event.currentTarget, "Confirming…");
            try {
              const result = await request(`/api/trips/options/${option.id}/confirm`, {});
              toast(`Confirmed — ${trip.name} moves to Upcoming; ${plural(result.archived_options, "option")} archived (kept, not deleted).`);
              ts.tab = "upcoming";
              render();
            } catch (error) { toast(String(error.message || error)); }
          } }),
          button("Detail", { small: true, onclick: () => viewOption(option) })),
        el("div", { class: "opt-actions" },
          button("↻ Refresh", { variant: "quiet", small: true, onclick: async (event) => {
            busy(event.currentTarget, "Re-pricing…");
            try {
              await request(`/api/trips/options/${option.id}/refresh`, {});
              announce("Option re-priced — snapshot appended.");
              render();
            } catch (error) { toast(String(error.message || error)); }
          } }),
          otherAxis ? button(`＋ ${otherAxis === "cash" ? "Cash" : "Award"} check`, {
            variant: "quiet", small: true,
            title: `Search the ${otherAxis} side of this option`,
            onclick: async (event) => {
              busy(event.currentTarget, "Searching…");
              try {
                await request(`/api/trips/options/${option.id}/currency`, { axis: otherAxis });
                announce(`${otherAxis} axis searched and recorded.`);
                render();
              } catch (error) { toast(String(error.message || error)); }
            } }) : null),
        el("span", { class: "text-faint mono t-caption" },
          `priced ${ago(option.priced_at || option.captured_at)} ago`,
          option.snapshot_count > 1 ? ` · ${plural(option.snapshot_count, "snapshot")}` : ""),
        link("remove option", async () => {
          await api(`/api/trips/options/${option.id}`, { method: "DELETE" });
          render();
        }, "link link--neg")));
  }

  async function viewOption(option) {
    try {
      const full = await api(`/api/trips/options/${option.id}`);
      if (full.journey && (full.journey.legs || []).length) {
        /* journey options open the SAME journey drawer RouteMaxx uses */
        rmxOpenDetail(full.journey, { readOnly: true, capturedAt: full.captured_at });
      } else {
        openSavedDetail({
          title: (full.detail?.flight_numbers || []).join(" ") || "Option",
          detail: full.detail || {},
          snapshots: full.snapshots || [],
          context: "trip",
        });
      }
    } catch (error) { toast(String(error.message || error)); }
  }

  /* ========================================================== UPCOMING */
  function paintUpcoming(into) {
    const pasteHost = el("div");
    into.append(el("div", { style: "display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-bottom:22px" },
      pastePanel(data, null, () => render()),
      el("div", { class: "tile", style: "display:flex;flex-direction:column;justify-content:center;align-items:center;gap:8px;color:var(--text-dim)" },
        el("div", { style: "font-size:22px" }, "＋"),
        button("Add a trip manually", { onclick: () => {
          pasteHost.querySelector(".form-panel")?.remove();
          pasteHost.append(tripForm(pasteHost));
        } }),
        pasteHost)));
    if (!upcoming.length && !unassigned.length) {
      into.append(emptyState("No upcoming trips. Confirm a planning option or paste a confirmation above.", null, { inline: true }));
      return;
    }
    upcoming.forEach((trip) => into.append(upcomingCard(trip)));
    if (unassigned.length) {
      into.append(section("Bookings without a trip", unassigned.map((b) => bookingBlock(b))));
    }
  }

  function upcomingCard(trip) {
    const bookings = trip.bookings || [];
    const segments = bookings.flatMap((b) => b.segments || []);
    const paid = bookings.reduce((sum, b) => sum + Number(b.total_paid || 0), 0);
    const states = segments.map((s) => segState(s));
    const confirmable = states.filter((s) => s === "confirmable").length;
    const waitlisted = states.filter((s) => s === "waitlisted").length;
    const cleared = states.filter((s) => s === "cleared").length;
    const upgradeBits = [
      cleared ? el("span", { class: "c-pos" }, `${cleared} cleared`) : null,
      confirmable ? el("span", { class: "c-pos" }, `${confirmable} confirmable`) : null,
      waitlisted ? el("span", { class: "c-warn" }, `${waitlisted} waitlisted`) : null,
    ].filter(Boolean);
    const withFallback = segments.filter((s) => s.award_fallback);

    const card = el("section", { class: "tile tile--cap cap-rn trip-card" });
    const pasteHost = el("div");
    card.append(el("div", { class: "trip-head" },
      el("div", {},
        el("span", { style: "font:var(--t-h3);color:var(--text-hi)" }, trip.name),
        el("span", { class: "mono text-dim t-caption", style: "margin-left:10px" },
          [trip.start_date, trip.end_date].filter(Boolean).map(fmtDate).join(" – ")),
        el("span", { style: "margin-left:10px" }, chip("rn", "confirmed"))),
      el("div", { class: "row" },
        button("＋ Check award fallback", { small: true, onclick: async (event) => {
          /* Confirmed trips RETAIN award search (PRD §5.2): re-search award
             on the booked segments as a backup. */
          const btn = event.currentTarget;
          btn.disabled = true;
          btn.textContent = "Searching award…";
          try {
            await request("/api/awards/jobs/booked", {});
            announce("Award fallback search complete for booked segments.");
            render();
          } catch (error) {
            btn.disabled = false;
            btn.textContent = "＋ Check award fallback";
            toast(String(error.message || error));
          }
        } }),
        link("+ paste booking", () => {
          pasteHost.querySelector(".paste-panel")?.remove();
          pasteHost.append(pastePanel(data, trip, () => render()));
        }),
        link("+ booking", () => bookingForm(pasteHost, trip.id)),
        link("edit", () => {
          pasteHost.querySelector(".form-panel")?.remove();
          pasteHost.append(tripForm(pasteHost, trip));
        }),
        link("delete", () => inlineConfirm(card,
          `Delete ${trip.name}? Its bookings will be kept without a trip.`, async () => {
            await api(`/api/trips/${trip.id}`, { method: "DELETE" });
            render();
          }), "link link--neg"))));
    card.append(pasteHost);

    /* PQP projection is not computed per-trip by the engine — honest dash. */
    card.append(el("div", { class: "trip-stats" },
      statCell("Paid", paid ? money(paid) : el("span", { class: "state-absent mono" }, EMDASH)),
      statCell("PQP proj.", el("span", { class: "state-absent tt", "data-tt": "The engine projects PQP across all bookings, not per trip" }, EMDASH)),
      statCell("Segments", number(segments.length)),
      statCell("Upgrades", upgradeBits.length
        ? el("span", { class: "row", style: "gap:8px" }, upgradeBits)
        : segments.length
          ? el("span", { class: "text-faint" }, "none tracked")
          : el("span", { class: "state-absent mono" }, EMDASH))));

    card.append(el("div", { class: "opt-head", style: "margin-top:12px" },
      "Confirmed itinerary · live tracking"));
    bookings.forEach((booking) => {
      booking._party_size = trip.party_size || 1;
      card.append(bookingBlock(booking, true));
    });
    if (!bookings.length) {
      card.append(el("div", { class: "t-caption text-faint", style: "padding:10px 0" },
        "No bookings yet — paste a confirmation into this trip."));
    }
    /* Options passed on at confirm time stay VIEWABLE — archived, never
       deleted (PRD §5.1). */
    const archived = (trip.options || []).filter((o) => o.status === "archived");
    if (archived.length) {
      const hostA = el("div", { hidden: true });
      card.append(el("button", {
        class: "collapse-head", type: "button", "aria-expanded": "false",
        onclick: (event) => {
          hostA.hidden = !hostA.hidden;
          event.currentTarget.setAttribute("aria-expanded", String(!hostA.hidden));
          event.currentTarget.firstChild.textContent = hostA.hidden ? "▸" : "▾";
        },
      }, el("span", {}, "▸"), ` Passed on · ${plural(archived.length, "option")}`), hostA);
      archived.forEach((option) => {
        hostA.append(el("div", { class: "t-caption text-dim", style: "padding:4px 0" },
          `${option.direction} · ${optionRouteText(option)} · `,
          el("span", { class: "mono" }, optionTotalText(option)),
          option.snapshot_count > 1 ? ` · ${plural(option.snapshot_count, "snapshot")}` : "",
          " · ", link("view", () => viewOption(option))));
      });
    }
    /* the fallback-watch note: award search stayed ON for this trip */
    if (withFallback.length) {
      const f = withFallback[0];
      /* the record's awards ride sorted canonical-best-first */
      const bestAward = (f.award_fallback?.awards || [])[0] || f.award_fallback;
      card.append(el("div", { class: "pattern-box", style: "margin-top:12px" },
        el("span", { class: "mono text-hi" }, "Fallback watch"),
        ` · if the upgrade doesn't clear, ${f.flight_number} has `,
        el("span", { class: "c-in mono" },
          `${compactMiles(valueOf(bestAward, "mileage_cost", "miles"))} award space`),
        " as a backup. ",
        el("span", { class: "text-faint" },
          "Tracked automatically because award search stays on for confirmed trips.")));
    }
    return card;
  }

  /* ============================================================== PAST */
  function paintPast(into) {
    /* Past ALWAYS renders — even empty — so the page has no dead tab. */
    const paid = past.reduce((sum, t) => sum + (t.bookings || [])
      .reduce((s, b) => s + Number(b.total_paid || 0), 0), 0);
    if (!past.length) {
      into.append(emptyState("No past trips yet — completed trips collapse into this tab.", null, { inline: true }));
      return;
    }
    const recent = past.slice(0, 3);
    const older = past.slice(3);
    recent.forEach((trip) => into.append(pastRow(trip)));
    if (older.length) {
      const host = el("div", { hidden: true });
      into.append(el("button", {
        class: "collapse-head", type: "button", "aria-expanded": "false",
        onclick: (event) => {
          host.hidden = !host.hidden;
          event.currentTarget.setAttribute("aria-expanded", String(!host.hidden));
          event.currentTarget.firstChild.textContent = host.hidden ? "▸" : "▾";
        },
      }, el("span", {}, "▸"), ` ${plural(older.length, "more past trip")} · ${money(paid)} total paid`), host);
      older.forEach((trip) => host.append(pastRow(trip)));
    }
  }

  function pastRow(trip) {
    const bookings = trip.bookings || [];
    const paid = bookings.reduce((sum, b) => sum + Number(b.total_paid || 0), 0);
    const segments = bookings.flatMap((b) => b.segments || []);
    const card = el("section", { class: "tile tile--cap cap-rule trip-card trip-card--past" });
    card.append(el("div", { class: "trip-head" },
      el("div", {},
        el("span", { style: "font:var(--t-h3);color:var(--text-hi)" }, trip.name),
        el("span", { class: "mono text-dim t-caption", style: "margin-left:10px" },
          [trip.start_date, trip.end_date].filter(Boolean).map(fmtDate).join(" – ")),
        el("span", { class: "text-faint t-caption", style: "margin-left:10px" }, "completed")),
      el("div", { class: "row" },
        el("span", { class: "mono text-dim t-caption" },
          paid ? money(paid) : EMDASH,
          segments.length ? ` · ${plural(segments.length, "segment")}` : ""))));
    return card;
  }
}
