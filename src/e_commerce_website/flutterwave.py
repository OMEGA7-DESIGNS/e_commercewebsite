"""HTTP client for Flutterwave hosted checkout and transaction verification."""

import hmac
from dataclasses import dataclass
from decimal import Decimal

import httpx

from .config import Settings


class FlutterwaveError(RuntimeError):
    """Represent a failed or invalid response from Flutterwave."""


@dataclass(frozen=True)
class VerifiedTransaction:
    """Hold transaction values returned by Flutterwave's verify endpoint."""

    transaction_id: str
    tx_ref: str
    status: str
    amount: Decimal
    currency: str


class FlutterwaveClient:
    """Initialize hosted NGN payments and verify transactions server-side."""

    API_BASE_URL = "https://api.flutterwave.com/v3"
    TIMEOUT_SECONDS = 10.0

    def __init__(self, settings: Settings) -> None:
        """Store the settings required to authenticate with Flutterwave."""
        self._settings = settings

    def initialize_payment(
        self,
        tx_ref: str,
        amount: Decimal,
        currency: str,
        customer_email: str,
    ) -> str:
        """Create a hosted checkout session and return its redirect URL."""
        secret_key = self._get_secret_key()
        redirect_url = self._settings.flutterwave_redirect_url
        if not redirect_url:
            raise FlutterwaveError("FLUTTERWAVE_REDIRECT_URL is not configured")

        payload = {
            "tx_ref": tx_ref,
            "amount": str(amount),
            "currency": currency,
            "redirect_url": redirect_url,
            "customer": {"email": customer_email},
            "customizations": {"title": "E-commerce order"},
        }
        try:
            response = httpx.post(
                f"{self.API_BASE_URL}/payments",
                headers={"Authorization": f"Bearer {secret_key}"},
                json=payload,
                timeout=self.TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise FlutterwaveError("Could not initialize Flutterwave payment") from error

        if not isinstance(body, dict):
            raise FlutterwaveError("Flutterwave returned an invalid checkout response")
        data = body.get("data")
        link = data.get("link") if isinstance(data, dict) else None
        if body.get("status") != "success" or not isinstance(link, str) or not link:
            raise FlutterwaveError("Flutterwave returned an invalid checkout response")
        return link

    def verify_transaction(self, transaction_id: str) -> VerifiedTransaction:
        """Fetch and parse the provider's authoritative transaction record."""
        secret_key = self._get_secret_key()
        try:
            response = httpx.get(
                f"{self.API_BASE_URL}/transactions/{transaction_id}/verify",
                headers={"Authorization": f"Bearer {secret_key}"},
                timeout=self.TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            body = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise FlutterwaveError("Could not verify Flutterwave transaction") from error

        if not isinstance(body, dict):
            raise FlutterwaveError("Flutterwave returned an invalid verification response")
        data = body.get("data")
        if body.get("status") != "success" or not isinstance(data, dict):
            raise FlutterwaveError("Flutterwave returned an invalid verification response")
        try:
            return VerifiedTransaction(
                transaction_id=str(data["id"]),
                tx_ref=str(data["tx_ref"]),
                status=str(data["status"]),
                amount=Decimal(str(data["amount"])),
                currency=str(data["currency"]),
            )
        except (KeyError, ArithmeticError, ValueError) as error:
            raise FlutterwaveError("Flutterwave transaction data is incomplete") from error

    def verify_webhook_signature(self, signature: str | None) -> bool:
        """Compare Flutterwave's v3 webhook hash with the configured secret hash."""
        configured_hash = self._settings.flutterwave_webhook_secret_hash
        if configured_hash is None or signature is None:
            return False
        return hmac.compare_digest(
            signature,
            configured_hash.get_secret_value(),
        )

    def _get_secret_key(self) -> str:
        """Return the configured secret key or report missing payment settings."""
        if self._settings.flutterwave_secret_key is None:
            raise FlutterwaveError("FLUTTERWAVE_SECRET_KEY is not configured")
        return self._settings.flutterwave_secret_key.get_secret_value()
