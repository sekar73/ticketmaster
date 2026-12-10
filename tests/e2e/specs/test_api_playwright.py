"""Playwright APIRequestContext tests for Ticketmaster gateway, auth, search, event, and booking APIs."""
import concurrent.futures
import secrets
import time
from datetime import datetime, timedelta, timezone

import pytest


@pytest.mark.api
def test_api_health_and_gateway_openapi_routes(playwright_api):
    for endpoint, role in (
        ('/health', 'event'),
        ('/health/event', 'event'),
        ('/health/search', 'search'),
        ('/health/booking', 'booking'),
    ):
        st, _, body = playwright_api.get(endpoint)
        assert st == 200, (endpoint, body)
        assert body['service'] == role
        assert body['database'] == 'up'

    st, _, event_schema = playwright_api.get('/event/openapi.json')
    assert st == 200
    assert '/api/events/{event_id}' in event_schema['paths']
    assert '/api/bookings/reserve' not in event_schema['paths']

    st, _, search_schema = playwright_api.get('/search/openapi.json')
    assert st == 200
    assert '/search' in search_schema['paths']
    assert '/api/auth/login' not in search_schema['paths']

    st, _, booking_schema = playwright_api.get('/booking/openapi.json')
    assert st == 200
    assert '/api/bookings/reserve' in booking_schema['paths']
    assert '/search' not in booking_schema['paths']

    st, headers, _ = playwright_api.get('/static/app.js')
    assert st == 200
    assert headers.get('x-cdn-cache') == 'EDGE'

    st, _, _ = playwright_api.get('/favicon.ico')
    assert st == 204


@pytest.mark.api
def test_api_auth_register_login_me_and_jwt_rejection(playwright_api, test_data):
    email = f'pw-api-{time.time_ns()}@example.com'
    password = f'ApiPass-{secrets.token_urlsafe(12)}'

    st, _, reg = playwright_api.post('/api/auth/register', {'email': email, 'password': password})
    assert st == 201, reg
    test_data.user_ids.append(int(reg['user']['id']))
    token = reg['access_token']

    # Duplicate email returns 409; case-insensitive login returns 200
    st, _, _ = playwright_api.post('/api/auth/register', {'email': email.upper(), 'password': password})
    assert st == 409

    st, _, logged = playwright_api.post('/api/auth/login', {'email': email.upper(), 'password': password})
    assert st == 200, logged

    st, _, me = playwright_api.get('/api/auth/me', token=logged['access_token'])
    assert st == 200
    assert me == reg['user']

    # Invalid credentials & validation errors
    assert playwright_api.post('/api/auth/login', {'email': email, 'password': 'wrong-password-123'})[0] == 401
    assert playwright_api.post('/api/auth/register', {'email': 'not-an-email', 'password': password})[0] == 422
    assert playwright_api.post('/api/auth/register', {'email': email, 'password': 'short'})[0] == 422

    # Missing or tampered JWT rejected
    assert playwright_api.get('/api/bookings')[0] == 401
    assert playwright_api.get('/api/bookings', token=token[:-6] + 'tamper')[0] == 401


@pytest.mark.api
def test_api_search_filters_and_cdc_sync(playwright_api, test_data):
    user = test_data.register_user(prefix='pwsearch')
    ev = test_data.create_event(
        token=user['token'],
        name_prefix='Playwright API Rock',
        location='Chicago, IL',
        event_type='concert',
        wait_for_search=False,
    )
    event_date_only = ev['event_date'][:10]

    rows = playwright_api.poll_until(
        lambda: [
            r for r in (
                playwright_api.get(
                    '/search',
                    params={
                        'term': ev['name'],
                        'location': 'Chicago',
                        'type': 'concert',
                        'date': event_date_only,
                    },
                )[2] or []
            )
            if r['id'] == ev['id']
        ],
        timeout_s=10.0,
        description='CDC sync via Playwright API',
    )
    assert len(rows) == 1
    doc = rows[0]
    assert doc['venue_name']
    assert doc['performer_name']
    assert doc['available_tickets'] == 4
    assert doc['min_price'] == 65.0


@pytest.mark.api
def test_api_event_view_redis_cache_and_owner_crud(playwright_api, test_data):
    owner = test_data.register_user(prefix='pwowner')
    other = test_data.register_user(prefix='pwother')
    ev = test_data.create_event(token=owner['token'], name_prefix='Playwright Cache CRUD', wait_for_search=False)

    # First view misses Redis cache, second hits
    st, _, first = playwright_api.get(f"/api/events/{ev['id']}")
    assert st == 200
    assert first['cache_hit'] is False

    st, _, second = playwright_api.get(f"/api/events/{ev['id']}")
    assert st == 200
    assert second['cache_hit'] is True

    future_date = (datetime.now(timezone.utc) + timedelta(days=20)).isoformat()
    update_payload = {
        'name': f"Updated {ev['name']}",
        'description': 'Updated via Playwright API',
        'event_type': 'theater',
        'event_date': future_date,
        'requires_queue': False,
        'queue_capacity': 40,
    }

    # Non-owner update/delete returns 404
    assert playwright_api.put(f"/api/events/{ev['id']}", update_payload, token=other['token'])[0] == 404
    assert playwright_api.delete(f"/api/events/{ev['id']}", token=other['token'])[0] == 404

    # Owner update invalidates Redis cache and returns updated event
    st, _, updated = playwright_api.put(f"/api/events/{ev['id']}", update_payload, token=owner['token'])
    assert st == 200, updated
    assert updated['type'] == 'theater'

    st, _, refetched = playwright_api.get(f"/api/events/{ev['id']}")
    assert st == 200
    assert refetched['cache_hit'] is False
    assert refetched['name'] == update_payload['name']

    # Owner deletes unbooked event
    assert playwright_api.delete(f"/api/events/{ev['id']}", token=owner['token'])[0] == 204
    assert playwright_api.get(f"/api/events/{ev['id']}")[0] == 404


@pytest.mark.api
def test_api_reserve_lock_release_stripe_decline_and_confirm(playwright_api, api_client, test_data):
    user_a = test_data.register_user(prefix='pwbuyer')
    user_b = test_data.register_user(prefix='pwrival')
    ev = test_data.create_event(
        token=user_a['token'],
        name_prefix='Playwright Booking API',
        seat_count=3,
        price=80.0,
        wait_for_search=False,
    )
    t1, t2, t3 = ev['tickets'][0]['id'], ev['tickets'][1]['id'], ev['tickets'][2]['id']

    # Reserve -> Redis lock 600s
    st, _, res = playwright_api.post('/api/bookings/reserve', {'ticket_id': t1}, token=user_a['token'])
    assert st == 200, res
    assert res['lock_ttl_seconds'] == 600

    # Rival cannot reserve locked ticket
    assert playwright_api.post('/api/bookings/reserve', {'ticket_id': t1}, token=user_b['token'])[0] == 409

    # Release and re-reserve
    st, _, rel = playwright_api.post('/api/bookings/release', {'ticket_id': t1}, token=user_a['token'])
    assert st == 200 and rel['released'] == 1
    assert playwright_api.post('/api/bookings/reserve', {'ticket_id': t1}, token=user_a['token'])[0] == 200

    # Declined Stripe card leaves ticket available & lock intact
    st, _, declined = playwright_api.post(
        '/api/bookings/confirm',
        {'ticket_id': t1, 'payment_details': {'payment_method': 'tok_chargeDeclined'}},
        token=user_a['token'],
    )
    assert st == 402, declined

    # Valid Stripe confirmation creates booking
    st, _, booking = playwright_api.post(
        '/api/bookings/confirm',
        {'ticket_id': t1, 'payment_details': {'payment_method': 'pm_card_visa', 'currency': 'usd'}},
        token=user_a['token'],
    )
    assert st == 201, booking
    assert booking['total_amount'] == 80.0
    assert booking['payment_intent_id'].startswith('pi_mock_')

    # Double booking rejected & event deletion with confirmed booking rejected
    assert playwright_api.post('/api/bookings/reserve', {'ticket_id': t1}, token=user_b['token'])[0] == 409
    assert playwright_api.delete(f"/api/events/{ev['id']}", token=user_a['token'])[0] == 409

    # Owner-only booking retrieval
    assert playwright_api.get(f"/api/bookings/{booking['id']}", token=user_a['token'])[0] == 200
    assert playwright_api.get(f"/api/bookings/{booking['id']}", token=user_b['token'])[0] == 404
    st, _, my_bookings = playwright_api.get('/api/bookings', token=user_a['token'])
    assert st == 200 and any(b['id'] == booking['id'] for b in my_bookings)

    # Concurrent reserve race across threads (using thread-safe ApiClient)
    tokens = [user_a['token'], user_b['token']] * 3
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(
            pool.map(lambda tok: api_client.post('/api/bookings/reserve', {'ticket_id': t2}, token=tok)[0], tokens)
        )
    assert 200 in statuses and 409 in statuses

    # Multi-ticket reserve + confirm
    assert playwright_api.post('/api/bookings/reserve', {'ticket_ids': [t3]}, token=user_b['token'])[0] == 200
    st, _, b2 = playwright_api.post(
        '/api/bookings/confirm',
        {'ticket_ids': [t3], 'payment_details': {'payment_method': 'pm_card_visa'}},
        token=user_b['token'],
    )
    assert st == 201, b2


@pytest.mark.api
def test_api_virtual_waiting_queue_lifecycle(playwright_api, test_data):
    user_a = test_data.register_user(prefix='pwqa')
    user_b = test_data.register_user(prefix='pwqb')
    ev = test_data.create_event(
        token=user_a['token'],
        name_prefix='Playwright Queue API',
        event_type='sports',
        requires_queue=True,
        queue_capacity=1,
        seat_count=2,
        wait_for_search=False,
    )
    t1, t2 = ev['tickets'][0]['id'], ev['tickets'][1]['id']

    # Unqueued reserve rejected
    assert playwright_api.post('/api/bookings/reserve', {'ticket_id': t1}, token=user_a['token'])[0] == 428

    # User A joins -> admitted; User B joins -> waiting #1
    st, _, qa = playwright_api.post(f"/api/queue/{ev['id']}/join", token=user_a['token'])
    assert st == 200 and qa['status'] == 'admitted'

    st, _, qb = playwright_api.post(f"/api/queue/{ev['id']}/join", token=user_b['token'])
    assert st == 200 and qb['status'] == 'waiting' and qb['position'] == 1

    # User A reserves with X-Queue-Token and confirms, freeing slot
    assert playwright_api.post(
        '/api/bookings/reserve',
        {'ticket_id': t1},
        token=user_a['token'],
        headers={'X-Queue-Token': qa['queue_token']},
    )[0] == 200
    assert playwright_api.post(
        '/api/bookings/confirm',
        {'ticket_id': t1, 'payment_details': {'payment_method': 'pm_card_visa'}},
        token=user_a['token'],
    )[0] == 201

    # User B promoted and leaves cleanly after booking
    st, _, qb_after = playwright_api.get(f"/api/queue/{ev['id']}/status", token=user_b['token'])
    assert st == 200 and qb_after['status'] == 'admitted'
    assert playwright_api.post(
        '/api/bookings/reserve',
        {'ticket_id': t2, 'queue_token': qb_after['queue_token']},
        token=user_b['token'],
    )[0] == 200
    assert playwright_api.delete(f"/api/queue/{ev['id']}/leave", token=user_b['token'])[0] == 204
