"""Local-only service isolation drill across event, search, booking, and elasticsearch."""
import secrets
import subprocess
import time
from integration import BASE, DEFAULT_LOCAL_BASE, request

if BASE != DEFAULT_LOCAL_BASE:
    raise SystemExit('This drill targets only the local Compose stack.')


def compose(*args):
    subprocess.run(['docker', 'compose', *args], check=True, capture_output=True)


def ready(service):
    for _ in range(30):
        if request('/health/' + service)[0] == 200:
            return
        time.sleep(1)
    raise AssertionError(service + ' did not recover')


creds = {'email': f'isolation-{time.time_ns()}@example.com', 'password': secrets.token_urlsafe(24)}
status, _, session = request('/api/auth/register', 'POST', creds)
assert status == 201, status
token = session['access_token']
user_id = int(session['user']['id'])

try:
    st, _, events = request('/api/events')
    assert st == 200 and events, events
    ev_id = events[0]['id']

    # 1. Stop booking: search, event viewing, and static UI still work.
    compose('stop', 'booking')
    assert request('/health/booking')[0] in (502, 503, 504)
    assert request('/health/event')[0] == 200
    assert request('/health/search')[0] == 200
    assert request('/search?term=Aurora')[0] == 200
    assert request(f'/api/events/{ev_id}')[0] == 200
    assert request('/') [0] == 200
    compose('start', 'booking')
    ready('booking')

    # 2. Stop search: event viewing and booking still work.
    compose('stop', 'search')
    assert request('/health/search')[0] in (502, 503, 504)
    assert request('/health/event')[0] == 200
    assert request('/health/booking')[0] == 200
    st, _, ev = request(f'/api/events/{ev_id}')
    assert st == 200
    avail_ticket = next(t['id'] for t in ev['tickets'] if t['status'] == 'available')
    assert request('/api/bookings/reserve', 'POST', {'ticket_id': avail_ticket}, token=token)[0] == 200
    assert request('/api/bookings/release', 'POST', {'ticket_id': avail_ticket}, token=token)[0] == 200
    compose('start', 'search')
    ready('search')

    # 3. Stop event: search and booking (with existing JWT) still work.
    compose('stop', 'event')
    assert request('/health/event')[0] in (502, 503, 504)
    assert request('/health/search')[0] == 200
    assert request('/health/booking')[0] == 200
    assert request('/search?term=Aurora')[0] == 200
    assert request('/api/bookings/reserve', 'POST', {'ticket_id': avail_ticket}, token=token)[0] == 200
    assert request('/api/bookings/release', 'POST', {'ticket_id': avail_ticket}, token=token)[0] == 200
    compose('start', 'event')
    ready('event')

    # 4. Stop elasticsearch: search degrades gracefully to PostgreSQL fallback.
    compose('stop', 'elasticsearch')
    st, _, search_health = request('/health/search')
    assert st == 200 and search_health['database'] == 'up', search_health
    st, _, fallback_rows = request('/search?term=Aurora')
    assert st == 200 and len(fallback_rows) >= 1, fallback_rows
    compose('start', 'elasticsearch')

    print('PASS: search, event, and booking survive sibling outages; search falls back to PostgreSQL when Elasticsearch is stopped.')
finally:
    compose('start', 'elasticsearch', 'event', 'search', 'booking', 'cdc')
    ready('event')
    ready('search')
    ready('booking')
    compose(
        'exec', '-T', 'postgres', 'psql', '-U', 'ticketmaster', '-d', 'ticketmaster',
        '-v', 'ON_ERROR_STOP=1', '-c', f'DELETE FROM users WHERE id={user_id};',
    )
