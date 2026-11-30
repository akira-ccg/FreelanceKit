from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError, RestrictedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from uuid import uuid4

from client.models import Client
from contracts.models import Contract
from .models import Invoice, InvoiceItem


ALLOWED_TRANSITIONS = {
    Invoice.Status.DRAFT: (Invoice.Status.ISSUED, Invoice.Status.CANCELLED),
    Invoice.Status.ISSUED: (Invoice.Status.PAID, Invoice.Status.CANCELLED),
    Invoice.Status.PAID: (),
    Invoice.Status.CANCELLED: (),
}
INVOICE_FIELDS = ("client", "contract", "number", "currency", "issue_date", "due_date")
ITEM_FIELDS = ("description", "quantity", "unit_price", "position")


def allowed_transitions(invoice):
    return ALLOWED_TRANSITIONS.get(invoice.status, ())


def _locked_invoice(owner, pk):
    return get_object_or_404(Invoice.objects.select_for_update().filter(owner=owner), pk=pk)


def _validate_items(invoice):
    items = list(invoice.items.all())
    if not items:
        raise ValidationError("Счёт должен содержать хотя бы одну позицию.")
    for index, item in enumerate(items, 1):
        try:
            item.full_clean()
        except ValidationError as error:
            raise ValidationError(f"Позиция {index}: {' '.join(error.messages)}") from error


@transaction.atomic
def save_invoice_draft(*, owner, data, items, pk=None, expected_item_ids=()):
    """Сохраняет полный состав позиций; не принимает owner, status и суммы от формы."""
    invoice = _locked_invoice(owner, pk) if pk else Invoice(owner=owner)
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError("Редактировать можно только черновик счёта.")
    current_ids = set(invoice.items.values_list("pk", flat=True)) if pk else set()
    if set(expected_item_ids) != current_ids:
        raise ValidationError("Состав позиций изменился. Обновите страницу.")
    if not 1 <= len(items) <= 100:
        raise ValidationError("Счёт должен содержать от 1 до 100 позиций.")
    submitted_ids = [item["id"] for item in items if item.get("id") is not None]
    if len(submitted_ids) != len(set(submitted_ids)) or not set(submitted_ids).issubset(current_ids):
        raise ValidationError("Позиции должны принадлежать редактируемому счёту.")
    # Match document releases to avoid acquiring these locks in reverse order.
    contract = data.get("contract")
    if contract:
        contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner), pk=contract.pk)
    client = get_object_or_404(Client.objects.select_for_update().filter(owner=owner), pk=data["client"].pk)
    if client.is_archived and client.pk != invoice.client_id:
        raise ValidationError({"client": "Для нового назначения выберите активного клиента."})
    if contract and contract.client_id != client.pk:
        raise ValidationError({"contract": "Договор должен относиться к выбранному клиенту."})
    for field in INVOICE_FIELDS:
        setattr(invoice, field, data[field])
    invoice.client, invoice.contract = client, contract
    invoice.full_clean()
    if pk:
        changed = Invoice.objects.filter(pk=pk, owner=owner, status=Invoice.Status.DRAFT).update(
            **{field: getattr(invoice, field) for field in INVOICE_FIELDS}, updated_at=timezone.now(),
        )
        if not changed:
            raise ValidationError("Счёт уже не является черновиком. Обновите страницу.")
    else:
        invoice.save()
    invoice.items.exclude(pk__in=submitted_ids).delete()
    for index, values in enumerate(items, 1):
        item = invoice.items.get(pk=values["id"]) if values.get("id") else InvoiceItem(invoice=invoice)
        for field in ITEM_FIELDS:
            setattr(item, field, values[field])
        try:
            item.full_clean()
        except ValidationError as error:
            raise ValidationError(f"Позиция {index}: {' '.join(error.messages)}") from error
        item.save()
    invoice.refresh_from_db()
    return invoice


def _change_status(*, owner, pk, target):
    invoice = _locked_invoice(owner, pk)
    if target == Invoice.Status.ISSUED:
        raise ValidationError("Выставление требует успешного выпуска PDF и DOCX.")
    if target not in allowed_transitions(invoice):
        raise ValidationError("Этот переход статуса счёта запрещён.")
    source = invoice.status
    _validate_items(invoice)
    invoice.status = target
    invoice.paid_at = timezone.now() if target == Invoice.Status.PAID else None
    invoice.full_clean()
    changed = Invoice.objects.filter(pk=pk, owner=owner, status=source).update(
        status=target, paid_at=invoice.paid_at, updated_at=timezone.now(),
    )
    if not changed:
        raise ValidationError("Статус счёта уже изменился. Обновите страницу.")
    invoice.refresh_from_db()
    return invoice


def issue_invoice(*, owner, pk, request_key=None):
    """Draft → issued only after a completed pair of PDF/DOCX files."""
    from documents.services import release_version
    release_version(owner=owner, kind="invoice", pk=pk, request_key=request_key or uuid4(), issue_only=True)
    return Invoice.objects.get(owner=owner, pk=pk)


def transition_invoice(*, owner, pk, target, request_key=None):
    if target == Invoice.Status.ISSUED:
        return issue_invoice(owner=owner, pk=pk, request_key=request_key)
    with transaction.atomic():
        return _change_status(owner=owner, pk=pk, target=target)


@transaction.atomic
def delete_invoice_draft(*, owner, pk):
    invoice = _locked_invoice(owner, pk)
    if invoice.status != Invoice.Status.DRAFT:
        raise ValidationError("Удалить можно только черновик счёта.")
    try:
        invoice.delete()
    except (ProtectedError, RestrictedError):
        raise ValidationError("Удаление запрещено: у счёта есть выпущенные версии.") from None
