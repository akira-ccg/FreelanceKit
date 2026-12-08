from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0002_version_owner_keys"),
        ("invoices", "0003_final_issue_status"),
    ]

    operations = [
        migrations.RunSQL(
            """
            CREATE FUNCTION fk_require_issued_contract() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF TG_OP = 'UPDATE' AND NEW.contract_id IS NOT DISTINCT FROM OLD.contract_id THEN
                    RETURN NEW;
                END IF;
                IF NOT EXISTS (SELECT 1 FROM documents_documentversion WHERE contract_id = NEW.contract_id) THEN
                    RAISE EXCEPTION 'An invoice requires an issued contract' USING ERRCODE = '23514',
                        CONSTRAINT = 'invoice_requires_issued_contract';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER invoice_requires_issued_contract BEFORE INSERT OR UPDATE OF contract_id
                ON invoices_invoice FOR EACH ROW EXECUTE FUNCTION fk_require_issued_contract();

            CREATE FUNCTION fk_one_final_release() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF NEW.contract_id IS NOT NULL THEN
                    PERFORM id FROM contracts_contract WHERE id = NEW.contract_id FOR UPDATE;
                ELSE
                    PERFORM id FROM invoices_invoice WHERE id = NEW.invoice_id FOR UPDATE;
                END IF;
                IF EXISTS (SELECT 1 FROM documents_documentversion
                           WHERE contract_id = NEW.contract_id OR invoice_id = NEW.invoice_id) THEN
                    RAISE EXCEPTION 'Document already issued' USING ERRCODE = '23505',
                        CONSTRAINT = 'one_final_release_per_source';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER one_final_release BEFORE INSERT ON documents_documentversion
                FOR EACH ROW EXECUTE FUNCTION fk_one_final_release();

            CREATE FUNCTION fk_freeze_document_content() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE issued boolean;
            BEGIN
                IF TG_TABLE_NAME = 'contracts_contract' THEN
                    SELECT EXISTS (SELECT 1 FROM documents_documentversion WHERE contract_id = OLD.id) INTO issued;
                ELSE
                    SELECT EXISTS (SELECT 1 FROM documents_documentversion WHERE invoice_id = OLD.id) INTO issued;
                END IF;
                IF issued AND (NEW.status = 'unissued' OR
                    (to_jsonb(NEW) - ARRAY['status','paid_at','updated_at']) IS DISTINCT FROM
                    (to_jsonb(OLD) - ARRAY['status','paid_at','updated_at'])) THEN
                    RAISE EXCEPTION 'Issued document content is final' USING ERRCODE = '23514',
                        CONSTRAINT = 'issued_document_read_only';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER contract_content_final BEFORE UPDATE ON contracts_contract
                FOR EACH ROW EXECUTE FUNCTION fk_freeze_document_content();
            CREATE TRIGGER invoice_content_final BEFORE UPDATE ON invoices_invoice
                FOR EACH ROW EXECUTE FUNCTION fk_freeze_document_content();

            CREATE FUNCTION fk_freeze_invoice_items() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE old_invoice bigint; new_invoice bigint;
            BEGIN
                IF TG_OP <> 'INSERT' THEN old_invoice := OLD.invoice_id; END IF;
                IF TG_OP <> 'DELETE' THEN new_invoice := NEW.invoice_id; END IF;
                PERFORM id FROM invoices_invoice WHERE id IN (old_invoice, new_invoice) ORDER BY id FOR UPDATE;
                IF EXISTS (SELECT 1 FROM documents_documentversion WHERE invoice_id IN (old_invoice, new_invoice)) THEN
                    RAISE EXCEPTION 'Issued invoice items are final' USING ERRCODE = '23514',
                        CONSTRAINT = 'issued_invoice_items_read_only';
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER invoice_items_final BEFORE INSERT OR UPDATE OR DELETE ON invoices_invoiceitem
                FOR EACH ROW EXECUTE FUNCTION fk_freeze_invoice_items();
            """,
            """
            DROP TRIGGER invoice_items_final ON invoices_invoiceitem;
            DROP FUNCTION fk_freeze_invoice_items();
            DROP TRIGGER invoice_content_final ON invoices_invoice;
            DROP TRIGGER contract_content_final ON contracts_contract;
            DROP FUNCTION fk_freeze_document_content();
            DROP TRIGGER one_final_release ON documents_documentversion;
            DROP FUNCTION fk_one_final_release();
            DROP TRIGGER invoice_requires_issued_contract ON invoices_invoice;
            DROP FUNCTION fk_require_issued_contract();
            """,
        )
    ]
