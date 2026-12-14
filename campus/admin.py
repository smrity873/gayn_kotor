from django.contrib import admin
from django.urls import reverse

from notifications.services import notify

from .models import Batch, BatchMembership, ClassTeacherRequest, CRRequest, Department
from .services import (
    approve_class_teacher_request,
    approve_cr_request,
    reject_class_teacher_request,
    reject_cr_request,
)


@admin.register(Department)
class DepartmentAdmin(admin.ModelAdmin):
    list_display = ("name", "code")
    search_fields = ("name", "code")


@admin.register(Batch)
class BatchAdmin(admin.ModelAdmin):
    list_display = ("name", "department", "class_teacher")
    list_filter = ("department",)
    search_fields = ("name",)


@admin.register(BatchMembership)
class BatchMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "batch", "status", "is_cr", "created_at")
    list_filter = ("status", "is_cr", "batch__department", "batch")
    search_fields = ("user__username", "user__id_number")
    actions = ["approve_selected", "reject_selected"]

    @admin.action(description="Approve selected requests")
    def approve_selected(self, request, queryset):
        for m in queryset.select_related("user", "batch"):
            if m.status != BatchMembership.Status.APPROVED:
                m.status = BatchMembership.Status.APPROVED
                m.save(update_fields=["status"])
                notify(
                    m.user,
                    f"Welcome to {m.batch}! You can now upload notes and see your batch.",
                    reverse("notes:list"),
                )

    @admin.action(description="Reject selected requests")
    def reject_selected(self, request, queryset):
        for m in queryset.select_related("user", "batch"):
            if m.status != BatchMembership.Status.REJECTED:
                m.status = BatchMembership.Status.REJECTED
                m.is_cr = False
                m.save(update_fields=["status", "is_cr"])
                notify(
                    m.user,
                    f"Your request to join {m.batch} was rejected. Please talk to your class teacher.",
                    reverse("core:home"),
                )


@admin.register(ClassTeacherRequest)
class ClassTeacherRequestAdmin(admin.ModelAdmin):
    list_display = ("lecturer", "batch", "status", "created_at", "reviewed_by", "reviewed_at")
    list_filter = ("status", "batch__department", "batch")
    search_fields = ("lecturer__username", "lecturer__email", "lecturer__id_number", "batch__name")
    actions = ["approve_requests", "reject_requests"]

    @admin.action(description="Approve selected Class Teacher requests")
    def approve_requests(self, request, queryset):
        for req in queryset.filter(status=ClassTeacherRequest.Status.PENDING):
            approve_class_teacher_request(req, request.user)

    @admin.action(description="Reject selected Class Teacher requests")
    def reject_requests(self, request, queryset):
        for req in queryset.filter(status=ClassTeacherRequest.Status.PENDING):
            reject_class_teacher_request(req, request.user)


@admin.register(CRRequest)
class CRRequestAdmin(admin.ModelAdmin):
    list_display = ("student", "batch", "status", "created_at", "reviewed_by", "reviewed_at")
    list_filter = ("status", "batch__department", "batch")
    search_fields = ("student__username", "student__email", "student__id_number", "batch__name")
    actions = ["approve_requests", "reject_requests"]

    @admin.action(description="Approve selected CR requests")
    def approve_requests(self, request, queryset):
        for req in queryset.filter(status=CRRequest.Status.PENDING):
            approve_cr_request(req, request.user)

    @admin.action(description="Reject selected CR requests")
    def reject_requests(self, request, queryset):
        for req in queryset.filter(status=CRRequest.Status.PENDING):
            reject_cr_request(req, request.user)