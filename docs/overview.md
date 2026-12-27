# Overview

## The pieces

| Piece | Runs on | Does |
|---|---|---|
| **Approver** (`approver.py`, `approver-ui/`) | a host you trust, reachable by you | serves the page, checks your security key, signs SSH certificates with the CA key, keeps the state (requests, grant, revocation list, history) |
| **Relay** (`breakglass-relay`, `bgrelay.py`) | the **target host**, as root | forwards the agent's requests to the approver, verifies and delivers the certificate, enforces revocations (list, sessions), watches sshd |
| **Delivery adapter** (`bgdelivery.py`) | inside the relay | puts the certificate where the agent's ssh client reads it: `file`, `ssh` or `pct` |
| **Spool** (`bgspool.py`) | inside the relay | reads the agent's request files from a directory, safely, and writes result files back |
| **Agent command** (`breakglass`) | the agent's host/user | writes a request file, waits for the result; `wait` polls status |
| **bg-shell** | target host, forced command of every certificate | logs each command / session, registers the session so a revoke can kill it |

The approver and the target host can be the same machine; the agent host can be too. Keeping them apart is what makes
the gate meaningful: the agent never touches the CA key or the approver.

## One session, seen from each side

1. **Agent**: `breakglass request 20 "restart the backup job" --wait` writes a request file and starts waiting.
2. **Relay**: validates the file (name, size, keys), reads the agent's public key through the adapter, and POSTs the
   request to the approver's internal API.
3. **You**: get a notification, open the page, see agent, reason, minutes and the key fingerprint, press *Approve* and
   touch your key. The page verifies the assertion (user verification required).
4. **Approver**: signs a certificate for the agent's key: principal, `source-address`, `force-command`, `permit-pty`,
   lifetime = the minutes you approved. State becomes *delivering*.
5. **Relay**: fetches the certificate, re-verifies every property itself (CA, key, principal, forced command, source,
   lifetime), delivers it, tells the approver. State becomes *active*; `wait` returns 0.
6. **Agent**: `ssh target` uses the certificate. sshd accepts it through `TrustedUserCAKeys` and runs `bg-shell`.
7. **End**: the agent runs `breakglass end` or you press *Revoke*. The approver queues a revocation; the relay writes the
   revocation list (atomically), checks with `sshd -T` that sshd uses it, kills the registered sessions, removes the
   certificate and reports "enforced". Only then does the page show the grant as ended.

## Lifecycle of a request

`pending` (waiting for you, 15 min by default) -> `approved`/*delivering* (the relay has 2 min to install it) ->
`active` -> `ended` / `revoked` / `completed` (ran out). Side exits: `denied`, `expired` (nobody answered),
`cancelled` (the agent or you), `failed` (not delivered in time; the certificate is revoked), `superseded`.
One request and one grant at a time. At most N requests per hour (default 6).

## Who can end what

| | open request | delivering | active grant |
|---|---|---|---|
| **You** (page) | deny | cancel (revokes) | revoke (kills sessions) |
| **Agent** | cancel | cancel (revokes) | end (kills sessions) |

The agent can only reduce access; anything that creates or extends access needs your key.

## History

The page shows the latest five requests. "Show more" opens the history: every finished request, newest first, ten per page,
with filters for the reason (text), a date range and the result (granted, not granted, or one status), and a
**Download history** button. The history is a permanent, append-only file of JSON lines (`history.jsonl` next to the
state): one line per finished request (id, status, who ended it, minutes, reason, certificate id, times), never a
certificate or key. It is never shortened by the program; rotate it by hand if you want to. A line that is damaged is
skipped and counted, never fatal. The same data is available to scripts as `GET /api/history?status=&q=&from=&to=&page=&per=`
(`from` and `to` are Unix seconds) and `GET /api/history/download`.

## On a phone

Below 56 rem (about 900 px) the page has a burger menu instead of the sidebar. The menu lists Home (the live request or grant
and the latest five requests), History, Access policy and Security keys. Each item is a screen of its own with its own
address (`#history`, `#policy`, `#keys`), so Back works. Until a first security key is registered, Home opens with a card
that explains how to register one. A request that is waiting for approval is always the first thing on Home, and the menu
button shows a dot when you are on another screen.
