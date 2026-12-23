#!/bin/sh
# Generate the static seal key once, then render one configuration per node.
#
# The seal stanza carries key identifiers, and a rotation changes them, so the
# configuration the nodes read is rendered into a volume rather than committed.
# A second run only re-renders: the key that encrypted the data never changes
# under a given id.
set -eu

seal=/seal
config=/config
nodes=${OPENBAO_NODES:-openbao-1 openbao-2 openbao-3}

if [ ! -f "$seal/current.key" ]; then
    umask 077
    head -c 32 /dev/urandom >"$seal/current.key"
    printf 'lab-1\n' >"$seal/current.id"
    # Equal to the current key until a rotation moves the old one aside: the
    # seal stanza always names both, and a node that never rotated has nothing
    # older to read.
    cp "$seal/current.key" "$seal/previous.key"
    cp "$seal/current.id" "$seal/previous.id"
fi

current_id=$(cat "$seal/current.id")
previous_id=$(cat "$seal/previous.id")

mkdir -p "$config"
for node in $nodes; do
    sed -e "s|@NODE_NAME@|$node|g" \
        -e "s|@NODE_ID@|$node|g" \
        -e "s|@CURRENT_KEY_ID@|$current_id|g" \
        -e "s|@PREVIOUS_KEY_ID@|$previous_id|g" \
        /bench/node.hcl >"$config/$node.hcl"
    echo "rendered $config/$node.hcl (seal $current_id, previous $previous_id)"
done
