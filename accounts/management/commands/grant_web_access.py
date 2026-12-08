import os

from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from psycopg import sql


class Command(BaseCommand):
    help = "Настраивает роль веб-приложения в базе Docker после миграций."

    @transaction.atomic
    def handle(self, *args, **options):
        password = os.environ.get("POSTGRES_APP_PASSWORD")
        if not password or password == connection.settings_dict["PASSWORD"]:
            raise CommandError("Задайте отдельный POSTGRES_APP_PASSWORD для роли freelancekit_web.")

        with connection.cursor() as cursor:
            cursor.execute("""
                SELECT rolcanlogin, rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication
                       OR rolbypassrls OR EXISTS (SELECT 1 FROM pg_auth_members WHERE member = r.oid)
                FROM pg_roles r WHERE rolname = 'freelancekit_web'
            """)
            role = cursor.fetchone()
            if role is None:
                cursor.execute("CREATE ROLE freelancekit_web LOGIN")
            elif role != (True, False):
                raise CommandError("Имя freelancekit_web занято ролью с другими полномочиями.")

            # Only send a SCRAM verifier in the SQL statement, including in query logs.
            verifier = connection.connection.pgconn.encrypt_password(
                password.encode(), b"freelancekit_web", b"scram-sha-256",
            ).decode()
            cursor.execute(sql.SQL("ALTER ROLE freelancekit_web PASSWORD {}").format(sql.Literal(verifier)))
            cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO freelancekit_web").format(
                sql.Identifier(connection.settings_dict["NAME"]),
            ))
            cursor.execute("GRANT USAGE ON SCHEMA public TO freelancekit_web")
            tables = [
                sql.Identifier("public", model._meta.db_table)
                for model in apps.get_models(include_auto_created=True)
                if model._meta.can_migrate(connection)
            ]
            cursor.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO freelancekit_web")
                .format(sql.SQL(", ").join(tables))
            )
            cursor.execute("REVOKE UPDATE, DELETE ON documents_documentfile, documents_documentversion FROM freelancekit_web")
            cursor.execute("GRANT SELECT ON django_migrations TO freelancekit_web")
            cursor.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO freelancekit_web")
