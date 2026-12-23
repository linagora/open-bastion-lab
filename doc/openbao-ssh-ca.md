# The SSH CA in OpenBao, by hand

The SSH CA private key can live in OpenBao instead of the portal's
configuration, the portal signing through its SSH secrets engine. This page
walks a deployment through it on the lab's own stack: a single dev OpenBao next
to the portal, the CA imported from the portal's configuration, and a fleet you
deploy as usual.

It is the simple path. [The auditor's bench](../README.md#the-auditors-bench)
shows the same mode on an infrastructure to *inspect*: three Raft nodes behind a
load balancer, TLS on every hop, a static seal, and the CA generated inside
OpenBao instead of imported.

## The engine

[examples/llng/docker-compose.yml](../examples/llng/docker-compose.yml) carries
the dev OpenBao next to the portal, behind the `openbao` profile; it listens on
127.0.0.1:8200, and the commands below run the `bao` CLI against it, from the
root of the lab repository:

```bash
docker compose -f examples/llng/docker-compose.yml --profile openbao up -d --wait openbao

export BAO_ADDR=http://127.0.0.1:8200 BAO_TOKEN=lab-openbao
bao secrets enable ssh
# ca.key is the keyPrivate of the portal's configuration
ssh-keygen -y -f ca.key > ca.pub
bao write ssh/config/ca private_key="$(cat ca.key)" public_key="$(cat ca.pub)"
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

## The portal's attributes

Write the `secret_id` where the portal reads it, and give the portal the
attributes of the mode:

| attribute                   | value                                  |
|-----------------------------|----------------------------------------|
| `sshCaSigner`               | `openbao`                              |
| `sshCaOpenBaoUrl`           | `http://openbao:8200`                  |
| `sshCaOpenBaoMount`         | `ssh`                                  |
| `sshCaOpenBaoRole`          | `llng-portal`                          |
| `sshCaOpenBaoAppRoleMount`  | `approle`                              |
| `sshCaOpenBaoRoleId`        | the `role_id` read above               |
| `sshCaOpenBaoSecretIdFile`  | `/etc/lemonldap-ng/openbao-secret-id`  |

and remove `keyPrivate` from `keys.<sshCaKeyRef>`: `/ssh/ca` goes on serving
the public half, which the KRL is built from, and `ob-builder` reads the CA
from there.

💡 The plugin refuses an `http://` URL unless `sshCaOpenBaoAllowHttp` is set:
the dev OpenBao listens in clear, a deployment should not.

💡 The signer ships with the `ssh-ca` plugin; a portal running the packaged
plugins needs a release that carries it.

## Then the deployment

It is the usual one ([Shell](../README.md#shell),
[Ansible](../README.md#ansible)): nothing on the hosts knows where the CA
private key lives.
