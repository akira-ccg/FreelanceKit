from django.contrib.auth.models import Permission
from django.test import TestCase, tag
from django.urls import reverse

from .models import User


@tag("integration", "permissions")
class UserAdminPermissionsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("freelancer", first_name="Алина")
        cls.staff = User.objects.create_user("reviewer", is_staff=True)

    def test_guest_and_regular_user_are_redirected_from_user_administration(self):
        url = reverse("admin:accounts_user_change", args=[self.owner.pk])
        login = reverse("admin:login") + "?next=" + url
        self.assertRedirects(self.client.get(url), login)
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.post(url, {"first_name": "Другое имя"}), login)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.first_name, "Алина")

    def test_staff_requires_model_permission_and_read_access_cannot_edit(self):
        self.client.force_login(self.staff)
        url = reverse("admin:accounts_user_change", args=[self.owner.pk])
        self.assertEqual(self.client.get(url).status_code, 403)
        self.staff.user_permissions.add(Permission.objects.get(content_type__app_label="accounts", codename="view_user"))
        self.assertContains(self.client.get(url), self.owner.username)
        self.assertEqual(self.client.post(url, {"first_name": "Другое имя"}).status_code, 403)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.first_name, "Алина")
