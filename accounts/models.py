from django.db import models
from django.contrib.auth.models import AbstractUser
from django.conf import settings

class User(AbstractUser):
    pass


class FreelancerProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="freelancer_profile", verbose_name="Пользователь",
    )
    name = models.CharField("Имя или наименование", max_length=200, blank=True)
    email = models.EmailField("Email", blank=True)
    phone = models.CharField("Телефон", max_length=30, blank=True)
    address = models.TextField("Адрес", blank=True)
    document_details = models.TextField("Реквизиты для документов", blank=True)

    class Meta:
        verbose_name = "Профиль исполнителя"
        verbose_name_plural = "Профили исполнителей"

    def __str__(self):
        return self.name or str(self.user)


