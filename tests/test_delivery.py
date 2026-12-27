"""Tests for the delivery adapters: file (real files), pct (recorded commands), ssh (a real unprivileged sshd with the
relay's own key and a pinned host key)."""
import getpass
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace as NS

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..'))
import bgdelivery  # noqa: E402

TMP = tempfile.mkdtemp(prefix='delivery-test-')


def keygen(path, comment=''):
    subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', comment, '-f', path], check=True)


keygen(TMP + '/ca')
keygen(TMP + '/agent', 'agent@test')
PUB = open(TMP + '/agent.pub').read().strip()
subprocess.run(['ssh-keygen', '-q', '-s', TMP + '/ca', '-I', 'k1', '-n', 'p', '-V', '+5m', TMP + '/agent.pub'], check=True)
CERT = open(TMP + '/agent-cert.pub').read().strip()


def cfg(**d):
    base = dict(type='file', pubkey_path='/p', cert_path='/c', ssh_host='', ssh_user='', ssh_port=22, ssh_identity='',
                ssh_known_hosts='', pct_vmid=0, pct_uid=1000, pct_gid=1000)
    base.update(d)
    return NS(delivery=NS(**base))


class FileAdapter(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(dir=TMP)
        self.pub, self.cert = self.d + '/k.pub', self.d + '/c.pub'
        self.a = bgdelivery.make(cfg(type='file', pubkey_path=self.pub, cert_path=self.cert))

    def test_reads_the_agent_key(self):
        open(self.pub, 'w').write(PUB + '\n')
        self.assertEqual(self.a.read_pubkey(), PUB)

    def test_rejects_anything_that_is_not_one_ed25519_key(self):
        for bad in ('', 'ssh-rsa AAAAB3NzaC1yc2E', PUB + '\n' + PUB, 'ssh-ed25519 short', PUB.split()[0] + ' ' + 'A' * 90):
            open(self.pub, 'w').write(bad)
            with self.assertRaises(bgdelivery.DeliveryError, msg=bad):
                self.a.read_pubkey()
        os.unlink(self.pub)
        with self.assertRaises(bgdelivery.DeliveryError):
            self.a.read_pubkey()

    def test_install_is_atomic_world_readable_and_replaces(self):
        self.assertTrue(self.a.install(CERT))
        self.assertEqual(open(self.cert).read(), CERT + '\n')
        self.assertEqual(oct(os.stat(self.cert).st_mode & 0o777), '0o644')
        self.assertFalse(os.path.exists(self.cert + '.tmp'))
        self.assertEqual(self.a.read_cert(), CERT)
        self.a.install(CERT)                                         # again: replaces without error
        self.a.remove()
        self.assertIsNone(self.a.read_cert())
        self.a.remove()                                              # removing nothing is fine

    def test_install_refuses_non_certificates_and_multiline_content(self):
        for bad in ('', 'hello', PUB, CERT + '\nssh-ed25519-cert-v01@openssh.com ' + 'A' * 120, 'ssh-ed25519-cert-v01@openssh.com short'):
            with self.assertRaises(bgdelivery.DeliveryError, msg=bad[:30]):
                self.a.install(bad)
        self.assertFalse(os.path.exists(self.cert))

    def test_install_does_not_follow_a_planted_symlink_for_the_temp_file(self):
        target = self.d + '/victim'
        open(target, 'w').write('keep')
        os.symlink(target, self.cert + '.tmp')
        with self.assertRaises(bgdelivery.DeliveryError):
            self.a.install(CERT)
        self.assertEqual(open(target).read(), 'keep')


class FileAdapterHazards(unittest.TestCase):
    """The relay runs as root and the agent controls some of these paths."""

    def setUp(self):
        self.d = tempfile.mkdtemp(dir=TMP)
        self.pub, self.cert = self.d + '/k.pub', self.d + '/c.pub'
        self.a = bgdelivery.make(cfg(type='file', pubkey_path=self.pub, cert_path=self.cert))

    def test_a_fifo_where_the_key_should_be_does_not_block_the_relay(self):
        import threading
        os.mkfifo(self.pub)
        out = []

        def attempt():
            try:
                self.a.read_pubkey()
            except bgdelivery.DeliveryError as e:
                out.append(e)
        t = threading.Thread(target=attempt, daemon=True)
        t.start()
        t.join(3)
        self.assertFalse(t.is_alive(), 'the relay blocked on a FIFO planted by the agent')
        self.assertEqual(len(out), 1)

    def test_a_symlinked_key_or_cert_is_not_followed(self):
        secret = self.d + '/secret'
        open(secret, 'w').write(PUB + '\n')
        os.symlink(secret, self.pub)
        with self.assertRaises(bgdelivery.DeliveryError):
            self.a.read_pubkey()
        os.symlink(secret, self.cert)
        self.assertIsNone(self.a.read_cert())

    def test_an_oversized_key_file_is_cut_not_slurped(self):
        open(self.pub, 'w').write(PUB + '\n' + 'A' * 10_000_000)
        with self.assertRaises(bgdelivery.DeliveryError):
            self.a.read_pubkey()

    def test_a_certificate_directory_the_agent_could_write_is_refused(self):
        for mode in (0o770, 0o707, 0o777):
            os.chmod(self.d, mode)
            with self.assertRaises(bgdelivery.DeliveryError, msg=oct(mode)):
                self.a.install(CERT)
            self.assertFalse(os.path.exists(self.cert))
        os.chmod(self.d, 0o755)
        self.assertTrue(self.a.install(CERT))

    def test_a_symlinked_certificate_directory_is_refused(self):
        real = tempfile.mkdtemp(dir=TMP)
        link = TMP + '/link-' + os.path.basename(real)
        os.symlink(real, link)
        a = bgdelivery.make(cfg(type='file', pubkey_path=self.pub, cert_path=link + '/c.pub'))
        # the directory ITSELF is real here; the hazard is the path's last directory being a link
        os.rmdir(real)
        os.symlink('/nonexistent-target', real)
        a = bgdelivery.make(cfg(type='file', pubkey_path=self.pub, cert_path=real + '/c.pub'))
        with self.assertRaises(bgdelivery.DeliveryError):
            a.install(CERT)

    def test_a_missing_certificate_directory_is_an_error_not_a_crash(self):
        a = bgdelivery.make(cfg(type='file', pubkey_path=self.pub, cert_path=self.d + '/nope/c.pub'))
        with self.assertRaises(bgdelivery.DeliveryError):
            a.install(CERT)


class PctAdapter(unittest.TestCase):
    def setUp(self):
        self.calls, self.files = [], {}

        def runner(argv, timeout=60, input=None):
            self.calls.append(list(argv))
            if argv[:2] == ['pct', 'push']:
                self.files['pushed'] = open(argv[3]).read()
                return self.push_rc, ''
            if argv[-2:] == ['cat', '/in/k.pub']:
                return 0, PUB
            if argv[-2:] == ['cat', '/in/c.pub']:
                return (0, CERT) if self.has_cert else (1, 'no such file')
            return 0, ''
        self.push_rc, self.has_cert = 0, True
        self.a = bgdelivery.make(cfg(type='pct', pubkey_path='/in/k.pub', cert_path='/in/c.pub', pct_vmid=106, pct_uid=1001, pct_gid=1002), runner)

    def test_exact_commands(self):
        self.assertEqual(self.a.read_pubkey(), PUB)
        self.assertTrue(self.a.install(CERT))
        self.assertEqual(self.a.read_cert(), CERT)
        self.a.remove()
        self.assertEqual(self.calls[0], ['pct', 'exec', '106', '--', 'cat', '/in/k.pub'])
        push = self.calls[1]
        self.assertEqual(push[:3], ['pct', 'push', '106'])
        self.assertEqual(push[4:], ['/in/c.pub', '--perms', '644', '--user', '1001', '--group', '1002'])
        self.assertEqual(self.files['pushed'], CERT + '\n')
        self.assertEqual(self.calls[3], ['pct', 'exec', '106', '--', 'rm', '-f', '/in/c.pub'])

    def test_failures(self):
        self.push_rc = 1
        with self.assertRaises(bgdelivery.DeliveryError):
            self.a.install(CERT)
        self.has_cert = False
        self.assertIsNone(self.a.read_cert())
        with self.assertRaises(bgdelivery.DeliveryError):
            self.a.install('not a certificate')
        self.assertEqual([c for c in self.calls if c[:2] == ['pct', 'push']].__len__(), 1)    # the bad cert never reached pct


class SshAdapter(unittest.TestCase):
    """The relay logs in to the agent host with its own key, host key pinned, and runs fixed commands."""

    @classmethod
    def setUpClass(cls):
        keygen(TMP + '/relaykey')
        keygen(TMP + '/hostkey')
        shutil.copy(TMP + '/relaykey.pub', TMP + '/authorized_keys')
        import socket
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        cls.port = s.getsockname()[1]
        s.close()
        with open(TMP + '/sshd_config', 'w') as f:
            f.write('Port %d\nListenAddress 127.0.0.1\nHostKey %s/hostkey\nPidFile %s/sshd.pid\nAuthorizedKeysFile %s/authorized_keys\n'
                    'PasswordAuthentication no\nUsePAM no\nStrictModes no\n' % (cls.port, TMP, TMP, TMP))
        cls.sshd = subprocess.Popen(['/usr/sbin/sshd', '-D', '-e', '-f', TMP + '/sshd_config'], stdout=subprocess.DEVNULL,
                                    stderr=open(TMP + '/sshd.log', 'w'), start_new_session=True)
        hostpub = open(TMP + '/hostkey.pub').read().split()
        with open(TMP + '/known_hosts', 'w') as f:
            f.write('[127.0.0.1]:%d %s %s\n' % (cls.port, hostpub[0], hostpub[1]))
        keygen(TMP + '/otherhost')
        other = open(TMP + '/otherhost.pub').read().split()
        with open(TMP + '/known_hosts_wrong', 'w') as f:
            f.write('[127.0.0.1]:%d %s %s\n' % (cls.port, other[0], other[1]))
        time.sleep(1)

    @classmethod
    def tearDownClass(cls):
        cls.sshd.terminate()
        shutil.rmtree(TMP, ignore_errors=True)

    def adapter(self, known='known_hosts'):
        self.d = tempfile.mkdtemp(dir=TMP)
        self.pub, self.cert = self.d + '/k.pub', self.d + '/c.pub'
        open(self.pub, 'w').write(PUB + '\n')
        return bgdelivery.make(cfg(type='ssh', pubkey_path=self.pub, cert_path=self.cert, ssh_host='127.0.0.1', ssh_user=getpass.getuser(),
                                   ssh_port=self.port, ssh_identity=TMP + '/relaykey', ssh_known_hosts=TMP + '/' + known))

    def test_full_cycle_over_a_real_ssh_connection(self):
        a = self.adapter()
        self.assertEqual(a.read_pubkey(), PUB)
        self.assertIsNone(a.read_cert())
        self.assertTrue(a.install(CERT))
        self.assertEqual(open(self.cert).read(), CERT + '\n')
        self.assertEqual(oct(os.stat(self.cert).st_mode & 0o777), '0o644')
        self.assertFalse(os.path.exists(self.cert + '.tmp'))
        self.assertEqual(a.read_cert(), CERT)
        a.install(CERT)
        a.remove()
        self.assertFalse(os.path.exists(self.cert))

    def test_wrong_host_key_is_refused_and_nothing_is_sent(self):
        a = self.adapter(known='known_hosts_wrong')
        with self.assertRaises(bgdelivery.DeliveryError):
            a.install(CERT)
        with self.assertRaises(bgdelivery.DeliveryError):
            a.read_pubkey()
        self.assertFalse(os.path.exists(self.cert))

    def test_a_bad_certificate_never_opens_a_connection(self):
        a = self.adapter()
        calls = []
        real = a.run
        a.run = lambda *x, **k: (calls.append(x), real(*x, **k))[1]
        with self.assertRaises(bgdelivery.DeliveryError):
            a.install('rm -rf / ; echo')
        self.assertEqual(calls, [])

    def test_the_command_line_is_fixed_and_quoted(self):
        a = self.adapter()
        seen = []
        a.run = lambda argv, timeout=60, input=None: (seen.append(argv), (0, PUB))[1]
        a.read_pubkey()
        self.assertEqual(seen[0][-1], 'cat ' + self.pub)
        self.assertIn('StrictHostKeyChecking=yes', seen[0])
        self.assertIn('BatchMode=yes', seen[0])
        self.assertIn('IdentitiesOnly=yes', seen[0])


if __name__ == '__main__':
    unittest.main()
