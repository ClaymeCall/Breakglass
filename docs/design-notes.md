# Design notes

Two decisions that shaped the code, with the reasoning, for people who want to change them.

## Early revocation (ending a grant before its certificate expires)

A certificate is valid until it expires, up to the configured maximum, so "end now" needs more than waiting. What it does:

- **A revocation list in the approver.** Ending a grant, cancelling a delivery or letting a delivery time out adds the
  certificate's key id to the approver's list. The relay polls the list.
- **sshd refuses revoked certificates.** The relay rewrites an OpenSSH revocation list (KRL) atomically and sshd is
  configured with `RevokedKeys <that file>`. sshd re-reads the file on every login, so no reload is needed. The relay also
  checks with `sshd -T` that the directive is really in effect, and reports "enforced" only then; a watchdog logs when it
  disappears later.
- **Running sessions are closed.** `bg-shell` (the forced command) registers every session in a directory; on a "kill"
  revocation the relay terminates the command, its descendants and the sshd session process after re-checking that each
  process is still the registered one (start times guard against pid reuse). The shell that runs the session's command is
  signalled first and every process after its parent: if a child died first, the shell would wake up and could run the next
  command of a script after the revocation, before its own signal arrived.
- **Who may do what.** The human can deny a pending request, cancel a delivery and revoke an active grant: those only ever
  reduce access, so they need no key touch. The agent can withdraw its own request and end its own grant. Anything that
  creates or extends access needs the WebAuthn assertion.
- **A delivery that is not confirmed within `deliver_ttl` fails**, its certificate is revoked and the request slot is freed.
- **One grant at a time.** Approving a new grant revokes the previous one (without killing sessions).

Limits: revocation is enforced on **new** logins at once and on running sessions by best-effort termination; a process that
detaches itself from its session survives. Certificates from any other CA that sshd trusts are not on the list. With
`RevokedKeys` set, sshd refuses *all* public-key logins if the file is missing or unreadable, so the relay creates it at
start and only replaces it atomically; create it before you enable the directive and keep a root session open while you test.

## Grant history as a JSON-lines file, not a database

Every request that reaches a final status (everything except "delivered", which means still running) is appended as one JSON
line to `history.jsonl` next to the state (`O_APPEND` and `fsync`, mode 600, never shortened by the program). The page shows
the latest five requests; "Show more" opens a paginated history (reason text, date range, status filters) and "Download
history" returns the file. A damaged line is skipped and counted, and the last line of a request id wins. Rows that exist
only in the live state when the feature first starts are written to the file once.

Measured with the Python standard library (one page of 20 results, a naive full read of the text file against SQLite with
indexes; both stored about 240 bytes per request):

| Rows | Meaning | JSONL, full read | SQLite |
|---|---|---|---|
| 1,000 | about 3 months at 10 requests a day | 0.3-4 ms | 0.2-0.3 ms |
| 10,000 | about 3 years at 10 a day | 3-21 ms | 0.3 ms |
| 100,000 | about 2 years at the hard ceiling of 6 requests an hour | 40-220 ms | 0.3 ms |
| 1,000,000 | not reachable by this tool | 0.4-2.3 s | 0.3 ms |

A durable single write costs about 3.5 ms for the text file and 10 ms for SQLite; the ceiling is about 12 MB a year. SQLite is
faster only at volumes this tool cannot produce, and it costs upkeep: a safe backup needs its own tooling (a plain copy of a
live database can be torn), inspection needs the `sqlite3` tool instead of `grep` and `tail`, and format changes need
migrations. A text log is an obvious append-only audit record, and a torn last line loses at most that line.

Revisit above roughly 100,000 rows or when the history view becomes slow: add an in-memory index first; a SQLite file built
from the JSONL file (rebuildable, the text file stays the source of truth) is the next step.
