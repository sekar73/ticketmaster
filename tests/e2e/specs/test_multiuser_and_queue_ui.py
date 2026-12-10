"""Multi-user concurrency (Redis ticket lock) and Virtual Waiting Queue E2E tests."""
import pytest
from playwright.sync_api import expect

from pages import EventPage, HomePage


@pytest.mark.booking
def test_concurrent_user_sees_locked_seat_as_reserved(context_factory, e2e_config, test_data):
    user_a = test_data.register_user(prefix='usera')
    user_b = test_data.register_user(prefix='userb')
    ev = test_data.create_event(token=user_a['token'], name_prefix='Multiuser Lock', seat_count=2, price=90.0)

    _, page_a = context_factory()
    _, page_b = context_factory()

    home_a = HomePage(page_a, e2e_config.base_url, e2e_config.timeout_ms)
    event_a = EventPage(page_a, e2e_config.base_url, e2e_config.timeout_ms)
    home_b = HomePage(page_b, e2e_config.base_url, e2e_config.timeout_ms)
    event_b = EventPage(page_b, e2e_config.base_url, e2e_config.timeout_ms)

    home_a.load()
    home_a.sign_in(user_a['email'], user_a['password'])
    home_a.search_events(term=ev['name'])
    home_a.open_event_by_name(ev['name'])
    event_a.reserve_seat('GA-1')

    # User B loads the same event in an isolated browser context and sees GA-1 disabled/reserved
    home_b.load()
    home_b.sign_in(user_b['email'], user_b['password'])
    home_b.search_events(term=ev['name'])
    home_b.open_event_by_name(ev['name'])
    expect(event_b.seat_button('GA-1')).to_be_disabled()
    expect(event_b.seat_button('GA-1')).to_contain_text('reserved')

    # User A releases lock; User B refreshes and claims GA-1
    event_a.release_lock()
    event_b.refresh()
    expect(event_b.seat_button('GA-1')).to_be_enabled()
    event_b.reserve_seat('GA-1')
    event_b.confirm_booking('pm_card_visa')
    expect(home_b.booking_cards()).to_have_count(1, timeout=e2e_config.timeout_ms)


@pytest.mark.booking
@pytest.mark.allow_console_errors
def test_virtual_waiting_queue_ui_admission_and_promotion(context_factory, e2e_config, test_data):
    user_a = test_data.register_user(prefix='qa')
    user_b = test_data.register_user(prefix='qb')
    ev = test_data.create_event(
        token=user_a['token'],
        name_prefix='Queue Stadium',
        event_type='sports',
        requires_queue=True,
        queue_capacity=1,
        seat_count=2,
        price=120.0,
    )

    _, page_a = context_factory(allow_console_errors=True)
    _, page_b = context_factory(allow_console_errors=True)

    home_a = HomePage(page_a, e2e_config.base_url, e2e_config.timeout_ms)
    event_a = EventPage(page_a, e2e_config.base_url, e2e_config.timeout_ms)
    home_b = HomePage(page_b, e2e_config.base_url, e2e_config.timeout_ms)
    event_b = EventPage(page_b, e2e_config.base_url, e2e_config.timeout_ms)

    home_a.load()
    home_a.sign_in(user_a['email'], user_a['password'])
    home_a.search_events(term=ev['name'])
    home_a.open_event_by_name(ev['name'])
    event_a.expect_visible(event_a.QUEUE_BOX)

    # Reserving before joining queue is rejected with 428
    event_a.reserve_seat('GA-1', expect_success=False)
    event_a.expect_contains(event_a.BOOKING_MESSAGE, 'Virtual waiting queue admission required')

    # User A joins -> immediately admitted (capacity 1)
    event_a.join_queue()
    event_a.expect_contains(event_a.QUEUE_STATUS_TEXT, 'Admitted!')

    # User B joins -> placed in waiting position #1
    home_b.load()
    home_b.sign_in(user_b['email'], user_b['password'])
    home_b.search_events(term=ev['name'])
    home_b.open_event_by_name(ev['name'])
    event_b.join_queue()
    event_b.expect_contains(event_b.QUEUE_STATUS_TEXT, 'position #1')

    # User A completes booking, freeing the queue slot
    event_a.reserve_seat('GA-1')
    event_a.confirm_booking('pm_card_visa')

    # User B checks status -> promoted to admitted and books GA-2
    event_b.check_queue()
    event_b.expect_contains(event_b.QUEUE_STATUS_TEXT, 'Admitted!')
    event_b.reserve_seat('GA-2')
    event_b.confirm_booking('pm_card_visa')
    expect(home_b.booking_cards()).to_have_count(1, timeout=e2e_config.timeout_ms)
