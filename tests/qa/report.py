"""One report generator for the consolidated QA suite → QA-REPORT.md.

Renders: the pass/fail matrix grouped by layer, the invariant map
(I1–I16 × location), the strict console gate, and the gesture log proving
click-to-resolve throughout.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

LAYERS = [
    ("layer1_api", "Layer 1 · API contract"),
    ("layer2_ui", "Layer 2 · User functionality (gestures)"),
    ("layer3_integration", "Layer 3 · Cross-feature integration"),
    ("invariants", "★ Invariants (I1–I16)"),
]


def _short(nodeid: str) -> str:
    return nodeid.split("::", 1)[1] if "::" in nodeid else nodeid


def write_report(results: dict, console: list, gestures: list,
                 out_path: Path) -> None:
    lines: list[str] = []
    n_pass = sum(1 for r in results.values() if r.get("outcome") == "passed")
    n_fail = sum(1 for r in results.values()
                 if r.get("outcome") not in ("passed", "skipped"))
    n_skip = sum(1 for r in results.values() if r.get("outcome") == "skipped")
    lines += [
        "# Cleared — consolidated QA suite report",
        "",
        f"Generated {time.strftime('%Y-%m-%d %H:%M')} · "
        f"**{n_pass} passed · {n_fail} failed · {n_skip} skipped** · "
        f"{len(console)} console error(s) recorded",
        "",
        "Run: `.venv/bin/python -m pytest tests/qa -q` · "
        "order-independence: prefix `QA_SHUFFLE_MODULES=<seed>`",
        "",
    ]

    for prefix, title in LAYERS:
        block = {k: v for k, v in results.items() if f"/{prefix}/" in k}
        if not block:
            continue
        lines += [f"## {title}", "",
                  "| case | outcome | s | what it asserts |",
                  "|---|---|---:|---|"]
        for nodeid in sorted(block):
            r = block[nodeid]
            mark = {"passed": "✅", "skipped": "⏭"}.get(r.get("outcome"), "❌")
            doc = (r.get("doc") or "").split("\n")[0][:110]
            lines.append(f"| `{_short(nodeid)}` | {mark} {r.get('outcome')} |"
                         f" {r.get('duration', 0)} | {doc} |")
        lines.append("")

    failures = {k: v for k, v in results.items()
                if v.get("outcome") not in ("passed", "skipped")}
    if failures:
        lines += ["## Failures", ""]
        for nodeid, r in failures.items():
            lines += [f"### `{nodeid}`", "```",
                      (r.get("longrepr") or "")[-1500:], "```", ""]

    # ---- invariant map --------------------------------------------------
    map_path = Path(__file__).parent / "results" / "invariant_map.json"
    if map_path.exists():
        inv_map = json.loads(map_path.read_text())
        lines += ["## ★ Invariant map — every location, not once", "",
                  "| invariant | location | asserted by |", "|---|---|---|"]
        for inv in sorted(inv_map):
            for location, how in inv_map[inv]:
                lines.append(f"| {inv} | {location} | {how} |")
        lines.append("")

    # ---- console gate ---------------------------------------------------
    lines += ["## Console gate (strict — no allowlist)", ""]
    if console:
        lines.append(f"**{len(console)} error(s) — the gate is RED:**")
        for c in console[:20]:
            lines.append(f"- `{c.get('test','?')}` · {c.get('kind')} · "
                         f"{c.get('text','')[:160]}")
    else:
        lines.append("0 console/page errors across the entire suite run.")
    lines.append("")

    # ---- gesture log ----------------------------------------------------
    lines += ["## Gesture log (type → CLICK, never tab)", ""]
    lines += [f"- {g}" for g in gestures] or ["- (no airport gestures this run)"]
    lines.append("")

    out_path.write_text("\n".join(lines))
    print(f"\n[qa] report written → {out_path}")
