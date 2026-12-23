import os
import re
import uuid

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _


def user_avatar_upload_to(instance, filename):
    ext = os.path.splitext(filename)[1].lower() or ".jpg"
    return f"avatars/{instance.pk or uuid.uuid4().hex[:12]}-{uuid.uuid4().hex[:8]}{ext}"


class User(AbstractUser):
    class Role(models.TextChoices):
        STUDENT = "student", _("Student")
        LECTURER = "lecturer", _("Lecturer")

    email = models.EmailField(_("email address"), unique=True)
    role = models.CharField(
        max_length=10,
        choices=Role.choices,
        default=Role.STUDENT,
    )
    id_number = models.CharField(
        _("ID number"),
        max_length=30,
        unique=True,
    )
    profile_picture = models.ImageField(
        _("profile picture"),
        upload_to=user_avatar_upload_to,
        blank=True,
        null=True,
    )
    profile_picture_url = models.URLField(
        _("profile picture URL"),
        max_length=1000,
        blank=True,
        default="",
    )
    is_email_verified = models.BooleanField(default=False)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    suspended_at = models.DateTimeField(null=True, blank=True)
    suspended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="suspended_users",
    )
    suspension_reason = models.TextField(blank=True, default="")

    @property
    def is_verified(self):
        return self.email_verified_at is not None

    @property
    def is_admin(self):
        return bool(self.is_superuser or self.is_staff)

    @property
    def is_cr(self):
        if self.role != self.Role.STUDENT:
            return False
        membership = getattr(self, "membership", None)
        return bool(
            membership is not None
            and membership.is_cr
            and membership.status == "approved"
        )

    @property
    def avatar_url(self):
        from core.storage import resolve_stored_file_url
        return resolve_stored_file_url(self, "profile_picture", "profile_picture_url")

    REQUIRED_FIELDS = []

    def save(self, *args, **kwargs):
        from core.storage import prepare_cleared_url_fields, sync_saved_file_urls
        pairs = [("profile_picture", "profile_picture_url")]
        prepare_cleared_url_fields(self, pairs, kwargs)
        super().save(*args, **kwargs)
        sync_saved_file_urls(self, pairs, kwargs.get("update_fields"))

    def clean(self):
        super().clean()
        if self.is_superuser or self.is_staff:
            return
        id_number = self.id_number or ""
        if self.role == self.Role.STUDENT:
            if not re.fullmatch(r"\d{15,17}", id_number):
                raise ValidationError(
                    {"id_number": _("Student ID must be 15 to 17 digits.")}
                )
        else:
            if not re.fullmatch(r"[A-Za-z0-9-]{3,30}", id_number):
                raise ValidationError(
                    {"id_number": _("Teacher ID must be 3 to 30 characters (letters, digits, hyphen).")}
                )

    def delete(self, *args, **kwargs):
        if self.is_superuser or self.is_staff:
            raise PermissionDenied(_("Admin user accounts cannot be deleted."))
        return super().delete(*args, **kwargs)

    def __str__(self):
        return self.get_full_name() or self.username


@receiver(pre_delete, sender=User)
def prevent_admin_user_deletion(sender, instance, **kwargs):
    if instance.is_superuser or instance.is_staff:
        raise PermissionDenied(_("Admin user accounts cannot be deleted."))
