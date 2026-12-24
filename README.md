# Open Bastion Lab

Provide virtual infrastructure for functional testing of [open-bastion](https://github.com/linagora/open-bastion).

Why not Docker? Because `open-bastion` relies heavily on systemd and we
want to test in a representative environment the generated deployment
artefacts, the real init, a fleet as a fleet (several machines,
per-bastion server groups, `allowed_bastions`) and a portal whose
policy changes.

## Pre-requisites

* [uv](https://docs.astral.sh/uv/)
* `libvirt`
* A C compiler, `pkg-config` and the `libvirt` and Python 3 development
  files (`libvirt-dev` and `python3-dev` on Debian) to build the
  `libvirt-python` binding

### Libvirt configuration

Make sure the user is in the `libvirt` group and `export
LIBVIRT_DEFAULT_URI=qemu:///system`.

Create a storage pool:

```bash
sudo virsh pool-define-as default dir --target /var/lib/libvirt/images
sudo virsh pool-build default
sudo virsh pool-start default
sudo virsh pool-autostart default
```

Make sure the default NAT network exists:

```bash
sudo virsh net-define /usr/share/libvirt/networks/default.xml 2>/dev/null || true
sudo virsh net-start default 2>/dev/null || true
sudo virsh net-autostart default
```

Edit the default virtual network to make sure it covers the
192.168.122.0/24 range and to add the `<dns>` element for domains to
resolve the LLNG services by name (use `virsh net-edit default`,
followed by `virsh net-destroy default && virsh net-start default`):

```xml
<network>
  <name>default</name>
  <uuid>d503436f-c3ac-437f-b867-9687eda6905d</uuid>
  <forward mode='nat'/>
  <bridge name='virbr0' stp='on' delay='0'/>
  <mac address='52:54:00:ad:b8:ab'/>
  <ip address='192.168.122.1' netmask='255.255.255.0'>
    <dhcp>
      <range start='192.168.122.2' end='192.168.122.254'/>
    </dhcp>
  </ip>
  <dns>
    <host ip='192.168.122.1'>
      <hostname>auth.example.com</hostname>
      <hostname>manager.example.com</hostname>
      <hostname>reload.example.com</hostname>
      <hostname>test1.example.com</hostname>
      <hostname>test2.example.com</hostname>
    </host>
  </dns>
</network>
```

Install the base disk:

```bash
sudo install -d -m 0755 -o root -g root /var/lib/libvirt/images
sudo curl -fL -o \
     /var/lib/libvirt/images/debian-13-generic-amd64.qcow2.part \
     https://cloud.debian.org/images/cloud/trixie/latest/debian-13-generic-amd64.qcow2
sudo mv /var/lib/libvirt/images/debian-13-generic-amd64.qcow2.part \
        /var/lib/libvirt/images/debian-13-generic-amd64.qcow2
sudo chown libvirt-qemu:libvirt-qemu \
     /var/lib/libvirt/images/debian-13-generic-amd64.qcow2
sudo chmod 0440 /var/lib/libvirt/images/debian-13-generic-amd64.qcow2
```
No other command should require elevated privileges.

### Serving the LLNG portal

Depending on the infrastructure one want to play with, the LLNG portal
will have to be accessible under `auth.example.com` or
`portal.ob.home.arpa` with must resolve to the local host.

Add the following lines to `/etc/hosts`:

```
192.168.122.1 auth.example.com manager.example.com

127.0.0.1 portal.ob.home.arpa
127.0.0.1 manager.ob.home.arpa
```

and add the lab's CA to the system trust store, because `ob-builder`
verifies TLS and has no option to pass a CA file:

```bash
sudo install -m 0644 examples/openbao-ha/pki/lab-ca.crt \
    /usr/local/share/ca-certificates/open-bastion-lab.crt
sudo update-ca-certificates
```

## The labs

A lab is an infrastructure made of these optional components: a fleet of
machines (the bastion and its backends), an LLNG portal, a proxy that
terminates TLS, OpenBao containers, and a DEB package repository. A lab is
named by its slug.

The main labs are:

- `two-backends-llng-local-ca-no-tls` — three machines (to deploy a
  bastion and two backends) and a portal on `http://auth.example.com`;
  no proxy, no OpenBao. The minimum infrastructure needed to test
  `open-bastion` without TLS and the SSH CA owned by LLNG.

- `two-backends-llng-local-ca` — three machines with the proxy in
  front of the portal: TLS on `https://portal.ob.home.arpa`, no
  OpenBao. The minimum infrastructure needed to test `open-bastion`
  over TLS.

- `two-backends-llng-openbao` — three machines, the proxy in front of
  a portal on `https://portal.ob.home.arpa` and OpenBao (single
  container). The minimum infrastructure needed to test `open-bastion`
  over TLS while the portal signs through OpenBao.

- `two-backends-llng-openbao-ha` — three machines, the proxy in front
  of a portal on `https://portal.ob.home.arpa` and OpenBao HA (high
  availability, three containers). The infrastructure that reflects
  what is expected by our security analysis.

💡 Good to know:

* The names are slightly misleading: a lab only describes
  infrastructure; e.g. starting the `two-backends-llng-local-ca` lab
  configures neither LLNG nor an SSH CA. That said the naming serves
  as an indication for the automatic tests.

* Every lab above also exists with the `three-backends-…` prefix:
  three backends instead of two, so four machines.

* Every lab's DEB package server defaults to a local one listening on
  port 8000.

* Machines are configured to resolve the both possible portal FQDN and
  they trust the lab's CA.

### Labs management

`ob-lab` starts, stops and deletes a lab.

```bash
uv sync
source .venv/bin/activate
```

The virtual environment has every dependency installed; enable it
before calling `ob-lab`, or prefix the calls with `uv run`.

Then start a lab with:

```bash
ob-lab -l two-backends-llng-local-ca start
ob-lab -l two-backends-llng-local-ca check
```

Free its resources with `ob-lab -l <lab> delete`.

Name a lab you keep coming back to in `~/.config/open-bastion-lab/config.toml`
— `lab = "two-backends-llng-local-ca"` — and `ob-lab` uses it whenever `-l`
is absent.

## Automatic functional tests

Automatic functional tests are described as Gherkin [Gherkin
features](./open_bastion_tests/features). For example:

```feature
  Scenario: The cluster keeps signing when the leader is stopped
    Given user "rtyler" has signed its SSH public key
    When the leader of the OpenBao cluster is stopped
    Then the OpenBao cluster has elected a new leader
    Given user "rtyler" has signed its SSH public key
    Then the certificate of "rtyler" was signed by OpenBao
```

[pytest](https://pytest.org/) is used to run the tests. Every run has to be told which lab to
use, through the `OBLAB` environment variable, and a test that cannot
run on the chosen lab is skipped.

```bash
uv sync
source .venv/bin/activate
OBLAB=two-backends-llng-openbao-ha pytest
```

⏰ Tests take a while…

Before a scenario runs, a new lab is started and brought to a fully
configured state: LLNG is configured, the SSH CA is deployed where the
lab says, and `open-bastion` is deployed with the `ob-builder` Ansible
playbook or the shell installer, with the configuration the scenario
needs.

All the test material is located in
[open_bastion_tests](./open_bastion_tests).

To run a selection of scenarios, use their tags, e.g. `pytest -m
ansible`. To run a single one, with the steps as they execute:

```bash
TEST_PATH=open_bastion_tests/tests/test_ansible_playbook_maximum_security.py
SCENARIO=test_bastion_access_removed
OBLAB=two-backends-llng-openbao-ha pytest \
                                   --gherkin-terminal-reporter \
                                   -vv \
                                   --log-cli-level="INFO" \
                                   "${TEST_PATH}::${SCENARIO}"
```

Add `-x` to stop at the first failing test (`--maxfail=N` to stop after N
failures). A failing run leaves the lab up for inspection and prints,
at the end, the commands that free it; a passing run frees it itself.

## Manually testing Open Bastion

The same work the tests do, by hand.

### Connecting to a lab's machines

Configure the SSH key that will end up in the lab's machines through
the configuration file (adapt to point to an existing SSH public key):

```bash
ssh-keygen -f ~/.ssh/id_oblab_maintainer
mkdir -p ~/.config/open-bastion-lab/
cat > ~/.config/open-bastion-lab/config.toml <<EOF
authorized_keys = [
  "$(cat ~/.ssh/id_oblab_maintainer.pub)",
]
EOF
```

💡 You may not want to use production keys for that purpose.

Start the lab:
```bash
uv sync
source .venv/bin/activate
ob-lab start -l two-backends-llng-local-ca
```

A single account `maintainer` with password `password` is created on each
machine. The `maintainer` account can `sudo` to elevate privileges without
password. The SSH service is listening and the keys specified in the
configuration file allow `maintainer` to connect without password.

Check that you can login through the console, e.g. for the machine
`bastion-1`:

```bash
virsh console bastion-1
```

And test SSH access:

```bash
ssh -F examples/ssh_config maintainer@bastion-1
```

💡 Good to know:

* A default lab can be defined with the `lab` key of the configuration
  file.

* The `ob-lab start` command relies on a temporarily HTTP server
  listening on port 8001. It can be changed through the `imds_port`
  key of the configuration file.

* Each machine (domains in the `libvirt` terminology) has a static IPv4
  address and MAC address derived from its name, `<role>-<count>`:

  | machine   | IPv4            | MAC               |
  |-----------|-----------------|-------------------|
  | bastion-1 | 192.168.122.2   | 52:54:00:12:00:01 |
  | backend-1 | 192.168.122.66  | 52:54:00:12:01:01 |
  | backend-2 | 192.168.122.67  | 52:54:00:12:01:02 |

  `bastion` is role 0, `backend` 1 and `standalone` 2; each role owns a
  block of 64 addresses and the first address of the subnet (`.1`) is left
  to the host. The addresses are served to the guests by `ob-lab` itself,
  when it provisions them.

  The static address is applied by `cloud-init` which fetch its
  configuration through the network; So each domain uses a temporary
  IP obtained by DHCP at early boot until `cloud-init` reconfigures the
  network interface. One can fix the early IPs through the default
  network configuration.

* Each machine SSH key is generated during the first boot. So it
  changes during the machines lifecycle. Don't forget to cleanup the
  "known hosts" between a `delete` and a `create`:
  ``` bash
  printf '%s\n' 2 66 67 | xargs -i \
       ssh-keygen -f ~/.ssh/known_hosts -R 192.168.122.{}
  ```

### LLNG

Once the lab is started one must configure LLNG. Although doing it
manually is a good exercise, exports are available that can save time.

#### LLNG with two RPs and owning the SSH CA

When the plan is to host the SSH CA in LLNG, import the configuration
in [examples/llng/with-two-oidc-rp](./examples/llng/with-two-oidc-rp):
two OIDC RPs `pam-access` and `pam-bastion` are already declared in
it.

Update LLNG configuration with:

```bash
docker compose -f examples/llng/docker-compose.yml exec -T llng \
    lemonldap-ng-cli -yes 1 restore - \
    < examples/llng/with-two-oidc-rp/lmConf-with-plugins-configured.json
docker compose -f examples/llng/docker-compose.yml exec -T llng \
    lemonldap-ng-cli update-cache
```

#### LLNG with two RPs, consuming OpenBao HA

When the plan is to host the SSH CA in OpenBao HA, i.e. one uses the
`two-backends-llng-openbao-ha` lab, the appropriate export is
`lmConf-openbao-ha.json`, in
[examples/llng/with-two-oidc-rp](./examples/llng/with-two-oidc-rp):
two OIDC RPs, the portal on `https://portal.ob.home.arpa`, and
`sshCaSigner = openbao`.

The CA and the AppRole are made afresh at every start of the
`two-backends-llng-openbao-ha` lab. An LLNG export cannot carry them;
the [serve-llng.sh script](examples/openbao-ha/serve-llng.sh) reads
them from the lab's state, imports the configuration as
`examples/openbao-ha/lmConf.json`, and tells the portal's vhosts that
TLS ended at the proxy:

```bash
./examples/openbao-ha/serve-llng.sh
```

### Deploying `open-bastion`

#### Shell

```bash
ob-builder --config ob-builder-max-security-manual-enrolment.yml \
           --output-shell shell

scp shell/bootstrap-local-bastion.sh maintainer@192.168.122.2:/tmp

ssh maintainer@192.168.122.2 'sudo /tmp/bootstrap-local-bastion.sh'
```

Use `-F ./examples/ssh_config` when testing SSH access with users
`dwho`, `rtyler`, etc.

#### Ansible

The [examples](./examples) directory contains of `ob-builder`
configuration files adapted to the labs.

##### Manual enrolment

Make sure the "known hosts" file is properly populated so user can
connect through SSH to the `maintainer` account without password on any
host in the generated fleet. The machines' keys are generated at their
first boot, so they change with each creation (see [Machines](#machines)):

```bash
printf '%s\n' 2 66 67 | xargs -i \
     ssh-keygen -f ~/.ssh/known_hosts -R 192.168.122.{}
ssh-keyscan 192.168.122.2 192.168.122.66 192.168.122.67 >> ~/.ssh/known_hosts
```

Update the value of the `public_key_file` key in
[examples/ob-builder-max-security-manual-enrolment.yml](./examples/ob-builder-max-security-manual-enrolment.yml)
to the key used in the configuration file.

At the root of the lab repository:

```
mkdir -p ansible; cd ansible
ob-builder \
   --config ../examples/ob-builder-max-security-manual-enrolment.yml \
   --output-ansible .
```

Adapt the
[examples/inventory-for-two-backends.yml](./examples/inventory-for-two-backends.yml)
file to the LLNG configuration (it makes the assumption of two OIDC
RPs `pam-bastion` and `pam-access`) and update the
`ansible_ssh_private_key_file` key to the path of the private key
matching the public key used in the configuration file. 

Then run the playbook to install `open-bastion` and its requirements:

```bash
ansible-playbook -i ../examples/inventory-for-two-backends.yml site.yml
```

(in case response signing is enabled, don't forget to request JWKS
fetches with `-e ob_sso_jwks_fetch=true` or the build JWKS will be
used which fails for the bastion client).

Then follow the instructions given by each of the following commands
to enroll the fleet:

```bash
ssh -t -F ../examples/ssh_config maintainer@192.168.122.2 \
    'sudo OB_CLIENT_SECRET=pamsecret ob-enroll -g bastion'
ssh -t -F ../examples/ssh_config maintainer@192.168.122.66 \
    'sudo OB_CLIENT_SECRET=pamsecret ob-enroll -g backend'
ssh -t -F ../examples/ssh_config maintainer@192.168.122.67 \
    'sudo OB_CLIENT_SECRET=pamsecret ob-enroll -g backend'
```

Then replay the playbook with the setup step enabled:

```bash
ansible-playbook -i ../examples/inventory-for-two-backends.yml site.yml  -e ob_auto_setup=true
```

##### Auto enrolment

To auto-enrol, use the
[ob-builder-max-security-auto-enrolment.yml](./examples/ob-builder-max-security-auto-enrolment.yml)
configuration file — the one the suite builds its playbook with, so set its
`public_key_file` as above — then retrieve a cookie for an admin and finally
play the ansible playbook:

```bash
ob-builder --config ../examples/ob-builder-max-security-auto-enrolment.yml --output-ansible .
COOKIE=$(llng --llng-url http://auth.example.com  --login dwho --password dwho llng_cookie)
ansible-playbook -i ../examples/inventory-for-two-backends.yml site.yml -e "ob_llng_cookie=$COOKIE"
```

##### Connect

It's recommended to import the lab's CA located at
`examples/openbao-ha/ca-public-key.pem` in browser.

Users can generate SSH certificates from `http://auth.example.com/ssh-ca` or `https://portal.ob.home.arpa/ssh-ca`

Once the play ends,   that own certificates from LLNG CA can
connect:

```bash
$ ssh -F ../examples/ssh_config dwho@bastion-1
dwho@bastion-1:~$ ob-ssh backend-2
Warning: Permanently added 'backend-2' (ED25519) to the list of known hosts.
dwho@backend-2:~$
```
