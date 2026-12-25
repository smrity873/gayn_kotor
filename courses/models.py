import os
import uuid
from decimal import Decimal
from urllib.parse import parse_qs, urlparse
from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.validators import FileExtensionValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from core.storage import (
    prepare_cleared_url_fields,
    private_storage,
    resolve_stored_file_url,
    sync_saved_file_urls,
)


def lesson_video_upload_to(instance, filename):
    ext = os.path.splitext(filename)[1].lower() or ".mp4"
    return f"lessons/{uuid.uuid4()}{ext}"


def format_duration_display(total_seconds: int) -> str:
    """Format duration in seconds into a human-readable label (never '0 min' for > 0s)."""
    seconds = max(0, int(total_seconds or 0))
    if seconds == 0:
        return "0 min"
    if seconds < 60:
        return f"{seconds}s"
    mins, rem = divmod(seconds, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}h {mins}m" if mins else f"{hours}h"
    if rem:
        return f"{mins}m {rem}s"
    return f"{mins} min"


def extract_youtube_video_id(url: str) -> str:
    """Extract the YouTube video ID from watch, short, embed, or shorts URLs."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    host = parsed.netloc.lower()
    if "youtu.be" in host:
        return parsed.path.strip("/").split("/")[0]
    if "youtube.com" in host:
        if parsed.path == "/watch":
            return parse_qs(parsed.query).get("v", [""])[0]
        if parsed.path.startswith("/embed/"):
            return parsed.path.split("/embed/", 1)[1].split("/")[0]
        if parsed.path.startswith("/shorts/"):
            return parsed.path.split("/shorts/", 1)[1].split("/")[0]
    return ""


def _rounded_minutes(total_seconds: int) -> int:
    seconds = max(0, int(total_seconds or 0))
    if seconds == 0:
        return 0
    return max(1, round(seconds / 60))


class PricingRule(models.Model):
    category = models.CharField(max_length=20, unique=True)
    min_per_hour = models.DecimalField(max_digits=10, decimal_places=2)
    max_per_hour = models.DecimalField(max_digits=10, decimal_places=2)

    class Meta:
        ordering = ["category"]

    def __str__(self):
        return f"{self.category}: {self.min_per_hour} - {self.max_per_hour} BDT/h"


class Course(models.Model):
    class Category(models.TextChoices):
        ACADEMIC = "academic", _("Academic")
        NON_ACADEMIC = "non_academic", _("Non-academic")

    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        PENDING = "pending", _("Pending Review")
        PUBLISHED = "published", _("Published")
        REJECTED = "rejected", _("Rejected")

    instructor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="courses",
    )
    title = models.CharField(max_length=255)
    description = models.TextField()
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.ACADEMIC,
    )
    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="Price in BDT",
    )
    thumbnail = models.ImageField(
        upload_to="course_thumbnails/",
        blank=True,
        null=True,
    )
    thumbnail_url = models.URLField(
        _("thumbnail URL"),
        max_length=1000,
        blank=True,
        default="",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reviewed_courses",
    )
    rejection_reason = models.TextField(blank=True, default="")
    reward_paid = models.BooleanField(default=False)
    total_duration_seconds = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.title

    def delete(self, *args, **kwargs):
        if self.reward_paid:
            try:
                from .services import deduct_course_credits_on_delete
                deduct_course_credits_on_delete(self)
            except Exception:
                pass
        if self.thumbnail:
            try:
                self.thumbnail.delete(save=False)
            except Exception:
                pass
        return super().delete(*args, **kwargs)

    @property
    def is_published(self):
        return self.status == self.Status.PUBLISHED

    def get_thumbnail_url(self):
        url = resolve_stored_file_url(self, "thumbnail", "thumbnail_url")
        if url:
            return url
        if self.pk:
            for lesson in self.lessons.all():
                vid = extract_youtube_video_id(lesson.video_url)
                if vid:
                    return f"https://img.youtube.com/vi/{vid}/hqdefault.jpg"
        return ""

    def save(self, *args, **kwargs):
        pairs = [("thumbnail", "thumbnail_url")]
        prepare_cleared_url_fields(self, pairs, kwargs)
        super().save(*args, **kwargs)
        sync_saved_file_urls(self, pairs, kwargs.get("update_fields"))

    @property
    def total_duration_minutes(self):
        return _rounded_minutes(self.total_duration_seconds)

    @property
    def total_duration_display(self):
        return format_duration_display(self.total_duration_seconds)

    @property
    def total_duration_hours(self):
        if 0 < self.total_duration_seconds < 360:
            return round(self.total_duration_seconds / 3600, 2)
        return round(self.total_duration_seconds / 3600, 1)

    def clean(self):
        super().clean()
        if self.price is not None and self.category:
            from .services import validate_course_price
            validate_course_price(self)

    def update_duration(self):
        total = self.lessons.aggregate(models.Sum("duration_seconds"))["duration_seconds__sum"] or 0
        self.total_duration_seconds = total
        self.save(update_fields=["total_duration_seconds", "updated_at"])
        return total


class Lesson(models.Model):
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name="lessons",
    )
    title = models.CharField(max_length=255)
    order = models.PositiveIntegerField(default=1)
    video_file = models.FileField(
        storage=private_storage,
        upload_to=lesson_video_upload_to,
        blank=True,
        null=True,
        validators=[FileExtensionValidator(["mp4"])],
    )
    video_file_url = models.URLField(
        _("video file URL"),
        max_length=1000,
        blank=True,
        default="",
    )
    video_url = models.URLField(
        max_length=500,
        blank=True,
        help_text=_("Optional YouTube unlisted video link"),
    )
    duration_seconds = models.PositiveIntegerField(default=0)
    is_free_preview = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["course", "order", "id"]

    def __str__(self):
        return f"{self.course.title} - #{self.order} {self.title}"

    def delete(self, *args, **kwargs):
        if self.video_file:
            try:
                self.video_file.delete(save=False)
            except Exception:
                pass
        return super().delete(*args, **kwargs)

    def get_video_url(self):
        if self.video_url:
            return self.video_url
        return resolve_stored_file_url(self, "video_file", "video_file_url")

    @property
    def embed_video_url(self):
        """Return an embed-safe URL for external YouTube links or the raw video_url."""
        url = (self.video_url or "").strip()
        if not url:
            return ""
        vid = extract_youtube_video_id(url)
        if vid:
            return f"https://www.youtube.com/embed/{vid}"
        return url

    def save(self, *args, **kwargs):
        pairs = [("video_file", "video_file_url")]
        prepare_cleared_url_fields(self, pairs, kwargs)
        if not self.duration_seconds and self.video_file:
            try:
                from .services import get_video_duration
                detected = get_video_duration(self.video_file)
                if detected:
                    self.duration_seconds = detected
                    if kwargs.get("update_fields") is not None:
                        kwargs["update_fields"] = list(set(kwargs["update_fields"]) | {"duration_seconds"})
            except Exception:
                pass
        super().save(*args, **kwargs)
        sync_saved_file_urls(self, pairs, kwargs.get("update_fields"))

    @property
    def duration_minutes(self):
        return _rounded_minutes(self.duration_seconds)

    @property
    def duration_display(self):
        return format_duration_display(self.duration_seconds)


class CoursePurchase(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="purchased_courses",
    )
    course = models.ForeignKey(
        Course,
        on_delete=models.CASCADE,
        related_name="purchases",
    )
    amount_paid = models.DecimalField(max_digits=10, decimal_places=2)
    commission_amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    seller_earning = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    transaction_id = models.CharField(max_length=100, unique=True, blank=True, null=True)
    is_successful = models.BooleanField(default=False)
    purchased_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-purchased_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "course"],
                condition=models.Q(is_successful=True),
                name="unique_successful_course_purchase",
            )
        ]

    def __str__(self):
        return f"{self.user.username} purchased {self.course.title}"
