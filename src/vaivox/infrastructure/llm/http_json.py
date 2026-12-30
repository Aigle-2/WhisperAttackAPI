"""JSON-over-HTTP helpers shared by the language-model adapters (stdlib only)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from http.client import HTTPException, HTTPMessage
from ipaddress import ip_address
from typing import IO, Any
from urllib import error, parse, request

from vaivox.application.ports import LanguageModelError

_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_ERROR_CHARS = 300


class HttpStatusError(LanguageModelError):
    """The provider answered with an HTTP error status."""

    def __init__(self, status: int, detail: str) -> None:
        """Keep ``status`` so an adapter can react to it."""
        super().__init__(f"HTTP {status}: {detail}")
        self.status = status


class _NoRedirect(request.HTTPRedirectHandler):
    """Refuse redirects: urllib would resend the API key to the new host."""

    def redirect_request(
        self,
        req: request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> request.Request | None:
        return None


_OPENER = request.build_opener(_NoRedirect)


def is_loopback(url: str) -> bool:
    """Return whether ``url`` points at this machine."""
    host = parse.urlsplit(url).hostname or ""
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def post_json(
    url: str, headers: Mapping[str, str], payload: Mapping[str, Any], timeout: float
) -> dict[str, Any]:
    """POST ``payload`` and return the decoded JSON object.

    Raises:
        HttpStatusError: On an HTTP error status.
        LanguageModelError: On a network failure or a reply that is not a JSON object.
    """
    http_request = request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            # Some providers sit behind a filter that blocks urllib's default agent.
            "User-Agent": "VAIVOX",
            **headers,
        },
        method="POST",
    )
    try:
        with _OPENER.open(http_request, timeout=timeout) as response:
            body = response.read(_MAX_RESPONSE_BYTES)
    except error.HTTPError as http_error:
        with http_error:
            detail = http_error.read(_MAX_RESPONSE_BYTES).decode("utf-8", errors="replace")
        raise HttpStatusError(http_error.code, _error_message(detail)) from http_error
    except (OSError, HTTPException, ValueError) as failure:
        reason = getattr(failure, "reason", None) or failure
        raise LanguageModelError(f"request failed: {reason}") from failure
    try:
        decoded = json.loads(body)
    except ValueError as failure:
        raise LanguageModelError("the reply is not JSON") from failure
    if not isinstance(decoded, dict):
        raise LanguageModelError("the reply is not a JSON object")
    return decoded


def parse_choice(text: str, choices: Sequence[str]) -> str:
    """Extract the chosen id from a model's reply.

    Not every provider enforces a schema, so the reply may wrap the JSON object in reasoning
    or a code fence. Only an unambiguous answer counts: the last ``{"choice": ...}`` object,
    or a reply that is nothing but an id.

    Raises:
        LanguageModelError: If no allowed id can be read.
    """
    found: str | None = None
    for value in _json_objects(text):
        if isinstance(value.get("choice"), str):
            found = value["choice"]
    answer = (found if found is not None else text).strip().strip("\"'`.").upper()
    if answer not in choices:
        raise LanguageModelError(f"unusable answer: {_shorten(text) or '(empty)'}")
    return answer


def parse_object(text: str) -> dict[str, Any]:
    """Return the last JSON object of a model's reply.

    Raises:
        LanguageModelError: If there is none.
    """
    objects = _json_objects(text)
    if not objects:
        raise LanguageModelError(f"unusable answer: {_shorten(text) or '(empty)'}")
    return objects[-1]


def _json_objects(text: str) -> list[dict[str, Any]]:
    """Return the outermost JSON objects found in ``text``, in order."""
    decoder = json.JSONDecoder()
    objects: list[dict[str, Any]] = []
    position = text.find("{")
    while position != -1:
        try:
            value, end = decoder.raw_decode(text, position)
        except ValueError:
            end = position + 1
        else:
            objects.append(value)
        position = text.find("{", end)
    return objects


def choice_schema(choices: Sequence[str]) -> dict[str, Any]:
    """Return the JSON schema of a reply that picks one of ``choices``."""
    return {
        "type": "object",
        "properties": {"choice": {"type": "string", "enum": list(choices)}},
        "required": ["choice"],
        "additionalProperties": False,
    }


def _error_message(body: str) -> str:
    """Return the human-readable part of a provider's error body."""
    try:
        decoded = json.loads(body)
    except ValueError:
        return _shorten(body)
    if isinstance(decoded, list) and decoded:
        decoded = decoded[0]
    if isinstance(decoded, dict):
        detail = decoded.get("error", decoded)
        if isinstance(detail, dict):
            detail = detail.get("message", detail)
        return _shorten(str(detail))
    return _shorten(body)


def _shorten(text: str) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= _MAX_ERROR_CHARS:
        return collapsed
    return f"{collapsed[:_MAX_ERROR_CHARS]}..."
