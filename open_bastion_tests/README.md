# open-bastion-tests

Functional tests of [open-bastion](https://github.com/linagora/open-bastion) against the infrastructure
[open-bastion-lab](../README.md) answers to the question: does the deployment
flow actually produce a working fleet?.

It's not a substitute for the docker based suite coming with
`open-bastion` sources.

The organisation is [pytest-bdd](https://pytest-bdd.readthedocs.io/en/stable/) scenarios in [features](./features), the tests
binding them in [tests](./tests), the steps implementing them in
[steps](./steps), and
the files they need — inventories, ob-builder configurations, the portal's
configuration — in [examples](../examples), which the demos use too.

## Running them

```bash
uv sync
source .venv/bin/activate
OBLAB=two-backends-llng-openbao-ha pytest
```

`OBLAB` is mandatory and names the lab to use — one small file under
`src/open_bastion_lab/data/labs/` that says how many machines the fleet has,
which portal runs, whether it is served over HTTPS, how many OpenBao nodes run
(none, one, or three), and where the packages come from. How the portal ends up
signing is the run's business: with no OpenBao it imports the configuration as
it stands, with OpenBao it moves the private key into the cluster. The labs are
listed in [the README](../README.md#the-labs).

A test that cannot run on the lab you chose is skipped, and the reason says what
it needed. Nothing is created for a skipped test, so a run without machines
already tells you what a real one would do:

```bash
OBLAB=two-backends pytest --collect-only -q
```

On top of what the lab needs ([Pre-requisites](../README.md#pre-requisites)):

* `ob-builder`, from the `open-bastion-builder` package, and
  `ansible-playbook` in the `PATH`;
* Docker, with the image the lab's `[services.portal]` names pulled (the
  released one is `yadd/lemonldap-ng-full:2.24.0-1-trixie`) and
  `openbao/openbao`: the portal, and the OpenBao it signs with when the setup
  includes one, run in their own compose project;
* the `/etc/hosts` line the portal answers to, since `ob-builder` reads the SSO
  metadata, the SSH CA key and the revocation list from it by name:

  ```
  192.168.122.1 auth.example.com manager.example.com reload.example.com test1.example.com test2.example.com
  ```

  When the lab serves the portal over HTTPS, the host also calls it at
  `127.0.0.1 portal.ob.home.arpa` and `manager.ob.home.arpa`, and needs the
  lab CA in its system trust store — both are set up once, in [If the portal
  is served over HTTPS](../README.md#if-the-portal-is-served-over-https);

The tests take the lab over, so the environment has to be free:

* neither the fleet nor the `open-bastion-lab` compose project may exist:
  `ob-lab -l <lab> delete` frees both, and `docker compose -f
  examples/llng/docker-compose.yml -f examples/openbao-ha/docker-compose.yml
  --profile openbao down -v` is what it runs;
* port 80 of the host serves the LLNG container of a lab without TLS, port 443
  the bench's proxy of a lab with it, so stop any other portal;

They bring their own SSH key: `id_ob_tests_maintainer` is generated in their
working directory and deployed to the `maintainer` account of the machines,
so nothing here depends on the keys of whoever runs them. The
`authorized_keys` of the lab configuration are deployed as well, to be able
to look at the machines during a run.

A feature can also run unreleased plugin code. `OBLAB_PLUGINS` names the
`plugins/` directory to take it from — a PR worktree, typically — and
the portal mounts that plugin's files over the copies the image
installs, sources and manager overrides alike:

```bash
OBLAB=two-backends-llng-openbao-ha \
OBLAB_PLUGINS=/path/to/open-bastion/llng/plugins \
  pytest open_bastion_tests/tests/test_openbao_signing.py
```

The overrides come along because the portal rebuilds its manager files
when it starts, and a configuration attribute no override declares is
dropped when a configuration is imported: without them, a mounted
plugin starts with its new settings missing. Left unset, `OBLAB_PLUGINS`
changes nothing and the image's released plugins run, which is what
the rest of the suite expects.

`OBLAB_APT_SOURCE` picks the repository the fleet installs `open-bastion`
from:

*  `official` is the default, `https://linagora.github.io/open-bastion`

* `local`, use the development repository
  `scripts/refresh-lab-packages.sh` served from this machine (see
  [Build dev packages and serve
  locally](../README.md#build-dev-packages-and-serve-locally))
  
## What a run does

Creating the fleet, deploying open-bastion on it and enrolling it take
minutes, so a fleet is created once, restored at the start of each
feature, and what a feature builds or deploys is kept for its
scenarios:

|Scope   |Fixture                                            |Work                                                                                               |
|--------|---------------------------------------------------|---------------------------------------------------------------------------------------------------|
|session |`maintainer_key`, `labs`, `llng`                   |generate the key, create the machines of each fleet a feature asks for, wait for `cloud-init`, snapshot them, delete them at the end; run the portal|
|feature |`module_dir`, `administrator`, `deployment`        |restore the fleet, import the LLNG configuration, build the artefact, play it or run the installers|
|scenario|`fleet`, `playbook`, `user_factory`, `user_ssh_config`, `scenario_dir`|name the machines and the configuration, sign a key, open a session, keep what was tried|

A feature says what it runs — which fleet, which portal configuration, which
ob-builder artefact — in its own text, and its steps do it: `fleet` and
`playbook` are what the first steps of a Background give the ones after
them, not fixtures a module declares.

Bringing the fleet up and reverting it are `ob-lab snapshot` and `ob-lab
restore` on the command line too.

## What a run leaves behind

Everything a feature builds, and everything a scenario produces (SSH keys,
certificates, portal answers, connection attempts), is written to a temporary
working directory whose path is printed in the header of the run. That
directory is **removed when the run passes and kept when it fails**:

```
/tmp/ob-lab-tests-3n8x1k2p/
  id_ob_tests_maintainer             key pair of the maintainer account
  test_ansible_playbook_maximum_security/   one directory per feature
    ob-builder-max-security-auto-enrolment.yml configuration handed to ob-builder
    ob-builder.log
    inventory-for-three-backends.yml inventory handed to ansible-playbook
    ansible/site.yml                 generated playbook
    ansible-playbook.log
    test_bastion_access-dwho-success/
      ssh_config                     the copy, pointing at the keys below
      llng/sign-dwho.json            answer of the portal to /ssh/sign
      ssh/.ssh/id_dwho               key pair, and its certificate next to it
      ssh/connect-bastion-1.log
```

A failing run leaves the fleet and the portal running, so the state
the failure came from can be inspected. A passing run frees the lab
itself.

## Reading what the deployment left

A configured fleet hands elevation to the portal: once `ob-bastion-setup` has
run, no local account can `sudo` any more, the `maintainer` one included.
A check that has to read a root-owned file — the sshd drop-in serving the
service-account keys, the sudo stack of the bastion, the bastions a backend
accepts — therefore cannot go through SSH. It asks the QEMU guest agent of
the machine instead: the agent answers on its virtio channel, before PAM and
sshd, and runs as root.

`open_bastion_tests/support/guest_agent.py` wraps it (`run`, `shell`,
`read_text`, `exists`), and `Fleet.run_as_root` / `Fleet.read_as_root` do the
same through a machine of the fleet. The scenarios using them are at the end
of `features/ansible_playbook_maximum_security.feature`.

The agent takes a few seconds after a guest boots to connect; the fleet kept
from a failed run can be read the same way:

```bash
python -c "
from open_bastion_tests.support import guest_agent as ga
print(ga.read_text('bastion-1', '/etc/pam.d/sudo'))"
```

The base image has to keep `qemu-guest-agent` enabled for this to work.

## Writing a scenario

🚧
