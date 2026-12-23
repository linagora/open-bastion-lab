"""The services a lab declares, brought up beside its machines.

`[services]` in the lab's config.toml says what runs on the hypervisor: the
portal, the OpenBao the portal signs through, the repository the hosts install
from. This module turns that declaration into `docker compose` invocations, so
a human's `ob-lab up` and the suite's session bring up the same lab.

Nothing here is privileged: the lab CA must be trusted in the host's store and
the libvirt `default` pool defined, both once, by the operator.

"""

from dataclasses import dataclass
import logging
import os
import subprocess
from pathlib import Path

from open_bastion_lab.config import Config

LOGGER = logging.getLogger(__name__)

PORTAL_COMPOSE = "llng/docker-compose.yml"
BENCH_COMPOSE = "openbao-ha/docker-compose.yml"
BENCH_ENTRYPOINT = "openbao-ha/up.sh"
BENCH_TEARDOWN = "openbao-ha/down.sh"
# The profile the portal's own OpenBao container hides behind.
DEV_PROFILE = "openbao"


@dataclass
class Services:
    """The lab's `[services]`, as commands on the hypervisor."""

    config: Config

    @property
    def examples(self) -> Path:
        return Path(self.config.examples).expanduser().resolve()

    def __post_init__(self) -> None:
        if not self.examples.is_dir():
            raise RuntimeError(
                f"no examples directory at {self.examples}: set `examples` in the"
                " user configuration or pass --examples"
            )

    def compose_files(self, override: Path | None = None) -> list[str]:
        """The files of the project, in the order compose resolves paths in."""
        files = ["-f", str(self.examples / PORTAL_COMPOSE)]
        if self.config.services.bench:
            files += ["-f", str(self.examples / BENCH_COMPOSE)]
        if override is not None:
            files += ["-f", str(override)]
        return files

    def profiles(self) -> list[str]:
        if self.config.services.signing == "dev":
            return ["--profile", DEV_PROFILE]
        return []

    def compose(self, *args: str, override: Path | None = None) -> int:
        """Run compose against the project the files declare.

        The project is named by the first file (`name:`), so nothing here
        passes one: the containers and volumes carry the lab's own name.

        """
        argv = ["docker", "compose", *self.compose_files(override)]
        argv += [*self.profiles(), *args]
        LOGGER.debug("Running %s", " ".join(argv))
        return subprocess.call(argv, cwd=self.examples)

    def up(self, override: Path | None = None) -> int:
        """Bring the declared services up, and wait for them to answer."""
        if not self.config.services.portal:
            LOGGER.info("Lab %s declares no services", self.config.fleet)
            return 0
        if self.config.services.bench:
            # The bench's entry point issues the leaf certificates the nodes
            # mount, then waits for the provisioner to have unsealed them.
            return subprocess.call([str(self.examples / BENCH_ENTRYPOINT)])
        return self.compose("up", "-d", "--wait", override=override)

    def down(self, override: Path | None = None) -> int:
        """Free the project the declared services live in.

        The compose project is one whatever the lab: naming the bench's file is
        what lets `down` remove a service started behind a profile too. So this
        frees the portal and the bench, and says so.

        """
        if not self.config.services.portal:
            return 0
        print(f"Freeing the compose project of {self.config.fleet}", flush=True)
        files = ["-f", str(self.examples / PORTAL_COMPOSE)]
        if (self.examples / BENCH_COMPOSE).is_file():
            files += ["-f", str(self.examples / BENCH_COMPOSE)]
        if override is not None:
            files += ["-f", str(override)]
        argv = ["docker", "compose", *files]
        argv += ["--profile", DEV_PROFILE, "down", "-v"]
        return subprocess.call(argv, cwd=self.examples)

    def start(self, override: Path | None = None) -> int:
        """Start the containers again, as `down` left them on disk."""
        if not self.config.services.portal:
            return 0
        return self.compose("start", override=override)

    def stop(self, override: Path | None = None) -> int:
        """Stop the containers, keeping them: `start` brings them back."""
        if not self.config.services.portal:
            return 0
        return self.compose("stop", override=override)

    def status(self, override: Path | None = None) -> int:
        if not self.config.services.portal:
            print("Containers: none (the lab declares no services)", flush=True)
            return 0
        print("Containers:", flush=True)
        return self.compose("ps", "--format", "table", override=override)
