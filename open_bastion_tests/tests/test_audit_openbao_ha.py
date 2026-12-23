"""The auditor's OpenBao bench, asserted without a guest."""

import pytest
from pytest_bdd import scenario

from open_bastion_tests.support.openbao import HA, backend

# These scenarios assert the bench itself, so they need no guest; they still
# belong to the auditor's run (`-m audit`). On the dev backend there is no
# three-node cluster to assert, and they skip rather than fail a plain run.
pytestmark = pytest.mark.skipif(
    backend() != HA, reason="the auditor's bench runs with OB_OPENBAO=ha"
)

FEATURE = "audit_openbao_ha.feature"


@scenario(FEATURE, "The CA private key never leaves OpenBao")
def test_the_ca_private_key_never_leaves() -> None:
    pass


@scenario(FEATURE, "An SSO user gets a certificate the bench's CA signed")
def test_a_certificate_carries_the_bench_ca() -> None:
    pass


@scenario(FEATURE, "The cluster keeps signing when the leader is stopped")
def test_signing_survives_the_leader() -> None:
    pass


@scenario(FEATURE, "A restarted node unseals itself")
def test_a_restarted_node_unseals_itself() -> None:
    pass


@scenario(FEATURE, "The audit device holds one entry per signature")
def test_the_audit_device_records_every_signature() -> None:
    pass


@scenario(FEATURE, "The portal's AppRole can sign and nothing else")
def test_the_approle_is_limited_to_signing() -> None:
    pass


@scenario(FEATURE, "The seal key rotates while signing continues")
def test_the_seal_key_rotates() -> None:
    pass


@scenario(FEATURE, "The portal's session cookie is marked Secure")
def test_the_session_cookie_is_secure() -> None:
    pass


@scenario(FEATURE, "The manager answers behind the same TLS frontend")
def test_the_manager_answers_over_tls() -> None:
    pass
