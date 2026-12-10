# Ticketmaster project guide

## Read narrowly
- Start here. For implementation work, read `docs/feature-map.md`, then only the files relevant to the request.
- Read `docs/architecture.md` for cross-service changes; `docs/decisions.md` before changing established tradeoffs; `docs/deployment.md` for infrastructure work.
- Read `docs/status.md` only for current handoff context. Source/configuration wins if documentation disagrees; correct the relevant doc.
- Never read or print `.env`, real tfvars, Terraform state/plans, database dumps or private keys unless essential and explicitly authorized. Use examples for configuration discovery.

## Project constraints
- Ticketmaster system design lab: plain HTML/CSS/JS frontend, Python FastAPI (`event`, `search`, `booking`), Python CDC worker (`cdc`), PostgreSQL 16, Redis 7, Elasticsearch 8 and Nginx API gateway.
- GCP is the active cloud (`infra/gcp/` and `scripts/gcp-*.sh`).
- Compose services: `gateway`, `event`, `search`, `booking`, `cdc`, `postgres`, `redis`, `elasticsearch`. Only `gateway` publishes an app port (`8000` locally, `80` on GCP). PostgreSQL is durable truth; Redis is disposable cache/locks/queue; Elasticsearch is a derived search index rebuilt from PostgreSQL via CDC.
- Budget mode (`compose.budget.yaml`, `--budget` flag) sets `SEARCH_BACKEND=postgres` and disables `elasticsearch`/`cdc` containers to fit comfortably within a 1 GiB GCP `e2-micro` Free Tier VM.
- Preserve JWT checks, active-user checks, atomic Redis ticket locks (`{ticketId: userId}`, 10-minute TTL), `FOR UPDATE` DB transaction checks, and booking ownership predicates. Keep credentials out of Git and responses.
- Preserve data on ordinary redeploy. Do not purge volumes or destroy cloud infrastructure as incidental cleanup.

## Validation and completion
- Frontend auth: `node tests/frontend-auth.js`
- Playwright API & E2E suite: `./scripts/test-e2e.sh` (`-m api` for APIRequestContext tests only; see `docs/e2e-framework.md`)
- Live API: `./scripts/test.sh` with Compose running
- Failure drill (local only): `./scripts/test-isolation.sh`
- GCP Terraform: `terraform -chdir=infra/gcp fmt -check` and `validate` after provider initialization.
- Final response: outcome, relevant checks, remaining limitations. Never imply cloud deployment or testing happened without evidence.
