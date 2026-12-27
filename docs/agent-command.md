# The agent command: `breakglass`

```
breakglass request <minutes> <reason...> [--wait [--timeout SEC]]   ask the human for access
breakglass wait [REQUEST_ID] [--timeout SEC]                        block until the certificate is installed, or the request ends
breakglass status [--json]                                          where things stand
breakglass end                                                      end your active grant now (revokes it, closes sessions)
breakglass cancel                                                   withdraw your open request (also a delivery that hangs)
```

`request --wait` is the usual form. It prints what happens (waiting for approval, approved, access granted with the time
left) and its **exit code** says how it ended, so an agent can branch without parsing text:

| Exit | Meaning |
|---|---|
| 0 | access granted (or already active) |
| 1 | error: the relay did not answer, refused the request, the approver is unreachable |
| 2 | usage error |
| 3 | the human denied the request |
| 4 | nobody answered in time; the request expired |
| 5 | the request was cancelled (by you or the human) |
| 6 | the certificate could not be delivered in time; the grant was revoked |
| 7 | the grant ended before it was seen active (revoked, ended, superseded, ran out) |
| 8 | `--timeout` reached while the request is still open. **Waiting never cancels by itself**: run `breakglass cancel` if you want to withdraw it |
| 9 | nothing to wait for (no open request, no active grant) |

`wait` without an id uses the request this user made last (remembered in `~/.local/state/breakglass/`), then the
open request. The default `--timeout` is 1000 s (a little more than the default request lifetime of 900 s).

## Settings

`~/.config/breakglass/agent.toml` (or `$BREAKGLASS_AGENT_CONFIG`; every key also as `BREAKGLASS_AGENT_<KEY>`):

| Key | Default | |
|---|---|---|
| `queue_dir` | `~/breakglass/queue` | where request files go (the relay's `[spool] queue_dir`) |
| `results_dir` | `~/breakglass/results` | where answers appear (the relay's `[spool] results_dir`) |
| `suffix` | empty | appended to the action names; for a relay that calls them `request-root` etc. set `"-root"` |
| `state_dir` | `~/.local/state/breakglass` | remembers the last request id |
| `answer_timeout` | 40 | seconds to wait for the relay's answer to one call |
| `poll_seconds` | 5 | status polling interval of `wait` |

Status polling is read-only and has its own, higher rate limit on the relay (`[spool] readonly_per_hour`), so waiting
never uses up the budget of `request` / `end` / `cancel`.

## Without the command

The protocol is two directories: write `{"id": "<unique>", "action": "request", "minutes": 20, "reason": "..."}` to
`<queue_dir>/<id>.json`, and read `<results_dir>/<id>.json`:
`{"id", "action", "status": "ok|rejected|error", "detail", "finished"}`. Actions: `request`, `cancel`, `end`, `status`.

**Write the file in two steps**: create `<queue_dir>/.tmp-<id>` in the same directory, then rename it to `<id>.json` (a rename is
atomic, so the relay never reads half a request). The relay leaves a `.tmp-` name alone for 60 seconds, so a slow writer is safe;
a `.tmp-` file older than that, or in the future, is removed. Any other name that is not a valid `<id>.json` is removed at once
and logged. Before 0.1.1 every such name, `.tmp-` included, was removed at once, and a request could be lost if the relay's poll
fell between the two steps.
