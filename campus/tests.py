from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from accounts.forms import SignUpForm
from campus.models import BatchMembership, ClassTeacherRequest, CRRequest
from core.testing import make_batch, make_department, make_lecturer, make_student
from notifications.models import Notification

User = get_user_model()


class CampusCRManagementTests(TestCase):
    def setUp(self):
        self.dept = make_department(name="Computer Science & Engineering", code="CSE")
        self.teacher = make_lecturer(username="prof_smith")
        self.other_teacher = make_lecturer(username="prof_jones")
        self.batch = make_batch(department=self.dept, name="2024", class_teacher=self.teacher)

        self.student1 = make_student(username="alice", batch=self.batch)
        self.student2 = make_student(username="bob", batch=self.batch)

        self.m1 = BatchMembership.objects.get(user=self.student1, batch=self.batch)
        self.m2 = BatchMembership.objects.get(user=self.student2, batch=self.batch)
        self.client = Client(raise_request_exception=False)

    def test_teacher_appoint_initial_cr_via_change_cr(self):
        self.client.force_login(self.teacher)
        res = self.client.post(
            reverse("campus:change_cr", args=[self.batch.id]),
            {"membership_id": str(self.m1.id)},
        )
        self.assertRedirects(res, reverse("campus:manage"))
        self.m1.refresh_from_db()
        self.assertTrue(self.m1.is_cr)
        self.assertTrue(Notification.objects.filter(user=self.student1).exists())

    def test_teacher_change_cr_transfers_from_old_to_new_cr(self):
        # First appoint student1 as CR
        self.m1.is_cr = True
        self.m1.save()

        # Teacher changes CR to student2
        self.client.force_login(self.teacher)
        res = self.client.post(
            reverse("campus:change_cr", args=[self.batch.id]),
            {"membership_id": str(self.m2.id)},
        )
        self.assertRedirects(res, reverse("campus:manage"))

        self.m1.refresh_from_db()
        self.m2.refresh_from_db()

        self.assertFalse(self.m1.is_cr, "Old CR should have is_cr set to False")
        self.assertTrue(self.m2.is_cr, "New CR should have is_cr set to True")

        # Check notifications
        self.assertTrue(
            Notification.objects.filter(user=self.student1, message__icontains="no longer the CR").exists()
        )
        self.assertTrue(
            Notification.objects.filter(user=self.student2, message__icontains="now the CR").exists()
        )

    def test_teacher_clears_cr(self):
        self.m1.is_cr = True
        self.m1.save()

        self.client.force_login(self.teacher)
        res = self.client.post(
            reverse("campus:change_cr", args=[self.batch.id]),
            {"membership_id": "none"},
        )
        self.assertRedirects(res, reverse("campus:manage"))
        self.m1.refresh_from_db()
        self.assertFalse(self.m1.is_cr)

    def test_non_class_teacher_cannot_change_cr(self):
        self.client.force_login(self.other_teacher)
        res = self.client.post(
            reverse("campus:change_cr", args=[self.batch.id]),
            {"membership_id": str(self.m1.id)},
        )
        self.assertEqual(res.status_code, 403)
        self.m1.refresh_from_db()
        self.assertFalse(self.m1.is_cr)

    def test_student_cannot_change_cr(self):
        self.client.force_login(self.student1)
        res = self.client.post(
            reverse("campus:change_cr", args=[self.batch.id]),
            {"membership_id": str(self.m1.id)},
        )
        self.assertEqual(res.status_code, 403)

    def test_membership_action_make_cr_transfers_cleanly(self):
        self.m1.is_cr = True
        self.m1.save()

        self.client.force_login(self.teacher)
        res = self.client.post(
            reverse("campus:membership_action", args=[self.m2.id]),
            {"action": "make_cr"},
        )
        self.assertRedirects(res, reverse("campus:manage"))

        self.m1.refresh_from_db()
        self.m2.refresh_from_db()

        self.assertFalse(self.m1.is_cr)
        self.assertTrue(self.m2.is_cr)

    def test_teacher_cannot_be_appointed_as_cr(self):
        # Even if a teacher somehow has a membership in a batch
        teacher_m, _ = BatchMembership.objects.get_or_create(
            user=self.teacher,
            batch=self.batch,
            defaults={"status": BatchMembership.Status.APPROVED},
        )
        self.client.force_login(self.teacher)

        # Attempt via change_cr
        res = self.client.post(
            reverse("campus:change_cr", args=[self.batch.id]),
            {"membership_id": str(teacher_m.id)},
        )
        self.assertRedirects(res, reverse("campus:manage"))
        teacher_m.refresh_from_db()
        self.assertFalse(teacher_m.is_cr)

        # Attempt via membership_action make_cr
        res2 = self.client.post(
            reverse("campus:membership_action", args=[teacher_m.id]),
            {"action": "make_cr"},
        )
        self.assertEqual(res2.status_code, 403)
        teacher_m.refresh_from_db()
        self.assertFalse(teacher_m.is_cr)

    def test_teacher_cannot_suspend_self(self):
        teacher_m, _ = BatchMembership.objects.get_or_create(
            user=self.teacher,
            batch=self.batch,
            defaults={"status": BatchMembership.Status.APPROVED},
        )
        self.client.force_login(self.teacher)

        res = self.client.post(
            reverse("campus:membership_action", args=[teacher_m.id]),
            {"action": "suspend", "reason": "Self suspension attempt"},
        )
        self.assertEqual(res.status_code, 403)
        self.teacher.refresh_from_db()
        self.assertTrue(self.teacher.is_active)

    def test_manage_page_separates_teacher_and_students(self):
        self.client.force_login(self.teacher)
        res = self.client.get(reverse("campus:manage"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Designated Class Teacher")
        self.assertContains(res, self.teacher.username)
        self.assertContains(res, "Student Members")


class CampusRoleRequestWorkflowTests(TestCase):
    def setUp(self):
        self.dept = make_department(name="Electrical Engineering", code="EEE")
        self.teacher = make_lecturer(username="ct_teacher")
        self.other_lecturer = make_lecturer(username="aspiring_lecturer")
        self.batch = make_batch(department=self.dept, name="2025", class_teacher=self.teacher)
        self.unassigned_batch = make_batch(department=self.dept, name="2026", class_teacher=None)

        self.admin = User.objects.create_superuser(
            username="campus_admin",
            email="campus_admin@example.com",
            password="AdminPass123!",
            id_number="ADM-100",
        )
        self.student1 = make_student(username="stu_one", batch=self.batch)
        self.student2 = make_student(username="stu_two", batch=self.batch, cr=True)
        self.client = Client(raise_request_exception=False)

    def test_unauthenticated_role_request_prompts_login(self):
        # GET shows clear login prompt
        res = self.client.get(reverse("campus:role_requests"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Please log in first to submit a role or CR request")
        self.assertContains(res, reverse("accounts:login"))

        # POST redirects to login with next param and warning message
        res_post = self.client.post(
            reverse("campus:role_requests"),
            {"request_type": "cr", "batch_id": str(self.batch.id)},
            follow=True,
        )
        self.assertRedirects(
            res_post,
            f"{reverse('accounts:login')}?next={reverse('campus:role_requests')}",
        )
        self.assertContains(res_post, "Please log in first")

    def test_lecturer_can_submit_class_teacher_request_and_admin_approves(self):
        self.client.force_login(self.other_lecturer)
        Notification.objects.all().delete()

        res = self.client.post(
            reverse("campus:role_requests"),
            {
                "request_type": "class_teacher",
                "batch_id": str(self.unassigned_batch.id),
                "message": "Teaching EEE-2026 cohort this term",
            },
        )
        self.assertRedirects(res, reverse("campus:role_requests"))

        req = ClassTeacherRequest.objects.get(
            lecturer=self.other_lecturer,
            batch=self.unassigned_batch,
        )
        self.assertEqual(req.status, ClassTeacherRequest.Status.PENDING)
        # Admin notified
        self.assertTrue(
            Notification.objects.filter(
                user=self.admin,
                message__icontains="Class Teacher request",
            ).exists()
        )

        # Admin approves request
        self.client.force_login(self.admin)
        approve_res = self.client.post(
            reverse("campus:class_teacher_request_action", args=[req.id]),
            {"action": "approve"},
        )
        self.assertRedirects(approve_res, reverse("campus:manage"))

        req.refresh_from_db()
        self.unassigned_batch.refresh_from_db()
        self.assertEqual(req.status, ClassTeacherRequest.Status.APPROVED)
        self.assertEqual(self.unassigned_batch.class_teacher_id, self.other_lecturer.id)
        self.assertTrue(
            Notification.objects.filter(
                user=self.other_lecturer,
                message__icontains="approved",
            ).exists()
        )

    def test_admin_can_reject_class_teacher_request(self):
        self.client.force_login(self.other_lecturer)
        self.client.post(
            reverse("campus:role_requests"),
            {"request_type": "class_teacher", "batch_id": str(self.unassigned_batch.id)},
        )
        req = ClassTeacherRequest.objects.get(lecturer=self.other_lecturer, batch=self.unassigned_batch)

        self.client.force_login(self.admin)
        self.client.post(
            reverse("campus:class_teacher_request_action", args=[req.id]),
            {"action": "reject", "review_note": "Already assigned internally"},
        )
        req.refresh_from_db()
        self.unassigned_batch.refresh_from_db()
        self.assertEqual(req.status, ClassTeacherRequest.Status.REJECTED)
        self.assertIsNone(self.unassigned_batch.class_teacher)
        self.assertTrue(
            Notification.objects.filter(
                user=self.other_lecturer,
                message__icontains="declined",
            ).exists()
        )

    def test_student_can_submit_cr_request_and_teacher_approves(self):
        self.client.force_login(self.student1)
        Notification.objects.all().delete()

        res = self.client.post(
            reverse("campus:role_requests"),
            {
                "request_type": "cr",
                "batch_id": str(self.batch.id),
                "message": "I will review notes daily.",
            },
        )
        self.assertRedirects(res, reverse("campus:role_requests"))

        cr_req = CRRequest.objects.get(student=self.student1, batch=self.batch)
        self.assertEqual(cr_req.status, CRRequest.Status.PENDING)
        self.assertTrue(
            Notification.objects.filter(
                user=self.teacher,
                message__icontains="CR request",
            ).exists()
        )

        # Class teacher approves CR request -> transfers CR cleanly & notifies both
        self.client.force_login(self.teacher)
        res_app = self.client.post(
            reverse("campus:cr_request_action", args=[cr_req.id]),
            {"action": "approve"},
        )
        self.assertRedirects(res_app, reverse("campus:manage"))

        cr_req.refresh_from_db()
        m1 = BatchMembership.objects.get(user=self.student1, batch=self.batch)
        m2 = BatchMembership.objects.get(user=self.student2, batch=self.batch)
        self.assertEqual(cr_req.status, CRRequest.Status.APPROVED)
        self.assertTrue(m1.is_cr)
        self.assertFalse(m2.is_cr)
        self.assertTrue(
            Notification.objects.filter(
                user=self.student1,
                message__icontains="CR request",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                user=self.student2,
                message__icontains="no longer the CR",
            ).exists()
        )

    def test_student_cannot_submit_class_teacher_request_and_lecturer_cannot_submit_cr(self):
        self.client.force_login(self.student1)
        self.client.post(
            reverse("campus:role_requests"),
            {"request_type": "class_teacher", "batch_id": str(self.batch.id)},
        )
        self.assertFalse(ClassTeacherRequest.objects.exists())

        self.client.force_login(self.other_lecturer)
        self.client.post(
            reverse("campus:role_requests"),
            {"request_type": "cr", "batch_id": str(self.batch.id)},
        )
        self.assertFalse(CRRequest.objects.exists())

    def test_signup_supports_optional_cr_and_class_teacher_requests(self):
        Notification.objects.all().delete()
        student_form = SignUpForm(data={
            "first_name": "Nadia",
            "last_name": "Islam",
            "username": "nadia_cr",
            "email": "nadia@example.com",
            "role": User.Role.STUDENT,
            "id_number": "202400000000001",
            "batch": self.batch.pk,
            "request_cr": True,
            "password1": "SecurePass123!",
            "password2": "SecurePass123!",
        })
        self.assertTrue(student_form.is_valid(), student_form.errors)
        stu = student_form.save()
        self.assertTrue(CRRequest.objects.filter(student=stu, batch=self.batch, status=CRRequest.Status.PENDING).exists())
        self.assertTrue(Notification.objects.filter(user=self.teacher, message__icontains="CR request").exists())

        lecturer_form = SignUpForm(data={
            "first_name": "Tariq",
            "last_name": "Mahmud",
            "username": "prof_tariq",
            "email": "tariq@example.com",
            "role": User.Role.LECTURER,
            "id_number": "LEC-9001",
            "class_teacher_batch": self.unassigned_batch.pk,
            "password1": "SecurePass123!",
            "password2": "SecurePass123!",
        })
        self.assertTrue(lecturer_form.is_valid(), lecturer_form.errors)
        lec = lecturer_form.save()
        self.assertFalse(lec.is_active)
        self.assertTrue(
            ClassTeacherRequest.objects.filter(
                lecturer=lec, batch=self.unassigned_batch, status=ClassTeacherRequest.Status.PENDING
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(user=self.admin, message__icontains="Class Teacher request").exists()
        )

    def test_admin_can_delete_student_and_teacher_but_not_admin_accounts(self):
        staff_admin = User.objects.create_user(
            username="staff_protected",
            email="staff_protected@example.com",
            password="AdminPass123!",
            id_number="STF-200",
            is_staff=True,
        )

        # Non-admins (teacher and student) cannot delete users
        self.client.force_login(self.teacher)
        self.assertEqual(
            self.client.post(reverse("campus:delete_user", args=[self.student1.pk])).status_code,
            403,
        )
        self.client.force_login(self.student2)
        self.assertEqual(
            self.client.post(reverse("campus:delete_user", args=[self.student1.pk])).status_code,
            403,
        )

        # Admin sees User & Teacher Accounts directory with protected admins
        self.client.force_login(self.admin)
        resp_manage = self.client.get(reverse("campus:manage"))
        self.assertEqual(resp_manage.status_code, 200)
        self.assertContains(resp_manage, "Admin (Protected)")

        # Admin cannot delete self or another staff admin
        self.assertEqual(
            self.client.post(reverse("campus:delete_user", args=[self.admin.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("campus:delete_user", args=[staff_admin.pk])).status_code,
            403,
        )
        self.assertTrue(User.objects.filter(pk=self.admin.pk).exists())
        self.assertTrue(User.objects.filter(pk=staff_admin.pk).exists())

        # Admin CAN delete student and teacher accounts
        stu_pk = self.student1.pk
        lec_pk = self.other_lecturer.pk
        res_del_stu = self.client.post(reverse("campus:delete_user", args=[stu_pk]))
        self.assertRedirects(res_del_stu, reverse("campus:manage"))
        self.assertFalse(User.objects.filter(pk=stu_pk).exists())

        res_del_lec = self.client.post(reverse("campus:delete_user", args=[lec_pk]))
        self.assertRedirects(res_del_lec, reverse("campus:manage"))
        self.assertFalse(User.objects.filter(pk=lec_pk).exists())

    def test_staff_admin_has_unrestricted_permissions_across_modules(self):
        from decimal import Decimal
        from courses.models import Course
        from courses.services import can_sell
        from payments.models import PaymentOrder
        from swaps.models import SkillPost

        staff_admin = User.objects.create_user(
            username="full_staff_admin",
            email="full_staff@example.com",
            password="AdminPass123!",
            id_number="STF-300",
            is_staff=True,
        )
        course = Course.objects.create(
            instructor=self.teacher,
            title="Intro to Signals",
            category=Course.Category.ACADEMIC,
            description="Course desc",
            price=Decimal("500.00"),
            status=Course.Status.DRAFT,
        )
        skill_post = SkillPost.objects.create(
            user=self.student1,
            kind=SkillPost.Kind.OFFER,
            skill_name="Django Mentoring",
        )
        order = PaymentOrder.objects.create(
            user=self.student1,
            purpose=PaymentOrder.Purpose.CREDIT_TOPUP,
            amount_bdt=Decimal("100.00"),
        )

        self.assertTrue(can_sell(staff_admin))
        self.client.force_login(staff_admin)
        self.assertEqual(self.client.get(reverse("campus:manage")).status_code, 200)
        self.assertEqual(self.client.get(reverse("courses:course_edit", args=[course.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("swaps:post_edit", args=[skill_post.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("payments:order_detail", args=[order.pk])).status_code, 200)

        # Staff admin can also change CR of a batch
        res_cr = self.client.post(
            reverse("campus:change_cr", args=[self.batch.pk]),
            {"membership_id": str(self.student1.membership.pk)},
        )
        self.assertRedirects(res_cr, reverse("campus:manage"))
        self.student1.membership.refresh_from_db()
        self.assertTrue(self.student1.membership.is_cr)
