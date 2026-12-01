"""Steps of the portal signing its certificates through OpenBao."""

from pathlib import Path

import json
import logging
import re

import pytest
from pytest_bdd import given, parsers, then

from open_bastion_tests.support.llng import Llng
from open_bastion_tests.support.openbao import (
    SECRET_ID_PATH,
    OpenBao,
    ca_private_key_of,
    portal_configuration,
)

LOGGER = logging.getLogger(__name__)

# Where the portal reaches OpenBao: both are services of the same compose
# project, so the name resolves inside the network and never leaves it.
OPENBAO_URL = "http://openbao:8200"

SSHCA_PATH = "/usr/share/perl5/Lemonldap/NG/Portal/Plugins/SSHCA.pm"

# An OpenBao-signed certificate's key ID ends with a random nonce: OpenBao
# chooses the serial, so the plugin cannot put it there as it does locally.
OPENBAO_KEY_ID = re.compile(r"@llng-\d+-[0-9a-f]{16}\Z")


@given("the portal signs its certificates with OpenBao")
def portal_signs_with_openbao(llng: Llng, openbao: OpenBao, module_dir: Path) -> None:
    """Move the CA key into OpenBao and point the portal at it.

    The plugin that knows the signer has to be the one the portal runs: the
    image ships a released copy, so the feature only tests something when
    OB_PLUGINS mounts the tree under test. Saying which of the two is
    installed is cheaper than a scenario failing on an unknown attribute.

    """
    source = llng.config_file
    if source is None:
        pytest.fail("no LLNG configuration was imported to take the CA key from")

    if "canSign" not in llng.read_file(SSHCA_PATH):
        pytest.fail(
            f"{SSHCA_PATH} is the released plugin, which has no OpenBao signer: "
            f"run the suite with OB_PLUGINS=<open-bastion>/llng/plugins",
            pytrace=False,
        )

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


@then(parsers.re(r'the certificate of "(?P<name>[^"]+)" was signed by OpenBao'))
def certificate_signed_by_openbao(name: str, scenario_dir: Path) -> None:
    """The portal answered with a certificate the OpenBao signer produced.

    The key ID is what tells the two signers apart: the local one ends with
    the zero-padded serial, OpenBao's with the nonce that replaces the serial
    it cannot know before signing. The serial itself is a decimal string with
    both.

    """
    answer = json.loads((scenario_dir / "llng" / f"sign-{name}.json").read_text())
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
