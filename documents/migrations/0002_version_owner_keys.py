from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0001_initial"),
        ("invoices", "0002_ownership_keys"),
    ]

    operations = [
        migrations.RunSQL(
            """ALTER TABLE documents_documentversion ADD CONSTRAINT version_contract_owner_fk
               FOREIGN KEY (contract_id, owner_id) REFERENCES contracts_contract (id, owner_id)
               DEFERRABLE INITIALLY DEFERRED""",
            "ALTER TABLE documents_documentversion DROP CONSTRAINT version_contract_owner_fk",
        ),
        migrations.RunSQL(
            """ALTER TABLE documents_documentversion ADD CONSTRAINT version_invoice_owner_fk
               FOREIGN KEY (invoice_id, owner_id) REFERENCES invoices_invoice (id, owner_id)
               DEFERRABLE INITIALLY DEFERRED""",
            "ALTER TABLE documents_documentversion DROP CONSTRAINT version_invoice_owner_fk",
        ),
    ]
