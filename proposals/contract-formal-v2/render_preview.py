"""Render approval samples, without touching the DB or active exporters."""
import argparse
from copy import deepcopy
from datetime import date
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent.parent
sys.path.insert(0, str(PROJECT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()
from django.template import Context, Engine
from docxtpl import DocxTemplate
from weasyprint import HTML
from weasyprint.urls import FatalURLFetchingError, URLFetcher


MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября", "ноября", "декабря")


def display_date(value):
    parsed = date.fromisoformat(value)
    return f"{parsed.day} {MONTHS[parsed.month - 1]} {parsed.year} г."


def presentation(snapshot, preview=True):
    """Presentation data only. Source terms and dates are never rewritten."""
    result = deepcopy(snapshot)
    result["preview"] = preview
    result["period"] = "с " + display_date(snapshot["start_date"])
    if snapshot.get("end_date"):
        result["period"] += " по " + display_date(snapshot["end_date"])
    else:
        result["period"] += "; дата окончания не указана"
    sections = []
    highest = 0
    for line in snapshot["terms"].replace("\r\n", "\n").split("\n"):
        if not line.strip():
            continue
        match = re.fullmatch(r"(\d{1,2})[.)]?\s+([^\n]{1,100})", line.strip())
        if match and "." not in match[2]:
            highest = max(highest, int(match[1]))
            sections.append({"heading": line.strip(), "paragraphs": []})
        else:
            if not sections:
                sections.append({"heading": "1 Условия договора", "paragraphs": []})
                highest = 1
            sections[-1]["paragraphs"].append(line)
    result["sections"] = sections
    for section in sections:
        section["keep_together"] = sum(len(p) for p in section["paragraphs"]) < 600
    result["requisites_heading"] = f"{highest + 1} Реквизиты и подписи сторон"
    rows = [{"label": "Имя или наименование", "performer": snapshot["performer"]["name"], "client": snapshot["client"].get("company") or snapshot["client"]["name"]}]
    if snapshot["client"].get("company"):
        rows[0]["client"] += "\nКонтактное лицо: " + snapshot["client"]["name"]
    for field, label in (("address", "Адрес"), ("document_details", "Реквизиты"), ("phone", "Телефон"), ("email", "Электронная почта")):
        performer = snapshot["performer"].get(field) or ""
        client = snapshot["client"].get(field) or ""
        if performer or client:
            rows.append({"label": label, "performer": performer or "Не указано", "client": client or "Не указано"})
    result["requisite_rows"] = rows
    for row in rows:
        row["keep_together"] = max(len(row[side]) for side in ("performer", "client")) < 800 and max(row[side].count("\n") for side in ("performer", "client")) < 12
    return result


class NoResources(URLFetcher):
    def fetch(self, url, headers=None):
        raise FatalURLFetchingError("Загрузка внешних ресурсов запрещена.")


def render(snapshot, output, stem="contract-review"):
    before = json.dumps(snapshot, sort_keys=True, ensure_ascii=False)
    data = presentation(snapshot)
    output.mkdir(parents=True, exist_ok=True)
    html = Engine(dirs=[str(ROOT)]).get_template("contract.html").render(Context({"d": data}, autoescape=True))
    HTML(string=html, url_fetcher=NoResources()).write_pdf(output / f"{stem}.pdf")
    docx = DocxTemplate(ROOT / "contract.docx")
    docx.render({"d": data}, autoescape=True)
    docx.save(output / f"{stem}.docx")
    assert json.dumps(snapshot, sort_keys=True, ensure_ascii=False) == before
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=ROOT / "demo.json")
    parser.add_argument("--output", type=Path, default=PROJECT / "output" / "contracts" / "formal-v2")
    parser.add_argument("--stem", default="contract-review")
    args = parser.parse_args()
    render(json.loads(args.input.read_text(encoding="utf-8")), args.output, args.stem)
    print(args.output / f"{args.stem}.pdf")
    print(args.output / f"{args.stem}.docx")
