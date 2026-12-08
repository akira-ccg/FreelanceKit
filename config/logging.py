import json
import logging
import traceback
from contextvars import ContextVar
from datetime import datetime, timezone


current_request_id = ContextVar("request_id", default=None)


class ApplicationRecords(logging.Filter):
    def filter(self, record):
        # The middleware writes the access record without the original URL or query.
        if record.name == "django.server" and hasattr(record, "status_code"):
            return False
        if record.name == "django.request":
            return bool(record.exc_info) and getattr(record, "status_code", 500) >= 500
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record):
        if record.name.startswith("django.security."):
            message = "request_rejected"
        elif record.name in {"django.request", "django.server"}:
            message = "django_request_error"
        else:
            message = record.getMessage()
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": message,
        }
        request_id = current_request_id.get() or getattr(getattr(record, "request", None), "request_id", None)
        if request_id:
            entry["request_id"] = request_id
        for field in ("method", "view", "status_code", "duration_ms", "kind", "outcome"):
            if hasattr(record, field):
                entry[field] = getattr(record, field)
        if record.exc_info and record.exc_info[0]:
            # Driver exceptions can contain SQL values. Keep stack locations without arguments or locals.
            entry["exception_type"] = record.exc_info[0].__name__
            entry["traceback"] = [
                f"{frame.filename}:{frame.lineno} in {frame.name}"
                for frame in traceback.extract_tb(record.exc_info[2])
            ]
        return json.dumps(entry, ensure_ascii=False)
