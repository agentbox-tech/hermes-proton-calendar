# proton-calendar

A Proton Calendar tool for Hermes — one tool, `proton_calendar`, five
actions: `calendars`, `list`, `get` (reads) and `create`, `delete` (mutations).

## Boundaries (hard)

- **Calendar only.** No mail, drive, contacts or pass surface exists in this
  plugin — Proton Mail access is out of scope by design.
- **Structural gating.** `create`/`delete` without `confirm=true` run the CLI
  with `--dry-run` and return a preview; they physically cannot mutate. With
  `confirm=true` they run `--yes`. The agent must show the preview to the user
  and get explicit approval before the second call.
- **Zero credentials.** Login (`proton account login`, password + 2FA) is
  interactive and belongs to the user. The plugin never handles credentials; CLI
  exit 2 is reported as `auth_required: true` with the re-login fix.

## Version pin (hard)

`client.PINNED_VERSION` is the exact proton-cli version this plugin's command
and flag surface is written against (currently **5.8.0**, the lerchster build
with `calendar settings calendars list`, `--after/--before`, `--dry-run/--yes`).
Every call checks `proton version` first and **refuses any other version** —
silent CLI drift is exactly what killed hermes-proton.

To upgrade the CLI: run `proton <cmd> --help` for every command in
`__init__.py`, adjust this plugin, run the test suite, then bump the pin.

## Install

```bash
cp -r ~/projects/proton-calendar ~/.hermes/plugins/proton_calendar
rm -rf ~/.hermes/plugins/proton_calendar/.git
hermes plugins doctor ~/.hermes/plugins/proton_calendar   # must report: 1 tool(s)
hermes plugins enable proton_calendar
```

Plugin code loads once per hosting process — restart the hermes process after
(installing/updating), not just a new chat session.

Requires the CLI at `~/.hermes/bin/proton` (prebuilt proton-cli release,
sha256-verified against the release checksums).

## Test

```bash
python3 test_proton_calendar.py   # offline: no network, no account
```

Live smoke (read-only): ask the agent "what's on my Proton calendar next week",
or run `~/.hermes/bin/proton calendar settings calendars list --output json --no-input`.

## License

MIT — see [LICENSE](LICENSE).
