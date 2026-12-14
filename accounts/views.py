from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login as auth_login
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.core.cache import cache
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.translation import gettext as _

from credits.services import grant_signup_bonus

from .forms import ProfilePictureForm, SignUpForm
from .services import send_verification_email, verify_token

User = get_user_model()


def signup(request):
    if request.user.is_authenticated:
        return redirect("core:home")

    if request.method == "POST":
        form = SignUpForm(request.POST)
        if form.is_valid():
            user = form.save()
            sent, verify_url = send_verification_email(user, request=request)
            if user.is_active:
                if not getattr(settings, "REQUIRE_EMAIL_VERIFICATION", False):
                    grant_signup_bonus(user)
                    auth_login(request, user)
                    msg = _("Account created successfully! Welcome to Gayn Kotor! You received 30 welcome nuts.")
                    if sent:
                        msg += _(" An optional email verification link was sent to your inbox.")
                else:
                    if sent:
                        msg = _("Account created successfully! We sent a verification link to your email.")
                    else:
                        msg = _("Account created! We attempted to send a verification email.")
                if getattr(settings, "DEBUG", False) and verify_url:
                    msg += f" [Dev Link: {verify_url}]"
                messages.success(request, msg)
            else:
                msg = _("Account created. A lecturer account must be approved by the admin before you can log in.")
                if sent:
                    msg += _(" An optional email verification link has also been sent.")
                if getattr(settings, "DEBUG", False) and verify_url:
                    msg += f" [Dev Link: {verify_url}]"
                messages.info(request, msg)
            return redirect("core:home")
    else:
        form = SignUpForm()

    return render(request, "accounts/signup.html", {"form": form})


def verify_email(request, token):
    result = verify_token(token)
    if not result:
        messages.error(request, _("The verification link is invalid or has expired."))
        return redirect("core:home")

    user_pk, user_email = result
    user = get_object_or_404(User, pk=user_pk)

    if user.email.lower() != user_email.lower():
        messages.error(request, _("The verification link is invalid for this account."))
        return redirect("core:home")

    if user.email_verified_at:
        messages.info(request, _("Your email is already verified."))
        return redirect("core:home")

    user.email_verified_at = timezone.now()
    user.is_email_verified = True
    user.save(update_fields=["email_verified_at", "is_email_verified"])

    grant_signup_bonus(user)

    messages.success(request, _("Email verified successfully! You have received 30 welcome nuts."))
    return redirect("core:home")


@login_required
def resend_verification(request):
    if request.user.email_verified_at:
        messages.info(request, _("Your email is already verified."))
        return redirect("core:home")

    cache_key = f"resend_verification_{request.user.pk}"
    if cache.get(cache_key):
        messages.warning(request, _("Please wait a minute before requesting another verification email."))
        return redirect("core:home")

    sent, verify_url = send_verification_email(request.user, request=request)
    cache.set(cache_key, True, timeout=60)
    if sent:
        msg = _("Verification email sent! Please check your inbox.")
    else:
        msg = _("Could not deliver email. Please check your mail server configuration.")
    if getattr(settings, "DEBUG", False):
        msg += f" [Dev Link: {verify_url}]"
    if sent:
        messages.success(request, msg)
    else:
        messages.warning(request, msg)
    return redirect("core:home")


@login_required
def profile(request):
    from campus.models import ClassTeacherRequest, CRRequest

    user = request.user
    context = {
        "profile_user": user,
        "avatar_form": ProfilePictureForm(instance=user),
    }
    if user.role == User.Role.STUDENT:
        if hasattr(user, "membership"):
            context["membership"] = user.membership
            context["batch"] = user.membership.batch
            context["department"] = user.membership.batch.department
        context["pending_cr_request"] = CRRequest.objects.filter(
            student=user, status=CRRequest.Status.PENDING
        ).first()
    elif user.role == User.Role.LECTURER:
        context["batches"] = user.class_teacher_of.select_related("department").all()
        context["pending_ct_requests"] = list(
            ClassTeacherRequest.objects.filter(
                lecturer=user, status=ClassTeacherRequest.Status.PENDING
            ).select_related("batch", "batch__department")
        )

    return render(request, "accounts/profile.html", context)


@login_required
@require_POST
def profile_picture_upload(request):
    form = ProfilePictureForm(request.POST, request.FILES, instance=request.user)
    if form.is_valid():
        form.save()
        messages.success(request, _("Profile picture updated successfully!"))
    else:
        for err_list in form.errors.values():
            for err in err_list:
                messages.error(request, err)
    return redirect("accounts:profile")


@login_required
@require_POST
def profile_picture_delete(request):
    user = request.user
    if user.profile_picture:
        try:
            user.profile_picture.delete(save=False)
        except Exception:
            pass
        user.profile_picture = None
        user.profile_picture_url = ""
        user.save(update_fields=["profile_picture", "profile_picture_url"])
        messages.success(request, _("Profile picture removed."))
    return redirect("accounts:profile")


def user_avatar(request, pk):
    from django.http import Http404
    user = get_object_or_404(User, pk=pk)
    avatar_url = user.avatar_url
    if not avatar_url:
        raise Http404(_("User has no avatar."))
    return redirect(avatar_url)


