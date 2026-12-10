"""Base Page Object Model (POM) class shared across applications."""
from contextlib import contextmanager
from pathlib import Path
from playwright.sync_api import Locator, Page, expect


class BasePage:
    """Reusable Playwright page wrapper with auto-waiting assertions and API sync helpers."""

    def __init__(self, page: Page, base_url: str, timeout_ms: int = 10000):
        self.page = page
        self.base_url = base_url.rstrip('/')
        self.timeout_ms = timeout_ms

    def open(self, path: str = '/') -> 'BasePage':
        target = path if path.startswith('http') else f'{self.base_url}{path}'
        self.page.goto(target, wait_until='domcontentloaded')
        return self

    def locator(self, selector: str) -> Locator:
        return self.page.locator(selector)

    def fill(self, selector: str, value: str) -> None:
        self.page.locator(selector).fill(value)

    def click(self, selector: str) -> None:
        self.page.locator(selector).click()

    def select(self, selector: str, value: str) -> None:
        self.page.locator(selector).select_option(value)

    def expect_visible(self, selector: str | Locator) -> None:
        loc = selector if isinstance(selector, Locator) else self.page.locator(selector)
        expect(loc).to_be_visible(timeout=self.timeout_ms)

    def expect_hidden(self, selector: str | Locator) -> None:
        loc = selector if isinstance(selector, Locator) else self.page.locator(selector)
        expect(loc).to_be_hidden(timeout=self.timeout_ms)

    def expect_text(self, selector: str | Locator, expected: str) -> None:
        loc = selector if isinstance(selector, Locator) else self.page.locator(selector)
        expect(loc).to_have_text(expected, timeout=self.timeout_ms)

    def expect_contains(self, selector: str | Locator, substring: str) -> None:
        loc = selector if isinstance(selector, Locator) else self.page.locator(selector)
        expect(loc).to_contain_text(substring, timeout=self.timeout_ms)

    @contextmanager
    def wait_for_api(self, path_substring: str, method: str | None = None):
        """Wait deterministically for a matching XHR/fetch response triggered inside the block."""
        def _matches(resp) -> bool:
            if path_substring not in resp.url:
                return False
            if method and resp.request.method.upper() != method.upper():
                return False
            return True

        with self.page.expect_response(_matches, timeout=self.timeout_ms) as info:
            yield info

    def save_screenshot(self, path: str | Path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.page.screenshot(path=str(path), full_page=True)
