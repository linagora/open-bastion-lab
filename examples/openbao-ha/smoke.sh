#!/bin/sh
# The stack's smoke test: the three nodes are unsealed, the load balancer
# answers over TLS, and one certificate is signed through it with the portal's
# AppRole. Run it after `up`; it needs nothing but the stack and curl.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
compose="docker compose -f $here/../llng/docker-compose.yml -f $here/docker-compose.yml"
ca=$here/pki/lab-ca.crt
addr=https://localhost:8200

fail() {
    echo "smoke: $*" >&2
    exit 1
}

echo "smoke: the three nodes are unsealed"
for node in openbao-1 openbao-2 openbao-3; do
    status=$($compose exec -T "$node" bao status -format=json)
    echo "$status" | grep -q '"sealed": *false' ||
        fail "$node is not unsealed: $status"
    echo "$status" | grep -q '"initialized": *true' ||
        fail "$node is not initialized: $status"
    echo "  $node unsealed"
done

echo "smoke: the load balancer answers over TLS"
health=$(curl -fsS --cacert "$ca" "$addr/v1/sys/health")
echo "$health" | grep -q '"sealed": *false' || fail "the LB answered $health"

role_id=$($compose exec -T openbao-1 cat /state/role-id)
secret_id=$($compose exec -T openbao-1 sh -c 'cat /secret/secret-id 2>/dev/null || true')
if [ -z "$secret_id" ]; then
    secret_id=$($compose run --rm --no-deps --entrypoint cat provisioner /secret/secret-id)
fi

token=$(curl -fsS --cacert "$ca" -X POST "$addr/v1/auth/approle/login" \
    -d "{\"role_id\":\"$role_id\",\"secret_id\":\"$secret_id\"}" |
    sed -n 's/.*"client_token":"\([^"]*\)".*/\1/p')
[ -n "$token" ] || fail "the AppRole did not log in"

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
ssh-keygen -q -t ed25519 -N '' -C smoke -f "$work/key"
public=$(cat "$work/key.pub")

echo "smoke: signing a certificate through the load balancer"
curl -fsS --cacert "$ca" -X POST "$addr/v1/ssh/sign/llng-portal" \
    -H "X-Vault-Token: $token" \
    -d "{\"public_key\":\"$public\",\"valid_principals\":\"dwho\",\"ttl\":\"1h\"}" \
    >"$work/answer.json"
signed=$(sed -n 's/.*"signed_key":"\([^"]*\)".*/\1/p' "$work/answer.json" |
    sed 's/\\n/\n/g')
[ -n "$signed" ] || fail "OpenBao did not sign: $(cat "$work/answer.json")"
printf '%s\n' "$signed" >"$work/key-cert.pub"

ssh-keygen -Lf "$work/key-cert.pub" | sed -n '1,12p'
echo "smoke: the stack is up"
