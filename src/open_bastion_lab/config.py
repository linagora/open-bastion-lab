"""What a lab declares: its hosts, and the services they dial.

A lab is one `config.toml` under `data/labs/<name>/`. The base ones declare
`[hosts]` and nothing else; a variant names its hosts base
(`[hosts] fleet = "two-backends"`) and adds the `[services]` tables that say
what runs beside the machines. The machines themselves — their seeds, under
`data/fleet/<fleet>/` — are what the fleet name still means.
"""

from dataclasses import dataclass, field
from importlib.resources import files
from importlib.resources.abc import Traversable
from platformdirs import user_config_path, user_data_path
from typing import Any

import dataclasses
import logging
import tomllib

from open_bastion_lab.model import Role

LOGGER = logging.getLogger(__name__)

APP_NAME = "open-bastion-lab"
APP_AUTHOR = "open-bastion-lab"

CONFIG_FILENAME = "config.toml"

# The OpenBao node counts a lab may declare, and the facet each one names: no
# OpenBao at all, the portal's own dev server, the three-node cluster.
OPENBAO_NODES = {0: "none", 1: "dev", 3: "ha"}

# The roles a `[hosts]` table may name.
ROLES = {role.value for role in Role}


@dataclass
class Portal:
    """The LLNG portal the hosts dial."""

    image: str
    tls: bool = False


@dataclass
class OpenBao:
    """Where the SSH CA key lives, and how many nodes keep it."""

    nodes: int = 0

    def __post_init__(self) -> None:
        if self.nodes not in OPENBAO_NODES:
            known = ", ".join(str(n) for n in OPENBAO_NODES)
            raise ValueError(f"openbao.nodes = {self.nodes}: use one of {known}")


@dataclass
class Packages:
    """The APT repository the hosts install open-bastion from."""

    port: int = 8000


@dataclass
class Services:
    """What the hypervisor runs beside the machines."""

    portal: Portal | None = None
    openbao: OpenBao | None = None
    packages: Packages | None = None

    @property
    def tls(self) -> bool:
        return self.portal is not None and self.portal.tls

    @property
    def signing(self) -> str:
        if self.openbao is None:
            return OPENBAO_NODES[0]
        return OPENBAO_NODES[self.openbao.nodes]

    @property
    def bench(self) -> bool:
        """True when the lab serves TLS through the proxy of `examples/openbao-ha`."""
        return self.tls or self.signing == "ha"

    def facets(self) -> dict[str, Any]:
        """What a test may ask of this lab."""
        return {
            "portal": self.portal is not None,
            "tls": self.tls,
            "signing": self.signing,
            "bench": self.bench,
        }

    @classmethod
    def from_keywords(cls, raw: dict[str, Any] | None) -> "Services":
        raw = raw or {}
        portal = raw.get("portal")
        openbao = raw.get("openbao")
        packages = raw.get("packages")
        return cls(
            portal=Portal(**portal) if portal else None,
            openbao=OpenBao(**openbao) if openbao else None,
            packages=Packages(**packages) if packages else None,
        )


@dataclass
class Config:
    # The name of the lab this run is given — a directory under data/labs/.
    # Initialized through the user configuration file or the command line.
    lab: str

    # initialized through user config file
    authorized_keys: list[str] = field(default_factory=list)
    hypervisor: str = "libvirt"
    imds_host: str = "192.168.122.1"
    imds_port: int = 8001
    # Where the compose files of the examples live: the lab's services are
    # those files, so ob-lab needs their directory (the repository, or an
    # absolute path in the user configuration).
    examples: str = "examples"

    # initialized through the lab's config file
    hosts: dict[Role, list[str]] = field(default_factory=dict, init=False)
    hosts_fleet: str = ""
    services: Services = field(default_factory=Services)

    @classmethod
    def from_any_keywords(cls, **kwargs):
        names = {f.name for f in dataclasses.fields(cls)}
        config = cls(**{k: v for k, v in kwargs.items() if k in names and k != "hosts"})
        config.hosts = _hosts(kwargs.get("hosts", {}))
        config.services = Services.from_keywords(kwargs.get("services"))
        return config


def _hosts(raw: dict[str, Any]) -> dict[Role, list[str]]:
    hosts: dict[Role, list[str]] = {}
    for role, names in raw.items():
        if role not in ROLES:
            known = ", ".join(sorted(ROLES))
            raise RuntimeError(f"[hosts] {role}: use one of {known}")
        if not isinstance(names, list) or not names:
            raise RuntimeError(f"[hosts] {role}: expected a list of machine names")
        hosts[Role(role)] = names
    if not hosts:
        raise RuntimeError("[hosts] declares no machine")
    return hosts


def _raw_user_config() -> dict[str, Any]:
    path = user_config_path(APP_NAME, APP_AUTHOR) / CONFIG_FILENAME
    LOGGER.debug("Reading user configuration file %s", path)
    if not path.is_file():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def _lab_config(lab: str) -> Traversable:
    path = files("open_bastion_lab") / "data" / "labs" / lab / CONFIG_FILENAME
    if not path.is_file():
        raise RuntimeError(f"No lab with name {lab}: {path} does not exist")
    return path


def load_config(*, lab: str = "") -> Config:
    """Returns the configuration read from user and lab configuration files.

    A variant lab names the base fleet its hosts come from
    (`[hosts] fleet = "two-backends"`), so a machine is declared once. The
    reference is followed one level: a base that names another base is an
    error, not a chain to resolve.

    """

    raw = _raw_user_config()

    lab = lab or str(raw.get("lab", ""))
    if not lab:
        path = user_config_path(APP_NAME, APP_AUTHOR) / CONFIG_FILENAME
        raise RuntimeError(f"No lab named: pass --lab, or set `lab` in {path}")

    declaration = tomllib.loads(_lab_config(lab).read_text())
    hosts = declaration.get("hosts") or {}
    base = hosts.get("fleet")
    if base:
        if base == lab:
            raise RuntimeError(f"{lab}: [hosts] fleet names itself")
        base_hosts = tomllib.loads(_lab_config(base).read_text()).get("hosts") or {}
        if base_hosts.get("fleet"):
            raise RuntimeError(
                f"{lab}: [hosts] fleet = {base}, which names a base of its own:"
                " follow one level only"
            )
        declaration["hosts"] = base_hosts
        hosts = base_hosts
    if not hosts:
        raise RuntimeError(f"{lab}: no [hosts] table")

    raw["lab"] = lab
    raw.update(declaration)
    raw["hosts_fleet"] = base or lab

    config = Config.from_any_keywords(**raw)
    LOGGER.debug(
        "Lab %s: hosts from %s, services %s", lab, config.hosts_fleet, config.services
    )
    return config
