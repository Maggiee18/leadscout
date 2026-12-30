"""How the release check asks LeadScout to read a message. Used only by the check, never by the live app."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from scorer import extract_with_llm  # noqa: E402

MODEL = config.MODEL


def client():
    if not config.API_KEY:
        return None
    from openai import OpenAI
    return OpenAI(api_key=config.API_KEY, base_url=config.BASE_URL, timeout=config.LLM_TIMEOUT, max_retries=0)


def answer(client, message):
    return extract_with_llm(message, client, MODEL)
