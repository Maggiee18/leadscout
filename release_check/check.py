"""The release check: blocks a change that makes an app's AI answers worse.

It asks the changed app every labelled test case and compares the score with the one approved on the main
branch. The change brings the code. Main brings the cases, the right answers and the score to beat, so a
change can't lower its own bar.

  python release_check/check.py check --base ../main   does this change score well enough?
  python release_check/check.py approve                save today's score as the one to beat
  python release_check/check.py noise --first 12       how much does the score move on its own?

Each app has a release_check folder with a copy of this file and:
  cases.json     invented messages with the right answers
  app.py         MODEL, client() and answer(client, message), which returns the app's fields
  approved.json  the approved score and the replies behind it, written by "approve"

A reply is reused while the model, prompt and message stay the same, so an unrelated change costs nothing.
It needs only Python itself and whatever the app uses to call its model.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

MAX_DROP = 2  # points; a bigger drop blocks the change
MAX_FIELD_DROP = 4  # points on any one field, which the total can hide: 2 answers out of 50 cases
TRIES = 4
LONGEST_WAIT = 120  # seconds; a longer one means the day's allowance is used up

PASSED, BLOCKED, UNFINISHED = 0, 1, 2


class Unfinished(Exception):
    """The model couldn't be asked, so there is no score. Never counted as a wrong answer or as a pass."""


class Problem(Exception):
    """The files aren't ready to be checked."""


# ---------- Marking ----------

def same(got, want):
    """Numbers may differ by 1%. An empty label accepts anything that means "not given"."""
    if want is None:
        return got in (None, "", "unknown") or got == []
    if isinstance(want, int | float) and not isinstance(want, bool):
        if isinstance(got, bool):
            return False
        try:
            return abs(float(got) - want) <= 0.01 * abs(want)
        except (TypeError, ValueError):
            return False
    return str(got).lower() == str(want).lower()


def shown(value):
    """Model text is untrusted: one short line that can't become HTML, Markdown or a GitHub command."""
    kept = "".join(c if c.isascii() and (c.isalnum() or c in " .,-+_$/") else "?" for c in str(value))
    return f"`{kept[:60] or 'empty'}`"


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def cases_id(cases):
    return fingerprint([cases["fields"], cases["cases"]])


# ---------- Files ----------

def read(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def write(path, data):
    """Written beside the file and then moved, so a stopped run never leaves half a file."""
    part = path.with_suffix(".part")
    part.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    part.replace(path)


def files(root):
    return Path(root).resolve() / "release_check"


def cache_file(args):
    return Path(args.cache) if args.cache else files(args.change) / "check-cache.json"


def load_app(root):
    """The app's own code, from the version being checked."""
    path = files(root) / "app.py"
    if not path.exists():
        raise Problem("release_check/app.py is missing.")
    spec = importlib.util.spec_from_file_location("app_under_check", path)
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return app


def ready(root):
    """The approved score must belong to the cases beside it, or the next change would have no fair bar."""
    cases, approved = read(files(root) / "cases.json"), read(files(root) / "approved.json")
    if not cases:
        raise Problem("release_check/cases.json is missing.")
    if not approved:
        raise Problem("release_check/approved.json is missing. Run: python release_check/check.py approve")
    if approved["cases"] != cases_id(cases):
        raise Problem("The test cases changed after the score was approved. "
                      "Run: python release_check/check.py approve")
    return cases, approved


# ---------- Asking the model ----------

class Asker:
    """Stands in for the app's client. Reuses a known reply, or asks the model and remembers the answer."""

    def __init__(self, app, known, pause, cache=None):
        self.app, self.known, self.pause, self.cache = app, known, pause, cache
        self.real, self.used, self.asked, self.problem = None, {}, 0, None
        self.new = (read(cache) if cache else None) or {}
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
        self.start_case()

    def start_case(self):
        self.seen = {}

    def create(self, **request):
        name = fingerprint(request)
        turn = self.seen[name] = self.seen.get(name, 0) + 1  # an app may ask the same thing twice
        name = f"{name}-{turn}"
        reply = self.known.get(name, self.new.get(name))
        if reply is None:
            reply = self.new[name] = self.ask(request)
            if self.cache:
                write(self.cache, self.new)
        self.used[name] = reply
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))])

    def stop(self, why):
        self.problem = why  # remembered here, because the app may swallow the exception
        raise Unfinished(why)

    def ask(self, request):
        if self.problem:
            self.stop(self.problem)
        self.real = self.real or self.app.client()
        if self.real is None:
            self.stop("This change needs new answers from the model, and there is no provider key here. Pull "
                      "requests from forks never get one, so the owner has to run this check.")
        for attempt in range(1, TRIES + 1):
            if self.asked:
                time.sleep(self.pause)  # stays under the provider's limit per minute
            self.asked += 1
            try:
                return self.real.chat.completions.create(**request).choices[0].message.content or ""
            except Exception as exc:
                # Only the kind of error is reported. A provider's own words could quote a key.
                status = getattr(exc, "status_code", None)
                wait = self.wait(exc, attempt)
                if wait > LONGEST_WAIT:
                    self.stop(f"The provider's limit is used up. Try again in {round(wait / 60)} minutes. "
                              "The answers so far are kept.")
                if status is not None and status != 429 and status < 500:
                    self.stop(f"The provider refused the call (HTTP {status}).")
                if attempt == TRIES:
                    self.stop(f"The provider kept failing ({f'HTTP {status}' if status else type(exc).__name__}).")
                time.sleep(wait)

    @staticmethod
    def wait(exc, attempt):
        headers = getattr(getattr(exc, "response", None), "headers", None) or {}
        try:
            return float(headers.get("retry-after"))
        except (TypeError, ValueError):
            return 5 * attempt


def score(app, cases, asker):
    """{case id: {field: what the app said}} for every wrong field."""
    wrong = {}
    for case in cases["cases"]:
        asker.start_case()
        try:
            got = app.answer(asker, case["message"])
        except Unfinished:
            raise
        except Exception:
            got = None  # a reply the app can't read is wrong in every field
        if asker.problem:
            raise Unfinished(asker.problem)
        missed = {f: "no readable answer" if got is None else str(got.get(f))[:60] for f in cases["fields"]
                  if got is None or not same(got.get(f), case["expected"][f])}
        if missed:
            wrong[str(case["id"])] = missed
    total = len(cases["cases"]) * len(cases["fields"])
    return {"cases": cases_id(cases), "model": app.MODEL, "date": datetime.now(timezone.utc).date().isoformat(),  # noqa: UP017
            "correct": total - sum(map(len, wrong.values())), "total": total, "wrong": wrong,
            "replies": dict(asker.used)}


def percent(result):
    return 100 * result["correct"] / result["total"]


# ---------- Commands ----------

def say(text):
    print(text)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as summary:
            summary.write(text + "\n")


def misses(cases, wrong, ignore):
    labels = {str(c["id"]): c["expected"] for c in cases["cases"]}
    return [f"- case {i} {field}: expected {shown(labels[i][field])}, got {shown(got)}"
            for i, fields in wrong.items() for field, got in fields.items() if field not in ignore.get(i, {})]


def lost(before, after, field):
    """How many more answers are wrong in one field."""
    def wrong(result):
        return sum(field in fields for fields in result["wrong"].values())
    return wrong(after) - wrong(before)


def check(args):
    own_cases, own_approved = ready(args.change)
    base = args.base or args.change
    first = read(files(base) / "approved.json") is None
    if first:
        say("Main has no approved score yet, so this change is checked against its own.")
    cases, approved = (own_cases, own_approved) if first else ready(base)
    app = load_app(args.change)
    asker = Asker(app, approved["replies"], args.pause, cache_file(args))
    result = score(app, cases, asker)
    if args.save:
        write(Path(args.save), result)

    drop = approved["correct"] - result["correct"]
    worse = {f: n for f in cases["fields"]
             if 100 * (n := lost(approved, result, f)) > MAX_FIELD_DROP * len(cases["cases"])}
    blocked = bool(worse) or 100 * drop > MAX_DROP * result["total"]
    say(f"## Release check: {'BLOCKED' if blocked else 'passed'}\n")
    say("| | Model | Right | Score |\n|---|---|---|---|")
    for name, r in (("Approved", approved), ("This change", result)):
        say(f"| {name} | {shown(r['model'])} | {r['correct']} of {r['total']} | {percent(r):.1f}% |")
    say(f"\nA drop of more than {MAX_DROP} points in total, or {MAX_FIELD_DROP} points in any one field, is blocked. "
        f"New calls to the model: {asker.asked}.")
    for field, n in worse.items():
        say(f"\n**`{field}` lost {n} right answers out of {len(cases['cases'])}.**")
    for title, lines in (("Got worse", misses(cases, result["wrong"], approved["wrong"])),
                         ("Got better", misses(cases, approved["wrong"], result["wrong"]))):
        if lines:
            say(f"\n### {title}\n" + "\n".join(lines))
    if own_approved["cases"] == approved["cases"] and own_approved["correct"] < approved["correct"]:
        say(f"\n**Look twice:** merging this also lowers the approved score to {percent(own_approved):.1f}%.")
    return BLOCKED if blocked else PASSED


def approve(args):
    cases = read(files(args.change) / "cases.json")
    if not cases:
        raise Problem("release_check/cases.json is missing.")
    if cases.get("labels_checked") is not True:
        raise Problem("A person has to check every label first. Then set labels_checked to true in cases.json.")
    app, path = load_app(args.change), files(args.change) / "approved.json"
    asker = Asker(app, (read(path) or {}).get("replies", {}), args.pause, cache_file(args))
    result = score(app, cases, asker)
    write(path, result)
    say(f"Approved {result['correct']} of {result['total']} ({percent(result):.1f}%) with {shown(result['model'])}. "
        f"New calls to the model: {asker.asked}.")
    if result["wrong"]:
        say("\nStill wrong:\n" + "\n".join(misses(cases, result["wrong"], {})))
    return PASSED


def noise(args):
    cases = read(files(args.change) / "cases.json")
    if not cases:
        raise Problem("release_check/cases.json is missing.")
    some = {**cases, "cases": cases["cases"][:args.first]}
    app, scores = load_app(args.change), []
    known = {**(read(cache_file(args)) or {}),
             **(read(files(args.change) / "approved.json") or {}).get("replies", {})}
    for turn in range(args.times):
        result = score(app, some, Asker(app, known if turn == 0 else {}, args.pause))
        scores.append(percent(result))
        say(f"Round {turn + 1}: {result['correct']} of {result['total']} ({scores[-1]:.1f}%)")
        if turn + 1 < args.times:
            time.sleep(args.pause)
    say(f"With nothing changed, the score moved by {max(scores) - min(scores):.1f} points.")
    return PASSED


def main(argv=None):
    parser = argparse.ArgumentParser(description="Blocks a change that makes an app's AI answers worse.")
    parser.add_argument("command", choices=["check", "approve", "noise"])
    parser.add_argument("--change", default=".", help="the version to check (this folder)")
    parser.add_argument("--base", help="a copy of the main branch, which holds the score to beat")
    parser.add_argument("--save", help="check: also write the new result here, ready to approve")
    parser.add_argument("--cache", help="where to keep replies from an unfinished run")
    parser.add_argument("--pause", type=float, default=12, help="seconds between calls")
    parser.add_argument("--times", type=int, default=3, help="noise: how many rounds")
    parser.add_argument("--first", type=int, help="noise: use only the first cases")
    args = parser.parse_args(argv)
    try:
        return {"check": check, "approve": approve, "noise": noise}[args.command](args)
    except Problem as problem:
        say(f"## Release check: BLOCKED\n\n{problem}")
        return BLOCKED
    except Unfinished as problem:
        say(f"## Release check: not finished, so not passed\n\n{problem}")
        return UNFINISHED


if __name__ == "__main__":
    sys.exit(main())
