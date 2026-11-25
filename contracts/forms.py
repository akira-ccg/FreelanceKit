from django import forms
from django.db.models import Q

from client.models import Client
from .models import Contract


class ClientChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return f"{obj.name} (в архиве)" if obj.is_archived else obj.name


class ContractForm(forms.ModelForm):
    client = ClientChoiceField(
        label="Клиент", queryset=Client.objects.none(),
        error_messages={"invalid_choice": "Выберите своего активного клиента."},
    )

    class Meta:
        model = Contract
        fields = ("client", "number", "title", "terms", "start_date", "end_date")
        widgets = {
            "start_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "end_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.instance.owner = user
        allowed = Q(is_archived=False)
        if self.instance.pk:
            # Архивирование не мешает просматривать и редактировать прежний черновик.
            allowed |= Q(pk=self.instance.client_id)
            self.fields["client"].error_messages["invalid_choice"] = (
                "Выберите своего активного клиента. Можно сохранить текущего архивного клиента."
            )
        self.fields["client"].queryset = Client.objects.filter(owner=user).filter(allowed)
        self.fields["start_date"].input_formats = ("%Y-%m-%d", "%d.%m.%Y")
        self.fields["end_date"].input_formats = ("%Y-%m-%d", "%d.%m.%Y")

    def clean_number(self):
        number = self.cleaned_data["number"]
        existing = Contract.objects.filter(owner=self.user, number=number)
        if self.instance.pk:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise forms.ValidationError("Договор с таким номером уже существует у вас.")
        return number


class ContractFilterForm(forms.Form):
    q = forms.CharField(label="Поиск по номеру или названию", required=False)
    client = ClientChoiceField(
        label="Клиент", queryset=Client.objects.none(), required=False, empty_label="Все клиенты",
        error_messages={"invalid_choice": "Выберите клиента из своего списка."},
    )
    status = forms.ChoiceField(label="Статус", required=False, choices=[("", "Все статусы"), *Contract.Status.choices])

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = Client.objects.filter(owner=user)
