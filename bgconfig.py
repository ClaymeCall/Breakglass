"""Breakglass configuration: one TOML file per component, environment overrides, strict validation.

Two components, two schemas (SCHEMAS): the approver (web page + CA) and the relay (runs on the target host).
Lookup order for every setting (highest first):
  1. environment variable   approver: BREAKGLASS_<SECTION>_<KEY>      relay: BREAKGLASS_RELAY_<SECTION>_<KEY>
  2. legacy environment variable of the first release (approver only, see LEGACY_ENV)
  3. the TOML file          approver: $BREAKGLASS_CONFIG, else /etc/breakglass/approver.toml
                            relay:    $BREAKGLASS_RELAY_CONFIG, else /etc/breakglass/relay.toml
  4. the default in the schema (settings without a default are REQUIRED: the program refuses to start without them)

Unknown sections or keys are errors (a typo must not silently fall back to a default), and every problem is reported
at once. Values that flow into command lines, certificates or the page are validated strictly.

Needs Python 3.11+ (tomllib).
"""
import ipaddress
import os
import re
import tomllib
from types import SimpleNamespace

DEFAULT_PATH = '/etc/breakglass/approver.toml'
REQUIRED = object()


class ConfigError(Exception):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__('invalid configuration:\n  - ' + '\n  - '.join(self.problems))


# ---------------------------------------------------------------- validators (return the value or raise ValueError)
def v_text(maxlen=60):
    def check(v):
        if not isinstance(v, str) or not 1 <= len(v) <= maxlen or not v.isprintable():
            raise ValueError('must be 1..%d printable characters' % maxlen)
        return v
    return check


def v_ident(v):
    if not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,39}', v):
        raise ValueError('must match [A-Za-z0-9][A-Za-z0-9._-]{0,39} (it ends up in certificates and command lines)')
    return v


def v_hostname(v):
    if not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?', v):
        raise ValueError('must be a host name such as approve.example.org')
    return v


def v_origin(v):
    if not isinstance(v, str) or not (re.fullmatch(r'https://[A-Za-z0-9.-]+(:\d{1,5})?', v)
                                      or re.fullmatch(r'http://(localhost|127\.0\.0\.1)(:\d{1,5})?', v)):
        raise ValueError('must be https://host[:port] (plain http only for localhost), without a path')
    return v


def v_ip_list(v):
    """OpenSSH source-address list: comma separated addresses or CIDR ranges."""
    if not isinstance(v, str) or not v.strip():
        raise ValueError('must be an address or a comma separated list of addresses/CIDR ranges')
    for part in v.split(','):
        try:
            ipaddress.ip_network(part.strip(), strict=False)
        except ValueError:
            raise ValueError('%r is not an IP address or CIDR range' % part.strip())
    return ','.join(p.strip() for p in v.split(','))


def v_bind(v):
    try:
        ipaddress.ip_address(v)
    except ValueError:
        raise ValueError('must be an IP address such as 127.0.0.1 or 0.0.0.0')
    return v


def v_abspath(v):
    if not isinstance(v, str) or not v.startswith('/') or '\n' in v or '\x00' in v:
        raise ValueError('must be an absolute path')
    return v


def v_command(v):
    v_abspath(v)
    if re.search(r'[\s,;|&<>$`"\']', v):
        raise ValueError('must be a plain absolute path to the forced-command script (no spaces or shell characters)')
    return v


def v_int(lo, hi):
    def check(v):
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ValueError('must be an integer between %d and %d' % (lo, hi))
        return v
    return check


def v_choice(*choices):
    def check(v):
        if v not in choices:
            raise ValueError('must be one of: ' + ', '.join(choices))
        return v
    return check


def v_url_or_empty(v):
    if v == '':
        return v
    if not isinstance(v, str) or not re.fullmatch(r'https?://[^\s]+', v):
        raise ValueError('must be an http(s) URL')
    return v


def v_path_or_empty(v):
    return v if v == '' else v_abspath(v)


def v_safepath(v):
    """Absolute path that is safe to put into a remote command line (no spaces or shell characters)."""
    v_abspath(v)
    if re.search(r'[\s,;|&<>$`"\'\\*?()\[\]{}!#~]', v):
        raise ValueError('must be a plain absolute path (no spaces or shell characters)')
    return v


def v_binary(v):
    if not isinstance(v, str) or not re.fullmatch(r'[A-Za-z0-9_./+-]{1,200}', v):
        raise ValueError('must be a program name or an absolute path without spaces')
    return v


def v_http_url(v):
    if not isinstance(v, str) or not re.fullmatch(r'https?://[A-Za-z0-9.:\[\]-]+(:\d{1,5})?/?', v):
        raise ValueError('must be http(s)://host[:port] without a path')
    return v.rstrip('/')


def v_known_or_empty(v):
    return v if v == '' else v_abspath(v)


def v_host_or_empty(v):
    return v if v == '' else v_hostname(v)


def v_user_or_empty(v):
    if v == '':
        return v
    if not isinstance(v, str) or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', v):
        raise ValueError('must be a login name')
    return v


# ---------------------------------------------------------------- schema
# (section, key) -> (default or REQUIRED, validator, description)
APPROVER_SCHEMA = {
    ('instance', 'product'): ('Breakglass', v_text(40), 'Name shown in the page title and header.'),
    ('instance', 'agent'): ('Agent', v_text(40), 'Who asks for access (the AI agent or automation), as shown in the page.'),
    ('instance', 'target'): ('the server', v_text(40), 'What access is granted on (host name or label), as shown in the page.'),
    ('instance', 'access'): ('root', v_text(40), 'What kind of access is granted, as shown in the page ("root on <target>").'),

    ('web', 'rp_id'): (REQUIRED, v_hostname, 'WebAuthn relying-party id: the host name of the page. Changing it invalidates every enrolled key.'),
    ('web', 'origin'): (REQUIRED, v_origin, 'Public origin of the page, e.g. https://approve.example.org (must be the rp_id host or a subdomain of it).'),
    ('web', 'bind'): ('127.0.0.1', v_bind, 'Address the public listener binds to.'),
    ('web', 'port'): (8443, v_int(1, 65535), 'Port of the public listener (put a TLS reverse proxy in front).'),
    ('web', 'ui_dir'): ('', v_path_or_empty, 'Directory with index.html, app.css, app.js, favicon.svg, favicon.ico, apple-touch-icon.png (default: approver-ui/ next to the program).'),
    ('web', 'user_id'): ('breakglass-approver', v_text(64), 'WebAuthn user handle. Keep it stable once keys are enrolled.'),
    ('web', 'user_name'): ('approver', v_text(64), 'WebAuthn user name shown by the browser when enrolling a key.'),

    ('internal', 'bind'): ('127.0.0.1', v_bind, 'Address the internal (relay) listener binds to. Never expose it to the agent.'),
    ('internal', 'port'): (8444, v_int(1, 65535), 'Port of the internal listener used by the relay on the target host.'),

    ('ca', 'principal'): ('breakglass-agent', v_ident, 'Principal written into every certificate (must be allowed by the target sshd).'),
    ('ca', 'key_id_prefix'): ('bg', v_ident, 'Prefix of the certificate key id: <prefix>-<time>-<reason>.'),
    ('ca', 'source_address'): (REQUIRED, v_ip_list, 'Address(es) the certificate is valid from (OpenSSH source-address): where the agent connects from.'),
    ('ca', 'force_command'): ('/usr/local/sbin/bg-shell', v_command, 'Forced command of every certificate (the logging shell on the target).'),
    ('ca', 'max_minutes'): (120, v_int(1, 1440), 'Longest grant that can be requested.'),
    ('ca', 'key'): ('', v_path_or_empty, 'CA private key (default: <state_dir>/ca/ca_key).'),

    ('limits', 'request_ttl'): (900, v_int(30, 86400), 'Seconds an unanswered request stays open.'),
    ('limits', 'deliver_ttl'): (120, v_int(10, 3600), 'Seconds an approved grant may stay undelivered before it fails and is revoked.'),
    ('limits', 'revoke_keep'): (600, v_int(0, 86400), 'Seconds a revocation is kept after the certificate would have expired.'),
    ('limits', 'relay_online'): (20, v_int(5, 600), 'Seconds without a relay poll before the page shows it as offline.'),
    ('limits', 'requests_per_hour'): (6, v_int(1, 1000), 'Requests accepted per rolling hour.'),
    ('limits', 'history_keep'): (30, v_int(1, 1000), 'Requests kept in the live history.'),
    ('limits', 'reason_max'): (200, v_int(10, 1000), 'Longest reason text.'),

    ('paths', 'state_dir'): ('/var/lib/breakglass', v_abspath, 'State directory (credentials, requests, revocations, CA key by default).'),
    ('paths', 'history_file'): ('', v_path_or_empty, 'Permanent history, one JSON line per finished request, append-only (default: <state_dir>/data/history.jsonl).'),

    ('notify', 'type'): ('none', v_choice('none', 'webhook', 'ntfy', 'gotify'), 'Where to announce new requests.'),
    ('notify', 'url'): ('', v_url_or_empty, 'Base URL (gotify), topic URL (ntfy) or endpoint (webhook).'),
    ('notify', 'token_file'): ('', v_path_or_empty, 'File containing the token (gotify app token, ntfy/webhook bearer token). Mode 600.'),
    ('notify', 'priority'): (8, v_int(1, 10), 'Importance 1 (low) to 10 (urgent); mapped to each service.'),
}

RELAY_SCHEMA = {
    ('approver', 'url'): (REQUIRED, v_http_url, 'Internal API of the approver, e.g. http://192.0.2.5:8444 (only the relay may reach it).'),
    ('approver', 'public_url'): ('', v_url_or_empty, 'Public address of the approval page, quoted back to the agent after a request.'),
    ('approver', 'timeout'): (10, v_int(1, 120), 'Seconds before a call to the approver gives up.'),

    ('ca', 'public_key'): (REQUIRED, v_abspath, 'Public key of the approver CA: used to verify certificates and to scope the revocation list.'),
    ('ca', 'principal'): ('breakglass-agent', v_ident, 'Principal every certificate must carry (must equal the approver setting).'),
    ('ca', 'source_address'): (REQUIRED, v_ip_list, 'source-address every certificate must carry (must equal the approver setting).'),
    ('ca', 'force_command'): ('/usr/local/sbin/bg-shell', v_command, 'Forced command every certificate must carry (must equal the approver setting).'),
    ('ca', 'max_minutes'): (120, v_int(1, 1440), 'Longest grant the relay will request (must not exceed the approver setting).'),

    ('sshd', 'revoked_krl'): ('/etc/ssh/breakglass_revoked.krl', v_abspath, 'Revocation list file the relay writes; sshd must have `RevokedKeys` pointing at it.'),
    ('sshd', 'sshd_bin'): ('sshd', v_binary, 'sshd binary used to check the effective configuration (`sshd -T`).'),

    ('sessions', 'dir'): ('/run/breakglass/sessions', v_abspath, 'Directory where bg-shell registers live sessions (must equal bg-shell RUNDIR + /sessions).'),

    ('spool', 'queue_dir'): ('/var/lib/breakglass/spool/queue', v_abspath, 'Where the agent drops request files.'),
    ('spool', 'results_dir'): ('/var/lib/breakglass/spool/results', v_abspath, 'Where the relay writes result files.'),
    ('spool', 'processed_dir'): ('/var/lib/breakglass/spool/processed', v_abspath, 'Audit copy of every consumed request.'),
    ('spool', 'poll_ms'): (2000, v_int(100, 60000), 'Spool polling interval in milliseconds.'),
    ('spool', 'max_bytes'): (4096, v_int(512, 65536), 'Largest accepted request file.'),
    ('spool', 'requests_per_hour'): (30, v_int(1, 10000), 'Requests handled per rolling hour.'),
    ('spool', 'readonly_per_hour'): (1200, v_int(1, 100000), 'Read-only requests (e.g. status polling by `breakglass wait`) handled per rolling hour; counted apart from requests_per_hour.'),
    ('spool', 'result_ttl_days'): (7, v_int(1, 365), 'Days result files are kept.'),
    ('spool', 'processed_ttl_days'): (30, v_int(1, 3650), 'Days audit copies are kept.'),

    ('relay', 'syslog_tag'): ('breakglass-relay', v_ident, 'Syslog identifier of the relay.'),
    ('relay', 'log'): ('syslog', v_choice('syslog', 'stderr'), 'Where the relay logs: syslog (journald picks it up) or stderr (containers, foreground runs).'),
    ('relay', 'target_name'): ('the host', v_text(40), 'How the agent-facing result messages call this machine ("enforced on <name>").'),
    ('relay', 'poll_seconds'): (3, v_int(1, 60), 'Seconds between delivery / revocation / watchdog rounds.'),

    ('delivery', 'type'): (REQUIRED, v_choice('file', 'ssh', 'pct'), 'How the certificate reaches the agent: file (shared directory), ssh (copy), pct (Proxmox LXC).'),
    ('delivery', 'pubkey_path'): (REQUIRED, v_safepath, "Agent's public key, as seen by the adapter (the agent side for ssh/pct, a local path for file)."),
    ('delivery', 'cert_path'): (REQUIRED, v_safepath, 'Where the certificate is installed (same perspective as pubkey_path).'),
    ('delivery', 'ssh_host'): ('', v_host_or_empty, 'ssh adapter: agent host.'),
    ('delivery', 'ssh_user'): ('', v_user_or_empty, 'ssh adapter: login user on the agent host (needs write access to cert_path only).'),
    ('delivery', 'ssh_port'): (22, v_int(1, 65535), 'ssh adapter: port.'),
    ('delivery', 'ssh_identity'): ('', v_known_or_empty, "ssh adapter: the relay's private key for that login (mode 600)."),
    ('delivery', 'ssh_known_hosts'): ('', v_known_or_empty, "ssh adapter: known_hosts file with the agent host's key (host keys are always verified)."),
    ('delivery', 'pct_vmid'): (0, v_int(0, 999999999), 'pct adapter: container id.'),
    ('delivery', 'pct_uid'): (1000, v_int(0, 65535), 'pct adapter: owner uid of the installed certificate inside the container.'),
    ('delivery', 'pct_gid'): (1000, v_int(0, 65535), 'pct adapter: owner gid of the installed certificate inside the container.'),
}

SCHEMAS = {'approver': APPROVER_SCHEMA, 'relay': RELAY_SCHEMA}
SCHEMA = APPROVER_SCHEMA                       # first-release name, kept for callers and tests

# First-release variables, still honoured so an existing service unit keeps working.
LEGACY_ENV = {
    'APPROVER_RP_ID': [('web', 'rp_id')],
    'APPROVER_ORIGIN': [('web', 'origin')],
    'APPROVER_BASE': [('paths', 'state_dir')],
    'APPROVER_UI_DIR': [('web', 'ui_dir')],
    'APPROVER_BIND': [('web', 'bind'), ('internal', 'bind')],
    'APPROVER_PORT': [('web', 'port')],
    'APPROVER_INTERNAL_PORT': [('internal', 'port')],
    'APPROVER_GOTIFY_URL': [('notify', 'url')],
}


def _from_env_string(raw, default):
    """Environment values are strings: convert to the type of the setting."""
    if isinstance(default, bool):
        return raw.strip().lower() in ('1', 'true', 'yes', 'on')
    if isinstance(default, int):
        try:
            return int(raw.strip())
        except ValueError:
            raise ValueError('must be an integer, got %r' % raw)
    return raw


def load(path=None, environ=None, kind='approver'):
    """Load, merge and validate. Returns a nested SimpleNamespace (cfg.web.rp_id). Raises ConfigError."""
    schema = SCHEMAS[kind]
    env = os.environ if environ is None else environ
    prefix = 'BREAKGLASS_' if kind == 'approver' else 'BREAKGLASS_RELAY_'
    problems = []
    explicit = path or env.get(prefix + 'CONFIG')
    path = explicit or '/etc/breakglass/%s.toml' % kind
    data = {}
    if os.path.exists(path):
        try:
            with open(path, 'rb') as f:
                data = tomllib.load(f)
        except (tomllib.TOMLDecodeError, OSError) as e:
            problems.append('%s: %s' % (path, e))
    elif explicit:
        problems.append('%s: configuration file not found' % path)

    known = {}
    for (sec, key) in schema:
        known.setdefault(sec, set()).add(key)
    for sec, vals in data.items():
        if sec not in known or not isinstance(vals, dict):
            problems.append('[%s]: unknown section' % sec)
            continue
        for key in vals:
            if key not in known[sec]:
                problems.append('[%s] %s: unknown setting' % (sec, key))

    merged = {}
    for (sec, key), (default, _check, _doc) in schema.items():
        merged[(sec, key)] = (data.get(sec, {}) or {}).get(key, default) if isinstance(data.get(sec, {}), dict) else default
    if kind == 'approver':
        for name, targets in LEGACY_ENV.items():
            if name in env and env[name] != '':
                for t in targets:
                    merged[t] = _coerce(env[name], schema[t][0], t, problems)
    for (sec, key), (default, _check, _doc) in schema.items():
        name = '%s%s_%s' % (prefix, sec.upper(), key.upper())
        if name in env and env[name] != '':
            merged[(sec, key)] = _coerce(env[name], default, (sec, key), problems)

    out = {}
    for (sec, key), (default, check, _doc) in schema.items():
        val = merged[(sec, key)]
        label = '[%s] %s' % (sec, key)
        if val is REQUIRED:
            problems.append('%s: required (set it in %s or as %s%s_%s)' % (label, path, prefix, sec.upper(), key.upper()))
            continue
        try:
            val = check(val)
        except ValueError as e:
            problems.append('%s: %s' % (label, e))
            continue
        out.setdefault(sec, {})[key] = val

    (_cross_approver if kind == 'approver' else _cross_relay)(out, problems)
    if problems:
        raise ConfigError(problems)

    if kind == 'approver':
        state = out['paths']['state_dir']
        if not out['ca']['key']:
            out['ca']['key'] = state + '/ca/ca_key'
    cfg = SimpleNamespace(**{sec: SimpleNamespace(**vals) for sec, vals in out.items()})
    cfg.config_path = path if os.path.exists(path) else None
    return cfg


def _cross_approver(out, problems):
    web, notify = out.get('web', {}), out.get('notify', {})
    if 'rp_id' in web and 'origin' in web:
        host = re.sub(r'^https?://|:\d+$', '', web['origin'])
        if not (host == web['rp_id'] or host.endswith('.' + web['rp_id'])):
            problems.append('[web] origin: its host %r must be the rp_id %r or a subdomain of it (WebAuthn rule)'
                            % (host, web['rp_id']))
    if notify.get('type') in ('webhook', 'ntfy', 'gotify') and not notify.get('url'):
        problems.append('[notify] url: required when type is %r' % notify.get('type'))
    if notify.get('type') == 'gotify' and not notify.get('token_file'):
        problems.append('[notify] token_file: required when type is "gotify"')


def _cross_relay(out, problems):
    d = out.get('delivery', {})
    if d.get('type') == 'ssh':
        for k in ('ssh_host', 'ssh_user', 'ssh_identity', 'ssh_known_hosts'):
            if not d.get(k):
                problems.append('[delivery] %s: required when type is "ssh" (host keys are always verified)' % k)
    if d.get('type') == 'pct' and not d.get('pct_vmid'):
        problems.append('[delivery] pct_vmid: required when type is "pct"')
    if d.get('type') == 'file' and d.get('pubkey_path') and d.get('pubkey_path') == d.get('cert_path'):
        problems.append('[delivery] cert_path: must differ from pubkey_path')


def _coerce(raw, default, target, problems):
    try:
        return _from_env_string(raw, default if default is not REQUIRED else '')
    except ValueError as e:
        problems.append('[%s] %s (from the environment): %s' % (target[0], target[1], e))
        return default


def reference_markdown(kind='approver'):
    """The settings reference, generated from the schema (used for the docs)."""
    prefix = 'BREAKGLASS_' if kind == 'approver' else 'BREAKGLASS_RELAY_'
    rows = ['| Setting | Default | Description |', '|---|---|---|']
    for (sec, key), (default, _c, doc) in SCHEMAS[kind].items():
        d = '**required**' if default is REQUIRED else ('`%s`' % default if default != '' else '(empty)')
        rows.append('| `[%s] %s` (`%s%s_%s`) | %s | %s |' % (sec, key, prefix, sec.upper(), key.upper(), d, doc))
    return '\n'.join(rows)


def reference_document():
    """docs/configuration.md, generated from the schemas (a test keeps the file in sync)."""
    return """# Configuration reference

Generated from `bgconfig.py` by `python3 bgconfig.py --reference` - do not edit by hand.

Each component reads one TOML file. Every setting can also be given as an environment variable (shown in the first
column); the environment wins over the file. Settings marked **required** have no default: the program refuses to start
and lists every problem at once. Unknown sections and keys are errors.

## Approver (`/etc/breakglass/approver.toml`, or `$BREAKGLASS_CONFIG`)

%s

## Relay (`/etc/breakglass/relay.toml`, or `$BREAKGLASS_RELAY_CONFIG`)

%s
""" % (reference_markdown('approver'), reference_markdown('relay'))


if __name__ == '__main__':
    import sys
    if sys.argv[1:] == ['--reference']:
        print(reference_document(), end='')
    else:
        sys.exit('usage: python3 bgconfig.py --reference')
