from django.urls import path
from . import views

app_name = "documents"
urlpatterns = [
    path("contracts/<int:pk>/release/", views.release, {"kind": "contract"}, name="contract_release"),
    path("invoices/<int:pk>/release/", views.release, {"kind": "invoice"}, name="invoice_release"),
    path("files/<int:pk>/", views.download, name="download"),
]
