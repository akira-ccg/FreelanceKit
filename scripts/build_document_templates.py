"""Rebuild the trusted DOCX templates after changing their layout or variables.

Runtime export fills these actual DOCX files with docxtpl. This script is only a
template authoring tool; increment TEMPLATE_VERSIONS[kind] when changing templates.
"""
from pathlib import Path
import argparse
from zipfile import ZipFile
from lxml import etree

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


OUTPUT = Path(__file__).resolve().parent.parent / "documents/templates/documents/docx"


def paragraph(doc, text, style=None):
    return doc.add_paragraph(text, style)


def optional(doc, expression, label):
    paragraph(doc, "{%p if " + expression + " %}")
    paragraph(doc, label + "{{ " + expression + " }}")
    paragraph(doc, "{%p endif %}")


def common():
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = section.left_margin = section.right_margin = Cm(2)
    normal = doc.styles["Normal"]
    normal.font.name, normal.font.size = "Arial", Pt(11)
    normal.font.color.rgb = RGBColor(0, 0, 0)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.widow_control = True
    for name, size in (("Title", 16), ("Heading 1", 12)):
        style = doc.styles[name]
        style.font.name, style.font.size = "Arial", Pt(size)
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.paragraph_format.keep_with_next = True
    for style in doc.styles:
        for border in style.element.findall(".//" + qn("w:pBdr")):
            border.getparent().remove(border)
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("Страница ")
    for instruction in ("PAGE", "NUMPAGES"):
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), instruction)
        footer._p.append(field)
        if instruction == "PAGE":
            footer.add_run(" из ")
    return doc


def parties(doc):
    for side, label in (("performer", "Исполнитель"), ("client", "Заказчик")):
        paragraph(doc, label, "Heading 1")
        paragraph(doc, "{{ d." + side + ".name }}")
        if side == "client":
            optional(doc, "d.client.company", "Компания: ")
        for field, title in (("email", "Email: "), ("phone", "Телефон: "), ("address", "Адрес: "), ("document_details", "Реквизиты: ")):
            optional(doc, f"d.{side}.{field}", title)


def contract():
    # The approved reference controls layout. Preserve all other ZIP payloads.
    reference = OUTPUT.parents[3] / "proposals" / "contract-formal-v2" / "contract.docx"
    with ZipFile(reference) as source, ZipFile(OUTPUT / "contract.docx", "w") as target:
        for info in source.infolist():
            content = source.read(info)
            if info.filename.startswith("word/header") and info.filename.endswith(".xml"):
                root = etree.fromstring(content)
                for node in root.iter(qn("w:t")):
                    if node.text == "{% if d.preview %}МАКЕТ ДЛЯ СОГЛАСОВАНИЯ. ДАННЫЕ УСЛОВНЫЕ{% endif %}":
                        node.text = ""
                content = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            elif info.filename == "docProps/core.xml":
                root = etree.fromstring(content)
                root.find("{http://purl.org/dc/elements/1.1/}title").text = "Форма договора FreelanceKit"
                content = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            elif info.filename == "word/settings.xml":
                root = etree.fromstring(content)
                update = root.find(qn("w:updateFields"))
                if update is None:
                    update = etree.SubElement(root, qn("w:updateFields"))
                update.set(qn("w:val"), "true")
                content = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            target.writestr(info, content)


def invoice():
    doc = common()
    paragraph(doc, "Счёт № {{ d.number }}", "Title")
    paragraph(doc, "Дата выставления: {{ d.issue_date }}")
    paragraph(doc, "Срок оплаты: {{ d.due_date }}")
    paragraph(doc, "Договор: {{ d.contract_number or 'Без договора' }}")
    parties(doc)
    paragraph(doc, "Услуги", "Heading 1")
    table = doc.add_table(rows=4, cols=5)
    table.style = "Table Grid"
    table.autofit = False
    widths = [1, 6.8, 2.7, 3.2, 3.3]
    for column, width in zip(table.columns, widths):
        column.width = Cm(width)
    for row in table.rows:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for cell, width in zip(row.cells, widths):
            cell.width = Cm(width)
    labels = ["№", "Описание услуги", "Количество", "Цена, {{ d.currency }}", "Сумма, {{ d.currency }}"]
    for cell, label in zip(table.rows[0].cells, labels):
        run = cell.paragraphs[0].add_run(label)
        run.bold = True
        run.font.size = Pt(10)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    table.rows[1].cells[0].text = "{%tr for item in d['items'] %}"
    for cell, field in zip(table.rows[2].cells, ("index", "description", "quantity", "unit_price", "amount")):
        cell.text = "{{ item." + field + " }}"
    table.rows[3].cells[0].text = "{%tr endfor %}"
    for row in table.rows:
        for index, cell in enumerate(row.cells):
            for p in cell.paragraphs:
                p.paragraph_format.space_after = Pt(4)
                if index >= 2:
                    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                for run in p.runs:
                    run.font.size = Pt(10)
    paragraph(doc, "Итого: {{ d.total }} {{ d.currency }}")
    paragraph(doc, "Версия документа: {{ d.version_number }}")
    doc.save(OUTPUT / "invoice.docx")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--kind", choices=("contract", "invoice", "all"), default="all")
    args = parser.parse_args()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if args.kind in ("contract", "all"):
        contract()
    if args.kind in ("invoice", "all"):
        invoice()
