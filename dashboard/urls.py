from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.dashboard, name="index"),
    path("about/", views.landing, name="landing"),
    path("dashboard/", views.dashboard),
]
