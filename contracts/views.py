from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from client.models import Client
from documents.forms import ReleaseForm
from .forms import ContractFilterForm, ContractForm
from .models import Contract
from .services import allowed_transitions, delete_draft, transition_contract, update_draft


def _own_contract(request, pk):
    return get_object_or_404(Contract.objects.filter(owner=request.user).select_related("client"), pk=pk)


@login_required
@require_safe
def contract_list(request):
    form = ContractFilterForm(request.GET, user=request.user)
    contracts = Contract.objects.filter(owner=request.user).select_related("client")
    params = {}
    if form.is_valid():
        data = form.cleaned_data
        if data["q"]:
            contracts = contracts.filter(Q(number__icontains=data["q"]) | Q(title__icontains=data["q"]))
            params["q"] = data["q"]
        if data["client"]:
            contracts = contracts.filter(client=data["client"])
            params["client"] = data["client"].pk
        if data["status"]:
            contracts = contracts.filter(status=data["status"])
            params["status"] = data["status"]
    else:
        contracts = contracts.none()
    return render(request, "contracts/contract_list.html", {
        "form": form, "page_obj": Paginator(contracts, 20).get_page(request.GET.get("page")),
        "filter_query": urlencode(params),
    })


@login_required
@require_safe
def contract_detail(request, pk):
    contract = _own_contract(request, pk)
    invoices = contract.invoices.filter(owner=request.user).select_related("client").prefetch_related("items")
    return render(request, "contracts/contract_detail.html", {
        "contract": contract, "transitions": allowed_transitions(contract),
        "invoices_page": Paginator(invoices, 20).get_page(request.GET.get("invoices_page")),
        "release_form": ReleaseForm(),
        "versions_page": Paginator(contract.document_versions.filter(owner=request.user).prefetch_related("files"), 20).get_page(request.GET.get("versions_page")),
    })


def _save_form(request, form, contract=None):
    try:
        with transaction.atomic():
            if contract is None:
                instance = form.save(commit=False)
                instance.owner = request.user
                instance.status = Contract.Status.DRAFT
                # Проверяем архив повторно на случай изменения клиента после открытия формы.
                if not Client.objects.filter(pk=instance.client_id, owner=request.user, is_archived=False).exists():
                    form.add_error("client", "Выберите своего активного клиента.")
                    return None
                instance.save()
            else:
                instance = update_draft(owner=request.user, pk=contract.pk, data=form.cleaned_data)
    except IntegrityError:
        duplicates = Contract.objects.filter(owner=request.user, number=form.cleaned_data.get("number"))
        if contract:
            duplicates = duplicates.exclude(pk=contract.pk)
        if not duplicates.exists():
            raise
        form.add_error("number", "Договор с таким номером уже существует у вас.")
        return None
    except ValidationError as error:
        form.add_error(None, error)
        return None
    messages.success(request, "Договор сохранён.")
    return instance


@login_required
@require_http_methods(["GET", "POST"])
def contract_create(request):
    form = ContractForm(request.POST if request.method == "POST" else None, user=request.user)
    if request.method == "POST" and form.is_valid():
        contract = _save_form(request, form)
        if contract:
            return redirect("contracts:detail", pk=contract.pk)
    return render(request, "contracts/contract_form.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def contract_edit(request, pk):
    contract = _own_contract(request, pk)
    if contract.status != Contract.Status.DRAFT:
        messages.error(request, "Редактировать можно только черновик договора.")
        return redirect("contracts:detail", pk=pk)
    form = ContractForm(request.POST if request.method == "POST" else None, user=request.user, instance=contract)
    if request.method == "POST" and form.is_valid():
        saved = _save_form(request, form, contract)
        if saved:
            return redirect("contracts:detail", pk=pk)
    return render(request, "contracts/contract_form.html", {"form": form, "contract": contract})


@login_required
@require_http_methods(["GET", "POST"])
def contract_delete(request, pk):
    contract = _own_contract(request, pk)
    if contract.status != Contract.Status.DRAFT:
        messages.error(request, "Удалить можно только черновик договора.")
        return redirect("contracts:detail", pk=pk)
    if request.method == "POST":
        try:
            delete_draft(owner=request.user, pk=pk)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
            return redirect("contracts:detail", pk=pk)
        messages.success(request, "Черновик договора удалён.")
        return redirect("contracts:list")
    return render(request, "contracts/contract_confirm_delete.html", {"contract": contract})


@login_required
@require_POST
def contract_transition(request, pk, target):
    try:
        transition_contract(owner=request.user, pk=pk, target=target)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        messages.success(request, "Статус договора изменён.")
    return redirect("contracts:detail", pk=pk)
