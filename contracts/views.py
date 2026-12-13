from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from client.models import Client
from documents.forms import ReleaseForm
from documents.services import release_version
from .forms import ContractFilterForm, ContractForm
from .models import Contract
from .services import allowed_transitions, delete_unissued_contract, transition_contract, update_unissued_contract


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
    def save_source():
        if contract is not None:
            return update_unissued_contract(owner=request.user, pk=contract.pk, data=form.cleaned_data)
        instance = form.save(commit=False)
        instance.client = get_object_or_404(Client.objects.select_for_update(), pk=instance.client_id, owner=request.user)
        if instance.client.is_archived:
            raise ValidationError({"client": "Выберите своего активного клиента."})
        instance.save()
        return instance

    try:
        version = release_version(owner=request.user, kind="contract", pk=contract.pk if contract else None,
                                  source_number=form.cleaned_data["number"], request_key=form.cleaned_data["request_key"],
                                  save_source=save_source)
    except ValidationError as error:
        form.add_error(None, error)
        return None
    messages.success(request, "Договор выпущен. PDF и DOCX готовы.")
    return version.contract


@login_required
@require_http_methods(["GET", "POST"])
def contract_create(request):
    form = ContractForm(
        request.POST if request.method == "POST" else None, user=request.user,
        initial={"client": request.GET.get("client")} if request.method == "GET" else None,
    )
    if request.method == "POST" and form.is_valid():
        contract = _save_form(request, form)
        if contract:
            return redirect("contracts:detail", pk=contract.pk)
    return render(request, "contracts/contract_form.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def contract_edit(request, pk):
    contract = _own_contract(request, pk)
    if contract.status != Contract.Status.UNISSUED or contract.document_versions.exists():
        messages.error(request, "После выпуска редактирование договора недоступно.")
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
    if contract.status != Contract.Status.UNISSUED or contract.document_versions.exists():
        messages.error(request, "Удалить можно только невыпущенный договор.")
        return redirect("contracts:detail", pk=pk)
    if request.method == "POST":
        try:
            delete_unissued_contract(owner=request.user, pk=pk)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
            return redirect("contracts:detail", pk=pk)
        messages.success(request, "Невыпущенный договор удалён.")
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
