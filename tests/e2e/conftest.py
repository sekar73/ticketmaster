"""Pytest fixtures for Ticketmaster E2E tests built on the reusable Playwright framework."""
import secrets
import subprocess
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import pytest
from playwright.sync_api import sync_playwright

from framework import ApiClient, BrowserManager, E2EConfig, PlaywrightApi, assert_no_runtime_errors
from pages import EventPage, HomePage


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    setattr(item, f'rep_{rep.when}', rep)


@pytest.fixture(scope='session')
def e2e_config() -> E2EConfig:
    return E2EConfig.from_env()


@pytest.fixture(scope='session')
def api_client(e2e_config: E2EConfig) -> ApiClient:
    return ApiClient(e2e_config.base_url)


@pytest.fixture(scope='session')
def playwright_instance():
    with sync_playwright() as pw:
        yield pw


@pytest.fixture(scope='session')
def playwright_api(playwright_instance, e2e_config: E2EConfig) -> PlaywrightApi:
    ctx = playwright_instance.request.new_context(base_url=e2e_config.base_url)
    api = PlaywrightApi(ctx)
    yield api
    api.dispose()


@pytest.fixture(scope='session')
def browser_manager(playwright_instance, e2e_config: E2EConfig):
    manager = BrowserManager(playwright_instance, e2e_config)
    yield manager
    manager.close()


@pytest.fixture
def context_factory(browser_manager: BrowserManager, request):
    created: list[tuple] = []

    def _create(*, viewport: dict | None = None, allow_console_errors: bool = False):
        ctx = browser_manager.new_context(viewport=viewport)
        page = ctx.new_page()
        console_errors, page_errors = browser_manager.attach_error_listeners(page)
        created.append((ctx, page, console_errors, page_errors, allow_console_errors))
        return ctx, page

    yield _create

    rep_call = getattr(request.node, 'rep_call', None)
    failed = bool(rep_call and rep_call.failed)
    runtime_err = None
    for ctx, page, console_errors, page_errors, allow_console_errors in created:
        try:
            if not failed and not allow_console_errors:
                assert_no_runtime_errors(console_errors, page_errors)
        except AssertionError as exc:
            failed = True
            runtime_err = exc
        finally:
            browser_manager.finalize_context(ctx, [page], request.node.name, failed)
    if runtime_err is not None:
        raise runtime_err


@pytest.fixture
def page(context_factory, request):
    allow_console = request.node.get_closest_marker('allow_console_errors') is not None
    _, pg = context_factory(allow_console_errors=allow_console)
    return pg


@pytest.fixture
def home_page(page, e2e_config: E2EConfig) -> HomePage:
    return HomePage(page, e2e_config.base_url, e2e_config.timeout_ms)


@pytest.fixture
def event_page(page, e2e_config: E2EConfig) -> EventPage:
    return EventPage(page, e2e_config.base_url, e2e_config.timeout_ms)


class TicketmasterTestData:
    """Creates isolated users/events via API and removes them from local Postgres on teardown."""

    def __init__(self, api: ApiClient, base_url: str):
        self.api = api
        self.base_url = base_url
        self.user_ids: list[int] = []
        self.event_ids: list[int] = []
        self.venue_ids: list[int] = []
        self.performer_ids: list[int] = []

    def register_user(self, prefix: str = 'e2e') -> dict:
        email = f'{prefix}-{time.time_ns()}@example.com'
        password = f'Pass-{secrets.token_urlsafe(12)}'
        status, _, body = self.api.post('/api/auth/register', {'email': email, 'password': password})
        assert status == 201, f'Failed creating test user: {status} {body}'
        self.user_ids.append(int(body['user']['id']))
        return {'email': email, 'password': password, 'token': body['access_token'], 'user': body['user']}

    def track_registered_email(self, email: str, password: str) -> None:
        status, _, body = self.api.post('/api/auth/login', {'email': email, 'password': password})
        if status == 200 and isinstance(body, dict) and 'user' in body:
            self.user_ids.append(int(body['user']['id']))

    def create_event(
        self,
        *,
        token: str,
        name_prefix: str = 'E2E Concert',
        location: str = 'Seattle, WA',
        event_type: str = 'concert',
        requires_queue: bool = False,
        queue_capacity: int = 50,
        seat_count: int = 4,
        price: float = 65.0,
        wait_for_search: bool = True,
    ) -> dict:
        st, _, venue = self.api.post(
            '/api/venues',
            {'name': f'E2E Venue {time.time_ns()}', 'location': location},
            token=token,
        )
        assert st == 201, venue
        self.venue_ids.append(int(venue['id']))

        st, _, perf = self.api.post(
            '/api/performers',
            {'name': f'E2E Performer {time.time_ns()}', 'genre': 'Indie', 'bio': 'Playwright E2E act'},
            token=token,
        )
        assert st == 201, perf
        self.performer_ids.append(int(perf['id']))

        event_date = (datetime.now(timezone.utc) + timedelta(days=12)).isoformat()
        ev_name = f'{name_prefix} {time.time_ns()}'
        st, _, ev = self.api.post(
            '/api/events',
            {
                'venue_id': venue['id'],
                'performer_id': perf['id'],
                'name': ev_name,
                'description': 'Playwright E2E test event',
                'event_type': event_type,
                'event_date': event_date,
                'requires_queue': requires_queue,
                'queue_capacity': queue_capacity,
                'seat_tiers': [{'section': 'GA', 'count': seat_count, 'price': price}],
            },
            token=token,
        )
        assert st == 201, ev
        self.event_ids.append(int(ev['id']))

        if wait_for_search:
            qs = urllib.parse.urlencode({'term': ev_name})
            self.api.poll_until(
                lambda: any(r['id'] == ev['id'] for r in (self.api.get('/search?' + qs)[2] or [])),
                timeout_s=10.0,
                description=f'CDC sync for event {ev["id"]}',
            )
        return ev

    def cleanup(self) -> None:
        if not (self.base_url.startswith('http://localhost:') or self.base_url.startswith('http://127.0.0.1:')):
            return
        sql_parts = []
        if self.user_ids:
            uids = ','.join(str(i) for i in sorted(set(self.user_ids)))
            sql_parts.append(f'DELETE FROM bookings WHERE user_id IN ({uids});')
        if self.event_ids:
            eids = ','.join(str(i) for i in sorted(set(self.event_ids)))
            sql_parts.append(f'DELETE FROM events WHERE id IN ({eids});')
        if self.venue_ids:
            vids = ','.join(str(i) for i in sorted(set(self.venue_ids)))
            sql_parts.append(f'DELETE FROM venues WHERE id IN ({vids});')
        if self.performer_ids:
            pids = ','.join(str(i) for i in sorted(set(self.performer_ids)))
            sql_parts.append(f'DELETE FROM performers WHERE id IN ({pids});')
        if self.user_ids:
            uids = ','.join(str(i) for i in sorted(set(self.user_ids)))
            sql_parts.append(f'DELETE FROM users WHERE id IN ({uids});')
        if not sql_parts:
            return
        subprocess.run(
            [
                'docker', 'compose', 'exec', '-T', 'postgres', 'psql',
                '-U', 'ticketmaster', '-d', 'ticketmaster',
                '-v', 'ON_ERROR_STOP=1', '-c', ' '.join(sql_parts),
            ],
            check=True,
            capture_output=True,
        )


@pytest.fixture
def test_data(api_client: ApiClient, e2e_config: E2EConfig):
    data = TicketmasterTestData(api_client, e2e_config.base_url)
    yield data
    data.cleanup()
