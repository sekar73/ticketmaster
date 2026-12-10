"""Seat reservation, Redis lock release, Stripe decline/confirm, and booking history tests."""
import pytest
from playwright.sync_api import expect


@pytest.mark.booking
def test_unauthenticated_user_cannot_reserve_seat(home_page, event_page, test_data):
    owner = test_data.register_user(prefix='owner')
    ev = test_data.create_event(token=owner['token'], name_prefix='Guest Guard')

    home_page.load()
    home_page.search_events(term=ev['name'])
    home_page.open_event_by_name(ev['name'])

    event_page.reserve_seat('GA-1', expect_success=False)
    event_page.expect_contains(event_page.BOOKING_MESSAGE, 'Sign in first to reserve a seat.')
    event_page.expect_hidden(event_page.CHECKOUT_BOX)


@pytest.mark.booking
@pytest.mark.allow_console_errors
def test_reserve_release_stripe_decline_and_confirm_booking(home_page, event_page, test_data):
    user = test_data.register_user(prefix='buyer')
    ev = test_data.create_event(token=user['token'], name_prefix='Stripe Flow', seat_count=3, price=75.0)

    home_page.load()
    home_page.sign_in(user['email'], user['password'])
    home_page.search_events(term=ev['name'])
    home_page.open_event_by_name(ev['name'])

    # Reserve then release Redis lock
    event_page.reserve_seat('GA-1')
    expect(event_page.seat_button('GA-1')).to_contain_text('held by you')
    event_page.release_lock()
    expect(event_page.seat_button('GA-1')).to_contain_text('available')

    # Re-reserve and test declined Stripe card
    event_page.reserve_seat('GA-1')
    event_page.confirm_booking('tok_chargeDeclined', expect_success=False)
    event_page.expect_contains(event_page.BOOKING_MESSAGE, 'Stripe payment declined')
    event_page.expect_visible(event_page.CHECKOUT_BOX)

    # Confirm with valid Stripe test token
    event_page.confirm_booking('pm_card_visa', expect_success=True)
    event_page.expect_hidden(event_page.CHECKOUT_BOX)
    expect(event_page.seat_button('GA-1')).to_be_disabled()
    expect(event_page.seat_button('GA-1')).to_contain_text('booked')

    # Booking appears in "Your bookings" panel
    expect(home_page.booking_cards()).to_have_count(1, timeout=home_page.timeout_ms)
    expect(home_page.booking_cards().first).to_contain_text('$75')
    expect(home_page.booking_cards().first).to_contain_text('GA-1')
    expect(home_page.booking_cards().first).to_contain_text('pi_mock_')
