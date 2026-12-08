import hashlib
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Barrier
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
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
        first = DocumentVersion.objects.get()
        conflict = self.client.post(reverse("invoices:issue", args=[self.invoice.pk]), payload, follow=True)
        self.assertContains(conflict, "другого документа")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.DRAFT)

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(release, payload).status_code, 404)
        for file in first.files.all():
            url = reverse("documents:download", args=[file.pk])
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.head(url).status_code, 404)
        self.assertEqual(DocumentVersion.objects.count(), 1)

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
            contract=self.contract, owner=self.owner, request_key=uuid4(), number=2,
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
