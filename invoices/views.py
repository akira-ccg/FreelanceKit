from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from documents.forms import ReleaseForm

from .forms import InvoiceFilterForm, InvoiceForm, InvoiceItems
from .models import Invoice
from .services import allowed_transitions, delete_invoice_draft, save_invoice_draft, transition_invoice


def _own_invoice(request, pk):
    return get_object_or_404(Invoice.objects.filter(owner=request.user).select_related("client", "contract").prefetch_related("items"), pk=pk)


@login_required
@require_safe
def invoice_list(request):
    form = InvoiceFilterForm(request.GET, user=request.user)
    invoices = Invoice.objects.filter(owner=request.user).select_related("client", "contract").prefetch_related("items")
    params = {}
    if form.is_valid():
        data = form.cleaned_data
        if data["q"]:
            invoices = invoices.filter(
                Q(number__icontains=data["q"]) | Q(client__name__icontains=data["q"]) | Q(items__description__icontains=data["q"])
            ).distinct()
            params["q"] = data["q"]
        for field in ("client", "contract", "status", "currency"):
            if data[field]:
                invoices = invoices.filter(**{field: data[field]})
                params[field] = getattr(data[field], "pk", data[field])
        if data["overdue"]:
            invoices = invoices.filter(status=Invoice.Status.ISSUED, due_date__lt=timezone.localdate())
            params["overdue"] = "on"
    else:
        invoices = invoices.none()
    return render(request, "invoices/invoice_list.html", {
        "form": form, "page_obj": Paginator(invoices, 20).get_page(request.GET.get("page")),
        "filter_query": urlencode(params),
    })


@login_required
@require_safe
def invoice_detail(request, pk):
    invoice = _own_invoice(request, pk)
    return render(request, "invoices/invoice_detail.html", {
        "invoice": invoice, "transitions": allowed_transitions(invoice),
        "release_form": ReleaseForm(),
        "versions_page": Paginator(invoice.document_versions.filter(owner=request.user).prefetch_related("files"), 20).get_page(request.GET.get("versions_page")),
        "legacy_without_documents": invoice.status in (Invoice.Status.ISSUED, Invoice.Status.PAID) and not invoice.document_versions.exists(),
    })


def _draft_form(request, invoice):
    is_post = request.method == "POST"
    data = request.POST.copy() if is_post else None
    add_row = is_post and data.get("action") == "add_row"
    if add_row:
        try:
            total = int(data.get("items-TOTAL_FORMS", ""))
        except (TypeError, ValueError):
            total = -1
        if 0 <= total < 100:
            data["items-TOTAL_FORMS"] = str(total + 1)
        elif total >= 100:
            messages.error(request, "В счёте допускается не более 100 позиций.")
    form = InvoiceForm(data, user=request.user, instance=invoice)
    formset = InvoiceItems(data, instance=invoice, prefix="items")
    if is_post and not add_row:
        valid_invoice = form.is_valid()
        valid_items = formset.is_valid()
        if valid_invoice and valid_items:
            try:
                saved = save_invoice_draft(
                    owner=request.user, pk=invoice.pk, data=form.cleaned_data,
                    items=formset.payload(), expected_item_ids=formset.original_item_ids,
                )
            except ValidationError as error:
                form.add_error(None, error)
            except IntegrityError:
                duplicates = Invoice.objects.filter(owner=request.user, number=form.cleaned_data.get("number"))
                if invoice.pk:
                    duplicates = duplicates.exclude(pk=invoice.pk)
                if duplicates.exists():
                    form.add_error("number", "Счёт с таким номером уже существует у вас.")
                else:
                    form.add_error(None, "Не удалось сохранить счёт и позиции. Изменения отменены; обновите страницу и повторите действие.")
            else:
                messages.success(request, "Черновик счёта сохранён.")
                return redirect("invoices:detail", pk=saved.pk)
    return render(request, "invoices/invoice_form.html", {"form": form, "formset": formset, "invoice": invoice})


@login_required
@require_http_methods(["GET", "POST"])
def invoice_create(request):
    return _draft_form(request, Invoice(owner=request.user))


@login_required
@require_http_methods(["GET", "POST"])
def invoice_edit(request, pk):
    invoice = _own_invoice(request, pk)
    if invoice.status != Invoice.Status.DRAFT:
        messages.error(request, "Редактировать можно только черновик счёта.")
        return redirect("invoices:detail", pk=pk)
    return _draft_form(request, invoice)


@login_required
@require_http_methods(["GET", "POST"])
def invoice_delete(request, pk):
    invoice = _own_invoice(request, pk)
    if invoice.status != Invoice.Status.DRAFT:
        messages.error(request, "Удалить можно только черновик счёта.")
        return redirect("invoices:detail", pk=pk)
    if request.method == "POST":
        try:
            delete_invoice_draft(owner=request.user, pk=pk)
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
            return redirect("invoices:detail", pk=pk)
        messages.success(request, "Черновик счёта удалён.")
        return redirect("invoices:list")
    return render(request, "invoices/invoice_confirm_delete.html", {"invoice": invoice})


@login_required
@require_POST
def invoice_transition(request, pk, target):
    get_object_or_404(Invoice.objects.filter(owner=request.user), pk=pk)
    key = None
    if target == Invoice.Status.ISSUED:
        form = ReleaseForm(request.POST)
        if not form.is_valid():
            messages.error(request, " ".join(message for errors in form.errors.values() for message in errors))
            return redirect("invoices:detail", pk=pk)
        key = form.cleaned_data["request_key"]
    try:
        transition_invoice(owner=request.user, pk=pk, target=target, request_key=key)
    except ValidationError as error:
        messages.error(request, " ".join(error.messages))
    else:
        message = "Полная оплата отмечена вручную." if target == Invoice.Status.PAID else "Статус счёта изменён."
        if target == Invoice.Status.ISSUED:
            message = "PDF и DOCX счёта готовы. Повторный запрос возвращает прежний выпуск."
        messages.success(request, message)
    return redirect("invoices:detail", pk=pk)
