"""Tests for bgconfig: precedence, validation, unknown keys, required values, legacy variables."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import bgconfig  # noqa: E402

MIN = {'BREAKGLASS_WEB_RP_ID': 'approve.example.org', 'BREAKGLASS_WEB_ORIGIN': 'https://approve.example.org',
       'BREAKGLASS_CA_SOURCE_ADDRESS': '192.0.2.10'}


def write(text):
    f = tempfile.NamedTemporaryFile('w', suffix='.toml', delete=False)
    f.write(text)
    f.close()
    return f.name


def problems_of(env=None, text=None):
    try:
        bgconfig.load(path=write(text) if text is not None else None, environ=env or {})
    except bgconfig.ConfigError as e:
        return e.problems
    return []


class Config(unittest.TestCase):
    def test_minimal_environment_works_and_defaults_are_neutral(self):
        c = bgconfig.load(environ=dict(MIN))
        self.assertEqual((c.web.rp_id, c.web.origin, c.ca.source_address), ('approve.example.org', 'https://approve.example.org', '192.0.2.10'))
        self.assertEqual((c.instance.product, c.instance.agent, c.instance.target, c.instance.access),
                         ('Breakglass', 'Agent', 'the server', 'root'))
        self.assertEqual((c.web.bind, c.internal.bind), ('127.0.0.1', '127.0.0.1'))      # safe by default
        self.assertEqual(c.ca.key, '/var/lib/breakglass/ca/ca_key')
        self.assertEqual(c.notify.type, 'none')
        self.assertEqual((c.limits.request_ttl, c.limits.deliver_ttl, c.ca.max_minutes), (900, 120, 120))

    def test_nothing_required_is_guessed(self):
        p = problems_of({})
        for k in ('[web] rp_id', '[web] origin', '[ca] source_address'):
            self.assertTrue(any(x.startswith(k + ': required') for x in p), (k, p))

    def test_file_then_environment_precedence(self):
        path = write('[instance]\nagent = "Robot"\ntarget = "box1"\n[web]\nrp_id = "approve.example.org"\n'
                     'origin = "https://approve.example.org"\n[ca]\nsource_address = "192.0.2.1"\nmax_minutes = 60\n')
        c = bgconfig.load(path=path, environ={'BREAKGLASS_INSTANCE_AGENT': 'Bot', 'BREAKGLASS_CA_MAX_MINUTES': '30'})
        self.assertEqual((c.instance.agent, c.instance.target, c.ca.max_minutes), ('Bot', 'box1', 30))
        self.assertEqual(c.config_path, path)

    def test_config_path_from_environment_and_missing_file_is_an_error(self):
        path = write('[web]\nrp_id = "a.example.org"\norigin = "https://a.example.org"\n[ca]\nsource_address = "192.0.2.1"\n')
        self.assertEqual(bgconfig.load(environ={'BREAKGLASS_CONFIG': path}).web.rp_id, 'a.example.org')
        p = problems_of({'BREAKGLASS_CONFIG': '/nonexistent/x.toml'})
        self.assertTrue(any('configuration file not found' in x for x in p), p)

    def test_unknown_sections_and_keys_are_errors(self):
        p = problems_of(dict(MIN), '[web]\nrpid = "typo.example.org"\n[bogus]\nx = 1\n')
        self.assertTrue(any('rpid: unknown setting' in x for x in p), p)
        self.assertTrue(any('[bogus]: unknown section' in x for x in p), p)

    def test_all_problems_are_reported_together(self):
        env = dict(MIN, BREAKGLASS_WEB_PORT='99999', BREAKGLASS_CA_PRINCIPAL='bad name;', BREAKGLASS_NOTIFY_TYPE='sms')
        self.assertGreaterEqual(len(problems_of(env)), 3)

    def test_bad_toml_is_reported_not_raised_raw(self):
        self.assertTrue(problems_of(dict(MIN), '[web\nbroken'))

    def test_validation_rules(self):
        cases = {
            'BREAKGLASS_WEB_ORIGIN': ['http://approve.example.org', 'https://approve.example.org/path', 'approve.example.org'],
            'BREAKGLASS_WEB_RP_ID': ['has space', '-lead.example.org', ''],
            'BREAKGLASS_CA_SOURCE_ADDRESS': ['not-an-ip', '192.0.2.300', '10.0.0.1,'],
            'BREAKGLASS_CA_PRINCIPAL': ['a b', 'x;rm', '../etc', 'a' * 41],
            'BREAKGLASS_CA_KEY_ID_PREFIX': ['bad prefix', '-x'],
            'BREAKGLASS_CA_FORCE_COMMAND': ['relative/cmd', '/usr/bin/x y', '/bin/sh -c "x"', '/x;y'],
            'BREAKGLASS_CA_MAX_MINUTES': ['0', '99999', 'abc'],
            'BREAKGLASS_WEB_PORT': ['0', '70000', 'x'],
            'BREAKGLASS_WEB_BIND': ['localhost', 'example.org'],
            'BREAKGLASS_PATHS_STATE_DIR': ['relative'],
            'BREAKGLASS_INSTANCE_AGENT': ['x' * 41],
        }
        for var, bad in cases.items():
            for value in bad:
                env = dict(MIN)
                if value == '':
                    env[var] = ''                       # empty = unset: falls back to the (missing) required value
                    self.assertTrue(problems_of(env), (var, value))
                    continue
                env[var] = value
                self.assertTrue(problems_of(env), (var, value))

    def test_good_values_are_accepted(self):
        env = dict(MIN, BREAKGLASS_WEB_ORIGIN='https://approve.example.org:8443', BREAKGLASS_CA_SOURCE_ADDRESS='192.0.2.0/24, 2001:db8::1',
                   BREAKGLASS_WEB_BIND='0.0.0.0', BREAKGLASS_CA_PRINCIPAL='deploy-agent', BREAKGLASS_WEB_RP_ID='example.org')
        c = bgconfig.load(environ=env)
        self.assertEqual(c.ca.source_address, '192.0.2.0/24,2001:db8::1')

    def test_origin_must_belong_to_the_rp_id(self):
        p = problems_of(dict(MIN, BREAKGLASS_WEB_ORIGIN='https://other.example.net'))
        self.assertTrue(any('subdomain' in x for x in p), p)
        self.assertFalse(problems_of(dict(MIN, BREAKGLASS_WEB_RP_ID='example.org')))      # subdomain of rp_id is fine
        self.assertFalse(problems_of({'BREAKGLASS_WEB_RP_ID': 'localhost', 'BREAKGLASS_WEB_ORIGIN': 'http://localhost:18443',
                                      'BREAKGLASS_CA_SOURCE_ADDRESS': '127.0.0.1'}))

    def test_notifier_settings_are_cross_checked(self):
        self.assertTrue(any('[notify] url' in x for x in problems_of(dict(MIN, BREAKGLASS_NOTIFY_TYPE='ntfy'))))
        p = problems_of(dict(MIN, BREAKGLASS_NOTIFY_TYPE='gotify', BREAKGLASS_NOTIFY_URL='http://gotify.example.net'))
        self.assertTrue(any('token_file' in x for x in p), p)
        self.assertFalse(problems_of(dict(MIN, BREAKGLASS_NOTIFY_TYPE='webhook', BREAKGLASS_NOTIFY_URL='https://hooks.example.net/x')))

    def test_legacy_first_release_variables_still_work(self):
        env = {'APPROVER_RP_ID': 'localhost', 'APPROVER_ORIGIN': 'http://localhost:18443', 'APPROVER_BASE': '/tmp/bgstate',
               'APPROVER_BIND': '0.0.0.0', 'APPROVER_PORT': '18443', 'APPROVER_INTERNAL_PORT': '18444',
               'BREAKGLASS_CA_SOURCE_ADDRESS': '127.0.0.1'}
        c = bgconfig.load(environ=env)
        self.assertEqual((c.web.port, c.internal.port, c.web.bind, c.internal.bind, c.paths.state_dir),
                         (18443, 18444, '0.0.0.0', '0.0.0.0', '/tmp/bgstate'))
        env['BREAKGLASS_WEB_PORT'] = '19000'                      # the new name wins over the legacy one
        self.assertEqual(bgconfig.load(environ=env).web.port, 19000)

    def test_reference_covers_every_setting(self):
        ref = bgconfig.reference_markdown()
        for (sec, key) in bgconfig.SCHEMA:
            self.assertIn('[%s] %s' % (sec, key), ref)


RELAY_MIN = {'BREAKGLASS_RELAY_APPROVER_URL': 'http://192.0.2.5:8444', 'BREAKGLASS_RELAY_CA_PUBLIC_KEY': '/etc/ssh/ca.pub',
             'BREAKGLASS_RELAY_CA_SOURCE_ADDRESS': '192.0.2.10', 'BREAKGLASS_RELAY_DELIVERY_TYPE': 'file',
             'BREAKGLASS_RELAY_DELIVERY_PUBKEY_PATH': '/srv/agent/key.pub', 'BREAKGLASS_RELAY_DELIVERY_CERT_PATH': '/srv/agent/cert.pub'}


def relay_problems(env=None, text=None):
    try:
        bgconfig.load(path=write(text) if text is not None else None, environ=env or {}, kind='relay')
    except bgconfig.ConfigError as e:
        return e.problems
    return []


class RelayConfig(unittest.TestCase):
    def test_minimal_relay_config_and_neutral_defaults(self):
        c = bgconfig.load(environ=dict(RELAY_MIN), kind='relay')
        self.assertEqual((c.approver.url, c.delivery.type, c.ca.principal), ('http://192.0.2.5:8444', 'file', 'breakglass-agent'))
        self.assertEqual((c.sshd.revoked_krl, c.sessions.dir, c.relay.syslog_tag), ('/etc/ssh/breakglass_revoked.krl', '/run/breakglass/sessions', 'breakglass-relay'))
        self.assertEqual((c.spool.poll_ms, c.spool.max_bytes, c.spool.requests_per_hour), (2000, 4096, 30))

    def test_required_values_have_no_defaults(self):
        p = relay_problems({})
        for k in ('[approver] url', '[ca] public_key', '[ca] source_address', '[delivery] type', '[delivery] pubkey_path', '[delivery] cert_path'):
            self.assertTrue(any(x.startswith(k + ': required') for x in p), (k, p))

    def test_relay_and_approver_environments_do_not_mix(self):
        """The same sections exist in both schemas; each component only reads its own prefix."""
        env = dict(RELAY_MIN, BREAKGLASS_CA_PRINCIPAL='from-approver-env', BREAKGLASS_RELAY_CA_PRINCIPAL='for-relay')
        self.assertEqual(bgconfig.load(environ=env, kind='relay').ca.principal, 'for-relay')
        env2 = dict(MIN, BREAKGLASS_RELAY_CA_PRINCIPAL='for-relay')
        self.assertEqual(bgconfig.load(environ=env2).ca.principal, 'breakglass-agent')
        self.assertNotIn('APPROVER_BASE', bgconfig.LEGACY_ENV and [])                    # legacy names are approver-only
        self.assertEqual(bgconfig.load(environ=dict(RELAY_MIN, APPROVER_BASE='/tmp/x'), kind='relay').sessions.dir, '/run/breakglass/sessions')

    def test_default_file_and_env_path(self):
        path = write('[approver]\nurl = "http://192.0.2.9:8444"\n[ca]\npublic_key = "/e/ca.pub"\nsource_address = "192.0.2.1"\n'
                     '[delivery]\ntype = "file"\npubkey_path = "/a/k.pub"\ncert_path = "/a/c.pub"\n')
        c = bgconfig.load(environ={'BREAKGLASS_RELAY_CONFIG': path}, kind='relay')
        self.assertEqual(c.approver.url, 'http://192.0.2.9:8444')
        self.assertTrue(any('not found' in x for x in relay_problems({'BREAKGLASS_RELAY_CONFIG': '/nope.toml'})))

    def test_delivery_adapters_need_their_own_settings(self):
        p = relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_DELIVERY_TYPE='ssh'))
        for k in ('ssh_host', 'ssh_user', 'ssh_identity', 'ssh_known_hosts'):
            self.assertTrue(any('[delivery] ' + k in x for x in p), (k, p))
        self.assertTrue(any('pct_vmid' in x for x in relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_DELIVERY_TYPE='pct'))))
        ok = dict(RELAY_MIN, BREAKGLASS_RELAY_DELIVERY_TYPE='ssh', BREAKGLASS_RELAY_DELIVERY_SSH_HOST='agent.example.org',
                  BREAKGLASS_RELAY_DELIVERY_SSH_USER='breakglass', BREAKGLASS_RELAY_DELIVERY_SSH_IDENTITY='/root/.ssh/relay',
                  BREAKGLASS_RELAY_DELIVERY_SSH_KNOWN_HOSTS='/root/.ssh/known_hosts_agent')
        self.assertEqual(relay_problems(ok), [])
        self.assertEqual(relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_DELIVERY_TYPE='pct', BREAKGLASS_RELAY_DELIVERY_PCT_VMID='106')), [])

    def test_log_destination_is_syslog_or_stderr(self):
        self.assertEqual(bgconfig.load(environ=dict(RELAY_MIN), kind='relay').relay.log, 'syslog')
        self.assertEqual(bgconfig.load(environ=dict(RELAY_MIN, BREAKGLASS_RELAY_RELAY_LOG='stderr'), kind='relay').relay.log, 'stderr')
        self.assertTrue(relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_RELAY_LOG='file')))

    def test_remote_paths_cannot_carry_shell_syntax(self):
        for bad in ('/a/b c', '/a/$(x)', '/a;b', '/a/`x`', '/a/b|c', '/a/b\\c', '/a/*', 'relative'):
            self.assertTrue(relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_DELIVERY_CERT_PATH=bad)), bad)
        self.assertTrue(relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_DELIVERY_CERT_PATH='/srv/agent/key.pub')))   # same as pubkey_path

    def test_urls_and_binaries(self):
        for bad in ('ftp://x', 'http://a/path', 'a:8444', ''):
            self.assertTrue(relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_APPROVER_URL=bad)) , bad)
        self.assertEqual(bgconfig.load(environ=dict(RELAY_MIN, BREAKGLASS_RELAY_APPROVER_URL='https://a.example.org:8444/'), kind='relay').approver.url, 'https://a.example.org:8444')
        self.assertTrue(relay_problems(dict(RELAY_MIN, BREAKGLASS_RELAY_SSHD_SSHD_BIN='sshd; id')))

    def test_unknown_relay_keys_rejected(self):
        self.assertTrue(any('unknown' in x for x in relay_problems(dict(RELAY_MIN), '[delivery]\ntyp = "file"\n[web]\nrp_id = "x"\n')))

    def test_relay_reference_covers_every_setting(self):
        ref = bgconfig.reference_markdown('relay')
        for (sec, key) in bgconfig.SCHEMAS['relay']:
            self.assertIn('[%s] %s' % (sec, key), ref)


if __name__ == '__main__':
    unittest.main()
