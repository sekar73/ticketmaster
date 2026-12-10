"""Environment-driven configuration for the reusable Playwright framework."""
import os
from dataclasses import dataclass
from pathlib import Path


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def _default_base_url() -> str:
    for var in ('E2E_BASE_URL', 'TEST_BASE_URL'):
        val = os.environ.get(var)
        if val:
            return val.rstrip('/')
    port = os.environ.get('PORT')
    if not port:
        env_file = Path('.env')
        if env_file.exists():
            for line in env_file.read_text().splitlines():
                if line.startswith('PORT='):
                    port = line.split('=', 1)[1].strip()
                    break
    return f"http://localhost:{port or '8000'}"


@dataclass(frozen=True)
class E2EConfig:
    base_url: str
    browser: str = 'chromium'
    channel: str | None = None
    headless: bool = True
    slow_mo_ms: int = 0
    timeout_ms: int = 10000
    viewport_width: int = 1280
    viewport_height: int = 800
    artifacts_dir: Path = Path('test-results/e2e')
    trace_on_failure: bool = True
    screenshot_on_failure: bool = True

    @classmethod
    def from_env(cls) -> 'E2EConfig':
        return cls(
            base_url=_default_base_url(),
            browser=os.environ.get('E2E_BROWSER', 'chromium').strip().lower(),
            channel=os.environ.get('E2E_CHANNEL') or None,
            headless=_env_bool('E2E_HEADLESS', True),
            slow_mo_ms=int(os.environ.get('E2E_SLOW_MO', '0')),
            timeout_ms=int(os.environ.get('E2E_TIMEOUT_MS', '10000')),
            viewport_width=int(os.environ.get('E2E_VIEWPORT_WIDTH', '1280')),
            viewport_height=int(os.environ.get('E2E_VIEWPORT_HEIGHT', '800')),
            artifacts_dir=Path(os.environ.get('E2E_ARTIFACTS_DIR', 'test-results/e2e')),
            trace_on_failure=_env_bool('E2E_TRACE_ON_FAILURE', True),
            screenshot_on_failure=_env_bool('E2E_SCREENSHOT_ON_FAILURE', True),
        )
