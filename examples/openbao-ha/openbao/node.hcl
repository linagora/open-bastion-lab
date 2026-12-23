# Configuration of one node, rendered by render-config.sh: @NODE_NAME@ is the
# service and @NODE_ID@ the Raft identifier, the key ids come from the seal
# volume. The file the nodes read is in the config volume, never this one.

# The auditor inspects policies, auth methods, the seal state and the
# sanitized configuration in OpenBao's own UI. The node serves it, and the LB
# is the only address a browser can dial — same leaf, same rotation.
ui            = true
disable_mlock = true
cluster_name  = "openbao-ha"

storage "raft" {
  path    = "/data"
  node_id = "@NODE_ID@"

  # Every node knows every peer: a node that starts after the leader still
  # finds the cluster, and the one that started first retries until it exists.
  retry_join {
    leader_api_addr     = "https://openbao-1.ob.home.arpa:8200"
    leader_ca_cert_file = "/tls/lab-ca.crt"
  }
  retry_join {
    leader_api_addr     = "https://openbao-2.ob.home.arpa:8200"
    leader_ca_cert_file = "/tls/lab-ca.crt"
  }
  retry_join {
    leader_api_addr     = "https://openbao-3.ob.home.arpa:8200"
    leader_ca_cert_file = "/tls/lab-ca.crt"
  }
}

listener "tcp" {
  address            = "0.0.0.0:8200"
  cluster_address    = "0.0.0.0:8201"
  tls_disable        = false
  tls_cert_file      = "/tls/node.crt"
  tls_key_file       = "/tls/node.key"
  # The peers authenticate each other with the bench's own CA.
  tls_client_ca_file = "/tls/lab-ca.crt"
}

# Declarative audit device: OpenBao refuses to enable one through the API, and
# this is the evidence an auditor takes away — one entry per request, signed
# with the node's HMAC key. All three nodes share the audit volume, so the
# file holds the whole cluster's traffic.
audit "file" "bench" {
  description = "the auditor's bench, one entry per request"
  options {
    file_path = "/audit/audit.log"
  }
}

# Automatic unseal without Shamir and without a cloud KMS: the key is on the
# seal volume, and a node that restarts unseals itself. previous_key equals
# current_key until a rotation gives it the key that encrypted the data.
seal "static" {
  current_key_id  = "@CURRENT_KEY_ID@"
  current_key     = "file:///seal/current.key"
  previous_key_id = "@PREVIOUS_KEY_ID@"
  previous_key    = "file:///seal/previous.key"
}

api_addr     = "https://@NODE_NAME@.ob.home.arpa:8200"
cluster_addr = "https://@NODE_NAME@.ob.home.arpa:8201"
