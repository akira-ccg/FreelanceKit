import logging
from time import perf_counter
from uuid import UUID, uuid4

from django.conf import settings
from django.db import DatabaseError, connection
from django.http import HttpResponse, JsonResponse
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, ProcessCollector, generate_latest

from .logging import current_request_id


registry = CollectorRegistry()
ProcessCollector(registry=registry)
http_requests = Counter(
    "freelancekit_http_requests_total", "Completed application requests.",
    ("method", "view", "status"), registry=registry,
)
http_duration = Histogram(
    "freelancekit_http_request_duration_seconds", "Time until the application returns a response.",
    ("view",), registry=registry,
)
server_errors = Counter("freelancekit_http_server_errors_total", "Application responses with a 5xx status.", registry=registry)
database_up = Gauge("freelancekit_database_up", "Whether Django can query PostgreSQL.", registry=registry)
document_releases = Counter(
    "freelancekit_document_releases_total", "Document release attempts by result.",
    ("kind", "outcome"), registry=registry,
)
DOCUMENT_KINDS = ("contract", "invoice")
for kind in DOCUMENT_KINDS:
    for outcome in ("created", "replayed", "failed"):
        document_releases.labels(kind, outcome)

http_logger = logging.getLogger("freelancekit.http")
document_logger = logging.getLogger("freelancekit.documents")
PROBE_VIEWS = {"health-live", "health-ready", "metrics"}
HTTP_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}


def request_monitoring(get_response):
    def middleware(request):
        try:
            request_id = str(UUID(request.headers.get("X-Request-ID", "")))
        except ValueError:
            request_id = str(uuid4())
        request.request_id = request_id
        token = current_request_id.set(request_id)
        started = perf_counter()
        try:
            response = get_response(request)
            elapsed = perf_counter() - started
            response["X-Request-ID"] = request_id
            view = getattr(request.resolver_match, "view_name", None) or "unmatched"
            method = request.method if request.method in HTTP_METHODS else "OTHER"
            status = response.status_code
            if status >= 500:
                level = logging.ERROR
            elif status >= 400:
                level = logging.WARNING
            else:
                level = logging.INFO
            if view not in PROBE_VIEWS:
                http_requests.labels(method, view, str(status)).inc()
                http_duration.labels(view).observe(elapsed)
                if status >= 500:
                    server_errors.inc()
            if view not in PROBE_VIEWS or status >= 400:
                http_logger.log(level, "http_request", extra={
                    "method": method, "view": view, "status_code": status, "duration_ms": round(elapsed * 1000, 2),
                })
            return response
        finally:
            current_request_id.reset(token)
    return middleware


def observe_release(kind, outcome, elapsed):
    kind = kind if kind in DOCUMENT_KINDS else "unknown"
    document_releases.labels(kind, outcome).inc()
    document_logger.log(logging.WARNING if outcome == "failed" else logging.INFO, "document_release", extra={
        "kind": kind, "outcome": outcome, "duration_ms": round(elapsed * 1000, 2),
    })


def database_available():
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            return cursor.fetchone() == (1,)
    except DatabaseError:
        return False


@never_cache
@require_safe
def liveness(request):
    return JsonResponse({"status": "alive"})


@never_cache
@require_safe
def readiness(request):
    if database_available():
        return JsonResponse({"status": "ready"})
    return JsonResponse({"status": "unavailable"}, status=503)


@never_cache
@require_safe
def metrics(request):
    if not settings.METRICS_TOKEN:
        return HttpResponse(status=404)
    if not constant_time_compare(request.headers.get("Authorization", ""), f"Bearer {settings.METRICS_TOKEN}"):
        return HttpResponse(status=401, headers={"WWW-Authenticate": "Bearer"})
    database_up.set(int(database_available()))
    return HttpResponse(generate_latest(registry), content_type=CONTENT_TYPE_LATEST)
