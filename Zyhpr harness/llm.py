# The one HTTP call to an OpenAI-compatible /chat/completions endpoint (hand-written, urllib only).
import json
import os
import time
import urllib.error
import urllib.request

MAX_RETRY_WAIT = 4.5  # contract: total 429 back-off must stay <= 5 s


# Any failure talking to the model. The message is shown to the user as-is.
class LLMError(Exception):
    pass


def call_llm(messages, tools=None):
    base_url = os.environ.get("LLM_BASE_URL", "")
    model = os.environ.get("LLM_MODEL", "")
    if not base_url or not model:
        raise LLMError("Error: please set LLM_BASE_URL and LLM_MODEL (see .env.example).")
    url = base_url.rstrip("/") + "/chat/completions"
    body = {"model": model, "messages": messages}
    if tools:
        body["tools"] = tools
    if os.environ.get("LLM_REASONING_EFFORT"):  # /effort; only sent when chosen
        body["reasoning_effort"] = os.environ["LLM_REASONING_EFFORT"]
    headers = {
        "Content-Type": "application/json",
        "Authorization": "Bearer " + os.environ.get("LLM_API_KEY", ""),
        "User-Agent": "zyhpr-harness/0.1",  # some providers block Python's default UA
    }
    try:
        timeout = float(os.environ.get("LLM_REQUEST_TIMEOUT") or 120)
    except ValueError:
        timeout = 120.0

    waited, delay = 0.0, 1.0
    while True:
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 429 and waited + delay <= MAX_RETRY_WAIT:
                time.sleep(delay)
                waited += delay
                delay *= 2
                continue
            if e.code == 400 and body.pop("reasoning_effort", None):
                continue  # this provider doesn't take reasoning_effort: retry once without it
            raise LLMError("API error %d: %s" % (e.code, _error_message(e)))
        except urllib.error.URLError as e:
            raise LLMError("Error: could not reach %s (%s)" % (url, e.reason))
        except (OSError, ValueError) as e:  # timeouts, resets, bad JSON
            raise LLMError("Error: request to %s failed (%s)" % (url, e))


def _error_message(e):
    try:
        raw = e.read().decode("utf-8", errors="replace")
    except OSError:
        return e.reason or ""
    try:
        err = json.loads(raw).get("error")
        if isinstance(err, dict):
            return err.get("message") or raw
        return str(err or raw)
    except (ValueError, AttributeError):
        return raw[:500] or str(e.reason)
