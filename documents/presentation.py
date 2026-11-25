"""Shared print presentation; immutable snapshots retain their original values."""
from copy import deepcopy
from datetime import date
import re


MONTHS = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)


def display_date(value):
    parsed = date.fromisoformat(value)
    return f"{parsed.day} {MONTHS[parsed.month - 1]} {parsed.year} г."


def document_context(snapshot):
    """Both exporters receive the same values without changing the snapshot."""
    result = deepcopy(snapshot)
    if result["kind"] != "contract":
        return result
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
    for section in sections:
        section["keep_together"] = sum(len(p) for p in section["paragraphs"]) < 600
    result["sections"] = sections
    result["requisites_heading"] = f"{highest + 1} Реквизиты и подписи сторон"
    rows = [{
        "label": "Имя или наименование",
        "performer": snapshot["performer"]["name"],
        "client": snapshot["client"].get("company") or snapshot["client"]["name"],
    }]
    if snapshot["client"].get("company"):
        rows[0]["client"] += "\nКонтактное лицо: " + snapshot["client"]["name"]
    for field, label in (
        ("address", "Адрес"), ("document_details", "Реквизиты"),
        ("phone", "Телефон"), ("email", "Электронная почта"),
    ):
        performer = snapshot["performer"].get(field) or ""
        client = snapshot["client"].get(field) or ""
        if performer or client:
            rows.append({"label": label, "performer": performer or "Не указано", "client": client or "Не указано"})
    for row in rows:
        row["keep_together"] = (
            max(len(row[side]) for side in ("performer", "client")) < 800
            and max(row[side].count("\n") for side in ("performer", "client")) < 12
        )
    result["requisite_rows"] = rows
    return result
