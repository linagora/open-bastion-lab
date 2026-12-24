# The auditor's bench

An environment to *observe* the deployment claims instead of reading them: the
SSH certificate authority is born and kept inside OpenBao, three OpenBao nodes
hold it under Raft with an automatic unseal, a load balancer keeps one address
in front of them, and every hop is TLS. The HTTPS CA is committed (`pki/`), so
a machine trusts the bench once and keeps that trust across runs.

Nothing in `open-bastion` changes: the bench is a second compose file for the
portal's project, driven by the same suite.

## Why the bench is not a profile of the portal's file

No service here sits behind a profile, and that is on purpose: a file nothing
names declares nothing, so the gate is the file itself — `up.sh` names it,
every other command does not.

Folding these services into the portal's file (`include:` or a merge) is not
available either:

- Without a profile on each of them, a plain `docker compose up` would start
  the cluster on every portal run. Profiles are no help there: `openbao-lb` runs
  the haproxy image and cannot inherit the anchor that would carry one, so a
  command naming both files without the profile — any `-f a -f b` — leaves the
  LB depending on nodes the profile pruned: `service "openbao-lb" depends on
  undefined service "openbao-2": invalid compose project`.
- This file also patches the portal's service (`SSODOMAIN=ob.home.arpa`,
  `PORTAL=https://portal.ob.home.arpa/`), and `llng` is never behind a profile: a
  file loaded always would rewrite a plain portal's configuration at every
  restart.

Hence the second file, and one command per situation: `up.sh` and `down.sh`.

## Topology

```
        browser / guests                        auditors
              |                                    |
   443 (TLS terminated)                     8200 (TLS terminated)
              |                                    |
        openbao-lb (HAProxy)  ---------------------+
          |            |
      llng:80      openbao-{1,2,3}:8200 (TLS, Raft 8201 between nodes)
   portal + manager        |
                     static seal (key on a volume)
```

- `openbao-1..3` — the cluster. The SSH CA is generated **inside** OpenBao
  (`ssh/config/ca`, `generate_signing_key=true`); no key is imported. Each node
  also serves OpenBao's own UI (`ui = true`), so what the auditors inspect is
  the running cluster's answer, not a copy of a configuration file.
- `openbao-lb` — HAProxy. 8200 terminates TLS on the LB's own leaf and
  re-encrypts to a node. A node that cannot serve a write answers a **307** to
  the leader, and the portal's plugin refuses to follow a redirect — it would
  carry the OpenBao token to whatever the `Location` names. The LB therefore
  keeps the standbys out of the rotation (only the active node answers
  `/v1/sys/health` with 200), replays a request whose leader was killed, and
  rewrites a 307 that still slipped through to a 503, so no client ever reads
  a `Location`. 443 terminates the portal's TLS and tells LLNG the request
  arrived over HTTPS.

  Measured on this bench: OpenBao 2.7 forwards most requests itself, so a
  follower answered `ssh/sign`, `auth/approle/login` and even a role write
  with 200/204 — the redirect is the fallback when forwarding is unavailable
  or the node just stepped down, not the normal path. HAProxy has no way to
  retry it either: `retry-on` accepts no 3xx status, and rewriting it with
  `http-response set-status` happens *after* the retry decision (both checked
  with a probe).
- `seal-init` — generates the 32-byte static seal key once and renders one
  configuration per node. A node that restarts unseals itself; no Shamir, no
  cloud KMS, no `operator unseal`.
- `provisioner` — initializes the cluster once (recovery keys on a volume),
  writes the role, the policy, the AppRole, the CA public key and the audit
  device's file, and leaves the AppRole `secret_id` on the volume the portal
  reads.
- `llng` — the portal and the manager, from the lab's own compose project.

## Prerequisites

- Docker, and the images `openbao/openbao:2.7.3` and `haproxy:3.2-alpine`.
- Two names on loopback, which the host's own calls dial — `ob-builder`
  validating the SSO URL, the suite checking the manager:

  ```
  127.0.0.1 portal.ob.home.arpa
  127.0.0.1 manager.ob.home.arpa
  ```

- The lab CA in the host's trust store, once (`pki/README.md`):

  ```bash
  sudo install -m 0644 pki/lab-ca.crt /usr/local/share/ca-certificates/open-bastion-lab.crt
  sudo update-ca-certificates
  ```

- The plugin tree under test, for any run that signs:
  `OBLAB_PLUGINS=<open-bastion>/llng/plugins`.
- For the scenarios that deploy the fleet: libvirt and the package server. The
  guests resolve `portal.ob.home.arpa` and trust the CA from their own seed —
  every machine of the fleet boots that way —
  `192.168.122.1 portal.ob.home.arpa` at the bridge address, and
  `examples/openbao-ha/pki/lab-ca.crt` written into the trust store and
  refreshed by the IMDS that serves the seed.

## Running it

Start the bench and smoke-test it:

```bash
./examples/openbao-ha/up.sh
./examples/openbao-ha/smoke.sh
```

`up.sh` names both files — the portal's first, the bench's second — because
compose resolves the bench's host paths against the first file's directory.
`ob-lab -l two-backends-llng-openbao-ha start` runs the same entry point for the
labs that declare the bench.

`smoke.sh` asserts the three nodes are unsealed, the load balancer answers over
TLS at `https://localhost:8200`, and one certificate is signed through it with
the portal's AppRole.

Then run the scenarios:

```bash
OBLAB=two-backends-llng-openbao-ha OBLAB_PLUGINS=<open-bastion>/llng/plugins \
    uv run pytest -m audit
```

`-m audit` is the whole bench: the scenarios below, which need no guest, and
the fleet ones, which deploy open-bastion on `two-backends`, sign through the
bench, reach a bastion, hop to a backend, and revoke a certificate through the
KRL the portal builds from the CA OpenBao holds. `ob-builder` and the guests
fetch metadata, `/ssh/ca` and the KRL from `https://portal.ob.home.arpa`, so the
CA must be trusted on the build host (above) and the name must resolve in the
guests.

What each scenario of this feature shows:

| Scenario | The claim it settles |
| --- | --- |
| The CA private key never leaves OpenBao | no read returns it, not even with the root token |
| An SSO user gets a certificate the bench's CA signed | the issuer is the CA the cluster generated |
| The cluster keeps signing when the leader is stopped | one address, and the leader's loss is survivable |
| A restarted node unseals itself | the static seal, with nobody's share |
| The audit device holds one entry per signature | one request entry per `ssh/sign/llng-portal` |
| The portal's AppRole can sign and nothing else | 403 on another role and on the CA |
| The seal key rotates while signing continues | `previous_key` reads what the old key wrote |
| The portal's session cookie is marked Secure | the browser reached the portal over TLS |
| The manager answers behind the same TLS frontend | the manager vhost, deferring to the portal |

## Evidence to collect

```bash
# Each node: initialized, unsealed, and which one leads
docker compose -f docker-compose.yml -f ../openbao-ha/docker-compose.yml \
    exec -T openbao-1 bao status
docker compose ... exec -T openbao-1 bao operator raft list-peers

# The audit device, one entry per request, HMAC'd
docker compose ... exec -T openbao-1 tail -n 20 /audit/audit.log

# The CA the cluster generated, and a certificate it signed
docker compose ... exec -T openbao-1 cat /state/ca-public-key
ssh-keygen -Lf <user>-cert.pub

# OpenBao's UI, on the bench's own TLS frontend: log in with the root token
docker compose ... exec -T openbao-1 cat /state/root-token
#   https://localhost:8200/ui/openbao/
# It shows the policies (llng-portal-ssh is the only one the AppRole has), the
# auth methods (approle/, the role it logs in with), the seal state, the Raft
# members, and sys/config/state/sanitized — the configuration the cluster
# actually runs, not the file it was told to run.

# The load balancer's view of the cluster
curl -s http://localhost:8404/stats | sed -e 's/<[^>]*>/ /g' | grep openbao
```

The UI is served by the node, so it answers only while the node is in the
rotation — the leader, as every other client. Two names reach the same
listener: `localhost:8200` from the host (the port is published, and the LB's
leaf carries `localhost`), and `openbao-lb.ob.home.arpa:8200` from inside the
compose project, where it is a Docker network alias the portal's plugin dials.
That alias means nothing to the host's resolver: a browser there uses
`localhost`, or adds `127.0.0.1 openbao-lb.ob.home.arpa` itself.

## Teardown

The bench lives in the portal's compose project, so one command frees both:

```bash
./examples/openbao-ha/down.sh
```

Then, if the fleet ran: `uv run ob-lab -l two-backends delete`.

`down` without the profiles leaves the bench's containers behind, and the next
run's "project already running" guard fires. `down -v` also removes the
cluster's volumes: the seal key, the Raft data, the root token and the audit
log.

## What this bench does not model

One host, no HSM, the seal key on a volume beside the data, recovery keys in a
file, and a CA private key committed to the repository. It proves the
*mechanisms* an auditor asks about; it is not a production topology, and
`pki/README.md` says why publishing that key is acceptable here and nowhere
else.

## Notes for whoever maintains it

- LLNG 2.x in this image has **no `trustedProxies` attribute** and does not
  read `X-Forwarded-Proto`: an import drops the attribute silently. The
  vhosts are told `HTTPS on` instead (`Llng.trust_the_proxy`), which is what
  makes the portal accept POSTs behind the proxy.
- The portal's init rewrites `domain` and `portal` from `SSODOMAIN`/`PORTAL`
  at every container start, so the bench's compose file sets them; otherwise a
  restart reverts the configuration to `example.com`.
- The image's nginx vhosts are templated on `__DNSDOMAIN__`, which the init
  fills from `SSODOMAIN`: the manager vhost already answers
  `manager.ob.home.arpa`, and an unknown Host would fall through to the portal.
  `Llng.serve_manager` appends the name a *feature* names, which is not the
  bench's.
- The LB is in HTTP mode on 8200 and **keeps redirects away from the plugin**:
  only the active node passes the health check (`/v1/sys/health`, 429 on a
  standby, 503 on a sealed node), so the standbys are not in the rotation; a
  killed leader is a connection failure and is retried elsewhere
  (`retry-on conn-failure 503`, `option redispatch`); and a 307 that still
  slips through a one-second poll window is rewritten to 503 before the client
  sees it (`http-response set-status 503 if { status 307 }`), so a `Location`
  never reaches the plugin that would have to follow it. `retry-on` cannot do
  this — it knows no 3xx — and the rewrite cannot trigger a retry, because
  `http-response` rules run after the retry decision. `http-buffer-request`
  is what makes the retries that *do* happen replayable.
- OpenBao 2.x refuses `bao audit enable` through the API: the audit device is
  declared in `openbao/node.hcl`.
- The CA is RSA: the portal pins the public key in PEM, and `ssh-keygen -e`
  cannot convert an Ed25519 OpenSSH key to PKCS8.
