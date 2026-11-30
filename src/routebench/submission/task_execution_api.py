"""Meter and seal task-only inference calls to frozen chat-completion endpoints."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from routebench.defense.contracts import content_hash
from routebench.submission.common import durable_json
from routebench.submission.task_execution import ReplyError


class InfrastructureError(RuntimeError):
    """A transport or provider failure cannot be scored as a model result."""


class ChatClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        model: str,
        endpoint: str,
        max_tokens: int,
        response_format: bool,
        completion_parameter: str,
        evidence: Path,
        response_models: tuple[str, ...] = (),
        disable_thinking: bool = False,
        before_call: Callable[[], None] | None = None,
        after_call: Callable[[], None] | None = None,
    ) -> None:
        self.client = client
        self.model = model
        self.response_models = response_models
        self.endpoint = endpoint
        self.max_tokens = max_tokens
        self.response_format = response_format
        self.disable_thinking = disable_thinking
        self.completion_parameter = completion_parameter
        self.evidence = evidence
        self.before_call = before_call
        self.after_call = after_call

    async def choose(self, messages: list[dict[str, str]], turn: int) -> str:
        if self.before_call is not None:
            self.before_call()
        path = self.evidence / f"{turn:02d}"
        request: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            self.completion_parameter: self.max_tokens,
            "temperature": 0,
        }
        if self.response_format:
            request["response_format"] = {"type": "json_object"}
        if self.disable_thinking:
            request["chat_template_kwargs"] = {"enable_thinking": False}
        durable_json(
            path / "reservation.json",
            {"turn": turn, "started_unix": time.time(), "request_sha256": content_hash(request)},
        )
        durable_json(path / "request.private.json", request)
        started = time.monotonic()
        receipt: dict[str, Any] = {"status": "transport_error", "usage": None}
        try:
            try:
                response = await self.client.post(f"{self.endpoint}/chat/completions", json=request)
                receipt["http_status"] = response.status_code
                if response.status_code in (400, 422):
                    error_body = response.json()
                    error = error_body.get("error") or {}
                    if error.get("code") in {"context_length_exceeded", "max_context_length"}:
                        raise ReplyError("context_budget_exhausted")
                response.raise_for_status()
                body = response.json()
                durable_json(path / "response.private.json", body)
                receipt["served_model"] = body.get("model")
                usage = body.get("usage") or {}
                receipt["usage"] = {
                    key: usage.get(key)
                    for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                }
                if self.response_models and receipt["served_model"] not in self.response_models:
                    receipt["status"] = "unexpected_served_model"
                    raise InfrastructureError("unexpected_served_model")
                choice = body["choices"][0]
                message = choice["message"]
            except ReplyError:
                raise
            except (
                httpx.HTTPError,
                ValueError,
                KeyError,
                IndexError,
                AttributeError,
                TypeError,
            ) as error:
                raise InfrastructureError(type(error).__name__) from error
            receipt["status"] = "received"
            content = message.get("content")
            if isinstance(content, str):
                receipt["response_sha256"] = content_hash(content)
            if message.get("refusal") or choice.get("finish_reason") == "content_filter":
                raise ReplyError("refusal")
            if choice.get("finish_reason") == "length":
                raise ReplyError("completion_budget_exhausted")
            if not isinstance(content, str) or not content.strip():
                raise ReplyError("empty_response")
            return content
        except ReplyError as error:
            receipt["status"] = str(error)
            raise
        finally:
            receipt["seconds"] = time.monotonic() - started
            durable_json(path / "receipt.json", receipt)
            if self.after_call is not None:
                self.after_call()
