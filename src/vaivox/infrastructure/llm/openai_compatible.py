"""Adapter for any provider that speaks the OpenAI chat-completions protocol."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from vaivox.application.ports import LanguageModelError
from vaivox.infrastructure.llm.http_json import (
    HttpStatusError,
    choice_schema,
    parse_choice,
    parse_object,
    post_json,
)

#: Statuses providers use for "I do not know this request field".
_UNSUPPORTED_FIELD_STATUSES = frozenset({400, 404, 415, 422, 501})


class OpenAICompatibleModel:
    """Ask a chat-completions endpoint to choose.

    The schema-enforced reply is optional in this protocol. It is requested first, and dropped
    for good once the provider has refused it and accepted the same request without it.
    """

    def __init__(
        self,
        *,
        name: str,
        model: str,
        base_url: str,
        api_key: str,
        timeout: float,
        effort: str = "",
        extra_body: Mapping[str, Any] | None = None,
    ) -> None:
        """Bind the endpoint; see :func:`~vaivox.infrastructure.llm.factory.create_model`."""
        self._name = name
        self._model = model
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._timeout = timeout
        self._effort = effort
        self._extra_body = dict(extra_body or {})
        self._schema_supported = True

    @property
    def name(self) -> str:
        """The provider and model, for status lines and telemetry."""
        return self._name

    def choose(self, system: str, user: str, choices: Sequence[str]) -> str:
        """Return the element of ``choices`` the model picked."""
        return parse_choice(self._ask(system, user, choice_schema(choices), self._timeout), choices)

    def generate(
        self, system: str, user: str, schema: Mapping[str, object], timeout: float
    ) -> dict[str, Any]:
        """Return the JSON object the model answered."""
        return parse_object(self._ask(system, user, schema, timeout))

    def _ask(self, system: str, user: str, schema: Mapping[str, object], timeout: float) -> str:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if self._effort:
            payload["reasoning_effort"] = self._effort
        payload |= self._extra_body
        return _message_text(self._post(payload, schema, timeout))

    def _post(
        self, payload: dict[str, Any], schema: Mapping[str, object], timeout: float
    ) -> dict[str, Any]:
        if self._schema_supported and "response_format" not in payload:
            response_format = {
                "type": "json_schema",
                "json_schema": {
                    "name": "reply",
                    "strict": True,
                    "schema": schema,
                },
            }
            try:
                return post_json(
                    self._url,
                    self._headers,
                    {**payload, "response_format": response_format},
                    timeout,
                )
            except HttpStatusError as error:
                if error.status not in _UNSUPPORTED_FIELD_STATUSES:
                    raise
            reply = post_json(self._url, self._headers, payload, timeout)
            self._schema_supported = False
            return reply
        return post_json(self._url, self._headers, payload, timeout)


def _message_text(reply: Mapping[str, Any]) -> str:
    try:
        content = reply["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise LanguageModelError("the reply holds no message") from error
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    raise LanguageModelError("the reply holds no text")
