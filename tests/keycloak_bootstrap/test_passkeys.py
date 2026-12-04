# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Univention GmbH

"""
Tests for the passkey configuration of the Keycloak bootstrap.

Requires CI values configuration:
    nubusKeycloakBootstrap:
      bootstrap:
        passkeys:
          enabled: true
"""

import pytest

pytestmark = [
    pytest.mark.development_environment,
    pytest.mark.acceptance_environment,
]


def test_bootstrap_enables_passkeys(keycloak_admin):
    realm = keycloak_admin.get_realm("nubus")
    assert realm["webAuthnPolicyPasswordlessPasskeysEnabled"] is True
    assert realm["webAuthnPolicyPasswordlessAvoidSameAuthenticatorRegister"] is True
