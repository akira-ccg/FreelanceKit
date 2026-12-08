from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.db.models.deletion import ProtectedError, RestrictedError
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .forms import ClientForm
from .models import Client


def _own_client(request, pk):
    return get_object_or_404(Client.objects.filter(owner=request.user), pk=pk)


@login_required
@require_safe
def client_list(request):
    archived = request.GET.get("status") == "archived"
    query = request.GET.get("q", "").strip()
    clients = Client.objects.filter(owner=request.user, is_archived=archived)
    if query:
        clients = clients.filter(Q(name__icontains=query) | Q(company__icontains=query) | Q(email__icontains=query))
    page = Paginator(clients, 20).get_page(request.GET.get("page"))
    params = {"status": "archived" if archived else "active", "q": query}
    return render(request, "client/client_list.html", {
        "page_obj": page, "query": query, "archived": archived,
        "filter_query": urlencode(params),
    })


@login_required
@require_safe
def client_detail(request, pk):
    client = _own_client(request, pk)
    contracts = client.contracts.filter(owner=request.user)
    invoices = client.invoices.filter(owner=request.user).select_related("client").prefetch_related("items")
    return render(request, "client/client_detail.html", {
        "client": client, "contracts_page": Paginator(contracts, 20).get_page(request.GET.get("contracts_page")),
        "invoices_page": Paginator(invoices, 20).get_page(request.GET.get("invoices_page")),
    })


@login_required
@require_http_methods(["GET", "POST"])
def client_create(request):
    form = ClientForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        client = form.save(commit=False)
        client.owner = request.user
        client.save()
        messages.success(request, "Клиент создан.")
        return redirect("client:detail", pk=client.pk)
    return render(request, "client/client_form.html", {"form": form})


@login_required
@require_http_methods(["GET", "POST"])
def client_edit(request, pk):
    client = _own_client(request, pk)
    form = ClientForm(request.POST if request.method == "POST" else None, instance=client)
    if request.method == "POST" and form.is_valid():
        changes = {name: form.cleaned_data[name] for name in form.changed_data}
        if not Client.objects.filter(pk=pk, owner=request.user).update(**changes, updated_at=timezone.now()):
            raise Http404
        messages.success(request, "Клиент сохранён.")
        return redirect("client:detail", pk=client.pk)
    return render(request, "client/client_form.html", {"form": form, "client": client})


@login_required
@require_http_methods(["GET", "POST"])
def client_delete(request, pk):
    client = _own_client(request, pk)
    if request.method == "POST":
        try:
            # Contract и Invoice используют PROTECT.
            with transaction.atomic():
                client.delete()
        except (ProtectedError, RestrictedError):
            messages.error(request, "Клиент связан с документами. Удаление запрещено; используйте архивирование.")
            return redirect("client:detail", pk=client.pk)
        messages.success(request, "Клиент удалён.")
        return redirect("client:list")
    return render(request, "client/client_confirm_delete.html", {"client": client})


@login_required
@require_POST
def client_archive(request, pk):
    client = _own_client(request, pk)
    client.is_archived = True
    client.save(update_fields=["is_archived", "updated_at"])
    messages.success(request, "Клиент перемещён в архив.")
    return redirect("client:detail", pk=client.pk)


@login_required
@require_POST
def client_restore(request, pk):
    client = _own_client(request, pk)
    client.is_archived = False
    client.save(update_fields=["is_archived", "updated_at"])
    messages.success(request, "Клиент восстановлен из архива.")
    return redirect("client:detail", pk=client.pk)
