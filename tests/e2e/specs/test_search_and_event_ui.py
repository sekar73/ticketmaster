"""Search filters (term, location, type, date) and Redis event cache E2E tests."""
import pytest
from playwright.sync_api import expect


@pytest.mark.search
def test_search_by_term_location_type_date_and_reset(home_page, test_data):
    user = test_data.register_user(prefix='search')
    ev = test_data.create_event(
        token=user['token'],
        name_prefix='Playwright Symphony',
        location='Denver, CO',
        event_type='theater',
    )
    event_date_only = ev['event_date'][:10]

    home_page.load()
    home_page.search_events(
        term=ev['name'],
        location='Denver',
        event_type='theater',
        date=event_date_only,
    )
    expect(home_page.result_cards()).to_have_count(1, timeout=home_page.timeout_ms)
    expect(home_page.result_cards().first).to_contain_text(ev['name'])
    expect(home_page.result_cards().first).to_contain_text('theater')

    home_page.search_events(term='zzznomatch99999')
    home_page.expect_contains(home_page.SEARCH_RESULTS, 'No matching events found.')

    home_page.reset_search()
    assert home_page.result_cards().count() >= 4


@pytest.mark.search
def test_view_event_displays_seat_map_and_redis_cache_miss_then_hit(home_page, event_page, test_data):
    user = test_data.register_user(prefix='cache')
    ev = test_data.create_event(
        token=user['token'],
        name_prefix='Redis Cache Check',
        seat_count=4,
    )

    home_page.load()
    home_page.search_events(term=ev['name'])
    home_page.open_event_by_name(ev['name'])

    event_page.expect_visible(event_page.PANEL)
    event_page.expect_contains(event_page.TITLE, ev['name'])
    event_page.expect_contains(event_page.META, 'Redis cache: MISS')
    expect(event_page.page.locator(f'{event_page.SEAT_MAP} button.seat')).to_have_count(4)

    event_page.refresh()
    event_page.expect_contains(event_page.META, 'Redis cache: HIT')
