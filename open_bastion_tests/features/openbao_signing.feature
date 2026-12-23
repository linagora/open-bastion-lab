@ansible
@audit
Feature: Signing through OpenBao

  The SSH CA private key can stay in OpenBao instead of the LLNG
  configuration: the portal asks OpenBao's SSH secrets engine to sign, holds
  only the CA public key and an AppRole credential, and never falls back to a
  local key. What the fleet sees must change in no other way, which is what
  these scenarios check: a user still reaches a bastion with a certificate
  the portal signed, still hops to a backend with one the portal minted for
  that hop, and still loses the access when the certificate is revoked.

  The feature needs the plugin tree under test, not the copy the portal image
  installs: run the suite with OB_PLUGINS=<open-bastion>/llng/plugins. With
  OB_OPENBAO=ha it runs against the auditor's three-node bench instead of the
  dev service; `-m audit` selects it with the bench's own scenarios.

  Background:
    Given the fleet "two-backends" is ready
    And the fleet resolves the portal by its bench name
    And the fleet trusts the bench's CA
    And the OpenBao cluster is running
    And the LLNG configuration is "lmConf-with-plugins-configured"
    And the portal signs its certificates with OpenBao
    And the administrator generates the playbook with the "ob-builder-max-security-auto-enrolment" configuration
    And the administrator plays the generated playbook against the fleet
    Then the pam-access ssh rules are
      """
      bastion: $uid eq "dwho" or $uid eq "rtyler" or $uid eq "msmith"
      backend: $uid eq "dwho" or $uid eq "rtyler" or $uid eq "msmith"
      """
    And the pam-access sudo rules are
      """
      backend: $uid eq "rtyler"
      bastion: 0
      """

  Scenario: An SSO user reaches the bastion and a backend through OpenBao
    Given user "rtyler" has signed its SSH public key
    Then the certificate of "rtyler" was signed by OpenBao
    When user "rtyler" tries to connect to "bastion-1" through SSH
    Then the result is success
    When user "rtyler" hops from "bastion-1" to "backend-2" through SSH
    Then the result is success

  # The hop is the path where the portal holds no CA private key at all, so a
  # plugin that still looked for one would answer 500 before sshd ever saw a
  # certificate: reaching the backend proves the backend's signing step went
  # through OpenBao as well.

  Scenario: A revoked OpenBao certificate is refused once the list is refreshed
    Given user "msmith" has signed its SSH public key
    When user "msmith" tries to connect to "bastion-1" through SSH
    Then the result is success
    Given user "rtyler" has signed its SSH public key
    Given the administrator revokes the certificate of "msmith"
    Given the administrator set pam-access sudo rule to:
      | bastion | $uid eq "rtyler" |
    And the portal workers reloaded the configuration
    And the administrator drops the authorization cache of the fleet
    Given user "rtyler" has a temporary token from the portal
    When user "rtyler" runs sudo "ob-krl-refresh" on "bastion-1" through SSH
    Then the result is success
    When user "msmith" tries to connect to "bastion-1" through SSH
    Then the result is fails
    And the refusal comes from the key check
    # The revocation list keys on the serial, and OpenBao's is a random
    # 64-bit number: a re-signature must still be accepted.
    Given user "msmith" has signed its SSH public key
    When user "msmith" tries to connect to "bastion-1" through SSH
    Then the result is success

  # OpenBao sits on the path of every login: the account stage of PAM asks
  # the portal, and with no cached authorization to answer from, a login to
  # the bastion is refused before ob-ssh can ask for a certificate. The
  # certificate the user holds does not change that: sshd accepts it, the
  # account stage is what says no.
  Scenario: The bastion refuses a login while the portal is unavailable
    Given user "rtyler" has signed its SSH public key
    And the administrator drops the authorization cache of the fleet
    And OpenBao is unavailable
    When user "rtyler" hops from "bastion-1" to "backend-2" through SSH
    Then the result is fails
