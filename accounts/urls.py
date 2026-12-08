from django.contrib.auth.views import LoginView, LogoutView
from django.urls import path
from . import views



app_name = "accounts"

urlpatterns = [
    path("register/", views.register, name="register"),
    path("profile/", views.profile_detail, name="profile"),
    path("profile/edit/", views.profile_edit, name="profile_edit"),
    path("login/",
    LoginView.as_view(template_name="accounts/login.html"),
    name="login",
         ),
    path("logout/", LogoutView.as_view(), name="logout"),
]
