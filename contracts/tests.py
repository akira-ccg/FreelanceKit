from datetime import date
from unittest.mock import patch
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.http import Http404
from django.test import Client as HttpClient, TestCase, override_settings, tag
from django.urls import reverse

from accounts.models import FreelancerProfile
from client.models import Client
from .forms import ContractForm
from .models import Contract
from .services import delete_unissued_contract, transition_contract, update_unissued_contract


class ContractTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("contract-owner")
        self.other = get_user_model().objects.create_user("other-contract-owner")
        self.enterContext(override_settings(PRIVATE_DOCUMENT_ROOT=self.enterContext(TemporaryDirectory())))
        FreelancerProfile.objects.create(user=self.owner, name="Исполнитель")
        self.customer = Client.objects.create(owner=self.owner, name="Заказчик", email="own@example.com")
        self.archived = Client.objects.create(owner=self.owner, name="Архивный заказчик", email="archive@example.com", is_archived=True)
        self.foreign_customer = Client.objects.create(owner=self.other, name="Чужой заказчик", email="foreign@example.com")
        self.contract = self.make_contract()
        self.foreign_contract = self.make_contract(owner=self.other, client=self.foreign_customer, number="FOREIGN", title="Чужой договор")
        self.client.force_login(self.owner)

    def make_contract(self, **kwargs):
        defaults = {
            "owner": self.owner, "client": self.customer, "status": Contract.Status.UNISSUED, "number": "D-001", "title": "Разработка сайта",
            "terms": "Условия договора", "start_date": date(2026, 10, 8),
        }
        return Contract.objects.create(**(defaults | kwargs))

    def data(self, **kwargs):
        defaults = {
            "action": "issue", "request_key": str(uuid4()), "client": self.customer.pk, "number": "D-002", "title": "Новый договор",
            "terms": "Текст условий", "start_date": "2026-10-08", "end_date": "",
        }
        return defaults | kwargs

    def url(self, name, pk=None):
        return reverse(f"contracts:{name}", kwargs={"pk": pk} if pk is not None else None)

    @tag("permissions")
    def test_anonymous_has_no_access_to_any_route(self):
        self.client.logout()
        for name in ("list", "create", "detail", "edit", "delete", "activate", "complete", "cancel"):
            url = self.url(name, self.contract.pk if name not in ("list", "create") else None)
            for method in (self.client.get, self.client.post):
                with self.subTest(route=name, method=method.__name__):
                    self.assertRedirects(method(url), reverse("accounts:login") + "?next=" + url)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.UNISSUED)
        self.assertEqual(Contract.objects.count(), 2)

    @tag("permissions")
    def test_foreign_contract_is_inaccessible(self):
        for name in ("detail", "edit", "delete", "activate", "complete", "cancel"):
            methods = (self.client.post,) if name in ("activate", "complete", "cancel") else (self.client.get, self.client.post)
            for method in methods:
                with self.subTest(route=name, method=method.__name__):
                    expected = 405 if name == "detail" and method == self.client.post else 404
                    self.assertEqual(method(self.url(name, self.foreign_contract.pk), self.data()).status_code, expected)
        self.foreign_contract.refresh_from_db()
        self.assertEqual(self.foreign_contract.status, Contract.Status.UNISSUED)
        self.assertEqual(self.foreign_contract.title, "Чужой договор")
        response = self.client.get(self.url("list"))
        self.assertNotContains(response, "Чужой договор")
        self.assertNotContains(response, "Чужой заказчик")
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.url("list")), "Разработка сайта")
        self.assertEqual(self.client.get(self.url("detail", self.contract.pk)).status_code, 404)

    def test_create_ignores_injected_owner_and_status(self):
        response = self.client.post(self.url("create"), self.data(owner=self.other.pk, status="active"))
        created = Contract.objects.get(number="D-002")
        self.assertRedirects(response, self.url("detail", created.pk))
        self.assertEqual(created.owner_id, self.owner.pk)
        self.assertEqual(created.client_id, self.customer.pk)
        self.assertEqual(created.status, Contract.Status.ACTIVE)
        self.assertEqual(created.document_versions.get().files.count(), 2)
        self.assertIsNone(created.end_date)
        self.assertIsNotNone(created.created_at)
        self.assertIsNotNone(created.updated_at)

    def test_create_from_client_card_preselects_customer(self):
        card = self.client.get(reverse("client:detail", args=[self.customer.pk]))
        self.assertContains(card, f'{self.url("create")}?client={self.customer.pk}')
        response = self.client.get(self.url("create"), {"client": self.customer.pk})
        self.assertContains(response, f'<option value="{self.customer.pk}" selected>')

    def test_new_form_only_offers_own_active_clients(self):
        response = self.client.get(self.url("create"))
        self.assertEqual(list(response.context["form"].fields["client"].queryset), [self.customer])
        for customer in (self.foreign_customer, self.archived):
            with self.subTest(client=customer.pk):
                response = self.client.post(self.url("create"), self.data(client=customer.pk))
                self.assertEqual(response.status_code, 200)
                self.assertIn("client", response.context["form"].errors)
        self.assertEqual(Contract.objects.count(), 2)

    def test_complete_unissued_contract_and_reject_later_edits(self):
        old_created_at, old_updated_at = self.contract.created_at, self.contract.updated_at
        response = self.client.post(self.url("edit", self.contract.pk), self.data(owner=self.other.pk, status="completed"))
        self.assertRedirects(response, self.url("detail", self.contract.pk))
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.owner_id, self.owner.pk)
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)
        self.assertEqual(self.contract.title, "Новый договор")
        self.assertEqual(self.contract.created_at, old_created_at)
        self.assertGreater(self.contract.updated_at, old_updated_at)
        for customer in (self.foreign_customer, self.archived):
            response = self.client.post(self.url("edit", self.contract.pk), self.data(client=customer.pk))
            self.assertRedirects(response, self.url("detail", self.contract.pk))
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.client_id, self.customer.pk)

    def test_existing_archived_client_can_be_kept_but_other_archive_cannot_be_assigned(self):
        self.customer.is_archived = True
        self.customer.save()
        response = self.client.get(self.url("edit", self.contract.pk))
        self.assertEqual(list(response.context["form"].fields["client"].queryset), [self.customer])
        self.assertContains(response, "Заказчик (в архиве)")
        self.assertRedirects(self.client.post(self.url("edit", self.contract.pk), self.data()), self.url("detail", self.contract.pk))
        self.assertContains(self.client.get(self.url("list")), "Новый договор")
        self.assertContains(self.client.get(self.url("detail", self.contract.pk)), "(в архиве)")
        self.assertContains(self.client.get(reverse("client:detail", kwargs={"pk": self.customer.pk})), "D-002")
        self.assertRedirects(self.client.post(self.url("activate", self.contract.pk)), self.url("detail", self.contract.pk))

    def test_cannot_edit_or_delete_non_drafts(self):
        for status in (Contract.Status.ACTIVE, Contract.Status.COMPLETED, Contract.Status.CANCELLED):
            Contract.objects.filter(pk=self.contract.pk).update(status=status)
            for name in ("edit", "delete"):
                for method in (self.client.get, self.client.post):
                    with self.subTest(status=status, action=name, method=method.__name__):
                        response = method(self.url(name, self.contract.pk), self.data())
                        self.assertRedirects(response, self.url("detail", self.contract.pk))
            self.contract.refresh_from_db()
            self.assertEqual(self.contract.title, "Разработка сайта")
            self.assertEqual(self.contract.status, status)

    def test_duplicate_numbers_form_and_database(self):
        response = self.client.post(self.url("create"), self.data(number="  D-001  "))
        self.assertContains(response, "Договор с таким номером уже существует у вас")
        self.assertIn("number", response.context["form"].errors)
        second = self.make_contract(number="D-003")
        response = self.client.post(self.url("edit", second.pk), self.data(number="D-001"))
        self.assertIn("number", response.context["form"].errors)
        second.refresh_from_db()
        self.assertEqual(second.number, "D-003")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_contract(number="D-001")
        # Номер допустим у другого владельца, даже если уже использован у первого.
        self.make_contract(owner=self.other, client=self.foreign_customer, number="D-001")
        response = self.client.post(self.url("edit", self.contract.pk), self.data(number="D-001"))
        self.assertRedirects(response, self.url("detail", self.contract.pk))

    def test_duplicate_number_in_cancelled_contract_is_still_reserved(self):
        Contract.objects.filter(pk=self.contract.pk).update(status=Contract.Status.CANCELLED)
        response = self.client.post(self.url("create"), self.data(number=self.contract.number))
        self.assertIn("number", response.context["form"].errors)

    def test_number_collision_between_validation_and_save_has_friendly_error(self):
        original = ContractForm.is_valid

        def validate_then_collide(form):
            valid = original(form)
            if valid:
                self.make_contract(number="D-002", title="Создан параллельно")
            return valid

        with patch.object(ContractForm, "is_valid", validate_then_collide):
            response = self.client.post(self.url("create"), self.data())
        self.assertContains(response, "Договор с таким номером уже существует у вас")
        self.assertEqual(Contract.objects.filter(owner=self.owner, number="D-002").count(), 1)
        self.assertEqual(Contract.objects.get(owner=self.owner, number="D-002").title, "Создан параллельно")

    def test_delete_service_rejects_non_drafts(self):
        for status in ("active", "completed", "cancelled"):
            Contract.objects.filter(pk=self.contract.pk).update(status=status)
            with self.assertRaisesMessage(ValidationError, "Удалить можно только невыпущенный"):
                delete_unissued_contract(owner=self.owner, pk=self.contract.pk)
            self.assertTrue(Contract.objects.filter(pk=self.contract.pk, status=status).exists())

    def test_dates_validation_and_boundaries(self):
        for data in (
            self.data(start_date=""), self.data(start_date="not-a-date"),
            self.data(end_date="2026-10-07"), self.data(end_date="31.02.2026"),
        ):
            with self.subTest(data=data):
                response = self.client.post(self.url("create"), data)
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["form"].errors)
        self.assertEqual(Contract.objects.count(), 2)
        response = self.client.post(self.url("create"), self.data(start_date="08.10.2026", end_date="08.10.2026"))
        created = Contract.objects.get(number="D-002")
        self.assertRedirects(response, self.url("detail", created.pk))
        self.assertEqual(created.start_date, created.end_date)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_contract(number="BAD-DATE", end_date=date(2026, 10, 7))

    def test_missing_fields_and_invalid_edit_leave_record_unchanged(self):
        response = self.client.post(self.url("create"), {})
        self.assertContains(response, "Обязательное поле")
        response = self.client.post(self.url("edit", self.contract.pk), self.data(end_date="2026-01-01"))
        self.assertIn("end_date", response.context["form"].errors)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.number, "D-001")
        self.assertIsNone(self.contract.end_date)

    def test_all_status_pairs_in_service(self):
        allowed = {("unissued", "active"), ("unissued", "cancelled"), ("active", "completed"), ("active", "cancelled")}
        for source in Contract.Status.values:
            for target in (*Contract.Status.values, "unknown"):
                with self.subTest(source=source, target=target):
                    contract = self.make_contract(number=f"{source}-{target}", status=source)
                    if (source, target) in allowed:
                        result = transition_contract(owner=self.owner, pk=contract.pk, target=target)
                        self.assertEqual(result.status, target)
                    else:
                        with self.assertRaisesMessage(ValidationError, "Этот переход статуса запрещён"):
                            transition_contract(owner=self.owner, pk=contract.pk, target=target)
                    contract.refresh_from_db()
                    self.assertEqual(contract.status, target if (source, target) in allowed else source)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Contract.objects.filter(pk=self.contract.pk).update(status="unknown")

    @tag("idempotency")
    def test_status_actions_post_only_and_repeated_action_rejected(self):
        for name in ("activate", "complete", "cancel"):
            self.assertEqual(self.client.get(self.url(name, self.contract.pk)).status_code, 405)
        response = self.client.post(self.url("complete", self.contract.pk), follow=True)
        self.assertContains(response, "Этот переход статуса запрещён")
        response = self.client.post(self.url("activate", self.contract.pk), {"status": "cancelled", "owner": self.other.pk})
        self.assertRedirects(response, self.url("detail", self.contract.pk))
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)
        response = self.client.post(self.url("activate", self.contract.pk), follow=True)
        self.assertEqual(self.contract.document_versions.count(), 1)
        self.assertContains(response, "Выпуск окончательный")
        self.client.post(self.url("complete", self.contract.pk))
        response = self.client.post(self.url("cancel", self.contract.pk), follow=True)
        self.assertContains(response, "Этот переход статуса запрещён")
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.COMPLETED)

    def test_service_owner_check_and_model_client_validation(self):
        for action in (
            lambda: transition_contract(owner=self.other, pk=self.contract.pk, target="active"),
            lambda: delete_unissued_contract(owner=self.other, pk=self.contract.pk),
            lambda: update_unissued_contract(owner=self.other, pk=self.contract.pk, data={}),
        ):
            with self.assertRaises(Http404):
                action()
        invalid = Contract(owner=self.owner, client=self.foreign_customer, number="INVALID", title="Test", terms="Test", start_date=date(2026, 10, 8))
        with self.assertRaises(ValidationError) as error:
            invalid.full_clean()
        self.assertIn("client", error.exception.message_dict)

    def test_edit_service_rechecks_status_and_client_after_form_validation(self):
        form = ContractForm(self.data(), user=self.owner, instance=self.contract)
        self.assertTrue(form.is_valid())
        Contract.objects.filter(pk=self.contract.pk).update(status="active")
        with self.assertRaisesMessage(ValidationError, "После выпуска редактирование"):
            update_unissued_contract(owner=self.owner, pk=self.contract.pk, data=form.cleaned_data)
        Contract.objects.filter(pk=self.contract.pk).update(status="unissued")
        self.archived.is_archived = False
        self.archived.save()
        form = ContractForm(self.data(client=self.archived.pk), user=self.owner, instance=Contract.objects.get(pk=self.contract.pk))
        self.assertTrue(form.is_valid())
        self.archived.is_archived = True
        self.archived.save()
        with self.assertRaises(ValidationError):
            update_unissued_contract(owner=self.owner, pk=self.contract.pk, data=form.cleaned_data)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.client_id, self.customer.pk)
        self.assertEqual(self.contract.number, "D-001")

    def test_draft_delete_confirmation_and_protected_error(self):
        self.assertContains(self.client.get(self.url("delete", self.contract.pk)), "Подтвердить удаление")
        self.assertTrue(Contract.objects.filter(pk=self.contract.pk).exists())
        with patch.object(Contract, "delete", side_effect=ProtectedError("protected", [self.contract])):
            response = self.client.post(self.url("delete", self.contract.pk), follow=True)
        self.assertContains(response, "с договором связаны счета или выпущенные версии")
        self.assertTrue(Contract.objects.filter(pk=self.contract.pk).exists())
        self.assertRedirects(self.client.post(self.url("delete", self.contract.pk)), self.url("list"))
        self.assertFalse(Contract.objects.filter(pk=self.contract.pk).exists())
        self.assertTrue(Client.objects.filter(pk=self.customer.pk).exists())

    def test_client_protected_by_contract_in_any_status_and_owner_protection(self):
        for status in Contract.Status.values:
            with self.subTest(status=status):
                Contract.objects.filter(pk=self.contract.pk).update(status=status)
                with self.assertRaises(ProtectedError):
                    self.customer.delete()
                response = self.client.post(reverse("client:delete", kwargs={"pk": self.customer.pk}), follow=True)
                self.assertContains(response, "Удаление запрещено; используйте архивирование")
        self.assertEqual(Contract.objects.count(), 2)
        with self.assertRaises(ProtectedError):
            self.owner.delete()

    def test_search_and_combined_filters_include_archived_clients(self):
        extra = self.make_contract(number="ARCH-10", title="Анализ", client=self.archived, status="active")
        for query in ("D-001", "Разработка", "  D-001  "):
            response = self.client.get(self.url("list"), {"q": query})
            self.assertEqual(list(response.context["page_obj"]), [self.contract])
        response = self.client.get(self.url("list"), {"q": "ARCH", "client": self.archived.pk, "status": "active"})
        self.assertEqual(list(response.context["page_obj"]), [extra])
        self.assertEqual(list(self.client.get(self.url("list"), {"client": self.customer.pk, "status": "active"}).context["page_obj"]), [])
        for params in ({"client": self.foreign_customer.pk}, {"client": "bad"}, {"status": "unknown"}):
            response = self.client.get(self.url("list"), params)
            self.assertTrue(response.context["form"].errors)
            self.assertEqual(response.context["page_obj"].paginator.count, 0)
            self.assertNotContains(response, "Чужой договор")

    def test_pagination_retains_search_client_status(self):
        Contract.objects.bulk_create([
            Contract(owner=self.owner, client=self.customer, number=f"PAGE-{i}", title="Проверка",
                     terms="Условия", start_date=date(2026, 10, 8))
            for i in range(25)
        ])
        params = {"q": "PAGE", "client": self.customer.pk, "status": "active"}
        first = self.client.get(self.url("list"), params)
        second = self.client.get(self.url("list"), params | {"page": "2"})
        self.assertEqual(len(first.context["page_obj"]), 20)
        self.assertEqual(len(second.context["page_obj"]), 5)
        ids = [c.pk for c in first.context["page_obj"]] + [c.pk for c in second.context["page_obj"]]
        self.assertEqual(len(set(ids)), 25)
        self.assertContains(first, f"q=PAGE&amp;client={self.customer.pk}&amp;status=active&amp;page=2")
        self.assertEqual(self.client.get(self.url("list"), params | {"page": "bad"}).context["page_obj"].number, 1)
        self.assertEqual(self.client.get(self.url("list"), params | {"page": "999"}).context["page_obj"].number, 2)

    def test_client_card_shows_only_own_client_contracts_and_paginates(self):
        response = self.client.get(reverse("client:detail", kwargs={"pk": self.customer.pk}))
        self.assertContains(response, "D-001")
        self.assertNotContains(response, "Чужой договор")
        self.assertContains(response, self.url("detail", self.contract.pk))
        Contract.objects.bulk_create([
            Contract(owner=self.owner, client=self.customer, number=f"CARD-{i}", title="Карточка",
                     terms="Условия", start_date=date(2026, 10, 8))
            for i in range(20)
        ])
        response = self.client.get(reverse("client:detail", kwargs={"pk": self.customer.pk}), {"contracts_page": "2"})
        self.assertEqual(len(response.context["contracts_page"]), 1)

    def test_csrf_on_every_write_action(self):
        browser = HttpClient(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        for name in ("create", "edit", "delete", "activate", "complete", "cancel"):
            url = self.url(name, self.contract.pk if name != "create" else None)
            with self.subTest(action=name):
                self.assertEqual(browser.post(url, self.data()).status_code, 403)
        browser.get(self.url("detail", self.contract.pk))
        response = browser.post(self.url("activate", self.contract.pk), {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
        self.assertEqual(response.status_code, 302)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.ACTIVE)

    def test_templates_escape_terms_and_show_only_allowed_actions(self):
        self.contract.terms = "<script>alert(1)</script>"
        self.contract.save()
        for name in ("list", "create", "detail", "edit", "delete"):
            response = self.client.get(self.url(name, self.contract.pk if name not in ("list", "create") else None))
            self.assertTemplateUsed(response, "base.html")
            self.assertNotContains(response, "<script>")
        response = self.client.get(self.url("detail", self.contract.pk))
        self.assertContains(response, "&lt;script&gt;")
        self.assertContains(response, self.url("edit", self.contract.pk))
        self.assertNotContains(response, 'action="' + self.url("complete", self.contract.pk))
        Contract.objects.filter(pk=self.contract.pk).update(status="completed")
        response = self.client.get(self.url("detail", self.contract.pk))
        for action in ("edit", "delete", "activate", "complete", "cancel"):
            self.assertNotContains(response, self.url(action, self.contract.pk))
        self.assertContains(response, "не означает юридическое подписание")
