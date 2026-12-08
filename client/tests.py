from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db.models.deletion import ProtectedError
from django.test import Client as HttpClient, TestCase, tag
from django.urls import reverse

from .forms import ClientForm
from .models import Client


class ClientTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner", password="test-password")
        self.other = get_user_model().objects.create_user("other", password="test-password")
        self.own = Client.objects.create(owner=self.user, name="Мой клиент", email="own@example.com")
        self.foreign = Client.objects.create(owner=self.other, name="Чужой клиент", email="foreign@example.com")
        self.client.force_login(self.user)

    def url(self, name, pk=None):
        return reverse(f"client:{name}", kwargs={"pk": pk} if pk is not None else None)

    @tag("permissions")
    def test_all_routes_require_login(self):
        self.client.logout()
        for name in ("list", "create", "detail", "edit", "delete", "archive", "restore"):
            url = self.url(name, self.own.pk if name not in ("list", "create") else None)
            for method in (self.client.get, self.client.post):
                with self.subTest(name=name, method=method.__name__):
                    self.assertRedirects(method(url), reverse("accounts:login") + "?next=" + url)
        self.assertEqual(Client.objects.count(), 2)
        self.own.refresh_from_db()
        self.assertFalse(self.own.is_archived)

    @tag("permissions")
    def test_foreign_client_cannot_be_read_changed_deleted_or_archived(self):
        for name in ("detail", "edit", "delete", "archive", "restore"):
            methods = (self.client.post,) if name in ("archive", "restore") else (self.client.get, self.client.post)
            for method in methods:
                with self.subTest(name=name, method=method.__name__):
                    response = method(self.url(name, self.foreign.pk), {"name": "Подмена", "email": "attack@example.com"})
                    expected_status = 405 if name == "detail" and method == self.client.post else 404
                    self.assertEqual(response.status_code, expected_status)
        self.foreign.refresh_from_db()
        self.assertEqual(self.foreign.name, "Чужой клиент")
        self.assertEqual(self.foreign.owner_id, self.other.pk)
        self.assertFalse(self.foreign.is_archived)
        self.assertNotContains(self.client.get(self.url("list")), "Чужой клиент")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.url("list")), "Мой клиент")
        self.assertEqual(self.client.get(self.url("detail", self.own.pk)).status_code, 404)

    def test_create_and_edit_ignore_owner_and_archive_injection(self):
        data = {"name": "Новый клиент", "email": "new@example.com", "owner": self.other.pk, "is_archived": "on"}
        response = self.client.post(self.url("create"), data)
        created = Client.objects.get(name=data["name"])
        self.assertRedirects(response, self.url("detail", created.pk))
        self.assertEqual(created.owner_id, self.user.pk)
        self.assertFalse(created.is_archived)
        self.assertEqual(created.document_details, "")
        self.assertEqual(created.address, "")
        data.update(name="Исправленный клиент", address="Адрес", document_details="Реквизиты\nБанк")
        self.assertRedirects(self.client.post(self.url("edit", created.pk), data), self.url("detail", created.pk))
        created.refresh_from_db()
        self.assertEqual(created.owner_id, self.user.pk)
        self.assertEqual(created.name, data["name"])
        self.assertEqual(created.address, data["address"])
        self.assertEqual(created.document_details, data["document_details"])
        self.assertFalse(created.is_archived)

    def test_invalid_forms_do_not_write(self):
        for name, pk in (("create", None), ("edit", self.own.pk)):
            with self.subTest(name=name):
                response = self.client.post(self.url(name, pk), {"name": "", "email": "invalid"})
                self.assertContains(response, "Обязательное поле")
                self.assertContains(response, "Введите правильный адрес электронной почты")
        self.assertEqual(Client.objects.count(), 2)
        self.own.refresh_from_db()
        self.assertEqual(self.own.name, "Мой клиент")

    def test_edit_preserves_archive_change_after_form_validation(self):
        validate = ClientForm.is_valid

        def archive_after_validation(form):
            valid = validate(form)
            self.client.post(self.url("archive", self.own.pk))
            return valid

        with patch.object(ClientForm, "is_valid", archive_after_validation):
            response = self.client.post(self.url("edit", self.own.pk), {"name": "Новое имя", "email": self.own.email})
        self.assertRedirects(response, self.url("detail", self.own.pk))
        self.own.refresh_from_db()
        self.assertEqual(self.own.name, "Новое имя")
        self.assertTrue(self.own.is_archived)

    def test_delete_requires_confirmation_and_post(self):
        response = self.client.get(self.url("delete", self.own.pk))
        self.assertContains(response, "Подтвердить удаление")
        self.assertTrue(Client.objects.filter(pk=self.own.pk).exists())
        self.assertRedirects(self.client.post(self.url("delete", self.own.pk)), self.url("list"))
        self.assertFalse(Client.objects.filter(pk=self.own.pk).exists())
        self.assertTrue(Client.objects.filter(pk=self.foreign.pk).exists())

    def test_protected_delete_displays_archive_instruction(self):
        # Проверка обработки будущего PROTECT без фиктивных моделей документов.
        with patch.object(Client, "delete", side_effect=ProtectedError("protected", [self.own])):
            response = self.client.post(self.url("delete", self.own.pk), follow=True)
        self.assertContains(response, "Удаление запрещено; используйте архивирование")
        self.assertTrue(Client.objects.filter(pk=self.own.pk).exists())

    def test_archive_restore_and_filters(self):
        for name in ("archive", "restore"):
            self.assertEqual(self.client.get(self.url(name, self.own.pk)).status_code, 405)
        self.assertRedirects(self.client.post(self.url("archive", self.own.pk)), self.url("detail", self.own.pk))
        self.own.refresh_from_db()
        self.assertTrue(self.own.is_archived)
        self.assertNotContains(self.client.get(self.url("list")), "Мой клиент")
        response = self.client.get(self.url("list"), {"status": "archived"})
        self.assertContains(response, "Мой клиент")
        self.assertContains(self.client.get(self.url("detail", self.own.pk)), "Восстановить из архива")
        self.assertRedirects(self.client.post(self.url("restore", self.own.pk)), self.url("detail", self.own.pk))
        self.own.refresh_from_db()
        self.assertFalse(self.own.is_archived)
        self.assertContains(self.client.get(self.url("list")), "Мой клиент")
        self.assertNotContains(self.client.get(self.url("list"), {"status": "archived"}), "Мой клиент")

    def test_search_name_company_email_and_archive_scope(self):
        self.own.company = "Нужная компания"
        self.own.save()
        Client.objects.create(owner=self.user, name="В архиве", email="archive@example.com", company="Нужная компания", is_archived=True)
        for query in ("Мой", "Нужная", "OWN@EXAMPLE.COM", "  Мой  "):
            with self.subTest(query=query):
                response = self.client.get(self.url("list"), {"q": query})
                self.assertEqual(list(response.context["page_obj"]), [self.own])
        self.assertEqual(self.client.get(self.url("list"), {"q": "foreign"}).context["page_obj"].paginator.count, 0)
        response = self.client.get(self.url("list"), {"status": "archived", "q": "Нужная"})
        self.assertEqual([c.name for c in response.context["page_obj"]], ["В архиве"])

    def test_pagination_keeps_filters_and_has_stable_order(self):
        Client.objects.bulk_create([
            Client(owner=self.user, name=f"Клиент {i:02}", email="page@example.com", is_archived=True)
            for i in range(25)
        ])
        params = {"status": "archived", "q": "page@example.com"}
        first = self.client.get(self.url("list"), params)
        second = self.client.get(self.url("list"), {**params, "page": "2"})
        self.assertEqual(len(first.context["page_obj"]), 20)
        self.assertEqual(len(second.context["page_obj"]), 5)
        ids = [c.pk for c in first.context["page_obj"]] + [c.pk for c in second.context["page_obj"]]
        self.assertEqual(len(set(ids)), 25)
        self.assertContains(first, "status=archived&amp;q=page%40example.com&amp;page=2")
        self.assertEqual(self.client.get(self.url("list"), {**params, "page": "bad"}).context["page_obj"].number, 1)
        self.assertEqual(self.client.get(self.url("list"), {**params, "page": "999"}).context["page_obj"].number, 2)

    def test_csrf_on_all_mutations_and_valid_form_submission(self):
        browser = HttpClient(enforce_csrf_checks=True)
        browser.force_login(self.user)
        for name in ("create", "edit", "delete", "archive", "restore"):
            url = self.url(name, self.own.pk if name != "create" else None)
            with self.subTest(name=name):
                self.assertEqual(browser.post(url, {"name": "Атака", "email": "attack@example.com"}).status_code, 403)
        browser.get(self.url("detail", self.own.pk))
        response = browser.post(self.url("archive", self.own.pk), {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
        self.assertEqual(response.status_code, 302)
        self.own.refresh_from_db()
        self.assertTrue(self.own.is_archived)

    def test_all_pages_extend_base_and_escape_user_data(self):
        self.own.name = "<script>alert(1)</script>"
        self.own.document_details = "<script>alert(2)</script>"
        self.own.save()
        for name in ("list", "create", "detail", "edit", "delete"):
            with self.subTest(name=name):
                response = self.client.get(self.url(name, self.own.pk if name not in ("list", "create") else None))
                self.assertEqual(response.status_code, 200)
                self.assertTemplateUsed(response, "base.html")
                self.assertNotContains(response, "<script>")
