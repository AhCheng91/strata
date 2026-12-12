"""Thin client for SubQ Savant over the OpenAI-compatible Chat Completions API.

Strata talks to Savant directly with urllib so the repository has no
third-party runtime dependency. Everything the model says is kept, including
its reasoning text, so a run can be replayed without paying for the request
again.
"""
from __future__ import annotations

import json
import os
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

BASE_URL = os.environ.get("SUBQ_BASE_URL", "https://api.subq.ai/v1")
MODEL = os.environ.get("SUBQ_MODEL", "subq-savant-1.4")


class SavantError(RuntimeError):
    pass


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    total_tokens: int = 0
    seconds: float = 0.0
    requests: int = 0

    def add(self, usage: dict, seconds: float) -> None:
        self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        self.total_tokens += int(usage.get("total_tokens") or 0)
        self.reasoning_tokens += int((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
        self.cached_tokens += int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
        self.seconds += seconds
        self.requests += 1

    def as_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cached_tokens": self.cached_tokens,
            "total_tokens": self.total_tokens,
            "seconds": round(self.seconds, 1),
            "requests": self.requests,
        }


@dataclass
class Reply:
    content: str
    reasoning: str
    usage: dict
    seconds: float
    finish_reason: str
    meta: dict = field(default_factory=dict)


class Savant:
    def __init__(self, model: str = MODEL, api_key: str | None = None,
                 base_url: str = BASE_URL, reasoning_effort: str = "high",
                 cache_dir: str | None = None, verbose: bool = True, stream: bool = True):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or os.environ.get("SUBQ_API_KEY") or ""
        if not self.api_key:
            raise SavantError("SUBQ_API_KEY is not set")
        self.reasoning_effort = reasoning_effort
        self.cache_dir = cache_dir
        self.verbose = verbose
        self.stream = stream
        self.usage = Usage()
        self.log: list[dict] = []
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    # -- streaming ---------------------------------------------------------
    def _chat_stream(self, body: dict, cache_path: str | None, cache_key: str | None) -> Reply:
        """Stream the reply so an idle connection is never left open.

        Long generations take minutes; a plain request that sits silent for
        that long gets cut by intermediaries. Streaming keeps bytes flowing,
        and the partial answer is written to disk as it arrives, so a run that
        dies still leaves its reasoning behind.
        """
        body = dict(body)
        body["stream"] = True
        payload = json.dumps(body).encode()
        last_err = None
        for attempt in range(1, 5):
            t0 = time.time()
            content: list[str] = []
            reasoning: list[str] = []
            usage: dict = {}
            finish = "stop"
            try:
                req = urllib.request.Request(
                    f"{self.base_url}/chat/completions", data=payload,
                    headers={"Authorization": f"Bearer {self.api_key}",
                             "Content-Type": "application/json",
                             "Accept": "text/event-stream"})
                last_tick = time.time()
                with urllib.request.urlopen(req, timeout=1800) as resp:
                    for raw in resp:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        try:
                            obj = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if obj.get("usage"):
                            usage = obj["usage"]
                        for ch in obj.get("choices", []):
                            delta = ch.get("delta") or {}
                            if delta.get("reasoning"):
                                reasoning.append(delta["reasoning"])
                            if delta.get("content"):
                                content.append(delta["content"])
                            if ch.get("finish_reason"):
                                finish = ch["finish_reason"]
                        if self.verbose and time.time() - last_tick > 15:
                            last_tick = time.time()
                            n_out = (sum(len(x) for x in content) + sum(len(x) for x in reasoning)) // 4
                            print(f"    {int(time.time() - t0):>3}s · {n_out:,} tokens generated",
                                  flush=True)
                secs = time.time() - t0
                reply = Reply(content="".join(content), reasoning="".join(reasoning),
                              usage=usage, seconds=secs, finish_reason=finish,
                              meta={"streamed": True})
                self.usage.add(usage, secs)
                self.log.append({"usage": usage, "seconds": round(secs, 1),
                                 "finish_reason": finish, "streamed": True})
                if cache_path:
                    with open(cache_path, "w") as fh:
                        json.dump({"content": reply.content, "reasoning": reply.reasoning,
                                   "usage": usage, "seconds": round(secs, 1),
                                   "finish_reason": finish}, fh)
                if self.verbose:
                    print(f"  · savant(stream) {usage.get('prompt_tokens', 0):,} in / "
                          f"{usage.get('completion_tokens', 0):,} out in {secs:.0f}s ({finish})",
                          flush=True)
                return reply
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                wait = min(60, 2 ** attempt)
                if self.verbose:
                    print(f"  · stream retry {attempt}/4 in {wait}s ({last_err})", flush=True)
                time.sleep(wait)
        raise SavantError(f"Savant stream failed after retries: {last_err}")

    # -- public -----------------------------------------------------------
    def chat(self, messages: list[dict], max_tokens: int = 32000, stream: bool = False,
             schema: dict | None = None, schema_name: str = "result",
             cache_key: str | None = None, session_id: str | None = None) -> Reply:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "reasoning_effort": self.reasoning_effort,
        }
        if session_id:
            body["prompt_cache_key"] = session_id
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "strict": True, "schema": schema},
            }
        cache_path = None
        if cache_key and self.cache_dir:
            cache_path = os.path.join(self.cache_dir, f"{cache_key}.json")
            if os.path.exists(cache_path):
                with open(cache_path) as fh:
                    saved = json.load(fh)
                reply = Reply(content=saved["content"], reasoning=saved.get("reasoning", ""),
                              usage=saved["usage"], seconds=saved.get("seconds", 0.0),
                              finish_reason=saved.get("finish_reason", "stop"),
                              meta={"cached": True})
                self.log.append({"cached": True, "usage": reply.usage, "cache_key": cache_key})
                if self.verbose:
                    print(f"  · cached reply {cache_key} ({reply.usage.get('total_tokens', 0):,} tok)")
                return reply

        if stream or self.stream:
            return self._chat_stream(body, cache_path, cache_key)

        payload = json.dumps(body).encode()
        last_err = None
        for attempt in range(1, 7):
            t0 = time.time()
            try:
                req = urllib.request.Request(
                    f"{self.base_url}/chat/completions", data=payload,
                    headers={"Authorization": f"Bearer {self.api_key}",
                             "Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=1800) as resp:
                    data = json.load(resp)
                secs = time.time() - t0
                choice = data["choices"][0]
                msg = choice.get("message") or {}
                reply = Reply(content=msg.get("content") or "",
                              reasoning=msg.get("reasoning") or "",
                              usage=data.get("usage") or {},
                              seconds=secs,
                              finish_reason=choice.get("finish_reason", "stop"),
                              meta={"id": data.get("id"), "model": data.get("model")})
                self.usage.add(reply.usage, secs)
                self.log.append({"usage": reply.usage, "seconds": round(secs, 1),
                                 "finish_reason": reply.finish_reason,
                                 "prompt_chars": sum(len(str(m.get("content", ""))) for m in messages)})
                if cache_path:
                    with open(cache_path, "w") as fh:
                        json.dump({"content": reply.content, "reasoning": reply.reasoning,
                                   "usage": reply.usage, "seconds": round(secs, 1),
                                   "finish_reason": reply.finish_reason}, fh)
                if self.verbose:
                    print(f"  · savant {reply.usage.get('prompt_tokens', 0):,} in / "
                          f"{reply.usage.get('completion_tokens', 0):,} out "
                          f"in {secs:.0f}s ({reply.finish_reason})")
                return reply
            except urllib.error.HTTPError as exc:
                body_txt = exc.read().decode("utf-8", "replace")[:1200]
                last_err = f"HTTP {exc.code}: {body_txt}"
                retryable = exc.code in (429, 500, 502, 503, 504)
                if not retryable:
                    raise SavantError(last_err) from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            wait = min(60, 2 ** attempt) + random.random() * 2
            if self.verbose:
                print(f"  · retry {attempt}/6 in {wait:.0f}s ({last_err})")
            time.sleep(wait)
        raise SavantError(f"Savant request failed after retries: {last_err}")
