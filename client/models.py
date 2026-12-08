from django.db import models
from django.conf import settings


class Client(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="clients",
    )

    name = models.CharField("Имя", max_length=200)
    email = models.EmailField("Email")
    phone = models.CharField("Телефон", max_length=30, blank=True, null=True)
    company = models.CharField("Компания", max_length=200, blank=True, null=True)
    notes = models.CharField("Заметки", max_length=200, blank=True)
    address = models.TextField("Адрес", blank=True)
    document_details = models.TextField("Реквизиты для документов", blank=True)
    is_archived = models.BooleanField("В архиве", default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ("name", "pk")
        verbose_name = "Клиент"
        verbose_name_plural = "Клиенты"
        constraints = [
            models.UniqueConstraint(fields=("id", "owner"), name="client_id_owner_key"),
        ]

    def __str__(self) -> str:
        return self.name
