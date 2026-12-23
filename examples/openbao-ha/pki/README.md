# The lab HTTPS CA

`lab-ca.crt` and `lab-ca.key` are a throwaway certificate authority, committed
on purpose. **The private key is public: it authenticates nothing, it vouches
for no real name, and it must never be trusted outside a bench.** Its only job
is to let one trust-store installation per machine survive every run of the
bench, instead of a fresh self-signed certificate at each `up` that every
client would have to be taught again.

What makes publishing it acceptable is the `nameConstraints` extension, marked
critical: it may only issue for `home.arpa` (and below), `localhost`,
`127.0.0.1/32` and the libvirt bridge network `192.168.122.0/24`. A verifier
therefore refuses anything else it might have signed, and `issue.sh` refuses to
ask. Both are checked by `open_bastion_tests/tests/test_lab_ca.py`.

`generate-ca.sh` made the pair (ten years, P-256) and refuses to overwrite it:
the CA is a trust anchor, so replacing it is a deliberate act, not something a
script does when it finds the files missing.

## Trusting it

Install it once per machine that has to verify the bench:

```bash
sudo install -m 0644 lab-ca.crt /usr/local/share/ca-certificates/open-bastion-lab.crt
sudo update-ca-certificates
```

The guests of the fleet and the LLNG container are handled by the bench: the
`openbao_signing` feature installs the same file on every guest before it
deploys, and the portal container mounts it for the SSH CA plugin
(`sshCaOpenBaoCaFile`). Remove it with
`sudo rm /usr/local/share/ca-certificates/open-bastion-lab.crt &&
sudo update-ca-certificates --fresh` when the bench is gone.

## Leaves

`issue.sh` writes the leaves under `leaves/` at every `up`; they live seven
days and are never committed, because the CA is the stable anchor and the
leaves are runtime artefacts:

```bash
./issue.sh                      # the bench's set: portal, openbao-lb, openbao-1..3
./issue.sh --dir /tmp/leaves portal
```

Each leaf carries its own name under `home.arpa`, `localhost` and `127.0.0.1`.
The LB terminates TLS for the address a client dialed and re-encrypts to the
node behind it, so `openbao-lb.ob.home.arpa` is on the LB's leaf and on no node's.
The portal leaf is the one leaf of the whole HTTPS frontend, so it also carries
`manager.ob.home.arpa` and the bridge address the fleet reaches it by. `<name>.pem`
holds the certificate and its key in the order HAProxy wants them.
