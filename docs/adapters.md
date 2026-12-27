# Delivery adapters

How the signed certificate gets to the agent, and where the relay reads the agent's public key. Chosen with
`[delivery] type`; all three behave the same for the relay: read the public key, install the certificate atomically,
read it back, remove it.

| `type` | Use when | Needs |
|---|---|---|
| `file` | the relay can see the agent's files (same host, shared directory, bind mount) | paths only |
| `ssh` | the agent is on another host | a login for the relay on the agent host |
| `pct` | the agent runs in a Proxmox LXC container and the relay on the Proxmox host | `pct`, container id |

Every certificate is verified by the relay (signing CA, key = the agent's key, principal, forced command, source
address, user certificate, lifetime) **before** any adapter sees it, and every path comes from validated configuration:
nothing from a request is ever interpolated into a command.

## `file`

```toml
[delivery]
type = "file"
pubkey_path = "/home/agent/.ssh/breakglass.pub"     # read: the agent's public key
cert_path   = "/etc/breakglass/agent/breakglass-cert.pub"   # written as the relay user
```
The relay runs as root and the agent is not trusted, so:
- the public key is read without following links and without blocking, accepting only a regular file (a FIFO or
  symlink planted by the agent is refused, not obeyed);
- **the certificate's directory must belong to the relay's user and be writable by nobody else**, or the relay refuses to
  write (the agent could otherwise redirect a write made as root). Use a root-owned directory and point the agent's
  `CertificateFile` at it.

## `ssh`

```toml
[delivery]
type = "ssh"
pubkey_path = "/home/agent/.ssh/breakglass.pub"
cert_path   = "/home/agent/.ssh/breakglass-cert.pub"
ssh_host = "agent.example.org"
ssh_user = "bgdeliver"
ssh_identity = "/etc/breakglass/relay_ed25519"       # the relay's own key, mode 600
ssh_known_hosts = "/etc/breakglass/agent_known_hosts"   # mandatory: host keys are always verified
```
**Trust decision:** this gives the relay (root on the target) a login on the agent's machine. Create a dedicated
account that can read the public key and write only the certificate path, restrict its key in `authorized_keys`
(`from=` the relay's address, `restrict`), keep the identity at mode 600, and fill `known_hosts` yourself with a
verified host key. The commands the relay runs are fixed (`cat`, `cat > tmp && mv`, `rm -f` on the configured paths,
shell-quoted); a bad certificate never opens a connection.

## `pct`

```toml
[delivery]
type = "pct"
pct_vmid = 106
pubkey_path = "/home/agent/.ssh/breakglass.pub"     # paths INSIDE the container
cert_path   = "/home/agent/.ssh/breakglass-cert.pub"
pct_uid = 1000
pct_gid = 1000
```
Runs `pct exec` / `pct push` on the Proxmox host (relay as root there). This is the adapter used in production by the
author's homelab.
