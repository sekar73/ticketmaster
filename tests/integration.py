"""Live integration checks for Ticketmaster services through Nginx gateway."""
import base64
import concurrent.futures
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

def _local_default_base():
    port = os.environ.get('PORT')
    if not port and Path('.env').exists():
        env = dict(line.split('=', 1) for line in Path('.env').read_text().splitlines() if '=' in line)
        port = env.get('PORT')
    return f"http://localhost:{port or '8000'}"


DEFAULT_LOCAL_BASE = _local_default_base()
BASE = os.environ.get('TEST_BASE_URL', DEFAULT_LOCAL_BASE)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(NoRedirect)


def request(path, method='GET', body=None, token=None, headers=None):
    req_headers = {'Content-Type': 'application/json'}
    if token:
        req_headers['Authorization'] = 'Bearer ' + token
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
        headers=req_headers,
    )
    try:
        response = opener.open(req, timeout=30)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        raw = response.read()
        ctype = response.headers.get_content_type()
        parsed = json.loads(raw) if raw and ctype == 'application/json' else raw
        return response.status, response.headers, parsed


def signed_token(claims, secret, algorithm='HS256'):
    def encode(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b'=')

    content = encode({'alg': algorithm, 'typ': 'JWT'}) + b'.' + encode(claims)
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), content, hashlib.sha256).digest()).rstrip(b'=')
    return (content + b'.' + sig).decode()


class Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = secrets.token_urlsafe(24)
        cls.email = f'integration-{time.time_ns()}@example.com'
        status, _, session = request('/api/auth/register', 'POST', {'email': cls.email, 'password': cls.password})
        if status != 201:
            raise AssertionError(session)
        cls.token = session['access_token']
        cls.user = session['user']

        cls.other_email = f'other-{time.time_ns()}@example.com'
        status, _, other = request('/api/auth/register', 'POST', {'email': cls.other_email, 'password': cls.password})
        if status != 201:
            raise AssertionError(other)
        cls.other_token = other['access_token']
        cls.other_user = other['user']
        cls.created_event_ids = []
        cls.created_venue_ids = []
        cls.created_performer_ids = []

    @classmethod
    def tearDownClass(cls):
        if BASE == DEFAULT_LOCAL_BASE:
            uids = f"{int(cls.user['id'])},{int(cls.other_user['id'])}"
            sql_parts = [
                f'DELETE FROM bookings WHERE user_id IN ({uids});',
            ]
            if cls.created_event_ids:
                eids = ','.join(str(int(e)) for e in cls.created_event_ids)
                sql_parts.append(f'DELETE FROM events WHERE id IN ({eids});')
            if cls.created_venue_ids:
                vids = ','.join(str(int(v)) for v in cls.created_venue_ids)
                sql_parts.append(f'DELETE FROM venues WHERE id IN ({vids});')
            if cls.created_performer_ids:
                pids = ','.join(str(int(p)) for p in cls.created_performer_ids)
                sql_parts.append(f'DELETE FROM performers WHERE id IN ({pids});')
            sql_parts.append(f'DELETE FROM users WHERE id IN ({uids});')
            subprocess.run(
                [
                    'docker', 'compose', 'exec', '-T', 'postgres', 'psql',
                    '-U', 'ticketmaster', '-d', 'ticketmaster',
                    '-v', 'ON_ERROR_STOP=1', '-c', ' '.join(sql_parts),
                ],
                check=True,
                capture_output=True,
            )

    def create_test_event(self, name_prefix='Test Concert', requires_queue=False, queue_capacity=50, seat_count=4):
        st, _, venue = request(
            '/api/venues',
            'POST',
            {'name': f'Venue {time.time_ns()}', 'location': 'Austin, TX'},
            token=self.token,
        )
        self.assertEqual(st, 201, venue)
        self.created_venue_ids.append(venue['id'])

        st, _, perf = request(
            '/api/performers',
            'POST',
            {'name': f'Performer {time.time_ns()}', 'genre': 'Rock', 'bio': 'Live test act'},
            token=self.token,
        )
        self.assertEqual(st, 201, perf)
        self.created_performer_ids.append(perf['id'])

        event_date = (datetime.now(timezone.utc) + timedelta(days=10)).isoformat()
        st, _, ev = request(
            '/api/events',
            'POST',
            {
                'venue_id': venue['id'],
                'performer_id': perf['id'],
                'name': f'{name_prefix} {time.time_ns()}',
                'description': 'Integration test live event',
                'event_type': 'concert',
                'event_date': event_date,
                'requires_queue': requires_queue,
                'queue_capacity': queue_capacity,
                'seat_tiers': [{'section': 'GA', 'count': seat_count, 'price': 55.0}],
            },
            token=self.token,
        )
        self.assertEqual(st, 201, ev)
        self.created_event_ids.append(ev['id'])
        return ev

    def test_registration_login(self):
        self.assertEqual(request('/api/auth/me', token=self.token)[2], self.user)
        creds = {'email': self.email.upper(), 'password': self.password}
        self.assertEqual(request('/api/auth/register', 'POST', creds)[0], 409)
        status, _, session = request('/api/auth/login', 'POST', creds)
        self.assertEqual(status, 200)
        self.assertEqual(request('/api/auth/me', token=session['access_token'])[2], self.user)
        self.assertEqual(request('/api/auth/login', 'POST', {'email': self.email, 'password': 'wrong-password-123'})[0], 401)
        self.assertEqual(request('/api/auth/register', 'POST', {'email': 'bad-email', 'password': self.password})[0], 422)
        self.assertEqual(request('/api/auth/register', 'POST', {'email': self.email, 'password': 'short'})[0], 422)

    def test_jwt_rejection_and_claims(self):
        for bad in ['not-a-token', self.token[:-8] + 'tampered']:
            self.assertEqual(request('/api/bookings', token=bad)[0], 401)
            self.assertEqual(request('/api/bookings/reserve', 'POST', {'ticket_id': 1}, token=bad)[0], 401)
        if BASE != DEFAULT_LOCAL_BASE:
            return
        env = dict(line.split('=', 1) for line in Path('.env').read_text().splitlines() if '=' in line)
        secret = env['JWT_SECRET']
        claims = {
            'sub': str(self.user['id']),
            'iat': int(time.time()) - 60,
            'exp': int(time.time()) + 60,
            'iss': 'ticketmaster-lab',
            'aud': 'ticketmaster-api',
        }
        self.assertEqual(request('/api/auth/me', token=signed_token(claims, secret))[0], 200)
        for override in [
            {'exp': int(time.time()) - 1},
            {'aud': 'wrong-api'},
            {'iss': 'wrong-issuer'},
            {'sub': '999999999999'},
        ]:
            self.assertEqual(request('/api/bookings', token=signed_token({**claims, **override}, secret))[0], 401)
        no_exp = {k: v for k, v in claims.items() if k != 'exp'}
        self.assertEqual(request('/api/bookings', token=signed_token(no_exp, secret))[0], 401)
        self.assertEqual(request('/api/bookings', token=signed_token(claims, secret, 'none'))[0], 401)

    def test_search_and_cdc_sync(self):
        st, _, seeded = request('/search?term=Aurora&location=San%20Francisco&type=concert')
        self.assertEqual(st, 200, seeded)
        self.assertTrue(any('Aurora' in row['name'] for row in seeded), seeded)

        ev = self.create_test_event(name_prefix='CDC Sync Show')
        date_str = ev['event_date'][:10]
        found = False
        for _ in range(20):
            qs = urllib.parse.urlencode({'term': ev['name'], 'location': 'Austin', 'type': 'concert', 'date': date_str})
            st, _, rows = request('/search?' + qs)
            if st == 200 and any(r['id'] == ev['id'] for r in rows):
                found = True
                break
            time.sleep(0.4)
        self.assertTrue(found, f"CDC did not sync new event {ev['id']} to search index in time")

    def test_view_event_and_redis_cache(self):
        ev = self.create_test_event(name_prefix='Cache Check')
        st, _, first = request(f"/api/events/{ev['id']}")
        self.assertEqual(st, 200)
        self.assertFalse(first['cache_hit'])
        st, _, second = request(f"/api/events/{ev['id']}")
        self.assertEqual(st, 200)
        self.assertTrue(second['cache_hit'])
        self.assertEqual(len(second['tickets']), 4)

    def test_reserve_lock_concurrency_and_confirm_stripe(self):
        ev = self.create_test_event(name_prefix='Booking Flow', seat_count=3)
        t1 = ev['tickets'][0]['id']
        t2 = ev['tickets'][1]['id']

        st, _, res = request('/api/bookings/reserve', 'POST', {'ticket_id': t1}, token=self.token)
        self.assertEqual(st, 200, res)
        self.assertEqual(res['lock_ttl_seconds'], 600)

        # Second user cannot steal lock
        st, _, conflict = request('/api/bookings/reserve', 'POST', {'ticket_id': t1}, token=self.other_token)
        self.assertEqual(st, 409, conflict)

        # Event view overlays Redis lock status
        st, _, viewed_other = request(f"/api/events/{ev['id']}", token=self.other_token)
        self.assertEqual(st, 200)
        t1_view = next(t for t in viewed_other['tickets'] if t['id'] == t1)
        self.assertEqual(t1_view['status'], 'reserved')
        self.assertFalse(t1_view['locked_by_me'])

        # Declined Stripe card does not book ticket
        st, _, declined = request(
            '/api/bookings/confirm',
            'POST',
            {'ticket_id': t1, 'payment_details': {'payment_method': 'tok_chargeDeclined'}},
            token=self.token,
        )
        self.assertEqual(st, 402, declined)

        # Confirm with valid mock Stripe payment
        st, _, booking = request(
            '/api/bookings/confirm',
            'POST',
            {'ticket_id': t1, 'payment_details': {'payment_method': 'pm_card_visa', 'currency': 'usd'}},
            token=self.token,
        )
        self.assertEqual(st, 201, booking)
        self.assertTrue(booking['payment_intent_id'].startswith('pi_mock_'))
        self.assertEqual(booking['total_amount'], 55.0)

        # Booking ownership: other user gets 404
        self.assertEqual(request(f"/api/bookings/{booking['id']}", token=self.other_token)[0], 404)
        self.assertEqual(request(f"/api/bookings/{booking['id']}", token=self.token)[0], 200)

        # Concurrent reserve race on t2: one succeeds, others get 409
        tokens = [self.token, self.other_token] * 3
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(
                    lambda tok: request('/api/bookings/reserve', 'POST', {'ticket_id': t2}, token=tok)[0],
                    tokens,
                )
            )
        self.assertIn(200, results)
        self.assertIn(409, results)

    def test_release_lock(self):
        ev = self.create_test_event(name_prefix='Release Lock', seat_count=2)
        t1 = ev['tickets'][0]['id']
        self.assertEqual(request('/api/bookings/reserve', 'POST', {'ticket_id': t1}, token=self.token)[0], 200)
        st, _, rel_other = request('/api/bookings/release', 'POST', {'ticket_id': t1}, token=self.other_token)
        self.assertEqual(st, 200)
        self.assertEqual(rel_other['released'], 0)
        st, _, rel_own = request('/api/bookings/release', 'POST', {'ticket_id': t1}, token=self.token)
        self.assertEqual(st, 200)
        self.assertEqual(rel_own['released'], 1)
        self.assertEqual(request('/api/bookings/reserve', 'POST', {'ticket_id': t1}, token=self.other_token)[0], 200)

    def test_virtual_waiting_queue(self):
        ev = self.create_test_event(name_prefix='High Demand', requires_queue=True, queue_capacity=1, seat_count=2)
        t1 = ev['tickets'][0]['id']
        t2 = ev['tickets'][1]['id']

        # Reserving without queue admission returns 428
        self.assertEqual(request('/api/bookings/reserve', 'POST', {'ticket_id': t1}, token=self.token)[0], 428)

        # User 1 admitted immediately (capacity=1)
        st, _, q1 = request(f"/api/queue/{ev['id']}/join", 'POST', token=self.token)
        self.assertEqual(st, 200, q1)
        self.assertEqual(q1['status'], 'admitted')
        q1_token = q1['queue_token']

        # User 2 waits at position 1
        st, _, q2 = request(f"/api/queue/{ev['id']}/join", 'POST', token=self.other_token)
        self.assertEqual(st, 200, q2)
        self.assertEqual(q2['status'], 'waiting')
        self.assertEqual(q2['position'], 1)

        # User 1 reserves & confirms, releasing queue slot
        self.assertEqual(
            request(
                '/api/bookings/reserve',
                'POST',
                {'ticket_id': t1},
                token=self.token,
                headers={'X-Queue-Token': q1_token},
            )[0],
            200,
        )
        self.assertEqual(
            request(
                '/api/bookings/confirm',
                'POST',
                {'ticket_id': t1, 'payment_details': {'payment_method': 'pm_card_visa'}},
                token=self.token,
            )[0],
            201,
        )

        # User 2 is now promoted
        st, _, q2_after = request(f"/api/queue/{ev['id']}/status", token=self.other_token)
        self.assertEqual(st, 200, q2_after)
        self.assertEqual(q2_after['status'], 'admitted')
        self.assertEqual(
            request(
                '/api/bookings/reserve',
                'POST',
                {'ticket_id': t2, 'queue_token': q2_after['queue_token']},
                token=self.other_token,
            )[0],
            200,
        )

    def test_gateway_service_routes(self):
        self.assertEqual(request('/health/event')[2]['service'], 'event')
        self.assertEqual(request('/health/search')[2]['service'], 'search')
        self.assertEqual(request('/health/booking')[2]['service'], 'booking')

        event_schema = request('/event/openapi.json')[2]
        search_schema = request('/search/openapi.json')[2]
        booking_schema = request('/booking/openapi.json')[2]

        self.assertIn('/api/events/{event_id}', event_schema['paths'])
        self.assertNotIn('/api/bookings/reserve', event_schema['paths'])
        self.assertIn('/search', search_schema['paths'])
        self.assertNotIn('/api/auth/login', search_schema['paths'])
        self.assertIn('/api/bookings/reserve', booking_schema['paths'])
        self.assertNotIn('/search', booking_schema['paths'])

        for doc_path in ('/docs', '/event/docs', '/search/docs', '/booking/docs'):
            self.assertEqual(request(doc_path)[0], 200)

        st, headers, _ = request('/static/app.js')
        self.assertEqual(st, 200)
        self.assertEqual(headers.get('X-CDN-Cache'), 'EDGE')


if __name__ == '__main__':
    unittest.main(verbosity=2)
