from django.contrib.auth.decorators import login_required
from django.shortcuts import render


def landing(request):
    """Public page describing the product without exposing user data."""
    return render(request, "landing.html")


@login_required
def dashboard(request):
    """Private workspace for an authenticated freelancer."""
    return render(request, "dashboard/dashboard.html")
