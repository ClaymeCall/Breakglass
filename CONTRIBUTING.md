# Contributing

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v     # needs ssh-keygen and sshd (openssh-client, openssh-server); ~15 s
```

The tests use a real unprivileged `sshd` (revocation list, forced command, session kill) and the real approver
handlers; only things that cannot exist locally are faked.

Browser checks (not part of the unit run: they need `pip install playwright` and `playwright install chromium`):

```bash
python tests/ui/ui_history.py     # history view: paging, filters, escaping, download, deep link   (27 checks)
python tests/ui/ui_phone.py       # phone layout: menu, screens, focus, 44 px tap targets, resize  (56 checks)
python tests/ui/make_screenshots.py   # regenerates assets/screenshots/ (README images) from the real page with demo data; run it after a visible UI change
python tests/ui/make_screenshots.py --mockups   # the same, plus the three phone screens on 3D phones in assets/mockups/ (see tests/ui/mockup/README.md)
```

They start real approvers on localhost with seeded state and exit non-zero if any check fails. `UI_SHOTS=<dir>` keeps the
screenshots; `REHEARSAL_BROWSER_HELPER=<module>` names a module with `launch(playwright)` for a Chromium that needs special libraries.

Rules the tests enforce:

- **No site-specific strings** in the code or the page (names, addresses, hardware). Everything site-specific is a setting;
  `tests/test_approver.py::Generic` fails if one slips in. `pct`/Proxmox may appear only in the delivery adapter and its
  settings.
- **Every setting is documented**: `docs/configuration.md` is generated (`python3 bgconfig.py --reference > docs/configuration.md`)
  and a test compares it with the schema; the files in `examples/` are validated by the same loader the programs use.
- **A test must be able to fail**: when you add a safety property, break the code on purpose and watch the test go red.
- The page uses no inline scripts or styles (strict CSP).

Licence: contributions are under the project licence ([LICENSE](LICENSE)).
