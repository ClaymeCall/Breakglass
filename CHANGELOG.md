# Changelog

## Unreleased

- **3D device mockups** (`tests/ui/mockup/`): screenshots on a 3D laptop and phone, rendered locally with three.js in headless Chromium
  (software WebGL, about 10 s an image) from CC0 glTF models, with no online service and no credit line to carry. A transparent or
  gradient background. `make_screenshots.py --mockups` writes `assets/mockups/hero-{dark,light}.png` (the home page of an active grant
  on a laptop beside the same grant on a phone, at different angles) from the real page. Provenance and licences (CC0 models, MIT
  three.js, Apache-2.0 texture transcoder) are in the folder's README; tests check the files, the models' hashes and the image helpers.
  About 5 MB of vendored files. The README opens with this image (it replaces the flat desktop screenshot); "On your phone" keeps the
  three plain screenshots.
- **README redesigned** as a product page: logo and tagline, badges, a desktop hero image, a sequence diagram of one grant
  (Mermaid), a real terminal session, three phone screens (approve, watch, look back), a feature table, a short start and an
  honest status note. Every image has a dark and a light version that follows the reader's theme.
- **Screenshots** in `assets/screenshots/` are generated from the real page with made-up demo data (a "Deploy bot" asking for
  access to `build-01`, documentation addresses only) by `tests/ui/make_screenshots.py`, so they can be refreshed and carry no
  real site data.
- The version badge reads the newest release tag from GitHub (`img.shields.io/github/v/tag`), so a release never needs a README edit; the
  status note no longer names a version. The README status note is brought up to date (it runs on the author's homelab, with the live
  revoke checks done).
- Tests: every local file the README links must exist, the eight screenshots must be PNGs, the diagram must be a Mermaid
  sequence diagram, and the README must not hard-code the current version (3 new tests, 193 in all).

## 0.1.3

No behaviour change for the relay or the approver logic; the page gets its new look.

- **New logo.** The page's icon, favicon and header mark are the new Breakglass mark (an orange arrow breaking through glass shards).
  `favicon.svg` follows the light/dark theme and is also the 30 px header mark; `favicon.ico` (16/32/48 px) and
  `apple-touch-icon.png` (180 px) are linked from the page and served. The whole brand kit (light and dark marks and lockups,
  small-size marks for under 40 px, PNG icons 16 to 512 px) is in `assets/logo/`, and the README shows the lockup (light or dark
  with the reader's theme). The old rounded-square icon is gone.
- A binary file (PNG, ICO) is no longer served with `; charset=utf-8` in its content type.
- Tests: the page's icon links are real files of the declared type and size, the page copies equal the brand kit, the README's
  logo links resolve, the lab-string scan reads the kit's SVGs and skips images (4 new tests, 190 in all).
- If you set `[web] ui_dir`, copy the two new files (`favicon.ico`, `apple-touch-icon.png`) next to your `favicon.svg`.

## 0.1.2

- **Fix: ending a grant could let the next command of a running script start.** The relay signalled the processes of a session
  in whatever order a Python `set` happened to give (ascending pid numbers in practice). When a command died before the shell that
  was running it, the shell woke up and could run the next command of its script, as root, after the revocation and before its
  own signal arrived (`ssh host 'a; sleep 300; b'` could print the output of `b`). The shell the session registered is now
  signalled first and every process after its parent (`descendants()` is breadth first), the other processes and the sshd session
  process after that; the 3-second wait and the final SIGKILL are unchanged. Found because the end-to-end revocation test failed
  intermittently in CI. Three new tests: a real process tree, the parent-before-child property, and a fabricated process table
  in which the shell's pid is higher than its children's (the case an ascending-pid order gets wrong). Documented in
  `docs/design-notes.md`.

## 0.1.1

- **Fix: a request could be lost while it was being written.** Clients create `<queue>/.tmp-<id>` and rename it to `<id>.json`;
  the relay removed every name that was not a valid request name at once, so a poll that fell between the two steps deleted the
  file and the client's rename failed (a few percent of requests from a shell client, rarely from the `breakglass` command).
  A `.tmp-` name is now left alone for 60 seconds (judged by `stat` alone: never opened, never followed, a future date counts as
  stale), does not use up a round's 20 requests, and a flood of them (over 200 at a time) is discarded as before. Seven new tests;
  they fail on 0.1.0 code. Documented in `docs/agent-command.md`.

## 0.1.0

First public release. The pieces: the approver (page, WebAuthn approval, SSH certificate authority), the relay (delivery,
revocation list, session kill; adapters `file`, `ssh`, `pct`), the `breakglass` agent command (`request`, `wait`, `status`,
`end`, `cancel`), the forced command `bg-shell`, TOML configuration with environment overrides, notifiers (`none`,
`webhook`, `ntfy`, `gotify`), a permanent grant history with filters and download, and a phone layout with a menu.

The `pct` delivery, early revocation, the history and the page have run in the author's homelab since December 2026
(this version since 2026-12-27, with a live test of grant, end, session kill and a refused saved certificate). The `file` and
`ssh` adapters, the generic relay daemon `breakglass-relay` and the example files are covered by automated tests but have
not run in production.
