from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, tag
from docx import Document
from pypdf import PdfWriter

from .forms import ReleaseForm
from .presentation import document_context
from .storage import validate_exports


@tag("unit")
class DocumentUnitTests(SimpleTestCase):
    def test_release_form_keeps_one_uuid_per_form_and_accepts_it_on_retry(self):
        form = ReleaseForm()
        key = str(form["request_key"].value())
        self.assertEqual(str(form["request_key"].value()), key)
        self.assertNotEqual(str(ReleaseForm()["request_key"].value()), key)
        for _ in range(2):
            submitted = ReleaseForm({"request_key": key})
            self.assertTrue(submitted.is_valid())
            self.assertEqual(submitted.cleaned_data["request_key"], UUID(key))

    def test_invoice_presentation_preserves_nested_snapshot_and_decimal_strings(self):
        snapshot = {"kind": "invoice", "items": [{"quantity": "0.500", "amount": "0.01"}]}
        presentation = document_context(snapshot)
        self.assertEqual(presentation, snapshot)
        presentation["items"][0]["amount"] = "9.99"
        self.assertEqual(snapshot["items"], [{"quantity": "0.500", "amount": "0.01"}])

    def test_pdf_must_contain_a_page(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        pdf, docx = directory / "empty.pdf", directory / "valid.docx"
        PdfWriter().write(pdf)
        Document().save(docx)
        with self.assertRaisesMessage(ValidationError, "PDF"):
            validate_exports(pdf, docx)

    def test_docx_must_be_a_word_document_even_if_the_zip_opens(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        pdf, docx = directory / "valid.pdf", directory / "invalid.docx"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=100)
        writer.write(pdf)
        with ZipFile(docx, "w") as archive:
            archive.writestr("word/document.xml", "<document/>")
        with self.assertRaisesMessage(ValidationError, "DOCX"):
            validate_exports(pdf, docx)
