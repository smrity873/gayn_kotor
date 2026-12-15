from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin
from django.core.exceptions import PermissionDenied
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

    def has_delete_permission(self, request, obj=None):
        if obj is not None and (obj.is_superuser or obj.is_staff):
            return False
        return super().has_delete_permission(request, obj=obj)

    def delete_model(self, request, obj):
        if obj.is_superuser or obj.is_staff:
            raise PermissionDenied("Admin user accounts cannot be deleted.")
        super().delete_model(request, obj)

    def delete_queryset(self, request, queryset):
        protected = queryset.filter(is_superuser=True) | queryset.filter(is_staff=True)
        if protected.exists():
            self.message_user(
                request,
                "Admin user accounts cannot be deleted and were skipped.",
                level=messages.WARNING,
            )
        removable = queryset.filter(is_superuser=False, is_staff=False)
        if removable.exists():
            super().delete_queryset(request, removable)