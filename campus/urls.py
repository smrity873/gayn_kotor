from django.urls import path

from . import views

app_name = "campus"

urlpatterns = [
    path("manage/", views.manage, name="manage"),
    path("role-requests/", views.role_requests, name="role_requests"),
    path("cr-request/<int:pk>/", views.cr_request_action, name="cr_request_action"),
    path("class-teacher-request/<int:pk>/", views.class_teacher_request_action, name="class_teacher_request_action"),
    path("lecturer/<int:pk>/approve/", views.lecturer_approval_action, name="lecturer_approval_action"),
    path("users/<int:pk>/delete/", views.delete_user_account, name="delete_user"),
    path("batch/<int:batch_id>/change-cr/", views.change_batch_cr, name="change_cr"),
    path("membership/<int:pk>/", views.membership_action, name="membership_action"),
]