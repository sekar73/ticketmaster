# Reusable Playwright E2E Framework & Ticketmaster Test Suite

`tests/e2e/` provides a **reusable, project-agnostic Playwright + pytest framework** (`tests/e2e/framework/`) paired with Ticketmaster Page Objects (`tests/e2e/pages/`) and end-to-end browser specs (`tests/e2e/specs/`).

The framework runs in Python 3 (`.venv-e2e`) so it stays completely separate from the application container dependencies (`requirements.txt`) and can test any web application regardless of backend stack (Python, Go, Node, Rust, Java, etc.).

## Architecture & Directory Layout

```text
tests/e2e/
├── requirements.txt            # playwright + pytest (kept isolated in .venv-e2e)
├── pytest.ini                  # testpaths, markers (api, smoke, auth, search, booking, responsive)
├── conftest.py                 # browser/context/APIRequestContext fixtures, failure capture, test data lifecycle
├── framework/                  # Reusable core framework (copy/import into any project)
│   ├── config.py               # E2EConfig: env-driven base_url, browser, headless, timeouts, artifacts
│   ├── browser.py              # BrowserManager: multi-browser launch, isolated contexts, tracing/screenshots
│   ├── base_page.py            # BasePage: Page Object base class with auto-waiting & API response sync
│   ├── api_client.py           # PlaywrightApi (Playwright APIRequestContext) + thread-safe ApiClient + poll_until()
│   └── assertions.py           # Runtime console/page error checks, responsive overflow, HTTP assertions
├── pages/                      # Ticketmaster Page Objects (extend BasePage)
│   ├── home_page.py            # Auth panel, Search panel, Bookings list
│   └── event_page.py           # Seat map, Redis cache metadata, Virtual Queue, Stripe checkout
└── specs/                      # Ticketmaster Playwright API + browser E2E tests
    ├── test_api_playwright.py
    ├── test_smoke_and_gateway.py
    ├── test_auth_ui.py
    ├── test_search_and_event_ui.py
    ├── test_booking_and_stripe_ui.py
    └── test_multiuser_and_queue_ui.py
```

## Reusable Framework Components (`tests/e2e/framework/`)

### 1. `E2EConfig` ([config.py](file:///Users/varshini/raja-workspace/ticket-master/tests/e2e/framework/config.py))
Reads configuration from environment variables without hardcoding hosts or browsers:

| Variable | Default | Purpose |
|---|---|---|
| `E2E_BASE_URL` / `TEST_BASE_URL` | `http://localhost:<.env PORT or 8000>` | Target app URL (local or GCP SSH tunnel) |
| `E2E_BROWSER` | `chromium` | Playwright engine: `chromium`, `firefox`, or `webkit` |
| `E2E_CHANNEL` | unset | Optional browser channel (e.g., `chrome`) |
| `E2E_HEADLESS` | `true` | Set `false` to watch the browser live |
| `E2E_SLOW_MO` | `0` | Delay in ms between Playwright actions for debugging |
| `E2E_TIMEOUT_MS` | `10000` | Default locator and navigation timeout |
| `E2E_VIEWPORT_WIDTH` / `HEIGHT` | `1280` / `800` | Default browser viewport |
| `E2E_ARTIFACTS_DIR` | `test-results/e2e` | Failure screenshots and Playwright trace `.zip` output |
| `E2E_TRACE_ON_FAILURE` | `true` | Save trace `.zip` when a test fails |
| `E2E_SCREENSHOT_ON_FAILURE` | `true` | Save full-page PNG screenshot when a test fails |

### 2. `BrowserManager` ([browser.py](file:///Users/varshini/raja-workspace/ticket-master/tests/e2e/framework/browser.py))
- Launches a shared browser per test session while isolating every test in a fresh `BrowserContext`.
- Supports multi-user tests via `context_factory` (each user gets an independent context with isolated memory/cookies/storage).
- Automatically attaches `console` and `pageerror` listeners and captures full-page PNGs + Playwright trace zips on failure.

### 3. `BasePage` ([base_page.py](file:///Users/varshini/raja-workspace/ticket-master/tests/e2e/framework/base_page.py))
- Provides `open()`, `fill()`, `click()`, `select()`, `expect_visible()`, `expect_hidden()`, `expect_text()`, and `expect_contains()` using Playwright auto-waiting assertions (`expect(...)`).
- Provides `wait_for_api(path_substring, method=...)` wrapping `page.expect_response(...)` so UI interactions synchronize deterministically on real HTTP responses instead of fixed `sleep()` calls.

### 4. `PlaywrightApi`, `ApiClient` & `assertions` ([api_client.py](file:///Users/varshini/raja-workspace/ticket-master/tests/e2e/framework/api_client.py), [assertions.py](file:///Users/varshini/raja-workspace/ticket-master/tests/e2e/framework/assertions.py))
- `PlaywrightApi` (exposed via the `playwright_api` session fixture) wraps Playwright's native `APIRequestContext` (`playwright.request.new_context(base_url=...)`) so API tests run without launching a browser while sharing `E2EConfig` and `test_data` fixtures.
- `ApiClient` uses Python's standard library (`urllib.request`) for thread-safe fixture setup/cleanup, concurrency bursts, and async polling (`ApiClient.poll_until()`).
- `assert_no_runtime_errors()` fails tests if any uncaught JavaScript `pageerror` or unexpected `console.error` occurs.
- `assert_no_horizontal_overflow()` verifies responsive CSS at mobile and desktop viewports.

## Ticketmaster Test Suite Coverage

| Spec file | Marker(s) | Scenarios verified |
|---|---|---|
| `test_api_playwright.py` | `api` | Playwright `APIRequestContext` API suite (no browser): gateway `/health/*`, OpenAPI route isolation, CDN/favicon headers, auth register/login/me & JWT rejection (`401`/`409`/`422`), search filters + CDC sync, event Redis cache (`MISS`/`HIT`) & owner-only CRUD, Redis reserve/release, Stripe decline (`402`) & confirm (`201`), concurrent reserve race, and virtual waiting queue lifecycle |
| `test_smoke_and_gateway.py` | `smoke`, `responsive` | Homepage load, >=4 seeded events, architecture flow visible, mobile `390x844` layout without overflow, `/docs` hub + `/search/docs`, `/event/docs`, `/booking/docs`, CDN headers (`X-CDN-Cache: EDGE`, `Cache-Control`) |
| `test_auth_ui.py` | `auth` | Account registration via UI, booking panel state, sign out, case-insensitive sign-in, reload clears memory-only JWT, duplicate email (`409`) & bad password (`401`) errors, HTML5 validation blocks short password |
| `test_search_and_event_ui.py` | `search` | Combined `term`, `location`, `type`, `date` search after CDC sync, empty results message, `Show all` reset, `View seats` -> Redis `MISS` then `Refresh seats` -> Redis `HIT` |
| `test_booking_and_stripe_ui.py` | `booking` | Unauthenticated reservation guard, seat reservation (`10-minute` Redis lock), `Release lock`, Stripe declined card (`tok_chargeDeclined` -> `402`), Stripe checkout confirmation (`pm_card_visa` -> `pi_mock_`), disabled `booked` seat, booking card in `Your bookings` |
| `test_multiuser_and_queue_ui.py` | `booking` | Two isolated browser contexts: User A locks seat -> User B sees seat disabled as `reserved`, User A releases -> User B claims; high-demand `requires_queue` event blocks unqueued reserve (`428`), User A admitted (`#1`), User B waits (`position #1`), User A books -> User B promoted to `Admitted!` and books |

## Running the Tests

With the Ticketmaster Compose stack running (`./scripts/local-deploy.sh`):

```bash
# Run the full E2E suite (auto-creates .venv-e2e and installs Playwright Chromium on first run)
./scripts/test-e2e.sh

# Run a subset by marker
./scripts/test-e2e.sh -m api            # Playwright APIRequestContext tests only (no browser)
./scripts/test-e2e.sh -m "not api"      # Browser UI E2E tests only
./scripts/test-e2e.sh -m smoke
./scripts/test-e2e.sh -m "auth or booking"

# Watch browser execution live (headed mode with 250ms slow-mo)
E2E_HEADLESS=false E2E_SLOW_MO=250 ./scripts/test-e2e.sh -m booking

# Running a single test
E2E_HEADLESS=false E2E_SLOW_MO=1000 ./scripts/test-e2e.sh tests/e2e/specs/test_booking_and_stripe_ui.py::test_unauthenticated_user_cannot_reserve_seat

# Run against a custom port or GCP SSH tunnel
E2E_BASE_URL=http://127.0.0.1:8080 ./scripts/test-e2e.sh

# Inspect a saved failure trace
.venv-e2e/bin/playwright show-trace test-results/e2e/<test_name>_trace.zip
```

## Reusing the Framework in Future Projects

1. Copy `tests/e2e/framework/`, `tests/e2e/requirements.txt`, `tests/e2e/pytest.ini`, and `scripts/test-e2e.sh` into the new project repository.
2. Add project-specific Page Objects in `tests/e2e/pages/` inheriting from `BasePage`.
3. Update `tests/e2e/conftest.py` with fixtures for your new Page Objects and a project-specific `test_data` factory/cleanup hook using `ApiClient`.
4. Add specs in `tests/e2e/specs/` and configure `E2E_BASE_URL` for local or cloud runs.
