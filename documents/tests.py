from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from docx import Document
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.test import Client as HttpClient, TestCase, TransactionTestCase, override_settings, tag
from django.urls import reverse
from pypdf import PdfReader

from accounts.models import FreelancerProfile
from client.models import Client
from contracts.models import Contract
from contracts.services import delete_unissued_contract
from invoices.models import Invoice, InvoiceItem
from invoices.services import issue_invoice
from .models import DocumentFile, DocumentVersion
from .services import release_version
from .storage import checked_file, private_path
from .presentation import document_context
from .snapshots import TEMPLATE_VERSIONS, prepare_snapshot


def docx_text(path):
    document = Document(path)
    return "\n".join([p.text for p in document.paragraphs] + [cell.text for table in document.tables for row in table.rows for cell in row.cells])


class DocumentFixtures:
    def setUp(self):
        super().setUp()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        settings = override_settings(PRIVATE_DOCUMENT_ROOT=self.directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.owner = get_user_model().objects.create_user("document-owner")
        self.other = get_user_model().objects.create_user("document-other")
        self.profile = FreelancerProfile.objects.create(user=self.owner, name="Иван Петров", email="ivan@example.com", phone="+7 900 1234567", address="Москва, улица Лесная, 1", document_details="ИНН 123456789012\nСчёт 40817810000000000000")
        self.customer = Client.objects.create(owner=self.owner, name="Мария Соколова", company="Компания Заказчик", email="client@example.com", address="Казань, улица Мира, 3", document_details="ИНН 1234567890\nБИК 044525000")
        self.contract = Contract.objects.create(status="unissued", owner=self.owner, client=self.customer, number="Д-2026/1", title="Услуги разработки", terms="Срок выполнения — 10 дней.\nОплата после приёмки.", start_date=date(2026, 10, 1))
        self.basis = Contract.objects.create(owner=self.owner, client=self.customer, number="Д-Основание", title="Основание", terms="Условия", start_date=self.contract.start_date)
        self.basis_version = release_version(owner=self.owner, kind="contract", pk=self.basis.pk, request_key=uuid4())
        self.versions = DocumentVersion.objects.exclude(pk=self.basis_version.pk)
        self.new_files = DocumentFile.objects.exclude(version=self.basis_version)
        self.initial_dirs = set((Path(self.directory.name) / str(self.owner.pk)).iterdir())
        self.invoice = Invoice.objects.create(status="unissued", owner=self.owner, client=self.customer, contract=self.basis, number="С-2026/1", currency="RUB", issue_date=date(2026, 10, 1), due_date=date(2026, 10, 10))
        for index, price in enumerate(("0.01", "0.03")):
            InvoiceItem.objects.create(invoice=self.invoice, description=f"Работа {index + 1}", quantity=Decimal("0.500"), unit_price=Decimal(price), position=index)
        self.client.force_login(self.owner)

    def release(self, kind="contract", key=None):
        return release_version(owner=self.owner, kind=kind, pk=getattr(self, kind).pk, request_key=key or uuid4())

    def files(self, version):
        return {file.format: checked_file(file) for file in version.files.all()}


class DocumentTests(DocumentFixtures, TestCase):
    def test_contract_presentation_preserves_terms_dates_and_optional_fields(self):
        self.contract.terms = "1. Предмет договора\r\n1.1. Текст < > & {{ буквально }}.\n\n2 Оплата\n2.1. Оплата после проверки."
        self.contract.end_date = date(2026, 10, 12)
        snapshot = prepare_snapshot(self.contract, "contract")
        before = json.dumps(snapshot, sort_keys=True)
        snapshot["version_number"] = 1
        data = document_context(snapshot)
        self.assertEqual(data["period"], "с 1 октября 2026 г. по 12 октября 2026 г.")
        self.assertEqual([section["heading"] for section in data["sections"]], ["1. Предмет договора", "2 Оплата"])
        self.assertEqual(data["sections"][0]["paragraphs"], ["1.1. Текст < > & {{ буквально }}."])
        self.assertEqual(data["requisites_heading"], "3 Реквизиты и подписи сторон")
        self.assertEqual(data["terms"], snapshot["terms"])
        self.assertEqual(data["start_date"], "2026-10-01")
        self.assertEqual(data["end_date"], "2026-10-12")
        data["performer"]["name"] = "Изменение только представления"
        self.assertEqual(snapshot["performer"]["name"], self.profile.name)
        self.assertEqual(json.dumps({key: value for key, value in snapshot.items() if key != "version_number"}, sort_keys=True), before)
        snapshot.update(terms="Тестовые условия\nБез автоматической замены текста.", end_date="")
        snapshot["client"]["company"] = ""
        for side in ("performer", "client"):
            for field in ("address", "document_details", "phone"):
                snapshot[side][field] = ""
        data = document_context(snapshot)
        self.assertEqual(data["sections"][0]["heading"], "1 Условия договора")
        self.assertEqual(data["sections"][0]["paragraphs"], snapshot["terms"].splitlines())
        self.assertIn("дата окончания не указана", data["period"])
        self.assertEqual(data["requisite_rows"][0]["client"], self.customer.name)
        self.assertNotIn("Адрес", [row["label"] for row in data["requisite_rows"]])

    def test_new_template_keeps_legacy_versions_and_repeated_requests_unchanged(self):
        key = uuid4()
        with patch.dict(TEMPLATE_VERSIONS, {"contract": "1"}):
            old_version = self.release(key=key)
        self.assertEqual(old_version.template_version, "1")
        old_snapshot = json.dumps(old_version.snapshot, sort_keys=True)
        old_files = {file.pk: (file.sha256, checked_file(file).read_bytes()) for file in old_version.files.all()}
        with self.assertRaises(IntegrityError), transaction.atomic():
            Contract.objects.filter(pk=self.contract.pk).update(title="Новая редакция условий")
        current = self.release()
        self.assertEqual(current.pk, old_version.pk)
        self.assertEqual(current.template_version, "1")
        self.assertEqual(current.snapshot["title"], self.contract.title)
        with patch("documents.services.export_pdf", side_effect=AssertionError("Повтор не должен генерировать файлы")), patch("documents.services.export_docx", side_effect=AssertionError("Повтор не должен генерировать файлы")):
            repeated = self.release(key=key)
        self.assertEqual(repeated.pk, old_version.pk)
        old_version.refresh_from_db()
        self.assertEqual(old_version.template_version, "1")
        self.assertEqual(json.dumps(old_version.snapshot, sort_keys=True), old_snapshot)
        for file in old_version.files.all():
            self.assertEqual(file.sha256, old_files[file.pk][0])
            response = self.client.get(reverse("documents:download", args=[file.pk]))
            self.assertEqual(b"".join(response.streaming_content), old_files[file.pk][1])

    def test_cards_explain_missing_performer_before_release_without_creating_profile(self):
        for name in ("", " \n ", None):
            with self.subTest(name=name):
                if name is None:
                    self.profile.delete()
                else:
                    self.profile.name = name
                    self.profile.save()
                for namespace, source, button in (
                    ("contracts", self.contract, "Выпустить договор и получить PDF/DOCX"),
                    ("invoices", self.invoice, "Выставить счёт и получить PDF/DOCX"),
                ):
                    response = self.client.get(reverse(f"{namespace}:edit", args=[source.pk]))
                    self.assertContains(response, "Для выпуска файлов укажите имя или наименование исполнителя.")
                    self.assertContains(response, f'<a href="{reverse("accounts:profile_edit")}">Заполнить профиль исполнителя</a>', html=True)
                    self.assertContains(response, f'<button type="submit" name="action" value="issue" disabled>{button}</button>', html=True)
                self.assertEqual(FreelancerProfile.objects.filter(user=self.owner).count(), 0 if name is None else 1)
                self.assertFalse(self.versions.exists())

    def test_fill_profile_then_release_completed_contract_and_download_both_formats(self):
        self.profile.name = ""
        self.profile.save()
        self.contract.status = Contract.Status.COMPLETED
        self.contract.save()
        url = reverse("documents:contract_release", args=[self.contract.pk])
        response = self.client.post(url, {"request_key": str(uuid4())}, follow=True)
        self.assertContains(response, "Перед выпуском заполните имя или наименование")
        self.assertFalse(self.versions.exists())
        self.client.post(reverse("accounts:profile_edit"), {"name": "Исполнитель для договора", "email": "performer@example.com"})
        card = self.client.get(reverse("contracts:detail", args=[self.contract.pk]))
        self.assertContains(card, '<button type="submit">Выпустить PDF/DOCX</button>', html=True)
        self.assertNotContains(card, "Заполнить профиль исполнителя")
        key = str(card.context["release_form"]["request_key"].value())
        response = self.client.post(url, {"request_key": key}, follow=True)
        self.assertContains(response, "PDF и DOCX готовы")
        version = DocumentVersion.objects.get(contract=self.contract)
        self.assertEqual(version.snapshot["performer"]["name"], "Исполнитель для договора")
        self.assertEqual(version.files.count(), 2)
        for file in version.files.all():
            download_url = reverse("documents:download", args=[file.pk])
            self.assertContains(response, f'href="{download_url}"')
            download = self.client.get(download_url)
            self.assertEqual(download.status_code, 200)
            self.assertIn("attachment;", download["Content-Disposition"])
            content = b"".join(download.streaming_content)
            if file.format == "pdf":
                self.assertTrue(content.startswith(b"%PDF-"))
                self.assertIn("Исполнитель для договора", PdfReader(BytesIO(content)).pages[0].extract_text())
            else:
                self.assertTrue(content.startswith(b"PK"))
                self.assertIn("Исполнитель для договора", "\n".join(p.text for p in Document(BytesIO(content)).paragraphs))
        self.client.post(url, {"request_key": key})
        self.assertEqual(DocumentVersion.objects.filter(contract=self.contract).count(), 1)
        self.contract.refresh_from_db()
        self.assertEqual(self.contract.status, Contract.Status.COMPLETED)

    def test_profile_warning_keeps_downloads_of_existing_versions_available(self):
        version = self.release()
        self.profile.name = ""
        self.profile.save()
        card = self.client.get(reverse("contracts:detail", args=[self.contract.pk]))
        self.assertNotContains(card, "Заполнить профиль исполнителя")
        for file in version.files.all():
            url = reverse("documents:download", args=[file.pk])
            self.assertContains(card, f'href="{url}"')
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), checked_file(file).read_bytes())

    def test_real_formats_use_exact_shared_snapshot_and_cyrillic(self):
        for kind in ("contract", "invoice"):
            version = self.release(kind)
            files = self.files(version)
            self.assertTrue(files["pdf"].read_bytes().startswith(b"%PDF-"))
            self.assertTrue(files["docx"].read_bytes().startswith(b"PK"))
            pdf = "\n".join(page.extract_text() for page in PdfReader(files["pdf"]).pages)
            docx = docx_text(files["docx"])
            snapshot = version.snapshot
            self.assertEqual(version.template_version, "2" if kind == "contract" else "1")
            values = [snapshot["number"], snapshot["performer"]["name"], snapshot["client"]["name"], snapshot["client"]["company"], "ИНН 123456789012", "БИК 044525000"]
            if kind == "invoice":
                self.assertEqual(snapshot["total"], "0.03")
                self.assertEqual(snapshot["items"][0]["quantity"], "0.500")
                values += ["0.03", "RUB", "2026-10-10", snapshot["contract_number"], "Работа 1", "Работа 2", "0.500"]
            else:
                self.assertEqual(snapshot["start_date"], "2026-10-01")
                values += [snapshot["title"], "1 октября 2026 г.", "Оплата после приёмки."]
            for value in values:
                # Times New Roman kerning can make pypdf insert spaces within
                # words. Compare all non-whitespace characters in their order;
                # the actual layout is separately verified by rendering.
                if kind == "contract":
                    self.assertIn("".join(value.split()), "".join(pdf.split()))
                else:
                    self.assertIn(value, pdf)
                self.assertIn(value, docx)
            self.assertEqual(json.loads(json.dumps(snapshot, ensure_ascii=False)), snapshot)
            with ZipFile(files["docx"]) as archive:
                self.assertNotIn(b"{{", archive.read("word/document.xml"))
                if kind == "contract":
                    for name in archive.namelist():
                        if name.startswith("word/") and name.endswith(".xml"):
                            self.assertNotIn("МАКЕТ ДЛЯ СОГЛАСОВАНИЯ".encode(), archive.read(name))
                    self.assertNotIn("МАКЕТ ДЛЯ СОГЛАСОВАНИЯ", pdf)
                    self.assertNotIn("ДАННЫЕ УСЛОВНЫЕ", pdf)
                    self.assertNotIn("ФК-017/2026", pdf)
                    self.assertIn("Реквизиты и подписи сторон", pdf)
        self.contract.refresh_from_db()
        self.invoice.refresh_from_db()
        self.assertEqual(self.contract.status, "active")
        self.assertEqual(self.invoice.status, "issued")

    def test_snapshot_and_files_remain_unchanged_when_parties_or_source_change(self):
        version = self.release()
        snapshot = json.dumps(version.snapshot, sort_keys=True)
        before = {name: path.read_bytes() for name, path in self.files(version).items()}
        self.profile.name = "Новое имя"
        self.profile.document_details = "Другие реквизиты"
        self.profile.save()
        self.customer.company = "Другая компания"
        self.customer.save()
        self.contract.terms = "Новые условия"
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.contract.save()
        version.refresh_from_db()
        self.assertEqual(json.dumps(version.snapshot, sort_keys=True), snapshot)
        self.assertEqual({name: path.read_bytes() for name, path in self.files(version).items()}, before)
        next_version = self.release()
        self.assertEqual(next_version.pk, version.pk)
        self.assertEqual(next_version.snapshot, version.snapshot)

    @tag("idempotency")
    def test_repeated_request_returns_same_files_even_after_invoice_payment(self):
        key = uuid4()
        version = self.release("invoice", key)
        from invoices.services import transition_invoice
        transition_invoice(owner=self.owner, pk=self.invoice.pk, target="paid")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.invoice.items.update(description="Changed only for test")
        repeated = self.release("invoice", key)
        self.assertEqual(repeated.pk, version.pk)
        self.assertEqual(self.versions.count(), 1)
        self.assertEqual(self.new_files.count(), 2)
        self.assertEqual(repeated.snapshot["items"][0]["description"], "Работа 1")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "paid")
        with self.assertRaisesMessage(ValidationError, "другого документа"):
            self.release("contract", key)

    def test_sources_and_versions_cannot_be_deleted_or_rewritten(self):
        # Separate contract avoids protection by our fixture invoice.
        source = Contract.objects.create(owner=self.owner, client=self.customer, number="delete", title="Удаление", terms="Текст", start_date=date(2026, 10, 1))
        version = release_version(owner=self.owner, kind="contract", pk=source.pk, request_key=uuid4())
        with self.assertRaises(ProtectedError):
            source.delete()
        with self.assertRaisesMessage(ValidationError, "только невыпущенный"):
            delete_unissued_contract(owner=self.owner, pk=source.pk)
        version.snapshot = {"changed": True}
        for operation in (version.save, version.delete, lambda: DocumentVersion.objects.filter(pk=version.pk).update(snapshot={}), lambda: DocumentVersion.objects.all().delete(), lambda: DocumentVersion.objects.bulk_update([version], ["snapshot"]), lambda: DocumentVersion.objects.bulk_create([version], None, False, True, ["snapshot"], ["pk"])):
            with self.assertRaises(ValidationError):
                operation()
        file = version.files.first()
        with self.assertRaises(ValidationError):
            file.save()
        with self.assertRaises(ValidationError):
            file.delete()
        self.release("invoice")
        with self.assertRaises(ProtectedError):
            self.invoice.delete()

    def test_both_exporter_failures_roll_back_status_records_and_files(self):
        key = uuid4()
        for exporter in ("export_pdf", "export_docx"):
            with patch(f"documents.services.{exporter}", side_effect=RuntimeError("Exporter broke")), self.assertLogs("documents.services", level="ERROR"):
                with self.assertRaisesMessage(ValidationError, "Выпуск отменён"):
                    self.release("invoice", key)
            self.invoice.refresh_from_db()
            self.assertEqual(self.invoice.status, "unissued")
            self.assertFalse(self.versions.exists())
            self.assertFalse(self.new_files.exists())
            self.assertEqual(list((Path(self.directory.name) / ".tmp").iterdir()), [])
            self.assertEqual(set((Path(self.directory.name) / str(self.owner.pk)).iterdir()), self.initial_dirs)
        version = self.release("invoice", key)
        self.assertEqual(version.number, 1)

    def test_db_failure_after_files_move_cleans_files_and_rolls_back(self):
        original_save = DocumentFile.save
        def fail_second(file, *args, **kwargs):
            if file.format == "docx":
                raise IntegrityError("Commit failed")
            return original_save(file, *args, **kwargs)
        with patch.object(DocumentFile, "save", fail_second), self.assertLogs("documents.services", level="ERROR"):
            with self.assertRaises(ValidationError):
                self.release("invoice")
        self.assertFalse(self.versions.exists())
        self.assertFalse(self.new_files.exists())
        self.assertEqual(set((Path(self.directory.name) / str(self.owner.pk)).iterdir()), self.initial_dirs)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "unissued")

    def test_invalid_export_and_unavailable_private_storage_report_failure(self):
        def html_instead_of_docx(snapshot, path):
            path.write_text("<html>not a DOCX</html>", encoding="utf-8")
        with patch("documents.services.export_docx", html_instead_of_docx), self.assertLogs("documents.services", level="ERROR"):
            with self.assertRaisesMessage(ValidationError, "Выпуск отменён"):
                self.release("invoice")
        with patch("documents.storage.Path.mkdir", side_effect=PermissionError("Denied")), self.assertLogs("documents.services", level="ERROR"):
            with self.assertRaisesMessage(ValidationError, "хранилище недоступно"):
                self.release("invoice")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "unissued")
        self.assertFalse(self.versions.exists())

    def test_archived_client_and_non_ruble_currency_export_with_exact_amounts(self):
        self.customer.is_archived = True
        self.customer.save()
        for currency in ("USD", "EUR"):
            invoice = Invoice.objects.create(owner=self.owner, client=self.customer, contract=self.basis, number=currency,
                                             currency=currency, issue_date=self.invoice.issue_date, due_date=self.invoice.due_date)
            InvoiceItem.objects.create(invoice=invoice, description="Услуга", quantity=1, unit_price=Decimal("0.03"))
            version = release_version(owner=self.owner, kind="invoice", pk=invoice.pk, request_key=uuid4())
            self.assertEqual(version.snapshot["currency"], currency)
            self.assertEqual(version.snapshot["total"], "0.03")
            paths = self.files(version)
            self.assertIn(currency, "\n".join(page.extract_text() for page in PdfReader(paths["pdf"]).pages))
            self.assertIn(currency, docx_text(paths["docx"]))

    def test_invalid_data_and_foreign_links_are_rechecked_by_service(self):
        self.profile.name = ""
        self.profile.save()
        with self.assertRaisesMessage(ValidationError, "Мой профиль"):
            self.release()
        self.profile.name = "Исполнитель"
        self.profile.save()
        foreign = Client.objects.create(owner=self.other, name="Чужой", email="foreign@example.com")
        Contract.objects.filter(pk=self.contract.pk).update(client=foreign)
        from django.http import Http404
        with self.assertRaises(Http404):
            self.release()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.filter(pk=self.invoice.pk).update(contract=self.contract)
        Invoice.objects.filter(pk=self.invoice.pk).update(client=foreign)
        with self.assertRaises(Http404):
            self.release("invoice")
        self.assertFalse(self.versions.exists())
        # Restore the deliberately inconsistent row before deferred FKs are checked.
        Contract.objects.filter(pk=self.contract.pk).update(client=self.customer)
        Invoice.objects.filter(pk=self.invoice.pk).update(client=self.customer)

    def test_database_enforces_owner_and_client_relationships(self):
        second_client = Client.objects.create(owner=self.owner, name="Другой заказчик")
        contract = Contract.objects.filter(pk=self.contract.pk)
        invoice = Invoice.objects.filter(pk=self.invoice.pk)
        for constraint, change in (
            ("contract_client_owner_fk", lambda: contract.update(owner=self.other)),
            ("invoice_client_owner_fk", lambda: invoice.update(owner=self.other)),
            ("invoice_contract_client_fk", lambda: invoice.update(client=second_client)),
            ("issued_document_read_only", lambda: Contract.objects.filter(pk=self.basis.pk).update(client=second_client)),
        ):
            with self.subTest(constraint=constraint):
                with self.assertRaises(IntegrityError) as error, transaction.atomic():
                    change()
                    connection.check_constraints()
                self.assertEqual(error.exception.__cause__.diag.constraint_name, constraint)

        for kind, source in (("contract", self.contract), ("invoice", self.invoice)):
            with self.subTest(source=kind):
                with self.assertRaises(IntegrityError) as error, transaction.atomic():
                    DocumentVersion.objects.create(
                        owner=self.other, **{kind: source},
                        request_key=uuid4(), number=1, snapshot={}, template_version="1",
                    )
                    connection.check_constraints()
                self.assertEqual(error.exception.__cause__.diag.constraint_name, f"version_{kind}_owner_fk")

    @tag("permissions")
    def test_private_downloads_require_authentication_and_owner(self):
        version = self.release()
        for file in version.files.all():
            url = reverse("documents:download", args=[file.pk])
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(b"".join(response.streaming_content), checked_file(file).read_bytes())
            self.assertIn("attachment", response["Content-Disposition"])
            self.assertEqual(response["Cache-Control"], "private, no-store")
            self.client.force_login(self.other)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.client.logout()
            self.assertEqual(self.client.get(url).status_code, 302)
            self.client.force_login(self.owner)
            self.assertEqual(self.client.get("/private_documents/" + file.private_path).status_code, 404)

    def test_missing_or_corrupted_file_is_not_downloaded_or_successfully_reissued(self):
        key = uuid4()
        version = self.release(key=key)
        file = version.files.first()
        checked_file(file).write_bytes(b"damaged")
        self.assertEqual(self.client.get(reverse("documents:download", args=[file.pk])).status_code, 404)
        with self.assertRaisesMessage(ValidationError, "повреждён"):
            self.release(key=key)
        self.assertEqual(self.versions.count(), 1)
        with self.assertRaises(ValidationError):
            private_path("../outside.pdf")

    def test_release_posts_csrf_owner_and_key_validation(self):
        for kind in ("contract", "invoice"):
            url = reverse(f"documents:{kind}_release", args=[getattr(self, kind).pk])
            self.assertEqual(self.client.get(url).status_code, 405)
            browser = HttpClient(enforce_csrf_checks=True)
            browser.force_login(self.owner)
            self.assertEqual(browser.post(url, {"request_key": str(uuid4())}).status_code, 403)
            self.client.force_login(self.other)
            self.assertEqual(self.client.post(url, {"request_key": str(uuid4())}).status_code, 404)
            self.client.logout()
            self.assertEqual(self.client.post(url).status_code, 302)
            self.client.force_login(self.owner)
            for payload in ({}, {"request_key": "invalid"}):
                self.client.post(url, payload)
                self.assertFalse(self.versions.exists())
        key = uuid4()
        url = reverse("documents:contract_release", args=[self.contract.pk])
        for _ in range(2):
            response = self.client.post(url, {"request_key": str(key), "owner": self.other.pk, "invoice": self.invoice.pk, "number": 999, "snapshot": "fake"}, follow=True)
            self.assertContains(response, "PDF и DOCX готовы")
        version = self.versions.get()
        self.assertEqual(version.owner, self.owner)
        self.assertEqual(version.number, 1)
        self.assertEqual(version.snapshot["number"], self.contract.number)
        self.assertContains(response, "Скачать PDF")
        self.assertContains(response, "Скачать DOCX")
        browser.get(reverse("contracts:detail", args=[self.contract.pk]))
        response = browser.post(url, {"request_key": str(key), "csrfmiddlewaretoken": browser.cookies["csrftoken"].value})
        self.assertEqual(response.status_code, 302)

    def test_html_xml_injection_and_arbitrary_resources_are_inert(self):
        text = '<img src="file:///C:/Windows/win.ini"><script>alert(1)</script> & {{ secret }} https://example.com'
        self.contract.terms = text
        self.contract.save()
        version = self.release()
        files = self.files(version)
        self.assertIn(text, docx_text(files["docx"]))
        with ZipFile(files["docx"]) as archive:
            xml = archive.read("word/document.xml")
            self.assertIn(b"&lt;img", xml)
            for name in archive.namelist():
                if name.endswith(".rels"):
                    self.assertNotIn(b'TargetMode="External"', archive.read(name))
        from documents.exporters.pdf import export_pdf
        from weasyprint.urls import FatalURLFetchingError
        with patch("documents.exporters.pdf.render_to_string", return_value='<img src="https://example.com/image.png">'):
            with self.assertRaises(FatalURLFetchingError):
                export_pdf(version.snapshot, Path(self.directory.name) / "unsafe.pdf")

    def test_long_terms_and_hundred_rows_reach_last_page_in_both_formats(self):
        self.contract.terms = "\n\n".join(f"Условие {n}: " + "Работы принимаются после проверки результата. " * 6 for n in range(1, 70)) + "\nКОНЕЦ УСЛОВИЙ"
        self.contract.save()
        version = self.release()
        paths = self.files(version)
        pdf = PdfReader(paths["pdf"])
        self.assertGreater(len(pdf.pages), 2)
        self.assertIn("КОНЕЦ УСЛОВИЙ", "\n".join(page.extract_text() for page in pdf.pages))
        self.assertIn("КОНЕЦ УСЛОВИЙ", docx_text(paths["docx"]))
        self.invoice.items.all().delete()
        for n in range(100):
            InvoiceItem.objects.create(invoice=self.invoice, description=f"Услуга {n+1:03}: " + "Описание результата работы. " * 5, quantity=Decimal("1.000"), unit_price=Decimal("100.01"), position=n)
        version = self.release("invoice")
        paths = self.files(version)
        pdf = PdfReader(paths["pdf"])
        self.assertGreater(len(pdf.pages), 2)
        self.assertIn("10001.00", pdf.pages[-1].extract_text())
        all_text = "\n".join(page.extract_text() for page in pdf.pages)
        word = docx_text(paths["docx"])
        self.assertEqual(len(Document(paths["docx"]).tables[0].rows), 101)
        for n in range(1, 101):
            self.assertIn(f"Услуга {n:03}:", all_text)
            self.assertIn(f"Услуга {n:03}:", word)

    def test_legacy_issued_invoice_is_reported_not_retroactively_changed(self):
        Invoice.objects.filter(pk=self.invoice.pk).update(status="issued")
        response = self.client.get(reverse("invoices:detail", args=[self.invoice.pk]))
        self.assertContains(response, "до подключения экспорта")
        output = StringIO()
        call_command("audit_documents", stdout=output)
        self.assertIn("Счета без выпущенных версий: 1", output.getvalue())
        self.assertFalse(self.versions.exists())
        with self.assertRaises(ValidationError):
            issue_invoice(owner=self.owner, pk=self.invoice.pk)
        version = self.release("invoice")
        self.assertEqual(version.number, 1)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "issued")
        self.assertIsNone(self.invoice.paid_at)

    def test_db_constraints_for_source_number_request_and_file_format(self):
        data = dict(owner=self.owner, contract=self.contract, number=1, snapshot={"test": True}, template_version="1", request_key=uuid4())
        for changes in ({"contract": None}, {"invoice": self.invoice}, {"number": 0}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                DocumentVersion.objects.create(**(data | changes))
        version = DocumentVersion.objects.create(**data)
        for changes in ({"request_key": uuid4()}, {"number": 2}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                DocumentVersion.objects.create(**(data | changes))
        file_data = dict(version=version, format="pdf", private_path="one.pdf", sha256="a"*64, size=10)
        DocumentFile.objects.create(**file_data)
        for changes in ({"private_path": "two.pdf"}, {"format": "txt", "private_path": "two.txt"}, {"format": "docx", "size": 0}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                DocumentFile.objects.create(**(file_data | changes))

    def test_cleanup_keeps_referenced_and_recent_files_and_supports_dry_run(self):
        version = self.release()
        retained = self.files(version)["pdf"].parent
        old = time.time() - 25 * 3600
        os.utime(retained, (old, old))
        orphan = retained.parent / str(uuid4())
        orphan.mkdir()
        (orphan / "document.pdf").write_bytes(b"orphan")
        os.utime(orphan, (old, old))
        fresh = retained.parent / str(uuid4())
        fresh.mkdir()
        staging = Path(self.directory.name) / ".tmp" / "release-abandoned"
        staging.mkdir()
        os.utime(staging, (old, old))
        call_command("cleanup_document_files", stdout=StringIO())
        self.assertTrue(orphan.exists())
        call_command("cleanup_document_files", delete=True, stdout=StringIO())
        self.assertFalse(orphan.exists())
        self.assertFalse(staging.exists())
        self.assertTrue(retained.exists())
        self.assertTrue(fresh.exists())


class ConcurrentReleaseTests(DocumentFixtures, TransactionTestCase):
    def test_error_after_successful_commit_does_not_remove_referenced_files(self):
        key = uuid4()
        original_save = DocumentFile.save
        def save_with_failing_callback(file, *args, **kwargs):
            result = original_save(file, *args, **kwargs)
            if file.format == "docx":
                def fail_acknowledgement():
                    raise RuntimeError("Acknowledgement failed")
                transaction.on_commit(fail_acknowledgement)
            return result
        with patch.object(DocumentFile, "save", save_with_failing_callback), self.assertLogs("documents.services", level="ERROR"):
            with self.assertRaisesMessage(ValidationError, "Готовая версия сохранена"):
                self.release("invoice", key)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "issued")
        version = self.release("invoice", key)
        self.assertEqual(self.versions.count(), 1)
        self.assertEqual(set(self.files(version)), {"pdf", "docx"})

    def test_commit_failure_rolls_back_issued_and_cleans_moved_files(self):
        with patch.object(connection, "commit", side_effect=IntegrityError("Commit failed")), self.assertLogs("documents.services", level="ERROR"):
            with self.assertRaises(ValidationError):
                self.release("invoice")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, "unissued")
        self.assertFalse(self.versions.exists())
        self.assertFalse(self.new_files.exists())
        self.assertEqual(set((Path(self.directory.name) / str(self.owner.pk)).iterdir()), self.initial_dirs)

    def _worker(self, key):
        close_old_connections()
        try:
            owner = get_user_model().objects.get(pk=self.owner.pk)
            return release_version(owner=owner, kind="contract", pk=self.contract.pk, request_key=key).number
        finally:
            close_old_connections()

    @tag("idempotency")
    def test_parallel_requests_return_one_final_document_for_all_keys(self):
        for keys in ([uuid4(), uuid4()], [uuid4()] * 2):
            with ThreadPoolExecutor(max_workers=2) as pool:
                actual = list(pool.map(self._worker, keys))
            self.assertEqual(actual, [1, 1])
        self.assertEqual(self.versions.count(), 1)
        self.assertEqual(self.new_files.count(), 2)


class DocumentMigrationTests(TransactionTestCase):
    def test_existing_drafts_and_historical_versions_survive_final_issue_migration(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        old = [("documents", "0002_version_owner_keys"), ("contracts", "0002_ownership_keys"), ("invoices", "0002_ownership_keys")]
        try:
            executor.migrate(old)
            apps = executor.loader.project_state(old).apps
            owner = apps.get_model("accounts", "User").objects.create(username="history-owner")
            client = apps.get_model("client", "Client").objects.create(owner_id=owner.pk, name="Заказчик")
            contracts = apps.get_model("contracts", "Contract").objects
            version_model = apps.get_model("documents", "DocumentVersion")
            data = dict(owner_id=owner.pk, client_id=client.pk, start_date=date(2026, 10, 1), status="draft")
            waiting = contracts.create(number="Open", **data)
            released = contracts.create(number="Closed", **data)
            historical = [
                version_model.objects.create(owner_id=owner.pk, contract_id=released.pk, number=n,
                                             snapshot={"number": "Closed", "edition": n}, template_version="1",
                                             request_key=uuid4()) for n in (1, 2)
            ]
            invoice = apps.get_model("invoices", "Invoice").objects.create(
                owner_id=owner.pk, client_id=client.pk, number="Legacy", currency="RUB", status="draft",
                issue_date=date(2026, 10, 1), due_date=date(2026, 10, 2),
            )
            MigrationExecutor(connection).migrate(latest)
            self.assertEqual(Contract.objects.get(pk=waiting.pk).status, "unissued")
            self.assertEqual(Contract.objects.get(pk=released.pk).status, "active")
            self.assertEqual(Invoice.objects.get(pk=invoice.pk).status, "unissued")
            self.assertIsNone(Invoice.objects.get(pk=invoice.pk).contract_id)
            self.assertEqual(list(DocumentVersion.objects.filter(contract_id=released.pk).order_by("number")
                                  .values_list("pk", "snapshot")), [(v.pk, v.snapshot) for v in historical])
            with self.assertRaises(IntegrityError), transaction.atomic():
                Contract.objects.filter(pk=released.pk).update(title="Исправление")
        finally:
            MigrationExecutor(connection).migrate(latest)

    def test_existing_issued_and_paid_invoices_are_preserved_without_fake_versions(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("documents", None)])
            user = get_user_model().objects.create_user("legacy-document-owner")
            customer = Client.objects.create(owner=user, name="Прежний заказчик", email="old@example.com")
            from django.utils import timezone
            paid_at = timezone.now()
            old = []
            for status in ("issued", "paid"):
                invoice = Invoice.objects.create(owner=user, client=customer, number=status, currency="USD", issue_date=date(2026, 1, 1), due_date=date(2026, 1, 5), status=status, paid_at=paid_at if status == "paid" else None)
                InvoiceItem.objects.create(invoice=invoice, description="Сохранить", quantity=Decimal("0.500"), unit_price=Decimal("0.03"))
                old.append((invoice.pk, invoice.created_at, invoice.updated_at))
            MigrationExecutor(connection).migrate(latest)
            self.assertFalse(DocumentVersion.objects.exists())
            for pk, created_at, updated_at in old:
                invoice = Invoice.objects.get(pk=pk)
                self.assertEqual(invoice.status, invoice.number)
                self.assertEqual(invoice.created_at, created_at)
                self.assertEqual(invoice.updated_at, updated_at)
                self.assertEqual(invoice.currency, "USD")
                self.assertEqual(invoice.total, Decimal("0.02"))
                self.assertEqual(invoice.paid_at, paid_at if invoice.status == "paid" else None)
            self.assertTrue(Client.objects.filter(pk=customer.pk, owner=user).exists())
        finally:
            MigrationExecutor(connection).migrate(latest)
