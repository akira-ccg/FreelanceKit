from uuid import uuid4

from django import forms


class ReleaseForm(forms.Form):
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4, error_messages={"required": "Обновите карточку документа перед выпуском.", "invalid": "Некорректный ключ выпуска. Обновите карточку документа."})
