from decimal import Decimal, ROUND_HALF_UP, localcontext

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils import timezone

from client.models import Client
from contracts.models import Contract


class Invoice(models.Model):
    class Status(models.TextChoices):
        UNISSUED = "unissued", "Ожидает выпуска"
        ISSUED = "issued", "Выставлен"
        PAID = "paid", "Оплачен"
        CANCELLED = "cancelled", "Отменён"

    class Currency(models.TextChoices):
        RUB = "RUB", "RUB"
        USD = "USD", "USD"
        EUR = "EUR", "EUR"

    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="invoices", verbose_name="Владелец")
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="invoices", verbose_name="Клиент")
    contract = models.ForeignKey(Contract, on_delete=models.PROTECT, related_name="invoices", verbose_name="Договор", blank=True, null=True)
    number = models.CharField("Номер", max_length=100)
    currency = models.CharField("Валюта", max_length=3, choices=Currency.choices, default=Currency.RUB)
    issue_date = models.DateField("Дата выставления")
    due_date = models.DateField("Срок оплаты")
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.ISSUED)
    paid_at = models.DateTimeField("Оплата отмечена", blank=True, null=True)
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Изменён", auto_now=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "Счёт"
        verbose_name_plural = "Счета"
        constraints = [
            models.UniqueConstraint(fields=("id", "owner"), name="invoice_id_owner_key"),
            models.UniqueConstraint(fields=("owner", "number"), name="invoice_owner_number_unique", violation_error_message="Счёт с таким номером уже существует у вас."),
            models.CheckConstraint(condition=models.Q(due_date__gte=models.F("issue_date")), name="invoice_dates_valid", violation_error_message="Срок оплаты не может быть раньше даты выставления."),
            models.CheckConstraint(condition=models.Q(status__in=["unissued", "issued", "paid", "cancelled"]), name="invoice_status_valid"),
            models.CheckConstraint(condition=models.Q(currency__in=["RUB", "USD", "EUR"]), name="invoice_currency_valid"),
            models.CheckConstraint(
                condition=(models.Q(status="paid", paid_at__isnull=False) | (~models.Q(status="paid") & models.Q(paid_at__isnull=True))),
                name="invoice_payment_timestamp_valid",
                violation_error_message="Дата отметки оплаты допускается только у оплаченного счёта и обязательна для него.",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.owner_id and self.client_id and not Client.objects.filter(pk=self.client_id, owner_id=self.owner_id).exists():
            errors["client"] = "Клиент должен принадлежать владельцу счёта."
        if self._state.adding and not self.contract_id:
            errors["contract"] = "Для нового счёта выберите выпущенный договор."
        elif self.contract_id and self.owner_id and self.client_id:
            contracts = Contract.objects.filter(pk=self.contract_id, owner_id=self.owner_id, client_id=self.client_id)
            if not contracts.exists():
                errors["contract"] = "Договор должен принадлежать вам и относиться к выбранному клиенту."
            elif self._state.adding and not contracts.filter(document_versions__isnull=False).exists():
                errors["contract"] = "Для нового счёта выберите выпущенный договор."
        if self.issue_date and self.due_date and self.due_date < self.issue_date:
            errors["due_date"] = "Срок оплаты не может быть раньше даты выставления."
        if errors:
            raise ValidationError(errors)

    @property
    def total(self):
        with localcontext() as context:
            context.prec = 40
            return sum((item.amount for item in self.items.all()), Decimal("0.00"))

    @property
    def is_overdue(self):
        return self.status == self.Status.ISSUED and self.due_date < timezone.localdate()

    def __str__(self):
        return f"Счёт {self.number}"


class InvoiceItem(models.Model):
    # Позиции составляют счёт; защищаем внешние источники через PROTECT у Invoice.
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items", verbose_name="Счёт")
    description = models.CharField("Описание услуги", max_length=500)
    quantity = models.DecimalField("Количество", max_digits=12, decimal_places=3, default=Decimal("1.000"), validators=[MinValueValidator(Decimal("0.001"))])
    unit_price = models.DecimalField("Цена за единицу", max_digits=14, decimal_places=2, default=Decimal("0.00"), validators=[MinValueValidator(Decimal("0.00"))])
    position = models.PositiveIntegerField("Порядок", default=0)

    class Meta:
        ordering = ("position", "pk")
        verbose_name = "Позиция счёта"
        verbose_name_plural = "Позиции счёта"
        constraints = [
            models.CheckConstraint(condition=models.Q(quantity__gt=0), name="invoice_item_quantity_positive", violation_error_message="Количество должно быть больше нуля."),
            models.CheckConstraint(condition=models.Q(unit_price__gte=0), name="invoice_item_price_nonnegative", violation_error_message="Цена не может быть отрицательной."),
        ]

    @property
    def amount(self):
        with localcontext() as context:
            context.prec = 40
            return (self.quantity * self.unit_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    def __str__(self):
        return self.description
