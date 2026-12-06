"""Shared database pool, Redis cache/lock client, schema initialization, and helpers."""
import json
import os
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import psycopg
from fastapi import Depends, HTTPException
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
import redis

from app.auth import optional_token_subject, token_subject, unauthorized

pool = ConnectionPool(
    os.environ['DATABASE_URL'],
    open=False,
    min_size=1,
    max_size=10,
    kwargs={'row_factory': dict_row},
)
cache = redis.Redis.from_url(
    os.environ.get('REDIS_URL', 'redis://redis:6379/0'),
    socket_connect_timeout=1,
    socket_timeout=1,
    decode_responses=True,
)

ELASTICSEARCH_URL = os.environ.get('ELASTICSEARCH_URL', 'http://elasticsearch:9200').rstrip('/')
SEARCH_BACKEND = os.environ.get('SEARCH_BACKEND', 'elasticsearch').lower()
EVENT_CACHE_TTL = int(os.environ.get('EVENT_CACHE_TTL_SECONDS', '30'))
TICKET_LOCK_TTL = int(os.environ.get('TICKET_LOCK_TTL_SECONDS', '600'))
QUEUE_ACTIVE_LIMIT = int(os.environ.get('QUEUE_ACTIVE_LIMIT', '50'))
EVENTS_INDEX = 'events'

SCHEMA_SQL = '''
CREATE TABLE IF NOT EXISTS users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_active BOOLEAN NOT NULL DEFAULT true
);

CREATE TABLE IF NOT EXISTS venues (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    location TEXT NOT NULL,
    seat_map JSONB NOT NULL DEFAULT '{"rows": ["A", "B"], "seats_per_row": 6}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS performers (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    genre TEXT NOT NULL DEFAULT 'music',
    bio TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    venue_id BIGINT NOT NULL REFERENCES venues(id),
    performer_id BIGINT NOT NULL REFERENCES performers(id),
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    event_type TEXT NOT NULL DEFAULT 'concert',
    event_date TIMESTAMPTZ NOT NULL,
    requires_queue BOOLEAN NOT NULL DEFAULT false,
    queue_capacity INT NOT NULL DEFAULT 50,
    created_by BIGINT REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tickets (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    event_id BIGINT NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    seat TEXT NOT NULL,
    section TEXT NOT NULL DEFAULT 'Main',
    price NUMERIC(10, 2) NOT NULL CHECK (price > 0),
    status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available', 'booked')),
    user_id BIGINT REFERENCES users(id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (event_id, seat)
);

CREATE TABLE IF NOT EXISTS bookings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK (status IN ('confirmed', 'cancelled')),
    total_amount NUMERIC(10, 2) NOT NULL,
    payment_intent_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS booking_tickets (
    booking_id BIGINT NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    ticket_id BIGINT NOT NULL UNIQUE REFERENCES tickets(id),
    price NUMERIC(10, 2) NOT NULL,
    PRIMARY KEY (booking_id, ticket_id)
);

CREATE TABLE IF NOT EXISTS cdc_outbox (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    aggregate_type TEXT NOT NULL,
    aggregate_id BIGINT NOT NULL,
    operation TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    processed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS events_date_type_idx ON events(event_date, event_type);
CREATE INDEX IF NOT EXISTS events_fts_idx ON events USING GIN (
    to_tsvector('english', coalesce(name, '') || ' ' || coalesce(description, '') || ' ' || coalesce(event_type, ''))
);
CREATE INDEX IF NOT EXISTS tickets_event_status_idx ON tickets(event_id, status, id);
CREATE INDEX IF NOT EXISTS bookings_user_created_idx ON bookings(user_id, created_at DESC, id);
CREATE INDEX IF NOT EXISTS cdc_outbox_unprocessed_idx ON cdc_outbox(id) WHERE processed_at IS NULL;

CREATE OR REPLACE FUNCTION emit_event_cdc() RETURNS trigger AS $$
DECLARE
    target_id BIGINT;
    op TEXT;
BEGIN
    target_id := COALESCE(NEW.id, OLD.id);
    op := CASE WHEN TG_OP = 'DELETE' THEN 'delete' ELSE 'upsert' END;
    INSERT INTO cdc_outbox (aggregate_type, aggregate_id, operation)
    VALUES ('event', target_id, op);
    PERFORM pg_notify('cdc_events', target_id::text);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS events_cdc_trigger ON events;
CREATE TRIGGER events_cdc_trigger
AFTER INSERT OR UPDATE OR DELETE ON events
FOR EACH ROW EXECUTE FUNCTION emit_event_cdc();

CREATE OR REPLACE FUNCTION emit_ticket_cdc() RETURNS trigger AS $$
DECLARE
    target_event_id BIGINT;
BEGIN
    target_event_id := COALESCE(NEW.event_id, OLD.event_id);
    INSERT INTO cdc_outbox (aggregate_type, aggregate_id, operation)
    VALUES ('event', target_event_id, 'upsert');
    PERFORM pg_notify('cdc_events', target_event_id::text);
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS tickets_cdc_trigger ON tickets;
CREATE TRIGGER tickets_cdc_trigger
AFTER INSERT OR UPDATE OR DELETE ON tickets
FOR EACH ROW EXECUTE FUNCTION emit_ticket_cdc();

CREATE OR REPLACE FUNCTION emit_venue_cdc() RETURNS trigger AS $$
DECLARE
    ev RECORD;
BEGIN
    FOR ev IN SELECT id FROM events WHERE venue_id = NEW.id LOOP
        INSERT INTO cdc_outbox (aggregate_type, aggregate_id, operation)
        VALUES ('event', ev.id, 'upsert');
        PERFORM pg_notify('cdc_events', ev.id::text);
    END LOOP;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS venues_cdc_trigger ON venues;
CREATE TRIGGER venues_cdc_trigger
AFTER UPDATE ON venues
FOR EACH ROW EXECUTE FUNCTION emit_venue_cdc();

CREATE OR REPLACE FUNCTION emit_performer_cdc() RETURNS trigger AS $$
DECLARE
    ev RECORD;
BEGIN
    FOR ev IN SELECT id FROM events WHERE performer_id = NEW.id LOOP
        INSERT INTO cdc_outbox (aggregate_type, aggregate_id, operation)
        VALUES ('event', ev.id, 'upsert');
        PERFORM pg_notify('cdc_events', ev.id::text);
    END LOOP;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS performers_cdc_trigger ON performers;
CREATE TRIGGER performers_cdc_trigger
AFTER UPDATE ON performers
FOR EACH ROW EXECUTE FUNCTION emit_performer_cdc();
'''


def _seed_initial_data(conn):
    conn.execute('SELECT pg_advisory_xact_lock(74201)')
    if conn.execute('SELECT COUNT(*) AS c FROM events').fetchone()['c'] > 0:
        return

    venues = [
        (
            'Chase Center',
            'San Francisco, CA',
            json.dumps({'rows': ['VIP', 'A', 'B'], 'seats_per_row': 4, 'base_prices': {'VIP': 195.0, 'A': 125.0, 'B': 85.0}}),
        ),
        (
            'Madison Square Garden',
            'New York, NY',
            json.dumps({'rows': ['FLOOR', 'A', 'B'], 'seats_per_row': 4, 'base_prices': {'FLOOR': 240.0, 'A': 150.0, 'B': 95.0}}),
        ),
        (
            'Hollywood Bowl',
            'Los Angeles, CA',
            json.dumps({'rows': ['BOX', 'A', 'B'], 'seats_per_row': 4, 'base_prices': {'BOX': 180.0, 'A': 110.0, 'B': 70.0}}),
        ),
    ]
    venue_ids = []
    for name, location, seat_map in venues:
        row = conn.execute(
            'INSERT INTO venues(name, location, seat_map) VALUES (%s, %s, %s::jsonb) RETURNING id',
            (name, location, seat_map),
        ).fetchone()
        venue_ids.append(row['id'])

    performers = [
        ('Aurora Echoes', 'Indie Electronic', 'Synth-driven live arena tour with immersive lighting.'),
        ('Bay Area Symphony', 'Classical', 'Full 80-piece orchestra performing modern film and classical scores.'),
        ('Neon Comedy Collective', 'Comedy', 'Stand-up showcase featuring headlining touring comedians.'),
        ('Metro United FC', 'Sports', 'Championship derby night under the stadium lights.'),
    ]
    performer_ids = []
    for name, genre, bio in performers:
        row = conn.execute(
            'INSERT INTO performers(name, genre, bio) VALUES (%s, %s, %s) RETURNING id',
            (name, genre, bio),
        ).fetchone()
        performer_ids.append(row['id'])

    seed_events = [
        (
            venue_ids[0],
            performer_ids[0],
            'Aurora Echoes: Midnight Tour',
            'High-energy electronic concert with full spatial audio and visual stage.',
            'concert',
            14,
            False,
            50,
            [('VIP', 195.0), ('A', 125.0), ('B', 85.0)],
        ),
        (
            venue_ids[1],
            performer_ids[1],
            'Bay Area Symphony: Winter Gala',
            'Orchestral evening featuring timeless symphonic favorites.',
            'concert',
            21,
            False,
            50,
            [('FLOOR', 240.0), ('A', 150.0), ('B', 95.0)],
        ),
        (
            venue_ids[2],
            performer_ids[2],
            'Neon Comedy Night Live',
            'Outdoor amphitheater stand-up comedy special.',
            'comedy',
            28,
            False,
            50,
            [('BOX', 180.0), ('A', 110.0), ('B', 70.0)],
        ),
        (
            venue_ids[0],
            performer_ids[3],
            'Metro Championship Finals',
            'High-demand finals match with virtual waiting room enabled.',
            'sports',
            35,
            True,
            25,
            [('VIP', 220.0), ('A', 140.0), ('B', 90.0)],
        ),
    ]

    for venue_id, performer_id, name, desc, event_type, days_ahead, requires_queue, queue_cap, tiers in seed_events:
        ev = conn.execute(
            '''INSERT INTO events(venue_id, performer_id, name, description, event_type, event_date, requires_queue, queue_capacity)
               VALUES (%s, %s, %s, %s, %s, now() + (%s || ' days')::interval, %s, %s) RETURNING id''',
            (venue_id, performer_id, name, desc, event_type, str(days_ahead), requires_queue, queue_cap),
        ).fetchone()
        for section, price in tiers:
            for num in range(1, 5):
                conn.execute(
                    'INSERT INTO tickets(event_id, seat, section, price) VALUES (%s, %s, %s, %s)',
                    (ev['id'], f'{section}-{num}', section, price),
                )


@asynccontextmanager
async def lifespan(app):
    pool.open(wait=True)
    if os.environ.get('SERVICE_ROLE') == 'event':
        with pool.connection() as conn:
            conn.execute(SCHEMA_SQL)
            _seed_initial_data(conn)
    yield
    pool.close()


def current_user(user_id: int = Depends(token_subject)):
    with pool.connection() as conn:
        user = conn.execute('SELECT id, email FROM users WHERE id=%s AND is_active', (user_id,)).fetchone()
    if not user:
        raise unauthorized()
    return user


def optional_user(user_id: int | None = Depends(optional_token_subject)):
    if user_id is None:
        return None
    with pool.connection() as conn:
        user = conn.execute('SELECT id, email FROM users WHERE id=%s AND is_active', (user_id,)).fetchone()
    if not user:
        raise unauthorized()
    return user


def event_cache_key(event_id: int) -> str:
    return f'tm:event:{event_id}'


def ticket_lock_key(ticket_id: int) -> str:
    return f'tm:lock:ticket:{ticket_id}'


def invalidate_event(event_id: int):
    try:
        cache.delete(event_cache_key(event_id))
    except redis.RedisError:
        pass


def es_request(method: str, path: str, payload=None, raw_body: bytes | None = None, content_type: str = 'application/json', timeout: float = 3.0):
    url = f'{ELASTICSEARCH_URL}{path}'
    data = raw_body if raw_body is not None else (json.dumps(payload).encode() if payload is not None else None)
    headers = {'Content-Type': content_type} if data is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode()) if raw else None
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        body = None
        if raw:
            try:
                body = json.loads(raw.decode())
            except ValueError:
                body = raw.decode()
        return exc.code, body


def build_event_search_doc(conn, event_id: int) -> dict | None:
    row = conn.execute(
        '''SELECT e.id, e.name, e.description, e.event_type AS type, e.event_date,
                  e.requires_queue, v.id AS venue_id, v.name AS venue_name, v.location,
                  p.id AS performer_id, p.name AS performer_name,
                  COALESCE(SUM(CASE WHEN t.status = 'available' THEN 1 ELSE 0 END), 0) AS available_tickets,
                  MIN(CASE WHEN t.status = 'available' THEN t.price END) AS min_price,
                  MAX(CASE WHEN t.status = 'available' THEN t.price END) AS max_price
           FROM events e
           JOIN venues v ON v.id = e.venue_id
           JOIN performers p ON p.id = e.performer_id
           LEFT JOIN tickets t ON t.event_id = e.id
           WHERE e.id = %s
           GROUP BY e.id, v.id, p.id''',
        (event_id,),
    ).fetchone()
    if not row:
        return None
    return {
        'id': row['id'],
        'name': row['name'],
        'description': row['description'],
        'type': row['event_type'] if 'event_type' in row else row['type'],
        'event_date': row['event_date'].astimezone(timezone.utc).isoformat(),
        'requires_queue': row['requires_queue'],
        'venue_id': row['venue_id'],
        'venue_name': row['venue_name'],
        'location': row['location'],
        'performer_id': row['performer_id'],
        'performer_name': row['performer_name'],
        'available_tickets': int(row['available_tickets']),
        'min_price': float(row['min_price']) if row['min_price'] is not None else None,
        'max_price': float(row['max_price']) if row['max_price'] is not None else None,
    }


def health():
    with pool.connection() as conn:
        conn.execute('SELECT 1')
        pending_cdc = None
        if os.environ.get('SERVICE_ROLE') == 'search':
            pending_cdc = conn.execute('SELECT COUNT(*) AS c FROM cdc_outbox WHERE processed_at IS NULL').fetchone()['c']
    try:
        cache.ping()
        cache_status = 'up'
    except redis.RedisError:
        cache_status = 'unavailable'

    result = {
        'service': os.environ['SERVICE_ROLE'],
        'database': 'up',
        'cache': cache_status,
    }
    if os.environ.get('SERVICE_ROLE') == 'search':
        if SEARCH_BACKEND == 'postgres':
            es_status = 'disabled (postgres budget mode)'
        else:
            try:
                status, _ = es_request('GET', '/_cluster/health?timeout=2s', timeout=2.0)
                es_status = 'up' if status == 200 else f'degraded ({status}); database fallback active'
            except (urllib.error.URLError, TimeoutError, OSError):
                es_status = 'unavailable; database fallback active'
        result['elasticsearch'] = es_status
        result['cdc_pending_events'] = pending_cdc
    return result
