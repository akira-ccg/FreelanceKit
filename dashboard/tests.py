from datetime import timedelta
from uuid import uuid4
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from client.models import Client
from contracts.models import Contract
from documents.models import DocumentVersion
from invoices.models import Invoice, InvoiceItem


class DashboardTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("owner")
        self.customer = Client.objects.create(owner=self.user, name="Студия")
        self.today = timezone.localdate()
        self.client.force_login(self.user)

    def make_invoice(self, number, currency, status, due, customer=None):
        customer = customer or self.customer
        contract, created = Contract.objects.get_or_create(owner=customer.owner, client=customer, number="basis",
                                                            defaults={"start_date": self.today})
        if created:
            DocumentVersion.objects.create(owner=customer.owner, contract=contract, number=1, snapshot={}, template_version="2", request_key=uuid4())
        return Invoice.objects.create(contract=contract,
            owner=customer.owner, client=customer, number=number, currency=currency,
            status=status, issue_date=self.today - timedelta(days=10), due_date=due,
        )

    def test_totals_round_each_line_and_separate_currencies_and_owners(self):
        late = self.make_invoice("A", "RUB", "issued", self.today - timedelta(days=1))
        for _ in range(2):
            InvoiceItem.objects.create(invoice=late, description="Услуга", quantity="0.005", unit_price="1.00")
        due = self.make_invoice("B", "USD", "issued", self.today)
        InvoiceItem.objects.create(invoice=due, description="Услуга", quantity=2, unit_price=50)
        self.make_invoice("C", "EUR", "unissued", self.today)
        other = get_user_model().objects.create_user("other")
        foreign = Client.objects.create(owner=other, name="Чужой клиент")
        self.make_invoice("FOREIGN", "EUR", "issued", self.today, customer=foreign)
        Client.objects.create(owner=self.user, name="Архив", is_archived=True)

        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual(dict(response.context["receivables"]), {"RUB": Decimal("0.02"), "USD": Decimal("100")})
        self.assertEqual(response.context["outstanding_count"], 2)
        self.assertEqual(response.context["overdue_count"], 1)
        self.assertEqual(response.context["active_clients"], 1)
        self.assertEqual(response.context["active_contracts"], 1)
        self.assertNotContains(response, "FOREIGN")
        self.assertContains(response, reverse("invoices:list") + "?status=issued")
        filtered = self.client.get(reverse("invoices:list"), {"status": "issued"})
        self.assertCountEqual(filtered.context["page_obj"], [late, due])

    def test_empty_overview_and_recent_limit(self):
        empty = self.client.get(reverse("dashboard:index"))
        self.assertContains(empty, "Счета не найдены")
        self.assertEqual(empty.context["outstanding_count"], 0)
        for i in range(6):
            self.make_invoice(str(i), "RUB", "unissued", self.today)
        response = self.client.get(reverse("dashboard:index"))
        self.assertEqual([i.number for i in response.context["recent_invoices"]], ["5", "4", "3", "2", "1"])
