"""The committed lab CA is constrained enough to publish.

The CA's private key sits in the repository, so the extension that bounds it
is the only thing that makes that acceptable: a verifier must refuse every
name outside home.arpa, localhost and the lab's own networks, whatever the CA
was asked to sign. These checks need no Docker and no fleet.
"""

from pathlib import Path

import datetime
import subprocess

import pytest

from open_bastion_tests.support.fleet import data

PKI = data("openbao-ha/pki")
CA_CRT = PKI / "lab-ca.crt"
CA_KEY = PKI / "lab-ca.key"
ISSUE = PKI / "issue.sh"

LEAF_DAYS = 7
CA_DAYS = 3650
# A day of slack for the two clocks that stamp a certificate's dates.
SLACK = datetime.timedelta(days=1)


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True)


def text_of(certificate: Path) -> str:
    return run("openssl", "x509", "-in", str(certificate), "-noout", "-text").stdout


def dates_of(certificate: Path) -> tuple[datetime.datetime, datetime.datetime]:
    """The validity window of a certificate, in UTC."""
    result = run("openssl", "x509", "-in", str(certificate), "-noout", "-dates")
    values = {}
    for line in result.stdout.splitlines():
        key, _, value = line.partition("=")
        values[key.strip()] = datetime.datetime.strptime(
            value.strip(), "%b %d %H:%M:%S %Y %Z"
        ).replace(tzinfo=datetime.timezone.utc)
    return values["notBefore"], values["notAfter"]


def sans_of(certificate: Path) -> set[str]:
    result = run(
        "openssl", "x509", "-in", str(certificate), "-noout", "-ext", "subjectAltName"
    )
    _, _, values = result.stdout.partition(":")
    return {value.strip() for value in values.replace("\n", ",").split(",") if value}


def test_ca_is_a_constrained_ca() -> None:
    text = text_of(CA_CRT)
    assert "CA:TRUE" in text
    assert "X509v3 Name Constraints: critical" in text
    for permitted in (
        "DNS:home.arpa",
        "DNS:localhost",
        "IP:127.0.0.1/255.255.255.255",
        "IP:192.168.122.0/255.255.255.0",
    ):
        assert permitted in text, permitted


def test_issue_writes_private_keys_private(tmp_path: Path) -> None:
    result = run(str(ISSUE), "--dir", str(tmp_path))
    assert result.returncode == 0, result.stderr

    # git carries no more than 644, so the mode of the committed CA is not what
    # keeps a key private: the scripts that write keys do, and that is what a
    # bencher can check here.
    for name in ("portal", "openbao-lb", "openbao-1", "openbao-2", "openbao-3"):
        key = tmp_path / f"{name}.key"
        assert key.stat().st_mode & 0o077 == 0, name


def test_ca_is_long_lived_and_leaves_are_short(tmp_path: Path) -> None:
    result = run(str(ISSUE), "--dir", str(tmp_path))
    assert result.returncode == 0, result.stderr

    ca_start, ca_end = dates_of(CA_CRT)
    assert abs((ca_end - ca_start) - datetime.timedelta(days=CA_DAYS)) <= SLACK

    for name in ("portal", "openbao-lb", "openbao-1", "openbao-2", "openbao-3"):
        start, end = dates_of(tmp_path / f"{name}.crt")
        assert abs((end - start) - datetime.timedelta(days=LEAF_DAYS)) <= SLACK
        assert ca_start <= start and end <= ca_end


def test_every_leaf_verifies_and_carries_the_names_the_bench_uses(
    tmp_path: Path,
) -> None:
    result = run(str(ISSUE), "--dir", str(tmp_path))
    assert result.returncode == 0, result.stderr

    expected = {
        "portal": {
            "DNS:portal.ob.home.arpa",
            "DNS:manager.ob.home.arpa",
            "DNS:localhost",
            "IP Address:127.0.0.1",
        },
        "openbao-lb": {"DNS:openbao-lb.ob.home.arpa", "DNS:localhost"},
        "openbao-1": {"DNS:openbao-1.ob.home.arpa", "DNS:localhost"},
        "openbao-2": {"DNS:openbao-2.ob.home.arpa", "DNS:localhost"},
        "openbao-3": {"DNS:openbao-3.ob.home.arpa", "DNS:localhost"},
    }
    for name, names in expected.items():
        certificate = tmp_path / f"{name}.crt"
        verify = run("openssl", "verify", "-CAfile", str(CA_CRT), str(certificate))
        assert verify.returncode == 0, verify.stdout + verify.stderr
        assert names <= sans_of(certificate), name
        # The key stays private; the combined PEM HAProxy reads is world
        # readable, because the container's worker user is not the host's.
        assert (tmp_path / f"{name}.key").stat().st_mode & 0o077 == 0
        assert (tmp_path / f"{name}.pem").stat().st_mode & 0o004


def test_the_portal_leaf_carries_the_bridge_address(tmp_path: Path) -> None:
    result = run(str(ISSUE), "--dir", str(tmp_path), "portal")
    assert result.returncode == 0, result.stderr
    assert "IP Address:192.168.122.1" in sans_of(tmp_path / "portal.crt")


def test_a_name_outside_the_constraints_is_refused(tmp_path: Path) -> None:
    result = run(str(ISSUE), "--dir", str(tmp_path), "example.com")
    assert result.returncode != 0
    assert "outside the CA's name constraints" in result.stderr
    assert not (tmp_path / "example.com.crt").exists()


def test_the_ca_cannot_vouch_for_a_real_name(tmp_path: Path) -> None:
    """Even signed by hand, a leaf for example.com does not verify."""
    key = tmp_path / "real.key"
    csr = tmp_path / "real.csr"
    ext = tmp_path / "real.ext"
    certificate = tmp_path / "real.crt"
    run(
        "openssl",
        "genpkey",
        "-algorithm",
        "EC",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-out",
        str(key),
    )
    run(
        "openssl",
        "req",
        "-new",
        "-key",
        str(key),
        "-subj",
        "/CN=example.com",
        "-out",
        str(csr),
    )
    ext.write_text(
        "basicConstraints=critical,CA:FALSE\n"
        "extendedKeyUsage=serverAuth\n"
        "subjectAltName=DNS:example.com\n"
    )
    sign = run(
        "openssl",
        "x509",
        "-req",
        "-in",
        str(csr),
        "-CA",
        str(CA_CRT),
        "-CAkey",
        str(CA_KEY),
        "-CAcreateserial",
        "-days",
        "7",
        "-extfile",
        str(ext),
        "-out",
        str(certificate),
    )
    assert sign.returncode == 0, sign.stderr
    verify = run("openssl", "verify", "-CAfile", str(CA_CRT), str(certificate))
    assert verify.returncode != 0
    assert "permitted subtree violation" in verify.stdout + verify.stderr


def test_the_generator_refuses_to_replace_the_anchor() -> None:
    """A second run would silently change the trust anchor of every machine."""
    result = run(str(PKI / "generate-ca.sh"))
    assert result.returncode != 0
    assert "refusing to overwrite" in result.stderr
