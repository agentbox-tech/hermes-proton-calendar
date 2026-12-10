"""Offline checks for the proton-calendar plugin. No network, no account.

Run: python3 test_proton_calendar.py   (also pytest-compatible)

The plugin package lives in a hyphenated directory, so it is loaded via
importlib with an explicit package name.
"""

from __future__ import annotations

import importlib.util
import inspect
import json
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parent

_spec = importlib.util.spec_from_file_location(
    "proton_calendar", PKG / "__init__.py", submodule_search_locations=[str(PKG)])
pc = importlib.util.module_from_spec(_spec)
sys.modules["proton_calendar"] = pc
_spec.loader.exec_module(pc)

client = pc.client


class FakeProc:
    def __init__(self, rc=0, stdout="", stderr=""):
        self.returncode = rc
        self.stdout = stdout
        self.stderr = stderr


STATE = {"version": "5.8.0", "route": None, "calls": []}


def fake_spawn(argv, *, timeout=120):
    STATE["calls"].append(list(argv))
    if len(argv) > 1 and argv[1] == "version":
        return FakeProc(0, f"Version:   {STATE['version']}\nGo: go1.27.4\n")
    if STATE["route"] is not None:
        return STATE["route"](argv)
    return FakeProc(0, '{"ok": true}')


def reset(**kw):
    STATE["version"] = kw.pop("version", "5.8.0")
    STATE["route"] = kw.pop("route", None)
    STATE["calls"] = []
    client._spawn = fake_spawn
    client.binary_path = lambda: "/fake/proton"


def main_argv():
    return STATE["calls"][-1]


def expect(cond, label):
    if not cond:
        raise AssertionError(label)
    print(f"  ok   {label}")


# ---------------------------------------------------------------- checks

def test_schema_shape():
    """The upstream killer: schema must use OpenAI 'parameters', not input_schema."""
    reset()
    expect("parameters" in pc.SCHEMA, "schema has 'parameters' key")
    expect("input_schema" not in pc.SCHEMA, "schema has no 'input_schema' key")
    props = pc.SCHEMA["parameters"]["properties"]
    expect(isinstance(props, dict) and "action" in props, "parameters.properties non-empty")
    actions = props["action"]["enum"]
    expect(actions == ["calendars", "list", "get", "create", "delete"], "action enum exact")
    expect(not {"send", "upload", "trash", "download"} & set(actions), "no mutating mail/drive actions")
    expect("keyword" not in props, "no keyword param (CLI keyword search is slow and unreliable)")


def test_handler_signature():
    """Dispatcher passes ONE positional dict; handler must not be **kw-only."""
    params = list(inspect.signature(pc._handle_proton_calendar).parameters.values())
    expect(params and params[0].kind == inspect.Parameter.POSITIONAL_OR_KEYWORD,
           "handler accepts a positional dict")


def test_version_pin_ok():
    reset()
    out = json.loads(pc._handle_proton_calendar({"action": "calendars"}))
    expect(out["success"], "pinned version passes")
    expect(any(c[1] == "version" for c in STATE["calls"]), "version checked before call")


def test_version_pin_mismatch():
    reset(version="5.9.0")
    out = json.loads(pc._handle_proton_calendar({"action": "calendars"}))
    expect("error" in out, "mismatched version refused")
    expect("pinned" in out["error"] and "5.8.0" in out["error"], "error names the pin")
    expect(len(STATE["calls"]) == 1, "no calendar call made after refusal")


def test_version_unparseable():
    reset()
    client._spawn = lambda argv, *, timeout=120: FakeProc(0, "no version here")
    out = json.loads(pc._handle_proton_calendar({"action": "calendars"}))
    expect("error" in out, "unparseable version refused")


def test_calendars_command():
    reset()
    pc._handle_proton_calendar({"action": "calendars"})
    argv = main_argv()
    idx = argv.index("calendar")
    expect(argv[idx:idx + 4] == ["calendar", "settings", "calendars", "list"],
           "calendars uses 'calendar settings calendars list'")
    expect("--output" in argv and "--no-input" in argv, "json + no-input flags appended")
    expect(argv.index("--output") < idx, "global flags precede the subcommand")


def test_list_flag_mapping():
    reset()
    pc._handle_proton_calendar({"action": "list", "after": "2026-03-02",
                                "before": "2026-03-09"})
    argv = main_argv()
    expect("--after" in argv and "--before" in argv, "list maps to --after/--before")
    expect("--start" not in argv and "--end" not in argv, "no legacy --start/--end flags")
    expect("--keyword" not in argv, "keyword never reaches the CLI")


def test_create_gating():
    reset()
    out = json.loads(pc._handle_proton_calendar(
        {"action": "create", "title": "T", "start": "2026-03-12T10:00"}))
    argv = main_argv()
    expect("--dry-run" in argv and "--yes" not in argv, "create defaults to --dry-run")
    expect(out["applied"] is False and out["dry_run"], "create without confirm reports dry_run")
    expect("confirm=true" in out["next_step"], "preview tells agent to ask first")

    reset()
    out = json.loads(pc._handle_proton_calendar(
        {"action": "create", "title": "T", "start": "2026-03-12T10:00", "confirm": True}))
    argv = main_argv()
    expect("--yes" in argv and "--dry-run" not in argv, "confirmed create uses --yes")
    expect(out["applied"] is True, "confirmed create reports applied")


def test_create_fields():
    reset()
    pc._handle_proton_calendar({"action": "create", "title": "T", "start": "2026-03-12T10:00",
                                "all_day": False, "attendees": ["a@b.c"],
                                "reminders": ["15m"], "rrule": "FREQ=WEEKLY", "meet": True})
    argv = main_argv()
    expect("--all-day" not in argv, "all_day=False does not emit --all-day")
    expect("--meet" in argv, "meet=True emits --meet")
    expect(argv[argv.index("--attendee") + 1] == "a@b.c", "attendee passes through")
    expect(argv[argv.index("--remind") + 1] == "15m", "reminder passes through")
    expect("--rrule" in argv, "rrule passes through")


def test_create_requires_title_start():
    reset()
    out = json.loads(pc._handle_proton_calendar({"action": "create"}))
    expect("error" in out and "title" in out["error"], "create without title/start errors")
    expect(len(STATE["calls"]) == 0, "validation happens before any CLI call")


def test_delete_gating_and_safety():
    reset()
    out = json.loads(pc._handle_proton_calendar({"action": "delete", "refs": ["abc123"]}))
    argv = main_argv()
    expect("--dry-run" in argv and "--yes" not in argv, "delete defaults to --dry-run")
    # Regression: the gate flag must precede the "--" separator. Appended
    # after it, the CLI swallows it as a second positional ref and the
    # "preview" call becomes a real delete attempt that hangs.
    expect(argv.index("--dry-run") < argv.index("--"), "dry-run gate precedes -- separator")
    sep = argv.index("--")
    expect(argv[sep + 1:] == ["abc123"], "refs are the only positionals")

    reset(route=lambda argv: FakeProc(0, '{"ok": true}'))
    out = json.loads(pc._handle_proton_calendar(
        {"action": "delete", "refs": ["abc123"], "onwards": True, "confirm": True}))
    argv = main_argv()
    expect("--yes" in argv and "--onwards" in argv, "confirmed delete: --yes + --onwards")
    expect(argv.index("--yes") < argv.index("--"), "yes gate precedes -- separator")

    reset()
    out = json.loads(pc._handle_proton_calendar({"action": "delete", "refs": ["--yes"]}))
    expect("error" in out and "starts with" in out["error"], "leading-dash ref refused")
    expect(len(STATE["calls"]) == 0, "refusal before any CLI call")


def test_auth_expiry_mapping():
    reset(route=lambda argv: FakeProc(2, "", "You are not signed in."))
    out = json.loads(pc._handle_proton_calendar({"action": "calendars"}))
    expect("error" in out, "exit 2 surfaces as error")
    expect(out.get("auth_required") is True, "exit 2 flagged auth_required")
    expect("account login" in (out.get("fix") or ""), "fix tells the user to re-login")


def test_exit_code_mapping():
    for rc, meaning in ((1, "bad argument"), (3, "not found"), (5, "network or server problem")):
        reset(route=lambda argv, rc=rc: FakeProc(rc, "", "boom"))
        out = json.loads(pc._handle_proton_calendar({"action": "calendars"}))
        expect(out.get("meaning") == meaning, f"exit {rc} -> {meaning}")


def test_missing_binary():
    reset()
    client.binary_path = lambda: None
    out = json.loads(pc._handle_proton_calendar({"action": "calendars"}))
    expect("error" in out and "not found" in out["error"], "missing binary errors cleanly")


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        print(f"== {t.__name__} ==")
        try:
            t()
        except AssertionError as exc:
            failed += 1
            print(f"  FAIL {exc}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"  ERROR {type(exc).__name__}: {exc}")
    total = len(tests)
    print(f"\n{total - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())