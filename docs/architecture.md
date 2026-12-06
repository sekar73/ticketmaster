# Architecture

Client → CDN headers / Nginx API gateway → `search`, `event`, and `booking` FastAPI containers → shared PostgreSQL 16 + Redis 7 + Elasticsearch 8 (synced by `cdc`). All containers share one host in local and GCP deployments.

## Boundaries
- `app.event:app`: authentication (`/api/auth/*`), schema + trigger + seed initialization at startup, venue/performer/event CRUD, and `view(eventId)` with Redis cache-aside (`tm:event:{id}`).
- `app.search:app`: `GET /search` and `GET /api/search` querying Elasticsearch (with filter-context node query caching) and falling back to PostgreSQL when Elasticsearch is unavailable or `SEARCH_BACKEND=postgres`.
- `app.booking:app`: virtual waiting queue (`/api/queue/*`), atomic 10-minute Redis ticket locks (`tm:lock:ticket:{id}`), Stripe checkout (`app/stripe_client.py`), and booking ownership queries.
- `app.cdc`: standalone Python worker listening on PostgreSQL `cdc_events` (`LISTEN/NOTIFY`) + polling `cdc_outbox` to upsert/delete denormalized event documents in Elasticsearch.
- `gateway/nginx.conf`: rate-limits auth/search/booking, serves static frontend assets with CDN cache headers, dynamically resolves Docker DNS for backend containers.

`search`, `booking`, and `cdc` wait for `event` health at startup so schema and seed data exist. At runtime `event`, `search`, and `booking` never call each other over HTTP.

## Data model
- `users`: identity PK, unique normalized email, Argon2id password hash, `is_active`.
- `venues`: `id`, `name`, `location`, `seat_map` JSONB.
- `performers`: `id`, `name`, `genre`, `bio`.
- `events`: `id`, `venue_id`, `performer_id`, `name`, `description`, `event_type`, `event_date`, `requires_queue`, `queue_capacity`, `created_by`.
- `tickets`: `id`, `event_id`, `seat`, `section`, `price`, `status` (`available` | `booked`), `user_id`.
- `bookings` + `booking_tickets`: confirmed bookings and `UNIQUE(ticket_id)` constraint preventing double-booking at the database layer.
- `cdc_outbox`: transactional outbox populated by triggers on `events`, `tickets`, `venues`, and `performers`.
