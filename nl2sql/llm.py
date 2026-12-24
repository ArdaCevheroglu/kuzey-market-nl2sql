"""Dil modeli istemcileri.

Sağlayıcı ortam değişkenlerinden seçilir, anahtar koda ya da dosyaya yazılmaz:

    LLM_PROVIDER   gemini | anthropic | local   (yoksa anahtarı bulunan ilk sağlayıcı, o da yoksa local)
    LLM_MODEL      varsayılan modeli değiştirir
    LLM_BASE_URL   OpenAI uyumlu herhangi bir sunucu (LM Studio, Ollama, vLLM...)
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .prompt import PLAN_SCHEMA

TIMEOUT_S = 300
MAX_TRIES = 6
RETRYABLE = {408, 409, 429, 500, 502, 503, 504, 529}


class LLMError(Exception):
    """Modele ulaşılamadı ya da istek reddedildi. SQL'i düzelterek çözülmez."""


class BadRequest(LLMError):
    """Sunucu isteğin biçimini kabul etmedi (HTTP 400)."""


@dataclass(frozen=True)
class Provider:
    name: str
    key_env: str
    model: str
    base_url: str
    price_in: float  # 1 milyon girdi token'ı için USD
    price_out: float
    options: dict[str, Any] = field(default_factory=dict)


PROVIDERS = {
    provider.name: provider
    for provider in (
        Provider(
            "gemini",
            "GEMINI_API_KEY",
            "gemini-3.8-flash",
            "https://generativelanguage.googleapis.com/v1beta/openai",
            1.50,
            7.50,
            {"reasoning_effort": "low"},
        ),
        Provider("anthropic", "ANTHROPIC_API_KEY", "claude-opus-5-6", "", 4.00, 20.00),
        Provider(
            "local",
            "LLM_API_KEY",
            "qwen/qwen3.6-35b-a3b",
            "http://localhost:1234/v1",
            0.0,
            0.0,
            {"temperature": 0, "max_tokens": 4000, "reasoning_effort": "none"},
        ),
    )
}


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int
    output_tokens: int


def choose_provider(env: dict[str, str] | os._Environ[str] = os.environ) -> Provider:
    name = env.get("LLM_PROVIDER", "").strip().lower()
    if not name:
        if env.get("LLM_BASE_URL"):
            name = "local"
        else:
            name = next((p.name for p in PROVIDERS.values() if p.name != "local" and env.get(p.key_env)), "local")
    if name not in PROVIDERS:
        raise LLMError(f"Bilinmeyen LLM_PROVIDER: {name}. Seçenekler: {', '.join(PROVIDERS)}.")
    provider = PROVIDERS[name]
    if name != "local" and not env.get(provider.key_env):
        raise LLMError(f"{provider.key_env} ortam değişkeni tanımlı değil.")
    return provider


def connect(env: dict[str, str] | os._Environ[str] = os.environ) -> "ChatClient | ClaudeClient":
    provider = choose_provider(env)
    model = env.get("LLM_MODEL") or provider.model
    key = env.get(provider.key_env, "")
    if provider.name == "anthropic":
        return ClaudeClient(provider, model, key)
    return ChatClient(provider, model, key, env.get("LLM_BASE_URL") or provider.base_url)


class ChatClient:
    """OpenAI uyumlu /chat/completions istemcisi (Gemini, LM Studio, Ollama...)."""

    def __init__(self, provider: Provider, model: str, api_key: str, base_url: str):
        self.provider = provider
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Content-Type": "application/json", "User-Agent": "nl2sql/1.0"}
        if api_key:
            self._headers["Authorization"] = f"Bearer {api_key}"
        self._schema_supported = True

    def complete(self, system: str, user: str) -> Completion:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            **self.provider.options,
        }
        schema = {"type": "json_schema", "json_schema": {"name": "plan", "strict": True, "schema": PLAN_SCHEMA}}
        try:
            reply = self._post(body | {"response_format": schema} if self._schema_supported else body)
        except BadRequest:
            if not self._schema_supported:
                raise
            reply = self._post(body)  # biçim prompt'ta da anlatılıyor, Plan.parse yine denetler
            self._schema_supported = False
        usage = reply.get("usage") or {}
        prompt_tokens = usage.get("prompt_tokens", 0)
        # Düşünme token'ları bazı sağlayıcılarda completion_tokens'a yazılmaz; toplamdan hesapla.
        output_tokens = max(usage.get("total_tokens", 0) - prompt_tokens, usage.get("completion_tokens", 0))
        return Completion(reply["choices"][0]["message"].get("content") or "", prompt_tokens, output_tokens)

    def _post(self, body: dict) -> dict:
        request = urllib.request.Request(self._url, json.dumps(body).encode("utf-8"), self._headers)
        for attempt in range(1, MAX_TRIES + 1):
            wait = 2.0**attempt
            try:
                with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                problem = f"HTTP {error.code}: {error.read(500).decode('utf-8', 'replace')}"
                if error.code not in RETRYABLE:
                    raise (BadRequest if error.code == 400 else LLMError)(problem) from error
                wait = float(error.headers.get("Retry-After") or wait)
            except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
                problem = f"{self._url} adresine ulaşılamadı: {getattr(error, 'reason', error)}"
                if isinstance(getattr(error, "reason", error), ConnectionRefusedError):  # beklemenin yararı yok
                    hint = "Yerel model sunucusunu başlatın ya da GEMINI_API_KEY veya ANTHROPIC_API_KEY tanımlayın."
                    raise LLMError(f"{problem}\n{hint}" if self.provider.name == "local" else problem) from error
            if attempt < MAX_TRIES:
                time.sleep(min(wait, 60))
        raise LLMError(problem)


class ClaudeClient:
    """Claude için resmi SDK. Yalnızca bu sağlayıcı seçilirse `anthropic` paketi gerekir."""

    def __init__(self, provider: Provider, model: str, api_key: str):
        try:
            import anthropic
        except ImportError as error:
            raise LLMError("Claude kullanmak için: pip install anthropic") from error
        self.provider = provider
        self.model = model
        self._errors = anthropic.AnthropicError
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=MAX_TRIES - 1, timeout=TIMEOUT_S)

    def complete(self, system: str, user: str) -> Completion:
        try:
            reply = self._client.messages.create(
                model=self.model,
                max_tokens=16_000,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": PLAN_SCHEMA}},
            )
        except self._errors as error:
            raise LLMError(f"Claude API: {error}") from error
        usage = reply.usage
        input_tokens = usage.input_tokens + (usage.cache_creation_input_tokens or 0) + (usage.cache_read_input_tokens or 0)
        # Yanıt yarıda kesildiyse ya da reddedildiyse metin boş döner; çağıran bunu hatalı yanıt sayar.
        text = next((b.text for b in reversed(reply.content) if b.type == "text"), "") if reply.stop_reason == "end_turn" else ""
        return Completion(text, input_tokens, usage.output_tokens)
