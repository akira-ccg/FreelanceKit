from accounts.models import FreelancerProfile
from django.core.exceptions import ValidationError


TEMPLATE_VERSIONS = {"contract": "2", "invoice": "1"}


def prepare_snapshot(source, kind):
    source.full_clean()
    profile = FreelancerProfile.objects.select_for_update().filter(user_id=source.owner_id).first()
    if profile is None or not profile.name.strip():
        raise ValidationError("Перед выпуском заполните имя или наименование в «Мой профиль».")
    profile.full_clean()
    client = source.client
    if client.owner_id != source.owner_id:
        raise ValidationError("Клиент должен принадлежать владельцу документа.")
    client.full_clean()
    if not source.number.strip() or not client.name.strip():
        raise ValidationError("Для выпуска нужны номер документа и имя клиента.")
    snapshot = {
        "schema_version": 1, "kind": kind, "number": source.number,
        "performer": {field: getattr(profile, field) for field in ("name", "email", "phone", "address", "document_details")},
        "client": {field: getattr(client, field) or "" for field in ("name", "company", "email", "phone", "address", "document_details")},
    }
    if kind == "contract":
        if not source.title.strip() or not source.terms.strip():
            raise ValidationError("Для выпуска договора нужны название и условия.")
        snapshot.update(title=source.title, terms=source.terms, start_date=source.start_date.isoformat(), end_date=source.end_date.isoformat() if source.end_date else "")
    else:
        items = list(source.items.all())
        if not items:
            raise ValidationError("Счёт должен содержать хотя бы одну позицию.")
        if len(items) > 100:
            raise ValidationError("В счёте допускается не более 100 позиций.")
        lines = []
        for index, item in enumerate(items, 1):
            item.full_clean()
            lines.append({"index": index, "position": item.position, "description": item.description, "quantity": format(item.quantity, ".3f"), "unit_price": format(item.unit_price, ".2f"), "amount": format(item.amount, ".2f")})
        basis = source.contract.document_versions.order_by("-number").first() if source.contract_id else None
        snapshot.update(
            issue_date=source.issue_date.isoformat(), due_date=source.due_date.isoformat(),
            contract_number=basis.snapshot.get("number", source.contract.number) if basis else (source.contract.number if source.contract_id else ""),
            contract_document_id=basis.pk if basis else None,
            currency=source.currency, items=lines, total=format(source.total, ".2f"),
        )
    # No floats or date objects: JSON preserves the exact decimal strings and ISO dates.
    return snapshot
