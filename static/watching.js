"use strict";
/* Watching — Bundle 1 rebuild. Things being MONITORED, not committed to
   (PRD §4). Two-pane: scannable watch list left, the FULL saved-object
   detail right — same richness as Search (shared component), plus the
   three live axes, pattern box, history table, and the action bar:
   Refresh · Search other currency · Open in Search · Alerts · Stop ·
   Promote to trip.

   Loaded before app.js; helpers resolve at call time. */

function watchingState() {
  if (!state.watching) state.watching = { selectedId: null };
  return state.watching;
}

async function renderWatching(root, token) {
  const w = watchingState();
  const page = el("div", { class: "page" });
  root.append(page);
  page.append(el("div", { class: "page-head" },
    el("div", {}, el("h1", {}, "Watching"),
      el("div", { class: "sub" },
        "Routes and fares you're monitoring — not committed yet. They re-price nightly and alert you.")),
    button("↻ Re-price all", { onclick: async (event) => {
      const btn = event.currentTarget;
      btn.disabled = true;
      btn.textContent = "Re-pricing…";
      try {
        const result = await request("/api/watches/run");
        announce(`${plural(result.repriced, "watch")} re-priced.`);
        render();
      } catch (error) {
        btn.disabled = false;
        btn.textContent = "↻ Re-price all";
        inlineError(page, error);
      }
    } })));

  const pane = el("div", { class: "wpane" },
    el("span", { class: "skel skel--tile" }));
  page.append(pane);

  let data;
  try { data = await api("/api/watching"); }
  catch (error) {
    clear(pane).append(notice(`Watching failed to load: ${error.message}`, "neg"));
    return;
  }
  if (token !== state.renderToken) return;
  const watches = data.watches || [];
  clear(pane);
  if (!watches.length) {
    pane.append(emptyState("Nothing watched yet. Watch a route from Search — the save keeps its full detail and re-prices nightly.",
      button("Go to Search", { variant: "primary", onclick: () => setView("search") })));
    return;
  }
  /* fired alerts float to the top */
  watches.sort((a, b) => (b.open_alerts?.length || 0) - (a.open_alerts?.length || 0));
  if (!watches.some((watch) => watch.id === w.selectedId)) {
    w.selectedId = watches[0].id;
  }

  const list = el("div", { class: "wlist" });
  const detail = el("div", { class: "wdetail" });
  pane.append(list, detail);

  const paintList = () => {
    clear(list);
    watches.forEach((watch) => {
      const alerts = watch.open_alerts || [];
      const cashDelta = watch.axes?.cash?.delta;
      const awardDelta = watch.axes?.award?.delta;
      const moved = [
        ["cash", cashDelta, (v) => money(Math.abs(v))],
        ["award", awardDelta, (v) => compactMiles(Math.abs(v))],
      ].filter(([, delta]) => delta !== null && delta !== undefined && Number(delta) !== 0);
      const mark = alerts.length ? chip("neg", "alert")
        : moved.length
          ? el("span", { class: `mono t-caption ${moved[0][1] < 0 ? "c-pos" : "c-neg"}` },
            `${moved[0][1] < 0 ? "▼" : "▲"} ${moved[0][2](moved[0][1])}`)
          : el("span", { class: "mono text-dim t-caption" }, "stable");
      const tracked = watch.tracked || [];
      const series = (tracked.includes("award") && watch.axes?.award?.sparkline?.length
        ? watch.axes.award.sparkline
        : watch.axes?.cash?.sparkline || []).map((p) => p.value).filter((v) => v !== null);
      const item = el("button", {
        class: `witem${watch.id === w.selectedId ? " witem--sel" : ""}`,
        type: "button",
        onclick: () => { w.selectedId = watch.id; paintList(); paintDetail(); },
      },
      el("div", { class: "wr" },
        el("span", { class: "wroute" },
          watchLabel(watch),
          watch.is_multicity ? el("span", { class: "chip chip-region", style: "margin-left:6px;font-size:10px" }, "multi") : null),
        mark),
      el("div", { class: "wmeta" },
        [[watch.departure_date, watch.date_range_end].filter(Boolean).map(fmtDate).join(" – "),
          watch.cabin,
          `watching ${tracked.join("+") || "all"}`,
          watch.last_checked ? `checked ${ago(watch.last_checked)}` : "never checked"]
          .filter(Boolean).join(" · ")),
      series.length >= 3
        ? el("div", { style: "margin-top:8px" },
          sparklineSvg(series, { tone: alerts.length ? "neg" : "info", width: 260, height: 26 }))
        : null,
      watch.in_planning
        ? el("div", { style: "margin-top:8px" }, chip("plan", "in planning")) : null);
      list.append(item);
    });
    list.append(el("button", {
      class: "wadd", type: "button",
      onclick: () => setView("search"),
    }, "＋ watch a new route — save a search from Search"));
  };

  const paintDetail = async () => {
    const watch = watches.find((x) => x.id === w.selectedId);
    clear(detail);
    if (!watch) return;
    const tracked = watch.tracked || [];
    const otherAxis = tracked.includes("award") && !tracked.includes("cash") ? "cash"
      : tracked.includes("cash") && !tracked.includes("award") ? "award" : null;

    /* ------------------------------------------------ header + action bar */
    const busy = (btn, label) => { btn.disabled = true; btn.textContent = label; };
    detail.append(el("div", { class: "detail-head" },
      el("div", {},
        el("h2", { style: "font:var(--t-h2);color:var(--text-hi)" }, watchLabel(watch)),
        el("div", { class: "sub", style: "margin-top:4px" },
          [[watch.departure_date, watch.date_range_end].filter(Boolean).map(fmtDate).join(" – "),
            watch.cabin,
            `watching since ${ago(watch.created_at)} ago`,
            watch.is_multicity ? "multi-city — re-runs with its saved expansion" : null,
          ].filter(Boolean).join(" · "),
          watch.in_planning ? el("span", { style: "margin-left:10px" }, chip("plan", "in planning")) : null)),
      el("div", { class: "actionbar" },
        button("↻ Refresh", { variant: "primary", small: true, onclick: async (event) => {
          busy(event.currentTarget, "Re-running…");
          try {
            /* Refresh re-runs EXACTLY the original query (PRD §3.1) */
            await request(`/api/watches/${watch.id}/refresh`);
            announce("Original search re-run — snapshot appended.");
            render();
          } catch (error) { inlineError(detail, error); }
        } }),
        otherAxis ? button(`＋ Search ${otherAxis}`, { small: true, onclick: async (event) => {
          busy(event.currentTarget, "Searching…");
          try {
            await request(`/api/watches/${watch.id}/axes`, { axis: otherAxis });
            announce(`${otherAxis} axis added — now tracked.`);
            render();
          } catch (error) { inlineError(detail, error); }
        } }) : null,
        button("⌕ Open in Search", { small: true, onclick: () => {
          const s = searchState();
          const q = watch.original_query || {};
          s.origin = watch.origin || q.origin || "";
          s.dest = watch.destination || q.destination || "";
          s.date = watch.departure_date || q.date || s.date;
          s.cabin = watch.cabin || q.cabin || s.cabin;
          s.mode = q.mode || (tracked.length === 2 ? "both" : tracked[0] || "award");
          if (q.filters) Object.assign(s.filters, q.filters);
          s.results = null;
          s.tab = "route";
          setView("search");
        } }),
        button("✎ Alerts", { variant: "quiet", small: true, onclick: () => alertEditor(detail, watch) }),
        button("⏸ Stop watching", { variant: "quiet", small: true, onclick: () => {
          inlineConfirm(detail,
            watch.in_planning
              ? `Stop watching ${watchLabel(watch)}? Its trip option stays in planning; the watch, pins, and history go.`
              : `Stop watching ${watchLabel(watch)}? Its pins and history go with it.`,
            async () => {
              await api(`/api/watches/${watch.id}`, { method: "DELETE" });
              render();
            }, "Stop watching");
        } }))));

    (watch.open_alerts || []).forEach((alert) => {
      detail.append(el("div", { style: "margin:14px 0 4px" },
        chip("neg", `⚑ Alert · ${alertSentence(alert)}`)));
    });

    /* ------------------------------------------------- three live axes */
    const axes = el("div", { class: "axes-grid" });
    detail.append(axes);
    axes.append(
      axisCard(watch, "award", "Award", "in", (v) => compactMiles(v), tracked),
      axisCard(watch, "cash", "Cash", "rn", (v) => money(v), tracked),
      axisCard(watch, "upgrade", "Upgrade", "pz", (v) => `PZ ${number(v)}`, ["upgrade", ...tracked]));

    function axisCard(watchRow, axis, labelText, tone, format, trackedList) {
      const summary = watchRow.axes?.[axis] || {};
      const isTracked = trackedList.includes(axis);
      const card = el("div", { class: `axis-card axis-card--${tone}${isTracked ? "" : " axis-card--muted"}` });
      card.append(el("div", { class: "ak" }, labelText,
        isTracked && axis !== "upgrade" ? chip(tone === "in" ? "in" : "rn", "watched") : null));
      if (!isTracked) {
        card.append(
          el("div", { class: "av state-absent mono" }, EMDASH),
          el("div", { class: "amuted" }, "not tracked on this watch"),
          el("button", { class: "link link--accent asearch", type: "button",
            onclick: async (event) => {
              event.currentTarget.textContent = "searching…";
              try {
                await request(`/api/watches/${watchRow.id}/axes`, { axis });
                render();
              } catch (error) { inlineError(detail, error); }
            } }, `⌕ search this axis`));
        return card;
      }
      const current = summary.current;
      const delta = summary.delta;
      const series = (summary.sparkline || []).map((p) => p.value).filter((v) => v !== null);
      const bits = [];
      if (summary.detail?.source) bits.push(String(summary.detail.source).toUpperCase());
      if (summary.detail?.cpp !== undefined && summary.detail?.cpp !== null) bits.push(`${number(summary.detail.cpp, 1)} cpp`);
      if (summary.detail?.price_level) bits.push(`Google ${String(summary.detail.price_level).toUpperCase()}`);
      const risingGood = axis === "upgrade";
      card.append(el("div", { class: "av mono" },
        current === null || current === undefined
          ? (summary.checked_at
            ? el("span", { class: "state-zero" }, axis === "award" ? "no space" : axis === "cash" ? "no fare" : "0")
            : el("span", { class: "state-absent" }, EMDASH))
          : format(current),
        axis === "award" && summary.detail?.taxes !== undefined && summary.detail?.taxes !== null
          ? el("span", { class: "text-dim", style: "font-size:13px" }, ` +${money(summary.detail.taxes)}`) : null));
      if (delta !== null && delta !== undefined && Number(delta) !== 0) {
        const falling = Number(delta) < 0;
        const good = risingGood ? !falling : falling;
        card.append(el("div", { class: `adelta mono ${good ? "c-pos" : "c-neg"}` },
          `${falling ? "▼" : "▲"} ${axis === "cash" ? money(Math.abs(delta)) : number(Math.abs(delta))}`,
          bits.length ? el("span", { class: "text-dim" }, ` · ${bits.join(" · ")}`) : null));
      } else if (bits.length) {
        card.append(el("div", { class: "adelta mono text-dim" }, bits.join(" · ")));
      }
      card.append(series.length >= 2
        ? sparklineSvg(series, { tone, width: 180, height: 32 })
        : el("div", { class: "t-caption text-faint", style: "margin-top:8px" },
          summary.checked_at ? `checked ${ago(summary.checked_at)} ago` : "no checks yet"));
      return card;
    }

    /* ---------------------------------------------------- pattern box */
    const patternHost = el("div", { class: "pattern-box" }, el("span", { class: "skel skel--line" }));
    detail.append(patternHost);

    /* -------------------------------------- FULL detail (shared nodes) */
    if (watch.detail) {
      detail.append(el("div", { style: "margin-top:18px" },
        buildSavedDetailNodes({ detail: watch.detail, context: "watch" })));
    } else {
      detail.append(el("div", { class: "t-caption text-faint", style: "margin:16px 0" },
        "This watch predates the saved-object model — no stored detail payload. Open in Search and re-save to upgrade it."));
    }

    /* -------------------------------------------------- history table */
    const snapshots = watch.snapshots || [];
    detail.append(el("div", { class: "section-t" },
      `History · last ${plural(Math.min(snapshots.length, 8), "snapshot")}`));
    if (snapshots.length) {
      detail.append(snapshotTable(snapshots));
    } else {
      detail.append(el("div", { class: "t-caption text-faint" },
        "No snapshots yet — the nightly job (or ↻ Refresh) appends them."));
    }

    /* ------------------------------------------------- footer actions */
    detail.append(el("div", { class: "row", style: "margin-top:20px;gap:10px" },
      button("✈ Promote to trip", { variant: "primary", small: true, onclick: () => {
        promoteDialog(watch);
      } }),
      otherAxis ? button(`☆ Also watch ${otherAxis}`, { small: true, onclick: async () => {
        try {
          await request(`/api/watches/${watch.id}/axes`, { axis: otherAxis });
          render();
        } catch (error) { inlineError(detail, error); }
      } }) : null));

    /* pins */
    const pins = watch.pins || [];
    if (pins.length) {
      const kv = el("div", { class: "kv", style: "margin-top:14px" });
      pins.forEach((pin) => kv.append(el("div", { class: "kv-row" },
        el("span", { class: "k" }, `◎ ${pin.kind} · ${pin.detail}`),
        el("span", { class: "v" },
          pin.baseline_value !== null && pin.baseline_value !== undefined
            ? `baseline ${pin.kind === "cash" ? money(pin.baseline_value) : number(pin.baseline_value)} · ` : "",
          link("unpin", async () => {
            await api(`/api/watches/pins/${pin.id}`, { method: "DELETE" });
            render();
          })))));
      detail.append(el("div", { class: "section-t" }, "Pins"), kv);
    }

    /* pattern facts from the full history (async fill) */
    const history = await api(`/api/watches/${watch.id}/history`).catch(() => null);
    if (token !== state.renderToken) return;
    clear(patternHost);
    if (!history) {
      patternHost.append("No history yet — the nightly job populates it.");
      return;
    }
    const strip = history.inventory_strip || [];
    const daysSeen = new Set(strip.map((c) => String(c.ingested_at).slice(0, 10))).size;
    const pzOpen = strip.filter((c) => Number(c.pz) > 0).length;
    if (strip.length) {
      patternHost.append(
        el("span", { class: "mono text-hi" }, "Pattern"),
        ` · PZ open in ${pzOpen} of the last ${plural(strip.length, "export")}`
        + (daysSeen ? ` across ${plural(daysSeen, "day")}` : "") + ". ",
        el("span", { class: "text-dim" }, `Based on ${plural(strip.length, "export")}.`));
      const cells = el("div", { class: "row", style: "gap:3px;margin-top:10px" });
      strip.forEach((cell) => {
        const seats = cell.pz;
        cells.append(el("span", {
          title: `${seats === null || seats === undefined ? "not observed" : plural(seats, "seat")} · ${fmtStamp(cell.ingested_at)}`,
          style: `width:14px;height:${seats > 0 ? 20 : 14}px;border-radius:2px;background:${seats > 0 ? "var(--pz)" : "var(--surface-3)"}`,
        }));
      });
      patternHost.append(cells);
    } else {
      patternHost.append("No inventory strip — this watch has no exact route set.");
    }
    const fired = history.alerts || [];
    if (fired.length) {
      patternHost.append(el("div", { class: "kv", style: "margin-top:12px" },
        fired.slice(0, 5).map((alert) => kvRow(fmtStamp(alert.fired_at),
          `${alertSentence(alert)}${alert.cleared_at ? ` · cleared ${ago(alert.cleared_at)}` : " · open"}`))));
    }
  };

  /* Promote keeps the watch (PRD §4.2): pick/create the planning trip. */
  function promoteDialog(watch) {
    openSlideOut("Promote to trip", async (body) => {
      const trips = await apiOptional("/api/trips").catch(() => null);
      const planning = (trips?.trips || []).filter((t) => t.status === "unconfirmed");
      const select = el("select", { class: "input" },
        el("option", { value: "" }, "＋ New planning trip"),
        planning.map((t) => el("option", { value: t.id }, t.name)));
      const name = el("input", { class: "input input--wide", placeholder: watchLabel(watch) });
      const direction = el("select", { class: "input" },
        ["outbound", "return", "oneway"].map((dir) => el("option", { value: dir }, dir)));
      const host = el("div", { class: "drawer-section" },
        el("div", { class: "t-caption text-dim", style: "margin-bottom:14px" },
          "Copies this watch into a planning trip as a live option. The watch stays here with an “in planning” badge — you keep the alerts."),
        field("Into trip", select),
        el("div", { style: "margin-top:10px" }, field("New trip name", name)),
        el("div", { style: "margin-top:10px" }, field("Direction", direction)),
        el("div", { class: "row", style: "margin-top:16px" },
          button("Promote", { variant: "primary", onclick: async () => {
            try {
              const result = await request(`/api/watches/${watch.id}/promote`, {
                trip_id: select.value ? Number(select.value) : null,
                trip_name: name.value.trim() || null,
                direction: direction.value,
              });
              closeDrawer(false);
              toast(`Promoted to “${result.trip.name}” — the watch stays, now in planning.`);
              render();
            } catch (error) { inlineError(host, error); }
          } }),
          button("Cancel", { variant: "quiet", onclick: () => closeDrawer() })));
      body.append(host);
    }, { sub: watchLabel(watch) });
  }

  function alertEditor(host, watch) {
    host.querySelector(".form-panel")?.remove();
    const cash = el("input", { class: "input input--narrow", type: "number", min: "0", value: watch.cash_alert_below ?? "", placeholder: "2000" });
    const award = el("input", { class: "input input--narrow", type: "number", min: "0", value: watch.award_alert_below ?? "", placeholder: "80000" });
    const upgrade = el("input", { type: "checkbox", checked: Boolean(watch.upgrade_alert_any) });
    const form = el("div", { class: "form-panel" },
      el("div", { class: "row row--end" },
        field("Cash below $", cash), field("Award below mi", award),
        el("label", { class: "check" }, upgrade, "any upgrade space"),
        button("Save alerts", { variant: "primary", small: true, onclick: async () => {
          try {
            await request(`/api/watches/${watch.id}`, {
              origin: watch.origin, destination: watch.destination,
              departure_date: watch.departure_date, date_range_end: watch.date_range_end,
              cabin: watch.cabin, programs: watch.programs, label: watch.label,
              cash_alert_below: cash.value === "" ? null : Number(cash.value),
              award_alert_below: award.value === "" ? null : Number(award.value),
              upgrade_alert_any: upgrade.checked,
              is_multicity: Boolean(watch.is_multicity),
              expanded_airports: watch.expanded_airports || null,
            }, "PATCH");
            announce("Alerts saved.");
            render();
          } catch (error) { inlineError(form, error); }
        } })));
    host.append(form);
  }

  paintList();
  paintDetail();
}

function watchLabel(watch) {
  return watch.label
    || [watch.origin, watch.destination].filter(Boolean).join(" → ")
    || `watch ${watch.id}`;
}

function alertSentence(alert) {
  const value = alert.kind === "cash_below" ? money(alert.value) : number(alert.value);
  const threshold = alert.kind === "cash_below" ? money(alert.threshold) : number(alert.threshold);
  if (alert.kind === "upgrade_open") return `upgrade space opened (${plural(alert.value, "seat")})`;
  return `${alert.kind === "cash_below" ? "cash" : "award"} ${value} crossed below ${threshold}`;
}
