"""Browser lifecycle, isolated multi-user contexts, and failure artifact capture."""
import re
from pathlib import Path
from playwright.sync_api import Browser, BrowserContext, Page, Playwright

from framework.config import E2EConfig


def _safe_filename(name: str) -> str:
    return re.sub(r'[^a-zA-Z0-9._-]+', '_', name).strip('_')


class BrowserManager:
    """Manages Playwright browser instances, isolated contexts, and failure artifacts."""

    def __init__(self, playwright: Playwright, config: E2EConfig):
        self.playwright = playwright
        self.config = config
        self._browser: Browser | None = None

    def launch(self) -> Browser:
        if self._browser is not None:
            return self._browser
        launcher = getattr(self.playwright, self.config.browser)
        kwargs = {
            'headless': self.config.headless,
            'slow_mo': self.config.slow_mo_ms,
        }
        if self.config.channel and self.config.browser == 'chromium':
            kwargs['channel'] = self.config.channel
        self._browser = launcher.launch(**kwargs)
        return self._browser

    def new_context(
        self,
        *,
        viewport: dict | None = None,
        enable_tracing: bool | None = None,
    ) -> BrowserContext:
        browser = self.launch()
        vp = viewport or {
            'width': self.config.viewport_width,
            'height': self.config.viewport_height,
        }
        context = browser.new_context(viewport=vp)
        context.set_default_timeout(self.config.timeout_ms)
        context.set_default_navigation_timeout(self.config.timeout_ms)

        should_trace = self.config.trace_on_failure if enable_tracing is None else enable_tracing
        if should_trace:
            context.tracing.start(screenshots=True, snapshots=True, sources=False)
        return context

    @staticmethod
    def attach_error_listeners(page: Page) -> tuple[list[str], list[str]]:
        console_errors: list[str] = []
        page_errors: list[str] = []
        failed_urls: list[str] = []

        def _on_console(msg):
            if msg.type == 'error':
                extra = f' (recent >=400 URLs: {failed_urls[-3:]})' if failed_urls else ''
                console_errors.append(f'{msg.text}{extra}')

        page.on('console', _on_console)
        page.on('pageerror', lambda err: page_errors.append(str(err)))
        page.on(
            'response',
            lambda resp: failed_urls.append(f'{resp.status} {resp.url}') if resp.status >= 400 else None,
        )
        return console_errors, page_errors

    def finalize_context(
        self,
        context: BrowserContext,
        pages: list[Page],
        test_name: str,
        failed: bool,
    ) -> None:
        safe = _safe_filename(test_name)
        if failed:
            self.config.artifacts_dir.mkdir(parents=True, exist_ok=True)
            if self.config.screenshot_on_failure:
                for idx, page in enumerate(pages):
                    if not page.is_closed():
                        shot_path = self.config.artifacts_dir / f'{safe}_page{idx}.png'
                        page.screenshot(path=str(shot_path), full_page=True)
            if self.config.trace_on_failure:
                trace_path = self.config.artifacts_dir / f'{safe}_trace.zip'
                context.tracing.stop(path=str(trace_path))
        elif self.config.trace_on_failure:
            try:
                context.tracing.stop()
            except Exception:
                pass
        context.close()

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
