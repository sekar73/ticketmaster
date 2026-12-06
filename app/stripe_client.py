"""Stripe payment gateway adapter supporting local mock mode and Stripe test API."""
import base64
import json
import os
import secrets
import urllib.error
import urllib.parse
import urllib.request


class PaymentError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def charge_payment(amount_cents: int, payment_details: dict, metadata: dict) -> dict:
    """Create and confirm a payment intent via mock Stripe or Stripe test API."""
    if amount_cents <= 0:
        raise PaymentError(422, 'Payment amount must be positive')

    mode = os.environ.get('STRIPE_MODE', 'mock').lower()
    if mode == 'live':
        return _charge_stripe_live(amount_cents, payment_details, metadata)
    return _charge_stripe_mock(amount_cents, payment_details, metadata)


def _charge_stripe_mock(amount_cents: int, payment_details: dict, metadata: dict) -> dict:
    token = str(
        payment_details.get('payment_method')
        or payment_details.get('token')
        or payment_details.get('card_number')
        or ''
    ).strip()
    if not token:
        raise PaymentError(422, 'Payment details require payment_method, token, or card_number')
    declined_tokens = {'tok_chargeDeclined', 'pm_card_chargeDeclined', 'fail'}
    if token in declined_tokens or token.endswith('0002') or payment_details.get('simulate_failure'):
        raise PaymentError(402, 'Stripe payment declined')
    return {
        'id': 'pi_mock_' + secrets.token_hex(12),
        'status': 'succeeded',
        'amount_cents': amount_cents,
        'currency': str(payment_details.get('currency') or 'usd').lower(),
        'provider': 'stripe-mock',
        'metadata': metadata,
    }


def _charge_stripe_live(amount_cents: int, payment_details: dict, metadata: dict) -> dict:
    secret_key = os.environ.get('STRIPE_SECRET_KEY', '').strip()
    if not secret_key:
        raise PaymentError(503, 'STRIPE_SECRET_KEY is not configured for live Stripe mode')
    payment_method = str(
        payment_details.get('payment_method') or payment_details.get('token') or ''
    ).strip()
    if not payment_method:
        raise PaymentError(422, 'payment_method is required for Stripe live mode')

    form = {
        'amount': str(amount_cents),
        'currency': str(payment_details.get('currency') or 'usd').lower(),
        'payment_method': payment_method,
        'confirm': 'true',
        'automatic_payment_methods[enabled]': 'true',
        'automatic_payment_methods[allow_redirects]': 'never',
    }
    for k, v in metadata.items():
        form[f'metadata[{k}]'] = str(v)

    auth_header = base64.b64encode((secret_key + ':').encode()).decode()
    req = urllib.request.Request(
        'https://api.stripe.com/v1/payment_intents',
        data=urllib.parse.urlencode(form).encode(),
        method='POST',
        headers={
            'Authorization': 'Basic ' + auth_header,
            'Content-Type': 'application/x-www-form-urlencoded',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            err_msg = json.loads(raw).get('error', {}).get('message', raw)
        except ValueError:
            err_msg = raw
        status = 402 if 400 <= exc.code < 500 else 502
        raise PaymentError(status, f'Stripe error: {err_msg}')
    except urllib.error.URLError as exc:
        raise PaymentError(502, f'Stripe unreachable: {exc.reason}')

    if payload.get('status') != 'succeeded':
        raise PaymentError(402, f"Stripe payment status: {payload.get('status')}")
    return {
        'id': payload['id'],
        'status': payload['status'],
        'amount_cents': amount_cents,
        'currency': payload.get('currency', 'usd'),
        'provider': 'stripe-live',
        'metadata': metadata,
    }
