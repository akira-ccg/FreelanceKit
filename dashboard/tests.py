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


class LandingTests(TestCase):
    def test_guest_can_find_the_public_page_and_reach_login_and_registration(self):
        landing_url = reverse("dashboard:landing")
        login_url = reverse("accounts:login")
        self.assertEqual(landing_url, "/about/")
        login = self.client.get(login_url)
        self.assertContains(login, f'href="{landing_url}"')
        self.assertContains(login, '<meta name="robots" content="noindex">', html=True)

        page = self.client.get(landing_url)
        self.assertContains(page, f'href="{login_url}"')
        self.assertContains(page, f'href="{reverse("accounts:register")}"')
        self.assertContains(page, '<meta name="description"')
        self.assertNotContains(page, "noindex")
        self.assertEqual(self.client.post(landing_url).status_code, 405)

    def test_bureau_landing_links_to_a_public_example_only(self):
        page = self.client.get(reverse("dashboard:landing"))
        self.assertContains(page, "От договора")
        self.assertContains(page, "до оплаты.")
        example_url = reverse("dashboard:example_invoice")
        self.assertContains(page, f'href="{example_url}"')
        example = self.client.get(example_url)
        self.assertContains(example, "Пример счёта")
        self.assertContains(example, reverse("accounts:register"))
        self.assertEqual(self.client.post(example_url).status_code, 405)

    def test_signed_in_landing_links_to_workspace_without_displaying_account_details(self):
        user = get_user_model().objects.create_user("private-workspace-owner")
        self.client.force_login(user)
        page = self.client.get(reverse("dashboard:landing"))
        self.assertContains(page, f'href="{reverse("dashboard:index")}"')
        self.assertNotContains(page, user.username)
        self.assertNotContains(page, reverse("accounts:register"))

    def test_current_and_legacy_workspace_urls_require_login(self):
        self.assertEqual(reverse("dashboard:index"), "/")
        for path in ("/", "/dashboard/"):
            with self.subTest(path=path):
                self.assertRedirects(self.client.get(path), f'{reverse("accounts:login")}?next={path}')

        self.client.force_login(get_user_model().objects.create_user("legacy-user"))
        workspace = self.client.get("/dashboard/")
        self.assertTemplateUsed(workspace, "dashboard/dashboard.html")
        self.assertContains(workspace, '<meta name="robots" content="noindex">', html=True)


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
        calendar = {day["date"]: day for day in response.context["days"]}
        self.assertEqual(calendar[self.today]["totals"], {"USD": Decimal("100")})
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

    def test_calendar_only_shows_my_issued_and_paid_invoices_by_due_date(self):
        selected = self.today + timedelta(days=3)
        bill = self.make_invoice("Calendar", "USD", "issued", selected)
        InvoiceItem.objects.create(invoice=bill, description="Макет", quantity="1.25", unit_price="80.40")
        paid = self.make_invoice("Settled", "EUR", "issued", selected)
        Invoice.objects.filter(pk=paid.pk).update(status="paid", paid_at=timezone.now())
        self.make_invoice("Cancelled", "RUB", "cancelled", selected)
        self.make_invoice("Draft", "RUB", "unissued", selected)
        late = self.make_invoice("Late", "RUB", "issued", self.today - timedelta(days=1))
        foreign = Client.objects.create(owner=get_user_model().objects.create_user("elsewhere"), name="Другой")
        self.make_invoice("ForeignInvoice", "RUB", "issued", selected, customer=foreign)
        response = self.client.get(reverse("dashboard:index"), {"date": selected.isoformat()})
        self.assertNotContains(response, "ForeignInvoice")
        self.assertCountEqual(response.context["day_invoices"], [bill, paid])
        self.assertEqual(list(response.context["overdue"]), [late])
        days = {day["date"]: day for day in response.context["days"]}
        self.assertEqual(days[selected]["count"], 2)
        self.assertFalse(days[selected]["paid"])
        self.assertEqual(days[selected]["totals"], {"USD": Decimal("100.50")})
        self.assertEqual(len(days) % 7, 0)
        self.assertContains(response, 'aria-current="date"', count=1)

    def test_calendar_navigation_handles_years_and_invalid_dates(self):
        url = reverse("dashboard:index")
        response = self.client.get(url, {"date": "2028-01-31"})
        self.assertContains(response, '?date=2027-12-01')
        self.assertContains(response, '?date=2028-02-01')
        for value in ("invalid", "2026-02-29", "9999-12-31", "0001-01-01"):
            with self.subTest(value=value):
                response = self.client.get(url, {"date": value})
                self.assertEqual(response.context["selected"], self.today)
