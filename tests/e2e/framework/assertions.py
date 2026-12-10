"""Reusable Playwright assertions for runtime health, layout, and HTTP responses."""
from playwright.sync_api import Page


def assert_no_runtime_errors(
    console_errors: list[str],
    page_errors: list[str],
    *,
    allowed_console_substrings: tuple[str, ...] = (),
) -> None:
    """Fail if the page emitted uncaught exceptions or unexpected console errors."""
    assert not page_errors, f'Uncaught page errors detected: {page_errors}'
    unexpected = [
        err for err in console_errors
        if not any(sub in err for sub in allowed_console_substrings)
    ]
    assert not unexpected, f'Unexpected browser console errors: {unexpected}'


def assert_no_horizontal_overflow(page: Page) -> None:
    """Verify responsive page layout fits within the current viewport width."""
    overflow = page.evaluate(
        '() => document.documentElement.scrollWidth > window.innerWidth'
    )
    assert not overflow, 'Horizontal scroll overflow detected at current viewport'


def assert_response_status(status: int, body, expected: int = 200) -> None:
    assert status == expected, f'Expected HTTP {expected}, got {status}: {body!r}'
