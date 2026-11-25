from django import forms

from .models import FreelancerProfile


class FreelancerProfileForm(forms.ModelForm):
    class Meta:
        model = FreelancerProfile
        fields = ("name", "email", "phone", "address", "document_details")
