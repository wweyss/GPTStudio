"""The AI providers GPT Studio can route to, and which of them are usable right now. Pure: no network, no billing.

* A provider with no API key is simply not available: it drops out of every chain, nothing crashes (OpenRouter-only setups keep working).
* `proxyapi` (ruble-invoiced, Russian host) is called directly (use_proxy False); every other provider goes through the explicit Xray proxy.
* Direct text providers other than OpenRouter need a VERIFIED model id per catalog model: a built-in map for the few ids that are known, else
  PROVIDER_MODEL_IDS_JSON {"requesty": {"anthropic/claude-sonnet-5.6": "<their id>"}}. A model without an id for a provider never uses that link.
* Secrets never leave this module: `status()` exposes only configured true / false.
"""
import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Provider:
    name: str
    label: str
    key_env: str
    base_env: str
    base_url: str          # OpenAI-compatible root; the chat endpoint is <root>/chat/completions
    use_proxy: bool = True
    text_direct: bool = False   # a direct text link that needs an explicit model id (everything except OpenRouter)


PROVIDERS = {p.name: p for p in (
    Provider("openrouter", "OpenRouter", "OPENROUTER_API_KEY", "", "https://openrouter.ai/api/v1"),
    Provider("deepseek", "DeepSeek", "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "https://api.deepseek.com", text_direct=True),
    Provider("requesty", "Requesty", "REQUESTY_API_KEY", "REQUESTY_BASE_URL", "https://router.requesty.ai/v1", text_direct=True),
    Provider("proxyapi", "ProxyAPI", "PROXYAPI_API_KEY", "PROXYAPI_BASE_URL", "https://api.proxyapi.ru/openai/v1", use_proxy=False, text_direct=True),
    Provider("kie", "Kie", "KIE_API_KEY", "", "https://api.kie.ai"),
    Provider("fal", "Fal", "FAL_KEY", "", "https://queue.fal.run"),
    Provider("vmodel", "VModel", "VMODEL_API_TOKEN", "", "https://api.vmodel.ai"),
)}
ORDER = tuple(PROVIDERS)

# Direct ids known for certain (DeepSeek's own API names); everything else must come from PROVIDER_MODEL_IDS_JSON.
KNOWN_MODEL_IDS = {"deepseek": {"deepseek/deepseek-chat": "deepseek-chat", "deepseek/deepseek-r1": "deepseek-reasoner"}}


def api_key(name) -> str:
    provider = PROVIDERS.get(name)
    return os.getenv(provider.key_env, "").strip() if provider else ""


def enabled(name) -> bool:
    if name == "vmodel" and os.getenv("VMODEL_ENABLED") != "true":
        return False
    return bool(api_key(name))


def base_url(name) -> str:
    provider = PROVIDERS[name]
    value = (os.getenv(provider.base_env, "").strip() if provider.base_env else "") or provider.base_url
    return value.rstrip("/") if urlsplit(value).scheme == "https" else provider.base_url   # https only: an odd env value never redirects keys


def chat_url(name) -> str:
    return base_url(name) + "/chat/completions"


def use_proxy(name) -> bool:
    provider = PROVIDERS.get(name)
    return provider.use_proxy if provider else True


def model_ids() -> dict:
    try:
        raw = json.loads(os.getenv("PROVIDER_MODEL_IDS_JSON") or "{}")
    except ValueError:
        return {}
    return {str(p): {str(k): str(v) for k, v in row.items() if isinstance(v, str) and v} for p, row in raw.items() if isinstance(row, dict)} if isinstance(raw, dict) else {}


def link_model(name, slug):
    """Model id to send to `name` for the catalog model `slug`; None = this provider has no verified id for it (the link is skipped)."""
    if name == "vmodel":
        return None  # media only
    if name == "openrouter":
        return slug
    return model_ids().get(name, {}).get(slug) or KNOWN_MODEL_IDS.get(name, {}).get(slug)


def default_text_chain(slug) -> tuple:
    """Built-in chain of a text model: DeepSeek direct then OpenRouter; closed flagships OpenRouter, Requesty, ProxyAPI; others OpenRouter only."""
    vendor = slug.split("/", 1)[0]
    if vendor == "deepseek":
        return ("deepseek", "openrouter")
    if vendor in ("anthropic", "openai", "google"):
        return ("openrouter", "requesty", "proxyapi")
    return ("openrouter",)


def text_chain(slug, configured=None) -> list:
    """Usable links, in order, for a text model: admin / spec chain (or the default) filtered to providers that have a key and a model id.
    OpenRouter is never dropped from a model it served before, so the single-provider behaviour is the floor."""
    wanted = [p for p in (configured or default_text_chain(slug)) if p in PROVIDERS]
    links = [p for p in wanted if enabled(p) and link_model(p, slug)]
    if not links and enabled("openrouter"):
        links = ["openrouter"]
    return links


def status() -> list:
    """[{id, label, configured, proxy}] for the admin screen. No secrets."""
    return [{"id": p.name, "label": p.label, "configured": enabled(p.name), "proxy": p.use_proxy} for p in PROVIDERS.values()]
