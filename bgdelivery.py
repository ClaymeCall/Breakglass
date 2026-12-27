"""Delivery adapters: how the signed certificate reaches the agent, and how the relay reads the agent's public key.

All adapters implement the same four operations; the relay never knows which one it is talking to:

    read_pubkey()   -> str          the agent's SSH public key (what the certificate will be bound to)
    install(cert)   -> bool         put the certificate where the agent's ssh client reads it (atomically)
    read_cert()     -> str | None   the currently installed certificate, if any
    remove()        -> None         delete the installed certificate

  file  the relay can see the agent's files directly (shared directory, bind mount, same host)
  ssh   the relay logs in to the agent host with its own key and runs FIXED commands only (cat / write+rename / rm).
        TRUST DECISION: this gives the relay a login on the agent's machine. Use a dedicated account that can write
        nothing but the certificate path, pin the host key (known_hosts is mandatory here), and keep the key at mode 600.
  pct   Proxmox LXC: `pct exec` / `pct push` into the agent's container (needs to run as root on the Proxmox host)

Nothing from the network or from a request is ever interpolated into a command: paths come from validated configuration
and are quoted; the certificate travels on stdin or through a temporary file.
"""
import os
import re
import shlex
import stat
import subprocess
import tempfile

CERT_TEXT = re.compile(r'^ssh-ed25519-cert-v01@openssh\.com [A-Za-z0-9+/=]{100,4000}( [ -~]{0,100})?$')
PUBKEY_TEXT = re.compile(r'^ssh-ed25519 [A-Za-z0-9+/]{43,80}={0,2}( [ -~]{0,60})?$')


class DeliveryError(Exception):
    pass


def run(argv, timeout=60, input=None):
    """Default command runner: (returncode, stdout+stderr text). Never uses a shell."""
    p = subprocess.run(argv, input=input, stdin=None if input is not None else subprocess.DEVNULL,
                       capture_output=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).decode('utf-8', 'replace').strip()[:8000]


def check_cert_text(cert):
    cert = cert.strip()
    if '\n' in cert or not CERT_TEXT.match(cert):
        raise DeliveryError('not a single-line ed25519 user certificate')
    return cert


def check_pubkey_text(pub):
    pub = pub.strip()
    if '\n' in pub or not PUBKEY_TEXT.match(pub):
        raise DeliveryError('the agent key is not a single ssh-ed25519 public key')
    return pub


class FileDelivery:
    """The relay (root) reads and writes the agent's files directly. Two hazards come with that, both handled here:
    the agent may plant a FIFO/symlink where the relay expects a key (a blocking read would freeze the relay, which also
    serves end/cancel), and the agent may control the directory the certificate is written into (a swapped directory
    would redirect a write made as root). So: reads open without following links and without blocking and accept only
    regular files; writes are refused unless the certificate's directory belongs to the relay's user and is writable by
    nobody else. Put the certificate in a directory the agent cannot write (ssh `CertificateFile` can point anywhere)."""

    def __init__(self, cfg, runner=run):
        self.pub, self.cert = cfg.delivery.pubkey_path, cfg.delivery.cert_path

    @staticmethod
    def _read_regular(path, limit):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError as e:
            raise DeliveryError('cannot read %s: %s' % (path, e.strerror))
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise DeliveryError('%s is not a regular file' % path)
            return os.read(fd, limit).decode('utf-8', 'replace')
        finally:
            os.close(fd)

    def _check_cert_dir(self):
        d = os.path.dirname(self.cert)
        try:
            st = os.lstat(d)
        except OSError as e:
            raise DeliveryError('cannot use %s: %s' % (d, e.strerror))
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise DeliveryError('%s is not a plain directory' % d)
        if st.st_uid != os.geteuid() or st.st_mode & 0o022:
            raise DeliveryError('refusing to write the certificate into %s: it must belong to the relay user and be '
                                'writable by nobody else (the agent could redirect a write made as root)' % d)

    def read_pubkey(self):
        return check_pubkey_text(self._read_regular(self.pub, 4096))

    def install(self, cert):
        cert = check_cert_text(cert)
        self._check_cert_dir()
        tmp = self.cert + '.tmp'
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
            with os.fdopen(fd, 'w') as f:
                f.write(cert + '\n')
            os.chmod(tmp, 0o644)
            os.replace(tmp, self.cert)
        except OSError as e:
            raise DeliveryError('cannot write %s: %s' % (self.cert, e.strerror))
        return True

    def read_cert(self):
        try:
            return self._read_regular(self.cert, 8192).strip() or None
        except DeliveryError:
            return None

    def remove(self):
        try:
            os.unlink(self.cert)
        except OSError:
            pass


class SshDelivery:
    def __init__(self, cfg, runner=run):
        d = cfg.delivery
        self.run, self.pub, self.cert = runner, d.pubkey_path, d.cert_path
        self.base = ['ssh', '-i', d.ssh_identity, '-p', str(d.ssh_port), '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                     '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + d.ssh_known_hosts,
                     '-o', 'ConnectTimeout=10', '-o', 'LogLevel=ERROR', '%s@%s' % (d.ssh_user, d.ssh_host)]

    def _remote(self, command, input=None):
        return self.run(self.base + [command], timeout=30, input=input)

    def read_pubkey(self):
        rc, out = self._remote('cat ' + shlex.quote(self.pub))
        if rc != 0:
            raise DeliveryError('cannot read the agent key over ssh: ' + out[:200])
        return check_pubkey_text(out)

    def install(self, cert):
        cert = check_cert_text(cert)
        tmp = shlex.quote(self.cert + '.tmp')
        rc, out = self._remote('umask 022 && cat > %s && mv -f %s %s' % (tmp, tmp, shlex.quote(self.cert)),
                               input=(cert + '\n').encode())
        if rc != 0:
            raise DeliveryError('ssh install failed: ' + out[:200])
        return True

    def read_cert(self):
        rc, out = self._remote('cat ' + shlex.quote(self.cert))
        return out.strip() or None if rc == 0 else None

    def remove(self):
        self._remote('rm -f ' + shlex.quote(self.cert))


class PctDelivery:
    def __init__(self, cfg, runner=run):
        d = cfg.delivery
        self.run, self.vmid, self.pub, self.cert = runner, str(d.pct_vmid), d.pubkey_path, d.cert_path
        self.uid, self.gid = str(d.pct_uid), str(d.pct_gid)

    def read_pubkey(self):
        rc, out = self.run(['pct', 'exec', self.vmid, '--', 'cat', self.pub])
        if rc != 0:
            raise DeliveryError('cannot read the agent key: ' + out[:200])
        return check_pubkey_text(out)

    def install(self, cert):
        cert = check_cert_text(cert)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'c-cert.pub')
            with open(path, 'w') as f:
                f.write(cert + '\n')
            rc, out = self.run(['pct', 'push', self.vmid, path, self.cert, '--perms', '644', '--user', self.uid, '--group', self.gid])
        if rc != 0:
            raise DeliveryError('pct push failed: ' + out[:200])
        return True

    def read_cert(self):
        rc, out = self.run(['pct', 'exec', self.vmid, '--', 'cat', self.cert])
        return out.strip() or None if rc == 0 else None

    def remove(self):
        self.run(['pct', 'exec', self.vmid, '--', 'rm', '-f', self.cert])


ADAPTERS = {'file': FileDelivery, 'ssh': SshDelivery, 'pct': PctDelivery}


def make(cfg, runner=run):
    return ADAPTERS[cfg.delivery.type](cfg, runner)
