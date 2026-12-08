from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from .forms import FreelancerProfileForm, RegistrationForm
from .models import FreelancerProfile


class ProfileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("first", password="test-password")
        self.other = get_user_model().objects.create_user("second", password="test-password")
        self.other_profile = FreelancerProfile.objects.create(user=self.other, name="Чужой профиль")
        self.client.force_login(self.user)

    def test_anonymous_cannot_read_or_edit_profile(self):
        self.client.logout()
        for name in ("profile", "profile_edit"):
            for method in (self.client.get, self.client.post):
                with self.subTest(name=name, method=method.__name__):
                    response = method(reverse(f"accounts:{name}"))
                    self.assertRedirects(response, reverse("accounts:login") + "?next=" + reverse(f"accounts:{name}"))
        self.assertFalse(FreelancerProfile.objects.filter(user=self.user).exists())

    def test_missing_profile_is_readable_without_get_side_effects(self):
        for name in ("profile", "profile_edit"):
            response = self.client.get(reverse(f"accounts:{name}"))
            self.assertEqual(response.status_code, 200)
            self.assertTemplateUsed(response, "base.html")
            self.assertNotContains(response, "Чужой профиль")
        self.assertFalse(FreelancerProfile.objects.filter(user=self.user).exists())

    def test_save_then_update_only_own_profile_ignoring_injected_ids(self):
        data = {
            "name": "Исполнитель", "email": "me@example.com", "phone": "+7 123",
            "address": "Москва", "document_details": "ИНН 123\nБанк",
            "user": self.other.pk, "owner": self.other.pk, "id": self.other_profile.pk,
        }
        response = self.client.post(reverse("accounts:profile_edit"), data)
        self.assertRedirects(response, reverse("accounts:profile"))
        profile = FreelancerProfile.objects.get(user=self.user)
        self.assertEqual(profile.name, data["name"])
        self.assertEqual(profile.document_details, data["document_details"])
        data["name"] = "Обновлённый исполнитель"
        self.client.post(reverse("accounts:profile_edit"), data)
        profile.refresh_from_db()
        self.assertEqual(profile.name, data["name"])
        self.assertEqual(FreelancerProfile.objects.filter(user=self.user).count(), 1)
        self.other_profile.refresh_from_db()
        self.assertEqual(self.other_profile.name, "Чужой профиль")
        self.client.force_login(self.other)
        response = self.client.get(reverse("accounts:profile"))
        self.assertContains(response, "Чужой профиль")
        self.assertNotContains(response, "Обновлённый исполнитель")

    def test_invalid_email_does_not_save_and_errors_are_russian(self):
        response = self.client.post(reverse("accounts:profile_edit"), {"email": "invalid"})
        self.assertContains(response, "Введите правильный адрес электронной почты")
        self.assertFalse(FreelancerProfile.objects.filter(user=self.user).exists())

    def test_blank_details_are_allowed(self):
        self.assertRedirects(self.client.post(reverse("accounts:profile_edit"), {}), reverse("accounts:profile"))
        self.assertEqual(FreelancerProfile.objects.get(user=self.user).document_details, "")

    def test_csrf_protection(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.user)
        response = browser.post(reverse("accounts:profile_edit"), {"name": "Атака"})
        self.assertContains(response, "Не удалось проверить безопасность формы", status_code=403)
        browser.get(reverse("accounts:profile_edit"))
        response = browser.post(reverse("accounts:profile_edit"), {
            "name": "Исполнитель", "csrfmiddlewaretoken": browser.cookies["csrftoken"].value,
        })
        self.assertEqual(response.status_code, 302)


class AuthenticationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("login-user", password="test-password")

    def test_login_logout_and_dashboard_navigation(self):
        self.assertRedirects(self.client.get("/"), reverse("accounts:login") + "?next=/")
        response = self.client.post(reverse("accounts:login"), {"username": self.user.username, "password": "test-password"})
        self.assertRedirects(response, "/")
        response = self.client.get("/")
        self.assertTemplateUsed(response, "base.html")
        for text in ("Обзор", "Клиенты", "Мой профиль", "Выйти"):
            self.assertContains(response, text)
        for name in ("client:list", "accounts:profile"):
            self.assertContains(response, reverse(name))
        self.assertContains(response, reverse("contracts:list"))
        self.assertContains(response, reverse("invoices:list"))
        for url in ("/documents/",):
            self.assertNotContains(response, 'href="' + url)
        self.assertEqual(self.client.get(reverse("accounts:logout")).status_code, 405)
        self.assertRedirects(self.client.post(reverse("accounts:logout")), reverse("accounts:login"))
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_invalid_login_in_russian(self):
        response = self.client.post(reverse("accounts:login"), {"username": self.user.username, "password": "wrong"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Пожалуйста, введите правильные имя пользователя и пароль")


class RegistrationTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:register")
        self.data = {
            "username": "new-freelancer",
            "password1": "lantern-Garden-485",
            "password2": "lantern-Garden-485",
        }

    def test_guest_can_register_and_sign_back_in(self):
        self.assertContains(self.client.get(reverse("accounts:login")), f'href="{self.url}"')
        self.assertContains(self.client.get(self.url), "Регистрация")
        response = self.client.post(self.url, self.data | {"is_staff": "on", "is_superuser": "on"})
        self.assertRedirects(response, reverse("dashboard:index"))
        user = get_user_model().objects.get(username=self.data["username"])
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.assertEqual(self.client.get(reverse("accounts:profile")).status_code, 200)
        self.client.post(reverse("accounts:logout"))
        response = self.client.post(reverse("accounts:login"), {
            "username": user.username, "password": self.data["password1"],
        })
        self.assertRedirects(response, reverse("dashboard:index"))

    def test_duplicate_name_and_invalid_passwords_show_field_errors(self):
        existing = get_user_model().objects.create_user("existing-user")
        for changes, field in (
            ({"username": existing.username.upper()}, "username"),
            ({"password2": "different"}, "password2"),
            ({"password1": "123", "password2": "123"}, "password2"),
        ):
            with self.subTest(field=field, changes=changes):
                response = self.client.post(self.url, self.data | changes)
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context["form"].errors)
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_registration_requires_csrf_and_preserves_signed_in_account(self):
        browser = Client(enforce_csrf_checks=True)
        self.assertEqual(browser.post(self.url, self.data).status_code, 403)
        user = get_user_model().objects.create_user("signed-in")
        self.client.force_login(user)
        self.assertRedirects(self.client.post(self.url, self.data), reverse("dashboard:index"))
        self.assertEqual(self.client.session["_auth_user_id"], str(user.pk))
        self.assertEqual(get_user_model().objects.count(), 1)


class ConcurrentAccountWriteTests(TransactionTestCase):
    def post_together(self, route, form_class, requests):
        # Both requests must validate the old state before either writes.
        barrier = Barrier(2, timeout=10)
        validate = form_class.is_valid

        def validate_together(form):
            valid = validate(form)
            barrier.wait()
            return valid

        def submit(request):
            browser, data = request
            try:
                return browser.post(reverse(route), data)
            finally:
                connections.close_all()

        with patch.object(form_class, "is_valid", validate_together), ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(submit, requests))

    def test_registration_reserves_username_across_case_variants(self):
        password = "lantern-Garden-485"
        requests = [(Client(), {"username": name, "password1": password, "password2": password})
                    for name in ("Studio", "studio")]
        responses = self.post_together("accounts:register", RegistrationForm, requests)
        self.assertEqual(sorted(r.status_code for r in responses), [200, 302])
        rejected = next(r for r in responses if r.status_code == 200)
        self.assertContains(rejected, "Это имя пользователя уже занято.")
        self.assertEqual(get_user_model().objects.filter(username__iexact="studio").count(), 1)

    def test_two_first_profile_saves_succeed(self):
        owner = get_user_model().objects.create_user("freelancer")
        first, second = Client(), Client()
        first.force_login(owner)
        second.force_login(owner)
        responses = self.post_together("accounts:profile_edit", FreelancerProfileForm, [
            (first, {"name": "First", "phone": "111"}), (second, {"name": "Second", "phone": "222"}),
        ])
        self.assertEqual([r.status_code for r in responses], [302, 302])
        profile = FreelancerProfile.objects.get(user=owner)
        self.assertIn((profile.name, profile.phone), {("First", "111"), ("Second", "222")})


class ExistingDataMigrationTests(TransactionTestCase):
    """Переход с исходной схемы на исторических моделях, без рабочей БД."""

    def test_migrations_preserve_user_and_client_and_create_profile(self):
        old_targets = [("accounts", "0001_initial"), ("client", "0001_initial")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate(old_targets)
            old_apps = executor.loader.project_state(old_targets).apps
            user = old_apps.get_model("accounts", "User").objects.create(
                username="existing", email="existing@example.com", password="unchanged-password-hash",
            )
            client = old_apps.get_model("client", "Client").objects.create(
                owner_id=user.pk, name="Существующий клиент", email="old@example.com",
                phone="123", company="Компания", notes="Сохранить заметку",
            )
            created_at = client.created_at
            MigrationExecutor(connection).migrate(latest)
            saved_user = get_user_model().objects.get(pk=user.pk)
            from client.models import Client as ClientModel
            saved_client = ClientModel.objects.get(pk=client.pk)
            self.assertEqual(saved_user.password, "unchanged-password-hash")
            self.assertEqual(saved_user.email, "existing@example.com")
            self.assertEqual(saved_client.owner_id, user.pk)
            self.assertEqual(saved_client.name, "Существующий клиент")
            self.assertEqual(saved_client.email, "old@example.com")
            self.assertEqual(saved_client.phone, "123")
            self.assertEqual(saved_client.company, "Компания")
            self.assertEqual(saved_client.notes, "Сохранить заметку")
            self.assertEqual(saved_client.created_at, created_at)
            self.assertFalse(saved_client.is_archived)
            self.assertEqual(saved_client.address, "")
            self.assertEqual(saved_client.document_details, "")
            self.assertEqual(FreelancerProfile.objects.filter(user_id=user.pk).count(), 1)
        finally:
            MigrationExecutor(connection).migrate(latest)
