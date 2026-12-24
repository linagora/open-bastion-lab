"""The OpenBao that holds the SSH CA private key, for sshCaSigner = openbao.

The portal signs through OpenBao's SSH secrets engine when the plugin
is configured for it; this module owns the OpenBao side: the
container, the engine, the CA key it imports, the AppRole the portal
authenticates with, and the configuration of the portal that points at
them.

Everything here is what an administrator would do with `bao` and the
Manager by hand; the scenarios only ever see the result.

"""

from dataclasses import dataclass
from pathlib import Path

import json
import logging
import os
import ssl
import subprocess
import time
import urllib.error
import urllib.request

from open_bastion_tests.support import command
from open_bastion_tests.support.infrastructure import facets, lab

LOGGER = logging.getLogger(__name__)

CONTAINER = "openbao"
PROFILE = "openbao"
ROOT_TOKEN = "lab-openbao"
SSH_MOUNT = "ssh"
ROLE = "llng-portal"
APPROLE_MOUNT = "approle"
POLICY = "llng-portal-ssh"

# The two OpenBao flavours a lab may declare, and the facet each one names.
# `dev` is the in-memory service of the portal's compose project; `ha` is the
# three-node bench of examples/openbao-ha, behind a load balancer and over TLS.
# The lab's config.toml says which one a run has (see OBLAB); a feature whose
# declaration the lab does not meet is skipped before it gets this far.
DEV = "dev"
HA = "ha"
HA_NODES = ("openbao-1", "openbao-2", "openbao-3")
HA_NETWORK = "open-bastion-lab_default"
HA_PORTAL_URL = "https://portal.ob.home.arpa"
HA_MANAGER_NAME = "manager.ob.home.arpa"


def issue_the_leaves(pki: Path) -> None:
    """Issue the leaf certificates the bench's containers mount.

    Runtime artefacts, written at every start: compose cannot mount what does
    not exist, so they are issued before the project is brought up — by this
    module and by the portal's fixture alike.

    """
    leaves = command.run([str(pki / "issue.sh")])
    if leaves.returncode != 0:
        raise RuntimeError(f"cannot issue the leaves:\n{leaves.stderr}")


# Where the bench's provisioner leaves the AppRole and the CA it generated.
HA_STATE = "/state"
HA_SECRET_ID_PATH = "/run/openbao/secret-id"
HA_CA_FILE = "/etc/lemonldap-ng/lab-ca.crt"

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


def signing() -> str:
    """Which OpenBao the selected lab runs, as its declaration says."""
    where = facets()["signing"]
    if where == "none":
        raise RuntimeError(
            f"OBLAB={lab()} declares no OpenBao: this scenario signs through one"
        )
    return where


@dataclass
class HaOpenBao:
    """The auditor's bench: three Raft nodes, a load balancer, TLS, a static seal.

    It is a second compose file of the portal's project, so the LB reaches the
    portal by its service name and one `down` frees both. The provisioner
    initializes the cluster once, generates the SSH CA inside it and writes
    what the portal needs to a volume the two share.

    """

    compose_files: list[Path]
    pki: Path
    # The plugin mounts, when the run exercises unreleased code: the bench's
    # `up` names the portal's file too, and a file set that differs from the
    # one the portal was created with would recreate it without them.
    override: Path | None = None

    def _compose(
        self, *args: str, stdin: str | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[str]:
        arguments = ["docker", "compose"]
        for file in self.compose_files:
            arguments += ["-f", str(file)]
        if self.override is not None:
            arguments += ["-f", str(self.override)]
        arguments += list(args)
        result = command.run(arguments, stdin=stdin)
        if check and result.returncode != 0:
            raise RuntimeError(
                f"docker compose {' '.join(args)} failed:\n"
                f"{result.stdout}\n{result.stderr}"
            )
        return result

    def _output(self, *args: str) -> str:
        return self._compose(*args).stdout.strip()

    def up(self) -> None:
        """Issue the leaves, start the bench, and wait until it can sign.

        The leaves are runtime artefacts: they are written at every `up`, and
        the bind mounts of the nodes and the LB need them to exist before the
        containers are created. The portal's fixture issues them for the same
        reason, before it brings the project up.

        """
        issue_the_leaves(self.pki)
        self._compose("up", "-d")
        self._wait_for_provisioner()
        self.wait_for_cluster()
        LOGGER.info("The OpenBao bench is up (%s)", ", ".join(HA_NODES))

    def _wait_for_provisioner(self, timeout: float = 240.0) -> None:
        """Wait until the one-shot provisioner exits successfully."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            identifiers = self._output("ps", "-a", "-q", "provisioner").split()
            if identifiers:
                state = command.run(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        "{{.State.Status}} {{.State.ExitCode}}",
                        identifiers[0],
                    ]
                ).stdout.split()
                if state and state[0] == "exited":
                    if state[1] == "0":
                        return
                    logs = self._compose("logs", "--no-color", "provisioner")
                    raise RuntimeError(
                        f"the provisioner exited {state[1]}:\n{logs.stdout}"
                    )
            time.sleep(2)
        raise RuntimeError("the provisioner never finished")

    def status(self, node: str) -> dict[str, object]:
        """What a node answers to `bao status`."""
        result = self._compose(
            "exec", "-T", node, "bao", "status", "-format=json", check=False
        )
        if result.returncode not in (0, 2):
            raise RuntimeError(
                f"bao status of {node} returned {result.returncode}: "
                f"{result.stdout}{result.stderr}"
            )
        return json.loads(result.stdout)

    def unsealed(self, node: str) -> bool:
        status = self.status(node)
        return bool(status.get("initialized")) and not bool(status.get("sealed"))

    def wait_for_cluster(self, timeout: float = 180.0) -> None:
        """Wait until every node is initialized and unsealed."""
        deadline = time.monotonic() + timeout
        for node in HA_NODES:
            while True:
                if self.unsealed(node):
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError(f"{node} never unsealed")
                time.sleep(2)

    def provision(
        self, ca_private_key: str | None = None, *, ca_source: str = "generated"
    ) -> Credentials:
        """Answer the AppRole the provisioner created, once the CA is its own.

        The bench generates the CA inside OpenBao and never imports one, which
        is the claim under audit: a caller asking for the imported half is
        asking for a different bench.

        """
        if ca_source != "generated":
            raise ValueError(
                f"the HA bench generates its CA, not {ca_source!r}: "
                f"call provision(ca_source='generated')"
            )
        self.wait_for_cluster()
        return self.credentials()

    def root_token(self) -> str:
        """The root token the provisioner wrote, for the operator's commands."""
        return self._output("exec", "-T", "openbao-1", "cat", f"{HA_STATE}/root-token")

    def credentials(self) -> Credentials:
        """The AppRole the portal authenticates with."""
        return Credentials(
            role_id=self._output(
                "exec", "-T", "openbao-1", "cat", f"{HA_STATE}/role-id"
            ),
            secret_id=self._output(
                "exec", "-T", "openbao-1", "cat", "/secret/secret-id"
            ),
        )

    def ca_public_key_line(self) -> str:
        """The CA OpenBao generated, in the OpenSSH form `/ssh/ca` serves."""
        return self._output(
            "exec", "-T", "openbao-1", "cat", f"{HA_STATE}/ca-public-key"
        )

    def ca_public_key(self) -> str:
        """The CA OpenBao generated, in the PEM form the configuration holds.

        The plugin pins the CA public key in `keys/<ref>/keyPublic`, which is
        PEM, while OpenBao serves the OpenSSH form. The conversion is the same
        one the plugin does in the other direction.

        """
        result = command.run(
            [command.which("ssh-keygen"), "-e", "-m", "PKCS8", "-f", "/dev/stdin"],
            stdin=self.ca_public_key_line() + "\n",
        )
        if result.returncode != 0 or "BEGIN PUBLIC KEY" not in result.stdout:
            raise RuntimeError(f"cannot convert the CA public key: {result.stderr}")
        return result.stdout

    def leader(self) -> str:
        """The node that is active, as the cluster reports it.

        `bao status` names the leader's API address rather than saying
        "active": the node whose own address it is holds the leader's lock.

        """
        for node in HA_NODES:
            try:
                status = self.status(node)
            except RuntimeError:
                # A stopped node answers nothing: the leader is one of the
                # others, which is the whole point of asking each of them.
                continue
            leader = str(status.get("leader_address") or "")
            if status.get("initialized") and f"//{node}.ob.home.arpa:" in leader:
                return node
        raise RuntimeError("the cluster has no active node")

    def wait_for_leader(
        self, previous: str | None = None, timeout: float = 90.0
    ) -> str:
        """Wait until a node holds the leader's lock, other than `previous`."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                leader = self.leader()
            except RuntimeError:
                leader = None
            if leader is not None and leader != previous:
                return leader
            time.sleep(2)
        raise RuntimeError(f"the cluster never elected a leader other than {previous}")

    def wait_for_load_balancer(self, timeout: float = 90.0) -> None:
        """Wait until the LB serves a healthy node again.

        After the leader is stopped the LB keeps the dead node down until its
        health check fails, then waits for the new leader to answer: a client
        that asks in between gets a refused connection, which is not the
        property under test.

        """
        url = "https://localhost:8200/v1/sys/health"
        context = ssl.create_default_context(cafile=str(self.pki / "lab-ca.crt"))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(url, timeout=5, context=context) as answer:
                    if answer.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(2)
        raise RuntimeError("the load balancer never served a healthy node again")

    def stop_node(self, node: str) -> None:
        """Stop a node: the LB keeps the address, the cluster loses one member."""
        self._compose("stop", node)

    def start_node(self, node: str) -> None:
        """Start a node again and wait until it has unsealed itself."""
        self._compose("start", node)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                if self.unsealed(node):
                    return
            except RuntimeError:
                pass
            time.sleep(2)
        raise RuntimeError(f"{node} never unsealed after its restart")

    def restart_node(self, node: str) -> None:
        self.stop_node(node)
        self.start_node(node)

    def pause(self) -> None:
        """Freeze the whole bench: connections are accepted and never answered."""
        self._compose("pause", *HA_NODES, "openbao-lb")

    def resume(self) -> None:
        self._compose("unpause", *HA_NODES, "openbao-lb")
        self.wait_for_cluster()

    def bao(
        self, *args: str, node: str = "openbao-1", token: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Run the OpenBao CLI in a node, as the caller's token would."""
        environment = [f"BAO_TOKEN={token}"] if token is not None else []
        return self._compose(
            "exec",
            "-T",
            node,
            "env",
            *environment,
            "bao",
            *args,
            check=False,
        )

    def approle_token(self) -> str:
        """A token minted with the portal's AppRole, as the portal mints one."""
        credentials = self.credentials()
        result = self.bao(
            "write",
            "-field=token",
            "auth/approle/login",
            f"role_id={credentials.role_id}",
            f"secret_id={credentials.secret_id}",
        )
        token = result.stdout.strip()
        if result.returncode != 0 or not token:
            raise RuntimeError(f"the AppRole did not log in: {result.stderr}")
        return token

    def audit_entries(self) -> list[dict[str, object]]:
        """What the bench's audit device holds, one JSON object per line."""
        for node in HA_NODES:
            result = self._compose(
                "exec", "-T", node, "cat", "/audit/audit.log", check=False
            )
            if result.returncode == 0 and result.stdout.strip():
                return [
                    json.loads(line)
                    for line in result.stdout.splitlines()
                    if line.strip()
                ]
        raise RuntimeError("the audit log is empty or unreadable")

    def audit_signatures(self, role: str = ROLE) -> int:
        """How many signatures the audit device recorded for a role."""
        path = f"{SSH_MOUNT}/sign/{role}"
        count = 0
        for entry in self.audit_entries():
            request = entry.get("request")
            if entry.get("type") != "request" or not isinstance(request, dict):
                continue
            if request.get("path") == path:
                count += 1
        return count

    def rotate_seal(self) -> None:
        """Rotate the static seal key and restart the nodes one at a time.

        Each node restarts with the new current key and the old one as
        previous_key, so it reads what the old key wrote; the cluster stays
        available throughout, one member at a time.

        """
        self._compose(
            "run",
            "--rm",
            "--no-deps",
            "--entrypoint",
            "sh",
            "seal-init",
            "/bench/rotate-seal.sh",
        )
        for node in HA_NODES:
            self.restart_node(node)

    def portal_address(self) -> str:
        """The address the LB reaches the portal from, for trustedProxies."""
        identifier = self._output("ps", "-q", "openbao-lb")
        return command.run(
            [
                "docker",
                "inspect",
                "--format",
                f'{{{{(index .NetworkSettings.Networks "{HA_NETWORK}").IPAddress}}}}',
                identifier,
            ]
        ).stdout.strip()

    def lb_address(self) -> str:
        """The address the portal's plugin reaches the LB by, inside the network."""
        return "openbao-lb.ob.home.arpa"


def portal_configuration(
    source: Path,
    target: Path,
    *,
    credentials: Credentials,
    url: str,
    ca_source: str = "imported",
    public_key: str | None = None,
    ca_file: str | None = None,
    secret_id_file: str = SECRET_ID_PATH,
) -> Path:
    """Write a copy of an LLNG configuration that signs through OpenBao.

    The CA public key stays where it was, in `keys/<sshCaKeyRef>/keyPublic`:
    `/ssh/ca` serves it, and the KRL is built from it. The private half is
    removed, which is the point of the mode — and what makes the run prove
    the portal no longer holds it.

    With `ca_source="generated"` the public half is the one OpenBao generated,
    and the configuration is given it: the portal must pin what the signer
    holds, or every certificate it signs is refused.

    """
    config = json.loads(source.read_text())
    key_ref = config.get("sshCaKeyRef")
    if not key_ref:
        raise ValueError(f"{source} names no sshCaKeyRef")

    private = config.get("keys", {}).get(key_ref, {}).pop("keyPrivate", None)
    if not private and ca_source == "imported":
        raise ValueError(f"{source} holds no private key for {key_ref} to move")
    if ca_source == "generated":
        if not public_key:
            raise ValueError("ca_source='generated' needs the CA public key")
        config["keys"][key_ref]["keyPublic"] = public_key

    config.update(
        {
            "sshCaSigner": "openbao",
            "sshCaOpenBaoUrl": url,
            "sshCaOpenBaoMount": SSH_MOUNT,
            "sshCaOpenBaoRole": ROLE,
            "sshCaOpenBaoAppRoleMount": APPROLE_MOUNT,
            "sshCaOpenBaoRoleId": credentials.role_id,
            "sshCaOpenBaoSecretIdFile": secret_id_file,
            "sshCaOpenBaoTimeout": 5,
        }
    )
    if url.startswith("http://"):
        # The lab's dev OpenBao listens in clear, as a test bench does; the
        # plugin refuses http:// without this opt-in.
        config["sshCaOpenBaoAllowHttp"] = 1
    else:
        config.pop("sshCaOpenBaoAllowHttp", None)
    if ca_file:
        config["sshCaOpenBaoCaFile"] = ca_file

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(config, indent=2) + "\n")
    LOGGER.info("%s signs through OpenBao (%s)", target, url)
    return target


def https_portal_configuration(
    source: Path,
    target: Path,
    *,
    portal_url: str,
) -> Path:
    """Write a copy of an LLNG configuration served over TLS by a proxy.

    The portal builds absolute URLs and sets its cookie from these values, so
    they must name the address a browser dialed, not the container's.

    No proxy trust is declared here: this LLNG version has no
    `trustedProxies` attribute, and an import drops what the manager does not
    declare. The vhosts are what tell the portal that TLS ended in front of it
    (see :meth:`Llng.trust_the_proxy`).

    """
    config = json.loads(source.read_text())
    config.update(
        {
            "domain": "ob.home.arpa",
            "portal": f"{portal_url}/",
            # The issuer the portal stamps on its signed answers is this
            # attribute, not `portal`: left at the image's example value the
            # hosts refuse every answer ("unexpected issuer 'http://auth.
            # example.com'"), and neither the collection nor the heartbeat
            # can then do anything.
            "oidcServiceMetaDataIssuer": portal_url,
            "https": 1,
            "securedCookie": 1,
        }
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(config, indent=2) + "\n")
    LOGGER.info("%s is served over TLS at %s", target, portal_url)
    return target


def ca_private_key_of(configuration: Path) -> str:
    """The CA private key an LLNG configuration holds, for OpenBao to import."""
    config = json.loads(configuration.read_text())
    key_ref = config["sshCaKeyRef"]
    return config["keys"][key_ref]["keyPrivate"]
