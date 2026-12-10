"""Smoke, gateway routing, CDN headers, docs hub, and responsive layout E2E tests."""
import pytest
from playwright.sync_api import expect

from framework import assert_no_horizontal_overflow


@pytest.mark.smoke
def test_homepage_loads_with_seeded_events_and_no_errors(home_page):
    home_page.load()
    assert 'Ticketmaster' in home_page.page.title()
    home_page.expect_visible('.architecture .flow')
    expect(home_page.result_cards().first).to_be_visible(timeout=home_page.timeout_ms)
    assert home_page.result_cards().count() >= 4
    assert_no_horizontal_overflow(home_page.page)


@pytest.mark.smoke
@pytest.mark.responsive
def test_mobile_viewport_has_no_overflow(context_factory, e2e_config):
    _, mobile_page = context_factory(viewport={'width': 390, 'height': 844})
    from pages import HomePage

    mobile_home = HomePage(mobile_page, e2e_config.base_url, e2e_config.timeout_ms)
    mobile_home.load()
    expect(mobile_home.result_cards().first).to_be_visible(timeout=e2e_config.timeout_ms)
    assert_no_horizontal_overflow(mobile_page)


@pytest.mark.smoke
def test_docs_hub_and_service_swagger_pages(home_page, api_client):
    home_page.load()
    home_page.click('header a[href="/docs"]')
    expect(home_page.page).to_have_url(f'{home_page.base_url}/docs')
    for href in ('/search/docs', '/event/docs', '/booking/docs'):
        home_page.expect_visible(f'a[href="{href}"]')
        st, _, _ = api_client.get(href)
        assert st == 200, f'Expected 200 for {href}, got {st}'


@pytest.mark.smoke
def test_static_assets_serve_cdn_cache_headers(api_client):
    status, headers, _ = api_client.get('/static/app.js')
    assert status == 200
    assert headers.get('x-cdn-cache') == 'EDGE'
    assert 'max-age=300' in headers.get('cache-control', '')
