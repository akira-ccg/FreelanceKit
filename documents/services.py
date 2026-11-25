import hashlib
import logging
import os
from pathlib import Path
import shutil
import tempfile
from uuid import UUID, uuid4
from zipfile import ZipFile

from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F, Max
from django.shortcuts import get_object_or_404
from django.utils import timezone
from pypdf import PdfReader

from client.models import Client
from contracts.models import Contract
from invoices.models import Invoice
from .exporters.docx import export_docx
from .exporters.pdf import export_pdf
from .models import DocumentFile, DocumentVersion
from .snapshots import TEMPLATE_VERSIONS, prepare_snapshot
from .storage import ensure_complete, private_root, storage_lock


logger = logging.getLogger(__name__)


def _validate_exports(directory):
    pdf = directory / "document.pdf"
    if not pdf.read_bytes().startswith(b"%PDF-") or not PdfReader(pdf).pages:
        raise ValueError("Invalid PDF")
    with ZipFile(directory / "document.docx") as archive:
        if archive.testzip() or "word/document.xml" not in archive.namelist():
            raise ValueError("Invalid DOCX")
    from docx import Document
    Document(directory / "document.docx")


def release_version(*, owner, kind, pk, request_key, issue_only=False):
    try:
        with storage_lock():
            return _release_version(owner=owner, kind=kind, pk=pk, request_key=request_key, issue_only=issue_only)
    except OSError as error:
        logger.exception("Private document storage unavailable")
        raise ValidationError("Приватное хранилище недоступно. Выпуск отменён; обратитесь к администратору.") from error


def _release_version(*, owner, kind, pk, request_key, issue_only=False):
    """Synchronous release. The database exposes a version only with both files.

    A durable outer transaction owns the commit; cleanup therefore also handles
    commit failures. A process crash can leave unreferenced directories, reclaimed
    by cleanup_document_files after a grace period. Files referenced by the DB are
    never removed by that command.
    """
    if kind not in ("contract", "invoice"):
        raise ValidationError("Неизвестный тип документа.")
    try:
        key = UUID(str(request_key))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError("Некорректный ключ выпуска. Обновите карточку документа.") from None
    model = Contract if kind == "contract" else Invoice
    final_directory = None
    try:
        with transaction.atomic(durable=True):
            # First operation is a write: acquire SQLite's writer lock before any
            # reads. PostgreSQL also locks the source row. No MAX+1 race or stale
            # SQLite read transaction upgrading to a writer.
            if not model.objects.filter(pk=pk, owner=owner).update(updated_at=F("updated_at")):
                get_object_or_404(model.objects.filter(owner=owner), pk=pk)
            source = model.objects.select_for_update().get(pk=pk, owner=owner)
            previous = DocumentVersion.objects.filter(owner=owner, request_key=key).first()
            if previous:
                if getattr(previous, f"{kind}_id") != pk:
                    raise ValidationError("Ключ выпуска уже использован для другого документа.")
                return ensure_complete(previous)
            if issue_only and source.status != Invoice.Status.DRAFT:
                raise ValidationError("Этот переход статуса счёта запрещён.")
            source.client = get_object_or_404(Client.objects.select_for_update().filter(owner=owner), pk=source.client_id)
            if kind == "invoice" and source.contract_id:
                source.contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner, client_id=source.client_id), pk=source.contract_id)
            snapshot = prepare_snapshot(source, kind)
            versions = DocumentVersion.objects.filter(**{kind: source})
            number = (versions.aggregate(last=Max("number"))["last"] or 0) + 1
            snapshot["version_number"] = number
            root = private_root()
            staging = root / ".tmp"
            staging.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="release-", dir=staging) as temp:
                directory = Path(temp)
                try:
                    export_pdf(snapshot, directory / "document.pdf")
                    export_docx(snapshot, directory / "document.docx")
                    _validate_exports(directory)
                    for name in ("document.pdf", "document.docx"):
                        with (directory / name).open("r+b") as output:
                            os.fsync(output.fileno())
                except Exception as error:
                    logger.exception("Document export failed")
                    raise ValidationError("Не удалось сформировать PDF и DOCX. Выпуск отменён; повторите запрос после устранения ошибки.") from error
                # Unique destination; no file is ever overwritten in place.
                relative = Path(str(owner.pk)) / str(uuid4())
                destination = root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.replace(directory, destination)
                final_directory = destination
                version = DocumentVersion(owner=owner, number=number, snapshot=snapshot, template_version=TEMPLATE_VERSIONS[kind], request_key=key, **{kind: source})
                version.full_clean()
                version.save()
                for format_name in ("pdf", "docx"):
                    filename = f"document.{format_name}"
                    data = (destination / filename).read_bytes()
                    file = DocumentFile(version=version, format=format_name, private_path=(relative / filename).as_posix(), size=len(data), sha256=hashlib.sha256(data).hexdigest())
                    file.full_clean()
                    file.save()
                if kind == "invoice" and source.status == Invoice.Status.DRAFT:
                    Invoice.objects.filter(pk=pk, owner=owner, status=Invoice.Status.DRAFT).update(status=Invoice.Status.ISSUED, updated_at=timezone.now())
        return version
    except BaseException as error:
        if final_directory is not None:
            # A commit can succeed before its acknowledgement/callback fails.
            # Never compensate by deleting files which the DB already references.
            try:
                referenced = DocumentFile.objects.filter(private_path__startswith=relative.as_posix() + "/").exists()
            except DatabaseError:
                referenced = None
                logger.exception("Could not verify document commit; files retained for audit")
            if referenced is False:
                try:
                    shutil.rmtree(final_directory)
                except OSError:
                    # Cleanup reclaims the orphan after permissions recover.
                    logger.exception("Could not remove orphan document directory")
            elif referenced is True:
                logger.exception("Document committed but acknowledgement failed")
                raise ValidationError("Готовая версия сохранена, но не удалось подтвердить результат. Повторите тот же запрос или откройте карточку.") from error
        # WeasyPrint's fatal fetch error intentionally inherits BaseException.
        if error.__class__.__name__ == "FatalURLFetchingError":
            raise ValidationError("Загрузка внешних ресурсов запрещена. Выпуск отменён.") from error
        if isinstance(error, (DatabaseError, OSError)):
            logger.exception("Document storage failed")
            raise ValidationError("Хранилище временно занято. Выпуск отменён; повторите тот же запрос.") from error
        raise
