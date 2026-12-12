"""Small wrapper around the Claude API for JSON-shaped answers."""
import json
import logging
import os

from . import config

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


_client = None


def available():
    """True if credentials look configured (API key, auth token or `ant auth login` profile)."""
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    return os.path.isdir(os.path.expanduser("~/.config/anthropic"))


def client():
    global _client
    if _client is None:
        import anthropic
        # A reader or a time-limited scheduled run is waiting: fail a stuck
        # call after a minute instead of the SDK's default ten.
        _client = anthropic.Anthropic(timeout=60.0, max_retries=2)
    return _client


def ask_json(system, prompt, schema, effort="low", max_tokens=8000):
    """Send one request and return the parsed JSON object matching `schema`."""
    import anthropic
    try:
        resp = client().beta.messages.create(
            model=config.model(),
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort,
                           "format": {"type": "json_schema", "schema": schema}},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError as e:
        raise LLMError(f"rate limited: {e}") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"API error {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise LLMError(f"connection error: {e}") from e
    if resp.stop_reason == "refusal":
        raise LLMError("model declined the request")
    if resp.stop_reason == "max_tokens":
        raise LLMError("response was cut off")
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if text is None:
        raise LLMError("no text in response")
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError(f"bad JSON: {e}") from e
