#!/bin/sh
# Issue the bench's leaf certificates with the committed lab CA.
#
# The leaves are runtime artefacts: they are written at every `up` and
# never committed. The CA is the stable anchor, the leaves are what
# changes.
#
#   issue.sh [--dir DIR] [NAME...]
#
# With no NAME, the bench's own set is issued. A name outside the CA's name
# constraints is refused before anything is signed: the CA cannot vouch for a
# real name, and a leaf it should not have signed must not exist.
set -eu

here=$(cd "$(dirname "$0")" && pwd)
ca_crt="$here/lab-ca.crt"
ca_key="$here/lab-ca.key"
serial="$here/lab-ca.srl"
days=${LEAF_DAYS:-7}
# The address the fleet reaches the host by, on libvirt's default network.
bridge_ip=${LAB_BRIDGE_IP:-192.168.122.1}

dir="$here/leaves"
if [ "${1:-}" = "--dir" ]; then
    dir=$2
    shift 2
fi
if [ "$#" -eq 0 ]; then
    set -- portal openbao-lb openbao-1 openbao-2 openbao-3
fi

for file in "$ca_crt" "$ca_key"; do
    if [ ! -f "$file" ]; then
        echo "$file is missing: run $here/generate-ca.sh first" >&2
        exit 1
    fi
done

mkdir -p "$dir"

# The SANs of a leaf, by the name the bench gives it. Each endpoint
# carries its own name: the LB terminates TLS for the name a client
# dialed and speaks TLS to the node behind it, so neither presents the
# other's certificate.
sans_of() {
    case $1 in
        portal)
            # One leaf for the whole HTTPS frontend: the portal and
            # the manager are two nginx vhosts behind the same HAProxy
            # listener.
            echo "DNS:portal.ob.home.arpa,DNS:manager.ob.home.arpa,DNS:localhost,IP:127.0.0.1,IP:$bridge_ip"
            ;;
        openbao-lb)
            echo "DNS:openbao-lb.ob.home.arpa,DNS:localhost,IP:127.0.0.1"
            ;;
        openbao-[0-9])
            echo "DNS:$1.ob.home.arpa,DNS:localhost,IP:127.0.0.1"
            ;;
        *.*)
            echo "DNS:$1"
            ;;
        *)
            echo "DNS:$1.ob.home.arpa,DNS:$1"
            ;;
    esac
}

# Refuse what the CA's name constraints do not permit. The CA would
# sign it and every verifier would then reject the leaf, which reads
# as a broken deployment rather than as a request that should never
# have been made.
check_sans() {
    for san in $(echo "$1" | tr ',' ' '); do
        case $san in
            DNS:home.arpa|DNS:*.home.arpa|DNS:localhost) ;;
            DNS:*)
                echo "refused: $san is outside the CA's name constraints" >&2
                exit 1
                ;;
            IP:127.0.0.1|IP:192.168.122.*) ;;
            IP:*)
                echo "refused: $san is outside the CA's name constraints" >&2
                exit 1
                ;;
            *)
                echo "refused: $san is not a DNS or IP subjectAltName" >&2
                exit 1
                ;;
        esac
    done
}

for name in "$@"; do
    sans=$(sans_of "$name")
    check_sans "$sans"

    key="$dir/$name.key"
    csr="$dir/$name.csr"
    crt="$dir/$name.crt"
    ext="$dir/$name.ext"

    openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 \
        -out "$key" 2>/dev/null
    openssl req -new -key "$key" -subj "/CN=$name/O=open-bastion lab" -out "$csr"

    cat >"$ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth,clientAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
subjectAltName=$sans
EOF

    openssl x509 -req -in "$csr" -CA "$ca_crt" -CAkey "$ca_key" \
        -CAserial "$serial" -CAcreateserial -days "$days" -sha256 \
        -extfile "$ext" -out "$crt" 2>/dev/null

    # HAProxy wants the certificate and its key in one file, in that
    # order.  The file is world-readable because the container's
    # worker user is not the host's: the key is a seven-day lab leaf,
    # and the CA is public.
    cat "$crt" "$key" >"$dir/$name.pem"
    chmod 0600 "$key"
    chmod 0644 "$crt" "$dir/$name.pem"
    rm -f "$csr" "$ext"
    echo "issued $crt ($sans, $days days)"
done
