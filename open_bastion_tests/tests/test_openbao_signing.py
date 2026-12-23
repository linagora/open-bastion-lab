"""The portal signing its certificates through OpenBao, on the fleet."""

import pytest
from pytest_bdd import scenario

# Every scenario deploys the fleet through the portal, and the certificates
# they use are minted by an OpenBao: a lab without one skips them.
pytestmark = pytest.mark.lab(portal=True, signing=("dev", "ha"))

FEATURE = "openbao_signing.feature"


@scenario(FEATURE, "An SSO user reaches the bastion and a backend through OpenBao")
def test_openbao_signed_certificates_are_accepted() -> None:
    pass


@scenario(
    FEATURE, "A revoked OpenBao certificate is refused once the list is refreshed"
)
def test_openbao_serial_is_revoked_through_the_krl() -> None:
    pass


@scenario(FEATURE, "The bastion refuses a login while the portal is unavailable")
def test_openbao_outage_refuses_the_login() -> None:
    pass
