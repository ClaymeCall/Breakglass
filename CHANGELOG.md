# Changelog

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
