from django.core.cache import cache
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.translation import gettext_lazy as _

from core.testing import make_batch, make_department, make_lecturer, make_student, sample_pdf_file
from credits.models import CreditLedger
from credits.services import add_entry
from notifications.models import Notification
from notifications.services import notify, notify_many


class NotificationServiceAndDeliveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.dept = make_department(name="Notification Dept", code="NTF")
        self.teacher = make_lecturer(username="ntf_teacher")
        self.batch = make_batch(department=self.dept, name="2026", class_teacher=self.teacher)
        self.cr = make_student(username="ntf_cr", batch=self.batch, cr=True)
        self.student = make_student(username="ntf_student", batch=self.batch)
        self.client = Client()

    def test_notify_handles_none_lazy_strings_and_long_links(self):
        self.assertIsNone(notify(None, "Should not crash"))

        long_link = "/notes/" + ("a" * 250)
        notif = notify(self.student, _("Lazy message notification"), link=long_link)
        self.assertIsNotNone(notif)
        self.assertEqual(notif.message, "Lazy message notification")
        self.assertEqual(len(notif.link), 200)

    def test_notify_many_deduplicates_and_skips_none(self):
        created = notify_many([self.student, None, self.student, self.cr], "Batch update", link="/notes/")
        self.assertEqual(len(created), 2)
        self.assertEqual(Notification.objects.filter(message="Batch update").count(), 2)

    def test_credit_add_entry_delivers_notification_immediately(self):
        Notification.objects.all().delete()
        add_entry(self.student, 15, CreditLedger.Reason.ADMIN, "Immediate delivery check", notify=True)
        self.assertTrue(
            Notification.objects.filter(
                user=self.student,
                message__icontains="+15 nuts",
            ).exists()
        )

    def test_note_upload_notifies_reviewers_immediately(self):
        Notification.objects.all().delete()
        self.client.force_login(self.student)

        res = self.client.post(
            reverse("notes:upload"),
            {
                "title": "Operating Systems Notes",
                "course_code": "CSE301",
                "department": self.dept.id,
                "semester": 5,
                "visibility": "public",
                "description": "Synchronization notes",
                "file": sample_pdf_file("os.pdf"),
            },
        )
        self.assertRedirects(res, reverse("notes:list"))
        self.assertTrue(
            Notification.objects.filter(
                user=self.cr,
                message__icontains="Operating Systems Notes",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                user=self.teacher,
                message__icontains="Operating Systems Notes",
            ).exists()
        )

    def test_summary_endpoint_nocache_and_mark_all_read_ajax(self):
        notify(self.student, "First unread alert", reverse("notes:list"))
        self.client.force_login(self.student)

        summary_res = self.client.get(reverse("notifications:summary"))
        self.assertEqual(summary_res.status_code, 200)
        self.assertIn("no-store", summary_res.headers.get("Cache-Control", ""))
        data = summary_res.json()
        self.assertEqual(data["unread"], 1)
        self.assertEqual(data["items"][0]["link"], reverse("notes:list"))

        read_res = self.client.post(
            reverse("notifications:read_all"),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(read_res.status_code, 200)
        self.assertEqual(read_res.json(), {"ok": True})
        self.assertEqual(self.student.notifications.filter(is_read=False).count(), 0)
