"""Provider presets: base URL, key env var and a default model (ADR 0007).

Each preset was checked against the provider's official documentation on 2026-12-04; the URL
is in `doc_url`. Where that page did not state something (often the env var name), the
`notes` say so and the value follows the provider's examples or common convention. Model
catalogues change often: `magister models check` verifies a preset with your own key, and
every field can be overridden in `magister.models.yaml`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Kind = Literal["openai", "anthropic"]
TokensField = Literal["max_tokens", "max_completion_tokens"]


@dataclass(frozen=True)
class Preset:
    name: str
    kind: Kind
    base_url: str
    api_key_env: str | None
    default_model: str | None
    doc_url: str
    requires_key: bool = True
    max_tokens_field: TokensField = "max_tokens"
    notes: str = ""


PRESETS: dict[str, Preset] = {
    p.name: p
    for p in (
        Preset(
            "openai",
            "openai",
            # https://developers.openai.com/api/docs/models/gpt-6-luna (model id, Chat
            # Completions route v1/chat/completions, $0.10 / $0.50 per 1M tokens)
            "https://api.openai.com/v1",
            "OPENAI_API_KEY",
            "gpt-6-luna",
            "https://developers.openai.com/api/docs/models/gpt-6-luna",
            max_tokens_field="max_completion_tokens",
            notes="API key from platform.openai.com; a ChatGPT subscription is not an API key.",
        ),
        Preset(
            "anthropic",
            "anthropic",
            # https://platform.claude.com/docs/en/api/overview (base URL, x-api-key,
            # anthropic-version) and .../about-claude/models/overview (model ids)
            "https://api.anthropic.com",
            "ANTHROPIC_API_KEY",
            "claude-haiku-5-5",
            "https://platform.claude.com/docs/en/about-claude/models/overview",
            notes="Developer API key from platform.claude.com; never a Claude.ai login.",
        ),
        Preset(
            "gemini",
            "openai",
            # https://ai.google.dev/gemini-api/docs/openai (base URL, Bearer GEMINI_API_KEY,
            # example model gemini-3.8-flash)
            "https://generativelanguage.googleapis.com/v1beta/openai",
            "GEMINI_API_KEY",
            "gemini-3.8-flash",
            "https://ai.google.dev/gemini-api/docs/openai",
            notes="Free tier available with an AI Studio key (rate-limited).",
        ),
        Preset(
            "groq",
            "openai",
            # https://console.groq.com/docs/openai (base URL, GROQ_API_KEY) and
            # https://console.groq.com/docs/models (production model ids). The former default,
            # llama-3.3-70b-versatile, was shut down on 2026-08-16 for free and developer tiers;
            # https://console.groq.com/docs/deprecations names openai/gpt-oss-120b as its
            # replacement (production; 0.33/0.71 USD per 1M tokens; read on 2026-12-17).
            "https://api.groq.com/openai/v1",
            "GROQ_API_KEY",
            "openai/gpt-oss-120b",
            "https://console.groq.com/docs/openai",
            notes="Free tier with rate limits.",
        ),
        Preset(
            "openrouter",
            "openai",
            # https://openrouter.ai/docs/quickstart (base URL, OPENROUTER_API_KEY) and
            # https://openrouter.ai/docs/guides/routing/routers/free-router (openrouter/free)
            "https://openrouter.ai/api/v1",
            "OPENROUTER_API_KEY",
            "openrouter/free",
            "https://openrouter.ai/docs/quickstart",
            notes="'openrouter/free' picks a free model at random; ':free' suffix pins one.",
        ),
        Preset(
            "mistral",
            "openai",
            # https://docs.mistral.ai/api/endpoint/chat (POST https://api.mistral.ai/v1/chat/
            # completions, Bearer auth, mistral-small-latest). The env var name is not stated
            # there; MISTRAL_API_KEY follows Mistral's SDK examples.
            "https://api.mistral.ai/v1",
            "MISTRAL_API_KEY",
            "mistral-small-latest",
            "https://docs.mistral.ai/api/endpoint/chat",
        ),
        Preset(
            "cloudflare",
            "openai",
            # https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility
            # (base URL with the account id, CLOUDFLARE_API_KEY, @cf/meta/llama-3.1-8b-instruct)
            "https://api.cloudflare.com/client/v4/accounts/${CLOUDFLARE_ACCOUNT_ID}/ai/v1",
            "CLOUDFLARE_API_KEY",
            "@cf/meta/llama-3.1-8b-instruct",
            "https://developers.cloudflare.com/workers-ai/configuration/open-ai-compatibility",
            notes="Needs CLOUDFLARE_ACCOUNT_ID too. Daily free allocation on Workers AI.",
        ),
        Preset(
            "nvidia",
            "openai",
            # https://docs.api.nvidia.com/nim/reference/llm-apis (integrate.api.nvidia.com,
            # POST /v1/chat/completions, meta/llama-3.1-8b-instruct). The env var name is not
            # stated there; NVIDIA_API_KEY is the common convention.
            "https://integrate.api.nvidia.com/v1",
            "NVIDIA_API_KEY",
            "meta/llama-3.1-8b-instruct",
            "https://docs.api.nvidia.com/nim/reference/llm-apis",
            notes="Free developer credits on build.nvidia.com.",
        ),
        Preset(
            "cohere",
            "openai",
            # https://docs.cohere.com/docs/compatibility-api (base URL, CO_API_KEY in the cURL
            # example, command-a-plus-05-2026)
            "https://api.cohere.ai/compatibility/v1",
            "CO_API_KEY",
            "command-a-plus-05-2026",
            "https://docs.cohere.com/docs/compatibility-api",
            notes="Trial keys are free and rate-limited.",
        ),
        Preset(
            "sambanova",
            "openai",
            # https://docs.sambanova.ai/docs/en/get-started/api-keys-urls (base URL) and
            # .../features/openai-compatibility (example model MiniMax-M3.1-Flash). The env
            # var name is not stated; SAMBANOVA_API_KEY is the common convention.
            "https://api.sambanova.ai/v1",
            "SAMBANOVA_API_KEY",
            "MiniMax-M3.1-Flash",
            "https://docs.sambanova.ai/docs/en/get-started/api-keys-urls",
        ),
        Preset(
            "ollama",
            "openai",
            # https://docs.ollama.com/api/openai-compatibility (http://localhost:11434/v1/, key
            # required by clients but ignored, example model gpt-oss:20b)
            "http://localhost:11434/v1",
            None,
            "gpt-oss:20b",
            "https://docs.ollama.com/api/openai-compatibility",
            requires_key=False,
            notes="Local: no key, no cost. Pull the model first (ollama pull gpt-oss:20b).",
        ),
        Preset(
            "lmstudio",
            "openai",
            # https://lmstudio.ai/docs/developer/openai-compat (http://localhost:1234/v1; the
            # model identifier is whatever LM Studio shows, so there is no default)
            "http://localhost:1234/v1",
            None,
            None,
            "https://lmstudio.ai/docs/developer/openai-compat",
            requires_key=False,
            notes="Local: no key, no cost. Set `model` to the identifier LM Studio shows.",
        ),
    )
}
