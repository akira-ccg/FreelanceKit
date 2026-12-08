import json
import logging
from io import StringIO
from unittest.mock import patch
from uuid import UUID, uuid4

from django.db import OperationalError
from django.test import TestCase, override_settings
from django.urls import path, reverse
from prometheus_client.parser import text_string_to_metric_families

from .logging import current_request_id
from .monitoring import registry


def broken_view(request):
    raise RuntimeError("private-error-detail")


urlpatterns = [path("broken/", broken_view, name="broken")]


@override_settings(METRICS_TOKEN="sample-monitoring-token")
class MonitoringTests(TestCase):
    def setUp(self):
        self.output = StringIO()
        self.enterContext(patch.object(logging.getHandlerByName("json_console"), "stream", self.output))
        logger = logging.getLogger("freelancekit")
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)

    def records(self):
        return [json.loads(line) for line in self.output.getvalue().splitlines()]

    def scrape(self):
        response = self.client.get(reverse("metrics"), headers={"Authorization": "Bearer sample-monitoring-token"})
        self.assertEqual(response.status_code, 200)
        return [
            sample for family in text_string_to_metric_families(response.content.decode())
            for sample in family.samples
        ]

    def test_routes_aggregate_requests_with_distinct_request_ids(self):
        request_id = str(uuid4())
        labels = {"method": "GET", "view": "contracts:detail", "status": "302"}
        count = "freelancekit_http_requests_total"
        histogram = "freelancekit_http_request_duration_seconds_count"
        before = registry.get_sample_value(count, labels) or 0
        timed_before = registry.get_sample_value(histogram, {"view": labels["view"]}) or 0
        url = reverse("contracts:detail", args=[51938])
        first = self.client.get(url, headers={"X-Request-ID": request_id})
        second = self.client.get(reverse("contracts:detail", args=[51939]), headers={"X-Request-ID": "private-bad-id"})

        self.assertEqual(first["X-Request-ID"], request_id)
        self.assertNotEqual(UUID(second["X-Request-ID"]), UUID(request_id))
        self.assertIsNone(current_request_id.get())
        records = self.records()
        self.assertEqual([entry["request_id"] for entry in records], [request_id, second["X-Request-ID"]])
        for entry in records:
            self.assertEqual((entry["message"], entry["view"], entry["status_code"]), ("http_request", "contracts:detail", 302))
            self.assertGreaterEqual(entry["duration_ms"], 0)
        samples = self.scrape()
        self.assertIn((count, labels, before + 2), [(s.name, s.labels, s.value) for s in samples])
        self.assertEqual(registry.get_sample_value(histogram, {"view": "contracts:detail"}), timed_before + 2)
        self.assertFalse(any("51938" in value for s in samples for value in s.labels.values()))
        self.assertNotIn("private-bad-id", self.output.getvalue())

    def test_access_log_excludes_private_request_data_on_unknown_paths(self):
        self.client.cookies["cookie"] = "private-cookie"
        response = self.client.post(
            "/private-path/?q=private-query", {"password": "private-form"},
            headers={"Authorization": "Bearer private-token"},
        )
        self.assertEqual(response.status_code, 404)
        record, = self.records()
        self.assertEqual((record["level"], record["view"], record["method"]), ("WARNING", "unmatched", "POST"))
        self.assertEqual(record["request_id"], response["X-Request-ID"])
        self.assertNotIn("private-", self.output.getvalue())

    def test_metrics_requires_configured_bearer_token_before_accessing_database(self):
        url = reverse("metrics")
        with self.assertNumQueries(0):
            with self.settings(METRICS_TOKEN=""):
                self.assertEqual(self.client.get(url).status_code, 404)
            for response in (
                self.client.get(url, {"token": "sample-monitoring-token"}),
                self.client.get(url, headers={"Authorization": "Bearer wrong-token"}),
            ):
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response["WWW-Authenticate"], "Bearer")
                self.assertNotContains(response, "freelancekit_", status_code=401)
        self.assertNotIn("sample-monitoring-token", self.output.getvalue())
        self.assertNotIn("wrong-token", self.output.getvalue())

    def test_healthy_probes_are_uncached_and_excluded_from_access_statistics(self):
        with self.assertNumQueries(0):
            alive = self.client.get(reverse("health-live"))
        with self.assertNumQueries(1):
            ready = self.client.get(reverse("health-ready"))
        self.assertEqual(alive.json(), {"status": "alive"})
        self.assertEqual(ready.json(), {"status": "ready"})
        self.assertIn("no-store", ready["Cache-Control"])
        samples = self.scrape()
        self.assertIn(1, [s.value for s in samples if s.name == "freelancekit_database_up"])
        self.assertFalse(any(s.labels.get("view") in {"metrics", "health-live", "health-ready"} for s in samples))
        self.assertEqual(self.records(), [])

    def test_database_outage_keeps_liveness_and_metrics_available(self):
        with patch("config.monitoring.connection.cursor", side_effect=OperationalError("private-db-error")):
            self.assertEqual(self.client.get(reverse("health-live")).status_code, 200)
            ready = self.client.get(reverse("health-ready"))
            self.assertEqual(ready.status_code, 503)
            self.assertEqual(ready.json(), {"status": "unavailable"})
            self.assertIn(0, [s.value for s in self.scrape() if s.name == "freelancekit_database_up"])
        record, = self.records()
        self.assertEqual((record["view"], record["status_code"], record["level"]), ("health-ready", 503, "ERROR"))
        self.assertNotIn("private-db-error", self.output.getvalue())
        self.assertIn(1, [s.value for s in self.scrape() if s.name == "freelancekit_database_up"])

    @override_settings(ROOT_URLCONF=__name__)
    def test_server_error_includes_correlated_traceback_without_private_values(self):
        before = registry.get_sample_value("freelancekit_http_server_errors_total")
        self.client.raise_request_exception = False
        response = self.client.get("/broken/?q=private-query")
        self.assertEqual(response.status_code, 500)
        records = self.records()
        error = next(r for r in records if r["logger"] == "django.request")
        access = next(r for r in records if r["logger"] == "freelancekit.http")
        self.assertEqual(error["exception_type"], "RuntimeError")
        self.assertTrue(any("broken_view" in frame for frame in error["traceback"]))
        self.assertEqual((error["request_id"], access["request_id"]), (response["X-Request-ID"],) * 2)
        self.assertEqual(access["view"], "broken")
        self.assertNotIn("private-", self.output.getvalue())
        self.assertEqual(registry.get_sample_value("freelancekit_http_server_errors_total"), before + 1)
