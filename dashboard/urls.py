from django.urls import path

from . import views

app_name = "dashboard"

urlpatterns = [
    path("", views.dashboard, name="index"),
    path("about/", views.landing, name="landing"),
    path("about/invoice/", views.example_invoice, name="example_invoice"),
    path("dashboard/", views.dashboard),
]
