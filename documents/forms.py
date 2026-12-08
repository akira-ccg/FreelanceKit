from uuid import uuid4

from django import forms


class ReleaseForm(forms.Form):
    request_key = forms.UUIDField(widget=forms.HiddenInput, initial=uuid4, error_messages={"required": "Обновите карточку документа перед выпуском.", "invalid": "Некорректный ключ выпуска. Обновите карточку документа."})


class FinalDocumentForm(forms.ModelForm, ReleaseForm):
    submit_actions = ("issue",)

    def clean(self):
        data = super().clean()
        if self.data.get("action") not in self.submit_actions:
            self.add_error(None, "Для окончательного выпуска откройте форму и нажмите кнопку выпуска.")
        number = data.get("number")
        if number:
            existing = self._meta.model.objects.filter(owner=self.user, number=number).exclude(pk=self.instance.pk)
            key = data.get("request_key")
            if existing.exists() and not (key and existing.filter(document_versions__request_key=key).exists()):
                self.add_error("number", self.duplicate_number_message)
        return data
