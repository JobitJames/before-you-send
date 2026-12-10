"""Where the app runs, and the only place that may build an Anthropic client.

Public mode is the default. Local mode is a server-side setting on the machine that runs the app:

    set BEFORE_YOU_SEND_MODE=local        (Windows, current terminal)
    export BEFORE_YOU_SEND_MODE=local     (macOS, Linux)

There is no visitor toggle. In public mode every path that would call Anthropic is refused here, on the
server, even if ANTHROPIC_API_KEY is present. In local mode the key comes only from the environment of
the machine running the app. It is never read from the page, stored, logged or shown.
"""
from __future__ import annotations

import os

MODE_VAR = "BEFORE_YOU_SEND_MODE"
KEY_VAR = "ANTHROPIC_API_KEY"


class ClaudeUnavailable(Exception):
    """A Claude call was refused. The message is safe to show: it never contains the key."""


def mode() -> str:
    return "local" if os.environ.get(MODE_VAR, "").strip().lower() == "local" else "public"


def is_local() -> bool:
    return mode() == "local"


def key_present() -> bool:
    """Whether a key is set, for local-mode status messages. Never returns the key."""
    return is_local() and bool(os.environ.get(KEY_VAR, "").strip())


def make_client():
    """An Anthropic client, or ClaudeUnavailable with a message that is safe to show."""
    if not is_local():
        raise ClaudeUnavailable("Reading documents with Claude is turned off on this public deployment. "
                                "It runs only on a local copy of the app, with your own API key.")
    key = os.environ.get(KEY_VAR, "").strip()
    if not key:
        raise ClaudeUnavailable(f"{KEY_VAR} is not set on this computer. Set it in your environment, "
                                "then restart the app.")
    import anthropic
    return anthropic.Anthropic(api_key=key)


def explain_api_error(err: Exception) -> str:
    """Map an SDK error to a message that names the problem without echoing request data or the key."""
    try:
        import anthropic
    except ImportError:  # pragma: no cover
        return "The request to Anthropic failed."
    if isinstance(err, anthropic.AuthenticationError):
        return (f"Anthropic rejected the API key (401). Check {KEY_VAR} in this computer's environment, "
                "then restart the app.")
    if isinstance(err, anthropic.PermissionDeniedError):
        return "The API key does not have permission for this model (403)."
    if isinstance(err, anthropic.RateLimitError):
        return "Anthropic's rate limit was reached (429). Wait a minute and try again."
    if isinstance(err, anthropic.BadRequestError):
        return "Anthropic could not accept this document (400). Try a smaller or clearer file."
    if isinstance(err, anthropic.APIStatusError):
        return f"Anthropic returned an error ({err.status_code}). Try again later."
    if isinstance(err, anthropic.APIConnectionError):
        return "Could not reach Anthropic. Check this computer's internet connection."
    return f"The request to Anthropic failed ({type(err).__name__})."
