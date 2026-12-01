"""The OpenBao that holds the SSH CA private key, for sshCaSigner = openbao.

The portal signs through OpenBao's SSH secrets engine when the plugin is
configured for it; this module owns the OpenBao side: the container, the
engine, the CA key it imports, the AppRole the portal authenticates with, and
the configuration of the portal that points at them.

Everything here is what an administrator would do with `bao` and the Manager
by hand; the scenarios only ever see the result.
"""

from dataclasses import dataclass
from pathlib import Path

import json
import logging
import subprocess

from open_bastion_tests.support import command

LOGGER = logging.getLogger(__name__)

CONTAINER = "openbao"
PROFILE = "openbao"
ROOT_TOKEN = "lab-openbao"
SSH_MOUNT = "ssh"
ROLE = "llng-portal"
APPROLE_MOUNT = "approle"
POLICY = "llng-portal-ssh"

# Where the portal reads the AppRole secret_id from, inside its container.
# The file path is what the plugin's README recommends: the value never lands
# in the LLNG configuration, which every node and every backup holds.
SECRET_ID_PATH = "/etc/lemonldap-ng/openbao-secret-id"

# What `ssh-keygen -s` grants a certificate by default, so that a certificate
# signed through OpenBao carries what a locally signed one carries. The role
# also forbids the caller from asking for another extension.
DEFAULT_EXTENSIONS = {
    "permit-pty": "",
    "permit-agent-forwarding": "",
    "permit-port-forwarding": "",
    "permit-X11-forwarding": "",
    "permit-user-rc": "",
}

POLICY_HCL = f"""
path "{SSH_MOUNT}/sign/{ROLE}" {{
  capabilities = ["create", "update"]
}}
"""


@dataclass(frozen=True)
class Credentials:
    """What the portal needs to log in: an AppRole, not the root token."""

    role_id: str
    secret_id: str


@dataclass
class OpenBao:
    """The OpenBao of the portal's compose project."""

    compose_file: Path

    def _compose(
        self, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return command.run(
            ["docker", "compose", "-f", str(self.compose_file), *args], stdin=stdin
        )

    def _exec(
        self, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return self._compose("exec", "-T", CONTAINER, *args, stdin=stdin)

    def bao(
        self, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run the OpenBao CLI in its container, authenticated as root.

        The scenarios never sign with this token: it exists to provision the
        engine and the AppRole, as an operator's `bao` would.

        """
        return self._exec("bao", *args, stdin=stdin)

    def up(self) -> None:
        """Start OpenBao, if it is not already running.

        It sits behind a compose profile, so the portal's own `up` leaves it
        alone: the feature that signs through it says so, and this is how.

        """
        result = self._compose("--profile", PROFILE, "up", "-d", "--wait", CONTAINER)
        if result.returncode != 0:
            raise RuntimeError(
                f"cannot start {CONTAINER}:\n{result.stdout}\n{result.stderr}"
            )
        LOGGER.info("OpenBao is up (%s)", CONTAINER)

    def _output(self, *args: str, stdin: str | None = None) -> str:
        result = self.bao(*args, stdin=stdin)
        if result.returncode != 0:
            raise RuntimeError(
                f"bao {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"
            )
        return result.stdout.strip()

    def provision(self, ca_private_key: str) -> Credentials:
        """Give OpenBao the CA key and an AppRole limited to signing with it.

        Idempotent: the Background runs it before every scenario of the
        feature, and only the first run has anything to create.

        """
        if f"{SSH_MOUNT}/" not in self._output("secrets", "list"):
            self._output("secrets", "enable", SSH_MOUNT)

        # The engine wants both halves or neither: an empty public_key makes
        # it generate a CA of its own, which the pinned key would not match.
        self._import_ca(ca_private_key)

        # `max_ttl` must cover sshCaCertMaxValidity, and OpenBao refuses a
        # longer ttl rather than shortening it: the portal answers 503 when
        # the role is too short, which a scenario would read as an outage.
        self._output(
            "write",
            f"{SSH_MOUNT}/roles/{ROLE}",
            "-",
            stdin=json.dumps(
                {
                    "key_type": "ca",
                    "allow_user_certificates": True,
                    # LLNG computes the principals, and an empty list allows
                    # none for a CA role.
                    "allowed_users": "*",
                    # Without it the key ID becomes the token's display name,
                    # and the plugin rightly refuses the certificate.
                    "allow_user_key_ids": True,
                    "allowed_critical_options": "source-address",
                    "allowed_extensions": "",
                    "default_extensions": DEFAULT_EXTENSIONS,
                    "max_ttl": "8760h",
                    "not_before_duration": "30s",
                }
            ),
        )
        self._output("policy", "write", POLICY, "-", stdin=POLICY_HCL)

        if f"{APPROLE_MOUNT}/" not in self._output("auth", "list"):
            self._output("auth", "enable", APPROLE_MOUNT)
        self._output(
            "write",
            f"auth/{APPROLE_MOUNT}/role/{ROLE}",
            f"token_policies={POLICY}",
            "token_ttl=20m",
            "token_max_ttl=1h",
        )

        credentials = Credentials(
            role_id=self._output(
                "read", "-field=role_id", f"auth/{APPROLE_MOUNT}/role/{ROLE}/role-id"
            ),
            secret_id=self._output(
                "write",
                "-f",
                "-field=secret_id",
                f"auth/{APPROLE_MOUNT}/role/{ROLE}/secret-id",
            ),
        )
        LOGGER.info(
            "OpenBao AppRole %s provisioned (role_id %s…)",
            ROLE,
            credentials.role_id[:8],
        )
        return credentials

    def _import_ca(self, ca_private_key: str) -> None:
        """Give the SSH engine the CA key pair, both halves.

        The pinned public key of the LLNG configuration is PEM, which the
        engine cannot read; the OpenSSH form comes from `ssh-keygen -y`, fed
        the private key on stdin so nothing is written on this host.

        """
        public_key = command.run(
            [command.which("ssh-keygen"), "-y", "-f", "/dev/stdin"],
            stdin=ca_private_key,
        )
        if public_key.returncode != 0 or not public_key.stdout.strip():
            raise RuntimeError(f"cannot derive the CA public key: {public_key.stderr}")

        self._exec("sh", "-c", "umask 077; cat > /tmp/ca.key", stdin=ca_private_key)
        self._exec("sh", "-c", "cat > /tmp/ca.pub", stdin=public_key.stdout)
        try:
            self._output(
                "write",
                f"{SSH_MOUNT}/config/ca",
                "private_key=@/tmp/ca.key",
                "public_key=@/tmp/ca.pub",
            )
        finally:
            self._exec("rm", "-f", "/tmp/ca.key", "/tmp/ca.pub")
        LOGGER.info("OpenBao holds the CA key of the portal")

    def pause(self) -> None:
        """Freeze OpenBao: requests are accepted and never answered.

        A stop would lose the dev-mode process' memory, AppRole included, and
        the next scenario would sign with an identity OpenBao no longer
        knows. A paused process keeps all of it.

        """
        self._compose("pause", CONTAINER)

    def resume(self) -> None:
        self._compose("unpause", CONTAINER)


def hold_ca_key(portal_compose: Path, ca_private_key: str) -> Credentials:
    """Provision the OpenBao of a compose project with the CA key it signs with."""
    return OpenBao(portal_compose).provision(ca_private_key)


def portal_configuration(
    source: Path,
    target: Path,
    *,
    credentials: Credentials,
    url: str,
) -> Path:
    """Write a copy of an LLNG configuration that signs through OpenBao.

    The CA public key stays where it was, in `keys/<sshCaKeyRef>/keyPublic`:
    `/ssh/ca` serves it, and the KRL is built from it. The private half is
    removed, which is the point of the mode — and what makes the run prove
    the portal no longer holds it.

    """
    config = json.loads(source.read_text())
    key_ref = config.get("sshCaKeyRef")
    if not key_ref:
        raise ValueError(f"{source} names no sshCaKeyRef")

    private = config.get("keys", {}).get(key_ref, {}).pop("keyPrivate", None)
    if not private:
        raise ValueError(f"{source} holds no private key for {key_ref} to move")

    config.update(
        {
            "sshCaSigner": "openbao",
            "sshCaOpenBaoUrl": url,
            # The lab's OpenBao listens in clear, as a test bench does; the
            # plugin refuses http:// without this opt-in.
            "sshCaOpenBaoAllowHttp": 1,
            "sshCaOpenBaoMount": SSH_MOUNT,
            "sshCaOpenBaoRole": ROLE,
            "sshCaOpenBaoAppRoleMount": APPROLE_MOUNT,
            "sshCaOpenBaoRoleId": credentials.role_id,
            "sshCaOpenBaoSecretIdFile": SECRET_ID_PATH,
            "sshCaOpenBaoTimeout": 5,
        }
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(config, indent=2) + "\n")
    LOGGER.info("%s signs through OpenBao (%s)", target, url)
    return target


def ca_private_key_of(configuration: Path) -> str:
    """The CA private key an LLNG configuration holds, for OpenBao to import."""
    config = json.loads(configuration.read_text())
    key_ref = config["sshCaKeyRef"]
    return config["keys"][key_ref]["keyPrivate"]
