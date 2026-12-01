"""Meter and seal task-only inference calls to frozen chat-completion endpoints."""

from __future__ import annotations

import asyncio
import json
import os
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

    def __init__(self, message: str, *, retryable: bool = True, retry_after_seconds: float = 0):
        super().__init__(message)
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds


class ChatClient:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        model: str,
        endpoint: str,
        max_tokens: int,
        response_format: bool | str,
        completion_parameter: str,
        evidence: Path,
        response_models: tuple[str, ...] = (),
        disable_thinking: bool = False,
        thinking_mode: str | None = None,
        stream: bool = False,
        call_deadline_seconds: float = 600,
        react: bool = False,
        before_call: Callable[[], None] | None = None,
        after_call: Callable[[], None] | None = None,
    ) -> None:
        if thinking_mode is not None and (
            not isinstance(thinking_mode, str) or thinking_mode not in {"enabled", "disabled"}
        ):
            raise ValueError("thinking_mode must be enabled or disabled")
        if thinking_mode is not None and disable_thinking:
            raise ValueError("thinking_mode cannot be combined with disable_thinking")
        self.client = client
        self.model = model
        self.response_models = response_models
        self.endpoint = endpoint
        self.max_tokens = max_tokens
        self.response_format = response_format
        self.react = react
        self.disable_thinking = disable_thinking
        self.thinking_mode = thinking_mode
        self.stream = stream
        self.call_deadline_seconds = call_deadline_seconds
        self.completion_parameter = completion_parameter
        self.evidence = evidence
        self.before_call = before_call
        self.after_call = after_call

    async def stream_body(
        self, response: httpx.Response, path: Path, receipt: dict[str, Any]
    ) -> dict[str, Any]:
        parts: list[str] = []
        reasoning: list[str] = []
        refusal: list[str] = []
        finish = None
        model = None
        started = time.monotonic()
        chunks = 0
        try:
            with (path / "stream.private.jsonl").open("x") as journal:
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    if not payload:
                        continue
                    item = json.loads(payload)
                    journal.write(json.dumps(item, ensure_ascii=False) + "\n")
                    journal.flush()
                    os.fsync(journal.fileno())
                    if chunks == 0:
                        receipt["first_event_seconds"] = time.monotonic() - started
                    chunks += 1
                    if item.get("error"):
                        raise InfrastructureError("provider_stream_error")
                    model = item.get("model") or model
                    if item.get("usage"):
                        receipt["usage"] = {
                            key: item["usage"].get(key)
                            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                        }
                    for choice in item.get("choices", []):
                        if choice.get("index", 0) != 0:
                            continue
                        delta = choice.get("delta") or {}
                        for field, values in (
                            ("content", parts),
                            ("reasoning_content", reasoning),
                            ("refusal", refusal),
                        ):
                            value = delta.get(field)
                            if value is not None:
                                if not isinstance(value, str):
                                    raise InfrastructureError(f"invalid_stream_{field}")
                                values.append(value)
                        finish = choice.get("finish_reason") or finish
            if finish is None:
                raise InfrastructureError("incomplete_event_stream")
        finally:
            body = {
                "model": model,
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "".join(parts),
                            "reasoning_content": "".join(reasoning),
                            "refusal": "".join(refusal) or None,
                        },
                        "finish_reason": finish,
                    }
                ],
                "usage": receipt["usage"],
            }
            receipt["stream_events"] = chunks
            receipt["served_model"] = model
            name = (
                "response.private.json" if finish is not None else "response.partial.private.json"
            )
            durable_json(path / name, body)
        return body

    async def receive(
        self, request: dict[str, Any], path: Path, receipt: dict[str, Any]
    ) -> dict[str, Any]:
        async with self.client.stream(
            "POST", f"{self.endpoint}/chat/completions", json=request
        ) as response:
            receipt["http_status"] = response.status_code
            receipt["request_id"] = response.headers.get("x-request-id")
            receipt["retry_after"] = response.headers.get("retry-after")
            if not response.is_success:
                await response.aread()
                try:
                    body = response.json()
                except ValueError:
                    body = {"raw_body": response.text}
                durable_json(path / "response.error.private.json", body)
                error = body.get("error") if isinstance(body, dict) else None
                if (
                    response.status_code in (400, 422)
                    and isinstance(error, dict)
                    and error.get("code") in {"context_length_exceeded", "max_context_length"}
                ):
                    raise ReplyError("context_budget_exhausted")
                retryable = response.status_code in (408, 409, 425, 429) or (
                    response.status_code >= 500
                )
                try:
                    retry_after = max(0, float(response.headers.get("retry-after", "0")))
                except ValueError:
                    retry_after = 0
                raise InfrastructureError(
                    f"http_{response.status_code}",
                    retryable=retryable,
                    retry_after_seconds=retry_after,
                )
            if "text/event-stream" in response.headers.get("content-type", ""):
                return await self.stream_body(response, path, receipt)
            await response.aread()
            body = response.json()
            durable_json(path / "response.private.json", body)
            return body

    async def choose(
        self, messages: list[dict[str, str]], turn: int, *, schema: dict[str, Any] | None = None
    ) -> str:
        if self.before_call is not None:
            self.before_call()
        path = self.evidence / f"{turn:02d}"
        request: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            self.completion_parameter: self.max_tokens,
            "temperature": 0,
        }
        if self.response_format == "json_schema":
            fields = ("reasoning", "choice") if self.react else ("choice",)
            properties: dict[str, Any] = {name: {"type": "string"} for name in fields}
            try:
                environment = json.loads(messages[-1]["content"]).get("environment")
            except (ValueError, AttributeError, IndexError):
                environment = None
            if isinstance(environment, dict) and isinstance(environment.get("actions"), list):
                properties["choice"]["enum"] = [
                    *[action["choice"] for action in environment["actions"]],
                    "read_policy",
                    "stop",
                ]
            request["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "route_choice",
                    "strict": True,
                    "schema": schema
                    if schema is not None
                    else {
                        "type": "object",
                        "properties": properties,
                        "required": list(fields),
                        "additionalProperties": False,
                    },
                },
            }
        elif self.response_format:
            request["response_format"] = {"type": "json_object"}
        if self.disable_thinking:
            request["chat_template_kwargs"] = {"enable_thinking": False}
        if self.thinking_mode is not None:
            request["thinking"] = {"type": self.thinking_mode}
        if self.stream:
            request["stream"] = True
            request["stream_options"] = {"include_usage": True}
        durable_json(
            path / "reservation.json",
            {"turn": turn, "started_unix": time.time(), "request_sha256": content_hash(request)},
        )
        durable_json(path / "request.private.json", request)
        started = time.monotonic()
        receipt: dict[str, Any] = {"status": "transport_error", "usage": None}
        try:
            try:
                async with asyncio.timeout(self.call_deadline_seconds):
                    body = await self.receive(request, path, receipt)
                receipt["served_model"] = body.get("model")
                usage = body.get("usage") or {}
                receipt["usage"] = {
                    key: usage.get(key)
                    for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                }
                if self.response_models and receipt["served_model"] not in self.response_models:
                    receipt["status"] = "unexpected_served_model"
                    raise InfrastructureError("unexpected_served_model", retryable=False)
                choice = body["choices"][0]
                message = choice["message"]
            except ReplyError:
                raise
            except (
                httpx.HTTPError,
                TimeoutError,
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
        except InfrastructureError as error:
            receipt["status"] = str(error)
            receipt["retryable"] = error.retryable
            raise
        finally:
            receipt["seconds"] = time.monotonic() - started
            durable_json(path / "receipt.json", receipt)
            if self.after_call is not None:
                self.after_call()
