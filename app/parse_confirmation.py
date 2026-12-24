"""Parse a pasted united.com confirmation into structured segments.

Both engines send the full pasted text to Anthropic. Nothing is redacted
automatically; the UI discloses this and asks for confirmation before each
request. One engine is chosen per request (DECISIONS 10):

1. The Claude Code CLI, when installed. It uses whatever login the CLI has
   stored, so a request may count against plan limits or incur charges.
   ANTHROPIC_*/CLAUDE_* variables are removed from its environment so stray
   API variables are not picked up. It runs in an empty temporary directory
   with tools, MCP servers, slash commands, settings files and session
   persistence disabled.
2. The `anthropic` SDK, only when the CLI is absent and an API key is set.
   This is billed to that key. A CLI failure never falls back to it.

Failures raise a generic error without raw engine output, which could echo
the pasted text. Cleared saves no trip until the user confirms the parsed
segments in the review step; that does not undo the transmission to Anthropic.
Fields the model reports as missing are returned as explicit nulls so the UI
can flag them. Extracted values can still be wrong and need review.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any

SCHEMA_INSTRUCTIONS = """\
Extract every flight segment from this airline confirmation text. Reply with
ONLY a JSON object, no prose, of the shape:
{"confirmation": "<PNR or null>",
 "total_paid": <number or null>,
 "segments": [{
   "departure_date": "YYYY-MM-DD or null",
   "flight_number": "UA123 or null",
   "operating_carrier": "two-letter code, null when United operates",
   "origin": "IATA or null", "destination": "IATA or null",
   "depart_time": "HH:MM 24h or null", "arrive_time": "HH:MM 24h or null",
   "cabin": "economy|premium_plus|business|first or null",
   "fare_class": "single letter or null", "seat": "e.g. 20L or null"}]}
Use null for anything not present in the text. Never guess a value."""


class ParseUnavailable(RuntimeError):
    """No parse engine is usable, or the selected engine failed."""


# Shown to the user in place of raw engine errors, which may contain pasted text.
ENGINE_FAILURES = {
    "claude_cli": (
        "The Claude Code CLI could not parse this confirmation. The paid API "
        "was not tried. Check that the CLI is up to date and logged in, or "
        "enter the segments manually."),
    "anthropic_api": (
        "The Anthropic API could not parse this confirmation. Check the API "
        "key and account, or enter the segments manually."),
}

CLI_ARGS = (
    "-p", "--output-format", "json",
    "--tools", "",
    "--strict-mcp-config",
    "--mcp-config", '{"mcpServers":{}}',
    "--no-session-persistence",
    "--disable-slash-commands",
    "--safe-mode",
    "--setting-sources", "",
)


def _sanitized_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items()
            if not (k.startswith("ANTHROPIC_") or k.startswith("CLAUDE_"))}


def _extract_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("{"):
        return json.loads(text)
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        raise ValueError("no JSON object in model output")
    return json.loads(match.group(0))


def _via_cli(confirmation_text: str) -> dict[str, Any] | None:
    cli = shutil.which("claude")
    if not cli:
        return None
    prompt = f"{SCHEMA_INSTRUCTIONS}\n\n---\n{confirmation_text}"
    # Resolve before changing cwd, in case PATH contains a relative entry.
    cli = os.path.abspath(cli)
    with tempfile.TemporaryDirectory(
            prefix="cleared-parse-", ignore_cleanup_errors=True) as workdir:
        result = subprocess.run(
            [cli, *CLI_ARGS],
            input=prompt, capture_output=True, text=True, timeout=120,
            cwd=workdir, env={**_sanitized_env(), "PWD": workdir})
    if result.returncode != 0:
        raise ParseUnavailable(ENGINE_FAILURES["claude_cli"])
    envelope = json.loads(result.stdout)
    if not isinstance(envelope, dict) or envelope.get("is_error"):
        raise ParseUnavailable(ENGINE_FAILURES["claude_cli"])
    return _extract_json(str(envelope.get("result")))


def _via_api(confirmation_text: str) -> dict[str, Any] | None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
    except ImportError:
        return None
    client = anthropic.Anthropic()
    message = client.messages.create(
        model="claude-opus-4-8",
        max_tokens=2000,
        messages=[{"role": "user",
                   "content": f"{SCHEMA_INSTRUCTIONS}\n\n---\n{confirmation_text}"}])
    return _extract_json("".join(
        block.text for block in message.content if block.type == "text"))


SEGMENT_FIELDS = ("departure_date", "flight_number", "operating_carrier",
                  "origin", "destination", "depart_time", "arrive_time",
                  "cabin", "fare_class", "seat")


def _clean_segment(raw: dict[str, Any]) -> dict[str, Any]:
    seg = {field: raw.get(field) for field in SEGMENT_FIELDS}
    for field in ("flight_number", "origin", "destination", "operating_carrier",
                  "fare_class"):
        if isinstance(seg[field], str):
            seg[field] = seg[field].strip().upper() or None
    if seg["operating_carrier"] == "UA":
        seg["operating_carrier"] = None
    # operating_carrier is not flagged: null is the correct value for United
    # metal, not a parse failure.
    seg["unparsed_fields"] = [field for field in SEGMENT_FIELDS
                              if field != "operating_carrier"
                              and seg[field] in (None, "")]
    return seg


def parse_confirmation(confirmation_text: str) -> dict[str, Any]:
    """Returns {engine, confirmation, total_paid, segments:[...]} — each
    segment carries `unparsed_fields` naming what the model could not read."""
    text = confirmation_text.strip()
    if not text:
        raise ValueError("nothing pasted")
    for engine, fn in (("claude_cli", _via_cli), ("anthropic_api", _via_api)):
        try:
            parsed = fn(text)
            if parsed is None:
                continue  # Engine not available here; nothing was sent.
            segments = [_clean_segment(seg)
                        for seg in parsed.get("segments") or []]
            return {"engine": engine,
                    "confirmation": (str(parsed.get("confirmation")).strip().upper()
                                     if parsed.get("confirmation") else None),
                    "total_paid": parsed.get("total_paid"),
                    "segments": segments}
        except Exception:
            # Raw errors can carry pasted text, so discard the details.
            pass
        # Raised outside the handler so the original error is not chained.
        # Stopping here also prevents a fallback to another engine.
        raise ParseUnavailable(ENGINE_FAILURES[engine])
    raise ParseUnavailable(
        "No parse engine available. Install the Claude Code CLI or set "
        "ANTHROPIC_API_KEY. Manual segment entry remains available.")
