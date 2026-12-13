import os
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.urls import reverse
from docx import Document
from pypdf import PdfReader
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import Select, WebDriverWait

from accounts.models import FreelancerProfile, User
from client.models import Client


class BrowserWorkflowTests(StaticLiveServerTestCase):
    password = "River-desk-257-test"

    def setUp(self):
        super().setUp()
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(self.settings(PRIVATE_DOCUMENT_ROOT=directory / "documents"))
        self.downloads = directory / "downloads"
        self.downloads.mkdir()
        options = webdriver.ChromeOptions()
        options.add_argument("--headless")
        options.add_argument("--window-size=1440,1000")
        if os.environ.get("CHROME_BIN"):
            options.binary_location = os.environ["CHROME_BIN"]
        options.add_experimental_option("prefs", {
            "download.default_directory": str(self.downloads),
            "download.prompt_for_download": False,
            "plugins.always_open_pdf_externally": True,
            "profile.default_content_setting_values.automatic_downloads": 1,
        })
        self.browser = webdriver.Chrome(options=options)
        self.addCleanup(self.browser.quit)
        self.wait = WebDriverWait(self.browser, 20)

    def url(self, route):
        return self.live_server_url + reverse(route)

    def fill(self, name, value):
        field = self.browser.find_element(By.NAME, name)
        field.clear()
        field.send_keys(value)

    def register_from_login(self, username):
        self.browser.find_element(By.LINK_TEXT, "Создать аккаунт").click()
        self.wait.until(EC.url_to_be(self.url("accounts:register")))
        self.fill("username", username)
        self.fill("password1", self.password)
        self.fill("password2", self.password)
        self.browser.find_element(By.CSS_SELECTOR, "main button[type=submit]").click()
        self.wait.until(EC.url_to_be(self.url("dashboard:index")))

    def download(self, fmt):
        self.browser.find_element(By.LINK_TEXT, f"Скачать {fmt.upper()}").click()
        return self.wait.until(
            lambda _: next(self.downloads.glob(f"invoice-*-v1.{fmt}"), None),
            message=f"Не завершилась загрузка {fmt.upper()}",
        )

    def test_landing_layout_and_invoice_preview(self):
        self.browser.get(self.url("dashboard:landing"))
        self.browser.execute_script("""
            return document.fonts.ready.then(() =>
                Promise.all(document.getAnimations().map(animation => animation.finished)).then(() => true)
            );
        """)
        title = self.browser.find_element(By.CSS_SELECTOR, "#landing-title span:last-child")
        self.assertEqual(title.value_of_css_property("font-style"), "normal")
        self.assertIn("Lora", title.value_of_css_property("font-family"))
        for width in (320, 768, 1024, 1440):
            with self.subTest(width=width):
                self.browser.set_window_size(width, 960)
                self.browser.execute_script("""
                    return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))));
                """)
                viewport, content, action, clip, amount = self.browser.execute_script("""
                    const root = document.documentElement;
                    const bounds = selector => document.querySelector(selector).getBoundingClientRect();
                    return [root.clientWidth, root.scrollWidth, bounds('.landing-actions .tour').right,
                            bounds('.folder-metal').bottom, bounds('.folder-clientline b').top];
                """)
                self.assertLessEqual(content, viewport, "Horizontal overflow")
                self.assertLessEqual(action, viewport, "Tour link is clipped")
                self.assertLess(clip, amount, "Paperclip covers the invoice total")
        self.browser.find_element(By.LINK_TEXT, "Как это работает").click()
        for text in ("К договору", "К счёту", "Открыть счёт"):
            self.wait.until(EC.element_to_be_clickable((By.LINK_TEXT, text))).click()
        self.wait.until(EC.url_to_be(self.url("dashboard:example_invoice")))
        self.assertIn("123", self.browser.find_element(By.TAG_NAME, "h1").text)

    def test_mobile_workspace_navigation_and_forms(self):
        self.browser.set_window_size(360, 860)
        self.browser.get(self.url("accounts:login"))
        self.register_from_login("mobile-freelancer")
        self.browser.find_element(By.CSS_SELECTOR, ".month-tools [aria-label='Следующий месяц']").click()
        self.wait.until(EC.url_contains("?date="))
        self.assertEqual(len(self.browser.find_elements(By.CSS_SELECTOR, ".day[aria-current]")), 1)
        for route in ("dashboard:index", "client:list", "client:create", "contracts:list",
                      "contracts:create", "invoices:list", "invoices:create", "accounts:profile"):
            with self.subTest(route=route):
                self.browser.get(self.url(route))
                self.assertEqual(self.browser.current_url, self.url(route))
                self.assertTrue(self.browser.find_element(By.TAG_NAME, "h1").is_displayed())
                self.assertTrue(self.browser.execute_script("""
                    return document.fonts.ready.then(() =>
                        document.documentElement.scrollWidth <= document.documentElement.clientWidth
                    );
                """))

    def test_registered_customer_is_private_after_logout_and_account_switch(self):
        self.browser.get(self.url("accounts:login"))
        self.register_from_login("first-freelancer")
        self.browser.get(self.url("client:create"))
        self.fill("name", "Заказчик первой студии")
        self.fill("email", "client@example.test")
        self.browser.find_element(By.CSS_SELECTOR, "main button[type=submit]").click()
        self.wait.until(EC.text_to_be_present_in_element((By.TAG_NAME, "h1"), "Заказчик первой студии"))
        customer_url = self.browser.current_url
        self.browser.find_element(By.CSS_SELECTOR, "button[aria-label='Выйти']").click()
        self.wait.until(EC.url_to_be(self.url("accounts:login")))
        self.browser.get(customer_url)
        self.wait.until(EC.url_contains(reverse("accounts:login") + "?next="))
        self.register_from_login("second-freelancer")
        self.browser.get(customer_url)
        status = self.browser.execute_script("return performance.getEntriesByType('navigation')[0].responseStatus")
        self.assertEqual(status, 404)
        self.browser.get(self.url("client:list"))
        self.assertNotIn("Заказчик первой студии", self.browser.find_element(By.TAG_NAME, "main").text)

    def test_create_issue_download_and_pay_invoice(self):
        owner = User.objects.create_user("invoice-freelancer", password=self.password)
        FreelancerProfile.objects.create(user=owner, name="Студия Ирины")
        customer = Client.objects.create(owner=owner, name="Бюро Сокол", email="bureau@example.test")
        self.browser.get(self.url("accounts:login"))
        self.fill("username", owner.username)
        self.fill("password", self.password)
        self.browser.find_element(By.CSS_SELECTOR, "main button[type=submit]").click()
        self.wait.until(EC.url_to_be(self.url("dashboard:index")))
        self.browser.get(self.url("contracts:create"))
        Select(self.browser.find_element(By.NAME, "client")).select_by_visible_text(customer.name)
        self.fill("number", "E2E-D-25")
        self.fill("title", "Оформление каталога")
        self.fill("terms", "Подготовить макет каталога")
        self.browser.execute_script("arguments[0].value = arguments[1]", self.browser.find_element(By.NAME, "start_date"), date.today().isoformat())
        self.assertIn("Выпуск окончательный", self.browser.find_element(By.TAG_NAME, "main").text)
        self.browser.find_element(By.CSS_SELECTOR, "button[value=issue]").click()
        self.wait.until(EC.element_to_be_clickable((By.LINK_TEXT, "Выставить счёт по этому договору"))).click()
        self.wait.until(EC.url_contains(reverse("invoices:create")))
        self.assertEqual(Select(self.browser.find_element(By.NAME, "client")).first_selected_option.text, customer.name)
        self.assertIn("E2E-D-25", Select(self.browser.find_element(By.NAME, "contract")).first_selected_option.text)
        self.fill("number", "E2E-25")
        Select(self.browser.find_element(By.NAME, "currency")).select_by_value("EUR")
        today = date.today()
        due = today + timedelta(days=14)
        for field, value in (("issue_date", today), ("due_date", due)):
            # Native date controls display different segment orders across operating systems.
            self.browser.execute_script(
                "arguments[0].value = arguments[1]", self.browser.find_element(By.NAME, field), value.isoformat(),
            )
        self.fill("items-0-description", "Макет каталога")
        self.fill("items-0-quantity", "1.250")
        self.fill("items-0-unit_price", "80.40")
        self.assertIn("Выпуск окончательный", self.browser.find_element(By.TAG_NAME, "main").text)
        self.browser.find_element(By.CSS_SELECTOR, "button[value=issue]").click()
        self.wait.until(EC.text_to_be_present_in_element((By.TAG_NAME, "h1"), "E2E-25"))
        self.wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, ".page-heading .status"), "Выставлен"))

        with self.download("pdf").open("rb") as stream:
            pdf = " ".join(page.extract_text() for page in PdfReader(stream).pages)
        pdf_text = "".join(pdf.split())
        with self.download("docx").open("rb") as stream:
            word = Document(stream)
        paragraphs = " ".join(paragraph.text for paragraph in word.paragraphs)
        for value in ("E2E-25", "E2E-D-25", "Студия Ирины", customer.name, due.isoformat(), "Итого: 100.50 EUR"):
            with self.subTest(value=value):
                self.assertIn("".join(value.split()), pdf_text)
                self.assertIn(value, paragraphs)
        row = ["1", "Макет каталога", "1.250", "80.40", "100.50"]
        self.assertEqual([cell.text for cell in word.tables[0].rows[1].cells], row)
        for value in row[1:]:
            self.assertIn("".join(value.split()), pdf_text)

        self.browser.find_element(By.XPATH, "//button[normalize-space()='Отметить полную оплату']").click()
        self.wait.until(EC.text_to_be_present_in_element((By.CSS_SELECTOR, ".page-heading .status"), "Оплачен"))
