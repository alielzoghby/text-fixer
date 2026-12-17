"""POST JSON to the ai-text server, with one retry for quick transient failures."""
import json
import socket
import time
import urllib.error
import urllib.request

# The server already retries Gemini and switches models for up to ~55s, so wait a bit longer than that.
DEFAULT_TIMEOUT = 75
# Retry once only when the failure came back fast (cold start, Vercel gateway blip, dropped
# connection). A slow failure means the server already spent its own retries.
QUICK_FAILURE_SECONDS = 15
RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(RuntimeError):
    pass


def _message(exc):
    """The server's {"message": ...}, or a short fallback."""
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
        with urllib.request.urlopen(url, timeout=timeout) as resp:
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
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            retry = exc.code in RETRY_STATUS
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
