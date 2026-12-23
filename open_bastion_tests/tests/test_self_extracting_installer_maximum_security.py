"""The maximum security deployment, run from the self-extracting installers."""

from pathlib import Path

import pytest
from pytest_bdd import scenario

from open_bastion_tests.support.installer import InstallerBasedDeployment

# The installers enrol the fleet against the portal, as the play does.
pytestmark = pytest.mark.lab(portal=True)

FEATURE = "self_extracting_installer_maximum_security.feature"


@pytest.fixture(scope="module")
def deployment(module_dir: Path) -> InstallerBasedDeployment:
    """What the steps of the Background did to the fleet, kept for the feature.

    The fixture holds the state and nothing else: the deployment is the
    Background, step by step, because the keys of the local accounts are
    copied to the machines before anything configures them, and each host's
    enrolment is approved while its installer waits for it.

    """
    return InstallerBasedDeployment(module_dir)


@scenario(FEATURE, "SSO users reach the bastion")
def test_bastion_access() -> None:
    pass


@scenario(FEATURE, "SSO users reach the backend through a bastion")
def test_backend_access() -> None:
    pass


@scenario(FEATURE, "Non-SSO users can't access the bastion")
def test_local_account() -> None:
    pass


@scenario(FEATURE, "Non-SSO users can't access the backend")
def test_local_account_on_backend() -> None:
    pass


@scenario(FEATURE, "An SSO user whose access to the backends is removed can't hop")
def test_backend_access_removed() -> None:
    pass


@scenario(FEATURE, "An SSO user whose access is removed can't reach the bastion")
def test_bastion_access_removed() -> None:
    pass


@scenario(FEATURE, "The backends only accept the bastion of the fleet")
def test_backends_accept_only_the_bastion() -> None:
    pass


@scenario(FEATURE, "Sudo on the bastion goes through the portal")
def test_sudo_goes_through_the_portal() -> None:
    pass


@scenario(FEATURE, "A revoked certificate is refused once the list is refreshed")
def test_revoked_certificate() -> None:
    pass


@scenario(FEATURE, "The bastion records what an SSO user does on a backend")
def test_session_recording() -> None:
    pass


@scenario(FEATURE, "The cache keeps an SSO user's access while the portal is down")
def test_cache_while_portal_down() -> None:
    pass
