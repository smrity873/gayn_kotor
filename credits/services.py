import logging

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Sum
from django.urls import reverse

from notifications.services import notify

from .models import CreditLedger

logger = logging.getLogger(__name__)


def get_balance(user, request=None):
    """
    Returns user credit balance.
    Caches per-request to prevent redundant SUM aggregates during template rendering (PRD 8.2).
    """
    if request and hasattr(request, "_cached_credit_balance"):
        return request._cached_credit_balance

    total = user.ledger.aggregate(total=Sum("amount"))["total"] or 0
    if request:
        setattr(request, "_cached_credit_balance", total)
    return total


@transaction.atomic
def add_entry(user, amount, reason, description="", allow_negative=False, notify=True, reverses=None, request=None):
    # Invalidate per-request cache on write (PRD 8.2)
    if request and hasattr(request, "_cached_credit_balance"):
        try:
            delattr(request, "_cached_credit_balance")
        except AttributeError:
            pass

    if amount < 0:
        get_user_model().objects.select_for_update().get(pk=user.pk)
        if not allow_negative and get_balance(user) + amount < 0:
            raise ValueError("Not enough credits.")

    entry = CreditLedger.objects.create(
        user=user,
        amount=amount,
        reason=reason,
        description=description,
        reverses=reverses,
    )

    if notify and amount != 0:
        sign = "+" if amount > 0 else ""
        msg = f"{sign}{amount} nuts"
        if description:
            msg += f": {description}"
        else:
            msg += f" ({reason.replace('_', ' ').capitalize()})"

        try:
            from notifications.services import notify as send_notification
            send_notification(user, msg, reverse("credits:hollow"))
        except Exception:
            logger.exception("Failed to send credit notification to user %s", user.pk)

    return entry


@transaction.atomic
def reverse_entry(entry):
    """Reverses a given CreditLedger entry by creating a REVERSAL row (allow_negative=True)
    with description 'Reversal of #<id>' and linking reverses=entry.
    Raises ValueError if entry is already a reversal or has already been reversed.
    """
    if entry.reason == CreditLedger.Reason.REVERSAL:
        raise ValueError(f"Entry #{entry.id} is already a reversal.")
    if hasattr(entry, "reversed_by") and entry.reversed_by is not None:
        raise ValueError(f"Entry #{entry.id} has already been reversed by #{entry.reversed_by.id}.")
    if CreditLedger.objects.filter(reverses=entry).exists():
        raise ValueError(f"Entry #{entry.id} has already been reversed.")

    return add_entry(
        user=entry.user,
        amount=-entry.amount,
        reason=CreditLedger.Reason.REVERSAL,
        description=f"Reversal of #{entry.id}",
        allow_negative=True,
        notify=True,
        reverses=entry,
    )


@transaction.atomic
def grant_signup_bonus(user):
    get_user_model().objects.select_for_update().get(pk=user.pk)
    if CreditLedger.objects.filter(user=user, reason=CreditLedger.Reason.SIGNUP_BONUS).exists():
        return None

    amount = getattr(settings, "SIGNUP_BONUS", 30)
    entry = add_entry(user, amount, CreditLedger.Reason.SIGNUP_BONUS, "Welcome bonus", notify=False)
    try:
        bonus_msg = (
            f"You received {amount} nuts welcome bonus for verifying your email!"
            if getattr(user, "is_verified", False)
            else f"Welcome to {getattr(settings, 'SITE_NAME', 'Gayn Kotor')}! You received {amount} nuts welcome bonus."
        )
        notify(
            user,
            bonus_msg,
            reverse("credits:hollow"),
        )
    except Exception:
        logger.exception("Failed to send signup bonus notification to user %s", user.pk)
    return entry


def fulfill_credit_topup(order):
    """Fulfills a PaymentOrder with purpose='credit_topup'.
    Computes credits server-side: credits = int(order.amount_bdt / CREDIT_PRICE_BDT)
    Writes a PURCHASE ledger entry and notifies the user.
    """
    from decimal import Decimal

    credit_price = getattr(settings, "CREDIT_PRICE_BDT", Decimal("1"))
    credits_to_add = int(order.amount_bdt / credit_price)

    add_entry(
        user=order.user,
        amount=credits_to_add,
        reason=CreditLedger.Reason.PURCHASE,
        description=f"Purchased via {order.gateway} (Order #{str(order.id)[:8]})",
        notify=False,
    )

    try:
        notify(
            order.user,
            f"Payment successful! You received {credits_to_add} nuts for {order.amount_bdt} BDT.",
            reverse("credits:hollow"),
        )
    except Exception:
        pass
