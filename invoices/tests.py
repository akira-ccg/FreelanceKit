from datetime import date
from decimal import Decimal, localcontext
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
from django.utils import timezone

from client.models import Client
from accounts.models import FreelancerProfile
from contracts.models import Contract
from contracts.services import delete_unissued_contract, update_unissued_contract
from documents.models import DocumentVersion
from .forms import InvoiceForm, InvoiceItems
from .models import Invoice, InvoiceItem
from .services import delete_unissued_invoice, issue_invoice, _write_invoice, transition_invoice


class InvoiceTests(TestCase):
    def setUp(self):
        self.document_directory = TemporaryDirectory()
        self.addCleanup(self.document_directory.cleanup)
        document_settings = override_settings(PRIVATE_DOCUMENT_ROOT=self.document_directory.name)
        document_settings.enable()
        self.addCleanup(document_settings.disable)
        self.owner = get_user_model().objects.create_user("invoice-owner")
        self.other = get_user_model().objects.create_user("invoice-other")
        FreelancerProfile.objects.create(user=self.owner, name="Исполнитель")
        self.customer = Client.objects.create(owner=self.owner, name="Заказчик", email="own@example.com")
        self.second_customer = Client.objects.create(owner=self.owner, name="Другой заказчик", email="second@example.com")
        self.foreign_customer = Client.objects.create(owner=self.other, name="Чужой заказчик", email="foreign@example.com")
        self.contract = self.make_contract()
        self.other_contract = self.make_contract(client=self.second_customer, number="C-2")
        self.foreign_contract = self.make_contract(owner=self.other, client=self.foreign_customer, number="FOREIGN-C")
        for contract in (self.contract, self.other_contract, self.foreign_contract):
            DocumentVersion.objects.create(contract=contract, owner=contract.owner, number=1, snapshot={}, template_version="2", request_key=uuid4())
        self.invoice = self.make_invoice(contract=self.contract)
        self.foreign_invoice = self.make_invoice(owner=self.other, client=self.foreign_customer, contract=self.foreign_contract, number="FOREIGN-I")
        self.client.force_login(self.owner)

    def make_contract(self, **kwargs):
        return Contract.objects.create(**({
            "owner": self.owner, "client": self.customer, "number": "C-1", "title": "Договор",
            "terms": "Условия", "start_date": date(2026, 10, 1),
        } | kwargs))

    def make_invoice(self, with_items=True, **kwargs):
        data = {
            "owner": self.owner, "client": self.customer, "contract": self.contract, "status": Invoice.Status.UNISSUED, "number": "I-1", "currency": "RUB",
            "issue_date": date(2026, 10, 1), "due_date": date(2026, 10, 8),
        } | kwargs
        if data.get("status") == "paid":
            data["paid_at"] = timezone.now()
        invoice = Invoice.objects.create(**data)
        if with_items:
            InvoiceItem.objects.create(invoice=invoice, description="Разработка", quantity=Decimal("3.000"), unit_price=Decimal("100.10"), position=0)
        return invoice

    def url(self, name, pk=None):
        return reverse(f"invoices:{name}", kwargs={"pk": pk} if pk is not None else None)

    def post_data(self, invoice=None, lines=None, **fields):
        existing = list(invoice.items.all()) if invoice else []
        if lines is None:
            lines = [
                {"id": item.pk, "description": item.description, "quantity": str(item.quantity), "unit_price": str(item.unit_price), "position": item.position}
                for item in existing
            ] or [{"description": "Разработка", "quantity": "3.000", "unit_price": "100.10", "position": "0"}]
        data = {
            "action": "issue", "request_key": str(uuid4()), "client": self.customer.pk, "contract": self.contract.pk,
            "number": invoice.number if invoice else "I-NEW", "currency": "RUB",
            "issue_date": "2026-10-01", "due_date": "2026-10-08",
            "items-TOTAL_FORMS": str(len(lines)), "items-INITIAL_FORMS": str(len(existing)),
            "items-MIN_NUM_FORMS": "1", "items-MAX_NUM_FORMS": "100",
        } | fields
        for index, line in enumerate(lines):
            for field, value in line.items():
                data[f"items-{index}-{field}"] = value
        return data

    def service_data(self, **kwargs):
        return {
            "client": self.customer, "contract": self.contract, "number": "I-SERVICE", "currency": "RUB",
            "issue_date": date(2026, 10, 1), "due_date": date(2026, 10, 8),
        } | kwargs

    def test_money_calculations_round_each_line_half_up(self):
        self.assertEqual(self.invoice.total, Decimal("300.30"))
        self.invoice.items.all().delete()
        for price in ("0.01", "0.03"):
            InvoiceItem.objects.create(invoice=self.invoice, description="Округление", quantity=Decimal("0.500"), unit_price=Decimal(price))
        self.assertEqual([item.amount for item in self.invoice.items.all()], [Decimal("0.01"), Decimal("0.02")])
        self.assertEqual(self.invoice.total, Decimal("0.03"))
        # Округление общей неокруглённой суммы дало бы 0.02, что здесь неверно.
        zero = InvoiceItem(invoice=self.invoice, description="Бесплатно", quantity=Decimal("0.001"), unit_price=Decimal("0.00"))
        zero.full_clean()
        self.assertEqual(zero.amount, Decimal("0.00"))
        with localcontext() as context:
            context.prec = 5
            huge = InvoiceItem(quantity=Decimal("999999999.999"), unit_price=Decimal("999999999999.99"))
            self.assertEqual(huge.amount, Decimal("999999999998990000000.00"))

    @tag("permissions")
    def test_anonymous_cannot_access_routes(self):
        self.client.logout()
        for name in ("list", "create", "detail", "edit", "delete", "issue", "pay", "cancel"):
            url = self.url(name, self.invoice.pk if name not in ("list", "create") else None)
            for method in (self.client.get, self.client.post):
                with self.subTest(name=name, method=method.__name__):
                    self.assertRedirects(method(url), reverse("accounts:login") + "?next=" + url)

    @tag("permissions")
    def test_foreign_invoice_routes_and_filter_are_inaccessible(self):
        for name in ("detail", "edit", "delete", "issue", "pay", "cancel"):
            methods = (self.client.post,) if name in ("issue", "pay", "cancel") else (self.client.get, self.client.post)
            for method in methods:
                with self.subTest(name=name, method=method.__name__):
                    status = 405 if name == "detail" and method == self.client.post else 404
                    self.assertEqual(method(self.url(name, self.foreign_invoice.pk), self.post_data()).status_code, status)
        self.foreign_invoice.refresh_from_db()
        self.assertEqual(self.foreign_invoice.status, "unissued")
        response = self.client.get(self.url("list"))
        self.assertNotContains(response, "FOREIGN-I")
        self.assertNotContains(response, "Чужой заказчик")
        self.client.force_login(self.other)
        response = self.client.get(self.url("list"))
        self.assertNotContains(response, "I-1")
        self.assertEqual(self.client.get(self.url("detail", self.invoice.pk)).status_code, 404)

    @tag("integration", "idempotency")
    def test_resubmitting_issue_form_preserves_the_original_items_and_files(self):
        payload = self.post_data(number="Повтор-1")
        url = self.url("create")
        response = self.client.post(url, payload)
        invoice = Invoice.objects.get(owner=self.owner, number="Повтор-1")
        self.assertRedirects(response, self.url("detail", invoice.pk))
        items = list(invoice.items.values())
        self.assertEqual(len(items), 1)
        repeated = self.client.post(url, payload)
        self.assertRedirects(repeated, self.url("detail", invoice.pk))
        self.assertEqual(invoice.document_versions.get().files.count(), 2)
        duplicate = self.client.post(url, payload | {"request_key": str(uuid4())})
        self.assertContains(duplicate, "Счёт с таким номером уже существует у вас.")
        self.assertEqual(Invoice.objects.get(owner=self.owner, number="Повтор-1").pk, invoice.pk)
        self.assertEqual(list(invoice.items.values()), items)

    def test_create_ignores_owner_status_paid_at_and_browser_totals(self):
        data = self.post_data(owner=self.other.pk, status="paid", paid_at="2026-10-08T00:00:00", total="0", **{"items-0-amount": "0", "items-0-invoice": ""})
        response = self.client.post(self.url("create"), data)
        created = Invoice.objects.get(number="I-NEW")
        self.assertRedirects(response, self.url("detail", created.pk))
        self.assertEqual(created.owner_id, self.owner.pk)
        self.assertEqual(created.status, "issued")
        self.assertIsNone(created.paid_at)
        self.assertEqual(created.total, Decimal("300.30"))

    def test_foreign_client_contract_and_mismatched_contract_rejected(self):
        for params in (
            {"client": self.foreign_customer.pk}, {"contract": self.foreign_contract.pk},
            {"contract": self.other_contract.pk},
        ):
            with self.subTest(params=params):
                response = self.client.post(self.url("create"), self.post_data(**params))
                self.assertTrue(response.context["form"].errors)
                self.assertEqual(response.status_code, 200)
        self.assertFalse(Invoice.objects.filter(number="I-NEW").exists())
        response = self.client.post(self.url("edit", self.invoice.pk), self.post_data(self.invoice, contract=self.other_contract.pk))
        self.assertIn("contract", response.context["form"].errors)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.contract_id, self.contract.pk)

    def test_required_issued_contract_all_currencies_and_archived_client(self):
        incomplete = self.make_contract(number="UNISSUED")
        for value in ("", incomplete.pk):
            rejected = self.client.post(self.url("create"), self.post_data(contract=value))
            self.assertIn("contract", rejected.context["form"].errors)
            with self.assertRaises(IntegrityError), transaction.atomic():
                self.make_invoice(number="NO-BASIS", contract=incomplete if value else None)
        for currency in Invoice.Currency.values:
            response = self.client.post(self.url("create"), self.post_data(currency=currency, number=currency))
            created = Invoice.objects.get(number=currency)
            self.assertRedirects(response, self.url("detail", created.pk))
            self.assertEqual(created.contract_id, self.contract.pk)
            self.assertEqual(created.document_versions.get().snapshot["contract_document_id"], self.contract.document_versions.get().pk)
        self.customer.is_archived = True
        self.customer.save()
        response = self.client.post(self.url("create"), self.post_data())
        self.assertIn("client", response.context["form"].errors)
        response = self.client.post(self.url("edit", self.invoice.pk), self.post_data(self.invoice))
        self.assertRedirects(response, self.url("detail", self.invoice.pk))
        self.assertContains(self.client.get(self.url("list")), "I-1")

    def test_invalid_item_precision_values_and_nonfinite_numbers(self):
        for field, value in (
            ("quantity", "0"), ("quantity", "-1"), ("quantity", "1.0001"), ("quantity", "1000000000"),
            ("quantity", "NaN"), ("unit_price", "-0.01"), ("unit_price", "0.001"),
            ("unit_price", "Infinity"), ("description", ""), ("position", "-1"),
        ):
            with self.subTest(field=field, value=value):
                data = self.post_data()
                data[f"items-0-{field}"] = value
                response = self.client.post(self.url("create"), data)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.context["formset"].is_valid())
        self.assertEqual(Invoice.objects.count(), 2)
        self.assertEqual(InvoiceItem.objects.count(), 2)

    def test_empty_missing_management_all_deleted_and_too_many_forms(self):
        cases = [self.post_data(lines=[]), self.post_data()]
        del cases[1]["items-TOTAL_FORMS"]
        deleted = self.post_data(self.invoice)
        deleted["items-0-DELETE"] = "on"
        cases.append(deleted)
        cases.append(self.post_data(**{"items-TOTAL_FORMS": "10000"}))
        for index, data in enumerate(cases):
            with self.subTest(case=index):
                response = self.client.post(self.url("edit", self.invoice.pk) if index == 2 else self.url("create"), data)
                self.assertFalse(response.context["formset"].is_valid())
                self.assertEqual(response.status_code, 200)
        self.assertEqual(Invoice.objects.count(), 2)
        self.assertEqual(self.invoice.items.count(), 1)

    def test_add_row_keeps_data_without_saving(self):
        response = self.client.post(self.url("create"), self.post_data(action="add_row"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["formset"].total_form_count(), 2)
        self.assertContains(response, "items-1-description")
        self.assertContains(response, "100.10")
        self.assertEqual(Invoice.objects.count(), 2)

    def test_negative_management_counts_and_stale_item_set_rejected(self):
        response = self.client.post(self.url("create"), self.post_data(**{"items-INITIAL_FORMS": "-1"}))
        self.assertFalse(response.context["formset"].is_valid())
        formset = InvoiceItems(self.post_data(self.invoice), instance=self.invoice, prefix="items")
        self.assertTrue(formset.is_valid())
        InvoiceItem.objects.create(invoice=self.invoice, description="Добавлена параллельно", quantity=1, unit_price=1)
        with self.assertRaisesMessage(ValidationError, "Состав позиций изменился"):
            _write_invoice(owner=self.owner, pk=self.invoice.pk, data=self.service_data(), items=formset.payload(), expected_item_ids=formset.original_item_ids)
        self.assertEqual(self.invoice.items.count(), 2)

    def test_service_rejects_foreign_client_contract_and_changed_link(self):
        items = [{"id": None, "description": "Услуга", "quantity": Decimal("1"), "unit_price": Decimal("1"), "position": 0}]
        for data in (self.service_data(client=self.foreign_customer), self.service_data(contract=self.foreign_contract)):
            with self.assertRaises(Http404):
                _write_invoice(owner=self.owner, data=data, items=items)
        with self.assertRaises(ValidationError):
            _write_invoice(owner=self.owner, data=self.service_data(contract=self.other_contract), items=items)
        self.assertEqual(Invoice.objects.count(), 2)

    def test_edit_add_delete_and_order_items_atomically(self):
        initial = self.invoice.items.get()
        second = InvoiceItem.objects.create(invoice=self.invoice, description="Удалить", quantity=1, unit_price=5, position=1)
        data = self.post_data(self.invoice, lines=[
            {"id": initial.pk, "description": "Изменить", "quantity": "0.500", "unit_price": "0.01", "position": "5"},
            {"id": second.pk, "DELETE": "on"},
            {"description": "Новая строка", "quantity": "1", "unit_price": "10.00", "position": "1"},
        ], number="UPDATED", owner=self.other.pk, status="issued")
        response = self.client.post(self.url("edit", self.invoice.pk), data)
        self.assertRedirects(response, self.url("detail", self.invoice.pk))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.number, "UPDATED")
        self.assertEqual(self.invoice.status, "issued")
        self.assertEqual(self.invoice.owner_id, self.owner.pk)
        self.assertEqual(self.invoice.total, Decimal("10.01"))
        self.assertEqual(list(self.invoice.items.values_list("description", flat=True)), ["Новая строка", "Изменить"])
        self.assertFalse(InvoiceItem.objects.filter(pk=second.pk).exists())

    def test_item_id_injection_in_initial_extra_and_deleted_rows(self):
        foreign_item = self.foreign_invoice.items.get()
        other_own = self.make_invoice(number="OWN-OTHER")
        for item in (foreign_item, other_own.items.get()):
            for deleted in (False, True):
                data = self.post_data(self.invoice)
                data["items-0-id"] = item.pk
                if deleted:
                    data["items-0-DELETE"] = "on"
                    data["items-TOTAL_FORMS"] = "2"
                    data.update({"items-1-description": "Новая", "items-1-quantity": "1", "items-1-unit_price": "1", "items-1-position": "0"})
                response = self.client.post(self.url("edit", self.invoice.pk), data)
                self.assertFalse(response.context["formset"].is_valid())
        data = self.post_data()
        data["items-0-id"] = foreign_item.pk
        self.assertFalse(self.client.post(self.url("create"), data).context["formset"].is_valid())
        foreign_item.refresh_from_db()
        self.assertEqual(foreign_item.invoice_id, self.foreign_invoice.pk)
        self.assertEqual(self.invoice.items.get().description, "Разработка")

    def test_management_omission_duplicate_ids_and_parent_id_injection(self):
        original = self.invoice.items.get()
        second = InvoiceItem.objects.create(invoice=self.invoice, description="Вторая", quantity=1, unit_price=1)
        data = self.post_data(self.invoice)
        data["items-1-id"] = original.pk
        self.assertFalse(self.client.post(self.url("edit", self.invoice.pk), data).context["formset"].is_valid())
        data = self.post_data(self.invoice)
        data["items-INITIAL_FORMS"] = "1"
        self.assertFalse(self.client.post(self.url("edit", self.invoice.pk), data).context["formset"].is_valid())
        data = self.post_data(self.invoice)
        data["items-0-invoice"] = self.foreign_invoice.pk
        self.assertFalse(self.client.post(self.url("edit", self.invoice.pk), data).context["formset"].is_valid())
        self.assertTrue(InvoiceItem.objects.filter(pk=second.pk, invoice=self.invoice).exists())

    def test_invalid_formset_preserves_invoice_and_items(self):
        previous = self.invoice.updated_at
        data = self.post_data(self.invoice, number="SHOULD-NOT-SAVE")
        data["items-0-unit_price"] = "-1"
        response = self.client.post(self.url("edit", self.invoice.pk), data)
        self.assertEqual(response.status_code, 200)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.number, "I-1")
        self.assertEqual(self.invoice.updated_at, previous)
        self.assertEqual(self.invoice.total, Decimal("300.30"))

    def test_transaction_rollback_after_first_item_written_on_create_and_edit(self):
        original_save = InvoiceItem.save
        service_items = [
            {"id": None, "description": "Первая", "quantity": Decimal("1"), "unit_price": Decimal("1"), "position": 0},
            {"id": None, "description": "Ошибка", "quantity": Decimal("1"), "unit_price": Decimal("2"), "position": 1},
        ]

        def fail_second(item, *args, **kwargs):
            if item.description == "Ошибка":
                raise IntegrityError("simulated persistence failure")
            return original_save(item, *args, **kwargs)

        for editing in (False, True):
            with self.subTest(editing=editing):
                pk = self.invoice.pk if editing else None
                ids = list(self.invoice.items.values_list("pk", flat=True)) if editing else []
                with patch.object(InvoiceItem, "save", fail_second), self.assertRaises(IntegrityError):
                    _write_invoice(owner=self.owner, pk=pk, data=self.service_data(), items=service_items, expected_item_ids=ids)
                self.assertFalse(Invoice.objects.filter(number="I-SERVICE").exists())
                self.invoice.refresh_from_db()
                self.assertEqual(self.invoice.number, "I-1")
                self.assertEqual(self.invoice.total, Decimal("300.30"))
                self.assertEqual(InvoiceItem.objects.count(), 2)

    def test_persistence_error_renders_russian_error_without_partial_save(self):
        with patch.object(InvoiceItem, "save", side_effect=IntegrityError("failure")):
            response = self.client.post(self.url("create"), self.post_data())
        self.assertContains(response, "Выпуск отменён")
        self.assertFalse(Invoice.objects.filter(number="I-NEW").exists())

    def test_numbers_dates_and_currency_constraints(self):
        response = self.client.post(self.url("create"), self.post_data(number="  I-1  "))
        self.assertIn("number", response.context["form"].errors)
        self.make_invoice(owner=self.other, client=self.foreign_customer, contract=self.foreign_contract, number="I-1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_invoice(number="I-1")
        for params in ({"due_date": "2026-09-30"}, {"currency": "GBP"}, {"issue_date": ""}, {"due_date": "31.02.2026"}):
            response = self.client.post(self.url("create"), self.post_data(**params))
            self.assertTrue(response.context["form"].errors)
        response = self.client.post(self.url("create"), self.post_data(issue_date="08.10.2026", due_date="08.10.2026"))
        self.assertEqual(response.status_code, 302)
        for changes in ({"currency": "GBP"}, {"status": "unknown"}, {"due_date": date(2026, 9, 30)}, {"status": "paid", "paid_at": None}, {"paid_at": timezone.now()}):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError), transaction.atomic():
                Invoice.objects.filter(pk=self.invoice.pk).update(**changes)
        for changes in ({"quantity": Decimal("0")}, {"unit_price": Decimal("-0.01")}):
            with self.subTest(changes=changes), self.assertRaises(IntegrityError), transaction.atomic():
                self.invoice.items.update(**changes)

    def test_all_status_pairs_and_payment_timestamp(self):
        allowed = {("unissued", "issued"), ("unissued", "cancelled"), ("issued", "paid"), ("issued", "cancelled")}
        for source in Invoice.Status.values:
            for target in (*Invoice.Status.values, "unknown"):
                with self.subTest(source=source, target=target):
                    invoice = self.make_invoice(number=f"{source}-{target}", status=source)
                    previous_paid_at = invoice.paid_at
                    if (source, target) in allowed:
                        changed = transition_invoice(owner=self.owner, pk=invoice.pk, target=target)
                        self.assertEqual(changed.status, target)
                        self.assertEqual(changed.paid_at is not None, target == "paid")
                    else:
                        with self.assertRaises(ValidationError):
                            transition_invoice(owner=self.owner, pk=invoice.pk, target=target)
                    invoice.refresh_from_db()
                    self.assertEqual(invoice.status, target if (source, target) in allowed else source)
                    if (source, target) not in allowed:
                        self.assertEqual(invoice.paid_at, previous_paid_at)

    @tag("idempotency")
    def test_status_posts_only_payment_is_manual_and_repeat_preserves_timestamp(self):
        for name in ("issue", "pay", "cancel"):
            self.assertEqual(self.client.get(self.url(name, self.invoice.pk)).status_code, 405)
        response = self.client.post(self.url("pay", self.invoice.pk), follow=True)
        self.assertContains(response, "Этот переход статуса счёта запрещён")
        self.client.post(self.url("issue", self.invoice.pk), {"status": "paid", "request_key": str(uuid4())})
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "issued")
        self.assertIsNone(self.invoice.paid_at)
        response = self.client.post(self.url("pay", self.invoice.pk), {"paid_at": "2020-01-01"}, follow=True)
        self.assertContains(response, "Полная оплата отмечена вручную")
        self.invoice.refresh_from_db()
        self.assertGreater(self.invoice.paid_at.year, 2020)
        timestamp = self.invoice.paid_at
        self.client.post(self.url("pay", self.invoice.pk))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.paid_at, timestamp)

    def test_issue_operation_validates_positions_and_rolls_back_errors(self):
        self.invoice.items.all().delete()
        with self.assertRaisesMessage(ValidationError, "хотя бы одну позицию"):
            issue_invoice(owner=self.owner, pk=self.invoice.pk)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "unissued")
        InvoiceItem.objects.create(invoice=self.invoice, description="Проверить", quantity=1, unit_price=0)
        with patch.object(InvoiceItem, "full_clean", side_effect=ValidationError("Ошибка позиции")):
            with self.assertRaises(ValidationError):
                issue_invoice(owner=self.owner, pk=self.invoice.pk)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "unissued")
        self.assertEqual(issue_invoice(owner=self.owner, pk=self.invoice.pk).status, "issued")

    def test_non_drafts_cannot_be_edited_or_deleted(self):
        for status in ("issued", "paid", "cancelled"):
            Invoice.objects.filter(pk=self.invoice.pk).update(status=status, paid_at=timezone.now() if status == "paid" else None)
            for action in ("edit", "delete"):
                for method in (self.client.get, self.client.post):
                    self.assertRedirects(method(self.url(action, self.invoice.pk)), self.url("detail", self.invoice.pk))
            with self.assertRaises(ValidationError):
                delete_unissued_invoice(owner=self.owner, pk=self.invoice.pk)
            with self.assertRaises(ValidationError):
                _write_invoice(owner=self.owner, pk=self.invoice.pk, data={}, items=[])
            self.assertEqual(self.invoice.items.count(), 1)

    def test_delete_unissued_invoice_confirmation_and_future_protected_versions(self):
        self.assertContains(self.client.get(self.url("delete", self.invoice.pk)), "Подтвердить удаление")
        with patch.object(Invoice, "delete", side_effect=ProtectedError("protected", [self.invoice])):
            response = self.client.post(self.url("delete", self.invoice.pk), follow=True)
        self.assertContains(response, "у счёта есть выпущенные версии")
        self.assertEqual(self.invoice.items.count(), 1)
        self.assertRedirects(self.client.post(self.url("delete", self.invoice.pk)), self.url("list"))
        self.assertFalse(InvoiceItem.objects.filter(invoice_id=self.invoice.pk).exists())
        self.assertTrue(Client.objects.filter(pk=self.customer.pk).exists())
        self.assertTrue(Contract.objects.filter(pk=self.contract.pk).exists())

    def test_related_objects_protected_and_contract_client_cannot_change(self):
        for obj in (self.customer, self.contract, self.owner):
            with self.assertRaises(ProtectedError):
                obj.delete()
        with self.assertRaises(ValidationError):
            delete_unissued_contract(owner=self.owner, pk=self.contract.pk)
        data = {
            "client": self.second_customer, "number": self.contract.number, "title": self.contract.title,
            "terms": self.contract.terms, "start_date": self.contract.start_date, "end_date": None,
        }
        with self.assertRaisesMessage(ValidationError, "После выпуска"):
            update_unissued_contract(owner=self.owner, pk=self.contract.pk, data=data)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.client_id, self.customer.pk)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.make_invoice(contract=None, number="NO-CONTRACT")

    def test_services_recheck_owner_item_ids_and_link_ownership(self):
        for call in (
            lambda: issue_invoice(owner=self.other, pk=self.invoice.pk),
            lambda: delete_unissued_invoice(owner=self.other, pk=self.invoice.pk),
            lambda: _write_invoice(owner=self.other, pk=self.invoice.pk, data={}, items=[]),
        ):
            with self.assertRaises(Http404):
                call()
        line = {"id": self.foreign_invoice.items.get().pk, "description": "Подмена", "quantity": Decimal("1"), "unit_price": Decimal("1"), "position": 0}
        with self.assertRaises(ValidationError):
            _write_invoice(owner=self.owner, pk=self.invoice.pk, data=self.service_data(), items=[line], expected_item_ids=[self.invoice.items.get().pk])
        candidate = Invoice(owner=self.owner, client=self.customer, contract=self.foreign_contract, number="BAD", currency="RUB", issue_date=date(2026, 10, 1), due_date=date(2026, 10, 8))
        with self.assertRaises(ValidationError) as error:
            candidate.full_clean()
        self.assertIn("contract", error.exception.message_dict)

    def test_overdue_only_issued_and_due_date_strictly_in_past(self):
        with patch("invoices.models.timezone.localdate", return_value=date(2026, 10, 8)):
            for status in Invoice.Status.values:
                self.invoice.status = status
                for due, expected in ((date(2026, 10, 7), status == "issued"), (date(2026, 10, 8), False), (date(2026, 10, 9), False)):
                    self.invoice.due_date = due
                    self.assertEqual(self.invoice.is_overdue, expected)

    def test_search_filters_overdue_and_pagination(self):
        InvoiceItem.objects.create(invoice=self.invoice, description="Разработка второго этапа", quantity=1, unit_price=0)
        for query in ("I-1", "Заказчик", "Разработка"):
            response = self.client.get(self.url("list"), {"q": query})
            self.assertEqual(list(response.context["page_obj"]), [self.invoice])
        for params in ({"client": self.foreign_customer.pk}, {"contract": self.foreign_contract.pk}, {"status": "unknown"}, {"currency": "GBP"}):
            response = self.client.get(self.url("list"), params)
            self.assertTrue(response.context["form"].errors)
            self.assertEqual(response.context["page_obj"].paginator.count, 0)
        for index in range(25):
            self.make_invoice(number=f"PAGE-{index}", contract=self.contract, status="issued", currency="EUR", due_date=date(2026, 10, 7))
        params = {"q": "PAGE", "request_key": str(uuid4()), "client": self.customer.pk, "contract": self.contract.pk, "status": "issued", "currency": "EUR", "overdue": "on"}
        with patch("invoices.views.timezone.localdate", return_value=date(2026, 10, 8)):
            first = self.client.get(self.url("list"), params)
            second = self.client.get(self.url("list"), params | {"page": "2"})
            self.assertEqual(len(first.context["page_obj"]), 20)
            self.assertEqual(len(second.context["page_obj"]), 5)
            self.assertContains(first, "status=issued&amp;currency=EUR&amp;overdue=on&amp;page=2")
            self.assertContains(first, "Просрочен")
            self.assertEqual(self.client.get(self.url("list"), params | {"page": "bad"}).context["page_obj"].number, 1)

    def test_invoice_lists_in_client_and_contract_cards(self):
        for url in (reverse("client:detail", kwargs={"pk": self.customer.pk}), reverse("contracts:detail", kwargs={"pk": self.contract.pk})):
            response = self.client.get(url)
            self.assertContains(response, self.url("detail", self.invoice.pk))
            self.assertNotContains(response, "FOREIGN-I")
        for index in range(20):
            self.make_invoice(number=f"CARD-{index}", contract=self.contract)
        response = self.client.get(reverse("client:detail", kwargs={"pk": self.customer.pk}), {"invoices_page": "2"})
        self.assertEqual(len(response.context["invoices_page"]), 1)

    def test_csrf_all_write_routes_templates_and_escaping(self):
        browser = HttpClient(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        for name in ("create", "edit", "delete", "issue", "pay", "cancel"):
            self.assertEqual(browser.post(self.url(name, self.invoice.pk if name != "create" else None), self.post_data()).status_code, 403)
        self.invoice.items.update(description="<script>alert(1)</script>")
        for name in ("list", "create", "detail", "edit", "delete"):
            response = self.client.get(self.url(name, self.invoice.pk if name not in ("list", "create") else None))
            self.assertTemplateUsed(response, "base.html")
            self.assertNotContains(response, "<script>")
        self.assertContains(self.client.get(self.url("detail", self.invoice.pk)), "&lt;script&gt;")
        browser.get(self.url("detail", self.invoice.pk))
        response = browser.post(self.url("issue", self.invoice.pk), {"csrfmiddlewaretoken": browser.cookies["csrftoken"].value, "request_key": str(uuid4())})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.invoice.document_versions.count(), 1)
