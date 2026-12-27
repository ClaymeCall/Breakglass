"""Tests for the project files: examples, documentation, licence, release tree.

They run in the repository (files under project/) and in the extracted project tree (files at the root).
"""
import hashlib
import importlib.machinery
import importlib.util
import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, '..'))
PROJ = os.path.join(ROOT, 'project') if os.path.isdir(os.path.join(ROOT, 'project')) else ROOT
sys.path.insert(0, ROOT)
import bgconfig  # noqa: E402

loader = importlib.machinery.SourceFileLoader('bg_cli_p', os.path.join(ROOT, 'breakglass'))
BG = importlib.util.module_from_spec(importlib.util.spec_from_loader('bg_cli_p', loader))
loader.exec_module(BG)

UPSTREAM_SHA256 = '2090f6c6012b88de074e5c60de0a0fcd54bccae4b6250be747ebe0e90c9dfb71'      # MITNC-1.0, tag v1.0 of the-shop/mitnc
EXPECTED_TODOS = set()                                    # places the owner must fill in before a public release (none left)


def p(*parts):
    return os.path.join(PROJ, *parts)


def read(*parts):
    with open(p(*parts), encoding='utf-8') as f:
        return f.read()


def project_files():
    out = []
    for base in ('docs', 'examples', '.github'):
        for dp, _dn, fn in os.walk(p(base)):
            out += [os.path.join(dp, f) for f in fn]
    out += [p(f) for f in ('README.md', 'CONTRIBUTING.md', 'LICENSE', 'VERSION', 'requirements.txt')]
    return out


class Examples(unittest.TestCase):
    def test_example_configs_pass_the_programs_own_validators(self):
        a = bgconfig.load(path=p('examples', 'approver.toml'), environ={})
        r = bgconfig.load(path=p('examples', 'relay.toml'), environ={}, kind='relay')
        self.assertEqual(a.web.rp_id, 'approve.example.org')
        self.assertEqual(r.delivery.type, 'file')
        s = BG.load_settings({'BREAKGLASS_AGENT_CONFIG': p('examples', 'agent.toml')})
        self.assertEqual(s['suffix'], '')

    def test_approver_and_relay_examples_agree_where_they_must(self):
        a = bgconfig.load(path=p('examples', 'approver.toml'), environ={})
        r = bgconfig.load(path=p('examples', 'relay.toml'), environ={}, kind='relay')
        self.assertEqual((a.ca.principal, a.ca.source_address, a.ca.max_minutes), (r.ca.principal, r.ca.source_address, r.ca.max_minutes))
        self.assertEqual(r.approver.public_url, a.web.origin)
        self.assertEqual(r.approver.url, 'http://%s:%d' % (a.internal.bind, a.internal.port))
        self.assertEqual(r.approver.url.rsplit(':', 1)[1], str(a.internal.port))

    def test_agent_example_points_at_the_relays_spool(self):
        r = bgconfig.load(path=p('examples', 'relay.toml'), environ={}, kind='relay')
        s = BG.load_settings({'BREAKGLASS_AGENT_CONFIG': p('examples', 'agent.toml')})
        self.assertEqual((s['queue_dir'], s['results_dir']), (r.spool.queue_dir, r.spool.results_dir))

    def test_bg_shell_example_matches_the_relays_session_directory(self):
        conf = dict(l.strip().split('=', 1) for l in read('examples', 'bg-shell.conf').splitlines() if '=' in l and not l.startswith('#'))
        self.assertEqual(set(conf), {'LOGDIR', 'RUNDIR', 'TAG'})
        r = bgconfig.load(path=p('examples', 'relay.toml'), environ={}, kind='relay')
        self.assertEqual(conf['RUNDIR'] + '/sessions', r.sessions.dir)
        # and the defaults of bg-shell (no file) agree with the relay's defaults
        src = open(os.path.join(ROOT, 'bg-shell')).read()
        self.assertIn('RUN=' + conf['RUNDIR'], src)
        self.assertEqual(bgconfig.RELAY_SCHEMA[('sessions', 'dir')][0], conf['RUNDIR'] + '/sessions')

    def test_sshd_example_matches_the_relay_example(self):
        r = bgconfig.load(path=p('examples', 'relay.toml'), environ={}, kind='relay')
        conf = read('examples', 'sshd-breakglass.conf')
        self.assertIn('TrustedUserCAKeys ' + r.ca.public_key, conf)
        self.assertIn('RevokedKeys ' + r.sshd.revoked_krl, conf)
        self.assertEqual(bgconfig.RELAY_SCHEMA[('sshd', 'revoked_krl')][0] is not None, True)

    def test_relay_unit_can_write_everything_the_relay_writes(self):
        r = bgconfig.load(path=p('examples', 'relay.toml'), environ={}, kind='relay')
        unit = read('examples', 'relay.service')
        rw = [x.lstrip('-') for x in re.search(r'^ReadWritePaths=(.*)$', unit, re.M).group(1).split()]
        need = [os.path.dirname(r.sshd.revoked_krl), r.spool.queue_dir, r.spool.results_dir, r.spool.processed_dir,
                os.path.dirname(r.delivery.cert_path), os.path.dirname(r.sessions.dir)]
        for path in need:
            self.assertTrue(any(path == w or path.startswith(w.rstrip('/') + '/') for w in rw), (path, rw))
        self.assertIn('BREAKGLASS_LIB=', unit)
        # a path that may not exist at start must be optional, or systemd refuses to start the unit
        for path in (os.path.dirname(r.delivery.cert_path), os.path.dirname(r.sessions.dir)):
            self.assertIn('-' + path, unit)

    def test_approver_unit_state_dir_is_writable(self):
        a = bgconfig.load(path=p('examples', 'approver.toml'), environ={})
        self.assertIn('ReadWritePaths=' + a.paths.state_dir, read('examples', 'approver.service'))


class Documents(unittest.TestCase):
    def test_configuration_reference_is_generated_from_the_schema(self):
        self.assertEqual(read('docs', 'configuration.md'), bgconfig.reference_document())

    def test_every_relative_link_and_example_reference_resolves(self):
        bad = []
        for f in project_files():
            if not f.endswith('.md'):
                continue
            text = open(f, encoding='utf-8').read()
            for target in re.findall(r'\]\(([^)#\s]+)(?:#[^)]*)?\)', text):
                if re.match(r'[a-z]+://', target):
                    continue
                if not os.path.exists(os.path.normpath(os.path.join(os.path.dirname(f), target))):
                    bad.append((os.path.relpath(f, PROJ), target))
            for ref in re.findall(r'`(examples/[A-Za-z0-9_.-]+)`', text):
                if not os.path.exists(p(ref)):
                    bad.append((os.path.relpath(f, PROJ), ref))
        self.assertEqual(bad, [])

    def test_commands_in_the_docs_name_files_that_exist(self):
        install = read('docs', 'install.md')
        for name in re.findall(r'install -m \d+ ([A-Za-z0-9_. -]+?) (?:/|~)', install):
            for f in name.split():
                if f == 'ca_key.pub':                       # copied from the approver host by the reader
                    continue
                if f.startswith('examples/'):
                    self.assertTrue(os.path.exists(p(f)), f)
                else:
                    self.assertTrue(os.path.exists(os.path.join(ROOT, f)), f)

    def test_exit_codes_in_the_docs_match_the_command(self):
        doc = read('docs', 'agent-command.md')
        for name, code in BG.EXIT.items():
            self.assertRegex(doc, r'\| %d \|' % code, name)

    def test_no_site_specific_strings_in_the_project_files(self):
        bad = re.compile(r'(?i)hermes|\bpve\b|\bCT\d{3}\b|home\.arpa|192\.168\.|nitrokey|clement|gotify\.home|\.home\b')
        hits = []
        for f in project_files():
            if f.endswith('LICENSE'):
                continue
            for n, line in enumerate(open(f, encoding='utf-8'), 1):
                if bad.search(line):
                    hits.append('%s:%d: %s' % (os.path.relpath(f, PROJ), n, line.strip()[:80]))
        self.assertEqual(hits, [])

    def test_only_the_expected_placeholders_remain(self):
        found = set()
        for f in project_files():
            if 'TODO(' in open(f, encoding='utf-8').read():
                found.add(os.path.relpath(f, PROJ))
        self.assertEqual(found, EXPECTED_TODOS)

    def test_version_file_is_a_version(self):
        self.assertRegex(read('VERSION').strip(), r'^\d+\.\d+\.\d+$')


class Licence(unittest.TestCase):
    def test_licence_is_the_pinned_upstream_text_apart_from_the_copyright_line(self):
        lines = read('LICENSE').split('\n')
        self.assertEqual(lines[0], 'MIT + NO CLAUDE License (MITNC-1.0)')
        self.assertTrue(lines[3].startswith('Copyright (c) 2026 '))
        lines[3] = 'Copyright (c) 2026 The Shop'
        self.assertEqual(hashlib.sha256('\n'.join(lines).encode()).hexdigest(), UPSTREAM_SHA256)


if __name__ == '__main__':
    unittest.main()
