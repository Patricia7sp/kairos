"""Fallback curado de modelos agentic conhecidos pelo Kairos."""

from __future__ import annotations

from kairos_providers.contracts import (
    CatalogModel,
    CatalogOrigin,
    ModelCapabilities,
    ModelKind,
    ModelStability,
    ProviderModelRef,
)


def _model(
    provider: str,
    model: str,
    display_name: str,
    *,
    kind: ModelKind = ModelKind.MODEL,
    stability: ModelStability = ModelStability.STABLE,
    tools: bool = True,
) -> CatalogModel:
    return CatalogModel(
        ref=ProviderModelRef(provider, model, kind),
        display_name=display_name,
        capabilities=ModelCapabilities(chat=True, tools=tools),
        stability=stability,
        origins=frozenset({CatalogOrigin.CURATED}),
    )


_CURATED_MODELS = (
    # Mantidos enquanto ``ProviderManager`` ainda atende superfícies legadas.
    _model("openai", "gpt-4o", "GPT-4o"),
    _model("openai", "gpt-5.6-sol", "GPT 5.6 Sol"),
    _model("openai", "gpt-5.6-terra", "GPT 5.6 Terra"),
    _model("openai", "gpt-5.6-luna", "GPT 5.6 Luna"),
    _model("anthropic", "claude-opus-5-5", "Claude Opus 5.5"),
    _model("anthropic", "claude-sonnet-5-5", "Claude Sonnet 5.5"),
    _model("anthropic", "claude-haiku-5-5", "Claude Haiku 5.5"),
    _model("anthropic", "claude-fable-5-2", "Claude Fable 5.2"),
    _model("anthropic", "claude-fable-5", "Claude Fable 5"),
    _model("anthropic", "claude-opus-5", "Claude Opus 5"),
    _model("anthropic", "claude-sonnet-5", "Claude Sonnet 5"),
    _model(
        "anthropic",
        "claude-haiku-4-5-20251001",
        "Claude Haiku 4.5",
    ),
    # Apelidos do Claude Code: ele resolve cada um para a versão atual.
    _model("claude", "opus", "Claude Opus"),
    _model("claude", "sonnet", "Claude Sonnet"),
    _model("claude", "haiku", "Claude Haiku"),
    _model("claude", "fable", "Claude Fable"),
    _model("gemini", "gemini-3.7-flash", "Gemini 3.7 Flash"),
    _model("gemini", "gemini-2.0-flash", "Gemini 2.0 Flash"),
    _model("deepseek", "deepseek-v4-pro", "DeepSeek V4 Pro"),
    _model("deepseek", "deepseek-v4-flash", "DeepSeek V4 Flash"),
    _model("openrouter", "openrouter/free", "OpenRouter Free"),
    _model("mistral", "mistral-large-latest", "Mistral Large"),
    _model("mistral", "mistral-small-latest", "Mistral Small"),
    _model("xai", "grok-4", "Grok 4"),
    _model("xai", "grok-4-fast", "Grok 4 Fast"),
    _model(
        "together",
        "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "Llama 3.3 70B (Together)",
    ),
    _model(
        "together",
        "meta-llama/Llama-4-Maverick-17B-128E-Instruct-FP8",
        "Llama 4 Maverick (Together)",
        stability=ModelStability.PREVIEW,
    ),
    _model("together", "Qwen/Qwen2.5-72B-Instruct-Turbo", "Qwen 2.5 72B (Together)"),
    _model("perplexity", "sonar-pro", "Sonar Pro", tools=False),
    _model("perplexity", "sonar", "Sonar", tools=False),
    _model(
        "perplexity",
        "sonar-reasoning",
        "Sonar Reasoning",
        stability=ModelStability.PREVIEW,
        tools=False,
    ),
    _model(
        "gemini",
        "antigravity",
        "Antigravity",
        kind=ModelKind.REMOTE_AGENT,
        stability=ModelStability.PREVIEW,
    ),
)


def curated_models() -> tuple[CatalogModel, ...]:
    return _CURATED_MODELS
