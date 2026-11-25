from pathlib import Path

from docxtpl import DocxTemplate
from ..presentation import document_context


def export_docx(snapshot, path):
    template = Path(__file__).resolve().parent.parent / "templates" / "documents" / "docx" / f"{snapshot['kind']}.docx"
    document = DocxTemplate(template)
    document.render({"d": document_context(snapshot)}, autoescape=True)
    document.save(path)
