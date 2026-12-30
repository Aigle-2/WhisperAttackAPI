"""Adapter for the Anthropic Messages protocol."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from vaivox.application.ports import LanguageModelError
from vaivox.infrastructure.llm.http_json import (
    choice_schema,
    parse_choice,
    parse_object,
    post_json,
)

_API_VERSION = "2023-06-01"
#: Room for the model's reasoning; the answer itself is a dozen tokens.
_CHOICE_MAX_TOKENS = 2000
_GENERATE_MAX_TOKENS = 8000


class AnthropicModel:
    """Ask a Messages endpoint to choose, with the reply schema enforced."""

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
        self._url = f"{base_url.rstrip('/')}/messages"
        self._headers = {"anthropic-version": _API_VERSION}
        if api_key:
            self._headers["x-api-key"] = api_key
        self._timeout = timeout
        self._effort = effort
        self._extra_body = dict(extra_body or {})

    @property
    def name(self) -> str:
        """The provider and model, for status lines and telemetry."""
        return self._name

    def choose(self, system: str, user: str, choices: Sequence[str]) -> str:
        """Return the element of ``choices`` the model picked."""
        text = self._ask(system, user, choice_schema(choices), self._timeout, _CHOICE_MAX_TOKENS)
        return parse_choice(text, choices)

    def generate(
        self, system: str, user: str, schema: Mapping[str, object], timeout: float
    ) -> dict[str, Any]:
        """Return the JSON object the model answered."""
        return parse_object(self._ask(system, user, schema, timeout, _GENERATE_MAX_TOKENS))

    def _ask(
        self,
        system: str,
        user: str,
        schema: Mapping[str, object],
        timeout: float,
        max_tokens: int,
    ) -> str:
        output_config: dict[str, Any] = {"format": {"type": "json_schema", "schema": schema}}
        if self._effort:
            output_config["effort"] = self._effort
        payload = {
            "model": self._model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": output_config,
        } | self._extra_body
        reply = post_json(self._url, self._headers, payload, timeout)
        # A refused or truncated reply can still carry text; it is not an answer.
        if reply.get("stop_reason") != "end_turn":
            raise LanguageModelError(f"the model stopped early ({reply.get('stop_reason')})")
        blocks = reply.get("content")
        if not isinstance(blocks, list):
            raise LanguageModelError("the reply holds no content")
        return "".join(
            block["text"]
            for block in blocks
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
