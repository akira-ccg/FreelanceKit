import hashlib
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connections, transaction
from django.test import Client as HttpClient, TestCase, TransactionTestCase, tag
from django.urls import reverse

from accounts.models import FreelancerProfile
from client.models import Client
from config.monitoring import registry
from contracts.models import Contract
from invoices.models import Invoice
from .models import DocumentFile, DocumentVersion
from .tests import DocumentFixtures


@tag("integration")
class DocumentWorkflowTests(DocumentFixtures, TestCase):
    def test_create_and_issue_are_atomic_and_issued_content_is_final(self):
        create = reverse("contracts:create")
        data = {"action": "issue", "request_key": str(uuid4()), "client": self.customer.pk,
                "number": "Final-1", "title": "Условия", "terms": "Текст", "start_date": "2026-12-08"}
        self.assertContains(self.client.get(create), "После выпуска редактирование документа будет недоступно")
        self.assertContains(self.client.post(create, data | {"action": "save"}), "нажмите кнопку выпуска")
        with patch("documents.services.export_docx", side_effect=OSError("test")), self.assertLogs("documents.services", level="ERROR"):
            self.assertContains(self.client.post(create, data), "Выпуск отменён")
        self.assertFalse(Contract.objects.filter(number="Final-1").exists())
        self.assertFalse(self.versions.exists())
        self.assertEqual(set((Path(self.directory.name) / str(self.owner.pk)).iterdir()), self.initial_dirs)
        first = self.client.post(create, data)
        doc = self.versions.get()
        self.assertRedirects(first, reverse("contracts:detail", args=[doc.contract_id]))
        self.assertRedirects(self.client.post(create, data), first.url)
        self.assertContains(self.client.post(create, data | {"number": "Other-1"}), "другого документа")
        self.assertFalse(Contract.objects.filter(number="Other-1").exists())
        self.assertEqual(doc.files.count(), 2)

    def test_invoice_items_and_link_are_locked_and_payment_is_still_available(self):
        self.release("invoice")
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.invoice.items.update(quantity=2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.invoice.items.all().delete()
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.invoice.items.create(description="После выпуска", quantity=1, unit_price=1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Invoice.objects.filter(pk=self.invoice.pk).update(contract=None)
        self.assertRedirects(self.client.post(reverse("invoices:pay", args=[self.invoice.pk])),
                             reverse("invoices:detail", args=[self.invoice.pk]))
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.PAID)

    def test_release_metrics_distinguish_new_replayed_and_failed_attempts(self):
        def attempts(outcome):
            return registry.get_sample_value("freelancekit_document_releases_total", {
                "kind": "contract", "outcome": outcome,
            }) or 0

        outcomes = ("created", "replayed", "failed")
        before = {outcome: attempts(outcome) for outcome in outcomes}
        key = uuid4()
        with self.assertLogs("freelancekit.documents", level="INFO") as events:
            first = self.release(key=key)
            self.assertEqual(self.release(key=key).pk, first.pk)
            with self.assertRaises(ValidationError):
                self.release(key="invalid-key")
        self.assertEqual([r.outcome for r in events.records], list(outcomes))
        for outcome in outcomes:
            self.assertEqual(attempts(outcome), before[outcome] + 1)

    @tag("idempotency")
    def test_issue_and_release_urls_replay_the_same_invoice_after_payment(self):
        issue = reverse("invoices:issue", args=[self.invoice.pk])
        release = reverse("documents:invoice_release", args=[self.invoice.pk])
        detail = reverse("invoices:detail", args=[self.invoice.pk])
        payload = {"request_key": str(uuid4())}
        self.assertRedirects(self.client.post(issue, payload), detail)
        version = DocumentVersion.objects.get(invoice=self.invoice)
        original_files = {fmt: path.read_bytes() for fmt, path in self.files(version).items()}
        self.assertEqual(set(original_files), {"pdf", "docx"})
        self.assertRedirects(self.client.post(reverse("invoices:pay", args=[self.invoice.pk])), detail)
        self.invoice.refresh_from_db()
        paid_at = self.invoice.paid_at
        self.assertIsNotNone(paid_at)

        for url, message in ((release, "PDF и DOCX готовы"), (issue, "PDF и DOCX счёта готовы")):
            with self.subTest(route=url):
                result = self.client.post(url, payload, follow=True)
                self.assertContains(result, message)
                self.assertEqual(DocumentVersion.objects.get(invoice=self.invoice).pk, version.pk)
                self.assertEqual({fmt: p.read_bytes() for fmt, p in self.files(version).items()}, original_files)
                self.invoice.refresh_from_db()
                self.assertEqual((self.invoice.status, self.invoice.paid_at), (Invoice.Status.PAID, paid_at))

    @tag("permissions", "idempotency")
    def test_release_key_is_scoped_to_its_owner_and_original_document(self):
        payload = {"request_key": str(uuid4())}
        release = reverse("documents:contract_release", args=[self.contract.pk])
        self.assertRedirects(self.client.post(release, payload), reverse("contracts:detail", args=[self.contract.pk]))
        first = self.versions.get()
        conflict = self.client.post(reverse("invoices:issue", args=[self.invoice.pk]), payload, follow=True)
        self.assertContains(conflict, "другого документа")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.UNISSUED)

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(release, payload).status_code, 404)
        for file in first.files.all():
            url = reverse("documents:download", args=[file.pk])
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.head(url).status_code, 404)
        self.assertEqual(self.versions.count(), 1)

        FreelancerProfile.objects.create(user=self.other, name="Второй исполнитель")
        customer = Client.objects.create(owner=self.other, name="Второй заказчик", email="other@example.test")
        contract = Contract.objects.create(
            owner=self.other, client=customer, number=self.contract.number, title="Другой договор",
            terms="Другие условия", start_date=self.contract.start_date,
        )
        response = self.client.post(reverse("documents:contract_release", args=[contract.pk]), payload)
        self.assertRedirects(response, reverse("contracts:detail", args=[contract.pk]))
        second = DocumentVersion.objects.get(owner=self.other, contract=contract)
        self.assertEqual(second.request_key, first.request_key)
        self.assertEqual(second.number, 1)
        self.assertEqual(second.files.count(), 2)

    def test_strict_audit_opens_files_even_when_their_checksums_match(self):
        first = self.release()
        call_command("audit_documents", strict=True, stdout=StringIO())
        second = DocumentVersion.objects.create(
            invoice=self.invoice, owner=self.owner, request_key=uuid4(), number=1,
            snapshot=first.snapshot, template_version=first.template_version,
        )
        # A legacy record can have the correct checksum for an unreadable document.
        contents = {"pdf": self.files(first)["pdf"].read_bytes(), "docx": b"invalid Word document"}
        for fmt, data in contents.items():
            path = Path(self.directory.name) / f"legacy.{fmt}"
            path.write_bytes(data)
            DocumentFile.objects.create(
                version=second, format=fmt, private_path=path.name,
                size=len(data), sha256=hashlib.sha256(data).hexdigest(),
            )
        output = StringIO()
        call_command("audit_documents", stdout=output)
        self.assertIn("Неполные или повреждённые версии: 0", output.getvalue())
        output = StringIO()
        with self.assertRaises(CommandError):
            call_command("audit_documents", strict=True, stdout=output)
        self.assertIn(f"Версия ID={second.pk}", output.getvalue())
        self.assertIn("DOCX", output.getvalue())
        self.assertIn("Неполные или повреждённые версии: 1", output.getvalue())


@tag("integration", "idempotency")
class ConcurrentInvoiceRequestsTests(DocumentFixtures, TransactionTestCase):
    def test_simultaneous_new_invoice_submissions_create_one_complete_invoice(self):
        browsers = [HttpClient(), HttpClient()]
        for browser in browsers:
            browser.force_login(self.owner)
        payload = {
            "action": "issue", "request_key": str(uuid4()), "client": self.customer.pk, "contract": self.basis.pk,
            "number": "Concurrent-new", "currency": "RUB", "issue_date": "2026-12-08", "due_date": "2026-12-10",
            "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "0", "items-0-description": "Услуга",
            "items-0-quantity": "1", "items-0-unit_price": "10",
        }
        start = Barrier(2, timeout=10)

        def submit(browser):
            try:
                start.wait()
                return browser.post(reverse("invoices:create"), payload)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, browsers))
        invoice = Invoice.objects.get(owner=self.owner, number="Concurrent-new")
        for response in responses:
            self.assertRedirects(response, reverse("invoices:detail", args=[invoice.pk]), fetch_redirect_response=False)
        self.assertEqual(invoice.status, Invoice.Status.ISSUED)
        self.assertEqual(invoice.items.count(), 1)
        self.assertEqual(invoice.document_versions.get().files.count(), 2)

    def test_simultaneous_issue_and_release_create_one_invoice_version(self):
        requests = []
        key = str(uuid4())
        for route in ("invoices:issue", "documents:invoice_release"):
            browser = HttpClient()
            browser.force_login(self.owner)
            requests.append((browser, reverse(route, args=[self.invoice.pk])))
        start = Barrier(2, timeout=10)

        def submit(request):
            browser, url = request
            try:
                start.wait()
                return browser.post(url, {"request_key": key})
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(submit, requests))
        for response in responses:
            self.assertRedirects(response, reverse("invoices:detail", args=[self.invoice.pk]),
                                 fetch_redirect_response=False)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.ISSUED)
        version = DocumentVersion.objects.get(invoice=self.invoice)
        self.assertEqual((str(version.request_key), version.number), (key, 1))
        self.assertEqual(set(self.files(version)), {"pdf", "docx"})
