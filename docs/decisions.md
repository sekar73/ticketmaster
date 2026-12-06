# Decisions

| Decision | Reason | Consequence / revisit when |
|---|---|---|
| Plain browser JS + FastAPI | Demo purpose | Add a frontend framework only for demonstrated UI complexity |
| Separate `event`, `search`, `booking` containers with shared DB | Demonstrate independent routing and failure isolation cheaply on one host | Schema/credential coupling remains; split DBs when scaling teams/load |
| Nginx gateway for rate limiting, routing, and CDN headers | Zero managed gateway cost; mirrors API Gateway + CDN box in design diagram | Single host failure domain; move to Cloud Load Balancing + Cloud CDN at scale |
| Transactional outbox + `LISTEN/NOTIFY` CDC (`app/cdc.py`) | Captures Postgres changes without running Kafka + Debezium (~2+ GiB RAM) | Single CDC worker; migrate to Debezium + Kafka for multi-region/high-throughput |
| Optional `--budget` mode (`SEARCH_BACKEND=postgres`) | Fits 1 GiB GCP `e2-micro` Free Tier without Elasticsearch JVM swap pressure | Uses Postgres `ILIKE`/GIN instead of ES fuzzy search in budget mode |
| Atomic Lua Redis lock (`{ticketId: userId}`, 600s TTL) | Prevents double-reservation races while auto-expiring abandoned carts | Booking requires Redis availability (fail-closed) rather than silently skipping locks |
| PostgreSQL `FOR UPDATE` + `UNIQUE(ticket_id)` on `confirm` | Guarantees single-owner booking even if Redis lock expires right before commit | Serialization on hot single tickets; expected for seat inventory |
| Mock Stripe default + live Stripe test API toggle | Zero paid accounts or external network needed for local/CI tests | Set `STRIPE_MODE=live` and `STRIPE_SECRET_KEY` for real Stripe test-mode charges |
