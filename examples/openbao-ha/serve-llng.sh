#!/bin/sh
# Serve the stack's LLNG configuration: the two RP export, pointed at the
# portal's TLS name and signing through the cluster.
#
# The export carries every stable value. Two are made afresh at each `up` —
# the AppRole's role_id and the CA public key the cluster generated — so this
# script reads them from the stack's state and writes the configuration it
# imports: examples/openbao-ha/lmConf.json.
#
#   serve-llng.sh
#
set -eu

dir=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$dir/../.." && pwd)
source_config="$root/examples/llng/with-two-oidc-rp/lmConf-openbao-ha.json"
target="$dir/lmConf.json"
ca_file="$dir/ca-public-key.pem"

compose() {
    docker compose -f "$root/examples/llng/docker-compose.yml" \
        -f "$root/examples/openbao-ha/docker-compose.yml" "$@"
}

provisioner=$(compose ps -aq provisioner)
if [ -z "$provisioner" ]; then
    echo "serve-llng.sh: no provisioner container: run examples/openbao-ha/up.sh" >&2
    exit 1
fi

# `docker cp` to stdout streams a tar, so copy into a scratch directory and
# read the files from there.
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
docker cp "$provisioner":/state/role-id "$scratch/role-id"
docker cp "$provisioner":/state/ca-public-key "$scratch/ca-public-key"
role_id=$(tr -d '\n' <"$scratch/role-id")
cp "$scratch/ca-public-key" "$ca_file"

python3 - "$source_config" "$target" "$ca_file" "$role_id" <<'PY'
import json
import sys

source, target, ca_file, role_id = sys.argv[1:]
config = json.load(open(source))
# The portal pins the public half the cluster holds, or refuses the
# certificates it just asked for; and the AppRole names who signs.
config["keys"][config["sshCaKeyRef"]]["keyPublic"] = open(ca_file).read().strip()
config["sshCaOpenBaoRoleId"] = role_id
json.dump(config, open(target, "w"), indent=2)
PY

# The vhosts are what tell the portal that TLS ended in front of it: with
# `https = 1` and no such declaration, every POST is answered with a redirect
# to a URL the portal believes it was called on.
compose exec -T llng sh -c '
for name in portal z_manager zz_manager-api; do
    file=/etc/nginx/sites-enabled/$name-nginx.conf
    [ -f "$file" ] || continue
    grep -q "fastcgi_param HTTPS on;" "$file" && continue
    sed -i "s|include /etc/nginx/fastcgi_params;|include /etc/nginx/fastcgi_params;\n    fastcgi_param HTTPS on;\n    fastcgi_param SERVER_PORT 443;|" "$file"
done
nginx -t && nginx -s reload'

compose exec -T llng lemonldap-ng-cli -yes 1 restore - <"$target"
compose exec -T llng lemonldap-ng-cli update-cache

echo "the portal serves $target"
