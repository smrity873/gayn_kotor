from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.urls import reverse

from notifications.services import notify

from .models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = ("username", "email", "role", "id_number", "is_email_verified", "is_active")
    list_filter = ("role", "is_email_verified", "is_active")
    search_fields = ("username", "email", "id_number")

    fieldsets = UserAdmin.fieldsets + (
        ("Gayn Kotor", {"fields": ("role", "id_number", "is_email_verified")}),
    )
    add_fieldsets = UserAdmin.add_fieldsets + (
        ("Gayn Kotor", {"fields": ("email", "role", "id_number")}),
    )

    def save_model(self, request, obj, form, change):
        was_inactive_lecturer = False
        if change and obj.pk:
            prev = User.objects.filter(pk=obj.pk).values("is_active", "role", "suspended_at").first()
            if (
                prev
                and not prev["is_active"]
                and prev["role"] == User.Role.LECTURER
                and prev["suspended_at"] is None
            ):
                was_inactive_lecturer = True

        super().save_model(request, obj, form, change)

        if was_inactive_lecturer and obj.is_active and obj.role == User.Role.LECTURER:
            notify(
                obj,
                "Your lecturer account has been approved! Welcome to Gayn Kotor.",
                reverse("core:dashboard"),
            )