@audit
Feature: The auditor's OpenBao bench

  The SSH CA is born and kept inside OpenBao, three nodes hold it under Raft
  with an automatic unseal, and one load balancer keeps a single address in
  front of them. Every claim of the bench is asserted here, without a guest:
  the key cannot leave, a certificate comes out, the cluster keeps signing
  when the leader dies, a restarted node unseals itself, the audit device
  holds one entry per signature, the portal's AppRole can sign and nothing
  else, the seal key rotates while signing continues, and the portal's cookie
  is marked Secure because the browser reached it over TLS.

  Run it with OB_OPENBAO=ha and OB_PLUGINS=<open-bastion>/llng/plugins,
  selected with `-m audit` — the same marker as the fleet scenarios.

  Background:
    Given the OpenBao cluster is running
    And the LLNG configuration is "lmConf-with-plugins-configured"
    And the portal serves that configuration at the lab's address
    And the portal serves its manager at "manager.ob.home.arpa"
    And the portal signs its certificates with OpenBao
    Then the OpenBao cluster answers unsealed on its three nodes

  Scenario: The CA private key never leaves OpenBao
    Then the CA cannot be exported from OpenBao
    And the portal's AppRole is refused on the CA

  Scenario: An SSO user gets a certificate the bench's CA signed
    Given user "rtyler" has signed its SSH public key
    Then the certificate of "rtyler" was signed by OpenBao
    And the certificate of "rtyler" was signed by the CA OpenBao holds

  Scenario: The cluster keeps signing when the leader is stopped
    Given user "rtyler" has signed its SSH public key
    When the leader of the OpenBao cluster is stopped
    Then the OpenBao cluster has elected a new leader
    Given user "rtyler" has signed its SSH public key
    Then the certificate of "rtyler" was signed by OpenBao

  Scenario: A restarted node unseals itself
    When the OpenBao node "openbao-3" is restarted
    Then the OpenBao node "openbao-3" is unsealed without an unseal key

  Scenario: The audit device holds one entry per signature
    Given the administrator notes the OpenBao audit log
    Given user "rtyler" has signed its SSH public key
    Then the OpenBao audit log holds one more signature

  Scenario: The portal's AppRole can sign and nothing else
    Then the portal's AppRole is refused on another role
    And the portal's AppRole is refused on the CA

  Scenario: The seal key rotates while signing continues
    Given the administrator rotates the OpenBao seal key
    Given user "rtyler" has signed its SSH public key
    Then the certificate of "rtyler" was signed by OpenBao

  Scenario: The portal's session cookie is marked Secure
    Then the session cookie of "dwho" carries "Secure"

  Scenario: The manager answers behind the same TLS frontend
    Then the portal's manager answers at "manager.ob.home.arpa"
