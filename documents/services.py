import hashlib
import logging
import os
from pathlib import Path
import shutil
import tempfile
from time import perf_counter
from uuid import UUID, uuid4

from django.core.exceptions import ValidationError
from django.db import DatabaseError, IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from client.models import Client
from config.monitoring import observe_release
from contracts.models import Contract
from invoices.models import Invoice
from .exporters.docx import export_docx
from .exporters.pdf import export_pdf
from .models import DocumentFile, DocumentVersion
from .snapshots import TEMPLATE_VERSIONS, prepare_snapshot
from .storage import ensure_complete, private_root, storage_lock, validate_exports


logger = logging.getLogger(__name__)


def release_version(*, owner, kind, request_key, pk=None, save_source=None, source_number=None, issue_only=False):
    started = perf_counter()
    outcome = "failed"
    try:
        with storage_lock():
            version, result = _release_version(owner, kind, pk, request_key, save_source, source_number, issue_only)
        outcome = result
        return version
    except OSError as error:
        logger.exception("Private document storage unavailable")
        raise ValidationError("Приватное хранилище недоступно. Выпуск отменён; обратитесь к администратору.") from error
    finally:
        observe_release(kind, outcome, perf_counter() - started)


def _release_version(owner, kind, pk, request_key, save_source, source_number, issue_only):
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
            source = None
            if pk is not None:
                source = get_object_or_404(model.objects.select_for_update().filter(owner=owner), pk=pk)
            previous = DocumentVersion.objects.filter(owner=owner, request_key=key).select_related(kind).first()
            if previous:
                original = getattr(previous, kind)
                matches = original is not None and (original.pk == pk if pk is not None else original.number == source_number)
                if not matches:
                    raise ValidationError("Ключ выпуска уже использован для другого документа.")
                return ensure_complete(previous), "replayed"
            if source is not None:
                final = source.document_versions.order_by("-number").first()
                if final:
                    return ensure_complete(final), "replayed"
                if issue_only and source.status != model.Status.UNISSUED:
                    raise ValidationError("Этот переход статуса запрещён.")
            if save_source is not None:
                source = save_source()
            if source is None:
                raise ValidationError("Не указан документ для выпуска.")
            # Both exports and invoice edits lock a contract before its client.
            if kind == "invoice" and source.contract_id:
                source.contract = get_object_or_404(Contract.objects.select_for_update().filter(owner=owner, client_id=source.client_id), pk=source.contract_id)
            if kind == "invoice" and (save_source is not None or source.status not in (Invoice.Status.ISSUED, Invoice.Status.PAID)):
                if not source.contract_id or not source.contract.document_versions.exists():
                    raise ValidationError("Для выпуска счёта выберите выпущенный договор этого клиента.")
            source.client = get_object_or_404(Client.objects.select_for_update().filter(owner=owner), pk=source.client_id)
            snapshot = prepare_snapshot(source, kind)
            snapshot["version_number"] = 1
            root = private_root()
            staging = root / ".tmp"
            staging.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="release-", dir=staging) as temp:
                directory = Path(temp)
                try:
                    export_pdf(snapshot, directory / "document.pdf")
                    export_docx(snapshot, directory / "document.docx")
                    validate_exports(directory / "document.pdf", directory / "document.docx")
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
                version = DocumentVersion(owner=owner, number=1, snapshot=snapshot, template_version=TEMPLATE_VERSIONS[kind], request_key=key, **{kind: source})
                version.full_clean()
                version.save()
                for format_name in ("pdf", "docx"):
                    filename = f"document.{format_name}"
                    data = (destination / filename).read_bytes()
                    file = DocumentFile(version=version, format=format_name, private_path=(relative / filename).as_posix(), size=len(data), sha256=hashlib.sha256(data).hexdigest())
                    file.full_clean()
                    file.save()
                if source.status == model.Status.UNISSUED:
                    status = Contract.Status.ACTIVE if kind == "contract" else Invoice.Status.ISSUED
                    model.objects.filter(pk=source.pk).update(status=status, updated_at=timezone.now())
        return version, "created"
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
        if isinstance(error, IntegrityError):
            constraint = getattr(getattr(error.__cause__, "diag", None), "constraint_name", None)
            if constraint in ("contract_owner_number_unique", "invoice_owner_number_unique"):
                noun = "Договор" if kind == "contract" else "Счёт"
                raise ValidationError({"number": f"{noun} с таким номером уже существует у вас."}) from error
        if isinstance(error, (DatabaseError, OSError)):
            logger.exception("Document storage failed")
            raise ValidationError("Хранилище временно занято. Выпуск отменён; повторите тот же запрос.") from error
        raise
