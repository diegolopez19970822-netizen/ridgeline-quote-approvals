import json
import logging
import threading
import time
import unittest
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ridgeline.config import Settings
from ridgeline.flags import STALE_STOCK, STOCK_UNAVAILABLE
from ridgeline.stock_client import StockApiError, StockClient, StockStatus, stock_flags

PART = "RL171482"
ITEM = {"part_number": PART, "warehouses": {"DAL": 101, "PHX": 91}, "as_of": "2026-10-12T08:00:00-05:00"}
OK = (200, {"items": [ITEM], "not_found": []})
DOWN = (503, {"error": "service_unavailable", "retry_after_seconds": 2})


class StockClientTest(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.waits = []

    def client(self, *responses, **settings):
        """A client for a real local server that plays back responses; the last one repeats."""
        self.requests = requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                response = responses[min(len(requests), len(responses) - 1)]
                requests.append(self.path)
                if response == "slow":
                    time.sleep(0.5)
                    return
                status, body = response
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return StockClient(
            Settings(stock_api_url=f"http://127.0.0.1:{server.server_port}", **settings), sleep=self.waits.append
        )

    def test_success(self):
        result = self.client(OK).get_stock([PART, PART])[PART]
        self.assertEqual((result.status, result.warehouses), (StockStatus.FOUND, {"DAL": 101, "PHX": 91}))
        self.assertEqual(self.requests, [f"/v1/stock?part_numbers={PART}"])

    def test_recovers_after_failures(self):
        result = self.client(DOWN, (200, b"not json"), OK).get_stock([PART])[PART]
        self.assertIs(result.status, StockStatus.FOUND)
        self.assertEqual(len(self.requests), 3)

    def test_unavailable_after_last_retry(self):
        result = self.client(DOWN).get_stock([PART])[PART]
        self.assertIs(result.status, StockStatus.UNAVAILABLE)
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(len(self.waits), 3)  # no wait after the last attempt
        self.assertTrue(all(wait >= 2 for wait in self.waits))  # respects retry_after_seconds

    def test_backoff_doubles_up_to_the_cap(self):
        self.client((500, {}), stock_max_attempts=5, stock_backoff_seconds=1,
                    stock_backoff_max_seconds=3).get_stock([PART])
        for wait, (low, high) in zip(self.waits, [(1, 1.5), (2, 3), (3, 3), (3, 3)], strict=True):
            self.assertTrue(low <= wait <= high, self.waits)

    def test_timeout_is_retried(self):
        result = self.client("slow", OK, stock_timeout_seconds=0.1).get_stock([PART])[PART]
        self.assertIs(result.status, StockStatus.FOUND)

    def test_not_found_is_not_unavailable(self):
        result = self.client((200, {"items": [], "not_found": [PART]})).get_stock([PART])[PART]
        self.assertIs(result.status, StockStatus.NOT_FOUND)
        self.assertEqual(len(self.requests), 1)

    def test_bad_request_is_not_retried(self):
        with self.assertRaises(StockApiError):
            self.client((400, {})).get_stock([PART])
        self.assertEqual(len(self.requests), 1)

    def test_flags(self):
        def codes(response, now):
            stock = self.client(response).get_stock([PART])
            lines = [{"line": 1, "part_number": PART}]
            return [(f.code, f.message) for f in
                    stock_flags(lines, stock, datetime.fromisoformat(now), timedelta(hours=24))]

        self.assertEqual(codes(DOWN, "2026-10-12T09:30:00-05:00"),
                         [(STOCK_UNAVAILABLE, "stock unavailable after retries")])
        self.assertEqual(codes(OK, "2026-10-13T08:00:00-05:00"), [])  # exactly 24 hours
        self.assertEqual([code for code, _ in codes(OK, "2026-10-13T08:00:01-05:00")], [STALE_STOCK])


if __name__ == "__main__":
    unittest.main()
