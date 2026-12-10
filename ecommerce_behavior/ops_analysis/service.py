"""Bounded model calls, normalized failures and local response caching."""

import json
import os
import re
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from time import monotonic, sleep

import httpx
from dotenv import dotenv_values
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI, OpenAIError

from ..config import PROJECT_ENV
from .contract import Diagnosis, InvalidDiagnosis, PROMPT_VERSION, messages, validate
from .sources import canonical

BASE_URL = "https://api.deepseek.com"
TIMEOUT = 20
MAX_OUTPUT_TOKENS = 1500
MAX_RETRIES = 1
MAX_CALLS = 4
MAX_PROMPT_BYTES = 2400


def write_json(path: Path, payload):
    """Publish only complete JSON files, including on racing cache readers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
            temp = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


@contextmanager
def _cache_lock(path: Path):
    """Fail fast if another process already owns this input's request."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            lock = lambda: msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            lock = lambda: fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            lock()
        except OSError:
            yield False
        else:
            yield True
    # Closing the handle releases the lock even when the caller raises.


class ProviderFailure(Exception):
    def __init__(self, code: str, *, retryable: bool = False):
        super().__init__(code)
        self.retryable = retryable


def model_name(value: str | None) -> str:
    value = value or os.environ.get("DEEPSEEK_MODEL") or dotenv_values(PROJECT_ENV, interpolate=False).get("DEEPSEEK_MODEL")
    if not value or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", value):
        raise ValueError("请用 --model 或 DEEPSEEK_MODEL 指定已在官方文档核验的模型。")
    return value


def api_key() -> str:
    value = os.environ.get("DEEPSEEK_API_KEY")
    if value is None:
        value = dotenv_values(PROJECT_ENV, interpolate=False).get("DEEPSEEK_API_KEY")
    if not value or not value.strip():
        raise ValueError("缺少 DEEPSEEK_API_KEY，请在本机环境变量或忽略的 .env 中配置。")
    return value.strip()


@contextmanager
def provider(key: str):
    with httpx.Client(timeout=TIMEOUT, trust_env=False, follow_redirects=False) as transport, OpenAI(
        api_key=key, base_url=BASE_URL, timeout=TIMEOUT, max_retries=0, http_client=transport,
    ) as client:
        yield client


@dataclass(frozen=True)
class Reply:
    text: str
    finish_reason: str
    usage: dict | None
    returned_model: str | None = None


def complete(client, model: str, request: list[dict]) -> Reply:
    try:
        packet = client.chat.completions.create(
            model=model, messages=request, response_format={"type": "json_object"},
            max_tokens=MAX_OUTPUT_TOKENS, extra_body={"thinking": {"type": "disabled"}},
        )
    except APITimeoutError:
        raise ProviderFailure("timeout", retryable=True) from None
    except APIConnectionError:
        raise ProviderFailure("connection_error", retryable=True) from None
    except APIStatusError as err:
        if err.status_code in (401, 403):
            raise ProviderFailure("authentication_failed") from None
        if err.status_code == 429 or err.status_code >= 500:
            raise ProviderFailure(f"http_{err.status_code}", retryable=True) from None
        raise ProviderFailure(f"http_{err.status_code}") from None
    except OpenAIError:
        raise ProviderFailure("api_error") from None
    usage = None
    if packet.usage is not None:
        usage = {key: getattr(packet.usage, key, None) for key in ("prompt_tokens", "completion_tokens", "total_tokens")}
    returned_model = packet.model if packet.model and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", packet.model) else None
    if not packet.choices:
        return Reply("", "missing_choice", usage, returned_model)
    choice = packet.choices[0]
    finish = choice.finish_reason if choice.finish_reason in ("stop", "length", "content_filter", "tool_calls") else "unknown"
    return Reply(choice.message.content or "", finish, usage, returned_model)


@dataclass
class CallBudget:
    limit: int = MAX_CALLS
    used: int = 0
    stopped: bool = False


@dataclass
class Outcome:
    status: str
    result: Diagnosis | None = None
    attempts: list[dict] = field(default_factory=list)


def _key(mode: str, model: str, request: list[dict]) -> str:
    payload = {"mode": mode, "model": model, "prompt": request, "output_cap": MAX_OUTPUT_TOKENS,
               "prompt_version": PROMPT_VERSION, "schema": Diagnosis.model_json_schema()}
    return sha256(canonical(payload).encode()).hexdigest()


def analyze(
    context: dict, *, mode: str, model: str, cache_dir: Path,
    invoke: Callable[[list[dict]], Reply], budget: CallBudget,
    sleeper: Callable[[float], None] = sleep,
) -> Outcome:
    request = messages(context)
    if mode == "deepseek" and sum(len(msg["content"].encode()) for msg in request) > MAX_PROMPT_BYTES:
        return Outcome("prompt_limit")
    key = _key(mode, model, request)
    cache = cache_dir / f"{key}.json"
    with _cache_lock(cache.with_suffix(".lock")) as owned:
        if not owned:
            return Outcome("cache_busy")
        if cache.exists():
            try:
                saved = json.loads(cache.read_text(encoding="utf-8"))
                if saved["key"] == key:
                    return Outcome("cache_hit", validate(canonical(saved["result"]), context))
            except (InvalidDiagnosis, OSError, ValueError, KeyError, TypeError):
                pass
        attempts = []
        for attempt in range(1, MAX_RETRIES + 2):
            if mode == "deepseek":
                if budget.stopped:
                    return Outcome("authentication_failed", attempts=attempts)
                if budget.used >= budget.limit:
                    return Outcome("call_limit", attempts=attempts)
                budget.used += 1
            started = monotonic()
            telemetry = {"attempt": attempt, "usage": None, "returned_model": None}
            try:
                reply = invoke(request)
                telemetry.update(usage=reply.usage, returned_model=reply.returned_model, finish_reason=reply.finish_reason)
                if reply.finish_reason != "stop":
                    raise InvalidDiagnosis(f"incomplete_{reply.finish_reason}")
                result = validate(reply.text, context)
            except ProviderFailure as err:
                status = str(err)
                attempts.append(dict(telemetry, elapsed_seconds=round(monotonic()-started, 4), status=status))
                if status == "authentication_failed":
                    budget.stopped = True
                if err.retryable and attempt <= MAX_RETRIES and budget.used < budget.limit:
                    sleeper(0.5)
                    continue
                return Outcome(status, attempts=attempts)
            except InvalidDiagnosis as err:
                status = str(err)
                attempts.append(dict(telemetry, elapsed_seconds=round(monotonic()-started, 4), status=status))
                return Outcome(status, attempts=attempts)
            attempts.append(dict(telemetry, elapsed_seconds=round(monotonic()-started, 4), status="validated"))
            write_json(cache, {"key": key, "result": result.model_dump()})
            return Outcome("validated", result, attempts)
        raise AssertionError("Unreachable request loop")
