"""
A small, reliable Python wrapper around the exchangerate.host API.

The rest of your code should only ever touch `ExchangeRateClient` and
`ApiClientError`. It never sees `requests`, status codes, or raw JSON.
"""

import os
import re
import time
from datetime import date

import requests
from dotenv import load_dotenv


class ApiClientError(Exception):
    """The ONE error type callers need to catch. Always has a readable message."""


class ApiClient:
    """Client for exchangerate.host. Every public method returns plain Python data."""

    BASE_URL = "https://api.exchangerate.host"

    # Errors worth retrying: they are usually temporary.
    RETRYABLE_STATUS = {500, 502, 503, 504}

    def __init__(self, api_key=None, timeout=10, max_retries=2, retry_delay=1.0,
                 min_interval=1.5):
        # Prefer an explicit key; otherwise read it from the .env file / environment.
        load_dotenv()
        self.api_key = api_key or os.getenv("EXCHANGERATE_API_KEY")
        if not self.api_key:
            raise ApiClientError(
                "No API key found. Copy .env.example to .env and set EXCHANGERATE_API_KEY."
            )
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_delay = retry_delay
        # The free plan allows 1 request per short window (~1.5s in practice).
        # We space our calls out ourselves (throttling) so we normally never get a 429.
        self.min_interval = min_interval
        self._last_request_at = 0.0
        # A Session reuses the same connection for every call: faster than requests.get().
        self.session = requests.Session()

    # ------------------------------------------------------------------ #
    # Public methods: one per useful operation, each returns plain dicts. #
    # ------------------------------------------------------------------ #

    def list_currencies(self):
        """Return {code: name}, e.g. {"USD": "United States Dollar", ...}."""
        data = self._request("list")
        return data["currencies"]

    def get_live_rates(self, base="USD", symbols=None):
        """Latest rates for `base`. Returns {"base", "timestamp", "rates": {"INR": 83.2, ...}}."""
        base = self._check_code(base)
        params = {"source": base}
        if symbols:
            params["currencies"] = ",".join(self._check_code(s) for s in symbols)

        data = self._request("live", params)
        return {
            "base": base,
            "timestamp": data.get("timestamp"),
            "rates": self._strip_prefix(base, data.get("quotes", {})),
        }

    def convert(self, from_currency, to_currency, amount):
        """Convert an amount. Returns {"from", "to", "amount", "rate", "result"}."""
        from_currency = self._check_code(from_currency)
        to_currency = self._check_code(to_currency)
        try:
            amount = float(amount)
        except (TypeError, ValueError):
            raise ApiClientError(f"Amount must be a number, got {amount!r}.")
        if amount < 0:
            raise ApiClientError("Amount cannot be negative.")

        data = self._request(
            "convert", {"from": from_currency, "to": to_currency, "amount": amount}
        )
        return {
            "from": from_currency,
            "to": to_currency,
            "amount": amount,
            "rate": float(data["info"]["quote"]),
            "result": float(data["result"]),
        }

    def get_historical_rates(self, on_date, base="USD", symbols=None):
        """Rates on a past date (YYYY-MM-DD). Same shape as get_live_rates plus "date"."""
        on_date = str(on_date)
        try:
            parsed = date.fromisoformat(on_date)
        except ValueError:
            raise ApiClientError(f"Date must look like YYYY-MM-DD, got {on_date!r}.")
        if parsed > date.today():
            raise ApiClientError(f"{on_date} is in the future; no historical rates exist yet.")

        base = self._check_code(base)
        params = {"date": on_date, "source": base}
        if symbols:
            params["currencies"] = ",".join(self._check_code(s) for s in symbols)

        data = self._request("historical", params)
        return {
            "date": on_date,
            "base": base,
            "rates": self._strip_prefix(base, data.get("quotes", {})),
        }

    # ------------------------------------------------------------------ #
    # Private helpers: all the messy HTTP stuff lives here, in one place. #
    # ------------------------------------------------------------------ #

    def _request(self, endpoint, params=None):
        """GET an endpoint with retries. Returns parsed JSON or raises ApiClientError."""
        url = f"{self.BASE_URL}/{endpoint}"
        params = dict(params or {})
        params["access_key"] = self.api_key

        last_problem = None
        # attempt 0 is the first try, then up to max_retries more.
        for attempt in range(self.max_retries + 1):
            if attempt > 0:
                time.sleep(self.retry_delay * attempt)  # 1s, then 2s: a gentle backoff

            self._wait_for_rate_limit()

            # 1) Network-level problems
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
            except requests.Timeout:
                last_problem = f"the request timed out after {self.timeout}s"
                continue  # temporary -> retry
            except requests.ConnectionError:
                last_problem = "could not connect (check your internet connection)"
                continue  # temporary -> retry
            except requests.RequestException as exc:
                raise ApiClientError(f"Request to /{endpoint} failed: {exc}") from None

            # 2) Server errors (5xx) are often temporary -> retry
            if response.status_code in self.RETRYABLE_STATUS:
                last_problem = f"server error (HTTP {response.status_code})"
                continue

            # 2b) HTTP 429 = "too many requests". The free plan allows 1 call per
            #     short window. The API tells us when the window resets
            #     (x-rate-limit-reset header), so we wait exactly that long, then retry.
            #     (If you've used your whole MONTHLY quota, retries fail too and
            #     you get a readable error at the end.)
            if response.status_code == 429:
                last_problem = "rate limited (HTTP 429): too many requests, slow down"
                time.sleep(self._seconds_until_reset(response))
                continue

            # 3) The body should be JSON. If not, something is badly wrong.
            try:
                data = response.json()
            except ValueError:
                raise ApiClientError(
                    f"/{endpoint} returned something that isn't JSON (HTTP {response.status_code})."
                ) from None

            # 4) This API reports errors inside the JSON as {"success": false, "error": {...}},
            #    sometimes with HTTP 200, sometimes with 401/429. Check the body, not just the status.
            if response.status_code != 200 or not data.get("success", False):
                raise ApiClientError(self._describe_error(endpoint, response.status_code, data))

            return data

        raise ApiClientError(
            f"/{endpoint} failed after {self.max_retries + 1} attempts: {last_problem}."
        )

    @staticmethod
    def _seconds_until_reset(response, max_wait=10.0):
        """Read the x-rate-limit-reset header (a Unix time) and return how long to wait."""
        try:
            reset_at = float(response.headers.get("x-rate-limit-reset"))
        except (TypeError, ValueError):
            return 1.0  # header missing or odd: fall back to a short pause
        # +0.5s safety margin; never wait longer than max_wait.
        return min(max(reset_at - time.time(), 0) + 0.5, max_wait)

    def _wait_for_rate_limit(self):
        """Sleep just long enough that calls are at least `min_interval` seconds apart."""
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self.min_interval:
            time.sleep(self.min_interval - elapsed)
        self._last_request_at = time.monotonic()

    @staticmethod
    def _describe_error(endpoint, status, data):
        """Turn the API's error JSON into a sentence a human can act on."""
        error = data.get("error") or {}
        code = error.get("code")
        friendly = {
            101: "Your API key is missing or invalid. Check EXCHANGERATE_API_KEY in .env.",
            104: "You've hit your plan's monthly request limit.",
            105: "Your plan doesn't include this feature.",
            106: "The API returned no results for that query.",
            201: "Invalid source (base) currency.",
            202: "One or more currency codes are invalid.",
            302: "Invalid date. Use YYYY-MM-DD.",
            401: "Invalid 'from' currency.",
            402: "Invalid 'to' currency.",
            403: "Invalid amount.",
        }.get(code)
        detail = error.get("info") or error.get("type") or "unknown error"
        message = friendly or detail
        if status == 429:
            message = "Rate limit hit (too many requests). Wait a bit, or check your monthly quota."
        return f"/{endpoint} failed (HTTP {status}, API code {code}): {message}"

    @staticmethod
    def _check_code(code):
        """Validate a currency code locally, so typos don't waste an API call."""
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z]{3}", code.strip()):
            raise ApiClientError(f"{code!r} is not a currency code. Use 3 letters, like USD or INR.")
        return code.strip().upper()

    @staticmethod
    def _strip_prefix(base, quotes):
        """The API returns {"USDINR": 83.2}; callers want {"INR": 83.2}."""
        return {pair[len(base):]: float(rate) for pair, rate in quotes.items()}


# Friendlier, more specific name for the same class. Both work:
#   from exchange_client import ApiClient
#   from exchange_client import ExchangeRateClient
ExchangeRateClient = ApiClient
