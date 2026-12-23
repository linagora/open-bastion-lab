#!/bin/sh
# Generate the lab HTTPS CA, once.

# The result is committed to the repository: every machine trusts it
# once, and every run signs its leaves with it.
#
# The CA is name-constrained (home.arpa, localhost, 127.0.0.1/32 and
# the libvirt bridge network) so that publishing its private key
# vouches for no real name. Running it again would change the trust
# anchor under every machine that installed the old one, so it refuses
# to overwrite.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
crt="$here/lab-ca.crt"
key="$here/lab-ca.key"

if [ -e "$crt" ] || [ -e "$key" ]; then
    echo "refusing to overwrite $crt or $key: the CA is a trust anchor" >&2
    echo "delete both files deliberately if the anchor must change" >&2
    exit 1
fi

umask 077
openssl req -x509 -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
    -nodes -sha256 -days 3650 \
    -keyout "$key" -out "$crt" \
    -subj "/CN=open-bastion lab CA/O=open-bastion lab" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" \
    -addext "nameConstraints=critical,permitted;DNS:home.arpa,permitted;DNS:localhost,permitted;IP:127.0.0.1/255.255.255.255,permitted;IP:192.168.122.0/255.255.255.0"

chmod 0600 "$key"
chmod 0644 "$crt"
echo "wrote $crt and $key"
