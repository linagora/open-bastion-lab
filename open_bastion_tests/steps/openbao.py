"""Steps of the portal signing its certificates through OpenBao.

Two labs answer here. `dev` is the in-memory OpenBao of the portal's compose
project, where the CA key is imported; `ha` is the auditor's bench, where the
CA is generated inside a three-node cluster and the portal reaches it through
a load balancer over TLS. The lab's declaration says which one (OBLAB), and a
test whose declaration it does not meet never reaches these steps.
"""

from pathlib import Path

import json
import logging
import re
import subprocess

import pytest
from pytest_bdd import given, parsers, then, when

from open_bastion_tests.support import command
from open_bastion_tests.support.fleet import Fleet, data
from open_bastion_tests.support.llng import Llng
from open_bastion_tests.support.openbao import (
    HA_CA_FILE,
    HA_NODES,
    HA_SECRET_ID_PATH,
    ROLE,
    SECRET_ID_PATH,
    HaOpenBao,
    OpenBao,
    ca_private_key_of,
    https_portal_configuration,
    portal_configuration,
    signing,
)

LOGGER = logging.getLogger(__name__)

# Where the portal reaches the dev OpenBao: both are services of the same
# compose project, so the name resolves inside the network and never leaves it.
OPENBAO_URL = "http://openbao:8200"

SSHCA_PATH = "/usr/share/perl5/Lemonldap/NG/Portal/Plugins/SSHCA.pm"

# An OpenBao-signed certificate's key ID ends with a random nonce: OpenBao
# chooses the serial, so the plugin cannot put it there as it does locally.
OPENBAO_KEY_ID = re.compile(r"@llng-\d+-[0-9a-f]{16}\Z")

FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/=]+")

# The address a guest reaches the host by, on libvirt's default network.
LAB_BRIDGE = "192.168.122.1"


def _bench(openbao: OpenBao | HaOpenBao) -> HaOpenBao:
    """The auditor's bench, or a failure that says how to ask for it."""
    if not isinstance(openbao, HaOpenBao):
        pytest.fail(
            "this step is about the auditor's bench: run the suite with "
            "OBLAB=two-backends-llng-openbao-ha",
            pytrace=False,
        )
    return openbao


def _answer_of(name: str, scenario_dir: Path) -> dict[str, object]:
    return json.loads((scenario_dir / "llng" / f"sign-{name}.json").read_text())


@given("the portal signs its certificates with OpenBao")
def portal_signs_with_openbao(
    llng: Llng, openbao: OpenBao | HaOpenBao, module_dir: Path
) -> None:
    """Point the portal at OpenBao, with the CA the signer really holds.

    The plugin that knows the signer has to be the one the portal runs: the
    image ships a released copy, so the feature only tests something when
    OBLAB_PLUGINS mounts the tree under test. Saying which of the two is
    installed is cheaper than a scenario failing on an unknown attribute.

    The bench generates its CA inside OpenBao and never imports one, so the
    configuration is given the public half the cluster serves. Its vhosts are
    also told that the load balancer terminated TLS: without that, the portal
    answers every POST with a redirect to the URL it thinks it was called on.

    """
    source = llng.config_file
    if source is None:
        pytest.fail("no LLNG configuration was imported to take the CA key from")

    if "canSign" not in llng.read_file(SSHCA_PATH):
        pytest.fail(
            f"{SSHCA_PATH} is the released plugin, which has no OpenBao signer: "
            f"run the suite with OBLAB_PLUGINS=<open-bastion>/llng/plugins",
            pytrace=False,
        )

    if isinstance(openbao, HaOpenBao):
        credentials = openbao.provision(ca_source="generated")
        llng.trust_the_proxy()
        over_tls = https_portal_configuration(
            source,
            module_dir / "llng" / "lmConf-https.json",
            portal_url=llng.portal_url,
        )
        target = portal_configuration(
            over_tls,
            module_dir / "llng" / "lmConf-openbao.json",
            credentials=credentials,
            url=f"https://{openbao.lb_address()}:8200",
            ca_source="generated",
            public_key=openbao.ca_public_key(),
            ca_file=HA_CA_FILE,
            secret_id_file=HA_SECRET_ID_PATH,
        )
    else:
        credentials = openbao.provision(ca_private_key_of(source))
        llng.store_secret(SECRET_ID_PATH, credentials.secret_id)
        target = portal_configuration(
            source,
            module_dir / "llng" / "lmConf-openbao.json",
            credentials=credentials,
            url=OPENBAO_URL,
        )
    llng.restore(target)


@given("OpenBao is unavailable")
def openbao_is_unavailable(openbao_paused: None) -> None:
    """OpenBao answers nothing for the rest of the scenario.

    The pausing fixture resumes it afterwards, whatever the scenario did:
    the next one signs again with the AppRole this one left untouched.

    """


@given("the fleet resolves the portal by its bench name")
def fleet_resolves_the_portal(fleet: Fleet) -> None:
    """Give every guest the bench's portal name, at the host's bridge address.

    The dev portal answers a name the lab's network already resolves; the
    bench's name is not in the libvirt network, and a guest fetches the
    metadata, the CA and the KRL from it while the play runs.

    """
    if signing() != "ha":
        LOGGER.info("The dev portal answers a name the guests already resolve")
        return
    for machine in fleet.machines():
        result = fleet.run_as_root(
            machine,
            f"grep -q '^{LAB_BRIDGE} portal.ob.home.arpa$' /etc/hosts || "
            f"echo '{LAB_BRIDGE} portal.ob.home.arpa' >> /etc/hosts",
        )
        if not result.succeeded:
            pytest.fail(
                f"{machine.name} cannot resolve portal.ob.home.arpa: {result.stderr}",
                pytrace=False,
            )


@given("the fleet trusts the bench's CA")
def fleet_trusts_the_bench_ca(fleet: Fleet) -> None:
    """Install the lab CA on every guest, as the bench's one trust anchor.

    `ob-enroll` and `ob-krl-refresh` verify the portal's certificate, and the
    portal is the bench's HTTPS frontend: the CA is the same file the host was
    told to trust once (pki/README.md).

    """
    if signing() != "ha":
        LOGGER.info("The dev portal is reached in clear: there is no CA to trust")
        return
    certificate = data("openbao-ha/pki/lab-ca.crt").read_text()
    script = (
        "install -d -m 0755 /usr/local/share/ca-certificates && "
        "cat > /usr/local/share/ca-certificates/open-bastion-lab.crt <<'EOF'\n"
        f"{certificate}"
        "EOF\n"
        "update-ca-certificates >/dev/null 2>&1\n"
    )
    for machine in fleet.machines():
        result = fleet.run_as_root(machine, script)
        if not result.succeeded:
            pytest.fail(
                f"cannot install the lab CA on {machine.name}: {result.stderr}",
                pytrace=False,
            )


@given("the OpenBao cluster is running")
def openbao_cluster_is_running(openbao: OpenBao | HaOpenBao) -> None:
    """The OpenBao the feature signs through answers, whatever the backend.

    The fixture started it; this says so in the scenario, and a bench that is
    only half up fails here rather than at the first signature.

    """
    if isinstance(openbao, HaOpenBao):
        openbao.wait_for_cluster()
        return
    result = openbao.bao("status")
    if result.returncode not in (0, 2):
        pytest.fail(f"the dev OpenBao does not answer: {result.stderr}", pytrace=False)


@then("the OpenBao cluster answers unsealed on its three nodes")
def cluster_unsealed(openbao: OpenBao | HaOpenBao) -> None:
    bench = _bench(openbao)
    for node in HA_NODES:
        status = bench.status(node)
        if status.get("sealed") is not False:
            pytest.fail(f"{node} is sealed: {status}", pytrace=False)
        LOGGER.info("%s is unsealed (%s)", node, status.get("leader_address"))


@when("the leader of the OpenBao cluster is stopped")
def stop_the_leader(
    openbao: OpenBao | HaOpenBao,
    bench_notes: dict[str, object],
    stopped_leader: None,
) -> None:
    """Stop the node that holds the leader's lock, and leave it stopped.

    The load balancer keeps the one address clients dial; the fixture starts
    the node again when the scenario is over.

    """
    bench = _bench(openbao)
    node = bench.leader()
    bench_notes["stopped_node"] = node
    bench.stop_node(node)
    LOGGER.info("Stopped %s, the leader of the bench", node)


@then("the OpenBao cluster has elected a new leader")
def cluster_elected_a_new_leader(
    openbao: OpenBao | HaOpenBao, bench_notes: dict[str, object]
) -> None:
    bench = _bench(openbao)
    previous = str(bench_notes["stopped_node"])
    leader = bench.wait_for_leader(previous)
    bench.wait_for_load_balancer()
    LOGGER.info("%s leads the cluster now", leader)


@when(parsers.re(r'the OpenBao node "(?P<node>[^"]+)" is restarted'))
def restart_a_node(node: str, openbao: OpenBao | HaOpenBao) -> None:
    _bench(openbao).restart_node(node)


@then(
    parsers.re(r'the OpenBao node "(?P<node>[^"]+)" is unsealed without an unseal key')
)
def node_unsealed_itself(node: str, openbao: OpenBao | HaOpenBao) -> None:
    """A restarted node comes back unsealed, with nobody's share.

    The static seal is what unsealed it: the node reports it, and no unseal
    key was ever asked for.

    """
    status = _bench(openbao).status(node)
    if status.get("sealed") is not False:
        pytest.fail(f"{node} came back sealed: {status}", pytrace=False)
    if status.get("type") != "static":
        pytest.fail(
            f"{node} unsealed with the {status.get('type')!r} seal, not the "
            f"static one the bench gives it",
            pytrace=False,
        )


@then("the CA cannot be exported from OpenBao")
def ca_cannot_be_exported(openbao: OpenBao | HaOpenBao) -> None:
    """The CA private key is not readable, not even with the root token."""
    bench = _bench(openbao)
    result = bench.bao(
        "read", "-format=json", "ssh/config/ca", token=bench.root_token()
    )
    if result.returncode != 0:
        pytest.fail(
            f"the root token cannot read the CA: {result.stderr}", pytrace=False
        )
    answer = json.loads(result.stdout)
    data = answer.get("data") if isinstance(answer.get("data"), dict) else answer
    if "private_key" in data:
        pytest.fail(
            "OpenBao answered the CA's private key: the claim under audit is "
            "that it cannot leave the cluster",
            pytrace=False,
        )
    if "public_key" not in data:
        pytest.fail(f"the CA read answered no public key: {answer}", pytrace=False)


@then("the portal's AppRole is refused on another role")
def approle_refused_on_another_role(
    openbao: OpenBao | HaOpenBao, tmp_path: Path
) -> None:
    """A real signing request, on a role the policy does not name.

    The key is a real one: a policy that let the request through would answer
    a certificate, so the scenario cannot pass on a malformed body.

    """
    bench = _bench(openbao)
    key = tmp_path / "approle-probe"
    command.run(
        [
            command.which("ssh-keygen"),
            "-q",
            "-t",
            "ed25519",
            "-N",
            "",
            "-f",
            str(key),
        ]
    )
    public = (tmp_path / "approle-probe.pub").read_text().strip()
    _refused(
        bench.bao(
            "write",
            "ssh/sign/another-role",
            f"public_key={public}",
            "valid_principals=dwho",
            token=bench.approle_token(),
        ),
        "another role",
    )


@then("the portal's AppRole is refused on the CA")
def approle_refused_on_the_ca(openbao: OpenBao | HaOpenBao) -> None:
    bench = _bench(openbao)
    _refused(bench.bao("read", "ssh/config/ca", token=bench.approle_token()), "the CA")


def _refused(result: subprocess.CompletedProcess[str], what: str) -> None:
    text = (result.stdout + result.stderr).lower()
    if result.returncode == 0 or "permission denied" not in text:
        pytest.fail(
            f"the portal's AppRole was not refused on {what}: "
            f"returned {result.returncode}, {result.stdout}{result.stderr}",
            pytrace=False,
        )


@given("the administrator notes the OpenBao audit log")
def note_the_audit_log(
    openbao: OpenBao | HaOpenBao, bench_notes: dict[str, object]
) -> None:
    signatures = _bench(openbao).audit_signatures(ROLE)
    bench_notes["signatures"] = signatures
    LOGGER.info("The audit device holds %s signatures so far", signatures)


@then("the OpenBao audit log holds one more signature")
def one_more_signature(
    openbao: OpenBao | HaOpenBao, bench_notes: dict[str, object]
) -> None:
    bench = _bench(openbao)
    before = int(str(bench_notes["signatures"]))
    after = bench.audit_signatures(ROLE)
    if after != before + 1:
        pytest.fail(
            f"The audit device holds {after} signatures, not the {before + 1} "
            f"one signature should have added",
            pytrace=False,
        )


@given("the administrator rotates the OpenBao seal key")
def rotate_the_seal_key(openbao: OpenBao | HaOpenBao) -> None:
    """Rotate the static seal key, restarting the nodes one at a time."""
    bench = _bench(openbao)
    bench.rotate_seal()
    bench.wait_for_cluster()


@given(parsers.re(r'the portal serves its manager at "(?P<name>[^"]+)"'))
def serve_the_manager(name: str, llng: Llng) -> None:
    """Have the manager vhost answer the bench's name.

    The image's vhosts are fixed to `*.example.com`, and nginx answers an
    unknown Host with its default server, which is the portal: without this,
    the manager's name would show the portal.

    """
    if signing() != "ha":
        LOGGER.info("The dev portal already answers its manager on its own name")
        return
    llng.serve_manager(name)


@then(parsers.re(r'the portal\'s manager answers at "(?P<name>[^"]+)"'))
def manager_answers(name: str, llng: Llng) -> None:
    """The manager vhost answers, and logs in through the bench's portal."""
    location = llng.redirect(f"https://{name}/")
    if location is None:
        pytest.fail(
            f"{name} answered its own page: that is the portal vhost, not the "
            f"manager",
            pytrace=False,
        )
    if not location.startswith(f"{llng.portal_url}/"):
        pytest.fail(
            f"{name} sends the client to {location}, not to the portal at "
            f"{llng.portal_url}/",
            pytrace=False,
        )
    LOGGER.info("The manager answers at %s and defers to %s", name, location)


@then(parsers.re(r'the session cookie of "(?P<user>[^"]+)" carries "Secure"'))
def session_cookie_is_secure(user: str, llng: Llng) -> None:
    session = llng.session(user)
    if session is None:
        pytest.fail(f"{user} has no session on the portal", pytrace=False)
    if not session.secure:
        pytest.fail(
            f"The session cookie of {user} is not marked Secure: the portal is "
            f"served over TLS, so a browser would send it in clear",
            pytrace=False,
        )


@then(parsers.re(r'the certificate of "(?P<name>[^"]+)" was signed by OpenBao'))
def certificate_signed_by_openbao(name: str, scenario_dir: Path) -> None:
    """The portal answered with a certificate the OpenBao signer produced.

    The key ID is what tells the two signers apart: the local one ends with
    the zero-padded serial, OpenBao's with the nonce that replaces the serial
    it cannot know before signing. The serial itself is a decimal string with
    both.

    """
    answer = _answer_of(name, scenario_dir)
    serial = answer.get("serial")
    if not isinstance(serial, str):
        pytest.fail(
            f"The portal answered serial={serial!r}, not the decimal string "
            f"the endpoint documents for both signers",
            pytrace=False,
        )

    key_id = str(answer.get("key_id", ""))
    if not OPENBAO_KEY_ID.search(key_id):
        pytest.fail(
            f"The certificate's key ID is {key_id!r}, which is not the "
            f"<user>@llng-<timestamp>-<nonce> an OpenBao signature carries",
            pytrace=False,
        )
    LOGGER.info("OpenBao signed the certificate of %s, serial %s", name, serial)


@then(
    parsers.re(
        r'the certificate of "(?P<name>[^"]+)" was signed by the CA OpenBao holds'
    )
)
def certificate_signed_by_the_bench_ca(
    name: str, scenario_dir: Path, openbao: OpenBao | HaOpenBao
) -> None:
    """The certificate's issuer is the CA the cluster generated itself."""
    bench = _bench(openbao)
    answer = _answer_of(name, scenario_dir)
    certificate = answer.get("certificate")
    if not isinstance(certificate, str):
        pytest.fail(
            f"The portal gave no certificate for {name}: {answer}", pytrace=False
        )

    directory = scenario_dir / "llng"
    certificate_file = directory / f"{name}-cert.pub"
    ca_file = directory / "openbao-ca.pub"
    certificate_file.write_text(certificate.strip() + "\n")
    ca_file.write_text(bench.ca_public_key_line().strip() + "\n")

    issuer = command.run([command.which("ssh-keygen"), "-Lf", str(certificate_file)])
    known = command.run([command.which("ssh-keygen"), "-lf", str(ca_file)])
    expected = FINGERPRINT.search(known.stdout)
    signing = re.search(r"Signing CA:.*?(SHA256:[A-Za-z0-9+/=]+)", issuer.stdout)
    if expected is None or signing is None:
        pytest.fail(
            f"cannot compare the issuer: {issuer.stdout}{known.stdout}{issuer.stderr}",
            pytrace=False,
        )
    if signing.group(1) != expected.group(0):
        pytest.fail(
            f"{name}'s certificate was signed by {signing.group(1)}, not by the "
            f"CA OpenBao holds ({expected.group(0)})",
            pytrace=False,
        )
    LOGGER.info("%s's certificate carries the CA of the bench", name)
