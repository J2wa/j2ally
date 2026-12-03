"""OpenAI Responses API streaming & model discovery for ChatGPT Subscription (SIWC) and OpenAI API keys."""
from __future__ import annotations

import base64
import json
import re
import threading
import time
from typing import Callable

import requests

from .core import (
    CoachError,
    GenerationError,
    SYSTEM_PROMPT,
    checked_json,
    quick_style,
    sse_lines,
)

OPENAI_BASE = "https://api.openai.com/v1"
_NON_TEXT_TOKENS = (
    "embedding",
    "whisper",
    "tts",
    "dall-e",
    "moderation",
    "transcribe",
    "realtime",
    "audio",
    "image",
    "sora",
    "babbage",
    "davinci",
)
OPENAI_BACKUP_MODELS = ("gpt-4.1-mini", "gpt-4o-mini")


def _openai_token(config) -> str:
    return (config.auth_token or config.google_key or "").strip()


def _checked_openai_error(response: requests.Response):
    status = response.status_code
    hint = {
        400: "Check the selected ChatGPT/OpenAI model and request settings.",
        401: "ChatGPT sign-in expired or API key was rejected. Sign in again or verify your key.",
        403: "Your ChatGPT plan or account does not allow this model/region. Check ChatGPT usage settings.",
        404: "The selected model is unavailable for this account. Reload available models.",
        429: "ChatGPT plan usage limit or API rate limit reached. Open Manage usage or try later.",
    }.get(status, "OpenAI service is unavailable; try again later.")
    recoverable = status in (400, 403, 404, 408, 429) or status >= 500
    raise GenerationError(f"OpenAI/ChatGPT: HTTP {status}. {hint}", f"http_{status}", recoverable)


def list_openai_models(token: str, transport=None, cancel=None, timeout=(10, 30)) -> list[str]:
    """List text-capable models for either Sign in with ChatGPT (models[].slug) or API keys (data[].id)."""
    if not token.strip():
        raise CoachError("Sign in with ChatGPT or paste your OpenAI API key first.")
    if cancel is not None and cancel.is_set():
        raise CoachError("Model discovery cancelled.")
    fn = transport.get if transport else requests.get
    with fn(
        f"{OPENAI_BASE}/models",
        headers={"Authorization": f"Bearer {token.strip()}"},
        timeout=timeout,
    ) as response:
        if hasattr(cancel, "bind"):
            cancel.bind(response)
        if response.status_code >= 400:
            _checked_openai_error(response)
        body = checked_json(response, "OpenAI/ChatGPT")

    models: list[str] = []
    # Official Sign in with ChatGPT response shape: {"models": [{"slug": ..., "visibility": "list"}]}
    if isinstance(body.get("models"), list):
        for item in body["models"]:
            if not isinstance(item, dict):
                continue
            if item.get("visibility") not in (None, "list"):
                continue
            slug = str(item.get("slug") or item.get("id") or "").strip()
            if slug and not any(tok in slug.lower() for tok in _NON_TEXT_TOKENS):
                models.append(slug)
    # Standard OpenAI Platform API response shape: {"data": [{"id": ...}]}
    if not models and isinstance(body.get("data"), list):
        for item in body["data"]:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("id") or "").strip()
            if (
                mid
                and (mid.startswith(("gpt-", "o1", "o3", "o4", "chatgpt-")))
                and not any(tok in mid.lower() for tok in _NON_TEXT_TOKENS)
            ):
                models.append(mid)
        models = sorted(set(models), reverse=True)
    else:
        # Preserve server-recommended ordering for Sign in with ChatGPT while deduplicating.
        seen = set()
        ordered = []
        for m in models:
            if m not in seen:
                seen.add(m)
                ordered.append(m)
        models = ordered

    if not models:
        raise CoachError("No compatible ChatGPT / OpenAI text models are available for this account.")
    return models


def preferred_openai_model(models: list[str]) -> str:
    """Pick a fast, low-latency default model from the account's catalog."""
    if not models:
        return "gpt-4.1-mini"
    for keyword in ("mini", "nano", "sol", "fast"):
        match = next((m for m in models if keyword in m.lower()), None)
        if match:
            return match
    return models[0]


def fallback_openai_models(selected: str, models: list[str] | tuple[str, ...]) -> list[str]:
    """Select up to two alternative text models for bounded automatic fallback."""
    candidates = [m.strip() for m in models if isinstance(m, str) and m.strip() and m.strip() != selected]
    candidates = [m for m in candidates if not any(tok in m.lower() for tok in _NON_TEXT_TOKENS)]
    if not candidates:
        candidates = [m for m in OPENAI_BACKUP_MODELS if m != selected]
    # Prefer fast/mini models first for quick recovery
    candidates.sort(key=lambda m: (0 if any(k in m.lower() for k in ("mini", "nano", "sol")) else 1, m))
    dedup = []
    for m in candidates:
        if m not in dedup:
            dedup.append(m)
    return dedup[:2]


def stream_openai(
    config,
    prompt: str | list[str],
    on_text: Callable[[str], None],
    cancel=None,
    screenshot: bytes | None = None,
    timing=None,
    transport=None,
    simple: bool = False,
    strict: bool = False,
    timeout=(10, 60),
    system_prompt: str | None = None,
) -> str:
    """Stream text from OpenAI Responses API (/v1/responses) using ChatGPT OAuth or OpenAI API key."""
    token = _openai_token(config)
    model = (config.google_model or "").strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9._:/-]+", model):
        raise CoachError("Sign in with ChatGPT (or paste an OpenAI API key) and select a model.")
    if cancel is not None and cancel.is_set():
        raise CoachError("Answer cancelled.")

    text_parts = prompt if isinstance(prompt, list) else [prompt]
    content: list[dict] = [{"type": "input_text", "text": part} for part in text_parts]
    if screenshot:
        if len(screenshot) > 12 * 1024 * 1024:
            raise CoachError("Screenshot is too large. Use a smaller screen resolution.")
        b64 = base64.b64encode(screenshot).decode("ascii")
        content.append({"type": "input_image", "image_url": f"data:image/png;base64,{b64}"})

    instructions = system_prompt or SYSTEM_PROMPT
    if simple:
        instructions += (
            "\nRecovery format overrides only the requested formatting/style: give a complete, "
            "direct, speakable answer in 80–140 words. Headings, STAR, bullets and code are "
            "optional. Keep the requested language and all truthfulness, uncertainty and "
            "grounded-evidence rules. Flag missing facts; never invent them."
        )

    payload = {
        "model": model,
        "instructions": instructions,
        "input": [{"role": "user", "content": content}],
        "store": False,
        "stream": True,
    }
    if quick_style(prompt) and not simple:
        payload["max_output_tokens"] = 1800

    output = ""
    completed = False
    truncated = False
    if timing:
        timing("request_sent")

    fn = transport.post if transport else requests.post
    with fn(
        f"{OPENAI_BASE}/responses",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        json=payload,
        stream=True,
        timeout=timeout,
    ) as response:
        if hasattr(cancel, "bind"):
            cancel.bind(response)
        if response.status_code >= 400:
            _checked_openai_error(response)
        for raw in sse_lines(response, lambda: timing("first_response_byte") if timing else None):
            if cancel is not None and cancel.is_set():
                raise CoachError("Answer cancelled.")
            if not raw or not raw.startswith(b"data:"):
                continue
            chunk_bytes = raw[5:].strip()
            if chunk_bytes == b"[DONE]":
                break
            try:
                event = json.loads(chunk_bytes)
                if not isinstance(event, dict):
                    raise ValueError("invalid event")
            except ValueError as exc:
                raise GenerationError("OpenAI/ChatGPT returned an unreadable stream.") from exc

            etype = event.get("type", "")
            if etype == "response.output_text.delta":
                delta = event.get("delta", "")
                if isinstance(delta, str) and delta:
                    output += delta
                    on_text(output)
            elif etype == "response.completed":
                completed = True
                # Some providers also attach final text only inside response.completed
                if not output:
                    for item in (event.get("response", {}) or {}).get("output", []) or []:
                        for part in item.get("content", []) or []:
                            if part.get("type") in ("output_text", "text") and part.get("text"):
                                output += part["text"]
                    if output:
                        on_text(output)
            elif etype == "response.incomplete":
                truncated = True
            elif etype in ("response.failed", "error"):
                err_obj = (event.get("response", {}) or {}).get("error") or event.get("error") or {}
                code = err_obj.get("code") if isinstance(err_obj, dict) else None
                blocked = str(code or "").lower() in ("content_filter", "policy_violation", "safety")
                raise GenerationError(
                    "OpenAI/ChatGPT stopped this answer. Check your plan limits or rephrase the question.",
                    "blocked" if blocked else "provider_error",
                    not blocked,
                )

    if cancel is not None and cancel.is_set():
        raise CoachError("Answer cancelled.")
    if truncated and (strict or not output.strip()):
        raise GenerationError("The model reached its output limit before completing the answer.", "output_limit")
    if not output.strip():
        raise GenerationError("OpenAI/ChatGPT returned no answer. Try another model or shorter question.", "empty")
    if strict and not completed:
        raise GenerationError("The answer stream ended before completion.", "interrupted")
    if truncated:
        output += "\n\n*Incomplete answer: the model reached its output limit. Regenerate manually or choose another model.*"
        on_text(output)
    if timing:
        timing("answer_complete")
    return output


def generate_openai_json(
    config,
    system_prompt: str,
    task: str,
    reference: dict,
    cancel,
    transport,
    clock=time.monotonic,
    seconds: float = 45.0,
) -> str:
    """Single-request structured JSON call to OpenAI Responses API for Practice mode."""
    token = _openai_token(config)
    model = (config.google_model or "").strip()
    if not token or not model:
        raise CoachError("Sign in with ChatGPT (or add an OpenAI API key) and select a model in API & audio.")
    if cancel.is_set():
        raise CoachError("Practice request cancelled.")
    deadline = clock() + seconds
    watchdog = threading.Timer(seconds, cancel.set)
    watchdog.daemon = True
    watchdog.start()
    try:
        prompt = [task, json.dumps(reference, ensure_ascii=False)]
        result = stream_openai(
            config,
            prompt,
            lambda _: None,
            cancel=cancel,
            transport=transport,
            strict=True,
            timeout=(5, 15),
            system_prompt=system_prompt + "\nReturn strictly valid JSON only, with no markdown fences or extra prose.",
        )
        if clock() >= deadline or cancel.is_set():
            raise CoachError("Practice request timed out. No retry was made.")
        return result
    finally:
        watchdog.cancel()
