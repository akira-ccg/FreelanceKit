from django.urls import path

from . import views
from .models import Invoice

app_name = "invoices"
urlpatterns = [
    path("", views.invoice_list, name="list"),
    path("new/", views.invoice_create, name="create"),
    path("<int:pk>/", views.invoice_detail, name="detail"),
    path("<int:pk>/edit/", views.invoice_edit, name="edit"),
    path("<int:pk>/delete/", views.invoice_delete, name="delete"),
    path("<int:pk>/issue/", views.invoice_transition, {"target": Invoice.Status.ISSUED}, name="issue"),
    path("<int:pk>/pay/", views.invoice_transition, {"target": Invoice.Status.PAID}, name="pay"),
    path("<int:pk>/cancel/", views.invoice_transition, {"target": Invoice.Status.CANCELLED}, name="cancel"),
]
