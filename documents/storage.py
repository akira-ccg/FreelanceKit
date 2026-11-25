import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError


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
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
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


def ensure_complete(version):
    files = list(version.files.all())
    if {file.format for file in files} != {"pdf", "docx"} or len(files) != 2:
        raise ValidationError("Версия не содержит полного комплекта PDF и DOCX. Обратитесь к администратору.")
    for file in files:
        checked_file(file)
    return version
