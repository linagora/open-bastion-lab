"""The lab a session runs, and what a test may ask of it.

A lab is one `config.toml` under the lab package's data: its hosts, and the
services they dial. The session names it with `OBLAB`; a test declares what it
needs with ``@pytest.mark.lab(...)``, and a test whose needs the selected lab
does not meet is skipped when the tests are collected — before anything is
provisioned, so a skip never costs a machine or a container.
"""

from functools import cache
from importlib.resources import files
from typing import Any, Iterable, Mapping
import os

from open_bastion_lab.config import Config, load_config

VARIABLE = "OBLAB"
DATA = ("data", "labs")


def labs() -> list[str]:
    """Every lab the installed package declares."""
    root = files("open_bastion_lab")
    for part in DATA:
        root = root / part
    return sorted(
        entry.name for entry in root.iterdir() if (entry / "config.toml").is_file()
    )


def lab() -> str:
    """The lab the session runs, named by OBLAB: mandatory, no default."""
    name = os.environ.get(VARIABLE, "")
    known = ", ".join(labs())
    if not name:
        raise RuntimeError(f"{VARIABLE} is mandatory: name one of {known}")
    if name not in labs():
        raise RuntimeError(f"{VARIABLE}={name}: name one of {known}")
    return name


@cache
def config() -> Config:
    """What the selected lab declares."""
    return load_config(fleet=lab())


@cache
def facets() -> dict[str, Any]:
    """What the selected lab offers, as a test may ask it."""
    return config().services.facets()


def unmet(needs: dict[str, Any], have: dict[str, Any] | None = None) -> dict[str, Any]:
    """The facets of `needs` the lab does not offer, and what it offers instead."""
    have = facets() if have is None else have
    missing: dict[str, Any] = {}
    for facet, allowed in needs.items():
        if facet not in have:
            known = ", ".join(sorted(have))
            raise RuntimeError(f"unknown lab facet {facet!r}: use one of {known}")
        allowed_values: Iterable[Any] = (
            allowed
            if isinstance(allowed, (tuple, list, set, frozenset))
            else (allowed,)
        )
        if have[facet] not in allowed_values:
            missing[facet] = (have[facet], tuple(allowed_values))
    return missing


def needs_of(*requirements: Mapping[str, Any]) -> dict[str, Any]:
    """One declaration out of the markers a test carries."""
    needs: dict[str, Any] = {}
    for requirement in requirements:
        needs.update(requirement)
    return needs


def describe(missing: dict[str, Any]) -> str:
    parts = []
    for facet, (offered, wanted) in missing.items():
        wanted_text = " or ".join(str(value) for value in wanted)
        parts.append(f"{facet}={offered} (needs {wanted_text})")
    return ", ".join(parts)
