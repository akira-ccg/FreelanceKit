from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from client.models import Client


class Contract(models.Model):
    class Status(models.TextChoices):
        UNISSUED = "unissued", "Ожидает выпуска"
        ACTIVE = "active", "Активный"
        COMPLETED = "completed", "Завершённый"
        CANCELLED = "cancelled", "Отменённый"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="contracts", verbose_name="Владелец",
    )
    client = models.ForeignKey(
        Client, on_delete=models.PROTECT, related_name="contracts", verbose_name="Клиент",
    )
    number = models.CharField("Номер", max_length=100)
    title = models.CharField("Название", max_length=200)
    terms = models.TextField("Условия")
    start_date = models.DateField("Дата начала")
    end_date = models.DateField("Дата окончания", blank=True, null=True)
    status = models.CharField("Статус", max_length=20, choices=Status.choices, default=Status.ACTIVE)
    created_at = models.DateTimeField("Создан", auto_now_add=True)
    updated_at = models.DateTimeField("Изменён", auto_now=True)

    class Meta:
        ordering = ("-created_at", "-pk")
        verbose_name = "Договор"
        verbose_name_plural = "Договоры"
        constraints = [
            models.UniqueConstraint(fields=("id", "owner"), name="contract_id_owner_key"),
            models.UniqueConstraint(fields=("id", "client"), name="contract_id_client_key"),
            models.UniqueConstraint(
                fields=("owner", "number"), name="contract_owner_number_unique",
                violation_error_message="Договор с таким номером уже существует у вас.",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True) | models.Q(end_date__gte=models.F("start_date")),
                name="contract_dates_valid",
                violation_error_message="Дата окончания не может быть раньше даты начала.",
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["unissued", "active", "completed", "cancelled"]),
                name="contract_status_valid",
            ),
        ]

    def clean(self):
        super().clean()
        errors = {}
        if self.owner_id and self.client_id:
            if not Client.objects.filter(pk=self.client_id, owner_id=self.owner_id).exists():
                errors["client"] = "Клиент должен принадлежать владельцу договора."
        if self.start_date and self.end_date and self.end_date < self.start_date:
            errors["end_date"] = "Дата окончания не может быть раньше даты начала."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.number} — {self.title}"
