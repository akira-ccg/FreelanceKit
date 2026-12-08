import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from django.conf import settings
from django.core.exceptions import ValidationError
from pypdf import PdfReader


def private_root():
    return Path(settings.PRIVATE_DOCUMENT_ROOT).resolve()


@contextmanager
def storage_lock():
    """Cross-process lock, also used by the orphan cleanup command.

    Synchronous local exports are serialized so cleanup cannot remove files from
    an in-flight database transaction. Locks are released by the OS on a crash.
    """
    root = private_root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".storage.lock").open("a+b") as stream:
        # The Windows lock can cover bytes beyond the end of an empty file.
        deadline = time.monotonic() + 30
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ValidationError("Хранилище временно занято. Повторите тот же запрос.") from None
                time.sleep(0.1)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def private_path(relative):
    path = (private_root() / relative).resolve()
    if Path(relative).is_absolute() or not path.is_relative_to(private_root()) or path == private_root():
        raise ValidationError("Некорректный путь документа.")
    return path


def checked_file(file):
    path = private_path(file.private_path)
    if not path.is_file() or path.stat().st_size != file.size:
        raise ValidationError("Файл документа отсутствует или повреждён. Обратитесь к администратору.")
    if hashlib.sha256(path.read_bytes()).hexdigest() != file.sha256:
        raise ValidationError("Файл документа отсутствует или повреждён. Обратитесь к администратору.")
    return path


def validate_exports(pdf_path, docx_path):
    try:
        with pdf_path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError("Invalid PDF signature")
            stream.seek(0)
            if not PdfReader(stream).pages:
                raise ValueError("Empty PDF")
    except Exception as error:
        raise ValidationError("Файл PDF повреждён или не содержит страниц.") from error

    try:
        with docx_path.open("rb") as stream:
            with ZipFile(stream) as archive:
                if archive.testzip() or "word/document.xml" not in archive.namelist():
                    raise ValueError("Invalid Word document package")
            stream.seek(0)
            Document(stream)
    except Exception as error:
        raise ValidationError("Файл DOCX повреждён.") from error


def ensure_complete(version, *, verify_formats=False):
    files = list(version.files.all())
    if {file.format for file in files} != {"pdf", "docx"} or len(files) != 2:
        raise ValidationError("Версия не содержит полного комплекта PDF и DOCX. Обратитесь к администратору.")
    paths = {file.format: checked_file(file) for file in files}
    if verify_formats:
        validate_exports(paths["pdf"], paths["docx"])
    return version
