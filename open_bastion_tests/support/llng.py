"""The LemonLDAP::NG the fleet authenticates against.

The portal is owned by the tests: they run their own compose project and
import the configuration each scenario asks for.

"""

from dataclasses import dataclass, field
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
from typing import Any

import base64
import json
import logging
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from open_bastion_tests.support import command

LOGGER = logging.getLogger(__name__)

# Profiles the compose project defines. `docker compose down` only removes
# what the profiles it is given name, so a service started behind one survives
# the teardown unless every profile is listed here.
COMPOSE_PROFILES = ("openbao",)

PORTAL_URL = "http://auth.example.com"
CONTAINER = "llng"
CONTAINER_CONF_DIR = "/var/lib/lemonldap-ng/conf"
CONTAINER_SSH_DIR = "/var/lib/lemonldap-ng/ssh"
CONTAINER_KRL = f"{CONTAINER_SSH_DIR}/revoked_keys"

JWKS_TRIES = 30
PORTAL_TRIES = 60
LOGIN_RETRY_DELAY = 5.0
LOG_TAIL = 2000

# The configuration only lets the timelords approve device codes.
ADMIN_USER = "dwho"

TOKEN_PATTERN = re.compile(r'name="token" value="([^"]*)"')
MESSAGE_PATTERN = re.compile(r'class="alert[^"]*"[^>]*>(.*?)</div>', re.DOTALL)
TAG_PATTERN = re.compile(r"<[^>]+>")
CONF_NUMBER_PATTERN = re.compile(r"lmConf-(\d+)\.json")


def _message(body: str) -> str:
    """What the portal told the client, when it said something."""
    messages = [
        " ".join(TAG_PATTERN.sub(" ", found.group(1)).split())
        for found in MESSAGE_PATTERN.finditer(body)
    ]
    messages = [message for message in messages if message]
    return " | ".join(messages)[:300] if messages else "no message"


class LlngError(RuntimeError):
    """Raised when the portal does not answer as expected."""


@dataclass
class Session:
    """A session opened on the portal."""

    user: str
    cookie: str
    opener: urllib.request.OpenerDirector
    # What a browser reads off the cookie: the portal sets Secure when it is
    # configured for HTTPS, and the jar keeps the flag the header carried.
    secure: bool = False

    def post(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                body = response.read().decode()
        except urllib.error.HTTPError as e:
            # The portal's refusal is the interesting part: its body says why
            # (a quota, a rate limit, a misconfiguration), and the status alone
            # does not.
            detail = e.read().decode(errors="replace")[:300]
            raise LlngError(f"{url} answered {e.code}: {detail}") from e
        try:
            return json.loads(body)
        except json.JSONDecodeError as e:
            raise LlngError(f"{url} answered {body[:200]!r}") from e


@dataclass
class Llng:
    compose_file: Path
    portal_url: str = PORTAL_URL
    config_file: Path | None = None
    config_number: int | None = None
    sessions: dict[str, Session | None] = field(default_factory=dict)
    # Unreleased plugin code to mount over the image's copy, one file per
    # mount. Compose merges it only because it is named with -f, the base
    # file being named too: a file discovered by its default name is what a
    # single -f would silently drop.
    override: Path | None = None
    # Further compose files of the same project, in order. The auditor's bench
    # is one: it adds services to the portal's project rather than a project
    # of its own, so the LB reaches the portal by its service name. It is only
    # named when its profile is enabled (`down`), never by `up` or `restart`:
    # compose refuses a project whose profiled service depends on one that is
    # not enabled.
    bench_compose_file: Path | None = None
    # The CA that signed the portal's leaf, when the portal is served over
    # HTTPS. Every request the tests make verifies it, as a browser would.
    ca_file: Path | None = None

    def ssl_context(self) -> ssl.SSLContext | None:
        """The context a client verifies the portal with, if it speaks TLS."""
        if self.ca_file is None:
            return None
        return ssl.create_default_context(cafile=str(self.ca_file))

    def fetch(self, url: str) -> tuple[int, str]:
        """What the portal answers at a URL, verifying its certificate."""
        with urllib.request.urlopen(
            url, timeout=30, context=self.ssl_context()
        ) as response:
            return response.status, response.read().decode(errors="replace")

    def redirect(self, url: str) -> str | None:
        """Where a URL sends an unauthenticated client, without following it.

        A vhost that answers its own page and one that hands the client to
        the portal look the same once redirects are followed: the manager
        must answer the second, and the Location is what tells them apart.

        """

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args: Any, **kwargs: Any) -> None:
                return None

        opener = urllib.request.build_opener(
            NoRedirect(),
            *(
                [urllib.request.HTTPSHandler(context=self.ssl_context())]
                if self.ssl_context() is not None
                else []
            ),
        )
        try:
            with opener.open(url, timeout=30) as response:
                response.read()
                return None
        except urllib.error.HTTPError as error:
            if error.code in (301, 302, 303, 307, 308):
                return error.headers.get("Location")
            raise LlngError(f"{url} answered {error.code}") from error

    def trust_the_proxy(self) -> None:
        """Tell the portal's vhosts that TLS ended at the proxy.

        LLNG decides "HTTPS" from the CGI `HTTPS` variable, which nginx sets
        from its own listener: behind a proxy that terminates TLS, it says
        nothing, and a portal configured with `https = 1` answers every POST
        with a redirect to the URL it thinks it was called on. The vhosts are
        told what the browser dialed, for the portal and the manager alike.

        """
        marker = "fastcgi_param HTTPS on;"
        vhosts = (
            "/etc/nginx/sites-enabled/portal-nginx.conf",
            "/etc/nginx/sites-enabled/z_manager-nginx.conf",
            "/etc/nginx/sites-enabled/zz_manager-api-nginx.conf",
        )
        for path in vhosts:
            text = self.read_file(path)
            if marker in text or "include /etc/nginx/fastcgi_params;" not in text:
                continue
            self._exec(
                "sed",
                "-i",
                "s|include /etc/nginx/fastcgi_params;|include /etc/nginx/fastcgi_params;"
                "\\n    fastcgi_param HTTPS on;"
                "\\n    fastcgi_param SERVER_PORT 443;|",
                path,
            )
        self._exec("nginx", "-t")
        self._exec("nginx", "-s", "reload")
        LOGGER.info("The portal's vhosts trust the TLS proxy")

    def serve_manager(self, name: str) -> None:
        """Have the manager vhost answer another name as well.

        The image's vhosts are fixed to `*.example.com`, and nginx answers a
        Host no vhost names with its default server, which is the portal: a
        bench on another domain would show the portal where the manager is
        expected. The name is appended, so the image's own keeps answering.

        """
        path = "/etc/nginx/sites-enabled/z_manager-nginx.conf"
        if name in self.read_file(path):
            return
        self._exec(
            "sed",
            "-i",
            f"s/server_name manager.example.com;/server_name manager.example.com {name};/",
            path,
        )
        self._exec("nginx", "-t")
        self._exec("nginx", "-s", "reload")
        LOGGER.info("The manager vhost answers %s", name)

    def session(self, user: str) -> Session | None:
        """The session of a user, opened at most once.

        The portal answers a second login, while the session of that user
        is open, with its login form rather than with a session, and its
        session store locks nothing, so two logins in a row can also race.
        A user logs in once: the scenarios share what is opened here.

        """
        if user not in self.sessions:
            LOGGER.info("Opening the session of %s", user)
            session = self.login(user)
            if session is None:
                # The portal answers a login it does not follow with its form
                # and logs nothing, which happens when several logins come in
                # a row. Waiting a little and asking again is what a person
                # would do, and keeps the suite off LLNG's pacing.
                LOGGER.info("The portal refused the login of %s, asking again", user)
                time.sleep(LOGIN_RETRY_DELAY)
                session = self.login(user)
            self.sessions[user] = session
        else:
            LOGGER.info("Reusing the session of %s", user)
        return self.sessions[user]

    @property
    def configuration(self) -> str:
        """Name of the configuration the portal imported.

        The file it was read from is named after what it configures, and
        the scenarios name it the same way, without the extension.

        """
        if self.config_file is None:
            raise LlngError("No configuration was imported")
        return self.config_file.stem

    def ensure_configuration(self) -> None:
        """Import the configuration of the feature again when it drifted.

        A scenario may change the last configuration of the portal, and a
        feature does not decide the order its scenarios run in: importing
        the file again gives the next scenario the portal the feature
        starts from, whatever ran before it.

        """
        if self.config_file is None:
            raise LlngError("No configuration was imported")
        if self.latest_config_number() == self.config_number:
            return
        LOGGER.info(
            "The portal runs another configuration, restoring %s", self.config_file
        )
        self.restore(self.config_file)

    def running(self) -> list[str]:
        """The services of the compose project a run would collide with."""
        result = self._compose("ps", "--format", "{{.Service}}")
        return [line for line in result.stdout.split() if line]

    def up(self) -> None:
        """Bring the project up: the portal, and the bench that serves it.

        A lab that terminates TLS at the bench's load balancer answers on its
        own address only through it, and the bench's file is also what gives
        the portal its `SSODOMAIN` and `PORTAL`. Naming it here, rather than
        leaving it to the fixture of whichever feature happens to sign: a
        feature that imports a configuration without signing waited sixty
        seconds on a refused connection, the bench having never been started.

        """
        self._compose("up", "-d", "--wait")
        if self.bench_compose_file is not None:
            # The provisioner initializes the cluster once, unseals the nodes
            # and writes the AppRole the portal reads: as `up.sh` waits for it.
            self._compose("wait", "provisioner")
        # The SSH CA plugin writes the revocation list as www-data.
        self._exec(
            "install", "-d", "-o", "www-data", "-g", "www-data", CONTAINER_SSH_DIR
        )
        if self.override is not None:
            self._rebuild_manager_files()

    def _rebuild_manager_files(self) -> None:
        """Declare the settings the mounted plugin overrides name.

        A configuration attribute no manager override declares is dropped
        when the configuration is imported, and the files the loader reads
        are built from the overrides installed in the image: without this
        rebuild, a mounted plugin's new parameters vanish at import and it
        starts as if they had never been set.

        """
        self._exec(
            "sh",
            "-c",
            "export LLNG_DEFAULTCONFFILE=/etc/lemonldap-ng/lemonldap-ng.ini;"
            " /usr/share/lemonldap-ng/bin/lemonldap-ng-store rebuild",
        )

    def publish_revocation_list(self, krl: Path) -> None:
        """Serve the given KRL at /ssh/revoked.

        The list is binary: it goes through the container's stdin as base64.

        """
        encoded = base64.b64encode(krl.read_bytes()).decode()
        self._exec(
            "sh",
            "-c",
            f"base64 -d > {CONTAINER_KRL} && chown www-data {CONTAINER_KRL}"
            f" && chmod 0644 {CONTAINER_KRL}",
            stdin=encoded,
        )

    def revocation_list(self) -> bytes:
        """The KRL the portal serves, as a host's ob-krl-refresh downloads it.

        The list is binary: it comes out of the container as base64.

        """
        result = self._exec("sh", "-c", f"base64 -w0 {CONTAINER_KRL}")
        return base64.b64decode(result.stdout.strip())

    def store_secret(self, path: str, secret: str, owner: str = "www-data") -> None:
        """Leave a secret in the portal's container, readable by its workers.

        The portal runs its workers as www-data, so a credential the
        configuration only names has to belong to that account. 0600 and a
        rewrite at each use, as an operator rotating a file would.

        """
        self._exec(
            "sh",
            "-c",
            f"umask 077; mkdir -p '{path.rsplit('/', 1)[0]}' && cat > '{path}'"
            f" && chown {owner} '{path}' && chmod 0600 '{path}'",
            stdin=secret,
        )

    def read_file(self, path: str) -> str:
        """What a file of the portal's container holds.

        Read to settle what the container really runs — the plugin the
        image installs or the one a mount put in its place — instead of
        trusting the mount list.

        """
        return self._exec("cat", path).stdout

    def stop(self) -> None:
        """Stop the portal, keeping the configuration it holds.

        What the machines cached is what a scenario asks about while it is
        away: the container comes back as it was.

        """
        self._compose("stop", CONTAINER)

    def start(self) -> None:
        """Start the portal again, once :meth:`stop` has stopped it."""
        self._compose("start", CONTAINER)
        self._wait_for_portal()

    def down(self) -> None:
        """Remove the project, the bench's services and every profile's.

        The bench is part of this project, so the command that frees the
        portal frees it too — as long as the file that declares it is named
        and its profile is given.

        """
        files = ["-f", str(self.compose_file)]
        if self.bench_compose_file is not None:
            files += ["-f", str(self.bench_compose_file)]
        if self.override is not None:
            files += ["-f", str(self.override)]
        profiles = [
            argument
            for profile in COMPOSE_PROFILES
            for argument in ("--profile", profile)
        ]
        result = command.run(["docker", "compose", *files, *profiles, "down", "-v"])
        if result.returncode != 0:
            raise LlngError(
                f"docker compose down failed:\n{result.stdout}\n{result.stderr}"
            )

    def reload(self) -> None:
        """Have every worker serve the configuration last imported.

        Each worker polls the configuration cache on a timer of its own, and
        they reload one after another: a change can take a minute to reach
        them all, which is longer than a scenario waits before asking the
        fleet to connect. Starting the portal again has them all load the
        current configuration.

        """
        self._compose("restart", CONTAINER)
        self._wait_for_portal()

    def save_logs(self, path: Path) -> None:
        """Write what the portal logged where a failing test can be read."""
        result = command.run(
            [
                "docker",
                "compose",
                "-f",
                str(self.compose_file),
                "logs",
                "--no-color",
                "--tail",
                str(LOG_TAIL),
            ]
        )
        path.write_text(result.stdout + result.stderr)

    def restore(self, config_file: Path) -> None:
        """Import a configuration, the portal is left running on it."""
        config = json.loads(config_file.read_text())
        config["cfgNum"] = self._next_config_number()
        if self.override is not None:
            # The declarations the mounted plugin adds live in the container's
            # own filesystem, not on a volume: anything that recreated the
            # container since `up` lost them, and an import would drop every
            # attribute they declare.
            self._rebuild_manager_files()
        LOGGER.info("Restoring %s as configuration %s", config_file, config["cfgNum"])

        self._exec(
            "lemonldap-ng-cli", "-yes", "1", "restore", "-", stdin=json.dumps(config)
        )
        self._exec("lemonldap-ng-cli", "update-cache")
        self.config_file = config_file
        self.config_number = config["cfgNum"]
        self.reload()
        self._wait_for_jwks()

    def _wait_for_jwks(self) -> None:
        """Wait for the portal to publish its signing keys.

        Just after an import the first answers carry a modulus and nothing
        else, which ob-builder rightly refuses to build artefacts from.

        """
        url = f"{self.portal_url}/oauth2/jwks"
        for _ in range(JWKS_TRIES):
            try:
                with urllib.request.urlopen(
                    url, timeout=10, context=self.ssl_context()
                ) as response:
                    keys = json.loads(response.read().decode()).get("keys", [])
            except (urllib.error.URLError, json.JSONDecodeError) as e:
                LOGGER.debug("%s is not ready: %s", url, e)
            else:
                if keys and all("kty" in key for key in keys):
                    return
            time.sleep(1)
        raise LlngError(f"{url} never served a complete JWKS")

    def _wait_for_portal(self) -> None:
        """Wait for the portal to answer again after a restart.

        A restart is not instant, and a portal serving a configuration that
        does not know the address it is asked on answers 403 — which reads as
        no answer too. Say which one happened: "never answered" sent a reader
        after a start-up race when the portal had been up all along.

        """
        last = "no attempt"
        for _ in range(PORTAL_TRIES):
            try:
                with urllib.request.urlopen(
                    self.portal_url, timeout=5, context=self.ssl_context()
                ) as response:
                    if response.status == 200:
                        return
                    last = f"answered {response.status}"
            except urllib.error.URLError as e:
                last = str(e)
            time.sleep(1)
        raise LlngError(
            f"{self.portal_url} did not answer 200 in {PORTAL_TRIES} seconds: {last}"
        )

    def login(self, user: str) -> Session | None:
        """Open a session on the portal, or return None when the user has none.

        The demo backend authenticates any password equal to the login but
        only knows a few accounts: a user it does not know, which is how a
        user without SSO access behaves, ends up with no session.

        """
        jar = CookieJar()
        handlers: list[urllib.request.BaseHandler] = [
            urllib.request.HTTPCookieProcessor(jar)
        ]
        context = self.ssl_context()
        if context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=context))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(f"{self.portal_url}/", timeout=30) as response:
            form = response.read().decode()
        token = TOKEN_PATTERN.search(form)
        if token is None or not token.group(1):
            raise LlngError(
                f"The portal of {self.portal_url} offered no login form to "
                f"{user}: {_message(form)}"
            )

        payload = urllib.parse.urlencode(
            {
                "user": user,
                "password": user,
                "token": token.group(1),
                "url": "",
                "skin": "bootstrap5",
            }
        ).encode()
        try:
            with opener.open(
                urllib.request.Request(f"{self.portal_url}/", data=payload), timeout=30
            ) as response:
                answer = response.read().decode()
                landed = response.url
        except urllib.error.HTTPError as e:
            raise LlngError(f"Login of {user} failed with {e.code}") from e

        session_cookie = self._cookie(jar)
        if session_cookie is None:
            LOGGER.info(
                "User %s got no session, the portal answered from %s: %s",
                user,
                landed,
                _message(answer),
            )
            return None
        return Session(
            user=user,
            cookie=f"{session_cookie.name}={session_cookie.value}",
            opener=opener,
            secure=bool(session_cookie.secure),
        )

    def approve_device(self, session: Session, user_code: str) -> None:
        """Approve a device code, as the administrator would in a browser.

        A host enrolling with the device authorization grant publishes a code
        and waits for it to be approved; the configuration only lets the
        timelords approve. The page carries a CSRF token that the approval
        has to give back, which is what the Ansible role of the deployment
        does as well (``_enroll.yml``).

        """
        page_url = f"{self.portal_url}/device?user_code={urllib.parse.quote(user_code)}"
        with session.opener.open(page_url, timeout=30) as response:
            page = response.read().decode()
        token = TOKEN_PATTERN.search(page)
        if token is None or not token.group(1):
            raise LlngError(
                f"The device page of {self.portal_url} offers no token for "
                f"{user_code}: {_message(page)}"
            )
        payload = urllib.parse.urlencode(
            {"user_code": user_code, "action": "approve", "token": token.group(1)}
        ).encode()
        try:
            with session.opener.open(
                urllib.request.Request(f"{self.portal_url}/device", data=payload),
                timeout=30,
            ) as response:
                answer = response.read().decode()
        except urllib.error.HTTPError as e:
            raise LlngError(f"The approval of {user_code} failed with {e.code}") from e
        LOGGER.info("Approved the device code %s: %s", user_code, _message(answer))

    def pam_ssh_rules(self) -> dict[str, str]:
        """SSH access rules of the portal, per server group."""
        return self._pam_rules("pamAccessSshRules")

    def pam_sudo_rules(self) -> dict[str, str]:
        """Sudo rules of the portal, per server group."""
        return self._pam_rules("pamAccessSudoRules")

    def _pam_rules(self, key: str) -> dict[str, str]:
        """What the portal holds for one rule set, per server group."""
        result = self._exec("lemonldap-ng-cli", "-json", "get", key)
        start = result.stdout.find("{")
        if start < 0:
            raise LlngError(f"No rules in {result.stdout!r}{result.stderr!r}")
        try:
            rules = json.loads(result.stdout[start:])
        except json.JSONDecodeError as e:
            raise LlngError(f"Unreadable rules: {result.stdout!r}") from e
        if not isinstance(rules, dict):
            raise LlngError(f"Unexpected rules: {rules!r}")
        return {str(group): str(rule) for group, rule in rules.items()}

    def set_pam_ssh_rules(self, rules: dict[str, str]) -> None:
        """Give the portal new SSH rules."""
        self._set_pam_rules("pamAccessSshRules", rules)

    def set_pam_sudo_rules(self, rules: dict[str, str]) -> None:
        """Give the portal new sudo rules."""
        self._set_pam_rules("pamAccessSudoRules", rules)

    def _set_pam_rules(self, key: str, rules: dict[str, str]) -> None:
        """Set a rule set of the portal, one value per server group."""
        for group, rule in rules.items():
            LOGGER.info("%s.%s becomes %r", key, group, rule)
            self._exec("lemonldap-ng-cli", "-yes", "1", "addKey", key, group, rule)
        self._exec("lemonldap-ng-cli", "update-cache")

    def pam_token(self, session: Session) -> str:
        """Ask the portal for a one-time token, in place of a password.

        The machines authenticate sudo through the portal: the user gives
        the token the portal handed to a signed-in session, and the PAM
        stack has it verified, once.

        """
        answer = session.post(f"{self.portal_url}/pam", {})
        token = answer.get("token")
        if not isinstance(token, str):
            raise LlngError(f"The portal gave no token to {session.user}: {answer}")
        return token

    def sign(self, session: Session, public_key: str, label: str, log: Path) -> str:
        """Ask the portal to sign a public key and return the certificate."""
        answer = session.post(
            f"{self.portal_url}/ssh/sign", {"public_key": public_key, "label": label}
        )
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps(answer, indent=2) + "\n")

        certificate = answer.get("certificate")
        if not isinstance(certificate, str):
            raise LlngError(f"Portal refused to sign for {session.user}: {answer}")
        return certificate

    def _cookie(self, jar: CookieJar) -> Cookie | None:
        """The portal's session cookie, with the attributes the header set."""
        for cookie in jar:
            if cookie.name == "lemonldap":
                return cookie
        return None

    def latest_config_number(self) -> int:
        """Number of the last configuration the portal has."""
        result = self._exec("lemonldap-ng-cli", "-json", "info")
        start = result.stdout.find("{")
        if start < 0:
            raise LlngError(f"No configuration number in {result.stdout!r}")
        try:
            answer = json.loads(result.stdout[start:])
        except json.JSONDecodeError as e:
            raise LlngError(f"Unreadable configuration info: {result.stdout!r}") from e
        return int(answer["num"])

    def _next_config_number(self) -> int:
        result = self._exec("ls", CONTAINER_CONF_DIR)
        numbers = [int(match) for match in CONF_NUMBER_PATTERN.findall(result.stdout)]
        return max(numbers, default=0) + 1

    def _exec(
        self, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        return self._compose("exec", "-T", CONTAINER, *args, stdin=stdin)

    def _compose(
        self, *args: str, stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        files = ["-f", str(self.compose_file)]
        if self.bench_compose_file is not None:
            files += ["-f", str(self.bench_compose_file)]
        if self.override is not None:
            files += ["-f", str(self.override)]
        result = command.run(["docker", "compose", *files, *args], stdin=stdin)
        if result.returncode != 0:
            raise LlngError(
                f"docker compose {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"
            )
        return result
