from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models.deletion import ProtectedError, RestrictedError
from django.shortcuts import get_object_or_404
from django.utils import timezone

from client.models import Client
from .models import Contract


ALLOWED_TRANSITIONS = {
    Contract.Status.DRAFT: (Contract.Status.ACTIVE, Contract.Status.CANCELLED),
    Contract.Status.ACTIVE: (Contract.Status.COMPLETED, Contract.Status.CANCELLED),
    Contract.Status.COMPLETED: (),
    Contract.Status.CANCELLED: (),
}


def allowed_transitions(contract):
    return ALLOWED_TRANSITIONS.get(contract.status, ())


@transaction.atomic
def transition_contract(*, owner, pk, target):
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
def update_draft(*, owner, pk, data):
    contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner), pk=pk)
    if contract.status != Contract.Status.DRAFT:
        raise ValidationError("Редактировать можно только черновик договора.")
    selected_client = get_object_or_404(Client.objects.filter(owner=owner), pk=data["client"].pk)
    if selected_client.is_archived and selected_client.pk != contract.client_id:
        raise ValidationError({"client": "Для нового назначения выберите своего активного клиента."})
    if selected_client.pk != contract.client_id and contract.invoices.exists():
        raise ValidationError({"client": "Нельзя изменить клиента договора со связанными счетами."})
    for field in ("client", "number", "title", "terms", "start_date", "end_date"):
        setattr(contract, field, data[field])
    contract.full_clean()
    changed = Contract.objects.filter(pk=pk, owner=owner, status=Contract.Status.DRAFT).update(
        **{field: getattr(contract, field) for field in ("client", "number", "title", "terms", "start_date", "end_date")},
        updated_at=timezone.now(),
    )
    if not changed:
        raise ValidationError("Договор уже не является черновиком. Обновите страницу.")
    contract.refresh_from_db()
    return contract


@transaction.atomic
def delete_draft(*, owner, pk):
    contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner), pk=pk)
    if contract.status != Contract.Status.DRAFT:
        raise ValidationError("Удалить можно только черновик договора.")
    try:
        # Invoice и DocumentVersion защищают источник через PROTECT.
        contract.delete()
    except (ProtectedError, RestrictedError):
        raise ValidationError("Удаление запрещено: с договором связаны счета или выпущенные версии.") from None
