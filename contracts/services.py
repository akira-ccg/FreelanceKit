from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError, RestrictedError
from django.shortcuts import get_object_or_404
from django.utils import timezone
from uuid import uuid4

from client.models import Client
from .models import Contract


ALLOWED_TRANSITIONS = {
    Contract.Status.UNISSUED: (Contract.Status.ACTIVE, Contract.Status.CANCELLED),
    Contract.Status.ACTIVE: (Contract.Status.COMPLETED, Contract.Status.CANCELLED),
    Contract.Status.COMPLETED: (),
    Contract.Status.CANCELLED: (),
}


def allowed_transitions(contract):
    return ALLOWED_TRANSITIONS.get(contract.status, ())


def transition_contract(*, owner, pk, target):
    if target == Contract.Status.ACTIVE:
        from documents.services import release_version
        release_version(owner=owner, kind="contract", pk=pk, request_key=uuid4(), issue_only=True)
        return Contract.objects.get(pk=pk, owner=owner)
    return _change_status(owner, pk, target)


@transaction.atomic
def _change_status(owner, pk, target):
    contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner), pk=pk)
    if target not in allowed_transitions(contract):
        raise ValidationError("Этот переход статуса запрещён.")
    contract.full_clean()
    changed = Contract.objects.filter(pk=contract.pk, owner=owner, status=contract.status).update(
        status=target, updated_at=timezone.now(),
    )
    if not changed:
        raise ValidationError("Статус договора уже изменился. Обновите страницу.")
    contract.refresh_from_db()
    return contract


@transaction.atomic
def update_unissued_contract(*, owner, pk, data):
    contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner), pk=pk)
    if contract.status != Contract.Status.UNISSUED or contract.document_versions.exists():
        raise ValidationError("После выпуска редактирование договора недоступно.")
    selected_client = get_object_or_404(Client.objects.filter(owner=owner), pk=data["client"].pk)
    if selected_client.is_archived and selected_client.pk != contract.client_id:
        raise ValidationError({"client": "Для нового назначения выберите своего активного клиента."})
    if selected_client.pk != contract.client_id and contract.invoices.exists():
        raise ValidationError({"client": "Нельзя изменить клиента договора со связанными счетами."})
    for field in ("client", "number", "title", "terms", "start_date", "end_date"):
        setattr(contract, field, data[field])
    contract.full_clean()
    changed = Contract.objects.filter(pk=pk, owner=owner, status=Contract.Status.UNISSUED).update(
        **{field: getattr(contract, field) for field in ("client", "number", "title", "terms", "start_date", "end_date")},
        updated_at=timezone.now(),
    )
    if not changed:
        raise ValidationError("Договор уже выпущен. Обновите страницу.")
    contract.refresh_from_db()
    return contract


@transaction.atomic
def delete_unissued_contract(*, owner, pk):
    contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner), pk=pk)
    if contract.status != Contract.Status.UNISSUED or contract.document_versions.exists():
        raise ValidationError("Удалить можно только невыпущенный договор.")
    try:
        # Invoice и DocumentVersion защищают источник через PROTECT.
        contract.delete()
    except (ProtectedError, RestrictedError):
        raise ValidationError("Удаление запрещено: с договором связаны счета или выпущенные версии.") from None
