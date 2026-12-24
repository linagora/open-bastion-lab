"""Instance metadata service (IMDS).

Or 90% of an IMDS since it don't listen on 169.254.169.254.

"""

from collections import defaultdict
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
import logging
from pathlib import Path

from aiohttp import web
import yaml

from open_bastion_lab.config import Config
from open_bastion_lab.virt import ip_by_name, mac_by_name

LOGGER = logging.getLogger(__name__)

CLOUD_CONFIG_HEADER = "#cloud-config"

# The lab CA, relative to the examples directory a lab names: the certificate
# the host is told to trust once, and the one a guest must trust to reach the
# OpenBao HA stack that serves the portal over TLS.
CA_CERTIFICATE = Path("openbao-ha", "pki", "lab-ca.crt")
# Where Debian's update-ca-certificates reads a trust anchor from.
CA_INSTALLED = "/usr/local/share/ca-certificates/open-bastion-lab.crt"


def _is_cloud_config(content: str) -> bool:
    """Tells whether the given user-data is a cloud-config payload."""
    return content.lstrip().startswith(CLOUD_CONFIG_HEADER)


@dataclass
class SeedCollect:
    network_config: bool = False
    meta_data: bool = False
    user_data: bool = False
    vendor_data: bool = False

    def collect(self, name: str):
        if name == "network-config":
            self.network_config = True
        elif name == "meta-data":
            self.meta_data = True
        elif name == "user-data":
            self.user_data = True
        elif name == "vendor-data":
            self.vendor_data = True

    def seeded(self) -> bool:
        return all(
            [self.network_config, self.meta_data, self.user_data, self.vendor_data]
        )


class InstanceMetadataServer:
    fleet: str
    authorized_keys: list[str]
    host: str
    port: int
    app: web.Application
    _runner: web.AppRunner | None
    _seeded: defaultdict[str, SeedCollect]

    def __init__(self, config: Config):
        # The seeds live under the fleet's name, not the lab's: `[hosts] fleet`
        # is what a variant lab borrows when it names a base.
        self.fleet = config.hosts_fleet
        self.authorized_keys = config.authorized_keys
        # Where the compose files of the lab live, resolved the way `Services`
        # resolves them: the CA a guest trusts is one of the files there.
        self.examples = Path(config.examples).expanduser().resolve()
        self.host = "0.0.0.0"
        # listen on all interfaces, don't use config.imds_host
        self.port = config.imds_port
        self.app = web.Application()
        self.app.router.add_get("/{name}/{kind}", self.handle_seed)
        self._runner = None
        self._seeded = defaultdict(SeedCollect)

    async def handle_seed(self, request: web.Request) -> web.Response:
        name = request.match_info["name"]
        kind = request.match_info["kind"]
        if kind not in ("user-data", "meta-data", "vendor-data", "network-config"):
            raise web.HTTPNotFound()

        resource = (
            files("open_bastion_lab") / "data" / "fleet" / self.fleet / name / kind
        )
        if not resource.is_file():
            raise web.HTTPNotFound()

        body = await self.render_seed(resource, kind, name)
        if body is None:
            raise web.HTTPNotFound()

        self._seeded[name].collect(kind)
        return web.Response(
            text=body,
            content_type="text/cloud-config" if kind == "user-data" else "text/yaml",
        )

    def seeded(self, name: str) -> bool:
        return self._seeded[name].seeded()

    async def render_seed(self, resource: Traversable, kind: str, name: str) -> str:
        """Specialize the content of user-data, network-config, etc. files."""
        content = resource.read_text()
        if kind != "user-data" and kind != "network-config":
            assert not _is_cloud_config(content)
            return content

        parsed = yaml.safe_load(content) or {}
        if kind == "network-config":
            config = parsed.get("config", [])
            if len(config) == 0:
                return content

            config[0]["mac_address"] = mac_by_name(name)
            config[0]["subnets"][0]["address"] = ip_by_name(name)

        elif kind == "user-data":
            users = parsed.get("users", [])
            if users:
                users[0]["ssh_authorized_keys"] = self.authorized_keys
            self.trust_ca_certificate(parsed)

        body = yaml.safe_dump(parsed, sort_keys=False, width=4096)
        if _is_cloud_config(content):
            # Dumping the parsed document loses the leading comment but
            # cloud-init selects the user-data handler from the payload
            # itself!
            return f"{CLOUD_CONFIG_HEADER}\n{body}"
        else:
            return body

    def trust_ca_certificate(self, user_data: dict[str, object]) -> None:
        """Have the guest trust the lab CA, as the host already does.

        User-data has no include, so the certificate is spliced in while the
        seed is served rather than copied into every seed: a rotation then
        edits one file, the one a human deploys with too. A checkout without
        examples keeps the image's own trust store, and says so.

        """
        certificate = self.examples / CA_CERTIFICATE
        if not certificate.is_file():
            LOGGER.info(
                "No lab CA at %s: the guests trust the image's own store", certificate
            )
            return
        files = user_data.setdefault("write_files", [])
        assert isinstance(files, list)
        files.append({"path": CA_INSTALLED, "content": certificate.read_text()})

    async def start(self) -> None:
        if self._runner is None:
            LOGGER.debug("Starting instance metadata service…")
            self._runner = web.AppRunner(self.app, access_log=LOGGER)
            await self._runner.setup()
            await web.TCPSite(self._runner, self.host, self.port).start()

    async def stop(self) -> None:
        if self._runner is not None:
            LOGGER.debug("Stopping instance metadata service…")
            await self._runner.cleanup()
            self._runner = None
