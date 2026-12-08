from decimal import Decimal, localcontext

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from contracts.models import Contract
from invoices.models import Invoice


@require_safe
def landing(request):
    return render(request, "dashboard/landing.html", {"public_page": True})


@login_required
@require_safe
def dashboard(request):
    invoices = request.user.invoices.all()
    outstanding = invoices.filter(status=Invoice.Status.ISSUED).only(
        "pk", "currency", "due_date"
    ).prefetch_related("items").order_by("pk")
    totals = {}
    outstanding_count = overdue_count = 0
    today = timezone.localdate()
    # Invoice.total rounds each line before adding it. Keep the ledger and the
    # overview consistent, including fractional quantities and mixed currencies.
    with localcontext() as context:
        context.prec = 40
        for invoice in outstanding.iterator(chunk_size=200):
            totals[invoice.currency] = totals.get(invoice.currency, Decimal(0)) + invoice.total
            outstanding_count += 1
            overdue_count += invoice.due_date < today

    return render(request, "dashboard/dashboard.html", {
        "receivables": sorted(totals.items()),
        "outstanding_count": outstanding_count,
        "overdue_count": overdue_count,
        "active_clients": request.user.clients.filter(is_archived=False).count(),
        "active_contracts": request.user.contracts.filter(status=Contract.Status.ACTIVE).count(),
        "recent_invoices": invoices.select_related("client").prefetch_related("items")[:5],
    })
