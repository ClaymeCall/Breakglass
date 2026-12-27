<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lockup-dark-bg.svg">
    <img src="assets/logo/lockup-light-bg.svg" alt="Breakglass" width="420">
  </picture>
</h1>

**Time-limited root (or any other login) for AI agents and automation, approved by a human with a security key.**

An agent that runs unprivileged most of the time can ask for elevated SSH access for a few minutes. You get a
notification, open a page, read the reason and the duration, and approve with a FIDO2 security key (PIN/biometric
verified). Only then does a short-lived SSH certificate reach the agent. You, or the agent itself, can end the grant
early: the certificate is revoked, running sessions are killed, and the page tells you when that is enforced on the host.

```
 agent host                    approver (web page + CA)               target host
 ----------                    ------------------------               -----------
 breakglass request  ──queue──> relay ──HTTP──> approver  <── you approve with a security key
                              (root on target)        │
                                   │  <─ signed certificate (minutes, one source address, forced command)
 agent ssh ──────────────────────────────────────────────────────────> sshd (TrustedUserCAKeys + RevokedKeys)
                                   └─ end / revoke: revocation list + kill sessions + remove certificate
```

## What you get

- **A human-in-the-loop gate**: nothing creates access except a WebAuthn assertion made on the page. The agent can only
  ask, withdraw a request, end its own grant, and read status.
- **Early revocation that is checked, not assumed**: the relay rewrites the OpenSSH revocation list, closes the running
  sessions and only then reports "enforced". It also verifies with `sshd -T` that sshd really uses the list.
- **Every command logged** (forced command `bg-shell`), certificates bound to one source address and a few minutes.
- **Small and inspectable**: a handful of Python files, no database, a `breakglass wait` that tells the agent exactly how a request ended.
- **A history you can search**: every finished request is kept in an append-only file; the page shows the latest five and a
  paginated, filterable history with a download button.
- **Works on a phone**: below about 900 px the sidebar becomes a menu; a waiting request is always the first thing on the home screen.
- **Configurable names and notifier** (`none`, `webhook`, `ntfy`, `gotify`); delivery to the agent by shared directory,
  SSH copy, or Proxmox container.

## Status

Version 0.1.3. Written for one homelab; 0.1.0 has run there since 2026-12-27 (page, approver, relay with the Proxmox
`pct` delivery, early revocation, history, phone layout), including a live test that a saved copy of an ended grant's
certificate is refused by sshd; 0.1.2 (two relay fixes: a request that is still being written is no longer deleted, and a revoked session's shell is
signalled before its commands) is installed on the relay host there (2026-12-27; a live check that a running script is cut off on revoke is still
to be done, the tests cover it); 0.1.3 (the new logo) is tested but not deployed there yet. The `file` and `ssh` delivery adapters, the generic relay daemon (`breakglass-relay`) and the
example files are covered by automated tests but have **not run in production**. The unit tests pass in CI on Python
3.11, 3.12 and 3.13; the browser checks (`tests/ui/`) are run by hand and have only been run on 3.13. Read [docs/security.md](docs/security.md) before exposing it to
anything you care about.

## Documents

| | |
|---|---|
| [docs/overview.md](docs/overview.md) | the pieces, one full session, the lifecycle |
| [docs/install.md](docs/install.md) | step-by-step install: approver, target host, agent |
| [docs/configuration.md](docs/configuration.md) | every setting (generated from the code) |
| [docs/adapters.md](docs/adapters.md) | how the certificate reaches the agent: `file`, `ssh`, `pct` |
| [docs/agent-command.md](docs/agent-command.md) | `breakglass request / wait / status / end / cancel`, exit codes |
| [docs/security.md](docs/security.md) | what is trusted, what is not, what you must protect |
| [docs/design-notes.md](docs/design-notes.md) | why early revocation works the way it does; why the history is a text file |
| [CONTRIBUTING.md](CONTRIBUTING.md) | running the tests, the rules the tests enforce |
| [examples/](examples) | configuration, systemd units, sshd and proxy snippets |

## Requirements

Python 3.11+ (all components), OpenSSH on the approver host and on the target host, the `webauthn` package on the
approver, a TLS reverse proxy in front of the page (WebAuthn needs HTTPS, except on `localhost`), and a FIDO2 key or
platform authenticator that supports user verification.

## Licence

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE), unmodified apart from the copyright line. It gives MIT-style permissions to
everyone except the parties named in its Section 2 (Anthropic and its systems). It is **source-available, not
OSI open source**; read it before you adopt or redistribute. This is not legal advice.
