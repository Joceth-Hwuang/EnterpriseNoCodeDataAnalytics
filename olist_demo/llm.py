"""Thin Ollama wrapper with call counting for local run telemetry."""
from __future__ import annotations

import json
import re
import time

import ollama

from . import config
from .log import log

_client = None
STATS = {"model_calls": 0, "model_seconds": 0.0}


def client() -> ollama.Client:
    global _client
    if _client is None:
        _client = ollama.Client(host=config.OLLAMA_HOST, timeout=config.MODEL_TIMEOUT_S)
    return _client


def installed_models() -> list[str]:
    try:
        return [m.model for m in client().list().models]
    except Exception:  # noqa: BLE001
        return []


def chat(model: str, system: str, user: str, schema: dict | None = None, temperature: float = 0.0,
         num_predict: int = 700, role: str = "model") -> str:
    t0 = time.monotonic()
    log.info("  %s: calling %s (CPU generation can take 10-90 s)…", role, model)
    kwargs = {}
    if model.startswith("qwen3"):
        kwargs["think"] = False
    resp = client().chat(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        format=schema or "",
        options={"temperature": temperature, "num_predict": num_predict, "num_ctx": 8192},
        keep_alive="30m",
        **kwargs,
    )
    STATS["model_calls"] += 1
    STATS["model_seconds"] += time.monotonic() - t0
    log.info("  %s: %s replied in %.1f s (%d tokens out)", role, model, time.monotonic() - t0,
             getattr(resp, "eval_count", 0) or 0)
    log.debug("  %s output: %s", role, (resp.message.content or "")[:2000])
    return resp.message.content or ""


def chat_json(model: str, system: str, user: str, schema: dict, **kw) -> dict:
    text = chat(model, system, user, schema=schema, **kw)
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        return json.loads(m.group(0)) if m else {}
