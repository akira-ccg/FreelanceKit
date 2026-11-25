from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.views.decorators.http import require_http_methods, require_safe

from .forms import FreelancerProfileForm
from .models import FreelancerProfile


def csrf_failure(request, reason=""):
    return render(request, "403_csrf.html", status=403)


def _own_profile(user):
    # GET не пишет в БД. Новые пользователи могут заполнить профиль при первом POST.
    return FreelancerProfile.objects.filter(user=user).first() or FreelancerProfile(user=user)


@login_required
@require_safe
def profile_detail(request):
    return render(request, "accounts/profile_detail.html", {"profile": _own_profile(request.user)})


@login_required
@require_http_methods(["GET", "POST"])
def profile_edit(request):
    profile = _own_profile(request.user)
    form = FreelancerProfileForm(request.POST if request.method == "POST" else None, instance=profile)
    if request.method == "POST" and form.is_valid():
        profile = form.save(commit=False)
        profile.user = request.user
        profile.save()
        messages.success(request, "Профиль сохранён.")
        return redirect("accounts:profile")
    return render(request, "accounts/profile_form.html", {"form": form})
