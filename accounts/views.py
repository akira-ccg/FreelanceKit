from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe
from psycopg.errors import UniqueViolation

from .forms import FreelancerProfileForm, RegistrationForm
from .models import FreelancerProfile


@sensitive_post_parameters("password1", "password2")
@never_cache
@require_http_methods(["GET", "POST"])
def register(request):
    if request.user.is_authenticated:
        return redirect("dashboard:index")

    form = RegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                user = form.save()
        except IntegrityError as error:
            # Another request may claim the username after form validation.
            cause = error.__cause__
            if not isinstance(cause, UniqueViolation) or cause.diag.constraint_name not in (
                "accounts_user_username_key", "accounts_user_username_ci_unique",
            ):
                raise
            form.add_error("username", "Это имя пользователя уже занято.")
        else:
            login(request, user)
            return redirect("dashboard:index")
    return render(request, "accounts/register.html", {"form": form})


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
        FreelancerProfile.objects.update_or_create(user=request.user, defaults=form.cleaned_data)
        messages.success(request, "Профиль сохранён.")
        return redirect("accounts:profile")
    return render(request, "accounts/profile_form.html", {"form": form})
