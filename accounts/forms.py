from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import FreelancerProfile, User


class RegistrationForm(UserCreationForm):
    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username",)


class FreelancerProfileForm(forms.ModelForm):
    class Meta:
        model = FreelancerProfile
        fields = ("name", "email", "phone", "address", "document_details")
