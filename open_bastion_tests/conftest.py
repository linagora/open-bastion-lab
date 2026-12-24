"""Fixtures of the open-bastion functional tests.

The tests take the lab over: they create the fleets, snapshot them, and
delete them at the end. Bringing a fleet up and deploying open-bastion on it
takes minutes, so a fleet is created once, restored at the start of each
feature, and what a feature builds or deploys is kept for its scenarios:
the Background runs again before each of them. What the scenarios then do to
the machines, signing a key and opening a session, is cheap and does not
decide what the next scenario sees.

A feature says what it runs — which fleet, which portal configuration, which
ob-builder artefact — in its own text, and the steps act on what it says.

What a failing scenario produced is left in a working directory whose path is
printed in the header of the run, and which is kept when the run fails. The
fleet and the portal are kept as well, and the end of the run tells how to
free them: the state a failure came from is what one wants to look at.

"""

from collections.abc import Callable, Iterator
from pathlib import Path

import json
import logging
import os
import pytest
import re
import shutil
import tempfile
import urllib.error
import urllib.request

from open_bastion_tests.support import command
from open_bastion_tests.support.lab import Lab, Labs, data
from open_bastion_tests.support.infrastructure import (
    describe,
    facets,
    lab,
    needs_of,
    unmet,
)
from open_bastion_tests.support.llng import ADMIN_USER, Llng, Session
from open_bastion_tests.support.deployment import (
    Administrator,
    LOCAL,
    apt_repository_url,
    apt_source,
    warn_if_the_builder_differs,
)
from open_bastion_tests.support.openbao import (
    HA,
    HA_PORTAL_URL,
    HaOpenBao,
    OpenBao,
    issue_the_leaves,
    signing,
)
from open_bastion_tests.support.ssh import ServiceAccount, User

MAINTAINER_KEY_NAME = "id_ob_tests_maintainer"

PACKAGES_INDEX = "Packages"
PACKAGES_PACKAGE = "Package: open-bastion"
PACKAGES_TIMEOUT = 10.0

# The plugin files a feature may need to run unreleased code, and where the
# image installs them. One line per file: a directory mount over
# Portal/Plugins would hide LLNG's own modules. The manager overrides come
# along because they are what declares a plugin's settings: a configuration
# attribute no override declares is dropped when the configuration is
# imported, and the plugin then starts without it.
PLUGIN_MOUNTS = (
    (
        "ssh-ca/lib/Lemonldap/NG/Portal/Plugins/SSHCA.pm",
        "/usr/share/perl5/Lemonldap/NG/Portal/Plugins/SSHCA.pm",
    ),
    (
        "ssh-ca/manager-overrides/ssh-ca.json",
        "/etc/lemonldap-ng/manager-overrides.d/ssh-ca.json",
    ),
    (
        "pam-access/lib/Lemonldap/NG/Portal/Plugins/PamAccess.pm",
        "/usr/share/perl5/Lemonldap/NG/Portal/Plugins/PamAccess.pm",
    ),
    (
        "pam-access/manager-overrides/pam-access.json",
        "/etc/lemonldap-ng/manager-overrides.d/pam-access.json",
    ),
)

LOGGER = logging.getLogger(__name__)

WORK_DIR_KEY = pytest.StashKey[Path]()
KEPT_LAB_KEY = pytest.StashKey[list[str]]()


def _slug(name: str) -> str:
    return re.sub(r"[^\w.]+", "-", name).strip("-")


def _keep_lab(request: pytest.FixtureRequest, cleanup: str) -> None:
    """Leave what the run created in place, and record how to free it."""
    LOGGER.info("Leaving the lab up: free it with `%s`", cleanup)
    request.config.stash.setdefault(KEPT_LAB_KEY, []).append(cleanup)


def pytest_configure(config: pytest.Config) -> None:
    config.stash[WORK_DIR_KEY] = Path(tempfile.mkdtemp(prefix="ob-lab-tests-"))


def pytest_report_header(config: pytest.Config) -> str:
    return f"artifacts: {config.stash[WORK_DIR_KEY]}"


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Skip the tests the selected lab does not serve, before anything runs.

    A test declares what it needs with ``@pytest.mark.lab(...)``; a test whose
    needs the lab does not meet is skipped here, so no fixture has provisioned
    a machine or a container for it. OBLAB is mandatory: a suite run against a
    lab nobody chose would skip and fail for reasons its header cannot explain.

    """
    try:
        selected = lab()
    except RuntimeError as error:
        pytest.exit(str(error), returncode=2)

    have = facets()
    for item in items:
        needs = needs_of(*(marker.kwargs for marker in item.iter_markers("lab")))
        missing = unmet(needs, have)
        if missing:
            item.add_marker(
                pytest.mark.skip(
                    reason=f"OBLAB={selected} offers no {describe(missing)}",
                )
            )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    work_dir = session.config.stash[WORK_DIR_KEY]
    if exitstatus == pytest.ExitCode.OK:
        shutil.rmtree(work_dir, ignore_errors=True)
    else:
        print(f"\nArtifacts of the run kept in {work_dir}")
        kept = session.config.stash.get(KEPT_LAB_KEY, [])
        if kept:
            print("The lab was left running; free it with:")
            for cleanup in dict.fromkeys(kept):
                print(f"  {cleanup}")


@pytest.fixture(scope="session")
def work_dir(request: pytest.FixtureRequest) -> Path:
    return request.config.stash[WORK_DIR_KEY]


@pytest.fixture(scope="module")
def module_dir(request: pytest.FixtureRequest, work_dir: Path) -> Path:
    """Where everything built for a feature is written."""
    path = work_dir / _slug(request.node.name.removesuffix(".py"))
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def scenario_dir(request: pytest.FixtureRequest, module_dir: Path) -> Path:
    """Where everything a single scenario produces is written."""
    path = module_dir / _slug(request.node.name)
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture(scope="session")
def packages_server() -> None:
    """The repository the fleet installs open-bastion from answers.

    It is the lab's, not the tests': a session that starts without it
    spends minutes creating the fleet and dies in the middle of the play,
    with ansible reporting the output of a failing apt task. Asking for
    the index at the address the machines are given fails in a second
    instead, and says what is missing. See "Build dev packages and serve
    locally" in README.md.

    """
    url = apt_repository_url()
    if apt_source() == LOCAL:
        index = f"{url}/{PACKAGES_INDEX}"
        try:
            with urllib.request.urlopen(index, timeout=PACKAGES_TIMEOUT) as response:
                body = response.read().decode(errors="replace")
        except urllib.error.HTTPError as error:
            pytest.fail(
                f"The server at {url} answered {error.code} for {index}: it "
                f'serves no APT index. Regenerate it, see "Build dev packages '
                f'and serve locally" in README.md',
                pytrace=False,
            )
        except (urllib.error.URLError, OSError) as error:
            pytest.fail(
                f"No package server at {url} ({error}): the fleet installs "
                f"open-bastion from it and the tests do not start it. See "
                f'"Build dev packages and serve locally" in README.md',
                pytrace=False,
            )
        if PACKAGES_PACKAGE not in body:
            pytest.fail(
                f"The server at {url} serves an index without "
                f"{PACKAGES_PACKAGE!r}: the fleet would have nothing to install. "
                f'Republish the packages, see "Build dev packages and serve '
                f'locally" in README.md',
                pytrace=False,
            )
        LOGGER.info("The package server of the lab answers at %s", url)
    else:
        LOGGER.info("The fleet installs open-bastion from %s", url)
    warn_if_the_builder_differs()


@pytest.fixture(scope="session")
def maintainer_key(work_dir: Path) -> Path:
    """The key pair the tests reach the maintainer account of the guests with.

    The tests make their own: which keys the machine that runs them happens
    to have in its home directory is not their business.

    """
    key = work_dir / MAINTAINER_KEY_NAME
    result = command.run(
        [
            command.which("ssh-keygen"),
            "-t",
            "ed25519",
            "-N",
            "",
            "-C",
            "ob-lab-tests",
            "-f",
            str(key),
        ]
    )
    if result.returncode != 0:
        raise RuntimeError(f"Failed to generate {key}: {result.stderr}")
    LOGGER.debug("Generated %s", key)
    return key


@pytest.fixture(scope="session")
def labs(
    request: pytest.FixtureRequest, maintainer_key: Path, packages_server: None
) -> Iterator[Labs]:
    """The fleets the features name, freed at the end of the run.

    The package server is asked for first: it is what the deployment needs
    and the only prerequisite that costs nothing to check.

    """
    labs = Labs(maintainer_key)
    yield labs
    if request.session.testsfailed:
        # One verb frees everything: the selected lab borrows the fleet its
        # declaration names, and the compose project is one whatever the lab —
        # naming the *fleet* lab (`two-backends`) leaves the containers, since
        # that declaration declares no `[services]` to free.
        _keep_lab(request, f"ob-lab -l {lab()} delete")
        return
    for fleet in labs.labs.values():
        fleet.delete()


def plugin_override(work_dir: Path) -> Path | None:
    """The mounts that run unreleased plugin code in the portal, if asked for.

    OBLAB_PLUGINS names the plugins/ directory to take the code from: a PR
    worktree while a change is under test, nothing otherwise — the image's
    own copies then stand, which is what the suite runs by default.

    """
    plugins = os.environ.get("OBLAB_PLUGINS")
    if not plugins:
        return None

    root = Path(plugins).expanduser().resolve()
    mounts = []
    for relative, destination in PLUGIN_MOUNTS:
        source = root / relative
        if not source.is_file():
            pytest.fail(
                f"OBLAB_PLUGINS points at {root}, which has no {relative}",
                pytrace=False,
            )
        mounts.append(f"      - {source}:{destination}:ro")

    override = work_dir / "docker-compose.override.yml"
    override.write_text(
        "# Written by the tests: the plugin files OBLAB_PLUGINS names, mounted\n"
        "# over the copies the image installs them as.\n"
        "services:\n"
        "  llng:\n"
        "    volumes:\n" + "\n".join(mounts) + "\n"
    )
    LOGGER.info("The portal runs the plugins of %s", root)
    return override


def _llng_for_the_lab(work_dir: Path) -> Llng:
    """The portal as the selected lab serves it.

    A lab that terminates TLS at the bench's load balancer answers on its own
    names and is created with the CA every request verifies, plus the file
    that declares the bench. A lab without TLS is reached in clear, on port
    80, as it always was.

    """
    if facets()["tls"]:
        return Llng(
            data("llng/docker-compose.yml"),
            portal_url=HA_PORTAL_URL,
            override=plugin_override(work_dir),
            bench_compose_file=data("openbao-ha/docker-compose.yml"),
            ca_file=data("openbao-ha/pki/lab-ca.crt"),
        )
    return Llng(data("llng/docker-compose.yml"), override=plugin_override(work_dir))


@pytest.fixture(scope="session")
def llng(request: pytest.FixtureRequest, work_dir: Path) -> Iterator[Llng]:
    """The portal, running in its own compose project for the whole session.

    A run that failed leaves it up for inspection.

    """
    llng = _llng_for_the_lab(work_dir)
    running = llng.running()
    if running:
        pytest.fail(
            f"The LLNG compose project is already running ({', '.join(running)}): "
            f"free it with `ob-lab -l {lab()} delete`",
            pytrace=False,
        )

    if llng.bench_compose_file is not None:
        # The bench's containers mount leaf certificates that are runtime
        # artefacts, and naming its file is what puts the load balancer on 443:
        # compose cannot mount or start what does not exist.
        issue_the_leaves(llng.bench_compose_file.parent / "pki")
    llng.up()
    yield llng
    llng.save_logs(work_dir / "llng.log")
    if request.session.testsfailed:
        _keep_lab(request, f"ob-lab -l {lab()} delete")
    else:
        llng.down()


@pytest.fixture(scope="session")
def openbao(llng: Llng) -> Iterator[OpenBao | HaOpenBao]:
    """The OpenBao the feature signs through, started for the session.

    The dev lab is the in-memory service of the portal's compose project,
    behind a profile: only a feature asking for this fixture brings it up. The
    HA lab is the auditor's bench, whose three nodes and load balancer
    join the same project.

    """
    if signing() == HA:
        bench = HaOpenBao(
            compose_files=[
                llng.compose_file,
                data("openbao-ha/docker-compose.yml"),
            ],
            pki=data("openbao-ha/pki"),
            override=llng.override,
        )
        bench.up()
        yield bench
        return

    dev = OpenBao(llng.compose_file)
    dev.up()
    yield dev


@pytest.fixture
def openbao_paused(openbao: OpenBao) -> Iterator[None]:
    """Freeze OpenBao for the rest of the scenario, and resume it.

    Paused, not stopped: dev mode holds the engine and the AppRole in
    memory, and a stopped process would come back without them. A paused
    one accepts connections and never answers, which is what a portal
    worker blocking on its timeout sees.

    """
    openbao.pause()
    yield
    openbao.resume()


@pytest.fixture
def bench_notes() -> dict[str, object]:
    """What a scenario recorded from the bench, for the step that checks it."""
    return {}


@pytest.fixture
def stopped_leader(
    openbao: OpenBao | HaOpenBao, bench_notes: dict[str, object]
) -> Iterator[None]:
    """Start again whatever node a scenario stopped, when it is over.

    A scenario that kills the leader proves the cluster keeps signing while it
    is gone; the next one must find the bench whole.

    """
    yield
    node = bench_notes.pop("stopped_node", None)
    if node is not None and isinstance(openbao, HaOpenBao):
        openbao.start_node(str(node))


@pytest.fixture
def portal_down(llng: Llng) -> Iterator[None]:
    """Stop the portal for the rest of the scenario, and bring it back.

    What the machines cached is what the scenario asks about while it is
    away. The container keeps its configuration, so the next scenario finds
    the portal as the module left it.

    """
    llng.stop()
    yield
    llng.start()


@pytest.fixture(scope="module")
def administrator(module_dir: Path, maintainer_key: Path, llng: Llng) -> Administrator:
    """The administrator of a feature, holding what it built and played.

    It decides nothing: the steps name the configuration and the fleet, and
    the artefacts are built once for the feature because the Background of a
    feature runs again before each of its scenarios. The portal it builds for
    is the one the run serves, so a feature behind TLS deploys against that
    address and verifies it.

    """
    return Administrator(
        module_dir,
        maintainer_key,
        portal_url=llng.portal_url,
        verify_tls=llng.ca_file is not None,
    )


@pytest.fixture(scope="module")
def portal_sessions(llng: Llng) -> Callable[[str], Session | None]:
    """The session of a user, opened once for the feature.

    A user logs in once: the portal answers a second login, while the
    session of that user is open, with its login form rather than with a
    session, and the scenarios of a feature share the machines anyway.

    """
    return llng.session


@pytest.fixture(scope="module")
def portal_session(llng: Llng) -> Session:
    """The session the administrator approves enrolments with."""
    session = llng.session(ADMIN_USER)
    if session is None:
        pytest.fail(f"{ADMIN_USER} cannot open a session on the portal")
    return session


@pytest.fixture(scope="module")
def local_user_home(module_dir: Path) -> Path:
    """Where the keys of the accounts the portal does not know live.

    A key copied to a machine before it is configured has to outlive the
    scenario that copied it: the other scenarios of the feature use it.

    """
    home = module_dir / "ssh"
    home.mkdir(parents=True, exist_ok=True)
    return home


@pytest.fixture(scope="module")
def recorded_configurations() -> dict[str, dict[str, str | None]]:
    """What a step found on a host, for the step that compares it later."""
    return {}


@pytest.fixture(scope="module")
def copied_public_keys(
    local_user_home: Path,
) -> Callable[[str, str, Lab], User]:
    """Copy the key of a local account to a machine, once per feature.

    The copy happens while the machines still accept the password of their
    accounts, so it belongs to the state the feature starts from, and every
    scenario of the feature shares it.

    """
    copied: dict[tuple[str, str], User] = {}

    def copy(account: str, host: str, lab: Lab) -> User:
        key = (account, host)
        if key not in copied:
            user = User(name=account, home=local_user_home)
            user.ensure_key()
            lab.copy_public_key(lab.machine(host), account, user.key)
            copied[key] = user
        return copied[key]

    return copy


@pytest.fixture
def user_factory(scenario_dir: Path) -> Callable[[str], User]:
    """Users whose key and certificate land in the scenario directory."""
    home = scenario_dir / "ssh"
    home.mkdir(parents=True, exist_ok=True)

    def factory(name: str) -> User:
        return User(name=name, home=home)

    return factory


@pytest.fixture
def service_account(
    scenario_dir: Path, maintainer_key: Path
) -> Callable[[str], ServiceAccount]:
    """The accounts the deployment serves a key for, by the name it gives them.

    The key is the one the tests write into the configuration they hand to
    ob-builder: the machine serves it itself, so the account logs in
    without a session on the portal.

    """
    home = scenario_dir / "service-account"
    home.mkdir(parents=True, exist_ok=True)

    def account(name: str) -> ServiceAccount:
        return ServiceAccount(name=name, key=maintainer_key, home=home)

    return account


@pytest.fixture
def user_ssh_config(scenario_dir: Path, local_user_home: Path) -> Path:
    """The ssh configuration of the scenario.

    It reads the keys of the scenario first, then those the feature copied
    to a machine before it was configured, and it anchors the hosts the
    scenario meets in its own known_hosts. All of them by an absolute
    path: ssh expands ``~`` from the passwd database, not from ``HOME``,
    so a configuration file cannot be told to look elsewhere.

    The host key policy lives here rather than on the command line: ssh
    reads this file again for the jump host of a ProxyJump, and the options
    given to the client do not reach that connection.

    """
    scenario_keys = scenario_dir / "ssh" / ".ssh"
    copied_keys = local_user_home / ".ssh"
    # The template is written for a human deployment, where the keys are
    # `~/.ssh/id_oblab_<user>`: match those lines by shape, not by a literal
    # that has to stay in step with the example. It did not: the example
    # renamed its keys, the substitution stopped matching, and ssh fell back
    # to whatever the operator keeps in their own `~/.ssh` — a guest then
    # refused a key that was never the scenario's.
    template = data("ssh_config").read_text()
    template = re.sub(
        r"^(\s*)IdentityFile\s+.*$",
        rf'\g<1>IdentityFile "{scenario_keys}/id_%r"\n'
        rf'\g<1>IdentityFile "{copied_keys}/id_%r"',
        template,
        flags=re.MULTILINE,
    )
    template = re.sub(
        r"^(\s*)UserKnownHostsFile\s+.*$",
        rf'\g<1>UserKnownHostsFile "{scenario_keys}/known_hosts"',
        template,
        flags=re.MULTILINE,
    )
    path = scenario_dir / "ssh_config"
    path.write_text(template)
    return path
