"""Search service: queries Elasticsearch (with node query cache) and falls back to PostgreSQL."""
import os
import urllib.error
from datetime import date, datetime, timedelta, timezone

os.environ.setdefault('SERVICE_ROLE', 'search')

from fastapi import FastAPI, HTTPException, Query

from app.common import EVENTS_INDEX, SEARCH_BACKEND, es_request, health, lifespan, pool

app = FastAPI(
    title='Ticketmaster Search Service',
    lifespan=lifespan,
    docs_url='/search/docs',
    openapi_url='/search/openapi.json',
    redoc_url=None,
)
app.get('/health')(health)


def _search_elasticsearch(
    term: str | None,
    location: str | None,
    event_type: str | None,
    event_date: date | None,
    limit: int,
    offset: int,
) -> list[dict]:
    must = []
    if term:
        must.append(
            {
                'multi_match': {
                    'query': term,
                    'fields': ['name^3', 'performer_name^2', 'venue_name^2', 'location', 'description', 'type'],
                    'operator': 'and',
                    'fuzziness': 'AUTO',
                }
            }
        )
    else:
        must.append({'match_all': {}})

    # Filter clauses run in Elasticsearch filter context so the node query cache caches them.
    filters = []
    if location:
        filters.append({'match': {'location': {'query': location, 'operator': 'and'}}})
    if event_type:
        filters.append({'term': {'type': event_type.strip().lower()}})
    if event_date:
        start = datetime(event_date.year, event_date.month, event_date.day, tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        filters.append({'range': {'event_date': {'gte': start.isoformat(), 'lt': end.isoformat()}}})

    body = {
        'from': offset,
        'size': limit,
        'query': {'bool': {'must': must, 'filter': filters}},
        'sort': [{'_score': {'order': 'desc'}}, {'event_date': {'order': 'asc'}}],
    }

    status, payload = es_request('POST', f'/{EVENTS_INDEX}/_search', payload=body, timeout=3.0)
    if status != 200 or not isinstance(payload, dict):
        raise RuntimeError(f'Elasticsearch search failed with status {status}')

    hits = payload.get('hits', {}).get('hits', [])
    return [hit['_source'] for hit in hits]


def _search_postgres(
    term: str | None,
    location: str | None,
    event_type: str | None,
    event_date: date | None,
    limit: int,
    offset: int,
) -> list[dict]:
    clauses = ['1=1']
    params: list = []

    if term:
        like_term = f'%{term}%'
        clauses.append(
            '''(e.name ILIKE %s OR e.description ILIKE %s OR v.name ILIKE %s
                OR v.location ILIKE %s OR p.name ILIKE %s OR e.event_type ILIKE %s)'''
        )
        params.extend([like_term] * 6)
    if location:
        clauses.append('v.location ILIKE %s')
        params.append(f'%{location}%')
    if event_type:
        clauses.append('LOWER(e.event_type) = LOWER(%s)')
        params.append(event_type.strip())
    if event_date:
        start = datetime(event_date.year, event_date.month, event_date.day, tzinfo=timezone.utc)
        end = start + timedelta(days=1)
        clauses.append('e.event_date >= %s AND e.event_date < %s')
        params.extend([start, end])

    where_sql = ' AND '.join(clauses)
    params.extend([limit, offset])

    with pool.connection() as conn:
        rows = conn.execute(
            f'''SELECT e.id, e.name, e.description, e.event_type AS type, e.event_date,
                       e.requires_queue, v.id AS venue_id, v.name AS venue_name, v.location,
                       p.id AS performer_id, p.name AS performer_name,
                       COALESCE(SUM(CASE WHEN t.status = 'available' THEN 1 ELSE 0 END), 0)::int AS available_tickets,
                       MIN(CASE WHEN t.status = 'available' THEN t.price END)::float AS min_price,
                       MAX(CASE WHEN t.status = 'available' THEN t.price END)::float AS max_price
                FROM events e
                JOIN venues v ON v.id = e.venue_id
                JOIN performers p ON p.id = e.performer_id
                LEFT JOIN tickets t ON t.event_id = e.id
                WHERE {where_sql}
                GROUP BY e.id, v.id, p.id
                ORDER BY e.event_date ASC, e.id ASC
                LIMIT %s OFFSET %s''',
            tuple(params),
        ).fetchall()
    return [
        {
            **row,
            'event_date': row['event_date'].astimezone(timezone.utc).isoformat(),
        }
        for row in rows
    ]


@app.get('/search')
@app.get('/api/search')
def search_events(
    term: str | None = Query(default=None, max_length=120),
    location: str | None = Query(default=None, max_length=120),
    type: str | None = Query(default=None, max_length=40),
    date_param: date | None = Query(default=None, alias='date'),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """GET /search?term={term}&location={location}&type={type}&date={date} -> Partial<Event>[]"""
    clean_term = term.strip() if term else None
    clean_location = location.strip() if location else None
    clean_type = type.strip() if type else None

    if SEARCH_BACKEND != 'postgres':
        try:
            return _search_elasticsearch(clean_term, clean_location, clean_type, date_param, limit, offset)
        except (RuntimeError, urllib.error.URLError, TimeoutError, OSError):
            pass

    return _search_postgres(clean_term, clean_location, clean_type, date_param, limit, offset)
