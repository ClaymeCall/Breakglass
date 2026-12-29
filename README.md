<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo/lockup-dark-bg.svg">
    <img src="assets/logo/lockup-light-bg.svg" alt="Breakglass" width="420">
  </picture>
</h1>

<p align="center">
  <b>Time-limited root (or any other login) for AI agents and automation, approved by a human with a security key.</b><br>
  The agent asks. You approve on your phone. The access expires, or you end it, and it is gone for real.
</p>

<p align="center">
  <a href="https://github.com/ClaymeCall/Breakglass/actions/workflows/tests.yml"><img alt="tests" src="https://github.com/ClaymeCall/Breakglass/actions/workflows/tests.yml/badge.svg"></a>
  <a href="https://github.com/ClaymeCall/Breakglass/releases"><img alt="latest version" src="https://img.shields.io/github/v/tag/ClaymeCall/Breakglass?sort=semver&label=version&color=ff6a2b"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776ab">
  <a href="LICENSE"><img alt="licence MITNC-1.0" src="https://img.shields.io/badge/licence-MITNC--1.0-8a8d96"></a>
</p>

<p align="center">
  <a href="#how-it-works">How it works</a> ·
  <a href="#in-the-terminal">In the terminal</a> ·
  <a href="#what-you-get">What you get</a> ·
  <a href="docs/install.md">Install</a> ·
  <a href="docs/security.md">Security</a> ·
  <a href="#documentation">Documentation</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/mockups/hero-dark.png">
    <img src="assets/mockups/hero-light.png" alt="A laptop showing the Breakglass page with an active grant (a countdown, the reason, the certificate, a Revoke button and the recent activity) next to a phone showing the same grant" width="880">
  </picture>
</p>

## Why

An agent that can log in as root all the time is one bad prompt away from a bad day. An agent with no access at all cannot
fix anything. Breakglass sits between the two: the agent runs unprivileged and, when it really needs more, it **asks**.
A person reads the reason and the duration and approves with a hardware security key. Only then does a short-lived SSH
certificate reach the agent. When the time is up, or when either side ends it early, the certificate is revoked and the
running sessions are killed.

## How it works

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant R as Relay (on the target host)
    participant P as Approver page
    actor H as You
    participant T as Target host (sshd)
    A->>R: breakglass request 30 "restart the proxy"
    R->>P: the request, with the agent's public key
    P-->>H: notification (Gotify, ntfy or webhook)
    H->>P: read the reason, approve with a security key
    P->>P: sign a certificate: 30 min, one source address
    R->>P: picks up the approved certificate
    R->>A: installs it
    A->>T: ssh, through a forced command that logs everything
    H->>P: Revoke (or the agent runs: breakglass end)
    R->>P: sees the revocation (polls every few seconds)
    R->>T: revocation list updated, running sessions killed
    R-->>P: "enforced", only after sshd is checked
```

Nothing creates access except a WebAuthn assertion made on the page. The agent can only ask, withdraw a request, end its
own grant and read status.

## In the terminal

The agent side is one command. `--wait` blocks until the certificate is installed, and the exit code says how it ended,
so a script can branch on it without parsing text.

```console
$ breakglass request 30 "Restart the reverse proxy after the certificate renewal" --wait
request r3f9a1c2e is waiting for approval at https://approve.example.org
waiting for approval (14m57s left)
approved, waiting for the certificate to be installed
access granted: 29m49s remaining (request r3f9a1c2e)

$ ssh build-01-root 'systemctl restart caddy'

$ breakglass end
grant ended and enforced on build-01 (certificate revoked, 2 process(es) terminated); ask again if you need more access
```

Exit codes: `0` granted, `3` denied, `4` nobody answered, `5` cancelled, `8` `--timeout` reached. The full list is in
[docs/agent-command.md](docs/agent-command.md).

## On your phone

<table>
  <tr>
    <td align="center" width="33%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/pending-dark.png">
        <img src="assets/screenshots/pending-light.png" alt="A pending request: the reason, the duration, the key and the address, with Approve and Deny" width="250">
      </picture>
    </td>
    <td align="center" width="33%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/active-dark.png">
        <img src="assets/screenshots/active-light.png" alt="An active grant: a countdown ring, the end time, the certificate and Revoke access now" width="250">
      </picture>
    </td>
    <td align="center" width="33%">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/history-dark.png">
        <img src="assets/screenshots/history-light.png" alt="The history: filters for reason, result and dates, and the finished requests" width="250">
      </picture>
    </td>
  </tr>
  <tr>
    <td align="center"><b>Approve</b><br>read the reason, then touch your key</td>
    <td align="center"><b>Watch</b><br>revoke with one tap, at any moment</td>
    <td align="center"><b>Look back</b><br>search, filter and download every request</td>
  </tr>
</table>

## What you get

|  |  |
|---|---|
| **A human in the loop** | The page is the only way to create access, and it needs a FIDO2 key with a PIN or biometric. A compromised agent can ask; it cannot approve. |
| **Revocation that is checked** | The relay rewrites the OpenSSH revocation list, closes the running sessions, and reports "enforced" only after confirming with `sshd -T` that sshd really uses the list. |
| **Short and narrow** | Each certificate lasts a few minutes, is bound to one source address, and forces every command through a logger (`bg-shell`). |
| **A history you can search** | Every finished request is kept in an append-only file. The page shows the latest five and a paginated, filterable history with a download button. |
| **Made for a phone** | Below about 900 px the sidebar becomes a menu, and a waiting request is always the first thing on the home screen. |
| **Small and inspectable** | A handful of Python files, no database. `breakglass wait` tells the agent exactly how a request ended. |
| **Configurable** | Names, notifier (`none`, `webhook`, `ntfy`, `gotify`) and the delivery to the agent: shared directory, SSH copy or Proxmox container. |

## Get started

Three roles, which can share machines: the **approver** (the page and the certificate authority), the **relay** on the host
you want to reach, and the **agent** user with the `breakglass` command.

```bash
# approver host
apt install -y python3 python3-venv openssh-client
python3 -m venv /opt/breakglass/venv && /opt/breakglass/venv/bin/pip install -r requirements.txt
# then: create the CA key, copy examples/approver.toml, start the service, enrol your key
```

The complete, copy-pasteable steps for all three roles are in **[docs/install.md](docs/install.md)**, and every setting is
in [docs/configuration.md](docs/configuration.md). You need Python 3.11+ everywhere, OpenSSH on the approver and the
target, a TLS reverse proxy in front of the page (WebAuthn needs HTTPS, except on `localhost`), and a FIDO2 key or
platform authenticator that supports user verification.

## Status

> [!NOTE]
> **Young, and honest about it.** Breakglass was written for one homelab and has run there since
> 2026-12-27 with the Proxmox (`pct`) delivery: the page, the approver, the relay, early revocation, the history and the
> phone layout. That includes live checks that a saved copy of an ended grant's certificate is refused by sshd and that a
> running root script is cut off when the grant ends.
>
> The `file` and `ssh` delivery adapters, the generic relay daemon (`breakglass-relay`) and the example files are covered
> by automated tests but have **not run in production**. The unit tests pass in CI on Python 3.11, 3.12 and 3.13; the
> browser checks (`tests/ui/`) are run by hand and have only been run on 3.13. Read
> [docs/security.md](docs/security.md) before you expose it to anything you care about.

## Documentation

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

## Security

Report a vulnerability privately: see [SECURITY.md](SECURITY.md).

## Licence

[MIT + NO CLAUDE License (MITNC-1.0)](LICENSE), unmodified apart from the copyright line. It gives MIT-style permissions to
everyone except the parties named in its Section 2 (Anthropic and its systems). It is **source-available, not
OSI open source**; read it before you adopt or redistribute. This is not legal advice.

<sub>The screenshots show demo data and are regenerated from the real page by
<code>tests/ui/make_screenshots.py</code>; the 3D laptop and phone are CC0 models (tevy.dev).</sub>
## AI Usage Disclosure

AI usage on this project was heavy — fully vibe coded.
