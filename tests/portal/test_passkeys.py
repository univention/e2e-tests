# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Univention GmbH

"""
End-to-end tests for the passkey registration from the portal and the passkey login.

Requires CI values configuration:
    nubusKeycloakBootstrap:
      bootstrap:
        passkeys:
          enabled: true
    nubusStackDataUms:
      templateContext:
        passkeyRegistrationActivated: true
"""

import re
from datetime import date, timedelta

import pytest
from playwright.sync_api import Page, expect

from umspages.portal.home_page.logged_in import HomePageLoggedIn
from umspages.portal.login_page import LoginPage, TotpSetup

pytestmark = [
    pytest.mark.portal,
    pytest.mark.development_environment,
    pytest.mark.acceptance_environment,
]


def portal_session_username(page: Page) -> str | None:
    """Return the user of the portal session, to check that a login signed in the expected user."""
    response = page.request.get("/univention/get/session-info")
    if not response.ok:
        return None
    return response.json()["result"].get("username")


def register_passkey_from_portal(page: Page) -> None:
    """Register a passkey through the portal entry "Register Passkey" of a logged-in user."""
    home_page = HomePageLoggedIn(page)
    home_page.reveal_area(home_page.right_side_menu, home_page.header.hamburger_icon)
    home_page.right_side_menu.click_entry("User settings")
    page.once("dialog", lambda dialog: dialog.accept("e2e-tests passkey"))
    home_page.right_side_menu.click_sub_entry("Register Passkey")
    expect(page).to_have_url(re.compile(r"execution=webauthn-register-passwordless"))
    page.wait_for_load_state()
    page.locator("#registerWebAuthn").click()
    page.wait_for_url(re.compile(r"/univention/portal/"))


def remove_passkeys(page: Page) -> None:
    for credential in page.context.credentials.get():
        page.context.credentials.delete(credential["id"])


def keycloak_passkey_login(page: Page, credentials: list[dict]) -> None:
    """Sign in to the portal with the button "Sign in with Passkey" of the Keycloak login page."""
    # with the passkey, the passkey autofill would sign in before the button is clicked, so add it after the page is loaded
    remove_passkeys(page)
    LoginPage(page).navigate_oidc(cookies_accepted=True)
    button = page.locator("#authenticateWebAuthnButton")
    expect(button, 'button "Sign in with Passkey" not visible').to_be_visible()
    for credential in credentials:
        page.context.credentials.create(
            credential["rpId"],
            id=credential["id"],
            user_handle=credential["userHandle"],
            private_key=credential["privateKey"],
            public_key=credential["publicKey"],
        )
    button.click()


def keycloak_error_message(page: Page) -> str:
    error = page.locator("#kc-error-message .pf-c-alert__title")
    expect(error, "Keycloak error page not visible").to_be_visible()
    return error.inner_text()


def test_passkey_login(page: Page, user, user_password):
    page.context.credentials.install()
    username = user.properties["username"]

    LoginPage(page).navigate_oidc(cookies_accepted=True)
    LoginPage(page).login(username, user_password)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username
    register_passkey_from_portal(page)
    credentials = page.context.credentials.get()
    assert len(credentials) == 1

    page.context.clear_cookies()
    keycloak_passkey_login(page, credentials)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username

    page.context.clear_cookies()
    # the passkey autofill would sign in with a stored passkey before the password is entered, so remove the passkey
    remove_passkeys(page)
    LoginPage(page).navigate_oidc(cookies_accepted=True)
    LoginPage(page).login(username, user_password)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username


def test_passkey_login_fails_for_rejected_accounts(
    page: Page, user, user_password, wait_for_ldap_secondaries_to_catch_up, subtests
):
    page.context.credentials.install()
    username = user.properties["username"]

    LoginPage(page).navigate_oidc(cookies_accepted=True)
    LoginPage(page).login(username, user_password)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username
    register_passkey_from_portal(page)
    credentials = page.context.credentials.get()
    assert len(credentials) == 1

    account_states = [
        ("disabled", {"disabled": True}, {"disabled": False}, "The account is disabled."),
        (
            "expired",
            {"userexpiry": (date.today() - timedelta(days=1)).isoformat()},
            {"userexpiry": None},
            "The account has expired.",
        ),
        ("locked", {"locked": True}, {"locked": False}, "The account is locked."),
    ]
    for account_state, change, reset, message in account_states:
        with subtests.test(msg=account_state):
            user.reload()
            user.properties.update(change)
            user.save()
            wait_for_ldap_secondaries_to_catch_up()
            try:
                page.context.clear_cookies()
                keycloak_passkey_login(page, credentials)
                assert keycloak_error_message(page) == message
            finally:
                user.reload()
                user.properties.update(reset)
                user.save()
                wait_for_ldap_secondaries_to_catch_up()

    with subtests.test(msg="deleted"):
        user.delete()
        wait_for_ldap_secondaries_to_catch_up()
        page.context.clear_cookies()
        error = page.get_by_text("Unknown user authenticated by the Passkey.")
        try:
            keycloak_passkey_login(page, credentials)
            expect(error).to_be_visible()
        finally:
            # the passkey autofill of the login page answers with the passkey again, so remove it to stop repeated logins
            remove_passkeys(page)
        page.wait_for_load_state("networkidle")
        expect(error).to_be_visible()


def test_passkey_login_with_2fa_activated(
    page: Page, user, user_password, ldap_base_dn, wait_for_ldap_secondaries_to_catch_up
):
    page.context.credentials.install()
    username = user.properties["username"]
    user.properties["groups"].append(f"cn=2FA Users,cn=groups,{ldap_base_dn}")
    user.save()
    wait_for_ldap_secondaries_to_catch_up()
    totp_setup = TotpSetup(secret=None)

    LoginPage(page).navigate_oidc(cookies_accepted=True)
    LoginPage(page).login(username, user_password, totp_setup)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username
    register_passkey_from_portal(page)
    credentials = page.context.credentials.get()
    assert len(credentials) == 1

    page.context.clear_cookies()
    # the passkey autofill would sign in with a stored passkey before the password is entered, so remove the passkey
    remove_passkeys(page)
    LoginPage(page).navigate_oidc(cookies_accepted=True)
    LoginPage(page).login(username, user_password, totp_setup)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username

    page.context.clear_cookies()
    keycloak_passkey_login(page, credentials)
    page.wait_for_url(re.compile(r"/univention/portal/"))
    assert portal_session_username(page) == username
