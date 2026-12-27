# Install

Three roles; they can share machines. Commands assume Debian/Ubuntu and root; adapt the paths freely (every path is a
setting). Replace the names in `<angle brackets>`.

You will end with: the approver page at `https://<approve-host>`, `breakglass-relay` on the target host, and the
`breakglass` command for the agent user.

## 0. Plan three values

| Value | Example | Where it must match |
|---|---|---|
| **principal** | `breakglass-agent` | approver `[ca] principal`, relay `[ca] principal`, the target's `auth_principals` file |
| **source address** | the agent host's address | approver `[ca] source_address`, relay `[ca] source_address` |
| **page address** | `approve.example.org` | approver `[web] rp_id` / `origin`. **Changing it later invalidates every enrolled key.** |

## 1. Approver host

```bash
apt install -y python3 python3-venv openssh-client
useradd --system --home /var/lib/breakglass --shell /usr/sbin/nologin breakglass
install -d -o breakglass -g breakglass -m 700 /var/lib/breakglass /var/lib/breakglass/ca /var/lib/breakglass/data
python3 -m venv /opt/breakglass/venv && /opt/breakglass/venv/bin/pip install -r requirements.txt
install -d /opt/breakglass /etc/breakglass
install -m 644 approver.py bgconfig.py bghistory.py /opt/breakglass/ && cp -r approver-ui /opt/breakglass/
# the CA key: it can mint access to every target that trusts it. Never copy it off this host.
sudo -u breakglass ssh-keygen -t ed25519 -N '' -C breakglass-ca -f /var/lib/breakglass/ca/ca_key
install -m 644 examples/approver.toml /etc/breakglass/approver.toml     # then edit it
```

Edit `/etc/breakglass/approver.toml`: at least `[web] rp_id`, `[web] origin`, `[ca] source_address`, and the names the
page should show. The page listens on `127.0.0.1:8443` and the **internal API on `127.0.0.1:8444`**; put a TLS reverse
proxy in front of the page (`examples/Caddyfile`). **Only the relay may reach the internal port** (see
[security](security.md)): if the relay is on another host, bind the internal API to an address on a private link and
firewall it to that one host.

```bash
install -m 644 examples/approver.service /etc/systemd/system/ && systemctl daemon-reload && systemctl enable --now approver
sudo -u breakglass /opt/breakglass/venv/bin/python /opt/breakglass/approver.py enroll    # prints a one-time code (10 min)
```
Open the page, press *Register a key*, enter the code, touch your key. Enrol a second key as a spare.
Notifications: set `[notify]` (see configuration) and run `approver.py notify-test`.

## 2. Target host (where the agent will log in)

```bash
apt install -y python3 openssh-server
install -d /usr/local/lib/breakglass /etc/breakglass /etc/ssh/auth_principals
install -m 644 bgconfig.py bgrelay.py bgdelivery.py bgspool.py /usr/local/lib/breakglass/
install -m 755 breakglass-relay bg-shell /usr/local/sbin/
install -m 644 examples/bg-shell.conf /etc/breakglass/bg-shell.conf
# the approver's CA PUBLIC key (copy /var/lib/breakglass/ca/ca_key.pub from the approver host)
install -m 644 ca_key.pub /etc/ssh/breakglass_ca.pub
echo '<principal>' > /etc/ssh/auth_principals/root          # the account the agent will log in as
install -m 644 examples/sshd-breakglass.conf /etc/ssh/sshd_config.d/breakglass.conf
```

The relay creates its revocation list when it starts, and **sshd must not be told about the list before the file
exists** (an unreadable `RevokedKeys` file locks everybody out). So: write the relay settings, start the relay, then
enable the list.

```bash
install -m 644 examples/relay.toml /etc/breakglass/relay.toml          # edit: approver url, CA key, source address, delivery
install -d -m 755 /var/lib/breakglass/spool/results
install -d -m 700 /var/lib/breakglass/spool/processed
install -d -o <agent-user> -m 700 /var/lib/breakglass/spool/queue
BREAKGLASS_LIB=/usr/local/lib/breakglass /usr/local/sbin/breakglass-relay --check   # must print: relay configuration OK
install -m 644 examples/relay.service /etc/systemd/system/ && systemctl daemon-reload && systemctl enable --now breakglass-relay
ls -l /etc/ssh/breakglass_revoked.krl                               # the file exists now
echo 'RevokedKeys /etc/ssh/breakglass_revoked.krl' > /etc/ssh/sshd_config.d/breakglass-revoked.conf
sshd -t && systemctl reload ssh                                      # keep a root session open; test a second login
sshd -T | grep -i revokedkeys                                        # must show the file (the relay checks this every minute too)
journalctl -u breakglass-relay -n 10                                 # "started", "KRL WATCH: sshd uses ..."
```

`PermitRootLogin prohibit-password` (the default) accepts certificates for `root`. Prefer a dedicated account with
passwordless sudo if you can; then write that account's name in `auth_principals/<account>`.

## 3. Agent host

The agent needs: its own break-glass key pair, the queue directory (write) and the results directory (read), and the
command.

```bash
# as the agent user
ssh-keygen -t ed25519 -N '' -f ~/.ssh/breakglass
install -m 755 breakglass ~/.local/bin/breakglass
mkdir -p ~/.config/breakglass && cp examples/agent.toml ~/.config/breakglass/agent.toml   # queue_dir / results_dir
cat >> ~/.ssh/config <<'EOF'
Host <target>-root
  HostName <target host>
  User root
  IdentityFile ~/.ssh/breakglass
  CertificateFile ~/.ssh/breakglass-cert.pub
  IdentitiesOnly yes
EOF
breakglass status            # prints "nothing open" when the relay answers
```
How the certificate reaches the agent (and where the relay reads the public key) is the `[delivery]` section:
[adapters](adapters.md). If the agent and the relay are on the same machine, use `file` with the certificate in a
directory the agent cannot write, and point `CertificateFile` at it.

## 4. First grant

```bash
breakglass request 5 "first test" --wait        # approve on the page; the command prints "access granted"
ssh <target>-root 'id; echo $SSH_ORIGINAL_COMMAND'
breakglass end                                    # the session you start next must be refused
```
Check: `journalctl -u breakglass-relay` shows `CERT INSTALLED`, then `KRL written`, `SESSIONS terminated`,
`REVOCATION enforced`; copy the certificate aside before `breakglass end` and try it afterwards: sshd must refuse it.

## What has and has not been verified

The configuration examples are loaded by the programs' own validators in the test suite. The relay, the spool and the
delivery adapters are tested against a real unprivileged `sshd` (certificate login, forced command, revocation list,
session kill, a kept certificate refused). A browser-driven end-to-end rehearsal (virtual security key, approval on the
page, `breakglass` commands) exists only for the author's own configuration and is not part of this tree yet. The
example units pass `systemd-analyze verify` apart from the binaries not existing on the checking machine. The unit files have **not** been started on a clean machine: if one fails with
status `226/NAMESPACE`, a `ReadWritePaths` entry is missing for your layout (`journalctl -u <unit>` names it).

## Upgrade and backup

State is one JSON file (`/var/lib/breakglass/data/state.json`), the permanent history (`/var/lib/breakglass/data/history.jsonl`,
append-only: a plain copy is safe, and it can be rotated by hand) and the CA key; back up all three (mode 600). Config files
hold no secrets except the optional notifier token file (mode 600). Upgrade = replace the Python files and restart; keep
the previous copies for a rollback.
