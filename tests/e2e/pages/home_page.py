"""Page Object for the Ticketmaster home page: Auth, Search, and Bookings panels."""
from playwright.sync_api import Locator, expect

from framework.base_page import BasePage


class HomePage(BasePage):
    """Encapsulates interactions on `/` (auth, event search, and bookings list)."""

    AUTH_FORM = '#auth'
    EMAIL_INPUT = '#auth input[name="email"]'
    PASSWORD_INPUT = '#auth input[name="password"]'
    SIGN_IN_BTN = '#auth button[type="submit"]'
    REGISTER_BTN = '#register'
    LOGOUT_BTN = '#logout'
    ACCOUNT_STATUS = '#account-status'
    AUTH_MESSAGE = '#auth-message'

    SEARCH_FORM = '#search-form'
    TERM_INPUT = '#search-form input[name="term"]'
    LOCATION_INPUT = '#search-form input[name="location"]'
    TYPE_SELECT = '#search-form select[name="type"]'
    DATE_INPUT = '#search-form input[name="date"]'
    SEARCH_BTN = '#search-form button[type="submit"]'
    RESET_SEARCH_BTN = '#reset-search'
    SEARCH_RESULTS = '#search-results'

    BOOKINGS_LIST = '#bookings'
    REFRESH_BOOKINGS_BTN = '#refresh-bookings'

    def load(self) -> 'HomePage':
        with self.wait_for_api('/search', method='GET'):
            self.open('/')
        return self

    def register(self, email: str, password: str, *, expect_success: bool = True) -> None:
        self.fill(self.EMAIL_INPUT, email)
        self.fill(self.PASSWORD_INPUT, password)
        if expect_success:
            with self.wait_for_api('/api/auth/register', method='POST'):
                self.click(self.REGISTER_BTN)
            self.expect_contains(self.ACCOUNT_STATUS, f'Signed in as {email.lower()}')
        else:
            self.click(self.REGISTER_BTN)

    def sign_in(self, email: str, password: str, *, expect_success: bool = True) -> None:
        self.fill(self.EMAIL_INPUT, email)
        self.fill(self.PASSWORD_INPUT, password)
        if expect_success:
            with self.wait_for_api('/api/auth/login', method='POST'):
                self.click(self.SIGN_IN_BTN)
            self.expect_contains(self.ACCOUNT_STATUS, f'Signed in as {email.lower()}')
        else:
            self.click(self.SIGN_IN_BTN)

    def sign_out(self) -> None:
        self.click(self.LOGOUT_BTN)
        self.expect_visible(self.AUTH_FORM)
        self.expect_contains(self.ACCOUNT_STATUS, 'Sign in or create an account')

    def search_events(
        self,
        *,
        term: str = '',
        location: str = '',
        event_type: str = '',
        date: str = '',
    ) -> None:
        self.fill(self.TERM_INPUT, term)
        self.fill(self.LOCATION_INPUT, location)
        self.select(self.TYPE_SELECT, event_type)
        self.fill(self.DATE_INPUT, date)
        with self.wait_for_api('/search', method='GET'):
            self.click(self.SEARCH_BTN)

    def reset_search(self) -> None:
        with self.wait_for_api('/search', method='GET'):
            self.click(self.RESET_SEARCH_BTN)

    def result_cards(self) -> Locator:
        return self.page.locator(f'{self.SEARCH_RESULTS} .card')

    def open_event_by_name(self, event_name: str) -> None:
        card = self.result_cards().filter(has_text=event_name).first
        expect(card).to_be_visible(timeout=self.timeout_ms)
        with self.wait_for_api('/api/events/', method='GET'):
            card.get_by_role('button', name='View seats →').click()

    def booking_cards(self) -> Locator:
        return self.page.locator(f'{self.BOOKINGS_LIST} .card')
