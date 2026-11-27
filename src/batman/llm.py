"""One model call per agent step, with cost accounting. Any API failure raises LLMUnavailable,
and the agent fails closed: no further actions, straight to a human."""
import hashlib
import json
import os

import anthropic

# USD per million tokens (input, output), Anthropic first-party prices. Haiku 5.5 is for prompts up to 100K tokens.
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00), "claude-opus-5-5": (4.00, 20.00)}


class LLMUnavailable(Exception):
    pass


def cost_usd(model: str, usage) -> float:
    inp, out = PRICES.get(model, PRICES["claude-sonnet-5-5"])
    cache_w = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_r = getattr(usage, "cache_read_input_tokens", 0) or 0
    return (usage.input_tokens * inp + cache_w * inp * 1.25 + cache_r * inp * 0.1 + usage.output_tokens * out) / 1e6


class LLM:
    def __init__(self, cfg):
        self.cfg = cfg
        self.client = anthropic.AsyncAnthropic(timeout=cfg.llm_timeout_s, max_retries=2)

    def _client(self):
        if os.path.exists(os.path.join(self.cfg.deploy_dir, "flags", "llm_outage")):
            # Chaos scenario: an unroutable address, so the real network-failure path runs.
            return self.client.with_options(base_url="http://10.255.255.1", timeout=3.0, max_retries=0)
        return self.client

    async def step(self, system: str, tools: list, messages: list):
        try:
            resp = await self._client().messages.create(
                model=self.cfg.model, max_tokens=8000, system=system, tools=tools, messages=messages,
                cache_control={"type": "ephemeral"},
            )
        except anthropic.APIStatusError as e:
            raise LLMUnavailable(f"model API returned {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:  # includes timeouts
            raise LLMUnavailable(f"model API unreachable: {type(e).__name__}") from e
        u = resp.usage
        return resp, {
            "model": self.cfg.model,
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cache_read_tokens": getattr(u, "cache_read_input_tokens", 0) or 0,
            "cost_usd": round(cost_usd(self.cfg.model, u), 6),
            "prompt_sha": hashlib.sha256(json.dumps(messages[-1], default=str).encode()).hexdigest()[:12],
        }
