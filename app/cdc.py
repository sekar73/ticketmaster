"""CDC worker: streams PostgreSQL outbox changes (LISTEN/NOTIFY + polling) into Elasticsearch."""
import json
import os
import signal
import time
import urllib.error
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from app.common import EVENTS_INDEX, build_event_search_doc, es_request

HEALTH_FILE = Path('/tmp/cdc-healthy')
RUNNING = True

INDEX_DEFINITION = {
    'settings': {
        'number_of_shards': 1,
        'number_of_replicas': 0,
        'index.queries.cache.enabled': True,
    },
    'mappings': {
        'properties': {
            'id': {'type': 'long'},
            'name': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            'description': {'type': 'text'},
            'venue_id': {'type': 'long'},
            'venue_name': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            'location': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            'performer_id': {'type': 'long'},
            'performer_name': {'type': 'text', 'fields': {'keyword': {'type': 'keyword'}}},
            'type': {'type': 'keyword'},
            'event_date': {'type': 'date'},
            'requires_queue': {'type': 'boolean'},
            'available_tickets': {'type': 'integer'},
            'min_price': {'type': 'float'},
            'max_price': {'type': 'float'},
        }
    },
}


def _handle_stop(signum, frame):
    global RUNNING
    RUNNING = False


signal.signal(signal.SIGTERM, _handle_stop)
signal.signal(signal.SIGINT, _handle_stop)


def ensure_index():
    status, _ = es_request('GET', f'/{EVENTS_INDEX}', timeout=3.0)
    if status == 404:
        create_status, body = es_request('PUT', f'/{EVENTS_INDEX}', payload=INDEX_DEFINITION, timeout=5.0)
        if create_status not in (200, 201):
            raise RuntimeError(f'Failed to create Elasticsearch index: {create_status} {body}')
    elif status != 200:
        raise RuntimeError(f'Unexpected Elasticsearch status checking index: {status}')


def backfill_if_empty(conn):
    status, count_res = es_request('GET', f'/{EVENTS_INDEX}/_count', timeout=3.0)
    if status == 200 and isinstance(count_res, dict) and count_res.get('count', 0) == 0:
        event_rows = conn.execute('SELECT id FROM events ORDER BY id').fetchall()
        for row in event_rows:
            doc = build_event_search_doc(conn, row['id'])
            if doc:
                es_request('PUT', f'/{EVENTS_INDEX}/_doc/{doc["id"]}?refresh=true', payload=doc, timeout=3.0)


def sync_outbox_batch(conn) -> int:
    rows = conn.execute(
        '''SELECT id, aggregate_id, operation
           FROM cdc_outbox
           WHERE processed_at IS NULL AND aggregate_type = 'event'
           ORDER BY id
           LIMIT 100'''
    ).fetchall()
    if not rows:
        return 0

    latest_op: dict[int, str] = {}
    outbox_ids = []
    for row in rows:
        outbox_ids.append(row['id'])
        latest_op[row['aggregate_id']] = row['operation']

    bulk_lines = []
    for event_id, op in latest_op.items():
        if op == 'delete':
            bulk_lines.append(json.dumps({'delete': {'_index': EVENTS_INDEX, '_id': str(event_id)}}))
        else:
            doc = build_event_search_doc(conn, event_id)
            if doc is None:
                bulk_lines.append(json.dumps({'delete': {'_index': EVENTS_INDEX, '_id': str(event_id)}}))
            else:
                bulk_lines.append(json.dumps({'index': {'_index': EVENTS_INDEX, '_id': str(event_id)}}))
                bulk_lines.append(json.dumps(doc))

    if bulk_lines:
        body = ('\n'.join(bulk_lines) + '\n').encode()
        status, resp = es_request(
            'POST',
            '/_bulk?refresh=wait_for',
            raw_body=body,
            content_type='application/x-ndjson',
            timeout=5.0,
        )
        if status not in (200, 201) or (isinstance(resp, dict) and resp.get('errors')):
            raise RuntimeError(f'Elasticsearch bulk CDC sync failed: {status} {resp}')

    conn.execute('UPDATE cdc_outbox SET processed_at = now() WHERE id = ANY(%s)', (outbox_ids,))
    conn.commit()
    return len(outbox_ids)


def run():
    dsn = os.environ['DATABASE_URL']
    while RUNNING:
        try:
            ensure_index()
            with psycopg.connect(dsn, row_factory=dict_row, autocommit=True) as listen_conn:
                with psycopg.connect(dsn, row_factory=dict_row) as work_conn:
                    backfill_if_empty(work_conn)
                    while sync_outbox_batch(work_conn) > 0:
                        pass
                    listen_conn.execute('LISTEN cdc_events')
                    HEALTH_FILE.touch()

                    while RUNNING:
                        # Drain notifications or wake every 2s to catch any missed rows.
                        for _ in listen_conn.notifies(timeout=2.0, stop_after=1):
                            pass
                        while sync_outbox_batch(work_conn) > 0:
                            pass
                        HEALTH_FILE.touch()
        except (psycopg.Error, urllib.error.URLError, RuntimeError, TimeoutError, OSError) as exc:
            print(f'CDC worker waiting for dependencies: {exc}', flush=True)
            HEALTH_FILE.unlink(missing_ok=True)
            time.sleep(2)


if __name__ == '__main__':
    run()
