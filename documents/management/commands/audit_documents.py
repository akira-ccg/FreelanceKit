from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand

from documents.models import DocumentVersion
from documents.storage import ensure_complete, storage_lock
from invoices.models import Invoice


class Command(BaseCommand):
    help = "Проверить комплекты файлов и прежние выставленные/оплаченные счета без версий. Данные не изменяет."

    def handle(self, *args, **options):
        with storage_lock():
            legacy = Invoice.objects.filter(status__in=("issued", "paid"), document_versions__isnull=True)
            self.stdout.write(f"Счета без выпущенных версий: {legacy.count()}")
            for invoice in legacy:
                self.stdout.write(f"Счёт ID={invoice.pk}, owner={invoice.owner_id}, статус={invoice.status}: требуется явный выпуск текущих данных.")
            broken = 0
            for version in DocumentVersion.objects.prefetch_related("files"):
                try:
                    ensure_complete(version)
                except (ValidationError, OSError) as error:
                    broken += 1
                    self.stdout.write(f"Версия ID={version.pk}: {error}")
            self.stdout.write(f"Неполные или повреждённые версии: {broken}")
