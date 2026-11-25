from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST, require_safe

from contracts.models import Contract
from invoices.models import Invoice
from .forms import ReleaseForm
from .models import DocumentFile
from .services import release_version
from .storage import checked_file


@login_required
@require_POST
def release(request, kind, pk):
    model = Contract if kind == "contract" else Invoice
    get_object_or_404(model.objects.filter(owner=request.user), pk=pk)
    form = ReleaseForm(request.POST)
    if form.is_valid():
        try:
            version = release_version(owner=request.user, kind=kind, pk=pk, request_key=form.cleaned_data["request_key"])
        except ValidationError as error:
            messages.error(request, " ".join(error.messages))
        else:
            messages.success(request, f"Версия {version.number}: PDF и DOCX готовы.")
    else:
        messages.error(request, " ".join(message for errors in form.errors.values() for message in errors))
    return redirect(f"{'contracts' if kind == 'contract' else 'invoices'}:detail", pk=pk)


@login_required
@require_safe
def download(request, pk):
    file = get_object_or_404(DocumentFile.objects.select_related("version", "version__contract", "version__invoice").filter(version__owner=request.user), pk=pk)
    version = file.version
    source = version.contract if version.contract_id else version.invoice
    if source.owner_id != request.user.pk:
        raise Http404
    try:
        path = checked_file(file)
        stream = path.open("rb")
    except (ValidationError, OSError):
        raise Http404("Файл документа недоступен.") from None
    kind = "contract" if version.contract_id else "invoice"
    mime = "application/pdf" if file.format == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    response = FileResponse(stream, as_attachment=True, filename=f"{kind}-{source.pk}-v{version.number}.{file.format}", content_type=mime)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
