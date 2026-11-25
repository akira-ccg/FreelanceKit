"""Build the proposed template only. Active application templates are untouched."""
from pathlib import Path

from docx import Document
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


ROOT = Path(__file__).resolve().parent


def set_font(style, size, bold=False):
    style.font.name = "Times New Roman"
    style.font.size = Pt(size)
    style.font.bold = bold
    style.font.color.rgb = RGBColor(0, 0, 0)
    fonts = style.element.get_or_add_rPr().get_or_add_rFonts()
    for key in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme", "csTheme"):
        fonts.attrib.pop(qn(f"w:{key}"), None)
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(f"w:{key}"), "Times New Roman")


def para(parent, text, style=None, align=None):
    p = parent.add_paragraph(text, style)
    if align is not None:
        p.alignment = align
    return p


def build_template():
    doc = Document()
    doc.core_properties.title = "Предлагаемая форма договора FreelanceKit"
    doc.core_properties.author = "FreelanceKit"
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = section.right_margin = Cm(2)
    section.left_margin = Cm(2.5)
    section.header_distance = section.footer_distance = Cm(1)
    for style in doc.styles:
        for border in style.element.findall(".//" + qn("w:pBdr")):
            border.getparent().remove(border)
    normal = doc.styles["Normal"]
    set_font(normal, 12)
    normal.paragraph_format.line_spacing = 1.15
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.widow_control = True
    normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    normal.paragraph_format.keep_with_next = False
    normal.paragraph_format.keep_together = False
    set_font(doc.styles["Title"], 14, True)
    title = doc.styles["Title"].paragraph_format
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.space_before, title.space_after = Pt(0), Pt(5)
    title.keep_with_next = True
    heading = doc.styles["Heading 1"]
    set_font(heading, 12, True)
    heading.paragraph_format.space_before, heading.paragraph_format.space_after = Pt(12), Pt(6)
    heading.paragraph_format.keep_with_next = True
    heading.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = header.add_run("{% if d.preview %}МАКЕТ ДЛЯ СОГЛАСОВАНИЯ. ДАННЫЕ УСЛОВНЫЕ{% endif %}")
    run.font.size = Pt(8)
    run.font.name = "Times New Roman"
    footer = section.footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    footer.add_run("Версия {{ d.version_number }}  |  Страница ")
    for field_name in ("PAGE", "NUMPAGES"):
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), field_name)
        footer._p.append(field)
        if field_name == "PAGE":
            footer.add_run(" из ")
    for run in footer.runs:
        run.font.name, run.font.size = "Times New Roman", Pt(9)
    para(doc, "ДОГОВОР № {{ d.number }}", "Title")
    subtitle = para(doc, "{{ d.title }}", align=WD_ALIGN_PARAGRAPH.CENTER)
    subtitle.paragraph_format.space_after = Pt(15)
    period = para(doc, "Период исполнения: {{ d.period }}", align=WD_ALIGN_PARAGRAPH.LEFT)
    period.paragraph_format.space_after = Pt(13)
    period.runs[0].font.size = Pt(11)
    para(doc, "Стороны договора", "Heading 1")
    intro = doc.add_paragraph()
    intro.paragraph_format.first_line_indent = Cm(0.75)
    intro.add_run("{{ d.performer.name }}").bold = True
    intro.add_run(" (Исполнитель) и ")
    intro.add_run("{{ d.client.company or d.client.name }}").bold = True
    intro.add_run(" (Заказчик) определили условия сотрудничества, изложенные ниже.")
    para(doc, "{%p for section in d.sections %}")
    para(doc, "{{ section.heading }}", "Heading 1")
    para(doc, "{%p for paragraph in section.paragraphs %}")
    para(doc, "{%p if section.keep_together and not loop.last %}")
    joined = para(doc, "{{ paragraph }}")
    joined.paragraph_format.keep_with_next = True
    joined.paragraph_format.keep_together = True
    para(doc, "{%p else %}")
    para(doc, "{{ paragraph }}")
    para(doc, "{%p endif %}")
    para(doc, "{%p endfor %}")
    para(doc, "{%p endfor %}")
    para(doc, "{{ d.requisites_heading }}", "Heading 1")
    table = doc.add_table(rows=9, cols=2)
    table.autofit = False
    for column in table.columns:
        column.width = Cm(8.25)
    borders = OxmlElement("w:tblBorders")
    for name in ("top", "left", "bottom", "right", "insideH", "insideV"):
        border = OxmlElement(f"w:{name}")
        for key, value in (("val", "single"), ("sz", "4"), ("color", "D9D9D9")):
            border.set(qn(f"w:{key}"), value)
        borders.append(border)
    properties = table._tbl.tblPr
    properties.append(borders)
    margins = OxmlElement("w:tblCellMar")
    for name, width in (("top", "100"), ("bottom", "100"), ("left", "130"), ("right", "130")):
        margin = OxmlElement(f"w:{name}")
        margin.set(qn("w:w"), width)
        margin.set(qn("w:type"), "dxa")
        margins.append(margin)
    properties.append(margins)
    for row in table.rows:
        for cell in row.cells:
            cell.width = Cm(8.25)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            for p in cell.paragraphs:
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.space_after = Pt(4)
    for cell, text in zip(table.rows[0].cells, ("ИСПОЛНИТЕЛЬ", "ЗАКАЗЧИК")):
        cell.paragraphs[0].add_run(text).bold = True
        shading = OxmlElement("w:shd")
        shading.set(qn("w:fill"), "F2F2F2")
        cell._tc.get_or_add_tcPr().append(shading)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    table.rows[1].cells[0].text = "{%tr for row in d.requisite_rows %}"
    table.rows[2].cells[0].text = "{%tr if row.keep_together %}"
    table.rows[4].cells[0].text = "{%tr else %}"
    table.rows[6].cells[0].text = "{%tr endif %}"
    table.rows[7].cells[0].text = "{%tr endfor %}"
    for row_index in (3, 5):
        for cell, side in zip(table.rows[row_index].cells, ("performer", "client")):
            p = cell.paragraphs[0]
            label = p.add_run("{{ row.label }}")
            label.font.size = Pt(9)
            label.add_break()
            value = p.add_run("{{ row." + side + " }}")
            value.font.size = Pt(11)
    table.rows[3]._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    signatures = table.rows[8]
    signatures._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    for cell in signatures.cells:
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(11)
        p.add_run("____________ / __________________ /").font.size = Pt(11)
        p = cell.add_paragraph("Подпись / расшифровка подписи")
        p.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p.paragraph_format.space_after = Pt(4)
        p.runs[0].font.size = Pt(9)
    doc.save(ROOT / "contract.docx")


if __name__ == "__main__":
    build_template()
