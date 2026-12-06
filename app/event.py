"""Event service: authentication, schema init, event viewing (Redis cache-aside), and catalog management."""
import json
import os
from datetime import datetime, timezone

os.environ.setdefault('SERVICE_ROLE', 'event')

import psycopg
import redis
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.auth import Credentials, hash_password, issue_token, verify_password
from app.common import (
    EVENT_CACHE_TTL,
    cache,
    current_user,
    event_cache_key,
    health,
    invalidate_event,
    lifespan,
    optional_user,
    pool,
    ticket_lock_key,
)

app = FastAPI(
    title='Ticketmaster Event Service',
    lifespan=lifespan,
    docs_url='/event/docs',
    openapi_url='/event/openapi.json',
    redoc_url=None,
)
app.get('/health')(health)


class VenueCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    location: str = Field(min_length=2, max_length=160)
    seat_map: dict = Field(default_factory=lambda: {'rows': ['A', 'B'], 'seats_per_row': 4})


class PerformerCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    genre: str = Field(default='music', min_length=2, max_length=60)
    bio: str = Field(default='', max_length=1000)


class SeatTier(BaseModel):
    section: str = Field(min_length=1, max_length=32)
    count: int = Field(ge=1, le=50)
    price: float = Field(gt=0, le=100000)


class EventCreate(BaseModel):
    venue_id: int = Field(gt=0)
    performer_id: int = Field(gt=0)
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(default='', max_length=2000)
    event_type: str = Field(default='concert', min_length=2, max_length=40)
    event_date: datetime
    requires_queue: bool = False
    queue_capacity: int = Field(default=50, ge=1, le=10000)
    seat_tiers: list[SeatTier] = Field(
        default_factory=lambda: [
            SeatTier(section='VIP', count=4, price=150.0),
            SeatTier(section='GA', count=6, price=75.0),
        ]
    )

    @field_validator('event_date')
    @classmethod
    def future_date(cls, value: datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        if value <= datetime.now(timezone.utc):
            raise ValueError('event_date must be in the future')
        return value


class EventUpdate(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    description: str = Field(default='', max_length=2000)
    event_type: str = Field(default='concert', min_length=2, max_length=40)
    event_date: datetime
    requires_queue: bool = False
    queue_capacity: int = Field(default=50, ge=1, le=10000)

    @field_validator('event_date')
    @classmethod
    def future_date(cls, value: datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        if value <= datetime.now(timezone.utc):
            raise ValueError('event_date must be in the future')
        return value


@app.post('/api/auth/register', status_code=201)
def register(credentials: Credentials):
    password_hash = hash_password(credentials.password)
    with pool.connection() as conn:
        user = conn.execute(
            'INSERT INTO users(email, password_hash) VALUES (%s, %s) ON CONFLICT DO NOTHING RETURNING id, email',
            (credentials.email, password_hash),
        ).fetchone()
    if not user:
        raise HTTPException(409, 'Email already registered')
    return issue_token(user)


@app.post('/api/auth/login')
def login(credentials: Credentials):
    with pool.connection() as conn:
        user = conn.execute('SELECT * FROM users WHERE email=%s', (credentials.email,)).fetchone()
    valid = verify_password(credentials.password, user['password_hash'] if user else None)
    if not user or not valid or not user['is_active']:
        raise HTTPException(401, 'Invalid email or password', headers={'WWW-Authenticate': 'Bearer'})
    return issue_token(user)


@app.get('/api/auth/me')
def me(user: dict = Depends(current_user)):
    return user


@app.get('/api/venues')
def list_venues():
    with pool.connection() as conn:
        return list(conn.execute('SELECT id, name, location, seat_map, created_at FROM venues ORDER BY id'))


@app.post('/api/venues', status_code=201)
def create_venue(body: VenueCreate, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        return conn.execute(
            'INSERT INTO venues(name, location, seat_map) VALUES (%s, %s, %s::jsonb) RETURNING id, name, location, seat_map, created_at',
            (body.name, body.location, json.dumps(body.seat_map)),
        ).fetchone()


@app.get('/api/performers')
def list_performers():
    with pool.connection() as conn:
        return list(conn.execute('SELECT id, name, genre, bio, created_at FROM performers ORDER BY id'))


@app.post('/api/performers', status_code=201)
def create_performer(body: PerformerCreate, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        return conn.execute(
            'INSERT INTO performers(name, genre, bio) VALUES (%s, %s, %s) RETURNING id, name, genre, bio, created_at',
            (body.name, body.genre, body.bio),
        ).fetchone()


@app.get('/api/events')
def list_events(limit: int = 50, offset: int = 0):
    if offset < 0 or not 1 <= limit <= 100:
        raise HTTPException(422, 'Invalid pagination parameters')
    with pool.connection() as conn:
        rows = conn.execute(
            '''SELECT e.id, e.name, e.description, e.event_type AS type, e.event_date,
                      e.requires_queue, e.queue_capacity, e.venue_id, v.name AS venue_name,
                      v.location, e.performer_id, p.name AS performer_name,
                      COALESCE(SUM(CASE WHEN t.status = 'available' THEN 1 ELSE 0 END), 0) AS available_tickets,
                      MIN(t.price)::float AS min_price,
                      MAX(t.price)::float AS max_price
               FROM events e
               JOIN venues v ON v.id = e.venue_id
               JOIN performers p ON p.id = e.performer_id
               LEFT JOIN tickets t ON t.event_id = e.id
               GROUP BY e.id, v.id, p.id
               ORDER BY e.event_date ASC, e.id ASC
               LIMIT %s OFFSET %s''',
            (limit, offset),
        ).fetchall()
    return list(rows)


def _fetch_event_bundle_from_db(event_id: int) -> dict | None:
    with pool.connection() as conn:
        ev = conn.execute(
            '''SELECT e.id, e.name, e.description, e.event_type AS type, e.event_date,
                      e.requires_queue, e.queue_capacity, e.created_by, e.created_at,
                      v.id AS venue_id, v.name AS venue_name, v.location AS venue_location, v.seat_map AS venue_seat_map,
                      p.id AS performer_id, p.name AS performer_name, p.genre AS performer_genre, p.bio AS performer_bio
               FROM events e
               JOIN venues v ON v.id = e.venue_id
               JOIN performers p ON p.id = e.performer_id
               WHERE e.id = %s''',
            (event_id,),
        ).fetchone()
        if not ev:
            return None
        tickets = conn.execute(
            'SELECT id, event_id, seat, section, price::float AS price, status, user_id FROM tickets WHERE event_id = %s ORDER BY id',
            (event_id,),
        ).fetchall()

    return {
        'id': ev['id'],
        'name': ev['name'],
        'description': ev['description'],
        'type': ev['type'],
        'event_date': ev['event_date'].astimezone(timezone.utc).isoformat(),
        'requires_queue': ev['requires_queue'],
        'queue_capacity': ev['queue_capacity'],
        'created_by': ev['created_by'],
        'venue': {
            'id': ev['venue_id'],
            'name': ev['venue_name'],
            'location': ev['venue_location'],
            'seat_map': ev['venue_seat_map'],
        },
        'performer': {
            'id': ev['performer_id'],
            'name': ev['performer_name'],
            'genre': ev['performer_genre'],
            'bio': ev['performer_bio'],
        },
        'tickets': list(tickets),
    }


def _apply_live_ticket_locks(bundle: dict, viewer: dict | None) -> dict:
    tickets = bundle.get('tickets', [])
    lock_owners: list[str | None] = [None] * len(tickets)
    if tickets:
        try:
            lock_owners = cache.mget([ticket_lock_key(t['id']) for t in tickets])
        except redis.RedisError:
            lock_owners = [None] * len(tickets)

    viewer_id = str(viewer['id']) if viewer else None
    rendered_tickets = []
    available_count = 0
    for ticket, lock_owner in zip(tickets, lock_owners):
        effective_status = ticket['status']
        locked_by_me = False
        if effective_status == 'available' and lock_owner is not None:
            effective_status = 'reserved'
            locked_by_me = viewer_id is not None and lock_owner == viewer_id
        elif effective_status == 'available':
            available_count += 1

        owned_by_me = viewer is not None and ticket.get('user_id') == viewer['id']
        rendered_tickets.append(
            {
                'id': ticket['id'],
                'event_id': ticket['event_id'],
                'seat': ticket['seat'],
                'section': ticket['section'],
                'price': ticket['price'],
                'status': effective_status,
                'locked_by_me': locked_by_me,
                'user_id': ticket['user_id'] if owned_by_me else None,
            }
        )

    return {
        **bundle,
        'available_tickets': available_count,
        'tickets': rendered_tickets,
    }


@app.get('/api/events/{event_id}')
def view_event(event_id: int, viewer: dict | None = Depends(optional_user)):
    """Implements view(eventId): cache-aside in Redis + live Redis ticket lock overlay."""
    key = event_cache_key(event_id)
    bundle = None
    cache_hit = False
    try:
        cached = cache.get(key)
        if cached:
            bundle = json.loads(cached)
            cache_hit = True
    except (redis.RedisError, ValueError):
        bundle = None

    if bundle is None:
        bundle = _fetch_event_bundle_from_db(event_id)
        if not bundle:
            raise HTTPException(404, 'Event not found')
        if EVENT_CACHE_TTL > 0:
            try:
                cache.setex(key, EVENT_CACHE_TTL, json.dumps(bundle))
            except redis.RedisError:
                pass

    result = _apply_live_ticket_locks(bundle, viewer)
    result['cache_hit'] = cache_hit
    return result


@app.post('/api/events', status_code=201)
def create_event(body: EventCreate, user: dict = Depends(current_user)):
    try:
        with pool.connection() as conn:
            venue = conn.execute('SELECT id FROM venues WHERE id=%s', (body.venue_id,)).fetchone()
            if not venue:
                raise HTTPException(404, 'Venue not found')
            performer = conn.execute('SELECT id FROM performers WHERE id=%s', (body.performer_id,)).fetchone()
            if not performer:
                raise HTTPException(404, 'Performer not found')

            ev = conn.execute(
                '''INSERT INTO events(venue_id, performer_id, name, description, event_type, event_date,
                                      requires_queue, queue_capacity, created_by)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id''',
                (
                    body.venue_id,
                    body.performer_id,
                    body.name,
                    body.description,
                    body.event_type,
                    body.event_date,
                    body.requires_queue,
                    body.queue_capacity,
                    user['id'],
                ),
            ).fetchone()

            for tier in body.seat_tiers:
                for num in range(1, tier.count + 1):
                    conn.execute(
                        'INSERT INTO tickets(event_id, seat, section, price) VALUES (%s, %s, %s, %s)',
                        (ev['id'], f'{tier.section}-{num}', tier.section, tier.price),
                    )
    except psycopg.Error as exc:
        raise HTTPException(422, f'Could not create event: {exc.pgerror or exc}')

    bundle = _fetch_event_bundle_from_db(ev['id'])
    return _apply_live_ticket_locks(bundle, user)


@app.put('/api/events/{event_id}')
def update_event(event_id: int, body: EventUpdate, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        row = conn.execute(
            '''UPDATE events
               SET name=%s, description=%s, event_type=%s, event_date=%s, requires_queue=%s, queue_capacity=%s
               WHERE id=%s AND created_by=%s
               RETURNING id''',
            (
                body.name,
                body.description,
                body.event_type,
                body.event_date,
                body.requires_queue,
                body.queue_capacity,
                event_id,
                user['id'],
            ),
        ).fetchone()
    if not row:
        raise HTTPException(404, 'Event not found')
    invalidate_event(event_id)
    bundle = _fetch_event_bundle_from_db(event_id)
    return _apply_live_ticket_locks(bundle, user)


@app.delete('/api/events/{event_id}', status_code=204)
def delete_event(event_id: int, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        ev = conn.execute('SELECT id FROM events WHERE id=%s AND created_by=%s', (event_id, user['id'])).fetchone()
        if not ev:
            raise HTTPException(404, 'Event not found')
        booked = conn.execute(
            "SELECT 1 FROM tickets WHERE event_id=%s AND status='booked' LIMIT 1", (event_id,)
        ).fetchone()
        if booked:
            raise HTTPException(409, 'Cannot delete event with confirmed bookings')
        conn.execute('DELETE FROM events WHERE id=%s AND created_by=%s', (event_id, user['id']))
    invalidate_event(event_id)
