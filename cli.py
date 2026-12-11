"""
Tiny CLI that proves the wrapper works end to end against the live API.

Usage:
    python cli.py demo                          # runs 3 real calls
    python cli.py rates USD INR EUR GBP         # live rates for a base
    python cli.py convert 100 USD INR           # convert an amount
    python cli.py history 2024-01-15 USD INR    # rates on a past date
    python cli.py fail                          # deliberate failure cases
"""

import sys
from datetime import datetime

from exchange_client import ApiClientError, ExchangeRateClient


def show_rates(data):
    when = data.get("date") or datetime.fromtimestamp(data["timestamp"]).strftime("%Y-%m-%d %H:%M")
    print(f"Rates for 1 {data['base']} ({when}):")
    for code, rate in sorted(data["rates"].items()):
        print(f"  {code}: {rate:,.4f}")


def show_conversion(data):
    print(f"{data['amount']:,.2f} {data['from']} = {data['result']:,.2f} {data['to']}"
          f"  (rate {data['rate']:.4f})")


def demo(client):
    print("--- 1. Live rates ---")
    show_rates(client.get_live_rates("USD", ["INR", "EUR", "GBP"]))
    print("\n--- 2. Convert ---")
    show_conversion(client.convert("USD", "INR", 250))
    print("\n--- 3. Historical ---")
    show_rates(client.get_historical_rates("2024-01-15", "USD", ["INR", "EUR"]))


def fail_cases():
    """Every case should print a readable ApiClientError, never a traceback."""
    cases = [
        ("bad currency code (caught locally)", lambda: ExchangeRateClient().convert("USD", "XX1", 10)),
        ("unknown currency (caught by API)", lambda: ExchangeRateClient().convert("USD", "ZZZ", 10)),
        ("bad date", lambda: ExchangeRateClient().get_historical_rates("15-01-2024")),
        ("bad API key", lambda: ExchangeRateClient(api_key="not-a-real-key").get_live_rates()),
    ]
    for label, call in cases:
        try:
            call()
            print(f"[UNEXPECTED SUCCESS] {label}")
        except ApiClientError as exc:
            print(f"[OK] {label}\n     -> {exc}")


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    command, args = argv[0], argv[1:]
    try:
        if command == "fail":
            fail_cases()
            return 0

        client = ExchangeRateClient()
        if command == "demo":
            demo(client)
        elif command == "rates":
            base = args[0] if args else "USD"
            show_rates(client.get_live_rates(base, args[1:] or None))
        elif command == "convert" and len(args) == 3:
            show_conversion(client.convert(args[1], args[2], args[0]))
        elif command == "history" and args:
            base = args[1] if len(args) > 1 else "USD"
            show_rates(client.get_historical_rates(args[0], base, args[2:] or None))
        elif command == "list":
            for code, name in sorted(client.list_currencies().items()):
                print(f"  {code}  {name}")
        else:
            print(__doc__)
            return 2
    except ApiClientError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
