from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from notifications.services import notify, notify_many

from .models import Batch, BatchMembership, ClassTeacherRequest, CRRequest

User = get_user_model()


def get_active_admins():
    """Returns active superusers/staff who handle administrative approvals."""
    return list(
        User.objects.filter(is_active=True)
        .filter(Q(is_superuser=True) | Q(is_staff=True))
        .distinct()
    )


@transaction.atomic
def submit_class_teacher_request(lecturer, batch, message=""):
    """Allows a lecturer to request assignment as Class Teacher for a batch."""
    if not lecturer or not getattr(lecturer, "is_authenticated", False):
        raise PermissionDenied(_("Please log in first to submit a Class Teacher request."))
    if lecturer.role != User.Role.LECTURER:
        raise ValidationError(_("Only lecturers can request to become a Class Teacher."))
    if batch.class_teacher_id == lecturer.pk:
        raise ValidationError(_("You are already the Class Teacher of this batch."))

    if ClassTeacherRequest.objects.filter(
        lecturer=lecturer,
        batch=batch,
        status=ClassTeacherRequest.Status.PENDING,
    ).exists():
        raise ValidationError(_("You already have a pending Class Teacher request for this batch."))

    req = ClassTeacherRequest.objects.create(
        lecturer=lecturer,
        batch=batch,
        message=(message or "").strip()[:500],
    )

    lecturer_name = lecturer.get_full_name() or lecturer.username
    admins = get_active_admins()
    if admins:
        notify_many(
            admins,
            f"Class Teacher request: {lecturer_name} requested to lead {batch}.",
            reverse("campus:manage"),
        )
    return req


@transaction.atomic
def approve_class_teacher_request(req, admin_user, note=""):
    """Admin approves a lecturer's request to become Class Teacher of a batch."""
    if not (admin_user and (admin_user.is_superuser or admin_user.is_staff)):
        raise PermissionDenied(_("Only administrators can approve Class Teacher requests."))

    locked = ClassTeacherRequest.objects.select_for_update().get(pk=req.pk)

    if locked.status != ClassTeacherRequest.Status.PENDING:
        return locked

    batch = Batch.objects.select_related("department", "class_teacher").get(pk=locked.batch_id)
    lecturer = locked.lecturer
    lecturer_name = lecturer.get_full_name() or lecturer.username

    if lecturer.role != User.Role.LECTURER:
        raise ValidationError(_("Only lecturers can be appointed as Class Teacher."))

    # Notify previous class teacher if replaced
    if batch.class_teacher and batch.class_teacher_id != lecturer.pk:
        notify(
            batch.class_teacher,
            f"{lecturer_name} has been assigned as the Class Teacher of {batch}.",
            reverse("campus:role_requests"),
        )

    batch.class_teacher = lecturer
    batch.save(update_fields=["class_teacher"])

    # If the lecturer signed up with this request and was awaiting admin activation, activate safely
    if not lecturer.is_active and not lecturer.suspended_at:
        lecturer.is_active = True
        lecturer.save(update_fields=["is_active"])

    locked.status = ClassTeacherRequest.Status.APPROVED
    locked.reviewed_by = admin_user
    locked.review_note = (note or "").strip()[:500]
    locked.reviewed_at = timezone.now()
    locked.save(update_fields=["status", "reviewed_by", "review_note", "reviewed_at"])

    notify(
        lecturer,
        f"Your request to become Class Teacher of {batch} has been approved!",
        reverse("campus:manage"),
    )
    return locked


@transaction.atomic
def reject_class_teacher_request(req, admin_user, note=""):
    """Admin rejects a lecturer's Class Teacher request."""
    if not (admin_user and (admin_user.is_superuser or admin_user.is_staff)):
        raise PermissionDenied(_("Only administrators can reject Class Teacher requests."))

    locked = ClassTeacherRequest.objects.select_for_update().get(pk=req.pk)

    if locked.status != ClassTeacherRequest.Status.PENDING:
        return locked

    locked.status = ClassTeacherRequest.Status.REJECTED
    locked.reviewed_by = admin_user
    locked.review_note = (note or "").strip()[:500]
    locked.reviewed_at = timezone.now()
    locked.save(update_fields=["status", "reviewed_by", "review_note", "reviewed_at"])

    msg = f"Your Class Teacher request for {locked.batch} was declined."
    if locked.review_note:
        msg += f" Reason: {locked.review_note}"
    notify(locked.lecturer, msg, reverse("campus:role_requests"))
    return locked


@transaction.atomic
def submit_cr_request(student, batch, message=""):
    """Allows a student to submit a CR request to their batch's Class Teacher."""
    if not student or not getattr(student, "is_authenticated", False):
        raise PermissionDenied(_("Please log in first to submit a CR request."))
    if student.role != User.Role.STUDENT:
        raise ValidationError(_("Only students can request to become Class Representative (CR)."))

    membership = BatchMembership.objects.filter(user=student).first()
    if membership:
        if membership.batch_id != batch.pk:
            raise ValidationError(_("You can only submit a CR request for your enrolled batch."))
        if membership.status == BatchMembership.Status.REJECTED:
            raise ValidationError(_("Your membership for this batch was rejected."))
        if membership.is_cr and membership.status == BatchMembership.Status.APPROVED:
            raise ValidationError(_("You are already the Class Representative (CR) of this batch."))
    else:
        membership = BatchMembership.objects.create(
            user=student,
            batch=batch,
            status=BatchMembership.Status.PENDING,
        )

    if CRRequest.objects.filter(
        student=student,
        batch=batch,
        status=CRRequest.Status.PENDING,
    ).exists():
        raise ValidationError(_("You already have a pending CR request for this batch."))

    req = CRRequest.objects.create(
        student=student,
        batch=batch,
        message=(message or "").strip()[:500],
    )

    student_name = student.get_full_name() or student.username
    if batch.class_teacher_id:
        notify(
            batch.class_teacher,
            f"CR request: {student_name} requested to become CR of {batch}.",
            reverse("campus:manage"),
        )
    else:
        admins = get_active_admins()
        if admins:
            notify_many(
                admins,
                f"CR request (no Class Teacher assigned): {student_name} for {batch}.",
                reverse("campus:manage"),
            )
    return req


@transaction.atomic
def approve_cr_request(req, reviewer, note=""):
    """Class Teacher or Admin approves a student's CR request."""
    locked = CRRequest.objects.select_for_update().get(pk=req.pk)

    batch = Batch.objects.select_related("department", "class_teacher").get(pk=locked.batch_id)
    is_authorized = bool(reviewer and (reviewer.is_superuser or reviewer.is_staff or batch.class_teacher_id == reviewer.pk))
    if not is_authorized:
        raise PermissionDenied(_("Only the batch Class Teacher or an administrator can approve CR requests."))

    if locked.status != CRRequest.Status.PENDING:
        return locked

    student = locked.student
    if student.role != User.Role.STUDENT:
        raise ValidationError(_("Only students can be appointed as Class Representative (CR)."))
    if not student.is_active:
        raise ValidationError(_("Cannot appoint an inactive or suspended student as CR."))

    student_name = student.get_full_name() or student.username

    # Demote previous CR(s) for this batch
    previous_crs = list(
        BatchMembership.objects.filter(batch=batch, is_cr=True)
        .exclude(user=student)
        .select_related("user")
    )
    for prev in previous_crs:
        prev.is_cr = False
        prev.save(update_fields=["is_cr"])
        notify(
            prev.user,
            f"You are no longer the CR of {batch}. {student_name} is the new CR.",
            reverse("core:home"),
        )

    membership, _ = BatchMembership.objects.get_or_create(
        user=student,
        defaults={"batch": batch, "status": BatchMembership.Status.APPROVED, "is_cr": True},
    )
    membership.batch = batch
    membership.status = BatchMembership.Status.APPROVED
    membership.is_cr = True
    membership.save(update_fields=["batch", "status", "is_cr"])

    locked.status = CRRequest.Status.APPROVED
    locked.reviewed_by = reviewer
    locked.review_note = (note or "").strip()[:500]
    locked.reviewed_at = timezone.now()
    locked.save(update_fields=["status", "reviewed_by", "review_note", "reviewed_at"])

    notify(
        student,
        f"Your CR request for {batch} was approved! You can now review batch notes.",
        reverse("notes:review_list"),
    )
    return locked


@transaction.atomic
def reject_cr_request(req, reviewer, note=""):
    """Class Teacher or Admin rejects a student's CR request."""
    locked = CRRequest.objects.select_for_update().get(pk=req.pk)

    batch = locked.batch
    is_authorized = bool(reviewer and (reviewer.is_superuser or reviewer.is_staff or batch.class_teacher_id == reviewer.pk))
    if not is_authorized:
        raise PermissionDenied(_("Only the batch Class Teacher or an administrator can reject CR requests."))

    if locked.status != CRRequest.Status.PENDING:
        return locked

    locked.status = CRRequest.Status.REJECTED
    locked.reviewed_by = reviewer
    locked.review_note = (note or "").strip()[:500]
    locked.reviewed_at = timezone.now()
    locked.save(update_fields=["status", "reviewed_by", "review_note", "reviewed_at"])

    msg = f"Your CR request for {batch} was declined."
    if locked.review_note:
        msg += f" Reason: {locked.review_note}"
    notify(locked.student, msg, reverse("campus:role_requests"))
    return locked
