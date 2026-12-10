"""proton-calendar: a Proton Calendar tool for Hermes.

Design carried over from hermes-proton (the parts that worked):

- Structural gating: create/delete run ``--dry-run`` unless ``confirm=true``,
  so a call without explicit approval physically cannot mutate the calendar.
- Zero credential handling: login is interactive and belongs to the user; the
  plugin only reports session expiry (CLI exit code 2).
- Honest exit-code mapping instead of swallowed failures.

Fixed against hermes-proton's two shipped defects:

- The schema uses the OpenAI ``parameters`` key: the harness passes the
  schema dict through to the model API as-is, and ``input_schema`` produced
  a function with no arguments at all. The handler takes the dispatcher's
  single positional dict (``handler(args)``), not ``**kw``-only.
- Built against the pinned proton-cli 5.8.0 surface (``calendar settings
  calendars list``, ``--after/--before``, ``--dry-run/--yes``); client.py
  refuses to call any other CLI version.

Deliberate boundary: calendar only. No mail, no drive, no contacts —
Proton Mail access is out of scope by design.
"""

from __future__ import annotations

from typing import Any

from . import client as C
from .client import ProtonError

try:  # available inside Hermes; keep importable standalone for tests
    from tools.registry import tool_error, tool_result
except Exception:  # noqa: BLE001 - standalone import must work without Hermes
    import json

    def tool_error(message, **extra):
        d = {"error": message}
        d.update(extra)
        return json.dumps(d, ensure_ascii=False)

    def tool_result(data=None, **kwargs):
        return json.dumps(data if data is not None else kwargs, ensure_ascii=False)


_GATE_NOTE = (
    "Mutating actions require confirm=true. With confirm=false (default) the "
    "call runs as a --dry-run preview and changes nothing — show the preview "
    "to the user and get an explicit go-ahead before re-calling with confirm=true."
)

_AUTH_NOTE = (
    "A failure with 'authentication failed' means the saved Proton session "
    "expired. The user must run `~/.hermes/bin/proton account login` in a "
    "terminal — it needs password + 2FA and CANNOT be automated. Never guess "
    "credentials."
)

SCHEMA = {
    "description": (
        "The user's Proton Calendar, end-to-end encrypted (events decrypt locally "
        "via the pinned proton-cli build; no bridge). Read actions: calendars "
        "(list them), list (events in a date range; no dates = next 30 days), "
        "get (one event by reference). Mutating actions: create, delete — "
        "GATED: confirm=false (default) returns a --dry-run preview and "
        "changes nothing; only confirm=true applies. Calendar only — there is "
        "no mail, drive or contacts surface here. " + _GATE_NOTE + " " + _AUTH_NOTE
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["calendars", "list", "get", "create", "delete"],
                "description": "What to do. Default 'list'.",
            },
            "after": {
                "type": "string",
                "description": "For 'list': first day included, YYYY-MM-DD.",
            },
            "before": {
                "type": "string",
                "description": "For 'list': last day included, YYYY-MM-DD.",
            },
            "calendar": {
                "type": "string",
                "description": "Calendar by name or ID ('list': all calendars when omitted; 'create': default calendar when omitted).",
            },
            "limit": {
                "type": "integer",
                "description": "For 'list': max events to return.",
            },
            "ref": {
                "type": "string",
                "description": "For 'get': the event reference exactly as a list returned it.",
            },
            "refs": {
                "type": "array",
                "items": {"type": "string"},
                "description": "For 'delete': one or more event references.",
            },
            "onwards": {
                "type": "boolean",
                "description": "For 'delete': also delete every later occurrence of a recurring event.",
            },
            "title": {
                "type": "string",
                "description": "For 'create': event title. Required.",
            },
            "start": {
                "type": "string",
                "description": "For 'create': '2026-04-16T14:00', or a bare day '2026-04-16'. Required.",
            },
            "end": {
                "type": "string",
                "description": "For 'create': end day, or day + time.",
            },
            "duration": {
                "type": "string",
                "description": "For 'create': e.g. 15m, 1h, 2h30m.",
            },
            "all_day": {
                "type": "boolean",
                "description": "For 'create': make it an all-day event.",
            },
            "description": {
                "type": "string",
                "description": "For 'create': event description.",
            },
            "location": {
                "type": "string",
                "description": "For 'create': where it happens.",
            },
            "attendees": {
                "type": "array",
                "items": {"type": "string"},
                "description": "For 'create': EMAIL or EMAIL:optional (repeatable).",
            },
            "reminders": {
                "type": "array",
                "items": {"type": "string"},
                "description": "For 'create': DURATION or DURATION:email (repeatable).",
            },
            "rrule": {
                "type": "string",
                "description": "For 'create': recurrence rule, e.g. FREQ=WEEKLY;COUNT=10.",
            },
            "meet": {
                "type": "boolean",
                "description": "For 'create': true adds a Proton Meet link; omitted follows account settings.",
            },
            "confirm": {
                "type": "boolean",
                "description": "REQUIRED true for create/delete to apply. False/absent = dry-run preview only.",
            },
        },
        "required": [],
    },
}


def _gated(binary, argv, *, confirm: bool, what: str, gate_before: str | None = None) -> str:
    # gate_before: argv token the gating flag must precede. The CLI treats
    # everything after a "--" separator as positional, so a trailing
    # --dry-run/--yes would be swallowed as an event ref — the gate flag goes
    # in front of the separator, never behind it.
    flag = "--yes" if confirm else "--dry-run"
    if gate_before is not None and gate_before in argv:
        argv = argv[:argv.index(gate_before)] + [flag] + argv[argv.index(gate_before):]
    else:
        argv = argv + [flag]
    if confirm:
        result = C.run(binary, argv)
        return tool_result({"success": True, "applied": True,
                            "action": what, "result": result})
    result = C.run(binary, argv)
    return tool_result({
        "success": True,
        "applied": False,
        "dry_run": True,
        "action": what,
        "preview": result,
        "next_step": (
            f"Nothing was changed. This is a preview of '{what}'. Show it to "
            "the user; if they explicitly approve, call again with confirm=true."
        ),
    })


def _str_flag(argv, flag, value):
    if value is not None and value != "":
        argv.extend([flag, str(value)])
    return argv


def _handle_proton_calendar(args: dict) -> str:
    """Calendar tool handler. Contract: the dispatcher passes ONE positional
    dict (context kwargs like task_id are filtered out by signature
    inspection); returns a JSON string."""
    binary = C.binary_path()
    if binary is None:
        return tool_error(
            "proton binary not found. Expected ~/.hermes/bin/proton "
            f"(pinned proton-cli {C.PINNED_VERSION}).",
            meaning="binary missing")
    action = str(args.get("action") or "list").strip()
    try:
        if action == "calendars":
            return tool_result({"success": True, "calendars": C.run(
                binary, ["calendar", "settings", "calendars", "list", "--limit", "0"])})
        if action == "list":
            argv = ["calendar", "events", "list"]
            _str_flag(argv, "--after", args.get("after"))
            _str_flag(argv, "--before", args.get("before"))
            _str_flag(argv, "--calendar", args.get("calendar"))
            if args.get("limit") is not None:
                argv.extend(["--limit", str(int(args["limit"]))])
            return tool_result({"success": True, "events": C.run(binary, argv)})
        if action == "get":
            ref = args.get("ref")
            if not ref:
                return tool_error("get requires 'ref' (the event reference from a list)")
            return tool_result({"success": True, "event": C.run(
                binary, ["calendar", "events", "get", "--", str(ref)])})
        if action == "create":
            title, start = args.get("title"), args.get("start")
            if not title or not start:
                return tool_error("create requires 'title' and 'start'", gate=_GATE_NOTE)
            argv = ["calendar", "events", "create", "--title", str(title), "--start", str(start)]
            for flag, key in (("--end", "end"), ("--duration", "duration"),
                              ("--calendar", "calendar"), ("--description", "description"),
                              ("--location", "location"), ("--rrule", "rrule")):
                _str_flag(argv, flag, args.get(key))
            if args.get("all_day"):
                argv.append("--all-day")
            if args.get("meet") is True:
                argv.append("--meet")
            for attendee in args.get("attendees") or []:
                argv.extend(["--attendee", str(attendee)])
            for reminder in args.get("reminders") or []:
                argv.extend(["--remind", str(reminder)])
            return _gated(binary, argv, confirm=bool(args.get("confirm")),
                          what=f"create event '{title}'")
        if action == "delete":
            refs = args.get("refs") or ([args["ref"]] if args.get("ref") else [])
            if not refs:
                return tool_error("delete requires 'refs' (event references)", gate=_GATE_NOTE)
            for ref in refs:
                if str(ref).startswith("-"):
                    return tool_error(
                        f"ref '{ref}' starts with '-' and cannot be passed safely")
            argv = ["calendar", "events", "delete"]
            if args.get("onwards"):
                argv.append("--onwards")
            argv.extend(["--"] + [str(ref) for ref in refs])
            return _gated(binary, argv, confirm=bool(args.get("confirm")),
                          what=f"delete {len(refs)} event(s)", gate_before="--")
        return tool_error(f"unknown action: {action}",
                          valid=["calendars", "list", "get", "create", "delete"])
    except ProtonError as exc:
        return tool_error(
            str(exc),
            exit_code=exc.exit_code,
            meaning=exc.meaning,
            auth_required=exc.auth_required,
            fix=exc.fix,
        )


def _check_proton_available() -> bool:
    return C.binary_path() is not None


def register(ctx) -> None:
    """Register the calendar tool. Called once by the plugin loader."""
    ctx.register_tool(
        name="proton_calendar",
        toolset="proton_calendar",
        schema=SCHEMA,
        handler=_handle_proton_calendar,
        check_fn=_check_proton_available,
        emoji="🗓️",
    )