from calendar import Calendar
from datetime import date, timedelta
from decimal import Decimal, localcontext

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_safe

from contracts.models import Contract
from invoices.models import Invoice


WEEKDAYS = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


@require_safe
def landing(request):
    today = timezone.localdate()
    monday = today - timedelta(days=today.weekday())
    sunday = monday + timedelta(days=6)
    return render(request, "dashboard/landing.html", {
        "public_page": True,
        "today": today,
        "monday": monday,
        "sunday": sunday,
        "week": [(name, monday + timedelta(days=i)) for i, name in enumerate(WEEKDAYS)],
    })


@require_safe
def example_invoice(request):
    today = timezone.localdate()
    return render(request, "dashboard/example_invoice.html", {
        "public_page": True, "issued": today - timedelta(days=7), "due": today,
    })


def _selected_date(value, today):
    try:
        selected = date.fromisoformat(value)
    except ValueError:
        return today
    # Keep adjacent months and the start/end of the grid inside date's range.
    return selected if 1 < selected.year < 9999 else today


def _calendar(invoices, selected, today, days):
    first = selected.replace(day=1)
    previous = (first - timedelta(days=1)).replace(day=1)
    following = (first + timedelta(days=32)).replace(day=1)
    day_invoices = invoices.filter(
        due_date=selected, status__in=(Invoice.Status.ISSUED, Invoice.Status.PAID),
    ).select_related("client").prefetch_related("items")
    return {
        "today": today, "selected": selected, "weekdays": WEEKDAYS,
        "days": days.values(), "previous": previous, "following": following,
        "day_invoices": day_invoices,
        "overdue": invoices.filter(
            status=Invoice.Status.ISSUED, due_date__lt=today,
        ).select_related("client").prefetch_related("items").order_by("due_date", "pk")[:3],
    }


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
    selected = _selected_date(request.GET.get("date", ""), today)
    days = {
        day: {"date": day, "count": 0, "paid": True, "totals": {}}
        for day in Calendar().itermonthdates(selected.year, selected.month)
    }
    paid = invoices.filter(
        status=Invoice.Status.PAID, due_date__range=(min(days), max(days)),
    ).values_list("due_date", flat=True)
    for day in paid:
        days[day]["count"] += 1
    # Invoice.total rounds each line before adding it. Keep the ledger and the
    # overview consistent, including fractional quantities and mixed currencies.
    with localcontext() as context:
        context.prec = 40
        for invoice in outstanding.iterator(chunk_size=200):
            amount = invoice.total
            totals[invoice.currency] = totals.get(invoice.currency, Decimal(0)) + amount
            if invoice.due_date in days:
                cell = days[invoice.due_date]
                cell["count"] += 1
                cell["paid"] = False
                sums = cell["totals"]
                sums[invoice.currency] = sums.get(invoice.currency, Decimal(0)) + amount
            outstanding_count += 1
            overdue_count += invoice.due_date < today

    return render(request, "dashboard/dashboard.html", {
        **_calendar(invoices, selected, today, days),
        "receivables": sorted(totals.items()),
        "outstanding_count": outstanding_count,
        "overdue_count": overdue_count,
        "active_clients": request.user.clients.filter(is_archived=False).count(),
        "active_contracts": request.user.contracts.filter(status=Contract.Status.ACTIVE).count(),
        "recent_invoices": invoices.select_related("client").prefetch_related("items")[:5],
    })
