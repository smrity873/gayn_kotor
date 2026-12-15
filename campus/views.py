from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST

from notifications.services import notify

from .models import Batch, BatchMembership, ClassTeacherRequest, CRRequest
from .services import (
    approve_class_teacher_request,
    approve_cr_request,
    reject_class_teacher_request,
    reject_cr_request,
    submit_class_teacher_request,
    submit_cr_request,
)

User = get_user_model()


def role_requests(request):
    """Unified portal for lecturers to request Class Teacher role and students to request CR role.
    Unauthenticated visitors are prompted to log in first before submitting a request.
    """
    if not request.user.is_authenticated:
        if request.method == "POST":
            messages.warning(request, _("Please log in first to submit a Class Teacher or CR request."))
            return redirect(f"{reverse('accounts:login')}?next={reverse('campus:role_requests')}")
        return render(
            request,
            "campus/role_requests.html",
            {
                "login_required_prompt": True,
                "login_next_url": f"{reverse('accounts:login')}?next={reverse('campus:role_requests')}",
            },
        )

    user = request.user

    if request.method == "POST":
        request_type = request.POST.get("request_type", "").strip()
        batch_id = request.POST.get("batch_id", "").strip()
        msg_text = request.POST.get("message", "").strip()

        try:
            if request_type == "class_teacher" or (not request_type and user.role == User.Role.LECTURER):
                if not batch_id.isdigit():
                    raise ValidationError(_("Please select a valid batch."))
                batch = get_object_or_404(Batch.objects.select_related("department"), pk=int(batch_id))
                submit_class_teacher_request(user, batch, message=msg_text)
                messages.success(
                    request,
                    _("Your Class Teacher request for %(batch)s has been sent to the administrator.")
                    % {"batch": batch},
                )
            elif request_type == "cr" or (not request_type and user.role == User.Role.STUDENT):
                membership = getattr(user, "membership", None)
                if batch_id.isdigit():
                    batch = get_object_or_404(Batch.objects.select_related("department"), pk=int(batch_id))
                elif membership:
                    batch = membership.batch
                else:
                    raise ValidationError(_("Please select a batch for your CR request."))
                submit_cr_request(user, batch, message=msg_text)
                messages.success(
                    request,
                    _("Your CR request for %(batch)s has been sent to your class teacher.")
                    % {"batch": batch},
                )
            else:
                messages.error(request, _("Invalid role request type."))
        except (ValidationError, PermissionDenied) as exc:
            err_msg = exc.message if hasattr(exc, "message") else str(exc)
            messages.error(request, err_msg)

        next_url = request.POST.get("next")
        if next_url and next_url.startswith("/"):
            return redirect(next_url)
        return redirect("campus:role_requests")

    context = {
        "login_required_prompt": False,
        "is_lecturer": user.role == User.Role.LECTURER,
        "is_student": user.role == User.Role.STUDENT,
        "is_admin": user.is_superuser or user.is_staff,
    }

    if user.role == User.Role.LECTURER:
        assigned_batches = list(user.class_teacher_of.select_related("department").all())
        my_ct_requests = list(
            ClassTeacherRequest.objects.filter(lecturer=user)
            .select_related("batch", "batch__department", "reviewed_by")
        )
        pending_batch_ids = {
            r.batch_id for r in my_ct_requests if r.status == ClassTeacherRequest.Status.PENDING
        }
        available_batches = list(
            Batch.objects.select_related("department", "class_teacher")
            .exclude(class_teacher=user)
        )
        context.update({
            "assigned_batches": assigned_batches,
            "available_batches": available_batches,
            "my_ct_requests": my_ct_requests,
            "pending_batch_ids": pending_batch_ids,
        })
    elif user.role == User.Role.STUDENT:
        membership = BatchMembership.objects.filter(user=user).select_related(
            "batch", "batch__department", "batch__class_teacher"
        ).first()
        my_cr_requests = list(
            CRRequest.objects.filter(student=user)
            .select_related("batch", "batch__department", "reviewed_by")
        )
        has_pending_cr = any(r.status == CRRequest.Status.PENDING for r in my_cr_requests)
        all_batches = list(Batch.objects.select_related("department", "class_teacher"))
        context.update({
            "membership": membership,
            "all_batches": all_batches,
            "my_cr_requests": my_cr_requests,
            "has_pending_cr": has_pending_cr,
        })

    return render(request, "campus/role_requests.html", context)


@login_required
def manage(request):
    user = request.user
    is_admin = bool(user.is_superuser or user.is_staff)
    if is_admin:
        batches = Batch.objects.all().select_related("department", "class_teacher")
    elif user.class_teacher_of.exists():
        batches = user.class_teacher_of.select_related("department", "class_teacher")
    elif (
        hasattr(user, "membership")
        and user.membership.is_cr
        and user.membership.status == BatchMembership.Status.APPROVED
    ):
        batches = Batch.objects.filter(pk=user.membership.batch_id).select_related("department", "class_teacher")
    else:
        raise PermissionDenied

    items = []
    for batch in batches:
        memberships = batch.memberships.select_related("user").order_by("user__first_name")
        approved_members = list(memberships.filter(status=BatchMembership.Status.APPROVED))
        # Teachers are kept separate from student members
        student_members = [
            m for m in approved_members
            if m.user.role == User.Role.STUDENT and m.user_id != batch.class_teacher_id
        ]
        current_cr = next((m for m in student_members if m.is_cr), None)
        is_teacher = is_admin or batch.class_teacher_id == user.pk
        pending_cr_requests = []
        if is_teacher:
            pending_cr_requests = list(
                CRRequest.objects.filter(batch=batch, status=CRRequest.Status.PENDING)
                .select_related("student")
                .order_by("created_at")
            )
        items.append({
            "batch": batch,
            "class_teacher": batch.class_teacher,
            "is_teacher": is_teacher,
            "is_cr": (
                hasattr(user, "membership")
                and user.membership.batch_id == batch.pk
                and user.membership.is_cr
            ),
            "current_cr": current_cr,
            "pending": memberships.filter(status=BatchMembership.Status.PENDING).exclude(user_id=batch.class_teacher_id),
            "pending_cr_requests": pending_cr_requests,
            "members": student_members,
        })

    pending_ct_requests = []
    pending_lecturers = []
    managed_users = []
    if is_admin:
        pending_ct_requests = list(
            ClassTeacherRequest.objects.filter(status=ClassTeacherRequest.Status.PENDING)
            .select_related("lecturer", "batch", "batch__department", "batch__class_teacher")
            .order_by("created_at")
        )
        pending_lecturers = list(
            User.objects.filter(
                role=User.Role.LECTURER,
                is_active=False,
                suspended_at__isnull=True,
            ).order_by("date_joined")
        )
        managed_users = list(
            User.objects.select_related("membership", "membership__batch")
            .order_by("-is_superuser", "-is_staff", "role", "username")
        )

    return render(
        request,
        "campus/manage.html",
        {
            "items": items,
            "is_admin": is_admin,
            "pending_ct_requests": pending_ct_requests,
            "pending_lecturers": pending_lecturers,
            "managed_users": managed_users,
        },
    )


@require_POST
def cr_request_action(request, pk):
    if not request.user.is_authenticated:
        messages.warning(request, _("Please log in first to manage or submit a CR request."))
        return redirect(f"{reverse('accounts:login')}?next={reverse('campus:role_requests')}")

    req = get_object_or_404(CRRequest.objects.select_related("student", "batch"), pk=pk)
    action = request.POST.get("action")
    note = request.POST.get("review_note", "").strip()

    try:
        if action == "approve":
            approve_cr_request(req, request.user, note=note)
            messages.success(
                request,
                _("%(name)s has been approved as CR of %(batch)s.")
                % {"name": req.student.get_full_name() or req.student.username, "batch": req.batch},
            )
        elif action == "reject":
            reject_cr_request(req, request.user, note=note)
            messages.info(
                request,
                _("CR request from %(name)s was declined.")
                % {"name": req.student.get_full_name() or req.student.username},
            )
        else:
            messages.error(request, _("Invalid action."))
    except ValidationError as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))

    next_url = request.POST.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect("campus:manage")


@require_POST
def class_teacher_request_action(request, pk):
    if not request.user.is_authenticated:
        messages.warning(request, _("Please log in first to manage Class Teacher requests."))
        return redirect(f"{reverse('accounts:login')}?next={reverse('campus:role_requests')}")

    req = get_object_or_404(ClassTeacherRequest.objects.select_related("lecturer", "batch"), pk=pk)
    action = request.POST.get("action")
    note = request.POST.get("review_note", "").strip()

    try:
        if action == "approve":
            approve_class_teacher_request(req, request.user, note=note)
            messages.success(
                request,
                _("%(name)s is now the Class Teacher of %(batch)s.")
                % {"name": req.lecturer.get_full_name() or req.lecturer.username, "batch": req.batch},
            )
        elif action == "reject":
            reject_class_teacher_request(req, request.user, note=note)
            messages.info(
                request,
                _("Class Teacher request from %(name)s was declined.")
                % {"name": req.lecturer.get_full_name() or req.lecturer.username},
            )
        else:
            messages.error(request, _("Invalid action."))
    except ValidationError as exc:
        messages.error(request, exc.message if hasattr(exc, "message") else str(exc))

    next_url = request.POST.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect("campus:manage")


@login_required
@require_POST
def lecturer_approval_action(request, pk):
    if not (request.user.is_superuser or request.user.is_staff):
        raise PermissionDenied(_("Only administrators can approve lecturer accounts."))

    target = get_object_or_404(User, pk=pk, role=User.Role.LECTURER)
    action = request.POST.get("action")
    name = target.get_full_name() or target.username

    if action == "approve":
        target.is_active = True
        target.save(update_fields=["is_active"])
        notify(
            target,
            "Your lecturer account has been approved! Welcome to Gayn Kotor.",
            reverse("core:dashboard"),
        )
        messages.success(request, _("Lecturer account for %(name)s approved.") % {"name": name})
    else:
        messages.error(request, _("Invalid action."))

    next_url = request.POST.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect("campus:manage")


@login_required
@require_POST
def delete_user_account(request, pk):
    """Allow administrators to delete any non-admin user or teacher account."""
    if not (request.user.is_superuser or request.user.is_staff):
        raise PermissionDenied(_("Only administrators can delete user accounts."))

    target = get_object_or_404(User, pk=pk)
    if target.is_superuser or target.is_staff:
        raise PermissionDenied(_("Admin user accounts cannot be deleted."))

    name = target.get_full_name() or target.username
    username = target.username
    role_label = target.get_role_display()
    target.delete()
    messages.success(
        request,
        _("%(role)s account %(name)s (@%(username)s) has been deleted.")
        % {"role": role_label, "name": name, "username": username},
    )

    next_url = request.POST.get("next")
    if next_url and next_url.startswith("/"):
        return redirect(next_url)
    return redirect("campus:manage")


@login_required
@require_POST
def change_batch_cr(request, batch_id):
    """Allows the class teacher or admin to change or unassign the Class Representative for a batch."""
    batch = get_object_or_404(Batch.objects.select_related("department"), pk=batch_id)
    user = request.user
    if not (user.is_superuser or user.is_staff or batch.class_teacher_id == user.pk):
        raise PermissionDenied("Only the class teacher or an administrator can change the CR.")

    membership_id = request.POST.get("membership_id", "").strip()

    if not membership_id or membership_id == "none":
        previous_crs = list(
            BatchMembership.objects.filter(batch=batch, is_cr=True).select_related("user")
        )
        for prev in previous_crs:
            prev.is_cr = False
            prev.save(update_fields=["is_cr"])
            notify(
                prev.user,
                f"You are no longer the CR of {batch}.",
                reverse("core:home"),
            )
        messages.info(request, f"Class Representative for {batch} has been cleared.")
    else:
        target_membership = get_object_or_404(
            BatchMembership.objects.select_related("user"),
            pk=membership_id,
            batch=batch,
            status=BatchMembership.Status.APPROVED,
        )
        if target_membership.user.role != User.Role.STUDENT or target_membership.user_id == batch.class_teacher_id:
            messages.error(request, "A teacher cannot be appointed as Class Representative.")
            return redirect(request.POST.get("next") or "campus:manage")

        if not target_membership.user.is_active:
            messages.error(request, "Cannot appoint a suspended student as CR.")
            return redirect(request.POST.get("next") or "campus:manage")

        target_name = target_membership.user.get_full_name() or target_membership.user.username

        # Demote existing CR(s) for this batch
        previous_crs = list(
            BatchMembership.objects.filter(batch=batch, is_cr=True)
            .exclude(pk=target_membership.pk)
            .select_related("user")
        )
        for prev in previous_crs:
            prev.is_cr = False
            prev.save(update_fields=["is_cr"])
            notify(
                prev.user,
                f"You are no longer the CR of {batch}. {target_name} is the new CR.",
                reverse("core:home"),
            )

        target_membership.is_cr = True
        target_membership.save(update_fields=["is_cr"])

        messages.success(request, f"Class Representative of {batch} is now {target_name}.")
        notify(
            target_membership.user,
            f"You are now the CR of {batch}. You can review notes of your batch.",
            reverse("notes:review_list"),
        )

    next_url = request.POST.get("next")
    if next_url:
        return redirect(next_url)
    return redirect("campus:manage")


@login_required
@require_POST
def membership_action(request, pk):
    membership = get_object_or_404(
        BatchMembership.objects.select_related("user", "batch"),
        pk=pk,
    )
    user = request.user
    batch = membership.batch
    target_user = membership.user
    action = request.POST.get("action")
    name = target_user.get_full_name() or target_user.username

    is_teacher = bool(user.is_superuser or user.is_staff or batch.class_teacher_id == user.pk)
    is_cr = bool(
        hasattr(user, "membership")
        and user.membership.batch_id == batch.pk
        and user.membership.is_cr
        and user.membership.status == BatchMembership.Status.APPROVED
    )

    if action in ["approve", "reject", "make_cr", "remove_cr"]:
        if not is_teacher:
            raise PermissionDenied

        if action == "approve":
            membership.status = BatchMembership.Status.APPROVED
            membership.save()
            messages.success(request, f"{name} approved.")
            notify(
                target_user,
                f"Welcome to {batch}! You can now upload notes and see your batch.",
                reverse("notes:list"),
            )
        elif action == "reject":
            membership.status = BatchMembership.Status.REJECTED
            membership.is_cr = False
            membership.save()
            messages.info(request, f"{name} rejected.")
            notify(
                target_user,
                f"Your request to join {batch} was rejected. Please talk to your class teacher.",
                reverse("core:home"),
            )
        elif action == "make_cr" and membership.status == BatchMembership.Status.APPROVED:
            if target_user.role != User.Role.STUDENT or target_user.pk == batch.class_teacher_id:
                raise PermissionDenied("Teachers cannot be appointed as Class Representative.")
            previous_crs = list(
                BatchMembership.objects.filter(batch=batch, is_cr=True)
                .exclude(pk=membership.pk)
                .select_related("user")
            )
            for prev in previous_crs:
                prev.is_cr = False
                prev.save(update_fields=["is_cr"])
                notify(
                    prev.user,
                    f"You are no longer the CR of {batch}. {name} has been appointed as the new CR.",
                    reverse("core:home"),
                )

            membership.is_cr = True
            membership.save(update_fields=["is_cr"])
            messages.success(request, f"{name} is now the CR of {batch}.")
            notify(
                target_user,
                f"You are now the CR of {batch}. You can review notes of your batch.",
                reverse("notes:review_list"),
            )
        elif action == "remove_cr":
            was_cr = membership.is_cr
            membership.is_cr = False
            membership.save()
            messages.info(request, f"{name} is no longer a CR.")
            if was_cr:
                notify(
                    target_user,
                    f"You are no longer a CR of {batch}.",
                    reverse("core:home"),
                )

    elif action == "suspend":
        if target_user.pk == user.pk:
            raise PermissionDenied("You cannot suspend your own account.")
        if target_user.is_superuser or target_user.is_staff:
            raise PermissionDenied("Admin user accounts cannot be suspended.")
        if target_user.role == User.Role.LECTURER and not (user.is_superuser or user.is_staff):
            raise PermissionDenied
        if batch.class_teacher_id == target_user.pk and not (user.is_superuser or user.is_staff):
            raise PermissionDenied

        if is_teacher:
            pass
        elif is_cr:
            if membership.is_cr or target_user.pk == user.pk:
                raise PermissionDenied
        else:
            raise PermissionDenied

        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "A reason is required to suspend a student.")
            return redirect("campus:manage")

        target_user.is_active = False
        target_user.suspended_at = timezone.now()
        target_user.suspended_by = user
        target_user.suspension_reason = reason
        target_user.save(update_fields=["is_active", "suspended_at", "suspended_by", "suspension_reason"])

        notify(
            target_user,
            f"Your account has been suspended: {reason}",
            reverse("core:home"),
        )
        messages.success(request, f"{name} has been suspended.")

    elif action == "reactivate":
        if not is_teacher:
            raise PermissionDenied

        target_user.is_active = True
        target_user.suspended_at = None
        target_user.suspended_by = None
        target_user.suspension_reason = ""
        target_user.save(update_fields=["is_active", "suspended_at", "suspended_by", "suspension_reason"])

        notify(
            target_user,
            "Your account has been reactivated.",
            reverse("core:home"),
        )
        messages.success(request, f"{name} has been reactivated.")

    else:
        messages.error(request, "Invalid action.")

    return redirect("campus:manage")
