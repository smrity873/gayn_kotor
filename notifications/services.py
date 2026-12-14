import logging

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction

from .models import Notification

logger = logging.getLogger(__name__)


def _send_notification_email(recipient_email, message, link=""):
    subject = f"[{getattr(settings, 'SITE_NAME', 'Gayn Kotor')}] New Notification"
    body = str(message)
    if link:
        body += f"\n\nView details: {link}"
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@localhost"),
            recipient_list=[recipient_email],
            fail_silently=False,
        )
    except Exception:
        logger.warning("Failed to send notification email to %s", recipient_email, exc_info=True)


def notify(user, message, link="", email=False):
    if not user or not getattr(user, "pk", None):
        return None

    clean_message = str(message)[:200]
    clean_link = str(link or "")[:200]
    notif = Notification.objects.create(user=user, message=clean_message, link=clean_link)

    recipient_email = getattr(user, "email", None)
    if email and recipient_email:
        transaction.on_commit(lambda: _send_notification_email(recipient_email, clean_message, clean_link))

    return notif


def notify_many(users, message, link="", email=False):
    if not users:
        return []

    clean_message = str(message)[:200]
    clean_link = str(link or "")[:200]

    unique_users = []
    seen_ids = set()
    for u in users:
        uid = getattr(u, "pk", None)
        if u and uid and uid not in seen_ids:
            seen_ids.add(uid)
            unique_users.append(u)

    if not unique_users:
        return []

    notifs = [Notification(user=u, message=clean_message, link=clean_link) for u in unique_users]
    created = Notification.objects.bulk_create(notifs)

    if email:
        emails = [getattr(u, "email", None) for u in unique_users if getattr(u, "email", None)]
        if emails:
            transaction.on_commit(
                lambda: [
                    _send_notification_email(addr, clean_message, clean_link)
                    for addr in emails
                ]
            )

    return created


def unread_count(user):
    if not user or not getattr(user, "pk", None):
        return 0
    return user.notifications.filter(is_read=False).count()
