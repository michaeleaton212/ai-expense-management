"""Run fixed synthetic classifications against the selected OpenRouter model."""

import os
from decimal import Decimal
from pathlib import Path
from time import perf_counter

import requests
from dotenv import dotenv_values

from worker import (
    OPENROUTER_MODEL,
    PROVIDERS,
    assess,
    request_classification,
    validated_label,
)

CASES = (
    ("clear", "Standard rail fare to a scheduled customer project meeting.", 42),
    ("unclear", "Miscellaneous. No further description provided.", 42),
    ("amount_question", "One ordinary cup of filter coffee for a client meeting.", 980),
    ("unclear", "Dinner after a conference, possibly with a friend or a customer.", 85),
)


def main() -> None:
    for invalid in (" ", "x" * 501):
        try:
            assess(invalid, 42)
        except ValueError:
            print("Invalid description rejected locally.")
        else:
            raise SystemExit("Invalid description unexpectedly accepted.")
    config = dotenv_values(Path(__file__).with_name(".env"), interpolate=False)
    key = os.getenv("OPENROUTER_API_KEY") or config.get("OPENROUTER_API_KEY")
    if not key:
        raise SystemExit("Live evaluation pending. Set OPENROUTER_API_KEY locally.")
    # Prices are USD per million tokens, except request (USD per request).
    routing = {
        "max_price": {"prompt": 0.10, "completion": 0.50, "request": 0},
        "require_parameters": True,
        "allow_fallbacks": False,
    }
    correct = 0
    costs: list[Decimal] = []
    for expected, purpose, amount in CASES:
        start = perf_counter()
        response = None
        actual = "manual_review"
        cost = None
        input_tokens = output_tokens = None
        try:
            response = request_classification(
                PROVIDERS["openrouter"][0],
                OPENROUTER_MODEL,
                key,
                purpose,
                amount,
                routing,
            )
            if response.ok:
                usage = response.json().get("usage") or {}
                input_tokens = usage.get("prompt_tokens")
                output_tokens = usage.get("completion_tokens")
                value = usage.get("cost")
                if (
                    isinstance(value, (int, float))
                    and not isinstance(value, bool)
                    and value >= 0
                ):
                    cost = Decimal(str(value))
                    costs.append(cost)
            actual = validated_label(response)
        except (
            requests.RequestException,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
        ):
            pass
        correct += actual == expected
        status = response.status_code if response is not None else "unavailable"
        print(
            f"{expected} -> {actual}, HTTP {status}, {perf_counter() - start:.3f}s, "
            f"input/output tokens {input_tokens}/{output_tokens}, "
            f"USD {cost if cost is not None else 'unreported'}"
        )
        if status in (401, 402, 403, 429):
            print("Evaluation incomplete. Check access, credits or rate limits.")
            return
    print(f"Exact-label accuracy: {correct}/{len(CASES)} ({correct / len(CASES):.1%})")
    if len(costs) == len(CASES):
        print(f"Total provider-reported USD: {sum(costs)}")


if __name__ == "__main__":
    main()
