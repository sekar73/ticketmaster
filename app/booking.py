"""Booking service: virtual waiting queue, 10-minute Redis ticket locks, and Stripe checkout."""
import os
import secrets
from decimal import Decimal

os.environ.setdefault('SERVICE_ROLE', 'booking')

import psycopg
import redis
from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field, model_validator

from app.common import (
    QUEUE_ACTIVE_LIMIT,
    TICKET_LOCK_TTL,
    cache,
    current_user,
    health,
    invalidate_event,
    lifespan,
    pool,
    ticket_lock_key,
)
from app.stripe_client import PaymentError, charge_payment

app = FastAPI(
    title='Ticketmaster Booking Service',
    lifespan=lifespan,
    docs_url='/booking/docs',
    openapi_url='/booking/openapi.json',
    redoc_url=None,
)
app.get('/health')(health)

# Atomic Lua script: lock all requested ticket keys for user_id if unheld or already held by user_id.
ACQUIRE_LOCKS_LUA = '''
local user_id = ARGV[1]
local ttl = tonumber(ARGV[2])
for i, key in ipairs(KEYS) do
    local current = redis.call('GET', key)
    if current and current ~= user_id then
        return {0, key}
    end
end
for i, key in ipairs(KEYS) do
    redis.call('SET', key, user_id, 'EX', ttl)
end
return {1, 'OK'}
'''

# Atomic Lua script: release lock only if owned by user_id.
RELEASE_LOCKS_LUA = '''
local user_id = ARGV[1]
local released = 0
for i, key in ipairs(KEYS) do
    local current = redis.call('GET', key)
    if current == user_id then
        redis.call('DEL', key)
        released = released + 1
    end
end
return released
'''


class TicketSelection(BaseModel):
    ticket_id: int | None = Field(default=None, gt=0)
    ticket_ids: list[int] | None = None
    queue_token: str | None = None

    @model_validator(mode='after')
    def normalize_ids(self):
        ids = []
        if self.ticket_id is not None:
            ids.append(self.ticket_id)
        if self.ticket_ids:
            ids.extend(self.ticket_ids)
        unique_ids = sorted(set(ids))
        if not unique_ids or len(unique_ids) > 10 or any(tid <= 0 for tid in unique_ids):
            raise ValueError('Provide 1 to 10 valid ticket IDs via ticket_id or ticket_ids')
        self.ticket_ids = unique_ids
        return self


class ConfirmRequest(TicketSelection):
    payment_details: dict = Field(default_factory=dict)


def _queue_set_key(event_id: int) -> str:
    return f'tm:queue:wait:{event_id}'


def _queue_seq_key(event_id: int) -> str:
    return f'tm:queue:seq:{event_id}'


def _queue_admitted_key(event_id: int) -> str:
    return f'tm:queue:admitted:{event_id}'


def _queue_token_key(event_id: int, user_id: int) -> str:
    return f'tm:queue:token:{event_id}:{user_id}'


def _evaluate_queue(event_id: int, user_id: int, capacity: int) -> dict:
    wait_key = _queue_set_key(event_id)
    admitted_key = _queue_admitted_key(event_id)
    token_key = _queue_token_key(event_id, user_id)
    uid = str(user_id)

    existing_token = cache.get(token_key)
    if existing_token and cache.sismember(admitted_key, uid):
        return {'status': 'admitted', 'position': 0, 'estimated_wait_seconds': 0, 'queue_token': existing_token}

    rank = cache.zrank(wait_key, uid)
    if rank is None:
        return {'status': 'not_in_queue', 'position': None, 'estimated_wait_seconds': None, 'queue_token': None}

    active_count = cache.scard(admitted_key)
    available_slots = max(0, capacity - active_count)
    if rank < available_slots:
        token = existing_token or ('q_' + secrets.token_urlsafe(16))
        pipe = cache.pipeline()
        pipe.zrem(wait_key, uid)
        pipe.sadd(admitted_key, uid)
        pipe.setex(token_key, 900, token)
        pipe.execute()
        return {'status': 'admitted', 'position': 0, 'estimated_wait_seconds': 0, 'queue_token': token}

    position = (rank - available_slots) + 1
    return {
        'status': 'waiting',
        'position': position,
        'estimated_wait_seconds': position * 5,
        'queue_token': None,
    }


def _leave_queue(event_id: int, user_id: int):
    try:
        pipe = cache.pipeline()
        pipe.zrem(_queue_set_key(event_id), str(user_id))
        pipe.srem(_queue_admitted_key(event_id), str(user_id))
        pipe.delete(_queue_token_key(event_id, user_id))
        pipe.execute()
    except redis.RedisError:
        pass


@app.post('/api/queue/{event_id}/join')
def join_queue(event_id: int, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        ev = conn.execute('SELECT id, queue_capacity FROM events WHERE id=%s', (event_id,)).fetchone()
    if not ev:
        raise HTTPException(404, 'Event not found')

    capacity = min(int(ev['queue_capacity']), QUEUE_ACTIVE_LIMIT)
    uid = str(user['id'])
    try:
        token_key = _queue_token_key(event_id, user['id'])
        existing = cache.get(token_key)
        if existing and cache.sismember(_queue_admitted_key(event_id), uid):
            return {'event_id': event_id, 'status': 'admitted', 'position': 0, 'estimated_wait_seconds': 0, 'queue_token': existing}
        if cache.zscore(_queue_set_key(event_id), uid) is None:
            seq = cache.incr(_queue_seq_key(event_id))
            cache.zadd(_queue_set_key(event_id), {uid: seq}, nx=True)
        result = _evaluate_queue(event_id, user['id'], capacity)
        return {'event_id': event_id, **result}
    except redis.RedisError:
        raise HTTPException(503, 'Queue service unavailable')


@app.get('/api/queue/{event_id}/status')
def queue_status(event_id: int, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        ev = conn.execute('SELECT id, queue_capacity FROM events WHERE id=%s', (event_id,)).fetchone()
    if not ev:
        raise HTTPException(404, 'Event not found')

    capacity = min(int(ev['queue_capacity']), QUEUE_ACTIVE_LIMIT)
    try:
        result = _evaluate_queue(event_id, user['id'], capacity)
        return {'event_id': event_id, **result}
    except redis.RedisError:
        raise HTTPException(503, 'Queue service unavailable')


@app.delete('/api/queue/{event_id}/leave', status_code=204)
def leave_queue(event_id: int, user: dict = Depends(current_user)):
    _leave_queue(event_id, user['id'])


@app.post('/api/bookings/reserve')
def reserve_tickets(
    body: TicketSelection,
    user: dict = Depends(current_user),
    x_queue_token: str | None = Header(default=None),
):
    """Implements reserve(ticketId, userId): acquires 10-minute Redis ticket lock."""
    ticket_ids = body.ticket_ids
    with pool.connection() as conn:
        rows = conn.execute(
            '''SELECT t.id, t.event_id, t.seat, t.section, t.price::float AS price, t.status,
                      e.requires_queue
               FROM tickets t
               JOIN events e ON e.id = t.event_id
               WHERE t.id = ANY(%s)
               ORDER BY t.id''',
            (ticket_ids,),
        ).fetchall()

    if len(rows) != len(ticket_ids):
        raise HTTPException(404, 'One or more tickets not found')

    event_ids = {r['event_id'] for r in rows}
    if len(event_ids) != 1:
        raise HTTPException(422, 'All tickets in one reservation must belong to the same event')
    event_id = rows[0]['event_id']

    for r in rows:
        if r['status'] != 'available':
            raise HTTPException(409, f"Ticket {r['seat']} is already booked")

    provided_queue_token = body.queue_token or x_queue_token
    if rows[0]['requires_queue']:
        try:
            expected_token = cache.get(_queue_token_key(event_id, user['id']))
        except redis.RedisError:
            raise HTTPException(503, 'Queue service unavailable')
        if not expected_token or provided_queue_token != expected_token:
            raise HTTPException(
                428,
                f'Virtual waiting queue admission required; join /api/queue/{event_id}/join first',
            )

    lock_keys = [ticket_lock_key(tid) for tid in ticket_ids]
    try:
        res = cache.eval(ACQUIRE_LOCKS_LUA, len(lock_keys), *lock_keys, str(user['id']), str(TICKET_LOCK_TTL))
    except redis.RedisError:
        raise HTTPException(503, 'Ticket lock service unavailable; cannot safely reserve')

    if not res or int(res[0]) != 1:
        raise HTTPException(409, 'Ticket is currently reserved by another user')

    return {
        'status': 'reserved',
        'event_id': event_id,
        'user_id': user['id'],
        'ticket_ids': ticket_ids,
        'tickets': rows,
        'lock_ttl_seconds': TICKET_LOCK_TTL,
    }


@app.post('/api/bookings/release')
def release_tickets(body: TicketSelection, user: dict = Depends(current_user)):
    lock_keys = [ticket_lock_key(tid) for tid in body.ticket_ids]
    try:
        released = int(cache.eval(RELEASE_LOCKS_LUA, len(lock_keys), *lock_keys, str(user['id'])))
    except redis.RedisError:
        raise HTTPException(503, 'Ticket lock service unavailable')
    return {'released': released, 'ticket_ids': body.ticket_ids}


@app.post('/api/bookings/confirm', status_code=201)
def confirm_booking(body: ConfirmRequest, user: dict = Depends(current_user)):
    """Implements confirm(ticketId, userId, paymentDetails): verifies Redis lock, charges Stripe, commits DB."""
    ticket_ids = body.ticket_ids
    lock_keys = [ticket_lock_key(tid) for tid in ticket_ids]
    try:
        owners = cache.mget(lock_keys)
    except redis.RedisError:
        raise HTTPException(503, 'Ticket lock service unavailable')

    uid = str(user['id'])
    if any(owner != uid for owner in owners):
        raise HTTPException(409, 'Ticket reservation lock expired or held by another user')

    try:
        with pool.connection() as conn:
            with conn.transaction():
                tickets = conn.execute(
                    '''SELECT id, event_id, seat, section, price, status
                       FROM tickets
                       WHERE id = ANY(%s)
                       ORDER BY id
                       FOR UPDATE''',
                    (ticket_ids,),
                ).fetchall()
                if len(tickets) != len(ticket_ids):
                    raise HTTPException(404, 'One or more tickets not found')

                event_ids = {t['event_id'] for t in tickets}
                if len(event_ids) != 1:
                    raise HTTPException(422, 'All tickets in one booking must belong to the same event')
                event_id = tickets[0]['event_id']

                for t in tickets:
                    if t['status'] != 'available':
                        raise HTTPException(409, f"Ticket {t['seat']} is already booked")

                total_amount = sum((Decimal(t['price']) for t in tickets), Decimal('0.00'))
                amount_cents = int((total_amount * 100).to_integral_value())

                payment = charge_payment(
                    amount_cents,
                    body.payment_details,
                    {'user_id': user['id'], 'event_id': event_id, 'ticket_ids': ','.join(map(str, ticket_ids))},
                )

                booking = conn.execute(
                    '''INSERT INTO bookings(user_id, status, total_amount, payment_intent_id)
                       VALUES (%s, 'confirmed', %s, %s)
                       RETURNING id, user_id, status, total_amount::float AS total_amount, payment_intent_id, created_at''',
                    (user['id'], total_amount, payment['id']),
                ).fetchone()

                for t in tickets:
                    conn.execute(
                        'INSERT INTO booking_tickets(booking_id, ticket_id, price) VALUES (%s, %s, %s)',
                        (booking['id'], t['id'], t['price']),
                    )
                    conn.execute(
                        "UPDATE tickets SET status='booked', user_id=%s WHERE id=%s",
                        (user['id'], t['id']),
                    )
    except PaymentError as exc:
        raise HTTPException(exc.status_code, exc.detail)
    except psycopg.IntegrityError:
        raise HTTPException(409, 'Ticket is already booked')

    try:
        cache.eval(RELEASE_LOCKS_LUA, len(lock_keys), *lock_keys, uid)
    except redis.RedisError:
        pass
    _leave_queue(event_id, user['id'])
    invalidate_event(event_id)

    return {
        **booking,
        'event_id': event_id,
        'payment': payment,
        'tickets': [
            {
                'id': t['id'],
                'seat': t['seat'],
                'section': t['section'],
                'price': float(t['price']),
                'status': 'booked',
            }
            for t in tickets
        ],
    }


@app.get('/api/bookings')
def list_bookings(user: dict = Depends(current_user), offset: int = 0):
    if offset < 0:
        raise HTTPException(422, 'Offset must be positive')
    with pool.connection() as conn:
        bookings = conn.execute(
            '''SELECT id, user_id, status, total_amount::float AS total_amount, payment_intent_id, created_at
               FROM bookings
               WHERE user_id=%s
               ORDER BY created_at DESC, id DESC
               LIMIT 100 OFFSET %s''',
            (user['id'], offset),
        ).fetchall()
        result = []
        for b in bookings:
            t_rows = conn.execute(
                '''SELECT t.id, t.event_id, e.name AS event_name, e.event_date, t.seat, t.section, bt.price::float AS price
                   FROM booking_tickets bt
                   JOIN tickets t ON t.id = bt.ticket_id
                   JOIN events e ON e.id = t.event_id
                   WHERE bt.booking_id = %s
                   ORDER BY t.id''',
                (b['id'],),
            ).fetchall()
            result.append({**b, 'tickets': list(t_rows)})
    return result


@app.get('/api/bookings/{booking_id}')
def get_booking(booking_id: int, user: dict = Depends(current_user)):
    with pool.connection() as conn:
        booking = conn.execute(
            '''SELECT id, user_id, status, total_amount::float AS total_amount, payment_intent_id, created_at
               FROM bookings
               WHERE id=%s AND user_id=%s''',
            (booking_id, user['id']),
        ).fetchone()
        if not booking:
            raise HTTPException(404, 'Booking not found')
        t_rows = conn.execute(
            '''SELECT t.id, t.event_id, e.name AS event_name, e.event_date, t.seat, t.section, bt.price::float AS price
               FROM booking_tickets bt
               JOIN tickets t ON t.id = bt.ticket_id
               JOIN events e ON e.id = t.event_id
               WHERE bt.booking_id = %s
               ORDER BY t.id''',
            (booking_id,),
        ).fetchall()
    return {**booking, 'tickets': list(t_rows)}
