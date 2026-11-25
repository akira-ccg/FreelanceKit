from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class ImmutableQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValidationError("Выпущенное содержимое изменять запрещено.")

    def delete(self):
        raise ValidationError("Выпущенное содержимое удалять запрещено.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise ValidationError("Выпущенное содержимое изменять запрещено.")

    def bulk_create(self, objs, batch_size=None, ignore_conflicts=False, update_conflicts=False, update_fields=None, unique_fields=None):
        if update_conflicts:
            raise ValidationError("Выпущенное содержимое изменять запрещено.")
        return super().bulk_create(objs, batch_size=batch_size, ignore_conflicts=ignore_conflicts, update_conflicts=False, update_fields=update_fields, unique_fields=unique_fields)


class ImmutableModel(models.Model):
    objects = ImmutableQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Выпущенное содержимое изменять запрещено.")
        kwargs["force_insert"] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Выпущенное содержимое удалять запрещено.")


class DocumentVersion(ImmutableModel):
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="document_versions")
    contract = models.ForeignKey("contracts.Contract", on_delete=models.PROTECT, related_name="document_versions", null=True, blank=True)
    invoice = models.ForeignKey("invoices.Invoice", on_delete=models.PROTECT, related_name="document_versions", null=True, blank=True)
    number = models.PositiveIntegerField("Номер версии")
    snapshot = models.JSONField("Снимок данных")
    template_version = models.CharField("Версия шаблонов", max_length=30)
    request_key = models.UUIDField("Ключ запроса")
    created_at = models.DateTimeField("Создана", auto_now_add=True)

    class Meta:
        ordering = ("-number",)
        constraints = [
            models.CheckConstraint(condition=(models.Q(contract__isnull=False, invoice__isnull=True) | models.Q(contract__isnull=True, invoice__isnull=False)), name="document_exactly_one_source"),
            models.CheckConstraint(condition=models.Q(number__gte=1), name="document_positive_version"),
            models.UniqueConstraint(fields=("contract", "number"), name="document_contract_version_unique"),
            models.UniqueConstraint(fields=("invoice", "number"), name="document_invoice_version_unique"),
            models.UniqueConstraint(fields=("owner", "request_key"), name="document_owner_request_unique"),
        ]

    def clean(self):
        super().clean()
        if bool(self.contract_id) == bool(self.invoice_id):
            raise ValidationError("Версия должна относиться ровно к одному договору или счёту.")
        source = self.contract if self.contract_id else self.invoice
        if source.owner_id != self.owner_id:
            raise ValidationError("Источник должен принадлежать владельцу версии.")


class DocumentFile(ImmutableModel):
    class Format(models.TextChoices):
        PDF = "pdf", "PDF"
        DOCX = "docx", "DOCX"

    version = models.ForeignKey(DocumentVersion, on_delete=models.PROTECT, related_name="files")
    format = models.CharField("Формат", max_length=4, choices=Format.choices)
    private_path = models.CharField("Приватный путь", max_length=250)
    sha256 = models.CharField("SHA-256", max_length=64)
    size = models.PositiveBigIntegerField("Размер")
    created_at = models.DateTimeField("Создан", auto_now_add=True)

    class Meta:
        ordering = ("format",)
        constraints = [
            models.UniqueConstraint(fields=("version", "format"), name="document_one_file_per_format"),
            models.UniqueConstraint(fields=("private_path",), name="document_private_path_unique"),
            models.CheckConstraint(condition=models.Q(format__in=["pdf", "docx"]), name="document_file_format_valid"),
            models.CheckConstraint(condition=models.Q(size__gt=0), name="document_file_not_empty"),
        ]
