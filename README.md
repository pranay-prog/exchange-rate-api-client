# Exchange Rate Client

A small, reliable Python wrapper around the [exchangerate.host](https://exchangerate.host) API.
It returns plain Python dicts, raises a single `ApiClientError` with a readable message
when anything goes wrong, and retries temporary failures (timeouts, 5xx) twice.

## 1. Get an API key

1. Sign up for the free plan at https://exchangerate.host (no credit card).
2. Copy the access key from your dashboard.

> The free plan allows about **100 requests per month**, so test sparingly.
> `python cli.py demo` uses 3 requests.

## 2. Install

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
```

## 3. Add your key

```bash
copy .env.example .env        # macOS/Linux: cp .env.example .env
```

Open `.env` and replace `your_key_here` with your key. `.env` is in `.gitignore`,
so it is never committed.

## 4. Run the CLI

```bash
python cli.py demo                         # live rates + convert + historical
python cli.py rates USD INR EUR            # live rates for a base currency
python cli.py convert 100 USD INR          # convert an amount
python cli.py history 2024-01-15 USD INR   # rates on a past date
python cli.py list                         # all supported currencies
python cli.py fail                         # deliberate failure cases
```

## Using the client in your own code

```python
from exchange_client import ExchangeRateClient, ApiClientError

client = ExchangeRateClient()
try:
    result = client.convert("USD", "INR", 100)
    print(result["result"])
except ApiClientError as e:
    print("Could not convert:", e)
```

| Method | Returns |
|---|---|
| `list_currencies()` | `{"USD": "United States Dollar", ...}` |
| `get_live_rates(base, symbols)` | `{"base", "timestamp", "rates": {"INR": 84.5}}` |
| `convert(from, to, amount)` | `{"from", "to", "amount", "rate", "result"}` |
| `get_historical_rates(date, base, symbols)` | `{"date", "base", "rates": {...}}` |

## How errors are handled

| Problem | What happens |
|---|---|
| Timeout / no connection | Retried 2 times (1s, then 2s wait), then `ApiClientError` |
| HTTP 5xx | Retried 2 times, then `ApiClientError` |
| HTTP 429 (too many requests, ~1/second on free plan) | Retried 2 times with a wait, then `ApiClientError` |
| Bad key, bad currency, quota hit | `ApiClientError` straight away (retrying won't help) |
| Typo like `"US"` or a bad date | `ApiClientError` before any request is sent |
| Response isn't JSON | `ApiClientError` |
