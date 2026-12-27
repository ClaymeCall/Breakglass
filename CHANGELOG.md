# Changelog

## 0.1.0

First public release. The pieces: the approver (page, WebAuthn approval, SSH certificate authority), the relay (delivery,
revocation list, session kill; adapters `file`, `ssh`, `pct`), the `breakglass` agent command (`request`, `wait`, `status`,
`end`, `cancel`), the forced command `bg-shell`, TOML configuration with environment overrides, notifiers (`none`,
`webhook`, `ntfy`, `gotify`), a permanent grant history with filters and download, and a phone layout with a menu.

The `pct` delivery, early revocation, the history and the page have run in the author's homelab since December 2026
(this version since 2026-12-27, with a live test of grant, end, session kill and a refused saved certificate). The `file` and
`ssh` adapters, the generic relay daemon `breakglass-relay` and the example files are covered by automated tests but have
not run in production.
