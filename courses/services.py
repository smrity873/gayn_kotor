from decimal import Decimal
import os
import mutagen
from mutagen.mp4 import MP4
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from accounts.models import User
from campus.models import BatchMembership
from notifications.services import notify, notify_many
from payments.models import PaymentOrder, WalletEntry
from .models import Course, Lesson, PricingRule, CoursePurchase


def can_sell(user) -> bool:
    """
    Allow any active, email-verified (when required) student or lecturer,
    plus admins, to upload and publish courses.
    """
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if user.is_superuser or user.is_staff:
        return True
    if getattr(settings, "REQUIRE_EMAIL_VERIFICATION", False) and not (
        getattr(user, "is_email_verified", False) or getattr(user, "is_verified", False)
    ):
        return False
    return user.role in (User.Role.LECTURER, User.Role.STUDENT)


def is_course_reviewer(user) -> bool:
    """Teachers (lecturers) and admins (is_superuser or is_staff) can review courses."""
    if not user or not user.is_authenticated or not user.is_active:
        return False
    return bool(user.is_superuser or user.is_staff or user.role == User.Role.LECTURER)


def reviewable_courses():
    """Return courses awaiting review or drafts that already contain lessons."""
    from django.db.models import Case, IntegerField, Value, When

    return (
        Course.objects.filter(
            Q(status=Course.Status.PENDING)
            | Q(status=Course.Status.DRAFT, lessons__isnull=False)
        )
        .select_related("instructor", "reviewed_by")
        .prefetch_related("lessons")
        .distinct()
        .annotate(
            review_priority=Case(
                When(status=Course.Status.PENDING, then=Value(0)),
                default=Value(1),
                output_field=IntegerField(),
            )
        )
        .order_by("review_priority", "-updated_at")
    )


@transaction.atomic
def submit_course_for_review(course: Course) -> Course:
    """Move a draft course into Pending Review and notify teachers and admins."""
    if not course.lessons.exists():
        raise ValidationError(_("Add at least one lesson before submitting your course for review."))

    course.status = Course.Status.PENDING
    course.rejection_reason = ""
    course.save(update_fields=["status", "rejection_reason", "updated_at"])

    reviewers = list(
        User.objects.filter(is_active=True)
        .filter(Q(is_superuser=True) | Q(is_staff=True) | Q(role=User.Role.LECTURER))
        .exclude(pk=course.instructor_id)
        .distinct()
    )
    if reviewers:
        author = course.instructor.get_full_name() or course.instructor.username
        notify_many(
            reviewers,
            f'Course pending review: "{course.title}" by {author}.',
            reverse("courses:review_list"),
        )
    return course


@transaction.atomic
def approve_and_publish_course(course: Course, reviewer=None) -> int:
    """Publish a course and award the publish reward nuts once. Returns nuts awarded."""
    if not course.lessons.exists():
        raise ValidationError(_("A course must have at least one lesson before publishing."))

    course.status = Course.Status.PUBLISHED
    course.rejection_reason = ""
    if reviewer is not None:
        course.reviewed_by = reviewer

    reward_nuts = 0
    if not course.reward_paid:
        course.reward_paid = True
        publish_reward = getattr(settings, "COURSE_PUBLISH_REWARD", 20)
        from credits.models import CreditLedger
        from credits.services import add_entry

        add_entry(
            course.instructor,
            publish_reward,
            CreditLedger.Reason.COURSE_PUBLISH,
            f"Course published: {course.title}",
            notify=(reviewer is None),
        )
        reward_nuts = publish_reward

    course.save(update_fields=["status", "reviewed_by", "rejection_reason", "reward_paid", "updated_at"])

    if reviewer is not None and reviewer.pk != course.instructor_id:
        text = f'Your course "{course.title}" was approved and published!'
        if reward_nuts > 0:
            text += f" You earned {reward_nuts} nuts."
        notify(course.instructor, text, reverse("courses:course_detail", args=[course.pk]))

    return reward_nuts


@transaction.atomic
def reject_course(course: Course, reviewer, reason: str) -> Course:
    """Reject a course under review with a mandatory reason and notify its instructor."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValidationError(_("Please provide a reason for rejecting this course."))

    course.status = Course.Status.REJECTED
    course.reviewed_by = reviewer
    course.rejection_reason = clean_reason
    course.save(update_fields=["status", "reviewed_by", "rejection_reason", "updated_at"])

    notify(
        course.instructor,
        f'Your course "{course.title}" was rejected. Reason: {clean_reason}',
        reverse("courses:my_courses"),
    )
    return course


def get_video_duration(file_obj) -> int:
    """
    Reads the video duration in seconds using mutagen (pure Python).
    Accepts a filename/path or a file-like object.
    Returns integer duration in seconds (at least 1), or None if it cannot be read.
    """
    if not file_obj:
        return None

    # If it's a file path or string
    if isinstance(file_obj, str):
        if not os.path.exists(file_obj):
            return None
        try:
            audio_video = mutagen.File(file_obj)
            if audio_video and getattr(audio_video, "info", None) and hasattr(audio_video.info, "length"):
                return max(1, round(audio_video.info.length))
            mp4 = MP4(file_obj)
            if mp4 and getattr(mp4, "info", None) and hasattr(mp4.info, "length"):
                return max(1, round(mp4.info.length))
        except Exception:
            return None

    # If it's an UploadedFile with temporary_file_path()
    if hasattr(file_obj, "temporary_file_path"):
        try:
            path = file_obj.temporary_file_path()
            return get_video_duration(path)
        except Exception:
            pass

    # If it's a file-like object or FieldFile
    pos = file_obj.tell() if hasattr(file_obj, "tell") else 0
    try:
        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        audio_video = mutagen.File(file_obj)
        if audio_video and getattr(audio_video, "info", None) and hasattr(audio_video.info, "length"):
            return max(1, round(audio_video.info.length))

        if hasattr(file_obj, "seek"):
            file_obj.seek(0)
        mp4 = MP4(fileobj=file_obj)
        if mp4 and getattr(mp4, "info", None) and hasattr(mp4.info, "length"):
            return max(1, round(mp4.info.length))
    except Exception:
        return None
    finally:
        if hasattr(file_obj, "seek"):
            try:
                file_obj.seek(pos)
            except Exception:
                pass

    return None


def validate_video_file(file_obj, course: Course = None):
    """
    PRD 7.3: Validates that uploaded file is MP4 and within per-file and per-course size limits.
    """
    if not file_obj:
        return

    name = getattr(file_obj, "name", "")
    ext = os.path.splitext(name)[1].lower()
    if ext != ".mp4":
        raise ValidationError(_("Only MP4 video files (.mp4) are allowed."))

    max_mb = getattr(settings, "COURSE_VIDEO_MAX_MB", 300)
    size = getattr(file_obj, "size", 0)
    if size > max_mb * 1024 * 1024:
        raise ValidationError(_("Video file exceeds maximum size of %(max)d MB.") % {"max": max_mb})

    if course and course.pk:
        max_total_mb = getattr(settings, "COURSE_MAX_TOTAL_MB", 2000)
        total_existing = 0
        for lesson in course.lessons.exclude(video_file=""):
            if lesson.video_file:
                try:
                    total_existing += lesson.video_file.size
                except Exception:
                    pass
        if (total_existing + size) > max_total_mb * 1024 * 1024:
            raise ValidationError(
                _("Total course video size would exceed the limit of %(max)d MB.")
                % {"max": max_total_mb}
            )

    duration = get_video_duration(file_obj)
    if duration is None or duration <= 0:
        raise ValidationError(_("Could not read video duration. Please upload a valid MP4 file."))

    return duration


def get_default_pricing_rates(category: str):
    """Fallback rates if database PricingRule has not been seeded yet."""
    if category == Course.Category.ACADEMIC:
        return Decimal("50.00"), Decimal("150.00")
    return Decimal("200.00"), Decimal("600.00")


def get_allowed_price_range(category: str, total_duration_seconds: int):
    """
    PRD 7.2:
    billable_hours = max(total_duration_seconds / 3600, COURSE_MIN_BILLABLE_HOURS)
    Allowed price is [min_per_hour * billable_hours, max_per_hour * billable_hours].
    Boundary values (exactly min and exactly max) are accepted.
    """
    rule = PricingRule.objects.filter(category=category).first()
    if rule:
        min_rate = rule.min_per_hour
        max_rate = rule.max_per_hour
    else:
        min_rate, max_rate = get_default_pricing_rates(category)

    min_hours_cfg = Decimal(str(getattr(settings, "COURSE_MIN_BILLABLE_HOURS", 0.5)))
    actual_hours = Decimal(str(total_duration_seconds)) / Decimal("3600")
    billable_hours = max(actual_hours, min_hours_cfg)

    min_price = (min_rate * billable_hours).quantize(Decimal("0.01"))
    max_price = (max_rate * billable_hours).quantize(Decimal("0.01"))
    return min_price, max_price


def validate_course_price(course: Course):
    """
    Validates that course.price is within [min_price, max_price].
    Raises ValidationError if out of range.
    """
    min_price, max_price = get_allowed_price_range(course.category, course.total_duration_seconds)
    if course.price < min_price or course.price > max_price:
        raise ValidationError(
            _(
                "Price %(price)s BDT is outside the allowed range of %(min)s - %(max)s BDT for %(category)s course (%(dur)d min)."
            )
            % {
                "price": course.price,
                "min": min_price,
                "max": max_price,
                "category": course.get_category_display(),
                "dur": course.total_duration_minutes,
            }
        )


def check_and_update_course_on_lesson_change(course: Course):
    """
    PRD 7.2: If lessons change after publishing and the price falls outside the range,
    the course is automatically moved back to draft and the seller is notified.
    """
    course.update_duration()
    if course.status == Course.Status.PUBLISHED:
        min_price, max_price = get_allowed_price_range(course.category, course.total_duration_seconds)
        if course.price < min_price or course.price > max_price:
            course.status = Course.Status.DRAFT
            course.save(update_fields=["status", "updated_at"])
            notify(
                user=course.instructor,
                message=_(
                    "Your course '%(title)s' duration changed and the price %(price)s BDT is no longer within the allowed range (%(min)s - %(max)s BDT). It has been reverted to draft."
                )
                % {
                    "title": course.title,
                    "price": course.price,
                    "min": min_price,
                    "max": max_price,
                },
                link=f"/courses/{course.id}/edit/",
            )


@transaction.atomic
def fulfill_course_purchase(order: PaymentOrder) -> CoursePurchase:
    """
    PRD 7.6:
    Creates CoursePurchase, splits commission (COURSE_COMMISSION_PERCENT),
    credits seller's wallet via WalletEntry (append-only), and notifies seller.
    Fulfilment is idempotent; second purchase of the same course is blocked.
    """
    course = Course.objects.select_for_update().get(id=int(order.reference_id))

    # Idempotency check:
    existing = CoursePurchase.objects.filter(user=order.user, course=course, is_successful=True).first()
    if existing:
        return existing

    commission_pct = Decimal(str(getattr(settings, "COURSE_COMMISSION_PERCENT", 10))) / Decimal("100")
    commission_amount = (order.amount_bdt * commission_pct).quantize(Decimal("0.01"))
    seller_earning = (order.amount_bdt - commission_amount).quantize(Decimal("0.01"))

    purchase = CoursePurchase.objects.create(
        user=order.user,
        course=course,
        amount_paid=order.amount_bdt,
        commission_amount=commission_amount,
        seller_earning=seller_earning,
        transaction_id=str(order.id),
        is_successful=True,
    )

    # Credit seller wallet
    WalletEntry.objects.create(
        user=course.instructor,
        amount=seller_earning,
        reason=WalletEntry.Reason.COURSE_SALE,
        reference=f"order:{order.id}:course:{course.id}",
    )

    # Notify instructor
    notify(
        user=course.instructor,
        message=_(
            "User @%(buyer)s purchased your course '%(course)s'. You earned %(earning)s BDT (after %(comm)s BDT commission)."
        )
        % {
            "buyer": order.user.username,
            "course": course.title,
            "earning": seller_earning,
            "comm": commission_amount,
        },
        link=f"/courses/{course.id}/",
    )

    # Notify buyer
    notify(
        user=order.user,
        message=_("You have successfully purchased '%(course)s'! You can start learning right now.")
        % {"course": course.title},
        link=f"/courses/{course.id}/learn/",
    )

    return purchase


@transaction.atomic
def deduct_course_credits_on_delete(course):
    """
    Reverses the course publish nuts reward if paid upon deletion.
    Uses reverse_entry() if an unreversed COURSE_PUBLISH entry is found,
    or adds a REVERSAL entry with allow_negative=True.
    Returns the total number of nuts deducted.
    """
    from credits.models import CreditLedger
    from credits.services import add_entry, reverse_entry
    from django.db.models import Q

    instructor = course.instructor
    total_deducted = 0
    publish_reward = getattr(settings, "COURSE_PUBLISH_REWARD", 20)

    entries = list(
        CreditLedger.objects.filter(
            user=instructor,
            reason=CreditLedger.Reason.COURSE_PUBLISH,
            reversed_by__isnull=True,
        ).filter(
            Q(description__icontains=course.title) | Q(description__icontains=str(course.id))
        )
    )

    if entries:
        for entry in entries:
            try:
                reverse_entry(entry)
                total_deducted += entry.amount
            except ValueError:
                pass
    elif getattr(course, "reward_paid", False) or course.status == Course.Status.PUBLISHED:
        add_entry(
            instructor,
            -publish_reward,
            CreditLedger.Reason.REVERSAL,
            f"Reward reversed: Course '{course.title}' deleted",
            allow_negative=True,
            notify=True,
        )
        total_deducted += publish_reward

    course.reward_paid = False
    return total_deducted
