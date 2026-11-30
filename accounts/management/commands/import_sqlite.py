from itertools import zip_longest
from pathlib import Path

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.core.management.color import no_style
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder


class Command(BaseCommand):
    help = "Переносит данные SQLite в пустую базу PostgreSQL."

    def add_arguments(self, parser):
        parser.add_argument("source", type=Path, help="Путь к резервной копии SQLite.")

    def handle(self, *, source, **options):
        if not source.is_file():
            raise CommandError(f"Файл SQLite не найден: {source}")

        target = connections[DEFAULT_DB_ALIAS]
        if target.vendor != "postgresql":
            raise CommandError("Целевая база проекта должна использовать PostgreSQL.")

        alias = "sqlite_import_source"
        connections.databases[alias] = {
            **target.settings_dict,
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": source.resolve().as_uri() + "?mode=ro",
            "USER": "",
            "PASSWORD": "",
            "HOST": "",
            "PORT": "",
            "OPTIONS": {"uri": True},
        }
        source_db = connections[alias]
        try:
            with transaction.atomic(using=alias), transaction.atomic(durable=True):
                counts = self.copy_database(source_db, target)
        finally:
            source_db.close()
            del connections[alias]
            del connections.databases[alias]

        for table, count in counts.items():
            self.stdout.write(f"{table}: {count}")
        self.stdout.write(self.style.SUCCESS("Перенос завершён. Данные сверены с SQLite."))

    def copy_database(self, source, target):
        if target.introspection.table_names():
            raise CommandError("Целевая база должна быть пустой. Укажите новую БД без таблиц Django.")

        source_migrations = MigrationExecutor(source)
        source_migrations.loader.check_consistent_history(source)
        if source_migrations.migration_plan(source_migrations.loader.graph.leaf_nodes()):
            raise CommandError("К исходной SQLite должны быть применены миграции этой версии проекта.")

        models = [model for model in apps.get_models(include_auto_created=True) if model._meta.can_migrate(target)]
        expected_tables = {model._meta.db_table for model in models}
        expected_tables.add(MigrationRecorder.Migration._meta.db_table)
        if set(source.introspection.table_names()) != expected_tables:
            raise CommandError("Таблицы SQLite не соответствуют моделям этой версии проекта.")

        # The executor creates the schema without post_migrate generating metadata.
        # Content types and permissions are copied with their original IDs instead.
        executor = MigrationExecutor(target)
        executor.migrate(executor.loader.graph.leaf_nodes())

        for model in models:
            objects = model._base_manager.using(source.alias).order_by("pk")
            for obj in objects.iterator():
                # Preserve stored values, including auto_now timestamps and explicit IDs.
                obj.save_base(raw=True, force_insert=True, using=target.alias)

        target.check_constraints()
        counts = {}
        for model in models:
            reads = model._base_manager.order_by("pk").values_list()
            source_rows = reads.using(source.alias).iterator()
            target_rows = reads.using(target.alias).iterator()
            count = 0
            for source_row, target_row in zip_longest(source_rows, target_rows):
                if source_row != target_row:
                    raise CommandError(f"Данные после переноса различаются в таблице {model._meta.db_table}.")
                count += 1
            counts[model._meta.db_table] = count

        with target.cursor() as cursor:
            for statement in target.ops.sequence_reset_sql(no_style(), models):
                cursor.execute(statement)
        return counts
