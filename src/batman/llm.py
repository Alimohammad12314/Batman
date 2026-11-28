"""The model layer. The agent loop talks to a provider-neutral Chat: step() returns text and tool
calls, add_results() feeds tool output back. Two providers: Anthropic (Claude) and Google (Gemini).
Any API failure raises LLMUnavailable and the agent fails closed: no further actions, straight to a human."""
import asyncio
import hashlib
import json
import os
from dataclasses import dataclass

DEFAULT_MODEL = {"anthropic": "claude-haiku-5-5", "gemini": "gemini-3.5-flash-lite"}
KEY_ENV = {"anthropic": ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"), "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY")}

# USD per million tokens (input, output) at paid list prices. Gemini's free tier costs $0; the meter
# still shows list price so budgets and README numbers stay honest for paid keys.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00),
          "gemini-3.8-flash": (0.75, 3.75), "gemini-3.6-flash": (0.75, 3.75), "gemini-3.5-flash-lite": (0.30, 2.50)}
UNROUTABLE = "http://10.255.255.1"  # chaos llm-outage: a real network failure, not a mock
RETRYABLE_STATUS = {429, 503}


class LLMUnavailable(Exception):
    pass


@dataclass
class Call:
    id: str
    name: str
    args: dict


@dataclass
class Turn:
    texts: list[str]
    calls: list[Call]
    stop: str  # tool_use | end_turn | refusal | max_tokens | other
    usage: dict


def price(model: str, inp: int, out: int, cache_read: int = 0, cache_write: int = 0) -> float:
    i, o = PRICES.get(model, (2.00, 10.00))
    return (inp * i + cache_write * i * 1.25 + cache_read * i * 0.1 + out * o) / 1e6


def _status(e: Exception) -> int | None:
    for obj in (e, getattr(e, "response", None), getattr(e, "raw_response", None)):
        for attr in ("status_code", "code"):
            v = getattr(obj, attr, None)
            if isinstance(v, int):
                return v
    return None


class LLM:
    def __init__(self, cfg):
        self.cfg = cfg
        self.provider = cfg.provider
        self.model = cfg.model
        self._client = None

    def outage(self) -> bool:
        return os.path.exists(os.path.join(self.cfg.deploy_dir, "flags", "llm_outage"))

    def client(self):
        if not any(os.environ.get(k) for k in KEY_ENV[self.provider]):
            raise LLMUnavailable(f"no {KEY_ENV[self.provider][0]} configured")
        if self.provider == "anthropic":
            import anthropic
            if self._client is None:
                self._client = anthropic.AsyncAnthropic(timeout=self.cfg.llm_timeout_s, max_retries=2)
            return self._client.with_options(base_url=UNROUTABLE, timeout=3.0, max_retries=0) if self.outage() else self._client
        from google import genai
        from google.genai import types
        if self.outage():
            return genai.Client(http_options=types.HttpOptions(base_url=UNROUTABLE, timeout=3000,
                                                               retry_options=types.HttpRetryOptions(attempts=1))).aio
        if self._client is None:  # SDK retries off: Batman does its own bounded 429 backoff
            self._client = genai.Client(http_options=types.HttpOptions(
                timeout=int(self.cfg.llm_timeout_s * 1000), retry_options=types.HttpRetryOptions(attempts=1))).aio
        return self._client

    def chat(self, system: str, tools: list[dict], briefing: str):
        return (AnthropicChat if self.provider == "anthropic" else GeminiChat)(self, system, tools, briefing)

    def usage(self, inp: int, out: int, cache_read: int, history) -> dict:
        return {"model": self.model, "input_tokens": inp, "output_tokens": out, "cache_read_tokens": cache_read,
                "cost_usd": round(price(self.model, inp, out, cache_read), 6),
                "prompt_sha": hashlib.sha256(json.dumps(history, default=str).encode()).hexdigest()[:12]}


class AnthropicChat:
    def __init__(self, llm: LLM, system: str, tools: list[dict], briefing: str):
        self.llm, self.system, self.tools = llm, system, tools
        self.messages: list = [{"role": "user", "content": briefing}]

    async def step(self) -> Turn:
        import anthropic
        try:
            resp = await self.llm.client().messages.create(
                model=self.llm.model, max_tokens=8000, system=self.system, messages=self.messages,
                cache_control={"type": "ephemeral"}, **({"tools": self.tools} if self.tools else {}))
        except anthropic.APIStatusError as e:
            raise LLMUnavailable(f"model API returned {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:  # includes timeouts
            raise LLMUnavailable(f"model API unreachable: {type(e).__name__}") from e
        self.messages.append({"role": "assistant", "content": resp.content})
        calls = [Call(b.id, b.name, b.input if isinstance(b.input, dict) else {})
                 for b in resp.content if b.type == "tool_use"] if resp.stop_reason == "tool_use" else []
        texts = [b.text.strip() for b in resp.content if b.type == "text" and b.text.strip()]
        u = resp.usage
        usage = self.llm.usage(u.input_tokens, u.output_tokens, getattr(u, "cache_read_input_tokens", 0) or 0, self.messages[-2])
        return Turn(texts, calls, resp.stop_reason, usage)

    def add_results(self, results: list[tuple[Call, str, bool]]) -> None:
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c.id, "content": text, "is_error": err} for c, text, err in results]})

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


def gemini_schema(schema):
    """Gemini takes plain JSON Schema minus a few keywords Claude's strict mode uses."""
    if isinstance(schema, dict):
        out = {k: gemini_schema(v) for k, v in schema.items() if k not in ("additionalProperties", "strict")}
        if out.get("type") == "integer":
            out.pop("enum", None)  # enums must be strings; the tool clamps the value instead
        return out
    if isinstance(schema, list):
        return [gemini_schema(x) for x in schema]
    return schema


class GeminiChat:
    def __init__(self, llm: LLM, system: str, tools: list[dict], briefing: str):
        self.llm, self.system = llm, system
        self.tools = [{"type": "function", "name": t["name"], "description": t["description"],
                       "parameters": gemini_schema(t["input_schema"])} for t in tools]
        self.history: list[dict] = [{"type": "user_input", "content": [{"type": "text", "text": briefing}]}]

    async def step(self) -> Turn:
        delays = [5, 15, 30]
        for attempt in range(len(delays) + 1):
            try:
                it = await self.llm.client().interactions.create(
                    model=self.llm.model, input=self.history, system_instruction=self.system,
                    **({"tools": self.tools} if self.tools else {}),
                    generation_config={"thinking_level": self.llm.cfg.thinking}, store=False)  # Google does not keep the conversation
                break
            except LLMUnavailable:
                raise
            except Exception as e:
                status = _status(e)
                daily = "per day" in str(e).lower()  # a daily quota won't recover in seconds: fail closed now
                if status in RETRYABLE_STATUS and not daily and attempt < len(delays):
                    await asyncio.sleep(delays[attempt])  # free-tier rate limits: wait, don't page a human for it
                    continue
                raise LLMUnavailable(f"model API failed ({status or type(e).__name__}): {str(e)[:200]}") from e
        if it.status in ("failed", "cancelled", "budget_exceeded"):
            raise LLMUnavailable(f"model interaction {it.status}: {it.errors}")
        steps = it.steps or []
        for s in steps:
            self.history.append(s.model_dump(exclude_none=True))
        calls = [Call(s.id, s.name, s.arguments if isinstance(s.arguments, dict) else {})
                 for s in steps if s.type == "function_call"]
        texts = [p.text.strip() for s in steps if s.type == "model_output"
                 for p in (s.content or []) if getattr(p, "text", None) and p.text.strip()]
        stop = "tool_use" if calls else ("max_tokens" if it.status == "incomplete" else "end_turn")
        u = it.usage
        inp = (u.total_input_tokens or 0) if u else 0
        out = ((u.total_output_tokens or 0) + (u.total_thought_tokens or 0)) if u else 0
        usage = self.llm.usage(inp, out, (u.total_cached_tokens or 0) if u else 0, self.history[-1 - len(steps)] if steps else None)
        return Turn(texts, calls, stop, usage)

    def add_results(self, results: list[tuple[Call, str, bool]]) -> None:
        for c, text, err in results:
            self.history.append({"type": "function_result", "name": c.name, "call_id": c.id,
                                 "result": [{"type": "text", "text": text}], "is_error": err})

    def add_user(self, text: str) -> None:
        self.history.append({"type": "user_input", "content": [{"type": "text", "text": text}]})
