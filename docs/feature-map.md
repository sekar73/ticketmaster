# Feature map

| Task | Start with | Verification |
|---|---|---|
| Register/login/JWT/password rules | `app/auth.py`, `app/event.py` | `tests/integration.py` |
| Event view, Redis cache, catalog CRUD | `app/event.py`, `app/common.py` | `tests/integration.py` |
| Search & Elasticsearch node query cache | `app/search.py`, `app/common.py` | `tests/integration.py` |
| PostgreSQL triggers & CDC sync | `app/common.py:SCHEMA_SQL`, `app/cdc.py` | `tests/integration.py` |
| Virtual queue, Redis ticket lock, confirm | `app/booking.py`, `app/stripe_client.py` | `tests/integration.py` |
| Browser UI & session handling | `app/static/app.js`, `index.html`, `style.css` | `node tests/frontend-auth.js`, `./scripts/test-e2e.sh` |
| Reusable Playwright E2E & API framework | `tests/e2e/framework/`, `pages/`, `specs/` | `./scripts/test-e2e.sh`, `./scripts/test-e2e.sh -m api` (`docs/e2e-framework.md`) |
| Gateway routing, CDN headers, rate limits | `gateway/nginx.conf`, `compose.yaml` | `tests/integration.py`, `tests/isolation.py` |
| Local & GCP deployment/budget mode | `scripts/*.sh`, `compose*.yaml`, `infra/gcp/*` | `terraform validate`, deploy scripts |
