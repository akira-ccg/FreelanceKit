import shutil
import time

from django.core.management.base import BaseCommand, CommandError

from documents.models import DocumentFile
from documents.storage import private_path, private_root, storage_lock


class Command(BaseCommand):
    help = "Показать бесхозные каталоги документов старше 24 часов; --delete удаляет их."

    def add_arguments(self, parser):
        parser.add_argument("--delete", action="store_true", help="Удалить найденные бесхозные каталоги.")

    def handle(self, *args, **options):
        try:
            with storage_lock():
                root = private_root()
                referenced = {private_path(path).parent for path in DocumentFile.objects.values_list("private_path", flat=True)}
                cutoff = time.time() - 24 * 60 * 60
                candidates = list((root / ".tmp").glob("release-*"))
                for owner in root.iterdir():
                    if owner.name.isdecimal() and owner.is_dir() and not owner.is_symlink():
                        candidates.extend(owner.iterdir())
                for directory in candidates:
                    resolved = directory.resolve()
                    if directory.is_symlink() or not directory.is_dir() or not resolved.is_relative_to(root) or resolved in referenced:
                        continue
                    if directory.stat().st_mtime >= cutoff:
                        continue
                    self.stdout.write(str(directory))
                    if options["delete"]:
                        shutil.rmtree(directory)
        except Exception as error:
            raise CommandError(f"Очистка не завершена: {error}") from error
