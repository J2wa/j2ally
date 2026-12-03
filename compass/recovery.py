"""Bounded live-answer recovery. No Qt, extra credentials or hidden retry loops."""
from dataclasses import replace
import json
import re
import threading
import time

import requests

from .core import CoachError, GenerationError, list_google_models, stream_google
from .transport import Cancellation

MAX_ATTEMPTS = 3
TOTAL_SECONDS = 45
ATTEMPT_SECONDS = 15
# Used only if the account's model catalog cannot be loaded. Each is tried once.
BACKUP_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash")


class AttemptCancellation(Cancellation):
    """An attempt timeout closes its socket without cancelling the whole answer."""

    def __init__(self, parent):
        super().__init__()
        self.parent = parent

    def is_set(self):
        return super().is_set() or bool(self.parent and self.parent.is_set())

    def bind(self, response):
        super().bind(response)
        if hasattr(self.parent, "bind"):
            self.parent.bind(response)
        if self.is_set():
            response.close()


def fallback_models(selected, models):
    """Prefer stable text Flash-Lite then Flash, newest versions first."""
    def rank(model):
        version = re.match(r"gemini-(\d+)(?:\.(\d+))?", model)
        return ("-lite" not in model, -int(version[1]), -int(version[2] or 0))
    candidates = {m.removeprefix("models/").strip() for m in models if isinstance(m, str)}
    candidates = [m for m in candidates if m != selected and
                  re.fullmatch(r"gemini-\d+(?:\.\d+)?-flash(?:-lite)?", m)]
    return sorted(candidates, key=rank)[:MAX_ATTEMPTS - 1]


def relaxed_prompt(prompt):
    """Change only the actual style field, leaving all reference data intact."""
    parts = list(prompt) if isinstance(prompt, list) else [prompt]
    for index in range(len(parts) - 1, -1, -1):
        try:
            data = json.loads(parts[index])
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and "answer_style" in data:
            data["answer_style"] = "Quick: complete direct answer; formatting is optional"
            parts[index] = json.dumps(data, ensure_ascii=False)
            break
    return parts if isinstance(prompt, list) else parts[0]


def _provider_label(config) -> str:
    return {
        "chatgpt_subscription": "ChatGPT",
        "openai_api": "OpenAI",
        "gemini_oauth": "Gemini (OAuth)",
        "gemini_api": "Gemini",
    }.get(getattr(config, "provider", "gemini_api"), "Gemini")


def _config_ready(config) -> tuple[bool, bool, str]:
    is_openai = hasattr(config, "is_openai") and config.is_openai()
    selected = (getattr(config, "google_model", "") or "").removeprefix("models/").strip()
    has_cred = config.has_ai_credential() if hasattr(config, "has_ai_credential") else bool(getattr(config, "google_key", ""))
    valid_model = bool(re.fullmatch(r"[A-Za-z0-9._:/-]+", selected)) if is_openai else bool(re.fullmatch(r"gemini-[A-Za-z0-9._-]+", selected))
    return bool(has_cred and valid_model), is_openai, selected


def _pick_stream(attempt_cfg, primary_cfg, stream, stream_resolver):
    if stream_resolver is not None:
        return stream_resolver(attempt_cfg)
    if stream is not None and getattr(attempt_cfg, "provider", None) == getattr(primary_cfg, "provider", None):
        return stream
    if hasattr(attempt_cfg, "is_openai") and attempt_cfg.is_openai():
        from .openai_provider import stream_openai
        return stream_openai
    return stream_google


def stream_with_fallback(config, prompt, on_text, cancel=None, *, enabled=True,
                         models=(), screenshot=None, timing=None, transport=None,
                         progress=None, attempts=None, clock=time.monotonic,
                         stream=None, discover=None, timer_factory=threading.Timer,
                         system_prompt=None, fallback_configs=(), stream_resolver=None):
    """One primary plus bounded cross-provider (Gemini <-> ChatGPT) and backup-model attempts.

    Partial drafts remain visible until replacement text arrives. Replacements replace
    the same answer entry. All attempts failing retains the longest partial with a warning.
    Cancellation and provider safety blocks never trigger fallbacks. Terminal key/auth/quota
    errors skip same-provider retries but still switch to an alternate configured provider.
    """
    ready_fallbacks = [fc for fc in (fallback_configs or ()) if _config_ready(fc)[0]]
    primary_ok, is_openai, selected = _config_ready(config)
    if not primary_ok and ready_fallbacks:
        config = ready_fallbacks[0]
        ready_fallbacks = ready_fallbacks[1:]
        primary_ok, is_openai, selected = _config_ready(config)

    extra = {"system_prompt": system_prompt} if system_prompt is not None else {}
    if not enabled:
        fn = _pick_stream(config, config, stream, stream_resolver)
        return fn(config, prompt, on_text, cancel, screenshot=screenshot,
                  timing=timing, transport=transport, **extra)
    if not primary_ok:
        raise CoachError(
            "Sign in with ChatGPT (or paste an OpenAI API key) and select a model."
            if is_openai
            else "Paste a Google AI Studio key (or sign in with Google) and select a Gemini model."
        )
    if screenshot and len(screenshot) > 12 * 1024 * 1024:
        raise CoachError("Screenshot is too large. Use a smaller screen resolution.")
    deadline = clock() + TOTAL_SECONDS
    attempts = attempts if attempts is not None else []
    plans: list[tuple[object, str, bool]] = [(config, selected, False)]
    best = ""
    last_kind = "unavailable"
    expanded = False

    def cancelled():
        if cancel is not None and cancel.is_set():
            raise CoachError("Answer cancelled.")

    def announce(state, record):
        if progress:
            progress(dict(record, state=state))

    for index in range(MAX_ATTEMPTS):
        cancelled()
        remaining = deadline - clock()
        if index >= len(plans) or remaining <= 0:
            break
        attempt_cfg, model, simple = plans[index]
        record = {
            "number": index + 1,
            "model": model,
            "provider": _provider_label(attempt_cfg),
            "simple_format": simple,
            "timestamps": {},
            "outcome": "requesting",
        }
        attempts.append(record)
        announce("requesting", record)
        child = AttemptCancellation(cancel)
        seconds = min(ATTEMPT_SECONDS, remaining)
        watchdog = timer_factory(seconds, child.set)
        watchdog.daemon = True

        def receive(text):
            nonlocal best
            cancelled()
            if child.is_set() or clock() >= deadline:
                raise GenerationError("Answer attempt timed out.", "timeout")
            if len(text.strip()) > len(best.strip()):
                best = text
            on_text(text)

        def stamp(stage):
            record["timestamps"].setdefault(stage, clock())
            if timing:
                timing(stage)

        attempt_stream = _pick_stream(attempt_cfg, config, stream, stream_resolver)
        watchdog.start()
        try:
            result = attempt_stream(
                replace(attempt_cfg, google_model=model),
                relaxed_prompt(prompt) if simple else prompt,
                receive,
                child,
                screenshot=screenshot,
                transport=transport,
                timing=stamp,
                simple=simple,
                strict=True,
                timeout=(min(4, seconds / 2), min(8, seconds / 2)),
                **extra,
            )
            cancelled()
            if child.is_set() or clock() >= deadline:
                raise GenerationError("Answer attempt timed out.", "timeout")
            if not result.strip():
                raise GenerationError("Model returned no answer.", "empty")
            record["outcome"] = "complete"
            announce("complete", record)
            return result
        except (GenerationError, requests.RequestException, CoachError) as exc:
            if cancel is not None and cancel.is_set():
                record.update(outcome="cancelled", reason="user_cancelled")
                announce("cancelled", record)
            cancelled()
            if child.is_set():
                kind, recoverable = "timeout", True
            elif isinstance(exc, GenerationError):
                kind, recoverable = exc.kind, exc.recoverable
            elif isinstance(exc, requests.RequestException):
                kind, recoverable = "network", True
            else:
                # Local validation errors on primary can still fail over to another provider if configured.
                if not ready_fallbacks or index + 1 >= MAX_ATTEMPTS:
                    raise
                kind, recoverable = "provider_error", False
            record.update(outcome="failed", reason=kind)
            last_kind = kind
            announce("failed", record)
            # Never retry safety blocks; terminal auth/key errors still fall over to an alternate provider if available.
            if kind == "blocked":
                on_text("")
                raise
            has_other_provider = any(
                getattr(fc, "provider", None) != getattr(attempt_cfg, "provider", None)
                for fc in ready_fallbacks
            )
            if not recoverable and not has_other_provider:
                on_text("")
                raise
        finally:
            watchdog.cancel()

        cancelled()
        if not expanded:
            expanded = True
            # 1. Queue configured cross-provider fallbacks first (e.g. Gemini <-> ChatGPT)
            # so quota, outage, or key issues on one provider seamlessly recover on the other.
            for alt_cfg in ready_fallbacks:
                if len(plans) >= MAX_ATTEMPTS:
                    break
                alt_model = alt_cfg.google_model.removeprefix("models/").strip()
                plans.append((alt_cfg, alt_model, False))

            # 2. Fill remaining attempt slots with same-provider backup models if the primary error was recoverable.
            if len(plans) < MAX_ATTEMPTS and recoverable:
                catalog = list(models)
                if not catalog and deadline - clock() > 0:
                    lookup = AttemptCancellation(cancel)
                    lookup_seconds = min(6, deadline - clock())
                    lookup_timer = timer_factory(lookup_seconds, lookup.set)
                    lookup_timer.daemon = True
                    lookup_timer.start()
                    try:
                        if is_openai:
                            from .openai_provider import list_openai_models, OPENAI_BACKUP_MODELS
                            catalog = (discover or list_openai_models)(
                                config.active_secret(),
                                transport=transport,
                                cancel=lookup,
                                timeout=(min(3, lookup_seconds / 2), min(3, lookup_seconds / 2)),
                            )
                        else:
                            kw = {"auth_token": config.auth_token, "project_id": config.google_project} if getattr(config, "provider", "") == "gemini_oauth" else {}
                            catalog = (discover or list_google_models)(config.google_key, transport=transport,
                                cancel=lookup, timeout=(min(3, lookup_seconds / 2), min(3, lookup_seconds / 2)), max_pages=3, **kw)
                    except (CoachError, requests.RequestException):
                        if is_openai:
                            from .openai_provider import OPENAI_BACKUP_MODELS
                            catalog = list(OPENAI_BACKUP_MODELS)
                        else:
                            catalog = list(BACKUP_MODELS)
                    finally:
                        lookup_timer.cancel()
                    cancelled()
                if is_openai:
                    from .openai_provider import fallback_openai_models
                    alternatives = fallback_openai_models(selected, catalog)
                else:
                    alternatives = fallback_models(selected, catalog)
                if alternatives:
                    for m in alternatives:
                        if len(plans) >= MAX_ATTEMPTS:
                            break
                        plans.append((config, m, True))
                elif len(plans) < MAX_ATTEMPTS:
                    plans.append((config, selected, True))

            # 3. If primary failed non-recoverably and only 1 alternate provider was queued, allow a relaxed retry on that alternate.
            if len(plans) < MAX_ATTEMPTS and not recoverable and ready_fallbacks:
                alt_cfg = ready_fallbacks[0]
                alt_model = alt_cfg.google_model.removeprefix("models/").strip()
                plans.append((alt_cfg, alt_model, True))

    cancelled()
    final = {
        "number": len(attempts),
        "model": attempts[-1]["model"] if attempts else selected,
        "provider": attempts[-1].get("provider", _provider_label(config)) if attempts else _provider_label(config),
        "reason": last_kind,
    }
    if best.strip():
        result = best + "\n\n*Incomplete draft: automatic fallback could not finish this answer. Check it before use; try again manually.*"
        on_text(result)
        announce("partial", final)
        return result
    announce("exhausted", final)
    raise CoachError(f"No answer after {len(attempts)} attempt(s) ({last_kind}). "
                     "Check your internet connection, model access, and account plan/quota in API & audio.")
