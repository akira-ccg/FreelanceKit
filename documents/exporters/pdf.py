from django.template.loader import render_to_string
from ..presentation import document_context


def export_pdf(snapshot, path):
    from weasyprint import HTML
    from weasyprint.urls import FatalURLFetchingError, URLFetcher

    class NoResources(URLFetcher):
        def fetch(self, url, headers=None):
            raise FatalURLFetchingError("Загрузка внешних ресурсов запрещена.")

    html = render_to_string(f"documents/print/{snapshot['kind']}.html", {"d": document_context(snapshot)})
    HTML(string=html, url_fetcher=NoResources()).write_pdf(path)
