# Ticketmaster — an event ticketing system design lab

A complete learning app built from scratch following the architecture in [ticket-master-design.png](ticket-master-design.png): separate FastAPI microservices (`event`, `search`, `booking`), a PostgreSQL-to-Elasticsearch CDC worker (`cdc`), an Nginx API gateway with rate limiting and CDN caching headers, PostgreSQL 16, Redis 7, Elasticsearch 8, Stripe payment integration (mock mode by default, Stripe test-mode API supported), and a plain HTML/CSS/JavaScript frontend. You do not need Node.js to run the app.

For development, start with [AGENTS.md](AGENTS.md) and the [feature map](docs/feature-map.md). Reference docs cover [architecture](docs/architecture.md), [decisions](docs/decisions.md), [deployment commands](docs/deployment.md), and [current status](docs/status.md).

## Start locally

Install Docker Desktop with Compose and Python 3. Start Docker Desktop, then run from this directory:

```bash
./scripts/local-deploy.sh
./scripts/test.sh
```

For budget-constrained hosts (or skipping the Elasticsearch JVM container by using PostgreSQL full-text search):

```bash
./scripts/local-deploy.sh --budget
```

Open http://localhost:8000. Create an account with your email and a password of 12–128 characters, or sign in. Search events by keyword, location, type, or date, click **View seats**, optionally join the **Virtual Waiting Queue** on high-demand events, lock a seat in Redis (10-minute TTL), and confirm your booking with Stripe (`pm_card_visa` in mock mode).

```bash
./scripts/local-destroy.sh          # stop containers, preserve PostgreSQL and Elasticsearch data
./scripts/local-destroy.sh --purge  # remove containers AND data volumes
```

## What you can do

| Operation | Endpoint | Authorization |
|---|---|---|
| Register an account | POST `/api/auth/register` | Public |
| Sign in and receive JWT | POST `/api/auth/login` | Public |
| Current user | GET `/api/auth/me` | Signed-in user JWT |
| Search events | GET `/search?term=...&location=...&type=...&date=...` | Public |
| List events / venues / performers | GET `/api/events`, `/api/venues`, `/api/performers` | Public |
| View event & seat map (`view(eventId)`) | GET `/api/events/{event_id}` | Public (optional JWT for own lock/ticket highlights) |
| Create venue / performer / event | POST `/api/venues`, `/api/performers`, `/api/events` | Signed-in user JWT |
| Join / check virtual waiting queue | POST `/api/queue/{event_id}/join`, GET `/api/queue/{event_id}/status` | Signed-in user JWT |
| Reserve ticket (`reserve(ticketId, userId)`) | POST `/api/bookings/reserve` | Signed-in user JWT (+ queue token if `requires_queue`) |
| Release reservation lock | POST `/api/bookings/release` | Signed-in user JWT |
| Confirm booking (`confirm(ticketId, userId, paymentDetails)`) | POST `/api/bookings/confirm` | Signed-in user JWT (lock holder only) |
| List or retrieve your bookings | GET `/api/bookings`, GET `/api/bookings/{id}` | Signed-in user JWT (owner only) |
| Service health | GET `/health`, `/health/event`, `/health/search`, `/health/booking` | Public |

Interactive API documentation: http://localhost:8000/docs (`/event/docs`, `/search/docs`, `/booking/docs`).

## Deploy to Google Cloud (budget-conscious)

The default GCP Terraform configuration provisions **one Debian 12 Compute Engine VM** in `us-central1-a` with a **20 GB `pd-standard` disk**, an ephemeral public IPv4, a dedicated VPC/subnet, and a firewall allowing SSH (22) and HTTP (80) only from your public IPv4 `/32`. PostgreSQL, Redis, Elasticsearch, and all Python containers stay inside Docker on that single VM — **no Cloud SQL, Memorystore, Elastic Cloud, Cloud Load Balancer, or NAT gateway** is provisioned.

Two deployment profiles are available for GCP depending on your budget:

1. **Free Tier / Minimum-Cost Mode (`e2-micro` + `--budget`, recommended for ~$3.65/month)**:
   - Uses `machine_type = "e2-micro"` (1 GiB RAM) and `./scripts/gcp-deploy.sh --budget`.
   - Runs `gateway`, `event`, `search`, `booking`, `postgres`, and `redis` (~640 MiB total container `mem_limit`) using PostgreSQL full-text GIN search instead of Elasticsearch.
2. **Full Elasticsearch + CDC Mode (`e2-micro` with 2 GiB swap, or `e2-small` 2 GiB RAM)**:
   - Runs all 8 containers including `elasticsearch` (160 MiB JVM heap, node query caching enabled) and the PostgreSQL `LISTEN/NOTIFY` `cdc` worker.
   - Fits on `e2-micro` using the 2 GiB swapfile provisioned by `bootstrap.sh`, or runs comfortably in RAM on `e2-small` (~$17/month).

### Setup and deploy

1. Install Terraform >= 1.6 and the Google Cloud CLI, then authenticate:
   ```bash
   gcloud auth login
   gcloud auth application-default login
   gcloud config set project YOUR_PROJECT_ID
   gcloud services enable compute.googleapis.com --project=YOUR_PROJECT_ID
   ```
2. Configure Terraform:
   ```bash
   cp infra/gcp/terraform.tfvars.example infra/gcp/terraform.tfvars
   ```
   Set `project_id` and `allowed_cidr = "YOUR_PUBLIC_IPV4/32"`.
3. Deploy:
   ```bash
   ./scripts/gcp-deploy.sh --budget   # lean Free Tier mode (PostgreSQL FTS)
   # or:
   ./scripts/gcp-deploy.sh            # full Elasticsearch + CDC stack
   ```
4. Open the encrypted SSH tunnel on your Mac:
   ```bash
   gcloud compute ssh ticketmaster-lab --project=YOUR_PROJECT_ID --zone=us-central1-a -- \
     -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8080:localhost:80
   ```
   Open http://127.0.0.1:8080.

### GCP cost estimate and Free Tier

Planning estimates in USD (`us-central1`, 730 hours/month, 20 GB `pd-standard` disk, before taxes/credits):

| Configuration | Before Free Tier | With eligible Free Tier |
|---|---:|---:|
| `e2-micro` (1 GiB RAM, 20 GB disk, 1 public IPv4) | ~$10.56/month | ~$3.65/month (IPv4 charge) |
| `e2-small` (2 GiB RAM, 20 GB disk, 1 public IPv4) | ~$16.85/month | ~$16.05/month (disk allowance only) |

Set a manual monthly billing budget alert in **Google Cloud Console → Billing → Budgets & alerts** (e.g., $5 or $10 with 50%, 90%, 100% thresholds). Terraform does not impose a spending cap.

To stop or destroy cloud resources:
```bash
gcloud compute instances stop ticketmaster-lab --project=YOUR_PROJECT_ID --zone=us-central1-a
./scripts/gcp-destroy.sh
```

## Understand the system design

```mermaid
flowchart LR
  Client --> CDN["CDN / Static Edge"] --> GW["Nginx API Gateway<br/>(auth, rate limit, route)"]
  GW --> Search["Search Service"]
  GW --> Event["Event Service"]
  GW --> Queue["Virtual Waiting Queue"] --> Booking["Booking Service"]
  Search --> ES[(Elasticsearch<br/>node query cache)]
  Event --> ECache[(Redis Event Cache)]
  Booking --> TLock[(Redis Ticket Lock<br/>TTL 10 min)]
  Booking --> Stripe[Stripe Payments]
  Search --> DB[(PostgreSQL)]
  Event --> DB
  Booking --> DB
  DB -- "Outbox + LISTEN/NOTIFY CDC" --> CDC[CDC Worker] --> ES
```

- **Search & CDC**: Writes to `events`, `tickets`, `venues`, and `performers` fire PostgreSQL triggers that append to `cdc_outbox` and emit `NOTIFY cdc_events`. `app/cdc.py` syncs changes into Elasticsearch (`events` index with `index.queries.cache.enabled: true` and `indices.queries.cache.size: 10%`). If Elasticsearch is disabled or unreachable, `search` falls back to PostgreSQL `ILIKE`/GIN search.
- **Event Viewing & Caching**: `GET /api/events/{event_id}` uses Redis cache-aside (`tm:event:{id}`, 30s TTL) for event/venue/performer/ticket metadata and overlays live Redis ticket locks (`tm:lock:ticket:{tid}`) via `MGET` so held seats render as `reserved`.
- **Virtual Waiting Queue & Ticket Locks**: High-demand events (`requires_queue=true`) enforce FIFO admission in Redis (`tm:queue:wait:{event_id}`) before `reserve`. Reserving acquires an atomic Lua-checked Redis key `tm:lock:ticket:{tid} = user_id` with a 600-second (10-minute) TTL.
- **Booking Confirmation & Stripe**: `confirm` verifies Redis lock ownership, locks PostgreSQL `tickets` rows with `FOR UPDATE`, computes totals server-side, charges Stripe (`app/stripe_client.py`), inserts `bookings` + `booking_tickets` (unique `ticket_id` constraint prevents double booking), updates `tickets.status = 'booked'`, releases the Redis lock + queue slot, and invalidates the Redis event cache.

## Testing and Postman

- Integration suite: `./scripts/test.sh` (runs `tests/integration.py`)
- Playwright API & E2E suite: `./scripts/test-e2e.sh` (reusable POM + `APIRequestContext` framework; run API tests only with `./scripts/test-e2e.sh -m api`; see [docs/e2e-framework.md](docs/e2e-framework.md))
- Service isolation drill: `./scripts/test-isolation.sh` (runs `tests/isolation.py` locally, testing outages of `booking`, `search`, `event`, and `elasticsearch`)
- Frontend auth unit check: `node tests/frontend-auth.js`
- Postman collection & environment: `postman/ticketmaster.postman_collection.json` and `postman/ticketmaster.postman_environment.json`
