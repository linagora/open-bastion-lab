# The SSH CA in OpenBao, by hand

The SSH CA private key can live in OpenBao instead of the portal's
configuration: the portal asks OpenBao's SSH secrets engine to sign, and holds
no key of its own. This page does it by hand on the lab's dev OpenBao — one
container next to the portal — and leaves the deployment as usual.

The `two-backends-llng-openbao-ha` lab runs the same mode on an
infrastructure to inspect
([README](../README.md#llng-with-two-rps-consuming-openbao-ha)): three Raft
nodes behind a load balancer, TLS on every hop, and a CA generated inside
OpenBao instead of imported.

## Start the dev OpenBao

The lab's compose file declares it behind the `openbao` profile, so a plain
start leaves it out:

```bash
docker compose -f examples/llng/docker-compose.yml --profile openbao \
    up -d --wait openbao

export BAO_ADDR=http://127.0.0.1:8200 BAO_TOKEN=lab-openbao
```

It keeps the engine and the AppRole in memory: stop the container and they are
gone. The commands below run `bao` against it, from the root of the repository.

## Give the engine the CA

The export `examples/llng/with-two-oidc-rp/lmConf-with-plugins-configured.json`
holds the key pair the lab ships, under `keys.ssh-ca`:

```bash
python3 - <<'PY'
import json
config = json.load(open("examples/llng/with-two-oidc-rp/lmConf-with-plugins-configured.json"))
open("ca.key", "w").write(config["keys"]["ssh-ca"]["keyPrivate"])
PY

bao secrets enable ssh
# The key the engine takes is OpenSSH, not the PEM public half the portal pins.
ssh-keygen -y -f ca.key > ca.pub
bao write ssh/config/ca \
    private_key="$(cat ca.key)" public_key="$(cat ca.pub)"
```

💡 The engine wants both halves or none: an empty `public_key` makes it
generate a CA of its own, and the certificates it signs then match no server.

## The role, and the AppRole that may use it

```bash
bao write ssh/roles/llng-portal - <<'EOF'
{"key_type": "ca", "allow_user_certificates": true, "allowed_users": "*",
 "allow_user_key_ids": true, "allowed_critical_options": "source-address",
 "allowed_extensions": "",
 "default_extensions": {"permit-pty": "", "permit-agent-forwarding": "",
   "permit-port-forwarding": "", "permit-X11-forwarding": "", "permit-user-rc": ""},
 "max_ttl": "8760h", "not_before_duration": "30s"}
EOF

bao policy write llng-portal-ssh - <<'EOF'
path "ssh/sign/llng-portal" { capabilities = ["create", "update"] }
EOF

bao auth enable approle
bao write auth/approle/role/llng-portal token_policies=llng-portal-ssh \
    token_ttl=20m token_max_ttl=1h
bao read -field=role_id auth/approle/role/llng-portal/role-id
bao write -f -field=secret_id auth/approle/role/llng-portal/secret-id
```

💡 `allow_user_key_ids` is not a detail: without it the key ID becomes the
token's display name, and the plugin refuses the certificate.

## Give the portal the attributes

Bring the lab up (`ob-lab -l two-backends-llng-openbao start`) and import the
export of the two RPs
([README](../README.md#llng-with-two-rps-and-owning-the-ssh-ca)) first — what
follows assumes the portal serves your configuration, not its own demo one.

The `secret_id` goes where the portal reads it, readable by its workers:

```bash
bao read -field=secret_id auth/approle/role/llng-portal/secret-id |
    docker compose -f examples/llng/docker-compose.yml exec -T llng sh -c '
        umask 077; cat > /etc/lemonldap-ng/openbao-secret-id;
        chown www-data /etc/lemonldap-ng/openbao-secret-id'
```

Then set these in the manager, or with `lemonldap-ng-cli`:

| attribute                   | value                                  |
|-----------------------------|----------------------------------------|
| `sshCaSigner`               | `openbao`                              |
| `sshCaOpenBaoUrl`           | `http://openbao:8200`                  |
| `sshCaOpenBaoMount`         | `ssh`                                  |
| `sshCaOpenBaoRole`          | `llng-portal`                          |
| `sshCaOpenBaoAppRoleMount`  | `approle`                              |
| `sshCaOpenBaoRoleId`        | the `role_id` printed above            |
| `sshCaOpenBaoSecretIdFile`  | `/etc/lemonldap-ng/openbao-secret-id`  |

and drop `keyPrivate` from `keys.ssh-ca`: `/ssh/ca` keeps serving the public
half, which the portal builds the revocation list from and `ob-builder` reads.

💡 The plugin refuses an `http://` URL unless `sshCaOpenBaoAllowHttp` is set:
the dev OpenBao listens in clear, a deployment should not.

💡 The signer ships with the `ssh-ca` plugin: a portal running the packaged
plugins needs a release that carries it.

## Then the deployment

Deploy as usual ([Shell](../README.md#shell),
[Ansible](../README.md#ansible)): nothing on the hosts knows where the private
key lives.
