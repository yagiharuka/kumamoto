from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import collect  # noqa: E402


class FetchFailureTests(unittest.TestCase):
    def test_transport_exception_type_is_retained(self) -> None:
        for error, expected in (
            (TimeoutError(), "TimeoutError"),
            (URLError("DNS lookup failed"), "URLError"),
            (HTTPError("https://news.google.com/rss/search", 403, "Forbidden", {}, None), "HTTPError"),
            (HTTPError("https://news.google.com/rss/search", 429, "Too Many Requests", {}, None), "HTTPError"),
        ):
            with self.subTest(error=expected, message=str(error)):
                with patch("collect.urlopen", side_effect=error), patch("collect.time.sleep"):
                    with self.assertRaises(collect.CollectionError) as caught:
                        collect.fetch_bytes("https://news.google.com/rss/search")
                self.assertIn(expected, str(caught.exception))
                self.assertIs(caught.exception.__cause__, error)
                if isinstance(error, HTTPError):
                    self.assertIn(str(error.code), str(caught.exception))

    def test_forbidden_is_not_retried(self) -> None:
        error = HTTPError("https://news.google.com/rss/search", 403, "Forbidden", {}, None)
        with patch("collect.urlopen", side_effect=error) as mocked_open, patch("collect.time.sleep") as sleep:
            with self.assertRaises(collect.CollectionError):
                collect.fetch_bytes("https://news.google.com/rss/search")
        self.assertEqual(mocked_open.call_count, 1)
        sleep.assert_not_called()

    def test_google_rate_limit_is_not_retried_immediately(self) -> None:
        for code in (429, 503):
            error = HTTPError("https://news.google.com/rss/search", code, "unavailable", {}, None)
            with patch("collect.urlopen", side_effect=error) as mocked_open, patch("collect.time.sleep") as sleep:
                with self.assertRaises(collect.CollectionError):
                    collect.fetch_bytes("https://news.google.com/rss/search")
            self.assertEqual(mocked_open.call_count, 1)
            sleep.assert_not_called()

    def test_existing_retry_limit_is_unchanged(self) -> None:
        with patch("collect.urlopen", side_effect=TimeoutError()) as mocked_open, patch("collect.time.sleep") as sleep:
            with self.assertRaises(collect.CollectionError):
                collect.fetch_bytes("https://news.google.com/rss/search")
        self.assertEqual(mocked_open.call_count, 3)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1, 3])


class CollectionFailureTests(unittest.TestCase):
    now = datetime(2026, 10, 12, 2, 0, tzinfo=timezone.utc)

    def setUp(self) -> None:
        sleeper = patch("collect.time.sleep")
        self.sleep = sleeper.start()
        self.addCleanup(sleeper.stop)
        direct = patch("collect.collect_nikkei_asia_candidates", return_value=([], []))
        self.nikkei = direct.start()
        self.addCleanup(direct.stop)
        known = patch("collect.collect_known_chemicaldaily_candidates", return_value=([], []))
        known.start()
        self.addCleanup(known.stop)
        official = patch("collect.collect_chitose_candidates", return_value=([], []))
        self.official = official.start()
        self.addCleanup(official.stop)

    def test_queries_are_paced_and_rate_limit_slows_next_request(self) -> None:
        with patch("collect.fetch_query", side_effect=[
            ("a", []), collect.CollectionError("HTTP Error 429"), ("c", []), ("b", [])
        ]) as fetch:
            records, warnings, successes = collect.fetch_queries(["a", "b", "a", "c"])
        self.assertEqual([call.args[0] for call in fetch.call_args_list], ["a", "b", "c", "b"])
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [
            collect.RSS_QUERY_PAUSE_SECONDS, collect.RSS_RATE_LIMIT_PAUSE_SECONDS,
            collect.RSS_QUERY_PAUSE_SECONDS, collect.RSS_RECOVERY_PAUSE_SECONDS,
            collect.RSS_QUERY_PAUSE_SECONDS,
        ])
        self.assertEqual((records, successes, warnings), ([], 3, []))

    def test_two_rate_limited_queries_both_recover(self) -> None:
        error = collect.CollectionError("HTTP Error 429")
        with patch("collect.fetch_query", side_effect=[
            error, error, ("c", []), ("a", [{"title": "a"}]), ("b", [{"title": "b"}]),
        ]) as fetch:
            records, warnings, successes = collect.fetch_queries(["a", "b", "c"])
        self.assertEqual([call.args[0] for call in fetch.call_args_list], ["a", "b", "c", "a", "b"])
        self.assertEqual((records, warnings, successes), ([{"title": "a"}, {"title": "b"}], [], 3))

    def test_recovery_is_bounded_and_unretried_queries_stay_visible(self) -> None:
        error = collect.CollectionError("HTTP Error 429")
        with patch("collect.RSS_RECOVERY_MAX_QUERIES", 2), patch(
            "collect.fetch_query", side_effect=[("a", []), error, error, error, ("b", []), ("c", [])]
        ) as fetch:
            _, warnings, successes = collect.fetch_queries(["a", "b", "c", "d"])
        self.assertEqual([call.args[0] for call in fetch.call_args_list], ["a", "b", "c", "d", "b", "c"])
        self.assertEqual(successes, 3)
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith("d: "))

    def test_relay_identifies_collector_and_keeps_auth_unredirected(self) -> None:
        with patch.dict("os.environ", {"WORKER_GITHUB_TOKEN": "test-token"}), patch("collect.urlopen") as opened:
            opened.return_value.__enter__.return_value.headers = {}
            opened.return_value.__enter__.return_value.read.return_value = b"<rss><channel /></rss>"
            collect.fetch_relay_bytes("CHITOSE")
        request = opened.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), collect.USER_AGENT)
        self.assertNotIn("Authorization", request.headers)
        self.assertTrue(request.get_header("Authorization").startswith("Bearer "))

    def test_failed_recovery_remains_visible(self) -> None:
        error = collect.CollectionError("HTTP Error 429")
        with patch("collect.fetch_query", side_effect=[("a", []), error, error]):
            _, warnings, successes = collect.fetch_queries(["a", "b"])
        self.assertEqual(successes, 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("retry: CollectionError: HTTP Error 429", warnings[0])

    def test_relay_distinguishes_upstream_http_status(self) -> None:
        for body, expected in (
            (b'{"upstream_status":403}', "Google News upstream HTTP 403 via relay"),
            (b'Forbidden', "Relay HTTP 403 (upstream status unconfirmed)"),
        ):
            with self.subTest(body=body), patch.dict("os.environ", {"WORKER_GITHUB_TOKEN": "test-token"}), patch(
                "collect.urlopen", side_effect=HTTPError(collect.RSS_RELAY, 403, "Forbidden", {}, io.BytesIO(body))
            ):
                with self.assertRaisesRegex(collect.CollectionError, expected.replace("(", r"\(").replace(")", r"\)")):
                    collect.fetch_relay_bytes("CHITOSE")

    def test_direct_rss_failure_recovers_using_cloudflare(self) -> None:
        error = collect.CollectionError("RSS fetch failed (HTTPError): HTTP Error 503")
        with (
            patch.dict("os.environ", {"WORKER_GITHUB_TOKEN": "test-token"}),
            patch("collect.fetch_bytes", side_effect=error),
            patch("collect.fetch_relay_bytes", return_value=b"<rss><channel /></rss>") as relay,
        ):
            self.assertEqual(collect.fetch_query("CHITOSE"), ("CHITOSE", []))
        relay.assert_called_once_with("CHITOSE")

    def test_direct_success_does_not_use_relay(self) -> None:
        with (
            patch.dict("os.environ", {"WORKER_GITHUB_TOKEN": "test-token"}),
            patch("collect.fetch_bytes", return_value=b"<rss><channel /></rss>"),
            patch("collect.fetch_relay_bytes") as relay,
        ):
            self.assertEqual(collect.fetch_query("CHITOSE"), ("CHITOSE", []))
        relay.assert_not_called()

    def test_both_rss_routes_failure_preserves_diagnostics(self) -> None:
        with (
            patch.dict("os.environ", {"WORKER_GITHUB_TOKEN": "test-token"}),
            patch("collect.fetch_bytes", side_effect=collect.CollectionError("direct 503")),
            patch("collect.fetch_relay_bytes", side_effect=URLError("relay unavailable")),
        ):
            with self.assertRaises(collect.CollectionError) as caught:
                collect.fetch_query("CHITOSE")
        self.assertIn("direct 503", str(caught.exception))
        self.assertIn("relay unavailable", str(caught.exception))

    def test_typed_parse_error_keeps_query_context(self) -> None:
        with patch("collect.fetch_bytes", return_value=b"<rss><broken>"):
            records, warnings, successes = collect.fetch_queries(["query-a"])
        self.assertEqual(records, [])
        self.assertEqual(successes, 0)
        self.assertEqual(len(warnings), 1)
        self.assertIn("query-a: CollectionError: invalid RSS XML", warnings[0])

    def test_valid_empty_rss_is_successful(self) -> None:
        with patch("collect.fetch_bytes", return_value=b"<rss><channel /></rss>"):
            records, warnings, successes = collect.fetch_queries(["query-a"])
        self.assertEqual((records, warnings, successes), ([], [], 1))

    def test_category_keeps_underlying_diagnostics(self) -> None:
        detail = "query-a: CollectionError: RSS fetch failed (TimeoutError): "
        with patch("collect.fetch_queries", return_value=([], [detail], 0)) as mocked_fetch:
            with self.assertRaises(collect.CollectionError) as caught:
                collect.collect_category(collect.CATEGORIES[0], self.now)
        self.assertIn(collect.CATEGORIES[0].name, str(caught.exception))
        self.assertEqual(caught.exception.diagnostics, (detail,))
        self.assertEqual(mocked_fetch.call_count, 1)

    def test_total_failure_keeps_every_category_and_query_cause(self) -> None:
        self.nikkei.side_effect = TimeoutError("Nikkei unavailable")
        self.official.side_effect = TimeoutError("CHITOSE unavailable")
        error = collect.CollectionError("RSS fetch failed (HTTPError): HTTP Error 429: Too Many Requests")
        with patch("collect.fetch_query", side_effect=error), patch(
            "collect.collect_nedo_candidates", side_effect=TimeoutError("NEDO unavailable")
        ):
            with self.assertRaises(collect.CollectionError) as caught:
                collect.collect_candidates(self.now)
        self.assertEqual(str(caught.exception), "all category RSS queries failed")
        diagnostics = "\n".join(caught.exception.diagnostics)
        for category in collect.CATEGORIES:
            self.assertIn(category.name, diagnostics)
            for query in category.broad_queries:
                self.assertIn(query, diagnostics)
        self.assertEqual(
            diagnostics.count("HTTP Error 429"),
            sum(len(category.broad_queries) for category in collect.CATEGORIES),
        )
        self.assertIn("NEDO direct: TimeoutError: NEDO unavailable", diagnostics)

    def test_nedo_direct_continues_when_google_rss_fails(self) -> None:
        error = collect.CollectionError("RSS fetch failed (HTTPError): HTTP Error 429")
        with (
            patch("collect.fetch_query", side_effect=error),
            patch("collect.collect_nedo_candidates", return_value=([{"id": "nedo"}], [])),
        ):
            candidates, warnings = collect.collect_candidates(self.now)
        self.assertEqual(candidates, [{"id": "nedo"}])
        self.assertIn(collect.RSS_DEGRADED_WARNING, warnings)

    def test_degraded_collection_is_visible_in_public_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "data" / "news.json"
            public = root / "docs" / "data" / "news.json"
            result = root / ".work" / "update_result.json"
            with (
                patch("collect.ARCHIVE_PATH", archive),
                patch("collect.PUBLIC_PATH", public),
                patch("collect.RESULT_PATH", result),
                patch("collect.load_snapshot", return_value=(collect.empty_snapshot(), True)),
                patch("collect.collect_candidates", return_value=([], [collect.RSS_DEGRADED_WARNING])),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(collect.main(), 0)
            self.assertEqual(json.loads(public.read_text())["collection_status"], "degraded")
            self.assertEqual(json.loads(result.read_text())["collection_status"], "degraded")

    def test_partial_outage_retains_diagnostics_without_losing_successes(self) -> None:
        detail = "query-a: CollectionError: RSS fetch failed (TimeoutError): "
        failure = collect.CollectionError("category unavailable", diagnostics=[detail])
        candidate = {"id": "kept"}
        with patch(
            "collect.collect_category",
            side_effect=[failure, ([candidate], []), ([], []), ([], [])],
        ), patch("collect.fetch_queries", return_value=([], [], 0)), patch(
            "collect.collect_nedo_candidates", return_value=([], [])
        ):
            candidates, warnings = collect.collect_candidates(self.now)
        self.assertEqual(candidates, [candidate])
        self.assertEqual(warnings, ["category unavailable", detail])

    def test_partial_collection_is_visible_in_public_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            warning = "targeted query failed"
            with (
                patch("collect.ARCHIVE_PATH", root / "archive.json"),
                patch("collect.PUBLIC_PATH", root / "public.json"),
                patch("collect.RESULT_PATH", root / "result.json"),
                patch("collect.load_snapshot", return_value=(collect.empty_snapshot(), True)),
                patch("collect.collect_candidates", return_value=([], [warning])),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(collect.main(), 0)
            snapshot = json.loads((root / "public.json").read_text())
            self.assertEqual(snapshot["collection_status"], "partial")
            self.assertEqual(snapshot["collection_warnings"], [warning])

    def test_main_preserves_both_snapshots_and_reports_failure(self) -> None:
        self.nikkei.side_effect = TimeoutError("Nikkei unavailable")
        self.official.side_effect = TimeoutError("CHITOSE unavailable")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "data" / "news.json"
            public = root / "docs" / "data" / "news.json"
            result = root / ".work" / "update_result.json"
            snapshot = collect.empty_snapshot()
            snapshot["updated_at"] = "2026-10-12T01:01:49Z"
            content = collect.serialized(snapshot)
            collect.atomic_write(archive, content)
            collect.atomic_write(public, content)
            collect.atomic_write(result, '{"status": "ok"}\n')
            load_snapshot = collect.load_snapshot
            stderr = io.StringIO()
            error = collect.CollectionError("RSS fetch failed (HTTPError): HTTP Error 503: Service Unavailable")
            with (
                patch("collect.ARCHIVE_PATH", archive),
                patch("collect.PUBLIC_PATH", public),
                patch("collect.RESULT_PATH", result),
                patch("collect.load_snapshot", side_effect=lambda: load_snapshot(archive)),
                patch("collect.fetch_query", side_effect=error),
                patch("collect.collect_nedo_candidates", side_effect=TimeoutError("NEDO unavailable")),
                redirect_stderr(stderr),
                redirect_stdout(io.StringIO()),
            ):
                status = collect.main()
            self.assertEqual(status, 1)
            self.assertEqual(archive.read_bytes(), content.encode("utf-8"))
            self.assertEqual(public.read_bytes(), content.encode("utf-8"))
            failure_result = json.loads(result.read_text(encoding="utf-8"))
            self.assertEqual(failure_result["status"], "failed")
            self.assertEqual(failure_result["error"], "all category RSS queries failed")
            self.assertEqual(
                len(failure_result["warnings"]),
                len(collect.CATEGORIES)
                + sum(len(category.broad_queries) for category in collect.CATEGORIES)
                + 3,
            )
            self.assertIn("HTTP Error 503", stderr.getvalue())
            for query in collect.CATEGORIES[0].broad_queries:
                self.assertIn(query, stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

