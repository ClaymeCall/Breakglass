# Security notes

Breakglass is a small gate in front of a powerful capability. Read this before relying on it.

## What it protects against

- An agent (or a compromised agent host) obtaining access **without a human's key**: certificates are only signed after a
  WebAuthn assertion with user verification, for one request at a time, for at most `max_minutes`.
- Standing access: certificates expire in minutes, are bound to one source address and a forced command, and can be
  revoked early with **enforcement that is checked** (revocation list in use per `sshd -T`, sessions killed, certificate
  removed).
- A hostile agent abusing the queue: request files are untrusted (regular files only, size-capped, strict JSON, fixed
  actions, never passed to a shell or used as a path), results are written once, rates are limited.

## What it does NOT protect against

- **Anyone who can reach the approver's internal port.** The internal API (`[internal]`, default `127.0.0.1:8444`) has no
  authentication: whoever can call it can open and cancel requests, read the approved certificate (useless without the
  agent's private key) and report revocations as "enforced". Bind it to loopback or a private link and firewall it to the
  relay's address. Never expose it to the agent.
- **Theft of the CA private key** (`/var/lib/breakglass/ca/ca_key`): its holder can sign certificates for the principal on
  every host that trusts the CA. Mode 600, own user, no backups into shared places.
- **A compromised relay or target host**: the relay runs as root on the target.
- **A compromised approver host**: it holds the CA key and the state.
- **Your own approval**: the page shows the reason the agent wrote. Read it; the agent controls that text.
- **sshd misconfiguration.** A `RevokedKeys` directive that sshd does not use means a copy of the certificate keeps
  working until it expires. The relay refuses to report such a revocation as enforced and logs
  `ERROR KRL WATCH`, but only sshd's configuration can fix it.

## Things you must set up correctly

- `[web] rp_id` / `origin`: the page is only as safe as its TLS; the WebAuthn relying-party id binds your keys to it.
- The principal, source address and forced command in the approver and in the relay must be identical
  (the relay refuses certificates that differ).
- The `ssh` delivery adapter gives the relay a login on the agent host; the `file` adapter writes as root into a directory
  that must not be writable by the agent (it refuses otherwise). See [adapters](adapters.md).
- `bg-shell` must find its settings file; without it the session registry moves to a different directory than the
  relay's `[sessions] dir`, and revoked sessions would not be found. Test with a running `sleep` (see install, step 4).

## Reporting a vulnerability

Please report security problems privately by email to **contact@clemcall.dev**, not in a public issue. Include what you
found, how to reproduce it, and which version (`VERSION`) you tested.
