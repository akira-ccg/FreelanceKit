from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.forms import BaseInlineFormSet, inlineformset_factory

from client.models import Client
from contracts.forms import ClientChoiceField
from contracts.models import Contract
from documents.forms import FinalDocumentForm
from .models import Invoice, InvoiceItem


class IssuedContractChoiceField(forms.ModelChoiceField):
    def label_from_instance(self, contract):
        return f"{contract} ({contract.client.name})"


class InvoiceForm(FinalDocumentForm):
    submit_actions = ("issue", "add_row")
    duplicate_number_message = "Счёт с таким номером уже существует у вас."
    client = ClientChoiceField(label="Клиент", queryset=Client.objects.none())
    contract = IssuedContractChoiceField(
        label="Выпущенный договор", queryset=Contract.objects.none(), empty_label="Выберите выпущенный договор",
        error_messages={"required": "Выберите выпущенный договор.", "invalid_choice": "Выберите свой выпущенный договор."},
    )

    class Meta:
        model = Invoice
        fields = ("client", "contract", "number", "currency", "issue_date", "due_date")
        widgets = {
            "issue_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "due_date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        }

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.instance.owner = user
        allowed = Q(is_archived=False)
        if self.instance.pk:
            allowed |= Q(pk=self.instance.client_id)
        self.fields["client"].queryset = Client.objects.filter(owner=user).filter(allowed)
        self.fields["client"].error_messages["invalid_choice"] = "Выберите своего активного клиента или сохраните текущего клиента счёта."
        self.fields["contract"].queryset = Contract.objects.filter(owner=user, document_versions__isnull=False).select_related("client").distinct()
        for field in ("issue_date", "due_date"):
            self.fields[field].input_formats = ("%Y-%m-%d", "%d.%m.%Y")

    def clean(self):
        data = super().clean()
        client, contract = data.get("client"), data.get("contract")
        if client and contract and contract.client_id != client.pk:
            self.add_error("contract", "Договор должен относиться к выбранному клиенту.")
        return data


class InvoiceItemForm(forms.ModelForm):
    position = forms.IntegerField(label="Порядок", min_value=0, required=False, initial=0)

    class Meta:
        model = InvoiceItem
        fields = ("description", "quantity", "unit_price", "position")

    def clean_position(self):
        return self.cleaned_data.get("position") or 0


class InvoiceItemFormSet(BaseInlineFormSet):
    default_error_messages = {
        "too_few_forms": "Добавьте хотя бы одну позицию.",
        "too_many_forms": "В счёте допускается не более 100 позиций.",
        "missing_management_form": "Некорректные служебные данные формы позиций. Обновите страницу.",
    }

    def add_fields(self, form, index):
        super().add_fields(form, index)
        form.fields["id"].queryset = self.get_queryset()

    def clean(self):
        # Проверяем также строки с DELETE: Django обычно пропускает их ошибки.
        management = self.management_form.cleaned_data
        initial_count = management.get("INITIAL_FORMS", 0)
        total_count = management.get("TOTAL_FORMS", 0)
        if initial_count < 0 or total_count < initial_count:
            raise ValidationError("Некорректное количество строк формы позиций. Обновите страницу.")
        existing_ids = set(self.get_queryset().values_list("pk", flat=True))
        initial_ids = []
        for index, form in enumerate(self.forms):
            raw_id = self.data.get(f"{form.prefix}-id", "")
            if index < self.initial_form_count():
                try:
                    initial_ids.append(int(raw_id))
                except (TypeError, ValueError):
                    raise ValidationError("Некорректный идентификатор позиции. Обновите страницу.") from None
            elif raw_id:
                raise ValidationError("Нельзя использовать существующую позицию как новую.")
        if len(initial_ids) != len(existing_ids) or set(initial_ids) != existing_ids:
            raise ValidationError("Состав позиций изменился или указана чужая позиция. Обновите страницу.")
        self.original_item_ids = tuple(initial_ids)
        super().clean()

    def payload(self):
        return [
            {"id": form.instance.pk, **{field: form.cleaned_data[field] for field in ("description", "quantity", "unit_price", "position")}}
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE") and form.cleaned_data.get("description")
        ]


InvoiceItems = inlineformset_factory(
    Invoice, InvoiceItem, form=InvoiceItemForm, formset=InvoiceItemFormSet,
    extra=0, min_num=1, validate_min=True, max_num=100, validate_max=True,
    absolute_max=100, can_delete=True,
)


class InvoiceFilterForm(forms.Form):
    q = forms.CharField(label="Поиск по номеру, клиенту или описанию услуги", required=False)
    client = ClientChoiceField(label="Клиент", queryset=Client.objects.none(), required=False, empty_label="Все клиенты")
    contract = forms.ModelChoiceField(label="Договор", queryset=Contract.objects.none(), required=False, empty_label="Все договоры")
    status = forms.ChoiceField(label="Статус", required=False, choices=[("", "Все статусы"), *Invoice.Status.choices])
    currency = forms.ChoiceField(label="Валюта", required=False, choices=[("", "Все валюты"), *Invoice.Currency.choices])
    overdue = forms.BooleanField(label="Только просроченные", required=False)

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["client"].queryset = Client.objects.filter(owner=user)
        self.fields["contract"].queryset = Contract.objects.filter(owner=user)
