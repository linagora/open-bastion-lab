#!/bin/sh
# Initialize the cluster once, then provision what the portal signs through.
#
# Runs in the `provisioner` service of the bench. It talks to openbao-1
# directly: the load balancer only forwards to nodes whose health check
# answers, and a sealed, uninitialized node does not — which is precisely the
# state this container exists to leave behind.
#
# Everything it creates is idempotent except the initialization itself: a
# second run against an initialized cluster finds the root token on the state
# volume and only re-asserts the engine, the role, the policy and the AppRole.
set -eu

state=/state
secret=/secret
audit=/audit
addr=https://openbao-1.ob.home.arpa:8200

export BAO_ADDR=$addr
export BAO_CACERT=/tls/lab-ca.crt

log() { echo "provisioner: $*"; }

# 0 is unsealed, 2 is sealed-but-reachable; anything else is not up yet.
# `bao status` exiting 2 must not end the script under `set -e`, so its
# status is collected by `||` rather than read after the fact.
wait_for_node() {
    while :; do
        rc=0
        bao status >/dev/null 2>&1 || rc=$?
        case $rc in
            0 | 2) return 0 ;;
        esac
        sleep 2
    done
}

node_unsealed() (
    export BAO_ADDR="https://$1.ob.home.arpa:8200"
    bao status -format=json 2>/dev/null | grep -q '"sealed": *false'
)

wait_for_node

mkdir -p "$state" "$secret" "$audit"

if [ ! -s "$state/root-token" ]; then
    log "initializing the cluster (recovery keys, no unseal keys)"
    bao operator init -format=json -recovery-shares=5 -recovery-threshold=3 \
        >"$state/init.json"
    chmod 0600 "$state/init.json"
    sed -n 's/.*"root_token": *"\([^"]*\)".*/\1/p' "$state/init.json" \
        >"$state/root-token"
    chmod 0600 "$state/root-token"
else
    log "the cluster is already initialized, reusing its root token"
fi
BAO_TOKEN=$(cat "$state/root-token")
export BAO_TOKEN

log "waiting for the three nodes to unseal themselves"
for node in openbao-1 openbao-2 openbao-3; do
    tries=0
    while :; do
        if node_unsealed "$node"; then
            log "$node is unsealed"
            break
        fi
        tries=$((tries + 1))
        if [ "$tries" -gt 120 ]; then
            log "$node never unsealed"
            exit 1
        fi
        sleep 2
    done
done

# The audit device is declared in node.hcl: OpenBao 2.x refuses to enable one
# through the API. Its presence is asserted here so a bench that lost the
# stanza fails loudly rather than passing every signature count at zero.
if ! bao audit list 2>/dev/null | grep -q '^bench/'; then
    log "the declarative audit device file/bench is not enabled"
    exit 1
fi

if ! bao secrets list 2>/dev/null | grep -q '^ssh/'; then
    log "enabling the SSH secrets engine"
    bao secrets enable ssh
fi

# The CA is generated here and never imported: "the key is stored in OpenBao"
# is the claim under audit. RSA rather than Ed25519 because the portal pins
# the CA public key in PEM, and ssh-keygen cannot convert an Ed25519 OpenSSH
# key to PKCS8.
if ! bao read -field=public_key ssh/config/ca >/dev/null 2>&1; then
    log "generating the SSH CA inside OpenBao"
    bao write ssh/config/ca generate_signing_key=true key_type=rsa key_bits=3072
fi
bao read -field=public_key ssh/config/ca >"$state/ca-public-key"
chmod 0644 "$state/ca-public-key"

log "writing the role, the policy and the AppRole"
bao write ssh/roles/llng-portal - >/dev/null <<'JSON'
{
  "key_type": "ca",
  "allow_user_certificates": true,
  "allowed_users": "*",
  "allow_user_key_ids": true,
  "allowed_critical_options": "source-address",
  "allowed_extensions": "",
  "default_extensions": {
    "permit-pty": "",
    "permit-agent-forwarding": "",
    "permit-port-forwarding": "",
    "permit-X11-forwarding": "",
    "permit-user-rc": ""
  },
  "max_ttl": "8760h",
  "not_before_duration": "30s"
}
JSON

bao policy write llng-portal-ssh - >/dev/null <<'HCL'
# The portal signs and reads the CA public key, and does nothing else.
path "ssh/sign/llng-portal" {
  capabilities = ["create", "update"]
}

path "ssh/public_key" {
  capabilities = ["read"]
}
HCL

if ! bao auth list 2>/dev/null | grep -q '^approle/'; then
    log "enabling the AppRole auth method"
    bao auth enable approle
fi
bao write auth/approle/role/llng-portal \
    token_policies=llng-portal-ssh token_ttl=20m token_max_ttl=1h >/dev/null

bao read -field=role_id auth/approle/role/llng-portal/role-id \
    >"$state/role-id"
chmod 0644 "$state/role-id"

# The portal reads this file from a volume the two containers share: the
# secret never lands in the LLNG configuration, which every node and every
# backup holds. The bench does not model the ownership a real deployment
# would give it (the portal's worker user); 0644 is what a shared lab volume
# needs.
bao write -f -field=secret_id auth/approle/role/llng-portal/secret-id \
    >"$secret/secret-id"
chmod 0644 "$secret/secret-id"

log "the bench is provisioned"
bao operator raft list-peers
