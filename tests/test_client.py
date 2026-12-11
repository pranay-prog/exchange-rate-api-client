"""
Offline tests for ApiClient. No real HTTP calls are made: we replace
`session.get` with a mock that returns whatever response we want, so the
tests are fast, free (no API quota used), and can simulate failures on demand.

Run with:  python -m unittest -v
"""

import os
import sys
import unittest
from unittest import mock

import requests

# Make the project folder importable when running from anywhere.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from exchange_client import ApiClient, ApiClientError  # noqa: E402


def fake_response(status=200, json_data=None, json_error=False):
    """Build a fake requests.Response-like object."""
    resp = mock.Mock(status_code=status)
    if json_error:
        resp.json.side_effect = ValueError("not json")
    else:
        resp.json.return_value = json_data
    return resp


class ApiClientTests(unittest.TestCase):
    def setUp(self):
        # retry_delay=0 and min_interval=0 so tests don't sleep.
        self.client = ApiClient(api_key="test-key", retry_delay=0, min_interval=0)

    def mock_get(self, *responses):
        """Make session.get return (or raise) each item in turn."""
        return mock.patch.object(self.client.session, "get", side_effect=list(responses))

    # ---- happy paths: clean, correctly-typed data -------------------------

    def test_live_rates_returns_clean_dict(self):
        body = {"success": True, "timestamp": 1700000000, "quotes": {"USDINR": 92.4, "USDEUR": 0.92}}
        with self.mock_get(fake_response(json_data=body)) as get:
            result = self.client.get_live_rates("usd", ["inr", "eur"])

        self.assertEqual(result, {"base": "USD", "timestamp": 1700000000,
                                  "rates": {"INR": 92.4, "EUR": 0.92}})
        # Codes were upper-cased and the key was sent.
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["currencies"], "INR,EUR")
        self.assertEqual(params["access_key"], "test-key")

    def test_convert_returns_floats(self):
        body = {"success": True, "info": {"quote": 92.4}, "result": 9240}
        with self.mock_get(fake_response(json_data=body)):
            result = self.client.convert("USD", "INR", "100")

        self.assertEqual(result, {"from": "USD", "to": "INR", "amount": 100.0,
                                  "rate": 92.4, "result": 9240.0})
        self.assertIsInstance(result["result"], float)

    def test_historical_rates(self):
        body = {"success": True, "quotes": {"USDINR": 82.85}}
        with self.mock_get(fake_response(json_data=body)):
            result = self.client.get_historical_rates("2024-01-15", "USD", ["INR"])
        self.assertEqual(result["date"], "2024-01-15")
        self.assertEqual(result["rates"], {"INR": 82.85})

    def test_list_currencies(self):
        body = {"success": True, "currencies": {"USD": "United States Dollar"}}
        with self.mock_get(fake_response(json_data=body)):
            self.assertEqual(self.client.list_currencies(), {"USD": "United States Dollar"})

    # ---- bad input: rejected locally, before any HTTP call ---------------

    def test_bad_inputs_raise_without_calling_api(self):
        bad_calls = [
            lambda: self.client.convert("USD", "XX1", 10),      # not 3 letters
            lambda: self.client.convert("USD", "INR", "abc"),   # amount not a number
            lambda: self.client.convert("USD", "INR", -5),      # negative amount
            lambda: self.client.get_historical_rates("15-01-2024"),  # wrong date format
            lambda: self.client.get_historical_rates("2999-01-01"),  # future date
        ]
        with self.mock_get() as get:
            for call in bad_calls:
                with self.assertRaises(ApiClientError):
                    call()
            get.assert_not_called()

    def test_missing_key_raises(self):
        with mock.patch.dict(os.environ, {}, clear=True), \
             mock.patch("exchange_client.load_dotenv"):
            with self.assertRaises(ApiClientError) as ctx:
                ApiClient()
        self.assertIn("No API key", str(ctx.exception))

    # ---- API-reported errors: raised immediately, NOT retried ------------

    def test_bad_api_key_is_not_retried(self):
        body = {"success": False, "error": {"code": 101, "type": "invalid_access_key"}}
        with self.mock_get(fake_response(401, body)) as get:
            with self.assertRaises(ApiClientError) as ctx:
                self.client.get_live_rates()
        self.assertIn("API key", str(ctx.exception))
        self.assertEqual(get.call_count, 1)

    def test_unknown_currency_from_api(self):
        body = {"success": False, "error": {"code": 402, "info": "invalid to currency"}}
        with self.mock_get(fake_response(400, body)):
            with self.assertRaises(ApiClientError) as ctx:
                self.client.convert("USD", "ZZZ", 1)
        self.assertIn("Invalid 'to' currency", str(ctx.exception))

    def test_error_with_http_200_is_still_caught(self):
        body = {"success": False, "error": {"code": 106, "info": "no results"}}
        with self.mock_get(fake_response(200, body)):
            with self.assertRaises(ApiClientError):
                self.client.get_live_rates()

    def test_non_json_response(self):
        with self.mock_get(fake_response(200, json_error=True)):
            with self.assertRaises(ApiClientError) as ctx:
                self.client.get_live_rates()
        self.assertIn("isn't JSON", str(ctx.exception))

    # ---- transient failures: retried 2 times -----------------------------

    def test_timeouts_retry_then_give_up(self):
        with self.mock_get(requests.Timeout(), requests.Timeout(), requests.Timeout()) as get:
            with self.assertRaises(ApiClientError) as ctx:
                self.client.get_live_rates()
        self.assertEqual(get.call_count, 3)  # 1 try + 2 retries
        self.assertIn("timed out", str(ctx.exception))

    def test_recovers_after_5xx(self):
        ok = fake_response(json_data={"success": True, "timestamp": 1, "quotes": {"USDINR": 1.0}})
        with self.mock_get(fake_response(503), ok) as get:
            result = self.client.get_live_rates("USD", ["INR"])
        self.assertEqual(result["rates"], {"INR": 1.0})
        self.assertEqual(get.call_count, 2)

    def test_recovers_after_connection_error_and_429(self):
        ok = fake_response(json_data={"success": True, "timestamp": 1, "quotes": {}})
        with self.mock_get(requests.ConnectionError(), fake_response(429), ok) as get, \
             mock.patch("exchange_client.time.sleep"):  # skip the real rate-limit wait
            self.client.get_live_rates()
        self.assertEqual(get.call_count, 3)


class ThrottleTests(unittest.TestCase):
    def test_calls_are_spaced_out(self):
        client = ApiClient(api_key="k", min_interval=1.1)
        with mock.patch("exchange_client.time.monotonic", side_effect=[100.0, 100.0, 100.3, 101.4]), \
             mock.patch("exchange_client.time.sleep") as sleep:
            client._wait_for_rate_limit()   # first call: long since "last" call, no sleep
            client._wait_for_rate_limit()   # 0.3s later: must sleep the remaining 0.8s
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args.args[0], 0.8, places=5)


class RateLimitHeaderTests(unittest.TestCase):
    def test_waits_until_reset_header(self):
        resp = mock.Mock(headers={"x-rate-limit-reset": "1000"})
        with mock.patch("exchange_client.time.time", return_value=999.0):
            self.assertAlmostEqual(ApiClient._seconds_until_reset(resp), 1.5)

    def test_missing_header_falls_back(self):
        resp = mock.Mock(headers={})
        self.assertEqual(ApiClient._seconds_until_reset(resp), 1.0)

    def test_wait_is_capped(self):
        resp = mock.Mock(headers={"x-rate-limit-reset": "99999"})
        with mock.patch("exchange_client.time.time", return_value=0.0):
            self.assertEqual(ApiClient._seconds_until_reset(resp), 10.0)


if __name__ == "__main__":
    unittest.main()
