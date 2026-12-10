"""Authentication, registration validation, and memory-only JWT session E2E tests."""
import secrets
import time

import pytest


@pytest.mark.auth
def test_register_signout_and_login_flow(home_page, test_data):
    email = f'ui-auth-{time.time_ns()}@example.com'
    password = f'UiPass-{secrets.token_urlsafe(12)}'

    home_page.load()
    home_page.register(email, password)
    test_data.track_registered_email(email, password)

    home_page.expect_hidden(home_page.AUTH_FORM)
    home_page.expect_visible(home_page.LOGOUT_BTN)
    home_page.expect_contains(home_page.BOOKINGS_LIST, 'No confirmed bookings yet.')

    home_page.sign_out()
    home_page.sign_in(email.upper(), password)
    home_page.expect_visible(home_page.LOGOUT_BTN)

    # JWT lives in memory only; reloading returns to signed-out UI state.
    with home_page.wait_for_api('/search', method='GET'):
        home_page.page.reload(wait_until='domcontentloaded')
    home_page.expect_visible(home_page.AUTH_FORM)


@pytest.mark.auth
@pytest.mark.allow_console_errors
def test_duplicate_email_and_wrong_password_errors(home_page, test_data):
    user = test_data.register_user(prefix='dup')
    home_page.load()

    home_page.register(user['email'], user['password'], expect_success=False)
    home_page.expect_contains(home_page.AUTH_MESSAGE, 'Email already registered')

    home_page.sign_in(user['email'], 'wrong-password-12345', expect_success=False)
    home_page.expect_contains(home_page.AUTH_MESSAGE, 'Invalid email or password')


@pytest.mark.auth
def test_client_side_html5_validation_blocks_short_password(home_page):
    home_page.load()
    home_page.fill(home_page.EMAIL_INPUT, 'shortpass@example.com')
    home_page.fill(home_page.PASSWORD_INPUT, 'short')
    home_page.click(home_page.REGISTER_BTN)
    home_page.expect_visible(home_page.AUTH_FORM)
    home_page.expect_contains(home_page.ACCOUNT_STATUS, 'Sign in or create an account')
