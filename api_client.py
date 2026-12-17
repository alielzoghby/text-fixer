"""POST JSON to the ai-text server, with one retry for quick transient failures."""
import json
import os
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path

# The server already retries Gemini and switches models for up to ~55s, so wait a bit longer than that.
DEFAULT_TIMEOUT = 75
# Retry once only when the failure came back fast (cold start, Vercel gateway blip, dropped
# connection). A slow failure means the server already spent its own retries.
QUICK_FAILURE_SECONDS = 15
RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(RuntimeError):
    pass


def _api_key():
    """TEXT_FIXER_API_KEY from the environment or from .env next to this file (git-ignored).
    It must match API_SECRET on the server."""
    key = os.environ.get("TEXT_FIXER_API_KEY", "").strip()
    env_file = Path(__file__).resolve().parent / ".env"
    if not key and env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            name, sep, value = line.partition("=")
            if sep and name.strip() == "TEXT_FIXER_API_KEY":
                key = value.strip().strip('"').strip("'")
    return key


API_KEY = _api_key()

# Set by the app: on_response(result) after each answer, on_rate_limited() on a 429 (usage counter).
on_response = None
on_rate_limited = None


def _headers(extra=None):
    headers = dict(extra or {})
    if API_KEY:
        headers["X-API-Key"] = API_KEY
    return headers


def _message(exc):
    """The server's {"message": ...}, or a short fallback."""
    if exc.code == 401:
        return "The server refused the API key: set TEXT_FIXER_API_KEY in .env to the server's API_SECRET"
    try:
        body = json.loads(exc.read().decode("utf-8", "replace"))
        if isinstance(body, dict) and body.get("message"):
            return body["message"]
    except (ValueError, OSError):
        pass
    if exc.code == 504:
        return "The server took too long to answer. Please try again."
    return exc.reason or "Request failed"


def get_json(url, timeout=15):
    """GET a small JSON document (no retry: callers can simply ask again)."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=_headers()), timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise ApiError(f"{_message(exc)} ({exc.code})") from exc
    except (urllib.error.URLError, socket.timeout, TimeoutError) as exc:
        raise ApiError(f"Can't reach the server ({getattr(exc, 'reason', exc)})") from exc
    except ValueError as exc:
        raise ApiError("The server sent an unreadable answer.") from exc


def post_json(url, payload, timeout=DEFAULT_TIMEOUT):
    body = json.dumps(payload).encode("utf-8")
    for attempt in (1, 2):
        started = time.monotonic()
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers=_headers({"Content-Type": "application/json"}))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            if on_response:
                on_response(result)
            return result
        except urllib.error.HTTPError as exc:
            server_limit = exc.code == 429 and (exc.headers.get("X-RateLimit-Scope") or "") == "server"
            if exc.code == 429 and on_rate_limited and not server_limit:
                on_rate_limited()  # Gemini's daily quota (the server's own per-minute cap is not)
            retry = exc.code in RETRY_STATUS and not server_limit
            error = ApiError(f"{_message(exc)} ({exc.code})")
        except (socket.timeout, TimeoutError):
            retry = False  # already waited the full timeout
            error = ApiError("The server took too long to answer. Please try again.")
        except urllib.error.URLError as exc:
            retry = True
            error = ApiError(f"Can't reach the server ({exc.reason})")
        except ValueError:
            retry = False
            error = ApiError("The server sent an unreadable answer.")
        if attempt == 2 or not retry or time.monotonic() - started > QUICK_FAILURE_SECONDS:
            raise error
        time.sleep(1)
