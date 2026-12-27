# Configuration reference

Generated from `bgconfig.py` by `python3 bgconfig.py --reference` - do not edit by hand.

Each component reads one TOML file. Every setting can also be given as an environment variable (shown in the first
column); the environment wins over the file. Settings marked **required** have no default: the program refuses to start
and lists every problem at once. Unknown sections and keys are errors.

## Approver (`/etc/breakglass/approver.toml`, or `$BREAKGLASS_CONFIG`)

| Setting | Default | Description |
|---|---|---|
| `[instance] product` (`BREAKGLASS_INSTANCE_PRODUCT`) | `Breakglass` | Name shown in the page title and header. |
| `[instance] agent` (`BREAKGLASS_INSTANCE_AGENT`) | `Agent` | Who asks for access (the AI agent or automation), as shown in the page. |
| `[instance] target` (`BREAKGLASS_INSTANCE_TARGET`) | `the server` | What access is granted on (host name or label), as shown in the page. |
| `[instance] access` (`BREAKGLASS_INSTANCE_ACCESS`) | `root` | What kind of access is granted, as shown in the page ("root on <target>"). |
| `[web] rp_id` (`BREAKGLASS_WEB_RP_ID`) | **required** | WebAuthn relying-party id: the host name of the page. Changing it invalidates every enrolled key. |
| `[web] origin` (`BREAKGLASS_WEB_ORIGIN`) | **required** | Public origin of the page, e.g. https://approve.example.org (must be the rp_id host or a subdomain of it). |
| `[web] bind` (`BREAKGLASS_WEB_BIND`) | `127.0.0.1` | Address the public listener binds to. |
| `[web] port` (`BREAKGLASS_WEB_PORT`) | `8443` | Port of the public listener (put a TLS reverse proxy in front). |
| `[web] ui_dir` (`BREAKGLASS_WEB_UI_DIR`) | (empty) | Directory with index.html, app.css, app.js, favicon.svg, favicon.ico, apple-touch-icon.png (default: approver-ui/ next to the program). |
| `[web] user_id` (`BREAKGLASS_WEB_USER_ID`) | `breakglass-approver` | WebAuthn user handle. Keep it stable once keys are enrolled. |
| `[web] user_name` (`BREAKGLASS_WEB_USER_NAME`) | `approver` | WebAuthn user name shown by the browser when enrolling a key. |
| `[internal] bind` (`BREAKGLASS_INTERNAL_BIND`) | `127.0.0.1` | Address the internal (relay) listener binds to. Never expose it to the agent. |
| `[internal] port` (`BREAKGLASS_INTERNAL_PORT`) | `8444` | Port of the internal listener used by the relay on the target host. |
| `[ca] principal` (`BREAKGLASS_CA_PRINCIPAL`) | `breakglass-agent` | Principal written into every certificate (must be allowed by the target sshd). |
| `[ca] key_id_prefix` (`BREAKGLASS_CA_KEY_ID_PREFIX`) | `bg` | Prefix of the certificate key id: <prefix>-<time>-<reason>. |
| `[ca] source_address` (`BREAKGLASS_CA_SOURCE_ADDRESS`) | **required** | Address(es) the certificate is valid from (OpenSSH source-address): where the agent connects from. |
| `[ca] force_command` (`BREAKGLASS_CA_FORCE_COMMAND`) | `/usr/local/sbin/bg-shell` | Forced command of every certificate (the logging shell on the target). |
| `[ca] max_minutes` (`BREAKGLASS_CA_MAX_MINUTES`) | `120` | Longest grant that can be requested. |
| `[ca] key` (`BREAKGLASS_CA_KEY`) | (empty) | CA private key (default: <state_dir>/ca/ca_key). |
| `[limits] request_ttl` (`BREAKGLASS_LIMITS_REQUEST_TTL`) | `900` | Seconds an unanswered request stays open. |
| `[limits] deliver_ttl` (`BREAKGLASS_LIMITS_DELIVER_TTL`) | `120` | Seconds an approved grant may stay undelivered before it fails and is revoked. |
| `[limits] revoke_keep` (`BREAKGLASS_LIMITS_REVOKE_KEEP`) | `600` | Seconds a revocation is kept after the certificate would have expired. |
| `[limits] relay_online` (`BREAKGLASS_LIMITS_RELAY_ONLINE`) | `20` | Seconds without a relay poll before the page shows it as offline. |
| `[limits] requests_per_hour` (`BREAKGLASS_LIMITS_REQUESTS_PER_HOUR`) | `6` | Requests accepted per rolling hour. |
| `[limits] history_keep` (`BREAKGLASS_LIMITS_HISTORY_KEEP`) | `30` | Requests kept in the live history. |
| `[limits] reason_max` (`BREAKGLASS_LIMITS_REASON_MAX`) | `200` | Longest reason text. |
| `[paths] state_dir` (`BREAKGLASS_PATHS_STATE_DIR`) | `/var/lib/breakglass` | State directory (credentials, requests, revocations, CA key by default). |
| `[paths] history_file` (`BREAKGLASS_PATHS_HISTORY_FILE`) | (empty) | Permanent history, one JSON line per finished request, append-only (default: <state_dir>/data/history.jsonl). |
| `[notify] type` (`BREAKGLASS_NOTIFY_TYPE`) | `none` | Where to announce new requests. |
| `[notify] url` (`BREAKGLASS_NOTIFY_URL`) | (empty) | Base URL (gotify), topic URL (ntfy) or endpoint (webhook). |
| `[notify] token_file` (`BREAKGLASS_NOTIFY_TOKEN_FILE`) | (empty) | File containing the token (gotify app token, ntfy/webhook bearer token). Mode 600. |
| `[notify] priority` (`BREAKGLASS_NOTIFY_PRIORITY`) | `8` | Importance 1 (low) to 10 (urgent); mapped to each service. |

## Relay (`/etc/breakglass/relay.toml`, or `$BREAKGLASS_RELAY_CONFIG`)

| Setting | Default | Description |
|---|---|---|
| `[approver] url` (`BREAKGLASS_RELAY_APPROVER_URL`) | **required** | Internal API of the approver, e.g. http://192.0.2.5:8444 (only the relay may reach it). |
| `[approver] public_url` (`BREAKGLASS_RELAY_APPROVER_PUBLIC_URL`) | (empty) | Public address of the approval page, quoted back to the agent after a request. |
| `[approver] timeout` (`BREAKGLASS_RELAY_APPROVER_TIMEOUT`) | `10` | Seconds before a call to the approver gives up. |
| `[ca] public_key` (`BREAKGLASS_RELAY_CA_PUBLIC_KEY`) | **required** | Public key of the approver CA: used to verify certificates and to scope the revocation list. |
| `[ca] principal` (`BREAKGLASS_RELAY_CA_PRINCIPAL`) | `breakglass-agent` | Principal every certificate must carry (must equal the approver setting). |
| `[ca] source_address` (`BREAKGLASS_RELAY_CA_SOURCE_ADDRESS`) | **required** | source-address every certificate must carry (must equal the approver setting). |
| `[ca] force_command` (`BREAKGLASS_RELAY_CA_FORCE_COMMAND`) | `/usr/local/sbin/bg-shell` | Forced command every certificate must carry (must equal the approver setting). |
| `[ca] max_minutes` (`BREAKGLASS_RELAY_CA_MAX_MINUTES`) | `120` | Longest grant the relay will request (must not exceed the approver setting). |
| `[sshd] revoked_krl` (`BREAKGLASS_RELAY_SSHD_REVOKED_KRL`) | `/etc/ssh/breakglass_revoked.krl` | Revocation list file the relay writes; sshd must have `RevokedKeys` pointing at it. |
| `[sshd] sshd_bin` (`BREAKGLASS_RELAY_SSHD_SSHD_BIN`) | `sshd` | sshd binary used to check the effective configuration (`sshd -T`). |
| `[sessions] dir` (`BREAKGLASS_RELAY_SESSIONS_DIR`) | `/run/breakglass/sessions` | Directory where bg-shell registers live sessions (must equal bg-shell RUNDIR + /sessions). |
| `[spool] queue_dir` (`BREAKGLASS_RELAY_SPOOL_QUEUE_DIR`) | `/var/lib/breakglass/spool/queue` | Where the agent drops request files. |
| `[spool] results_dir` (`BREAKGLASS_RELAY_SPOOL_RESULTS_DIR`) | `/var/lib/breakglass/spool/results` | Where the relay writes result files. |
| `[spool] processed_dir` (`BREAKGLASS_RELAY_SPOOL_PROCESSED_DIR`) | `/var/lib/breakglass/spool/processed` | Audit copy of every consumed request. |
| `[spool] poll_ms` (`BREAKGLASS_RELAY_SPOOL_POLL_MS`) | `2000` | Spool polling interval in milliseconds. |
| `[spool] max_bytes` (`BREAKGLASS_RELAY_SPOOL_MAX_BYTES`) | `4096` | Largest accepted request file. |
| `[spool] requests_per_hour` (`BREAKGLASS_RELAY_SPOOL_REQUESTS_PER_HOUR`) | `30` | Requests handled per rolling hour. |
| `[spool] readonly_per_hour` (`BREAKGLASS_RELAY_SPOOL_READONLY_PER_HOUR`) | `1200` | Read-only requests (e.g. status polling by `breakglass wait`) handled per rolling hour; counted apart from requests_per_hour. |
| `[spool] result_ttl_days` (`BREAKGLASS_RELAY_SPOOL_RESULT_TTL_DAYS`) | `7` | Days result files are kept. |
| `[spool] processed_ttl_days` (`BREAKGLASS_RELAY_SPOOL_PROCESSED_TTL_DAYS`) | `30` | Days audit copies are kept. |
| `[relay] syslog_tag` (`BREAKGLASS_RELAY_RELAY_SYSLOG_TAG`) | `breakglass-relay` | Syslog identifier of the relay. |
| `[relay] log` (`BREAKGLASS_RELAY_RELAY_LOG`) | `syslog` | Where the relay logs: syslog (journald picks it up) or stderr (containers, foreground runs). |
| `[relay] target_name` (`BREAKGLASS_RELAY_RELAY_TARGET_NAME`) | `the host` | How the agent-facing result messages call this machine ("enforced on <name>"). |
| `[relay] poll_seconds` (`BREAKGLASS_RELAY_RELAY_POLL_SECONDS`) | `3` | Seconds between delivery / revocation / watchdog rounds. |
| `[delivery] type` (`BREAKGLASS_RELAY_DELIVERY_TYPE`) | **required** | How the certificate reaches the agent: file (shared directory), ssh (copy), pct (Proxmox LXC). |
| `[delivery] pubkey_path` (`BREAKGLASS_RELAY_DELIVERY_PUBKEY_PATH`) | **required** | Agent's public key, as seen by the adapter (the agent side for ssh/pct, a local path for file). |
| `[delivery] cert_path` (`BREAKGLASS_RELAY_DELIVERY_CERT_PATH`) | **required** | Where the certificate is installed (same perspective as pubkey_path). |
| `[delivery] ssh_host` (`BREAKGLASS_RELAY_DELIVERY_SSH_HOST`) | (empty) | ssh adapter: agent host. |
| `[delivery] ssh_user` (`BREAKGLASS_RELAY_DELIVERY_SSH_USER`) | (empty) | ssh adapter: login user on the agent host (needs write access to cert_path only). |
| `[delivery] ssh_port` (`BREAKGLASS_RELAY_DELIVERY_SSH_PORT`) | `22` | ssh adapter: port. |
| `[delivery] ssh_identity` (`BREAKGLASS_RELAY_DELIVERY_SSH_IDENTITY`) | (empty) | ssh adapter: the relay's private key for that login (mode 600). |
| `[delivery] ssh_known_hosts` (`BREAKGLASS_RELAY_DELIVERY_SSH_KNOWN_HOSTS`) | (empty) | ssh adapter: known_hosts file with the agent host's key (host keys are always verified). |
| `[delivery] pct_vmid` (`BREAKGLASS_RELAY_DELIVERY_PCT_VMID`) | `0` | pct adapter: container id. |
| `[delivery] pct_uid` (`BREAKGLASS_RELAY_DELIVERY_PCT_UID`) | `1000` | pct adapter: owner uid of the installed certificate inside the container. |
| `[delivery] pct_gid` (`BREAKGLASS_RELAY_DELIVERY_PCT_GID`) | `1000` | pct adapter: owner gid of the installed certificate inside the container. |
