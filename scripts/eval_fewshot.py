"""Compare zero-shot and few-shot extraction on a small labelled set.

Run:  python scripts/eval_fewshot.py          (needs GROQ_API_KEY in .env or the environment)

For each labelled inquiry it calls the model twice (without and with the worked examples) and
checks the fields that drive the score. It prints field accuracy for both modes and lists every
miss, so you can see exactly what the examples changed. The labels below are hand written:
check them yourself before trusting the numbers.
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openai import OpenAI  # noqa: E402

import config  # noqa: E402
from scorer import extract_with_llm  # noqa: E402

FIELDS = ["intent", "budget", "currency", "timeline_months", "financing", "property_type", "bedrooms"]

# (message, expected values for FIELDS); None means "should be empty"
CASES = [
    ("Want to buy a 2BHK in Gajuwaka, around 45 lakhs, loan not sanctioned yet, in 6 months.",
     {"intent": "buy", "budget": 4500000, "currency": "INR", "timeline_months": 6, "financing": "mortgage",
      "property_type": "Apartment", "bedrooms": 2}),
    ("Selling my independent house in Seethammadhara, expecting 1.5 crore, want to close in 3 months.",
     {"intent": "sell", "budget": 15000000, "currency": "INR", "timeline_months": 3, "financing": "unknown",
      "property_type": "House", "bedrooms": None}),
    ("Looking to rent a studio in Brooklyn under $1,800/month, moving ASAP.",
     {"intent": "rent", "budget": 1800, "currency": "USD", "timeline_months": 0, "financing": "unknown",
      "property_type": "Apartment", "bedrooms": None}),
    ("Investor here. Cash ready for a commercial shop in MVP Colony, up to 2 crore, this quarter.",
     {"intent": "invest", "budget": 20000000, "currency": "INR", "timeline_months": 3, "financing": "cash",
      "property_type": "Commercial", "bedrooms": None}),
    ("Hi, 3 bed villa in Goa, budget 3.2 cr, pre-approved, sometime in 3 to 6 months.",
     {"intent": "buy", "budget": 32000000, "currency": "INR", "timeline_months": 6, "financing": "preapproved",
      "property_type": "Villa", "bedrooms": 3}),
    ("Need a plot of land near Bhogapuram airport, 60 lakhs max, paying cash, within a year.",
     {"intent": "buy", "budget": 6000000, "currency": "INR", "timeline_months": 12, "financing": "cash",
      "property_type": "Plot", "bedrooms": None}),
    ("Just curious about prices in Rushikonda, no plans yet.",
     {"intent": "unknown", "budget": None, "currency": None, "timeline_months": None, "financing": "unknown",
      "property_type": None, "bedrooms": None}),
    ("Buying a 4 bedroom house in Dallas, $650k, mortgage pre-approved, need it in 1 month for school.",
     {"intent": "buy", "budget": 650000, "currency": "USD", "timeline_months": 1, "financing": "preapproved",
      "property_type": "House", "bedrooms": 4}),
    ("rent 1bhk flat in Madhurawada 15k per month from next month",
     {"intent": "rent", "budget": 15000, "currency": "INR", "timeline_months": 1, "financing": "unknown",
      "property_type": "Apartment", "bedrooms": 1}),
    ("We want to sell our 2 bedroom condo in Miami for about 420k, no rush, maybe next year.",
     {"intent": "sell", "budget": 420000, "currency": "USD", "timeline_months": 12, "financing": "unknown",
      "property_type": "Apartment", "bedrooms": 2}),
    ("Office space to buy in Hyderabad Hitech City, 5 crore, bank loan in process, 4 months.",
     {"intent": "buy", "budget": 50000000, "currency": "INR", "timeline_months": 4, "financing": "mortgage",
      "property_type": "Commercial", "bedrooms": None}),
    ("Looking for something in Vizag maybe 2 or 3 BHK, budget flexible, my number is 9876543210",
     {"intent": "buy", "budget": None, "currency": None, "timeline_months": None, "financing": "unknown",
      "property_type": "Apartment", "bedrooms": 2}),
]


def same(field, got, want):
    if want is None:
        return got in (None, "", [], "unknown") if field != "financing" else got == "unknown"
    if isinstance(want, (int, float)) and not isinstance(want, bool):
        try:
            return abs(float(got) - float(want)) <= max(1e-6, 0.01 * abs(float(want)))
        except (TypeError, ValueError):
            return False
    return str(got).lower() == str(want).lower()


def run(client, few_shot):
    correct, total, misses = 0, 0, []
    for i, (msg, want) in enumerate(CASES, 1):
        got = extract_with_llm(msg, client, config.MODEL, few_shot=few_shot)
        for f in FIELDS:
            total += 1
            if same(f, got.get(f), want[f]):
                correct += 1
            else:
                misses.append(f"  case {i} {f}: expected {want[f]!r}, got {got.get(f)!r}")
        time.sleep(float(os.getenv("EVAL_PAUSE", "2")))  # stay under the free tier per minute limit
    return correct, total, misses


def main():
    if not config.API_KEY:
        sys.exit("Set GROQ_API_KEY first.")
    client = OpenAI(api_key=config.API_KEY, base_url=config.BASE_URL, timeout=config.LLM_TIMEOUT)
    results = {}
    for label, few in (("zero-shot", False), ("few-shot", True)):
        c, t, misses = run(client, few)
        results[label] = (c, t)
        print(f"\n{label}: {c}/{t} fields correct ({100 * c / t:.1f}%)")
        print("\n".join(misses) or "  no misses")
    (z, t), (f, _) = results["zero-shot"], results["few-shot"]
    print(f"\nModel {config.MODEL}, {len(CASES)} labelled inquiries, {len(FIELDS)} fields each.")
    print(f"Few-shot changed field accuracy from {100 * z / t:.1f}% to {100 * f / t:.1f}%.")


if __name__ == "__main__":
    main()
