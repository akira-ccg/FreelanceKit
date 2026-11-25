from pathlib import Path

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.simple_tag
def stylesheet_url(path):
    """Refresh cached local styles when their source file changes."""
    url = static(path)
    source = finders.find(path)
    if not source or "?" in url:
        return url
    return f"{url}?v={Path(source).stat().st_mtime_ns}"


@register.filter
def initials(name):
    return "".join(word[0].upper() for word in str(name).split()[:2])


@register.filter
def currency_symbol(code):
    return {"RUB": "₽", "USD": "$", "EUR": "€"}.get(code, code)
