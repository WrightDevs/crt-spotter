"""Billing abstraction for future SaaS plans.

No payments are implemented yet — this is the seam where Paystack,
Flutterwave, Stripe, etc. would plug in. The ``PaymentProvider`` protocol
defines the interface; ``NullProvider`` raises ``NotImplementedError``
for every operation, which is the default until a real provider is wired.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class PaymentProvider(Protocol):
    """Interface for a payment provider integration."""

    async def create_checkout(self, user_id: str, plan: str) -> str:
        """Create a checkout session and return a payment URL."""
        ...

    async def handle_webhook(self, payload: dict) -> dict:
        """Process a provider webhook and return {user_id, plan, status}."""
        ...

    async def cancel(self, user_id: str) -> bool:
        """Cancel a user's subscription. Returns True on success."""
        ...


class NullProvider:
    """Placeholder provider — raises NotImplementedError everywhere.

    Use this until a real payment provider is configured. It makes the
    absence of billing explicit rather than silently failing.
    """

    async def create_checkout(self, user_id: str, plan: str) -> str:
        raise NotImplementedError(
            "No payment provider configured. Set up a PaymentProvider "
            "implementation (e.g. Paystack, Flutterwave, Stripe) and "
            "wire it into the bot's checkout flow."
        )

    async def handle_webhook(self, payload: dict) -> dict:
        raise NotImplementedError(
            "No payment provider configured for webhook handling."
        )

    async def cancel(self, user_id: str) -> bool:
        raise NotImplementedError(
            "No payment provider configured for subscription cancellation."
        )


# Default provider instance — swap in a real one when payments are enabled.
payment_provider: PaymentProvider = NullProvider()


def set_payment_provider(provider: PaymentProvider) -> None:
    """Set the global payment provider (call at startup when ready)."""
    global payment_provider
    payment_provider = provider
