"""Page Object for the Ticketmaster Event, Virtual Queue, Seat Map, and Stripe Checkout panel."""
from playwright.sync_api import Locator, expect

from framework.base_page import BasePage


class EventPage(BasePage):
    """Encapsulates interactions inside `#event-panel`."""

    PANEL = '#event-panel'
    TITLE = '#event-title'
    META = '#event-meta'
    REFRESH_BTN = '#refresh-event'

    QUEUE_BOX = '#queue-box'
    QUEUE_STATUS_TEXT = '#queue-status-text'
    JOIN_QUEUE_BTN = '#join-queue'
    CHECK_QUEUE_BTN = '#check-queue'

    SEAT_MAP = '#seat-map'
    CHECKOUT_BOX = '#checkout-box'
    RESERVATION_INFO = '#reservation-info'
    PAYMENT_INPUT = '#confirm-form input[name="payment_method"]'
    CONFIRM_BTN = '#confirm-form button[type="submit"]'
    RELEASE_BTN = '#release-lock'
    BOOKING_MESSAGE = '#booking-message'

    def refresh(self) -> None:
        with self.wait_for_api('/api/events/', method='GET'):
            self.click(self.REFRESH_BTN)

    def seat_button(self, seat_label: str) -> Locator:
        return self.page.locator(f'{self.SEAT_MAP} button.seat').filter(has_text=seat_label).first

    def reserve_seat(self, seat_label: str, *, expect_success: bool = True) -> None:
        btn = self.seat_button(seat_label)
        expect(btn).to_be_visible(timeout=self.timeout_ms)
        if expect_success:
            with self.wait_for_api('/api/bookings/reserve', method='POST'):
                btn.click()
            self.expect_visible(self.CHECKOUT_BOX)
            self.expect_contains(self.RESERVATION_INFO, f'Seat {seat_label}')
        else:
            btn.click()

    def release_lock(self) -> None:
        with self.wait_for_api('/api/bookings/release', method='POST'):
            self.click(self.RELEASE_BTN)
        self.expect_hidden(self.CHECKOUT_BOX)
        self.expect_contains(self.BOOKING_MESSAGE, 'Reservation lock released.')

    def confirm_booking(self, payment_method: str = 'pm_card_visa', *, expect_success: bool = True) -> None:
        self.fill(self.PAYMENT_INPUT, payment_method)
        with self.wait_for_api('/api/bookings/confirm', method='POST'):
            self.click(self.CONFIRM_BTN)
        if expect_success:
            self.expect_contains(self.BOOKING_MESSAGE, 'confirmed!')

    def join_queue(self) -> None:
        with self.wait_for_api('/join', method='POST'):
            self.click(self.JOIN_QUEUE_BTN)

    def check_queue(self) -> None:
        with self.wait_for_api('/status', method='GET'):
            self.click(self.CHECK_QUEUE_BTN)
