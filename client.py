"""proton-calendar client mechanics.

Subprocess wrapper around the pinned proton-cli build. Owns three things the
tool layer must not re-derive: where the binary lives, which CLI version this
plugin is compatible with, and how the CLI's exit codes map to errors.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

# The command/flag surface this plugin is written against. Any other version
# is refused before a call is made: the CLI has changed shape between releases
# (calendar calendars list -> calendar settings calendars list,
# --start/--end -> --after/--before), and silent drift is the failure mode
# this pin exists to prevent. To upgrade: run the CLI's --help for every
# command this plugin builds, adjust client.py, then update the pin here.
PINNED_VERSION = "5.8.0"

EXIT_MEANING = {
    1: "bad argument",
    2: "authentication failed",
    3: "not found",
    4: "ambiguous or conflicting",
    5: "network or server problem",
    130: "cancelled",
}

AUTH_FIX = (
    "The saved Proton session has expired. The user must run "
    "`~/.hermes/bin/proton account login` in a terminal — password + 2FA are "
    "interactive and cannot be automated. Never guess credentials."
)


class ProtonError(Exception):
    def __init__(self, message, *, exit_code=None, meaning=None,
                 auth_required=False, fix=None):
        super().__init__(message)
        self.exit_code = exit_code
        self.meaning = meaning
        self.auth_required = auth_required
        self.fix = fix


def binary_path():
    """~/.hermes/bin/proton first, then $PATH. None when neither exists."""
    home = Path(os.environ.get("HERMES_HOME") or (Path.home() / ".hermes"))
    candidate = home / "bin" / "proton"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    return shutil.which("proton")


def _spawn(argv, *, timeout=120):
    # The single seam tests monkeypatch. stdin is DEVNULL so any interactive
    # prompt the CLI might raise becomes a clean EOF error instead of an
    # indefinite hang on the hosting process's stdin.
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                          stdin=subprocess.DEVNULL)


def detected_version(binary):
    """Version string reported by the CLI, or None when unparseable."""
    try:
        proc = _spawn([binary, "version"], timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProtonError(f"Could not run {binary}: {exc}") from exc
    match = re.search(r"^Version:\s+(\S+)", proc.stdout or "", re.M)
    return match.group(1) if match else None


def check_version(binary):
    """Refuse any CLI whose version is not the pinned one."""
    found = detected_version(binary)
    if found is None:
        raise ProtonError(
            f"{binary} did not report a version; refusing to call it. "
            f"Expected a proton-cli build at version {PINNED_VERSION}.",
            meaning="cli version unparseable")
    if found != PINNED_VERSION:
        raise ProtonError(
            f"proton-calendar plugin is pinned to proton-cli {PINNED_VERSION}; "
            f"found {found}. The command/flag surface is not guaranteed to "
            "match the pin, so the call was refused. To upgrade: verify the "
            "`proton calendar` command surface against client.py, then update "
            "PINNED_VERSION.",
            meaning="cli version mismatch")


def run(binary, args, *, timeout=120):
    """One CLI call: version pin first, then the command.

    Returns parsed JSON when the CLI emits it, otherwise the raw text. CLI
    exit codes surface as ProtonError with meaning/auth_required/fix set —
    never swallowed, never guessed.
    """
    check_version(binary)
    # Global flags go BEFORE the subcommand: run() must never append flags
    # after the caller's args, because a "--" separator in the args would
    # turn every trailing flag into a positional argument.
    argv = [binary, "--output", "json", "--no-input", *args]
    try:
        proc = _spawn(argv, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ProtonError(
            f"proton-cli timed out after {timeout}s",
            meaning="network or server problem") from exc
    except OSError as exc:
        raise ProtonError(f"Could not run {binary}: {exc}") from exc
    rc = proc.returncode
    if rc != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise ProtonError(
            detail or EXIT_MEANING.get(rc, f"proton-cli exited {rc}"),
            exit_code=rc,
            meaning=EXIT_MEANING.get(rc),
            auth_required=(rc == 2),
            fix=AUTH_FIX if rc == 2 else None)
    out = (proc.stdout or "").strip()
    if not out:
        return {"success": True, "output": ""}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"success": True, "output": out}