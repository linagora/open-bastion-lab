"""Run ob-lab commands against a fleet."""

from contextlib import asynccontextmanager
from typing import AsyncIterator

from open_bastion_lab.check import CheckCommand
from open_bastion_lab.command import Command
from open_bastion_lab.config import Config
from open_bastion_lab.create import CreateCommand
from open_bastion_lab.delete import DeleteCommand
from open_bastion_lab.machine import HypervisorProxy
from open_bastion_lab.restore import RestoreCommand
from open_bastion_lab.services import Services
from open_bastion_lab.snapshot import SnapshotCommand
from open_bastion_lab.start import StartCommand
from open_bastion_lab.stop import StopCommand
from open_bastion_lab.virt import LibvirtProxy

DEFAULT_SNAPSHOT = "lab"

# The machine commands, and the ones that take the whole lab: its machines
# and the containers its config.toml declares.
COMMANDS = [
    "check",
    "create",
    "delete",
    "down",
    "restore",
    "snapshot",
    "start",
    "status",
    "stop",
    "up",
]

# Every command but these three takes the whole lab. `create`, `snapshot` and
# `restore` are acts on machines: a machine is what is created, snapshotted and
# brought back, and the containers have volumes instead.
MACHINE_ONLY = ("create", "snapshot", "restore")

# `check` and `status` say the same thing, and `delete` and `down` do the same
# thing: what exists, in both worlds, so that `up` ends on the lines you would
# have asked for by hand, and no pair of verbs can free half a lab.
LAB_COMMANDS = tuple(command for command in COMMANDS if command not in MACHINE_ONLY)


@asynccontextmanager
async def hypervisor_proxy(config: Config) -> AsyncIterator[HypervisorProxy]:
    proxy: HypervisorProxy | None = None
    if config.hypervisor == "libvirt":
        proxy = LibvirtProxy(config)
    if proxy is None:
        raise RuntimeError(f"Unsupported hypervisor {config.hypervisor}")

    try:
        yield proxy
    finally:
        await proxy.close()


@asynccontextmanager
async def command_wrapper(
    name: str, snapshot: str = DEFAULT_SNAPSHOT
) -> AsyncIterator[Command]:
    command: Command
    if name == "check":
        command = CheckCommand()
    elif name == "create":
        command = CreateCommand()
    elif name == "delete":
        command = DeleteCommand()
    elif name == "restore":
        command = RestoreCommand(snapshot)
    elif name == "snapshot":
        command = SnapshotCommand(snapshot)
    elif name == "start":
        command = StartCommand()
    elif name == "stop":
        command = StopCommand()
    else:
        raise RuntimeError(f"Not yet implemented, {name}")
    try:
        yield command
    finally:
        await command.close()


async def _run_machines(name: str, config: Config, hypervisor: HypervisorProxy) -> int:
    async with command_wrapper(name) as command:
        return await command(config=config, hypervisor=hypervisor)


async def _report(
    config: Config, hypervisor: HypervisorProxy, services: Services
) -> int:
    """Say what exists: the machines of the fleet, then the containers."""
    machines = await _run_machines("check", config, hypervisor)
    return machines | services.status()


async def _run_lab(name: str, config: Config, hypervisor: HypervisorProxy) -> int:
    """Bring up, free, start, stop or describe machines and containers alike."""
    services = Services(config=config)
    if name in ("check", "status"):
        return await _report(config, hypervisor, services)
    if name == "up":
        status = await _run_machines("create", config, hypervisor)
        status |= await _run_machines("start", config, hypervisor)
        status |= services.up()
        return status | await _report(config, hypervisor, services)
    if name == "start":
        status = await _run_machines("start", config, hypervisor)
        return status | services.start() | await _report(config, hypervisor, services)
    if name in ("stop", "delete", "down"):
        # The containers go first: they are what the machines are deployed
        # against, and what is freed must not be what is still needed.
        action = services.down if name != "stop" else services.stop
        status = action()
        status |= await _run_machines(
            "stop" if name == "stop" else "delete", config, hypervisor
        )
        return status | await _report(config, hypervisor, services)
    raise RuntimeError(f"Not yet implemented, {name}")


async def run(name: str, config: Config, snapshot: str = DEFAULT_SNAPSHOT) -> int:
    """Run the command of the given name and return its status."""
    async with hypervisor_proxy(config) as hypervisor:
        if name in LAB_COMMANDS:
            return await _run_lab(name, config, hypervisor)
        async with command_wrapper(name, snapshot) as command:
            return await command(config=config, hypervisor=hypervisor)
