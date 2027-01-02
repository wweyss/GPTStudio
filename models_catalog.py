"""Single registry of every model GPT Studio sells. No credit prices live here: only USD
fallbacks (used when OpenRouter's price list is unreachable) and target margin categories.
Credit prices are computed on the fly: live USD tariff x CBR rate x margin (see pricing.py)."""
import math
import os
from dataclasses import dataclass, replace as dc_replace
from decimal import ROUND_UP, Decimal

import openrouter_pricing
import price_experiments
import provider_prices
import provider_registry
import reasoning_caps
from cbr_rate import get_usd_rub
from pricing import LENGTH_MIN, PAID_ONLY_CATEGORIES, credit_coefficient, fixed_price, price_at_margin, ref_surcharge_usd, start_cost_usd, text_price, tokens_cost_usd, voice_cost_usd, voice_price

TEXT_CEILING_PROMPT_TOKENS = 8000      # context assumed for the price ceiling shown / enforced for one browser text answer
TEXT_CEILING_COMPLETION_TOKENS = 10000  # = anti_abuse.TEXT_MAX_TOKENS (explicit completion cap)


@dataclass(frozen=True)
class Route:
    """One link of a model's provider chain: `provider` (provider_registry name) and, for a direct provider, its own verified model id."""
    provider: str
    model: str = ""


@dataclass(frozen=True)
class ModelSpec:
    key: str                      # stable slot / button key
    kind: str                     # text | image | video | music
    model: str                    # preferred OpenRouter (or fal) model ID
    title: str
    category: str                 # pricing.MARGINS key
    desc: str = ""
    glyph: str = ""
    bonus_ok: bool = False        # text and ultra-cheap VModel photo utilities: may be paid with bonus_credits
    reserves: tuple = ()          # retired: a model is never replaced by another slug (kept empty everywhere)
    fallback_usd: Decimal | None = None   # flat USD per generation
    fallback_rates: tuple | None = None   # text: USD per 1M tokens (prompt, completion)
    brand: str = ""               # local SVG icon id in the Mini App
    request_usd: Decimal = Decimal(0)     # text: per-request search surcharge (conservative tier) added to the cost
    window: int = 32000           # text: context window used only when the live list has none (deliberately small)
    hint: str = ""                # short dynamic caption under selects: engine tagline
    reserve_usd: Decimal | None = None    # flat USD floor used when a reserve slug serves the slot
    legacy_media: bool = False    # photo/video sold before Sprint 5: stays sellable without a specialised-catalog entry
    duration: int = 5             # video: seconds requested (economy default)
    resolution: str = ""          # video: requested resolution (480p/720p), priced and sent identically
    recommended: bool = False     # display-only badge/sort flag "Рекомендуем"
    is_new: bool = False          # display-only badge/sort flag "NEW"
    provider: str = ""            # "fal" = served by fal.ai (needs FAL_KEY); empty = OpenRouter
    group: str = ""               # display-only: slots of one model that differ only by duration share a group
    hidden: bool = False          # legacy slot: still priced and accepted (history, drafts), but no picker offers it
    web_only: bool = False        # sold in the browser studio only (not offered in the Telegram bot / Mini App)
    ref_image: bool = False       # image: accepts 1-4 reference photos (image-to-image / multimodal input) in the browser studio
    bot_only: bool = False        # offered in the Telegram bot only (the browser studio has a unified equivalent)
    vision: bool = False          # text: accepts photos as multimodal input (browser studio attachments)
    usd_per_1k: Decimal | None = None     # voice: provider tariff, USD per 1000 input characters (fal.ai)
    max_chars: int = 0            # voice: the most characters one request may hold (provider / product limit)
    max_prompt: int = 0           # image / video: the model's own prompt limit in characters (0 = the product limit WEB_MEDIA_PROMPT, 4000)
    ref_input_usd: Decimal = Decimal(0)   # image: provider fee per attached reference photo (USD, billed with every output) — added to the price
    max_refs: int = 0             # input photos the model takes in one request (0 = derive from the kind, see ref_limit); the product cap is MAX_IMAGE_COUNT
    supports_portrait_refs: bool = True   # False: the provider is known to reject / block reference photos with people's faces
    audio: bool = False           # video: native audio is requested from the provider and priced (generate_audio=true)
    audio_toggle: bool = False    # video: the user may switch the audio off; ONLY where both prices are verified equal (PixVerse V7: audio is free) - the price never changes
    audio_pair: bool = False      # video: sound changes the price, so "with / without sound" are TWO slots (same group, resolution and duration, `audio` True / False); the sound pill switches between them
    web_search: bool = False      # text: the answer is grounded in a live internet search (Perplexity Sonar)
    res_usd: tuple = ()           # image: ((tier, USD per output image), ...) verified provider tariffs; empty = no resolution choice
    res_route: str = ""           # image: "kie" = a chosen tier is served ONLY by the Kie.ai twin (never by the native provider, whose tier cost is unverified)
    routes: tuple = ()            # Route(provider, model id) chain, primary first; empty = the default chain of the vendor (provider_registry.default_text_chain)
    prompt_cache: str = ""        # text: "explicit" = cache_control breakpoints (Anthropic / Gemini) | "auto" = provider prefix cache, nothing to send | "" = derive from the model id (cache_mode)
    reasoning: str = "none"       # text: none = no chain of thought | toggleable = hybrid, can be switched off (off by default) | always_on = cannot be disabled

    @property
    def res_label(self) -> str:
        """Video resolution tier of the slot for price matching / labels: the requested one, else the standard 720p tier
        (display only: it is never sent to a provider that was not asked for a resolution)."""
        return self.resolution or "720p" if self.kind == "video" else ""

    @property
    def inputs(self) -> tuple:
        """Reference inputs of a video slot that the configured provider endpoint really takes: start_frame, then end_frame (needs start_frame)."""
        if self.kind == "video" and self.model == V2V_MODEL:
            return V2V_INPUTS   # Kling 4.0 Flash video-to-video: the source clip + an optional reference photo, never frames / audio
        if self.kind == "video" and self.model == MOTION_MODEL:
            return MOTION_INPUTS   # Kling 2.6 Motion Control: the character photo + the driving clip, never frames / audio
        if self.kind == "video" and self.model == OMNI_MODEL:
            return OMNI_INPUTS   # Kling 4.0 Omni Reference: optional photo and / or clip, never frames / audio
        if self.provider == "vmodel":
            return VMODEL_INPUTS.get(self.model, ())   # VModel suite: donor face + target photo / clip, or portrait + speech; never frames
        if self.kind != "video" or ref_limit(self) < 1:
            return ()
        frames = ("start_frame", "end_frame") if self.model in END_FRAME_MODELS else ("start_frame",)
        return frames + REF_MEDIA_SLOTS if self.model in REF_MEDIA_RATES and not self.provider else frames

    @property
    def resolutions(self) -> tuple:
        return tuple(tier for tier, _ in self.res_usd)

    @property
    def paid_only(self):
        return self.category in PAID_ONLY_CATEGORIES and not self.bonus_ok


NANO_BANANA_LITE = "flux"   # slot key of Nano Banana 2 Lite (google/gemini-3.1-flash-lite-image). Historic name: it is NOT the FLUX family (flux_dev / flux31 / flux31_fast)
BONUS_MEDIA_MODELS = frozenset({NANO_BANANA_LITE})   # the light model of the free trial: the only media model payable with bonus coins
BONUS_MEDIA_MAX = 250                      # the welcome pack: a job that costs no more may use bonus coins


def bonus_media(spec, credits) -> bool:
    """A job on a BONUS_MEDIA_MODELS model priced at most BONUS_MEDIA_MAX coins may use bonus coins (the price is the server quote, never the browser's)."""
    return getattr(spec, "key", None) in BONUS_MEDIA_MODELS and isinstance(credits, int) and 0 < credits <= BONUS_MEDIA_MAX


def cache_mode(spec) -> str:
    """Prompt-cache mode of a text model: the catalog value, else by vendor (Anthropic / Gemini need explicit breakpoints; DeepSeek / OpenAI cache a stable prefix by themselves)."""
    if spec.prompt_cache:
        return spec.prompt_cache
    vendor = spec.model.split("/", 1)[0]
    return "explicit" if vendor == "anthropic" or spec.model.startswith("google/gemini") else ("auto" if vendor in ("deepseek", "openai") else "")


def tier_route_ready(spec) -> bool:
    """A kie-only tier needs the Kie.ai twin of the slot (KIE_MEDIA_MODELS + KIE_API_KEY); other slots keep their own provider."""
    if spec.res_route != "kie":
        return True
    import kie_client
    return bool(kie_client.media_route(spec.key))


def tiers(**usd) -> tuple:
    """res_usd of a slot: tiers(**{"1K": "0.03", "2K": "0.06"}) -> (("1K", Decimal), ("2K", Decimal))."""
    return tuple((tier, Decimal(value)) for tier, value in usd.items())


def res_tier_usd(spec, resolution):
    """Provider USD of the requested tier; None when the slot does not sell that tier."""
    return dict(spec.res_usd).get(resolution) if resolution else None


def _m(value):
    return Decimal(value) / Decimal(1_000_000)


TEXT = (
    ModelSpec("primary", "text", "deepseek/deepseek-chat", "DeepSeek V4", "mass_text",
              "DeepSeek V4 • Быстрые диалоги, код и повседневные задачи", "D", brand="deepseek", hint="быстрые ответы",
              bonus_ok=True, fallback_rates=("0.30", "1.20")),
    ModelSpec("haiku", "text", "anthropic/claude-haiku-5.5", "Claude Haiku 5.5", "mass_text",
              "Claude Haiku 5.5 — Быстрый и дешёвый Claude", "✳", brand="anthropic", hint="быстрый и дешёвый Claude",
              bonus_ok=True, fallback_rates=("1", "5"), is_new=True, vision=True, reasoning="toggleable"),
    ModelSpec("r1", "text", "deepseek/deepseek-r1", "DeepSeek R1 Логика", "flagship_text",
              "DeepSeek R1 • Пошаговое рассуждение, математика и сложный код", "R", brand="deepseek", hint="логика и математика", fallback_rates=("0.55", "2.19"), reasoning="always_on"),
    ModelSpec("gpt4o", "text", "openai/gpt-4o", "GPT-4o", "flagship_text",
              "OpenAI GPT-4o • Универсальный флагман для текстов и аналитики", "GPT", brand="openai", hint="универсальный флагман", fallback_rates=("2.50", "10"), vision=True),
    ModelSpec("astra", "text", "openai/gpt-6.3-astra", "GPT Astra 6.3", "flagship_text",
              "OpenAI GPT Astra 6.3 • Новый флагман для сложных задач и аналитики", "GPT", brand="openai", hint="новый флагман OpenAI",
              fallback_rates=("8", "40"), recommended=True, is_new=True, vision=True, reasoning="toggleable"),
    # Qwen (Alibaba Cloud). Fallback rates are conservative estimates for OpenRouter's list price; the live price always wins
    # and a slug missing from the live catalog makes the slot unavailable (never silently replaced).
    ModelSpec("qwen3", "text", "qwen/qwen3-235b-a22b", "Qwen3 235B", "mass_text",
              "Qwen3 235B — Универсальная модель с сильной логикой и многоязычностью", "Q", brand="qwen", hint="логика и многоязычность",
              bonus_ok=True, fallback_rates=("0.30", "1.20")),  # mass_text category = base model payable with bonus coins
    ModelSpec("qwen_max", "text", "qwen/qwen-max", "Qwen Max", "flagship_text",
              "Qwen Max — Флагман Alibaba для сложных задач и кода", "Q", brand="qwen", hint="флагман Alibaba",
              fallback_rates=("1.60", "6.40")),
    # Added 2026-12-14 from the live OpenRouter list (rates are USD per 1M tokens; the live price always wins at sale time).
    ModelSpec("deepseek_flash", "text", "deepseek/deepseek-v4.1-flash-1214", "DeepSeek V4.1 Flash", "mass_text",
              "DeepSeek V4.1 Flash — Очень быстрые и дешёвые ответы, контекст 1M", "D", brand="deepseek", hint="быстро и дёшево",
              bonus_ok=True, fallback_rates=("0.15", "0.60"), is_new=True, reasoning="toggleable"),
    ModelSpec("sonnet56", "text", "anthropic/claude-sonnet-5.6", "Claude Sonnet 5.6", "flagship_text",
              "Claude Sonnet 5.6 — Лучше пишет код, рассуждает и помогает с интерфейсами; сильный русский язык", "✳", brand="anthropic", hint="код, тексты, редактура",
              fallback_rates=("2", "10"), is_new=True, recommended=True, vision=True, reasoning="toggleable"),  # replaces Claude Sonnet 4.6 (one Sonnet in the catalog)
    # Claude 5.5 stays selectable next to 5.6 under its own keys (5.6 = sonnet56/opus56; the old keys sonnet55/opus55 were 5.6 slots too).
    ModelSpec("sonnet5_5", "text", "anthropic/claude-sonnet-5.5", "Claude Sonnet 5.5", "flagship_text",
              "Claude Sonnet 5.5 — Предыдущий Sonnet: код, тексты и редактура; сильный русский язык", "✳", brand="anthropic", hint="код, тексты, редактура",
              fallback_rates=("2", "10"), vision=True, reasoning="toggleable"),
    ModelSpec("fable52", "text", "anthropic/claude-fable-5.2", "Claude Fable 5.2", "flagship_text",
              "Claude Fable 5.2 — Топовый Claude для сложных задач", "✳", brand="anthropic", hint="топовый Claude",
              fallback_rates=("8", "40"), is_new=True, vision=True, reasoning="toggleable"),
    ModelSpec("opus56", "text", "anthropic/claude-opus-5.6", "Claude Opus 5.6", "flagship_text",
              "Claude Opus 5.6 — Самый глубокий Claude: сложный код, многошаговые рассуждения и разбор интерфейсов", "✳", brand="anthropic", hint="глубокий анализ и код", fallback_rates=("4", "20"), is_new=True, vision=True, reasoning="toggleable", web_only=True),  # live OpenRouter prices win
    ModelSpec("opus5_5", "text", "anthropic/claude-opus-5.5", "Claude Opus 5.5", "flagship_text",
              "Claude Opus 5.5 — Предыдущий Opus: сложный код и многошаговые рассуждения", "✳", brand="anthropic", hint="глубокий анализ и код", fallback_rates=("4", "20"), vision=True, reasoning="toggleable", web_only=True),
    ModelSpec("sol62", "text", "openai/gpt-6.2-sol", "GPT Sol 6.2", "flagship_text",
              "OpenAI GPT Sol 6.2 — Мощный GPT по доступной цене", "GPT", brand="openai", hint="мощный GPT",
              fallback_rates=("2", "10"), is_new=True, vision=True, reasoning="toggleable"),
    ModelSpec("gemini4", "text", "google/gemini-4-neon", "Gemini 4 Neon", "flagship_text",
              "Google Gemini 4 Neon — Мультимодальный флагман, контекст 1M", "G", brand="google", hint="флагман Google",
              fallback_rates=("3", "15"), is_new=True, vision=True, reasoning="toggleable"),
    ModelSpec("qwen4_max", "text", "qwen/qwen4-max", "Qwen4 Max", "flagship_text",
              "Qwen4 Max — Новый флагман Alibaba для кода и логики", "Q", brand="qwen", hint="флагман Alibaba",
              fallback_rates=("1.425", "4.275"), is_new=True, reasoning="toggleable"),
    ModelSpec("qwen4_fast", "text", "qwen/qwen4-35b-a3b", "Qwen4 35B", "mass_text",
              "Qwen4 35B — Сверхдешёвая модель для повседневных задач", "Q", brand="qwen", hint="сверхдёшево",
              bonus_ok=True, fallback_rates=("0.03", "0.15"), is_new=True, reasoning="toggleable"),
    # Added 2026-12-18 from the live OpenRouter list (GET /api/v1/models; x-ai/grok-4.1-fast and x-ai/grok-4 are NOT listed any more, so the current
    # xAI slugs are sold instead): grok-4.3 $1.25 / $2.50 per 1M tokens (1M context), grok-4.7 $2 / $6 (500K); both take photos and a reasoning parameter.
    ModelSpec("grok43", "text", "x-ai/grok-4.3", "Grok 4.3", "flagship_text",
              "Grok 4.3 — xAI: быстрые умные ответы и огромный контекст 1M", "G", brand="grok", hint="быстро, контекст 1M",
              fallback_rates=("1.25", "2.50"), is_new=True, vision=True, reasoning="toggleable", web_only=True),
    ModelSpec("grok47", "text", "x-ai/grok-4.7", "Grok 4.7", "flagship_text",
              "Grok 4.7 — Флагман xAI: сложные задачи, код и анализ", "G", brand="grok", hint="флагман xAI",
              fallback_rates=("2", "6"), is_new=True, vision=True, reasoning="toggleable", web_only=True),
    # Added 2026-12-18: live OpenRouter list has openai/gpt-5.3-codex at $1.75 / $14 per 1M tokens (cache read $0.175).
    ModelSpec("codex", "text", "openai/gpt-5.3-codex", "GPT-5.3 Codex", "flagship_text",
              "GPT-5.3 Codex — OpenAI для программирования: код, отладка и рефакторинг", "GPT", brand="openai", hint="программирование",
              fallback_rates=("1.75", "14"), is_new=True, reasoning="toggleable", web_only=True),
    # Reasoning modes were checked against the live OpenRouter list on 2026-12-15 (supported_parameters has `reasoning` / `include_reasoning`
    # for every model marked toggleable; deepseek-chat, gpt-4o, qwen-max and Perplexity Sonar do not list it). DeepSeek R1 always thinks.
    # Added 2026-12-15 from the live OpenRouter list (USD per 1M tokens; web_search $0.005 per request on the list, the conservative
    # high-context Perplexity tier is added to every request: $12 / $14 per 1000). The live price always wins at sale time.
    ModelSpec("sonar_web", "text", "perplexity/sonar", "Perplexity Sonar", "mass_text",
              "Perplexity Sonar — Поиск в интернете: свежие факты и новости со ссылками на источники", "P", brand="perplexity",
              hint="поиск в интернете", bonus_ok=True, fallback_rates=("1", "1"), request_usd=Decimal("0.012"), is_new=True, web_search=True, web_only=True),
    ModelSpec("sonar_pro_web", "text", "perplexity/sonar-pro", "Perplexity Sonar Pro", "flagship_text",
              "Perplexity Sonar Pro — Поиск в интернете: глубокие ответы с источниками, контекст 200K", "P", brand="perplexity",
              hint="поиск в интернете, глубже", fallback_rates=("3", "15"), request_usd=Decimal("0.014"), is_new=True, web_search=True, web_only=True),
)

# Photo/video: the specialised media APIs are not listed in the text catalog, so a missing slug never blocks
# a sale. The price is max(live API price, the fallback below): estimates that must be re-checked against real
# provider invoices before launch.
IMAGE = (
    ModelSpec("flux", "image", "google/gemini-3.1-flash-lite-image", "Nano Banana Lite", "image",
              "Nano Banana Lite — Быстрый арт", "G", brand="google", hint="быстрый арт", fallback_usd=Decimal("0.0336"), legacy_media=True),   # 1,120 output tokens x $30/M (OpenRouter /images/models/<id>/endpoints; activity 2026-12-30: $0.0336)
    ModelSpec("seedream", "image", "bytedance-seed/seedream-5-0-flash", "Seedream 5.0", "image",
              "Seedream 5.0 — Аниме и стилизация", "S", brand="bytedance", hint="аниме и стилизация", fallback_usd=Decimal("0.026"), recommended=True,
              ref_image=True, max_refs=4),
    ModelSpec("gemini_image", "image", "google/gemini-2.5-flash-image", "Nano Banana 2", "image",
              "Nano Banana 2 — Фотореализм и текст", "G", brand="google", hint="фотореализм и текст", fallback_usd=Decimal("0.035"), legacy_media=True,
              # kie.ai Nano Banana 2 tier tariff: 1K $0.04 · 2K $0.06 · 4K $0.09; a chosen tier is served by the Kie twin only, no tier keeps the OpenRouter flat price
              res_usd=tiers(**{"1K": "0.04", "2K": "0.06", "4K": "0.09"}), res_route="kie"),
    ModelSpec("gpt_image", "image", "openai/gpt-image-2", "GPT Image 2", "image_pro",
              "GPT Image 2 — Премиум-дизайн и точный текст", "P", brand="openai", hint="премиум-дизайн", fallback_usd=Decimal("0.058"),
              legacy_media=True, ref_image=True, max_refs=4,  # OpenRouter 2026-12-14: tokens $30/M output image (~$0.03-0.12 per 1024px image by quality)
              # kie.ai/gpt-image-2 tier tariff: 1K $0.03 · 2K $0.05 · 4K $0.08 (kie_client.KNOWN_KIE_COSTS); a chosen tier is served by the Kie twin only, no tier keeps the OpenRouter flat price
              res_usd=tiers(**{"1K": "0.03", "2K": "0.05", "4K": "0.08"}), res_route="kie"),
    ModelSpec("banana3", "image", "google/gemini-nano-banana-3", "Nano Banana 3", "image_pro",
              "Nano Banana 3 — Новое поколение фотореализма", "G", brand="google", hint="новое поколение", fallback_usd=Decimal("0.045"),
              recommended=True, is_new=True, ref_image=True, max_refs=4,
              # Kie.ai nano-banana-3 tier tariff (provided by the owner): a chosen tier is served by the Kie twin only, never by OpenRouter (token-priced, unverified per tier)
              res_usd=tiers(**{"1K": "0.020", "2K": "0.030", "4K": "0.045"}), res_route="kie"),
    ModelSpec("banana_pro", "image", "google/gemini-3-pro-image-preview", "Nano Banana Pro", "image_value",
              "Nano Banana Pro — Премиум-генерация и редактура с высокой детализацией", "G", brand="google",
              hint="премиум-детализация",
              fallback_usd=Decimal("0.134"), is_new=True, ref_image=True, max_refs=4,
              # kie.ai/nano-banana-pro (2026-12-19): 18 credits (~$0.09) for 1K and 2K, 24 credits (~$0.12) for 4K, API id nano-banana-pro. A chosen tier is served by the
              # Kie twin only (as Nano Banana 3); photos / no Kie route keep the OpenRouter flat price. Category image_value = margin 0.38 (~155 coins at 1K).
              res_usd=tiers(**{"1K": "0.09", "2K": "0.09", "4K": "0.12"}), res_route="kie"),
)

# fal.ai image models (FAL_KEY): browser studio only. FLUX.1 [dev]: fal-ai/flux/dev (text-to-image) and
# fal-ai/flux/dev/image-to-image when a photo reference is attached. fal list price ~$0.025 per megapixel (a 1024x1024 image),
# image-to-image about the same: an estimate that must be re-checked against real invoices; the credit price includes the image margin.
FLUX_DEV_MODEL = "fal-ai/flux/dev"
IMAGE_WEB = (
    # Added 2026-12-15: OpenRouter /api/v1/images/models lists openai/gpt-image-2.6-flare (the newest, fast GPT Image; 16 references,
    # tokens $30 per 1M output image tokens like GPT Image 2: ~$0.04 for a medium and ~$0.12 for a high-quality 1024px image).
    ModelSpec("gpt_image26", "image", "openai/gpt-image-2.6-flare", "GPT Image 2.6 Flash", "image",
              "GPT Image 2.6 — Новейший GPT Image: быстрые кадры, точный текст и правка по фото", "P", brand="openai",
              hint="новейший GPT Image", fallback_usd=Decimal("0.034"), ref_image=True, max_refs=4, web_only=True, is_new=True,
              hidden=True),   # hidden 2026-12-25: OpenRouter-only (no same-model Kie route), the upstream call hung ~90 s; never replaced by another model
    ModelSpec("flux_dev", "image", FLUX_DEV_MODEL, "FLUX.1 Dev", "image",
              "FLUX.1 Dev — Открытая модель Black Forest Labs: детальные кадры, стили и img2img по референсу", "F", brand="flux",
              hint="детальные кадры и референс", fallback_usd=Decimal("0.030"), provider="fal", web_only=True, is_new=True,
              ref_image=True, max_refs=1),  # fal-ai/flux/dev/image-to-image takes ONE source image (flux_request sends refs[0])
    # Added 2026-12-15. fal.ai list prices checked on the model pages / catalog (USD per output image, resolution 1K):
    # FLUX 3.1 $0.03 (fast $0.015; the price does not depend on the aspect ratio or the number of references),
    # Seedream 5.5 $0.03 for outputs up to 2 601 123 px (we always request ~1.5 MP), Kling Image O3 $0.028 at 1K/2K.
    ModelSpec("flux31", "image", "blackforestlabs/flux-3.1/text-to-image", "FLUX 3.1", "image",
              "FLUX 3.1 — Флагман Black Forest Labs: точные детали, свет и референсы", "F", brand="flux", hint="флагман FLUX",
              fallback_usd=Decimal("0.030"), provider="fal", web_only=True, is_new=True, recommended=True, ref_image=True, max_refs=4,
              res_usd=tiers(**{"1K": "0.03", "2K": "0.06", "4K": "0.28"})),   # fal.ai flux-3.1 page 2026-12: price depends only on the tier
    ModelSpec("flux31_fast", "image", "blackforestlabs/flux-3.1/fast/text-to-image", "FLUX 3.1 Fast", "image",
              "FLUX 3.1 Fast — Лёгкая быстрая версия FLUX 3.1 для черновиков и серий", "F", brand="flux", hint="быстрый FLUX",
              fallback_usd=Decimal("0.015"), provider="fal", web_only=True, is_new=True, ref_image=True, max_refs=4),
    ModelSpec("seedream55", "image", "bytedance/seedream/v5.5/text-to-image", "Seedream 5.5", "image_pro",
              "Seedream 5.5 — ByteDance: яркие иллюстрации, стили и тексты на картинке", "S", brand="bytedance", hint="иллюстрации и стили",
              fallback_usd=Decimal("0.030"), provider="fal", web_only=True, is_new=True,
              # fal.ai docs (bytedance/seedream/v5.5/edit, 2026-12): up to 10 input images (the product sends at most 4); $0.03 per output at 1K/1.5K
              # plus $0.012 per input image for every output: the surcharge is priced transparently through the image margin formula
              ref_image=True, max_refs=4, ref_input_usd=Decimal("0.012"),
              res_usd=tiers(**{"1K": "0.03", "2K": "0.0525", "4K": "0.1185"})),   # fal.ai seedream v5.5: 1K ~1.5 MP $0.03, <=4.62 MP $0.0525, <=8.29 MP $0.1185
    ModelSpec("kling_image", "image", "fal-ai/kling-image/o3/text-to-image", "Kling Image O3", "image",
              "Kling Image O3 — Карточки товаров и рекламные кадры, редактирование по фото", "K", brand="kling", hint="карточки товаров",
              fallback_usd=Decimal("0.028"), provider="fal", web_only=True, is_new=True, ref_image=True, max_refs=4, max_prompt=2500,
              res_usd=tiers(**{"1K": "0.028", "2K": "0.028"})),   # fal.ai: $0.028 at 1K and 2K (4K is not sold: its tariff is not confirmed)
    # Added 2026-12-15. OpenRouter /api/v1/images/models/x-ai/grok-imagine-image-2.0/endpoints (USD): output 1K low $0.04, medium $0.06,
    # 2K medium $0.08, every input (reference) image $0.01. The request pins quality=medium + resolution=1K ($0.06); the listing's
    # "image: 0.01" is the INPUT image price, so it is NOT used as the generation price. API takes 5 references, the product sends <= 4.
    ModelSpec("grok_image", "image", "x-ai/grok-imagine-image-2.0", "Grok Imagine Image 2.0", "image",
              "Grok Imagine 2.0 — xAI: быстрые яркие кадры и правка по фото-референсам", "G", brand="grok", hint="яркие кадры и правка по фото",
              fallback_usd=Decimal("0.060"), ref_input_usd=Decimal("0.01"), ref_image=True, max_refs=4, web_only=True, is_new=True,
              res_usd=tiers(**{"1K": "0.06", "2K": "0.08"})),   # OpenRouter endpoints: medium quality 1K $0.06, 2K $0.08; the request sends the same tier
)

VIDEO = (
    ModelSpec("wan", "video", "alibaba/happywan", "HappyWan 4.0", "video",
              "HappyWan 4.0 — Быстрое видео", "W", brand="qwen", hint="быстрое видео 5 сек",
              fallback_usd=Decimal("0.25"), legacy_media=True, resolution="480p", group="wan", audio=True, audio_toggle=True),
    ModelSpec("seedance", "video", "bytedance/seedance-2.5", "Seedance 2.5", "video",
              "Seedance 2.5 — Тренды и люди", "Sd", brand="bytedance", hint="тренды и люди 5 сек",
              fallback_usd=Decimal("0.52"), resolution="480p", is_new=True, group="seedance", audio=True, audio_toggle=True),
    ModelSpec("hailuo", "video", "minimax/hailuo-3-max", "Hailuo", "video",
              "Hailuo — Кино и физика", "H", brand="camera", hint="кино и физика 5 сек",
              fallback_usd=Decimal("0.25"), legacy_media=True, resolution="480p", group="hailuo"),
    ModelSpec("veo", "video", "google/veo-3.1-lite", "Veo 3.1 Lite", "video",
              "Veo 3.1 Lite — Кинокачество", "V", brand="google", hint="кинокачество 4 сек",
              fallback_usd=Decimal("0.12"), legacy_media=True, duration=4, resolution="720p", recommended=True, audio_pair=True, group="veolite",
              supports_portrait_refs=False),  # Google Veo blocks / refuses start frames with realistic people (personGeneration policy)
)

MINIMAX_MODEL = "fal-ai/minimax-music/v1.5"   # v1 (no suffix) demands reference_audio_url; v1.5 takes prompt (lyrics) + lyrics_prompt (style)
ACE_MODEL = "fal-ai/ace-step"   # fast and cheap; ~$0.0002 per audio second (60 s slot ~ $0.012), estimate to re-check against invoices
SUNO_MODEL = "suno/api"   # not a fal.ai endpoint: served by Kie.ai (KIE_API_KEY, legacy SUNO_API_KEY; base https://api.kie.ai)
# Telegram-bot music slots (the browser studio has the unified suno / minimax_music models below).
MUSIC = (
    ModelSpec("song", "music", SUNO_MODEL, "Песня со словами", "music", "Suno • Готовый трек с вокалом по стихам или теме", "♪", brand="music", hint="трек с вокалом", fallback_usd=Decimal("0.06"), provider="suno", bot_only=True),
    ModelSpec("beat", "music", MINIMAX_MODEL, "Минус / Бит", "music", "MiniMax Music • Фоновая музыка и биты для Reels и видео", "♪", brand="music", hint="минус и биты", fallback_usd=Decimal("0.03"), provider="fal", bot_only=True),
)

# fal.ai models (FAL_KEY): browser studio only. One slot per duration; a duration pill switches between slots of a group.
# USD figures are fal.ai list prices (Kling 2.1 Standard $0.25 per 5 s + $0.05 per extra
# second): estimates that must be re-checked against real invoices; the credit price always includes the music/video margin.
KLING_MODEL = "fal-ai/kling-video/v2.1/standard"
VIDEO_WEB = (
    ModelSpec("kling_5", "video", KLING_MODEL, "Kling 2.1", "video", "Kling 2.1 — Кинематографичное видео по тексту или кадру", "K",
              brand="kling", hint="кино и стартовый кадр", fallback_usd=Decimal("0.25"), duration=5, provider="fal", group="kling",
              web_only=True, hidden=True, max_prompt=2500),
    ModelSpec("kling_10", "video", KLING_MODEL, "Kling 2.1", "video", "Kling 2.1 — Кинематографичное видео по тексту или кадру", "K",
              brand="kling", hint="кино и стартовый кадр", fallback_usd=Decimal("0.50"), duration=10, provider="fal", group="kling",
              web_only=True, hidden=True, max_prompt=2500),
)
# 10-second segments: the unit of the 20/30/60 s long video (see LONG_VIDEO_GROUPS). They are NOT legacy_media: such a slot is
# sellable only while the live provider catalog confirms that 10 s is supported. fallback_usd = the live OpenRouter per-second SKU x 10 s (checked
# against /api/v1/videos/models on 2026-12-14: happywan 480p $0.05/s, seedance-2.5 token formula ~$0.103/s); invoices still decide.
VIDEO_LONG = (
    ModelSpec("wan_10", "video", "alibaba/happywan", "HappyWan 4.0", "video", "HappyWan 4.0 — Быстрое видео", "W", brand="qwen",
              hint="быстрое видео", fallback_usd=Decimal("0.50"), duration=10, resolution="480p",
              group="wan", web_only=True, audio=True, audio_toggle=True),
    ModelSpec("seedance_10", "video", "bytedance/seedance-2.5", "Seedance 2.5", "video", "Seedance 2.5 — Тренды и люди", "Sd",
              brand="bytedance", hint="тренды и люди", fallback_usd=Decimal("1.04"), duration=10, resolution="480p", group="seedance",
              web_only=True, is_new=True, audio=True, audio_toggle=True),
)
# Added 2026-12-15, OpenRouter /api/v1/videos/models: seedance-2.5-flash $0.000007 per video token (480p 5 s ~ $0.34),
# alibaba/wan-3.0 $0.05 per second at 480p. Browser studio only; the live per-second / per-token SKU always wins over the fallback.
VIDEO_WEB = (*VIDEO_WEB,
    ModelSpec("seedance_flash", "video", "bytedance/seedance-2.5-flash", "Seedance 2.5 Flash", "video",
              "Seedance 2.5 Flash — Базовый Seedance: быстрые ролики по тексту или кадру", "Sd", brand="bytedance", hint="быстрый Seedance 5 сек",
              fallback_usd=Decimal("0.34"), resolution="480p", group="seedanceflash", web_only=True, is_new=True, audio=True, audio_toggle=True),   # OpenRouter video_tokens == video_tokens_without_audio (verified 2026-12-19): same price
    ModelSpec("wan3", "video", "wan/3-0-video", "Wan 3.0", "video",
              "Wan 3.0 — Alibaba: динамичное видео по тексту или кадру", "W", brand="qwen", hint="динамика и камера 5 сек",
              fallback_usd=Decimal("0.20"), resolution="480p", provider="kie", audio=True, audio_toggle=True, group="wan3", web_only=True, is_new=True),
)
# Added 2026-12-15, OpenRouter /api/v1/videos/models (USD per second): google/veo-3.1-fast with audio 720p $0.10, google/veo-3.1 with
# audio $0.40 (4 s clips), runway/gen-4.5 720p $0.12 (5 s). Priced from the live SKU (audio included for Veo); the fallback is the same figure.
# Sora 2 / Luma Ray are NOT sold: Sora 2 is deprecated on fal.ai and absent from OpenRouter, fal.ai prices need a FAL_KEY to verify.
VIDEO_WEB = (*VIDEO_WEB,
    ModelSpec("veo31_fast", "video", "google/veo-3.1-fast", "Veo 3.1 Fast", "video",
              "Veo 3.1 Fast — Google: кинокачество и звук (речь, шумы, музыка) в одном ролике", "V", brand="google", hint="видео со звуком 4 сек",
              fallback_usd=Decimal("0.40"), duration=4, resolution="720p", audio=True, audio_pair=True, group="veo31fast", web_only=True, is_new=True,
              supports_portrait_refs=False),
    ModelSpec("veo31", "video", "google/veo-3.1", "Veo 3.1", "video",
              "Veo 3.1 — Флагман Google: максимальное качество картинки и звук", "V", brand="google", hint="флагман со звуком 4 сек",
              fallback_usd=Decimal("1.60"), duration=4, resolution="1080p", audio=True, audio_pair=True, group="veo31", web_only=True, is_new=True,
              supports_portrait_refs=False),
    ModelSpec("runway45", "video", "runway/gen-4.5", "Runway Gen-4.5", "video",
              "Runway Gen-4.5 — Реалистичное движение и управляемая камера по тексту или кадру", "R", brand="runway", hint="движение и камера 5 сек",
              fallback_usd=Decimal("0.60"), duration=5, resolution="720p", web_only=True, is_new=True),
)
# Added 2026-12-15. Kling 4.0 on fal.ai (kling/v4/text-to-video, kling/v4/image-to-video; schema: duration 3-30 s, resolution 720p/1080p/4k,
# no audio, i2v takes start_image_url): $0.157 per output second at 720p (1080p $0.235, 4k $0.549) -> 5 s $0.785, 10 s $1.57.
# OpenRouter /api/v1/videos/models (cents per output second): x-ai/grok-imagine-video-1.5 720p 14 (480p 8, 1080p 25) -> 5 s $0.70;
# x-ai/grok-imagine-video-1.5-lite 720p 3 (480p 2, 1080p 14) -> 5 s $0.15; first frame only, native audio is part of the same per-second SKU.
VIDEO_WEB = (*VIDEO_WEB,
    ModelSpec("kling4_5", "video", "kling/v4/text-to-video", "Kling 4.0", "video", "Kling 4.0 — Новое поколение Kling: кинокартинка 720p по тексту или кадру", "K",
              brand="kling", hint="кино 720p, новое поколение", fallback_usd=Decimal("0.785"), duration=5, resolution="720p", provider="fal",
              group="kling4", web_only=True, is_new=True, max_prompt=2500),
    ModelSpec("kling4_10", "video", "kling/v4/text-to-video", "Kling 4.0", "video", "Kling 4.0 — Новое поколение Kling: кинокартинка 720p по тексту или кадру", "K",
              brand="kling", hint="кино 720p, новое поколение", fallback_usd=Decimal("1.57"), duration=10, resolution="720p", provider="fal",
              group="kling4", web_only=True, is_new=True, max_prompt=2500),
    ModelSpec("grok_video15", "video", "x-ai/grok-imagine-video-1.5", "Grok Imagine Video 1.5", "video",
              "Grok Imagine Video 1.5 — xAI: динамичное видео со звуком по тексту или кадру", "G", brand="grok", hint="динамика и звук 5 сек",
              fallback_usd=Decimal("0.70"), duration=5, resolution="720p", audio=True, group="grok15", web_only=True, is_new=True),
    ModelSpec("grok_video_lite", "video", "x-ai/grok-imagine-video-1.5-lite", "Grok Imagine Video Lite", "video",
              "Grok Imagine Video 1.5 Lite — xAI: быстрое и доступное видео со звуком", "G", brand="grok", hint="быстрое видео со звуком 5 сек",
              fallback_usd=Decimal("0.15"), duration=5, resolution="720p", audio=True, group="groklite", web_only=True, is_new=True),
)
# Added 2026-12-18, served ONLY by Kie.ai (provider="kie"; the id is the default Kie route and can be replaced in Admin -> Prices without a deploy).
# Verified on kie.ai/kling-4-5 and kie.ai/pixverse-v7: Kling 4.5 Preview (kling-4.5-preview/text-to-video) 480p $0.044/s, 1080p $0.177/s, audio always on
# (promotional rates); PixVerse V7 (pixverse-v7/text-to-video) 480p $0.036/s, 720p $0.071/s, 1080p $0.142/s, 2K $0.267/s, audio is free.
# The start frame needs a public URL, so these slots are text-to-video only (ref_limit 0). Actual Kie credits of a finished task replace the price.
VIDEO_WEB = (*VIDEO_WEB,
    ModelSpec("kling45p_480", "video", "kling-4.5-preview/text-to-video", "Kling 4.5 Preview", "video",
              "Kling 4.5 Preview — Kling нового поколения со звуком: быстрое и недорогое видео 480p", "K", brand="kling", hint="со звуком, 480p 5 сек",
              fallback_usd=Decimal("0.22"), duration=5, resolution="480p", provider="kie", audio=True, group="kling45p", web_only=True, is_new=True),
    ModelSpec("kling45p_5", "video", "kling-4.5-preview/text-to-video", "Kling 4.5 Preview", "video",
              "Kling 4.5 Preview — Kling нового поколения: кинокартинка 1080p и звук по тексту", "K", brand="kling", hint="кино 1080p со звуком",
              fallback_usd=Decimal("0.885"), duration=5, resolution="1080p", provider="kie", audio=True, group="kling45p", web_only=True, is_new=True),
    ModelSpec("kling45p_10", "video", "kling-4.5-preview/text-to-video", "Kling 4.5 Preview", "video",
              "Kling 4.5 Preview — Kling нового поколения: кинокартинка 1080p и звук по тексту", "K", brand="kling", hint="кино 1080p со звуком",
              fallback_usd=Decimal("1.77"), duration=10, resolution="1080p", provider="kie", audio=True, group="kling45p", web_only=True, is_new=True),
    ModelSpec("pixverse7_5", "video", "pixverse-v7/text-to-video", "PixVerse V7", "video",
              "PixVerse V7 — Динамичное видео 720p со звуком по тексту", "P", brand="pixverse", hint="динамика 720p со звуком",
              fallback_usd=Decimal("0.355"), duration=5, resolution="720p", provider="kie", audio=True, audio_toggle=True, group="pixverse7", web_only=True, is_new=True),
    ModelSpec("pixverse7_10", "video", "pixverse-v7/text-to-video", "PixVerse V7", "video",
              "PixVerse V7 — Динамичное видео 720p со звуком по тексту", "P", brand="pixverse", hint="динамика 720p со звуком",
              fallback_usd=Decimal("0.71"), duration=10, resolution="720p", provider="kie", audio=True, audio_toggle=True, group="pixverse7", web_only=True, is_new=True),
)
# Added 2026-12-19: the other verified resolution tiers of the multi-resolution video models (USD per output second x duration; the rates are the ones quoted above:
# Kling 4.0 on fal.ai 1080p $0.235 / 4k $0.549; Grok Imagine 1.5 480p 8c / 1080p 25c and Lite 480p 2c / 1080p 14c on OpenRouter; Kling 4.5 Preview 480p $0.044
# on Kie; PixVerse V7 480p $0.036 / 1080p $0.142 / 2K $0.267 on Kie). One slot per tier: the composer's quality pill switches between slots of a group, so the
# quote, the reserve and the provider call always use the tier that was shown. Audio and prices of every slot are unchanged by the aspect ratio.
_K4 = dict(kind="video", brand="kling", provider="fal", group="kling4", web_only=True, is_new=True, max_prompt=2500)
VIDEO_WEB = (*VIDEO_WEB,
    *(ModelSpec(key, "video", "kling/v4/text-to-video", "Kling 4.0", "video", "Kling 4.0 — Новое поколение Kling: кинокартинка по тексту или кадру", "K",
                hint=f"кино {res.upper()}", fallback_usd=Decimal(usd), duration=sec, resolution=res, **{k: v for k, v in _K4.items() if k != "kind"})
      for key, res, sec, usd in (("kling4_5_1080", "1080p", 5, "1.175"), ("kling4_10_1080", "1080p", 10, "2.35"),
                                 ("kling4_5_4k", "4k", 5, "2.745"), ("kling4_10_4k", "4k", 10, "5.49"))),
    ModelSpec("grok_video15_480", "video", "x-ai/grok-imagine-video-1.5", "Grok Imagine Video 1.5", "video",
              "Grok Imagine Video 1.5 — xAI: динамичное видео со звуком по тексту или кадру", "G", brand="grok", hint="динамика и звук 480p",
              fallback_usd=Decimal("0.40"), duration=5, resolution="480p", audio=True, group="grok15", web_only=True, is_new=True),
    ModelSpec("grok_video15_1080", "video", "x-ai/grok-imagine-video-1.5", "Grok Imagine Video 1.5", "video",
              "Grok Imagine Video 1.5 — xAI: динамичное видео со звуком по тексту или кадру", "G", brand="grok", hint="динамика и звук 1080p",
              fallback_usd=Decimal("1.25"), duration=5, resolution="1080p", audio=True, group="grok15", web_only=True, is_new=True),
    ModelSpec("grok_video_lite_480", "video", "x-ai/grok-imagine-video-1.5-lite", "Grok Imagine Video Lite", "video",
              "Grok Imagine Video 1.5 Lite — xAI: быстрое и доступное видео со звуком", "G", brand="grok", hint="быстрое видео со звуком 480p",
              fallback_usd=Decimal("0.10"), duration=5, resolution="480p", audio=True, group="groklite", web_only=True, is_new=True),
    ModelSpec("grok_video_lite_1080", "video", "x-ai/grok-imagine-video-1.5-lite", "Grok Imagine Video Lite", "video",
              "Grok Imagine Video 1.5 Lite — xAI: быстрое и доступное видео со звуком", "G", brand="grok", hint="быстрое видео со звуком 1080p",
              fallback_usd=Decimal("0.70"), duration=5, resolution="1080p", audio=True, group="groklite", web_only=True, is_new=True),
    ModelSpec("kling45p_480_10", "video", "kling-4.5-preview/text-to-video", "Kling 4.5 Preview", "video",
              "Kling 4.5 Preview — Kling нового поколения со звуком: быстрое и недорогое видео 480p", "K", brand="kling", hint="со звуком, 480p 10 сек",
              fallback_usd=Decimal("0.44"), duration=10, resolution="480p", provider="kie", audio=True, group="kling45p", web_only=True, is_new=True),
    *(ModelSpec(key, "video", "pixverse-v7/text-to-video", "PixVerse V7", "video",
                "PixVerse V7 — Динамичное видео со звуком по тексту", "P", brand="pixverse", hint=f"динамика {res} со звуком",
                fallback_usd=Decimal(usd), duration=sec, resolution=res, provider="kie", audio=True, audio_toggle=True, group="pixverse7", web_only=True, is_new=True)
      for key, res, sec, usd in (("pixverse7_5_480", "480p", 5, "0.18"), ("pixverse7_10_480", "480p", 10, "0.36"),
                                 ("pixverse7_5_1080", "1080p", 5, "0.71"), ("pixverse7_10_1080", "1080p", 10, "1.42"),
                                 ("pixverse7_5_2k", "2K", 5, "1.335"), ("pixverse7_10_2k", "2K", 10, "2.67"))),
)
# Added 2026-12-21: Kling 4.0 Flash video-to-video (fal.ai `kling/v4/flash/video-to-video`, operator-verified): `prompt` + `video_url` (source MP4, 3-20 s) +
# optional `image_urls`; $0.063 per billable source second at 720p. The slot price is that of its nominal 5 s, so the per-second rate is fallback_usd / duration.
V2V_MODEL = "kling/v4/flash/video-to-video"
V2V_INPUTS = ("ref_video", "ref_image")
V2V_SECONDS = (3, 20)
VIDEO_WEB = (*VIDEO_WEB,
    ModelSpec("kling4_v2v", "video", V2V_MODEL, "Kling 4.0 Flash (видео в видео)", "video",
              "Kling 4.0 Flash — измените своё видео по описанию, с референс-картинкой или без", "K", brand="kling", hint="правка видео 3–20 с, 720p",
              fallback_usd=Decimal("0.315"), duration=5, resolution="720p", provider="fal", group="kling4v2v", web_only=True, is_new=True, max_prompt=2500))
# Kling 2.6 Motion Control (Kie `kling-2.6/motion-control`, kie.ai/kling-2-6, checked 2026-12-21): `input_urls` = [one character photo], `video_urls` = [one
# driving clip, MP4, 3-30 s], optional `prompt`, `character_orientation` video|image, `mode` 720p|1080p. Billed ONLY by the driving clip's seconds:
# Production 2026-12-25 (a 17-30 s run cost $1.0143, not $0.5): real rate ~$0.06/s 720p (12 Kie credits), $0.09/s 1080p. The slot's `fallback_usd` is the price of its nominal `duration` (5 s), so the per-second rate is fallback_usd / duration.
MOTION_MODEL = "kling-2.6/motion-control"
MOTION_INPUTS = ("ref_image", "ref_video")
MOTION_SECONDS = (3, 30)
# Added 2026-12-21: Kling 2.6 Motion Control (Kie only, no fallback to the text-to-video slots). One slot per mode; the price is the driving clip's seconds x rate.
VIDEO_WEB = (*VIDEO_WEB,
    *(ModelSpec(key, "video", MOTION_MODEL, "Kling 2.6 Motion Control", "video",
                "Kling 2.6 Motion Control — перенесите движение из видео на своего персонажа по фото", "K", brand="kling", hint=f"движение с видео на фото, {res}",
                fallback_usd=Decimal(rate) * 5, duration=5, resolution=res, provider="kie", group="kling26mc", web_only=True, is_new=True)
      for key, res, rate in (("kling26mc_720", "720p", "0.06"), ("kling26mc_1080", "1080p", "0.09"))))

# Kling 4.0 Omni Reference (Kie `kling-4.0/reference-to-video`, docs.kie.ai + kie.ai/kling-4-0, checked 2026-12-22; OpenRouter lists no Kling, fal
# `kling/v4/reference-to-video` is dearer: $0.157 / $0.094). USD per second: (no input video, with input video). With a reference clip the input is billed
# too: rate x (input + output) seconds, never less than 2 x output. Native audio is always on; a clip keeps its original sound.
OMNI_MODEL = "kling-4.0/reference-to-video"
OMNI_INPUTS = ("ref_image", "ref_video")
OMNI_RATES = {"720p": (Decimal("0.1425"), Decimal("0.085")), "1080p": (Decimal("0.2125"), Decimal("0.1275"))}
VIDEO_WEB = (*VIDEO_WEB,
    *(ModelSpec(key, "video", OMNI_MODEL, "Kling 4.0 Omni Reference", "video",
                "Kling 4.0 Omni Reference — видео по тексту с референс-фото и референс-видео, со звуком", "K", brand="kling",
                hint=f"фото и видео-референсы, {res} {sec} сек", fallback_usd=OMNI_RATES[res][0] * sec, duration=sec, resolution=res,
                provider="kie", audio=True, group="kling4omni", web_only=True, max_prompt=2500)
      for key, res, sec in (("kling4omni_5", "720p", 5), ("kling4omni_10", "720p", 10), ("kling4omni_1080_5", "1080p", 5), ("kling4omni_1080_10", "1080p", 10))))

# Added 2026-12-19: Veo sound CHANGES the price, so each (resolution, sound) tier is its own slot and the composer's sound pill switches between the twins (the quote,
# reserve and provider call always use the tier that was shown). OpenRouter USD per second (no audio / with audio), x 4 s:
# Veo 3.1 1080p 0.20 / 0.40 · 4K 0.40 / 0.60; Veo 3.1 Fast 720p 0.08 / 0.10 · 1080p 0.10 / 0.12 · 4K 0.25 / 0.30; Veo 3.1 Lite 720p 0.03 / 0.05 · 1080p 0.05 / 0.08.
# The live SKU of each tier still replaces these fallbacks (provider_prices); the existing veo / veo31_fast / veo31 keys stay the audio / no-audio base slots.
_VEO = {"veo31": ("google/veo-3.1", "Veo 3.1", "Veo 3.1 — Флагман Google: максимальное качество картинки", "флагман"),
        "veo31fast": ("google/veo-3.1-fast", "Veo 3.1 Fast", "Veo 3.1 Fast — Google: кинокачество в одном ролике", "видео"),
        "veolite": ("google/veo-3.1-lite", "Veo 3.1 Lite", "Veo 3.1 Lite — Кинокачество", "кинокачество")}
VIDEO_WEB = (*VIDEO_WEB,
    *(ModelSpec(key, "video", _VEO[grp][0], _VEO[grp][1], "video", _VEO[grp][2], "V", brand="google",
                hint=f"{_VEO[grp][3]} {res.upper()} {'со звуком' if snd else 'без звука'} 4 сек", fallback_usd=Decimal(rate) * 4, duration=4, resolution=res,
                audio=snd, audio_pair=True, group=grp, web_only=True, is_new=True, supports_portrait_refs=False)
      for key, grp, res, snd, rate in (
          ("veo31_1080_m", "veo31", "1080p", False, "0.20"), ("veo31_4k_a", "veo31", "4K", True, "0.60"), ("veo31_4k_m", "veo31", "4K", False, "0.40"),
          ("veo31_fast_720_m", "veo31fast", "720p", False, "0.08"), ("veo31_fast_1080_a", "veo31fast", "1080p", True, "0.12"), ("veo31_fast_1080_m", "veo31fast", "1080p", False, "0.10"),
          ("veo31_fast_4k_a", "veo31fast", "4K", True, "0.30"), ("veo31_fast_4k_m", "veo31fast", "4K", False, "0.25"),
          ("veo_720_a", "veolite", "720p", True, "0.05"), ("veo_1080_a", "veolite", "1080p", True, "0.08"), ("veo_1080_m", "veolite", "1080p", False, "0.05"))),
    ModelSpec("wan3_720", "video", "wan/3-0-video", "Wan 3.0", "video", "Wan 3.0 — Alibaba: динамичное видео по тексту или кадру", "W", brand="qwen", hint="динамика и камера 720p",
              fallback_usd=Decimal("0.40"), resolution="720p", provider="kie", audio=True, audio_toggle=True, group="wan3", web_only=True, is_new=True),
    ModelSpec("wan3_1080", "video", "wan/3-0-video", "Wan 3.0", "video", "Wan 3.0 — Alibaba: динамичное видео по тексту или кадру", "W", brand="qwen", hint="динамика и камера 1080p",
              fallback_usd=Decimal("0.80"), resolution="1080p", provider="kie", audio=True, audio_toggle=True, group="wan3", web_only=True, is_new=True),
)
# VModel.ai suite (vmodel_client.py, VMODEL_API_TOKEN): Face Swap Photo $0.004 flat, Face Swap Video $0.008 per second of the TARGET clip,
# Talking Photo $0.025 flat at 720p (provider tariffs as given by the operator; the coins come from pricing.py like every other slot, never hardcoded).
# Inputs are the existing reference roles plus `ref_target` (the photo that receives the face): donor face = ref_image everywhere.
FACESWAP_PHOTO_MODEL = "vmodel/photo-face-swap-pro"
FACESWAP_VIDEO_MODEL = "vmodel/video-face-swap-pro"
TALKING_MODEL = "vmodel/talking-photo"
BG_REMOVE_MODEL = "vmodel/image-background-remove"
UPSCALE_4K_MODEL = "vmodel/image-upscaler"
TRY_ON_MODEL = "vmodel/try-on"
CLOTHING_MODEL = "vmodel/ai-clothing-changer"
HAIRSTYLE_MODEL = "vmodel/hairstyle-changer"
WATERMARK_MODEL = "vmodel/image-watermark-remove"
VMODEL_INPUTS = {FACESWAP_PHOTO_MODEL: ("ref_image", "ref_target"), FACESWAP_VIDEO_MODEL: ("ref_image", "ref_video"), TALKING_MODEL: ("ref_image", "ref_audio"),
                 BG_REMOVE_MODEL: ("ref_image",), UPSCALE_4K_MODEL: ("ref_image",), TRY_ON_MODEL: ("ref_image", "ref_target"), CLOTHING_MODEL: ("ref_image",),
                 HAIRSTYLE_MODEL: ("ref_image",), WATERMARK_MODEL: ("ref_image",)}
VMODEL_PROMPT_REQUIRED = frozenset({"clothing_change"})   # the outfit description is the whole request; every other VModel prompt is optional
VMODEL_DEFAULT_PROMPT = {"try_on": "studio outfit", "hairstyle": "natural trendy hairstyle"}       # an empty optional prompt becomes this (else the model's title keeps the history readable)
FACESWAP_SECONDS = (2, 30)   # target clip length (the price is its whole seconds); the provider's own limit is unverified, so the product cap is conservative
TALKING_SECONDS = (2, 30)    # speech length of Talking Photo (the price is the audio's whole seconds)
FACESWAP_VIDEO_RATE = Decimal("0.008")
DRIVE_MODELS = (MOTION_MODEL, FACESWAP_VIDEO_MODEL)   # a Trend card of these models carries a preloaded clip («Видео движения») and asks the user for the photo only
# Veo natively renders 4 / 6 / 8 s clips (OpenRouter supported_durations, checked 2026-12-26) at a flat USD per second, so every Veo tier also gets 6 s and 8 s slots
# (same group / resolution / sound; priced from the same live per-second SKU x the slot's seconds). The 8 s slot is the unit of a chained long video (stitch_slot).
VEO_SECONDS = (6, 8)
VEO_STITCH = (16, 24, 32, 40)   # sellable chained lengths of Veo = 2 / 3 / 4 / 5 clips of 8 s: no overshoot, fewer seams than 4 s segments


def _veo_clone(spec, sec):
    return dc_replace(spec, key=f"{spec.key}_{sec}", duration=sec, fallback_usd=spec.fallback_usd * sec / spec.duration, hint=spec.hint.replace(f"{spec.duration} сек", f"{sec} сек"),
                      legacy_media=False, recommended=False, is_new=spec.is_new, web_only=True)


VIDEO_WEB = (*VIDEO_WEB, *(_veo_clone(s, sec) for s in (*VIDEO, *VIDEO_WEB) if s.model.startswith("google/veo") and s.duration == 4 for sec in VEO_SECONDS))
IMAGE_WEB = (*IMAGE_WEB,
    ModelSpec("faceswap_photo", "image", FACESWAP_PHOTO_MODEL, "Замена лица (Фото)", "vmodel_micro",
              "Замена лица (Фото) — перенесите лицо с одного фото на другое", "F", brand="face", hint="лицо с фото на фото",
              fallback_usd=Decimal("0.004"), provider="vmodel", bonus_ok=True, web_only=True, hidden=True, is_new=True),
)
IMAGE_WEB = (*IMAGE_WEB,
    ModelSpec("bg_remove", "image", BG_REMOVE_MODEL, "Удаление фона (PNG)", "vmodel_micro", "Удаление фона (PNG) — чистый вырез товара или человека на прозрачном фоне",
              "B", brand="face", hint="вырез на прозрачном фоне", fallback_usd=Decimal("0.002"), provider="vmodel", bonus_ok=True, web_only=True, hidden=True, is_new=True),
    ModelSpec("upscale_4k", "image", UPSCALE_4K_MODEL, "Улучшение качества 4K", "vmodel_micro", "Улучшение качества 4K — увеличение в 4 раза с восстановлением лиц",
              "U", brand="face", hint="x4 и чёткие лица", fallback_usd=Decimal("0.005"), provider="vmodel", bonus_ok=True, web_only=True, hidden=True, is_new=True),
    ModelSpec("try_on", "image", TRY_ON_MODEL, "Примерка товара (Try-On)", "vmodel_heavy", "Примерка товара — наденьте одежду с фото товара на фото модели",
              "T", brand="face", hint="одежда с товара на модель", fallback_usd=Decimal("0.025"), provider="vmodel", web_only=True, hidden=True, is_new=True),
    ModelSpec("clothing_change", "image", CLOTHING_MODEL, "Смена одежды (по промпту)", "vmodel_heavy", "Смена одежды — опишите наряд, и человек на фото переоденется",
              "C", brand="face", hint="новый наряд по описанию", fallback_usd=Decimal("0.020"), provider="vmodel", web_only=True, hidden=True, is_new=True),
    ModelSpec("hairstyle", "image", HAIRSTYLE_MODEL, "Примерка причёски", "vmodel_heavy", "Примерка причёски — новая причёска по описанию на вашем фото",
              "H", brand="face", hint="новая причёска по описанию", fallback_usd=Decimal("0.0150"), provider="vmodel", web_only=True, hidden=True, is_new=True),
    ModelSpec("watermark_remove", "image", WATERMARK_MODEL, "Удаление водяных знаков", "vmodel_micro", "Удаление водяных знаков — чистое фото без надписей и штампов",
              "W", brand="face", hint="без водяных знаков", fallback_usd=Decimal("0.0050"), provider="vmodel", bonus_ok=True, web_only=True, hidden=True, is_new=True),
)
VIDEO_WEB = (*VIDEO_WEB,
    ModelSpec("faceswap_video", "video", FACESWAP_VIDEO_MODEL, "Замена лица (Видео)", "vmodel_heavy",
              "Замена лица (Видео) — подставьте своё лицо в видео, звук сохраняется", "F", brand="face", hint="лицо в видео, звук сохраняется",
              fallback_usd=FACESWAP_VIDEO_RATE * 5, duration=5, provider="vmodel", group="faceswap", web_only=True, is_new=True),
    ModelSpec("talking_photo", "video", TALKING_MODEL, "Говорящее фото (Lip Sync)", "vmodel_heavy",
              "Говорящее фото — оживите портрет: персонаж говорит вашим голосом или речью", "T", brand="face", hint="фото говорит по аудио, 720p",
              fallback_usd=Decimal("0.025"), duration=5, resolution="720p", provider="vmodel", group="talking", web_only=True, is_new=True),
)
# Qwen Image 3 on Kie.ai (qwen3/text-to-image, kie.ai/qwen-image-3, 2026-12-18): ~$0.024 per output image at 1K and 2K (the $0.0025 on the price list is the
# fee of ONE INPUT image of image-to-image, not the generation price). Pro text-to-image has no published price and is not sold. Text-to-image only.
IMAGE_WEB = (*IMAGE_WEB,
    ModelSpec("qwen_image3", "image", "qwen3/text-to-image", "Qwen Image 3", "image",
              "Qwen Image 3 — Alibaba: быстрые недорогие картинки, хорошо понимает русский и английский текст запроса", "Q", brand="qwen",
              hint="быстро и недорого", fallback_usd=Decimal("0.024"), provider="kie", web_only=True, is_new=True),
)
# Added 2026-12-18 from the live Kie.ai catalog (GET /api/v1/models + schema): GPT Image 2.5 Sunburst (1K $0.03) and Ideogram V3 (BALANCED $0.035), text-to-image.
# Recraft V3 and Ideogram are NOT on OpenRouter; Kie sells only Recraft upscale / background removal, so no Recraft slot is added.
IMAGE_WEB = (*IMAGE_WEB,
    ModelSpec("gpt_image25", "image", "gpt-image-2-5-sunburst-text-to-image", "GPT Image 2.5 Sunburst", "image",
              "GPT Image 2.5 Sunburst — Новейший GPT Image: точный текст и чистые детали", "P", brand="openai",
              hint="новейший GPT Image", fallback_usd=Decimal("0.03"), provider="kie", web_only=True, is_new=True),
    ModelSpec("ideogram3", "image", "ideogram/v3-text-to-image", "Ideogram V3", "image",
              "Ideogram V3 — Лучшая работа с надписями: постеры, логотипы, типографика", "I", brand="ideogram",
              hint="надписи и постеры", fallback_usd=Decimal("0.035"), provider="kie", web_only=True, is_new=True),
)
# Groups whose 10 s slot can be chained into 20 / 30 / 60 s videos (Image-to-Video: the last frame starts the next segment).
# Higher quality tiers (verified 2026-12-19 against OpenRouter GET /api/v1/videos/models; the live SKU always wins over these fallbacks):
# HappyWan 480p/720p/1080p = $0.05/$0.10/$0.20 per second; Hailuo 3 Max 480p/768p = $0.05/$0.08 per second;
# Seedance 2.5 = $0.0000107 per video token (1080p $0.0000117), Flash = $0.000007; the sum is what openrouter_pricing.video_quote gives for 5 s.
# Kling 2.1 (fal) and Runway Gen-4.5 (OpenRouter lists 720p only) have no verified higher tier, so they stay single-quality.
SD26_SECONDS = (5, 10, 15, 20, 25, 30)
_SD_PIXELS = {"480p": 854 * 480, "720p": 1280 * 720, "1080p": 1920 * 1080, "4K": 3840 * 2160}
SD20_SECONDS = (5, 10, 15)   # Seedance 2.0 family: OpenRouter supported_durations 4-15 s (checked 2027-01-01)


def _sd_usd(rate, res, sec):
    return str((Decimal(rate) * _SD_PIXELS[res] * 24 * sec / 1024).quantize(Decimal("0.01"), rounding=ROUND_UP))


def _tier(key, model, name, label, letter, brand, hint, usd, sec, res, group, **kw):
    return ModelSpec(key, "video", model, name, "video", label, letter, brand=brand, hint=hint, fallback_usd=Decimal(usd), duration=sec,
                     resolution=res, group=group, web_only=True, is_new=True, **kw)


_WAN4 = ("alibaba/happywan", "HappyWan 4.0", "HappyWan 4.0 — Быстрое видео", "W", "qwen")
_SD25 = ("bytedance/seedance-2.5", "Seedance 2.5", "Seedance 2.5 — Тренды и люди", "Sd", "bytedance")
_SDFL = ("bytedance/seedance-2.5-flash", "Seedance 2.5 Flash", "Seedance 2.5 Flash — Базовый Seedance: быстрые ролики по тексту или кадру", "Sd", "bytedance")
VIDEO_WEB = (*VIDEO_WEB,
    *(_tier(k, *_WAN4, f"быстрое видео {r}", u, sec, r, "wan", audio=True, audio_toggle=True)
      for k, r, sec, u in (("wan_720", "720p", 5, "0.50"), ("wan_1080", "1080p", 5, "1.00"), ("wan_10_720", "720p", 10, "1.00"), ("wan_10_1080", "1080p", 10, "2.00"))),
    *(_tier(k, *_SD25, f"тренды и люди {r}", u, sec, r, "seedance", audio=True, audio_toggle=True)
      for k, r, sec, u in (("seedance_720", "720p", 5, "1.16"), ("seedance_1080", "1080p", 5, "2.8431"), ("seedance_10_720", "720p", 10, "2.32"), ("seedance_10_1080", "1080p", 10, "5.6862"),
                           # 15 s (OpenRouter supported_durations of seedance-2.5: 4-30, checked 2026-12-23) = 1.5 x the 10 s slot: a 11-15 s reference clip is not truncated
                           ("seedance_15", "480p", 15, "1.56"), ("seedance_15_720", "720p", 15, "3.48"), ("seedance_15_1080", "1080p", 15, "8.5293"))),
    _tier("seedance_flash_720", *_SDFL, "быстрый Seedance 720p", "0.76", 5, "720p", "seedanceflash", audio=True, audio_toggle=True),
    # Seedance 2.6 / 2.6 Flash (OpenRouter /api/v1/videos/models, checked 2026-12-23: 4-30 s single pass). USD per video token by resolution (generic / 1080p / 4K SKU);
    # price = token x width x height x 24 fps x seconds / 1024, rounded up to a cent - the same formula openrouter_pricing.video_quote uses (the live SKU still wins).
    *(_tier(f"{key}_{res.lower()}_{sec}", model, name, label, "Sd", "bytedance", f"{hint} {res}", _sd_usd(rate, res, sec), sec, res, group, audio=True, audio_toggle=True)
      for key, model, name, label, hint, group, rates in (
          ("seedance26", "bytedance/seedance-2.6", "Seedance 2.6", "Seedance 2.6 — Флагман Seedance: кино, люди и 4K", "флагман Seedance", "seedance26",
           {"720p": "0.0000117", "1080p": "0.0000128", "4K": "0.0000052"}),
          ("seedance26flash", "bytedance/seedance-2.6-flash", "Seedance 2.6 Flash", "Seedance 2.6 Flash — Выгодный Seedance: 1080p дешевле", "выгодный Seedance", "seedance26flash",
           {"720p": "0.0000047", "1080p": "0.0000042"}))
      for res, rate in rates.items() for sec in SD26_SECONDS),
    # Seedance 2.0 Mini / Fast (OpenRouter /api/v1/videos/models, 2027-01-01): one token rate for 480p and 720p (`video_tokens`; with video input 0.6 of it).
    *(_tier(f"{key}_{res.lower()}_{sec}", model, name, label, "Sd", "bytedance", f"{hint} {res}", _sd_usd(rate, res, sec), sec, res, group, audio=True, audio_toggle=True)
      for key, model, name, label, hint, group, rate in (
          ("seedance20mini", "bytedance/seedance-2.0-mini", "Seedance 2.0 Mini", "Seedance 2.0 Mini — Самый доступный Seedance для быстрых проб", "бюджетный Seedance", "seedance20mini", "0.0000035"),
          ("seedance20fast", "bytedance/seedance-2.0-fast", "Seedance 2.0 Fast", "Seedance 2.0 Fast — Быстрый Seedance по выгодной цене", "быстрый Seedance", "seedance20fast", "0.0000056"))
      for res in ("480p", "720p") for sec in SD20_SECONDS),
    # HappyHorse 1.1 (Alibaba): flat per-second rates, first frame only, 3-15 s (OpenRouter pricing_skus duration_seconds_720p 0.0988 / _1080p 0.1278, 2027-01-01).
    *(_tier(f"happyhorse_{res.lower()}_{sec}", "alibaba/happyhorse-1.1", "HappyHorse 1.1", "HappyHorse 1.1 — Сильная динамика и звук, 1080p дешевле", "HH", "qwen", f"динамика и звук {res}",
            str((Decimal(rate) * sec).quantize(Decimal("0.01"), rounding=ROUND_UP)), sec, res, "happyhorse", audio=True, audio_toggle=True)
      for res, rate in (("720p", "0.0988"), ("1080p", "0.1278")) for sec in (5, 10)),
    _tier("hailuo_768", "minimax/hailuo-3-max", "Hailuo", "Hailuo — Кино и физика", "H", "camera", "кино и физика 768p", "0.40", 5, "768p", "hailuo"),
)

LONG_VIDEO_GROUPS = ("kling", "wan", "seedance")
LONG_SEGMENT = 10
VIDEO_DURATIONS = (5, 10, 15, 16, 20, 24, 30, 32, 40, 60)
MAX_IMAGE_COUNT = 4


STITCH_DURATIONS = (10, 15, 20, 30, 40, 60)   # sellable lengths of a chained (stitched) video
MAX_STITCH_SEGMENTS = 15


def stitch_slot(spec):
    """The slot a long video of `spec`'s model / quality / sound is chained from: its longest native clip (<= 10 s); None for a model that cannot be chained
    (face swap, talking photo, video-to-video, Motion Control, Omni Reference, or a model with 20+ s single-pass slots such as Seedance 2.6)."""
    if getattr(spec, "kind", None) != "video" or spec.provider == "vmodel" or spec.model in (V2V_MODEL, MOTION_MODEL) or "omni" in spec.model or not spec.duration:
        return None
    sibs = [s for s in ALL.values() if s.kind == "video" and s.group == spec.group and s.model == spec.model and s.resolution == spec.resolution
            and bool(s.audio) == bool(spec.audio) and s.provider == spec.provider]
    if any(s.duration > 15 for s in sibs):
        return None
    short = [s for s in sibs if s.duration <= LONG_SEGMENT]
    return max(short, key=lambda s: s.duration) if short else None


def _stitch_base(spec) -> bool:
    return stitch_slot(spec) is spec or (stitch_slot(spec) is not None and stitch_slot(spec).key == spec.key)


def video_units(spec, duration):
    """Number of native clips to sell for `duration` seconds on `spec`; None if this combination is not offered.
    The slot's own duration (or none): 1 unit; 10/15/20/30/60 s above it: ceil(duration / native clip) chained segments of the slot's longest native clip
    (4 / 5 / 6 / 8 / 10 s alike) - the last frame of a segment starts the next one."""
    if duration is None or duration == spec.duration:
        return 1
    if spec.model.startswith("google/veo"):
        # new lengths are chained from the 8 s slot; the old 4 s-segment lengths stay valid only on the 4 s slot (drafts / jobs queued before the 6 and 8 s slots existed)
        allowed = VEO_STITCH if spec.duration == 8 else STITCH_DURATIONS if spec.duration == 4 else ()
        if duration in allowed and duration > spec.duration:
            units = -(-duration // spec.duration)
            return units if units <= MAX_STITCH_SEGMENTS else None
        return None
    if duration in STITCH_DURATIONS and duration > spec.duration and _stitch_base(spec):
        units = -(-duration // spec.duration)
        return units if units <= MAX_STITCH_SEGMENTS else None
    return None


def snap_slot(spec, ref_seconds):
    """The sibling slot (same model / resolution / sound, other duration) that fits a reference clip of `ref_seconds`: the smallest duration >= the clip,
    else the longest one. `spec` itself when there is no clip, no sibling, or the slot is priced by the clip (video-to-video / Motion Control)."""
    if not ref_seconds or ref_seconds <= 0 or getattr(spec, "kind", None) != "video" or "ref_video" not in spec.inputs or spec.model in (V2V_MODEL, MOTION_MODEL):
        return spec
    sibs = [s for s in ALL.values() if s.kind == "video" and s.group == spec.group and s.model == spec.model and s.resolution == spec.resolution
            and not s.hidden and bool(s.audio) == bool(spec.audio) and s.provider == spec.provider]
    if not sibs:
        return spec
    fit = [s for s in sibs if s.duration >= ref_seconds]
    return min(fit, key=lambda s: s.duration) if fit else max(sibs, key=lambda s: s.duration)


PRODUCT_PROMPT = 4000  # == anti_abuse.WEB_MEDIA_PROMPT: Nano Banana / Seedream / Veo / FLUX / GPT Image take the whole product limit; Kling stops at ~2500


def prompt_cap(spec) -> int:
    """Characters of a prompt this media model accepts (the browser counter and the server check use the same number)."""
    return min(spec.max_prompt or PRODUCT_PROMPT, PRODUCT_PROMPT)


# Video models whose provider schema takes a LAST frame (verified 2026-12-20): OpenRouter GET /api/v1/videos/models `supported_frame_images`
# contains `last_frame`; fal kling/v4/image-to-video has `end_image_url`. Runway, Grok Lite, Kling 2.1 (fal) and every Kie slot have none.
END_FRAME_MODELS = frozenset({
    "bytedance/seedance-2.5", "bytedance/seedance-2.5-flash", "bytedance/seedance-2.6", "bytedance/seedance-2.6-flash", "alibaba/happywan", "minimax/hailuo-3-max",
    "bytedance/seedance-2.0-mini", "bytedance/seedance-2.0-fast", "x-ai/grok-imagine-video-1.5", "google/veo-3.1", "google/veo-3.1-fast", "google/veo-3.1-lite", "kling/v4/text-to-video"})


# Video models whose OpenRouter endpoint takes `input_references` of ALL three kinds (image_url / video_url / audio_url): GET /api/v1/videos/models
# `input_modalities` lists image + video + audio for exactly these (verified 2026-12-20); the other catalog models list no video / audio input, so
# they get no such tiles. Value = the price of one INPUT-video second as a share of one output second: HappyWan bills `input_video_seconds_<res>`
# at the output rate (1); Seedance bills input tokens at 0.0000064 / 0.0000107 = 0.598 (flash 0.614) of the output rate - rounded UP to 0.62.
REF_MEDIA_SLOTS = ("ref_image", "ref_video", "ref_audio")
REF_MEDIA_RATES = {"alibaba/happywan": Decimal(1), "bytedance/seedance-2.5": Decimal("0.62"), "bytedance/seedance-2.5-flash": Decimal("0.62"),
                   "bytedance/seedance-2.6": Decimal("0.62"), "bytedance/seedance-2.6-flash": Decimal("0.62"),
                   "bytedance/seedance-2.0-mini": Decimal("0.62"), "bytedance/seedance-2.0-fast": Decimal("0.62")}   # 2.0 Mini / Fast: with-video-input / output token rate 0.600 / 0.589 (2027-01-01)   # 2.6: with-video-input / output token rate 0.595-0.615 at 720p / 1080p / 4K (2026-12-23)
REF_VIDEO_SECONDS = (2, 30)   # reference clip / recording limit (2-30 s)


def ref_video_usd(spec, usd, seconds) -> Decimal:
    """Extra provider cost of an INPUT reference video of `seconds` (rounded up): per-second cost of the slot x the verified input rate. An upper bound
    (Seedance may bill the whole request at the lower with-video-input rate, which is never above this), added to the price BEFORE the margin."""
    rate = REF_MEDIA_RATES.get(spec.model)
    seconds = max(0, math.ceil(seconds or 0))
    if not rate or not seconds or not usd:
        return Decimal(0)
    return Decimal(usd) / max(1, spec.duration) * rate * seconds


def v2v_usd(spec, usd, seconds) -> Decimal:
    """Provider cost of a video-to-video request: the per-second rate (slot price / nominal duration) x the source clip's whole seconds (rounded up, 3..20).
    Without a clip (catalog / «from» price) the minimum billable clip is priced."""
    seconds = max(V2V_SECONDS[0], min(V2V_SECONDS[1], math.ceil(seconds or 0)))
    return Decimal(usd) / max(1, spec.duration) * seconds


def omni_usd(spec, seconds) -> Decimal:
    """Provider cost of an Omni Reference request. `seconds` = length of the reference clip (0 = none, priced by the output alone)."""
    plain, with_video = OMNI_RATES[spec.resolution]
    seconds = max(0, math.ceil(seconds or 0))
    return with_video * max(2 * spec.duration, seconds + spec.duration) if seconds else plain * spec.duration


def motion_usd(spec, usd, seconds) -> Decimal:
    """Provider cost of a Motion Control request: the per-second rate (slot price / nominal duration) x the driving clip's whole seconds (rounded up).
    Without a clip (catalog / «from» price) the minimum billable clip is priced."""
    seconds = max(MOTION_SECONDS[0], min(MOTION_SECONDS[1], math.ceil(seconds or 0)))
    return Decimal(usd) / max(1, spec.duration) * seconds


def faceswap_video_usd(spec, usd, seconds) -> Decimal:
    """Provider cost of a Face Swap Video request: $0.008 per whole second of the target clip (rounded up). Without a clip (catalog / «from» price)
    the minimum billable clip is priced."""
    seconds = max(FACESWAP_SECONDS[0], min(FACESWAP_SECONDS[1], math.ceil(seconds or 0)))
    return Decimal(usd) / max(1, spec.duration) * seconds


def talking_photo_usd(spec, usd, seconds) -> Decimal:
    """Provider cost of a Talking Photo request: the per-second rate (slot price / nominal duration) x the speech's whole seconds (rounded up), so a
    30 s clip is never sold at the 5 s price. Without audio (catalog / «from» price) the minimum billable speech is priced."""
    seconds = max(TALKING_SECONDS[0], min(TALKING_SECONDS[1], math.ceil(seconds or 0)))
    return Decimal(usd) / max(1, spec.duration) * seconds


def ref_limit(spec) -> int:
    """How many input photos the model takes: an explicit max_refs wins; video = one start frame; the photo editor = MAX_EDIT_IMAGES;
    other image models = MAX_IMAGE_COUNT when they accept references at all; everything else 0."""
    if spec.max_refs:
        return min(spec.max_refs, MAX_IMAGE_COUNT)
    if spec.kind == "video":
        return 0 if spec.provider == "kie" else 1   # Kie-only video is text-to-video: a start frame would need a public URL
    if spec.kind == "edit":
        return MAX_EDIT_IMAGES
    return MAX_IMAGE_COUNT if spec.kind == "image" and spec.ref_image else 0


# Preferred substitutes when a model cannot take the user's photos (first suitable one that is sellable wins).
ALT_PREFERENCE = {"image": ("banana_pro", "seedream", "banana3", "gpt_image26", "gpt_image", "kling_image"),
                  "video": ("seedance_flash", "wan", "runway45", "wan3", "seedance"),
                  "edit": ("edit_quality", "edit_banana3", "edit_speed")}


def suggest_alternative(spec, refs=1, *, available=None):
    """Key of a model of the same mode that accepts `refs` photos (people's faces included) in place of `spec`; None when nothing fits.
    `available` = optional set of sellable keys (the live storefront); the model itself is never suggested."""
    for key in ALT_PREFERENCE.get(spec.kind, ()):
        other = ALL.get(key)
        if other is None or other.hidden or other.key == spec.key or other.kind != spec.kind or (available is not None and key not in available):
            continue
        if ref_limit(other) >= max(1, refs) and other.supports_portrait_refs and (other.kind != "image" or other.ref_image):
            return key
    return None


def ref_caps(spec) -> dict:
    """Storefront fields of the audited reference limits: the browser warns BEFORE the launch when the photos do not fit the model."""
    if spec.kind not in ("image", "video", "edit"):
        return {}
    caps = {"maxrefs": ref_limit(spec), "portrait": spec.supports_portrait_refs}
    if spec.audio:
        caps["audio"] = True
    return caps


def ref_matrix() -> dict:
    """{key: (max photos, portraits ok)} for every photo / video / editor model: the single audited source of the limits shown in the UI."""
    return {s.key: (ref_limit(s), s.supports_portrait_refs) for s in CATALOG if s.kind in ("image", "video", "edit")}


# Music (browser studio): Suno (own lyrics or custom, cover art) and MiniMax Music (fal.ai). The USD figures are provider list-price
# ESTIMATES (Suno gateway ~0.06 per generation, MiniMax Music ~0.03): re-check against real invoices; the credit price includes the music margin.
MUSIC_WEB = (
    ModelSpec("suno", "music", SUNO_MODEL, "Suno", "music", "Suno — песня с вокалом: свой текст или автотекст, обложка. 2 полноценных трека за генерацию", "♪",
              brand="music", hint="2 полноценных трека за генерацию", fallback_usd=Decimal("0.06"), provider="suno", web_only=True, is_new=True, recommended=True),
    ModelSpec("ace_step", "music", ACE_MODEL, "ACE-Step", "music", "ACE-Step — быстрый и доступный трек по стилю, с текстом песни или инструментал", "♪",
              brand="music", hint="быстро и недорого", fallback_usd=Decimal("0.012"), provider="fal", web_only=True),
    ModelSpec("minimax_music", "music", MINIMAX_MODEL, "MiniMax Music", "music", "MiniMax Music — трек по описанию стиля, со своим текстом или инструментал", "♪",
              brand="music", hint="трек по стилю, текст по желанию", fallback_usd=Decimal("0.03"), provider="fal", web_only=True, is_new=True),
)
# Voice section (fal.ai, browser studio only). Tariffs are the fal.ai list prices per 1000 input characters, checked on the model
# pages on 2026-12-15: ElevenLabs Multilingual v2 $0.10 (text-to-speech, Russian included, preset voices);
# Chatterbox Multilingual $0.025 (zero-shot voice cloning from a short reference sample, one request holds <= 300 characters).
# The credit price is computed per request from the character count (pricing.voice_price), never from a flat number.
VOICE_TTS_MODEL = "fal-ai/elevenlabs/tts/multilingual-v2"
VOICE_CLONE_MODEL = "fal-ai/chatterbox/text-to-speech/multilingual"
CLONE_BLOCK_CREDITS = 50   # voice cloning: credits per started 1000 characters (cost ~$0.025 per block)
VOICE_WEB = (
    ModelSpec("voice_tts", "voice", VOICE_TTS_MODEL, "Озвучка текста", "voice",
              "Озвучка текста (Диктор) — Живая русская речь для Reels, Shorts, презентаций и рекламы", "🎙", brand="voice",
              hint="диктор на выбор", provider="fal", web_only=True, is_new=True, usd_per_1k=Decimal("0.10"), max_chars=2000,
              fallback_usd=Decimal("0.10")),
    ModelSpec("voice_clone", "voice", VOICE_CLONE_MODEL, "Клонирование голоса", "voice",
              "Клонирование голоса — Озвучка любого текста вашим голосом по образцу 10–15 сек", "🎙", brand="voice",
              hint="по вашему образцу", provider="fal", web_only=True, is_new=True, usd_per_1k=Decimal("0.025"), max_chars=300,
              fallback_usd=Decimal("0.025")),
)
# Preset speakers of ElevenLabs on fal.ai (the `voice` enum of the endpoint): key -> label. Server-side allowlist.
VOICES = (
    ("Aria", "Ария", "female", "выразительный женский"),
    ("Sarah", "Сара", "female", "мягкий женский"),
    ("Laura", "Лора", "female", "бодрый женский"),
    ("Alice", "Алиса", "female", "чёткий женский, новости"),
    ("Roger", "Роджер", "male", "уверенный мужской"),
    ("George", "Джордж", "male", "тёплый мужской, рассказчик"),
    ("Brian", "Брайан", "male", "глубокий мужской"),
    ("Daniel", "Дэниел", "male", "официальный мужской"),
    # added 2026-12: ElevenLabs premade voices (the endpoint takes the voice NAME as a plain string, default "Rachel")
    ("Rachel", "Рэйчел", "female", "спокойный женский, диктор"),
    ("Charlotte", "Шарлотта", "female", "выразительный женский, реклама"),
    ("Matilda", "Матильда", "female", "тёплый женский, рассказчик"),
    ("Charlie", "Чарли", "male", "непринуждённый мужской"),
    ("Callum", "Каллум", "male", "хрипловатый мужской, персонажи"),
    ("Liam", "Лиам", "male", "чёткий мужской, диктор"),
    ("Will", "Уилл", "male", "дружелюбный мужской"),
    ("Eric", "Эрик", "male", "плавный мужской, рассказчик"),
)
VOICE_KEYS = tuple(v[0] for v in VOICES)
DEFAULT_VOICE = "Aria"


VOICE_PREVIEW_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "voices")   # <voice id>.mp3, scripts/generate_voice_previews.py


def voice_public():
    """Preset speakers for the browser; `preview` is true only when the static sample file exists (no paid call per click)."""
    return [{"id": k, "name": n, "gender": g, "hint": h, "preview": os.path.isfile(os.path.join(VOICE_PREVIEW_DIR, k + ".mp3"))} for k, n, g, h in VOICES]


# Photo editor: two quality tiers (priced as separate slots) and eight quick scenarios sharing one hidden-prompt scheme.
EDIT = (
    ModelSpec("edit_speed", "edit", "google/gemini-3.1-flash-lite-image", "⚡ Скорость", "image",
              "Скорость • Быстрая правка фото", "⚡", brand="editor", hint="мгновенная правка для соцсетей", fallback_usd=Decimal("0.0336"), legacy_media=True),   # same model and tariff as `flux`: 1,120 output tokens x $30/M
    ModelSpec("edit_quality", "edit", "google/gemini-3-pro-image", "💎 Качество", "image_value",   # Nano Banana Pro cost and margin (~231 coins)
              "Качество • Высокая детализация и ретушь", "💎", brand="editor", hint="высокая детализация и ретушь", fallback_usd=Decimal("0.134"), legacy_media=True),
    ModelSpec("edit_banana3", "edit", "google/gemini-nano-banana-3", "🍌 Nano Banana 3", "image",
              "Nano Banana 3 • Точная правка и стили по фото", "🍌", brand="editor", hint="Точная правка по фото", fallback_usd=Decimal("0.045"), legacy_media=True, web_only=True),
)
# One-click upscale of the photo editor (Kie.ai `kie/image-upscale`, kie.ai/image-upscaler 2026-12-18: billed per OUTPUT size 2K $0.0075, 4K $0.02, 8K $0.06).
# A browser photo is shrunk to <= 2048 px and upscaled x2 -> at most ~4096 px = the 4K tier, so the flat price is the 4K tier. Not a quality tier: it is
# sold by its own «Апскейл» scenario (EDIT_SCENARIOS) and never listed in the tier picker. Needs KIE_API_KEY and WEB_SESSION_SECRET (signed input link).
UPSCALE = ModelSpec("edit_upscale", "edit", "kie/image-upscale", "🔍 Апскейл", "image", "Апскейл • Увеличение фото до 4K без потери деталей", "🔍",
                    brand="editor", hint="увеличение до 4K", fallback_usd=Decimal("0.02"), provider="kie", web_only=True, legacy_media=True)
UPSCALE_FACTOR = 2
EDIT_TIERS = {"speed": EDIT[0], "quality": EDIT[1], "banana3": EDIT[2], "upscale": UPSCALE}
DEFAULT_EDIT_TIER = "speed"
PICKER_TIERS = tuple(t for t in EDIT_TIERS if t != "upscale")   # the quality tiers of the model picker (the upscale scenario has its own button)
_edit_conf = {"enabled": None, "default": None}   # admin setting `photo_edit_models` (app_settings): None = every tier is on, default = DEFAULT_EDIT_TIER


def set_edit_conf(data) -> None:
    """Apply the admin's {"enabled": [tier, ...], "default": tier}; unknown tiers are dropped, an empty / invalid list keeps every tier on."""
    enabled = [t for t in (data or {}).get("enabled", []) if t in EDIT_TIERS and t != "upscale"] if isinstance(data, dict) and isinstance(data.get("enabled"), list) else []
    default = data.get("default") if isinstance(data, dict) else None
    _edit_conf["enabled"] = enabled or None
    _edit_conf["default"] = default if default in (enabled or PICKER_TIERS) else None


# «Удалить фон» in «Быстро» mode (browser studio): the cutout (U²-Netp, Apache-2.0) is computed in the user's browser and uploaded finished, so there
# is no provider call and no API cost — only a flat symbolic fee. Deliberately outside CATALOG / EDIT_TIERS: the bot, the Mini App and the admin price
# tables never offer it.
RMBG_LOCAL = ModelSpec("edit_rmbg_local", "edit", "local/u2netp", "⚡ Быстро", "image", "Быстро • Вырезание фона в браузере", "⚡",
                       brand="editor", hint="прозрачный PNG", fallback_usd=Decimal(0), provider="local", web_only=True, legacy_media=True)
RMBG_LOCAL_DEFAULT_CREDITS = 15   # 10 coins = 1 RUB


def rmbg_local_credits() -> int:
    """RMBG_LOCAL_CREDITS env, 1..100 coins; anything else means the default."""
    raw = (os.getenv("RMBG_LOCAL_CREDITS") or "").strip()
    return int(raw) if raw.isdigit() and 1 <= int(raw) <= 100 else RMBG_LOCAL_DEFAULT_CREDITS


def edit_spec(tier):
    """The spec of a browser photo-editor tier (KeyError for an unknown one)."""
    return RMBG_LOCAL if tier == "local" else EDIT_TIERS[tier]


def edit_tier_enabled(tier) -> bool:
    return tier == "local" or tier in EDIT_TIERS and (tier == "upscale" or _edit_conf["enabled"] is None or tier in _edit_conf["enabled"])


def default_edit_tier() -> str:
    return _edit_conf["default"] or (DEFAULT_EDIT_TIER if edit_tier_enabled(DEFAULT_EDIT_TIER) else next(t for t in PICKER_TIERS if edit_tier_enabled(t)))


def edit_conf() -> dict:
    return {"enabled": list(_edit_conf["enabled"] or PICKER_TIERS), "default": default_edit_tier(), "tiers": {t: s.title for t, s in EDIT_TIERS.items() if t in PICKER_TIERS}}
# key -> (button label, hidden instruction, user text required)
EDIT_ACTIONS = {
    "rmbg": ("✂️ Удалить фон",
             "Remove the background from the provided image. Keep the main subject exactly as is with clean edges "
             "and place it on a plain transparent-looking white background.", False),
    "hd": ("✨ Улучшить качество",
           "Enhance the provided image: increase sharpness, restore details, reduce noise and artifacts, "
           "improve lighting. Do not change composition, faces or content.", False),
    "anime": ("🎨 Аниме / 3D стиль",
              "Redraw the provided image in a polished anime / 3D animation style while keeping the same subject, "
              "pose and composition.", False),
    "clothes": ("👕 Изменить одежду",
                "Change the clothing of the person in the provided image as described in the user's instruction below. "
                "Keep the face, pose, body, background and lighting unchanged.", True),
    "face": ("🎭 Изменить лицо",
             "Change the face or facial features / expression of the person in the provided image as described in the "
             "user's instruction below. Keep everything else unchanged.", True),
    "bg": ("🌆 Изменить фон",
           "Replace the background of the provided image as described in the user's instruction below. Keep the main "
           "subject exactly as is, with natural edges, lighting and shadows.", True),
    "erase": ("🧹 Убрать лишнее",
              "Remove distracting or unwanted objects from the provided image (those named in the user's instruction "
              "below, or otherwise stray people and clutter) and fill the area naturally. Keep everything else unchanged.", False),
    "custom": ("✏️ Свой запрос",
               "Edit the provided image(s) strictly according to the user's instruction below. Keep everything "
               "else unchanged.", True),
}
MAX_EDIT_IMAGES = 2
# Browser-only scenario of the photo editor that is not a prompt: a one-click Kie.ai upscale, sold as the `upscale` tier (flat price, see UPSCALE).
UPSCALE_ACTION = ("✨ Улучшить качество", "", False)
# VModel-only scenarios of the browser editor (no LLM twin): photo-slot roles are the upload order (first photo = ref_image, second = ref_target).
VMODEL_ONLY_ACTIONS = {"faceswap": ("🎭 Замена лица", "", False), "tryon": ("👗 Примерка одежды", "", False), "hairstyle": ("💇 Причёска", "", False)}
BROWSER_EDIT_ACTIONS = {**EDIT_ACTIONS, "erase": ("🧹 Водяные знаки", EDIT_ACTIONS["erase"][1], False), "upscale": UPSCALE_ACTION, **VMODEL_ONLY_ACTIONS}
VMODEL_ONLY_SLOTS = {"faceswap": "faceswap_photo", "tryon": "try_on", "hairstyle": "hairstyle"}
VMODEL_PHOTOS = {"faceswap": 2, "tryon": 2, "hairstyle": 1, "rmbg": 1, "erase": 1, "clothes": 1, "hd": 1, "upscale": 1}   # exact photo count of a single VModel scenario
VMODEL_EDIT_SLOTS = {"rmbg": "bg_remove", "upscale": "upscale_4k", "hd": "upscale_4k", "clothes": "clothing_change", "erase": "watermark_remove",
                     **VMODEL_ONLY_SLOTS}   # scenario -> VModel slot: the ONLY path of these scenarios (a Kie x2 fallback exists for the upscale alone)


def resolved_edit_spec(form):
    """Use one route for Telegram offers and the actual queue."""
    slot = vmodel_edit_slot(form)
    return ALL[slot] if slot else edit_spec(form["edit_tier"])


def vmodel_edit_slot(form):
    """VModel slot key of a single-scenario photo-editor request (None for a chain / a batch / the LLM scenarios `anime`, `bg`, `face`, `custom`)."""
    steps = parse_edit_chain(form.get("edit_preset"))
    if not steps or len(steps) != 1 or (form.get("count") or 1) > 1 or form.get("edit_tier") == "local":   # `local` = the internal in-browser cutout (no UI)
        return None
    return VMODEL_EDIT_SLOTS.get(steps[0])


# Scenarios that may be combined in ONE job (multi-select in the browser): they need no text from the user and keep the subject, so they run one after
# another on the previous result. Each step is one priced unit of the chosen tier (one reservation for all steps, one capture).
CHAIN_PRESETS = ("erase", "rmbg", "anime")   # `erase` and `rmbg` run on VModel inside a chain; `hd` is the upscale scenario and works alone
MAX_CHAIN_STEPS = 3


def parse_edit_chain(raw, browser=True):
    """Scenario keys of a photo-editor request: `rmbg` or `rmbg,hd` -> ["rmbg", "hd"]; None when the value is not allowed. A chain holds 2..3 distinct
    chainable scenarios; `upscale` and the scenarios that need the user's text only work alone; outside the browser only a single bot scenario is valid."""
    keys = [k.strip() for k in str(raw or "").split(",")]
    if not keys or any(not k for k in keys) or len(set(keys)) != len(keys) or len(keys) > MAX_CHAIN_STEPS:
        return None
    if len(keys) == 1:
        return keys if keys[0] in (BROWSER_EDIT_ACTIONS if browser else EDIT_ACTIONS) else None
    return keys if browser and all(k in CHAIN_PRESETS for k in keys) else None

# Video badges are set here by display title, so every duration / resolution slot of a model carries the same ones.
VIDEO_HIT = {"HappyWan 4.0", "Kling 2.6 Motion Control", "Seedance 2.5 Flash", "Veo 3.1 Lite"}                      # «Хит»
VIDEO_NEW = {"Seedance 2.6", "Seedance 2.6 Flash", "HappyWan 4.0", "Kling 2.6 Motion Control", "Kling 4.0 Flash (видео в видео)", "Kling 4.5 Preview", "Kling 4.0 Omni Reference", "Замена лица (Видео)", "Говорящее фото (Lip Sync)"}   # «Новинка»
VIDEO, VIDEO_WEB, VIDEO_LONG = (tuple(dc_replace(s, recommended=s.title in VIDEO_HIT, is_new=s.title in VIDEO_NEW) for s in group)
                                for group in (VIDEO, VIDEO_WEB, VIDEO_LONG))

CATALOG = (*TEXT, *IMAGE, *IMAGE_WEB, *VIDEO, *VIDEO_WEB, *VIDEO_LONG, *MUSIC, *MUSIC_WEB, *VOICE_WEB, *EDIT, UPSCALE)
ALL = {spec.key: spec for spec in CATALOG}
ALL[RMBG_LOCAL.key] = RMBG_LOCAL   # resolvable by jobs, not listed in the catalog
for _spec in CATALOG:   # explicit direct-provider model ids of a spec become known to the registry
    for _route in _spec.routes:
        if _route.model:
            provider_registry.KNOWN_MODEL_IDS.setdefault(_route.provider, {})[_spec.model] = _route.model


def text_chain(spec) -> list:
    """Usable provider links of a text model, primary first: the admin chain (Admin -> provider_chains) > the spec's routes > the vendor default."""
    configured = provider_prices.provider_chain(spec.key) or provider_prices.provider_chain(spec.model) or [r.provider for r in spec.routes] or None
    return provider_registry.text_chain(spec.model, configured)
TEXT_BY_KEY = {spec.key: spec for spec in TEXT}
TEXT_BY_MODEL = {spec.model: spec for spec in TEXT}
# Claude 5.6 slots are sonnet56/opus56 (old keys sonnet55/opus55 resolve via LEGACY_SLOTS); 5.5 has its own keys sonnet5_5/opus5_5.
CLAUDE_ALIASES = {f"{prefix}claude-{name}-{version}": key for name, key in (("sonnet", "sonnet56"), ("opus", "opus56"))
                  for prefix in ("", "anthropic/") for version in ("5.6",)}
LEGACY_SLOTS = {"gpt": "primary", "claude": "sonnet56", "sonnet55": "sonnet56", "opus55": "opus56", **CLAUDE_ALIASES}  # slots stored before the Sprint 3 catalog / removed Sonnet 4.6 -> the current Sonnet


def fal_enabled() -> bool:
    return bool(os.getenv("FAL_KEY", "").strip())


def suno_enabled() -> bool:
    return bool((os.getenv("KIE_API_KEY") or os.getenv("SUNO_API_KEY") or "").strip())  # Suno is served through Kie.ai


def needs_fal(spec) -> bool:
    """True for models served through fal.ai (they need FAL_KEY); Suno is served by its own gateway (SUNO_API_KEY)."""
    if spec.provider == "suno":
        return False
    return spec.kind in ("music", "voice") or spec.provider == "fal"


def kie_ready(spec) -> bool:
    """A Kie-only slot is sellable while Kie has a key AND a route (the built-in verified id or the admin's Kie id) for it."""
    try:
        import kie_client
        return bool(kie_client.media_route(spec.key))
    except Exception:
        return False


def provider_enabled(spec) -> bool:
    """The backend of this media model is configured."""
    if spec.provider == "kie":
        return kie_ready(spec)
    if spec.provider == "vmodel":
        import vmodel_client
        return vmodel_client.enabled()
    return suno_enabled() if spec.provider == "suno" else fal_enabled()


def is_fal_model(model) -> bool:
    """Served by fal.ai: a spec with provider == "fal", or a model id that is one (`fal-ai/...` or a fal endpoint of the catalog such as
    `blackforestlabs/flux-3.1/...`, `bytedance/seedream/v5.5/...`, `kling/v4/...`)."""
    if hasattr(model, "provider"):
        return model.provider == "fal"
    if not isinstance(model, str):
        return False
    return model.startswith("fal-ai/") or any(s.provider == "fal" and s.model == model for s in CATALOG)


def thinking_on(spec, requested=False) -> bool:
    """Does this request make the model think? always_on models always do; toggleable ones only when the user switched it on."""
    mode = reasoning_caps.mode(spec)
    if mode == "always_on":
        return True
    if mode == "toggleable":
        if requested:
            return requested if requested in ("low", "medium", "high") else "low"  # the depth level; True / "1" = the light level
    return False   # Off stays off: a model id that rejects effort "none" is simply sent no `reasoning` field (see ai_provider.request_body)


def text_spec(slot):
    """Spec of a stored slot; a slot removed from the catalog (or unknown) safely falls back to primary (DeepSeek V4)."""
    return TEXT_BY_KEY.get(LEGACY_SLOTS.get(slot, slot)) or TEXT_BY_KEY["primary"]


@dataclass(frozen=True)
class Quote:
    spec: ModelSpec
    model: str          # effective model ID (reserve family member if the preferred slug is gone)
    api_usd: Decimal    # USD behind the price (start estimate for text)
    credits: int
    rates: tuple | None = None   # text: worst-case (USD/input token, USD/output token): cache write / reasoning included
    live_rates: bool = False     # text: rates come from the live API (not the fallback estimate)
    available: bool = True       # False: not sellable right now (never silently replaced by another model)
    extra_usd: Decimal = Decimal(0)   # text: flat per-request fees (search, per-request tariff)
    window: int | None = None    # text: context window in tokens
    ceiling: int | None = None   # text: the most one answer can ever be charged (start price .. ceiling is shown to the user)
    old_credits: int | None = None   # a PUBLISHED provider discount: the standard price the discount is measured from
    discount_pct: int = 0            # ... and its size in percent
    exp: str | None = None           # price experiment id when this price comes from a cohort arm (frozen with the job)
    arm: str | None = None           # ... and the arm (A / B / C)

    @property
    def display(self) -> str:
        """Name shown to users: the real version when a reserve of the same family is serving the slot."""
        if self.model == self.spec.model:
            return self.spec.title
        return f"{self.spec.title} ({self.model.split('/')[-1]})"


MAX_TOKENS_MARGIN = Decimal("0.85")   # the completion allowance keeps a 15% reserve below the price ceiling
MIN_ANSWER_TOKENS = 64                # a budget that cannot even pay for this much of an answer is refused up front


def completion_token_cap(q, cbr, cap_credits, input_tokens, *, hard_max=TEXT_CEILING_COMPLETION_TOKENS, length=None):
    """Largest max_tokens such that input + completion at the quote's worst-case rates (+ flat fees) never cost more than
    `cap_credits` once priced, with a 15% safety margin on the completion allowance. 0 = the budget cannot pay for a useful answer."""
    if not q.rates or cap_credits < 1:
        return 0
    inp, out = Decimal(str(q.rates[0])), Decimal(str(q.rates[1]))
    if out <= 0:
        return min(hard_max, TEXT_CEILING_COMPLETION_TOKENS)
    lo, hi = 0, int(hard_max)
    while lo < hi:   # price is monotonic in tokens: binary search the largest completion that still fits the cap
        mid = (lo + hi + 1) // 2
        if text_price(inp * int(input_tokens) + out * mid + q.extra_usd, cbr, q.spec.category, length) <= cap_credits:
            lo = mid
        else:
            hi = mid - 1
    tokens = int(lo * MAX_TOKENS_MARGIN)
    return tokens if tokens >= MIN_ANSWER_TOKENS else 0


RATE_BLEND_TOKENS = (300, 200)   # display only: a typical 500-token exchange = 300 input + 200 output tokens


def rate500(k):
    """Display-only reference rate: credits per ~500 tokens (300 in + 200 out, no per-request fee). Never used for billing."""
    return round(max(0.01, k[0] * RATE_BLEND_TOKENS[0] + k[1] * RATE_BLEND_TOKENS[1]), 2)


def effective_usd(api_usd, fallback_usd):
    """OpenRouter media: never below the model's fallback (OpenRouter reports 0 for many multimodal image models)."""
    api = Decimal(api_usd) if api_usd is not None and Decimal(api_usd) > 0 else Decimal(0)
    return max(api, Decimal(fallback_usd))


def live_or_fallback(live_usd, fallback_usd):
    """fal.ai / Kie.ai / Suno slots: the matched live provider tariff moves the price up AND down; no live row -> the documented fallback."""
    return Decimal(live_usd) if live_usd is not None and Decimal(live_usd) > 0 else Decimal(fallback_usd)


LIVE_RAISE_CAP = Decimal(3)   # a live USD above 3x the catalog figure is treated as a parse error: the admin drift alert shows it, the price does not follow


def live_raise_usd(spec, usd):
    """OpenRouter image / edit slots billed per image TOKEN report 0 in the catalog, so the price sat on `fallback_usd` forever. The live USD of the
    slot (snapshot of /images/models/<id>/endpoints) may only RAISE it: a rise of the provider tariff reaches the customer price by itself, a cut never does
    (lower it by hand). Never applied to tiers, video, a provider the admin switched to, or a live value above LIVE_RAISE_CAP x the catalog figure."""
    if spec.kind not in ("image", "edit") or provider_prices.primary_provider(spec) != "openrouter":
        return usd
    live = provider_prices.cached_override_usd(spec)
    if live is None or live <= usd or live > spec.fallback_usd * LIVE_RAISE_CAP:
        return usd
    return live


def _promo_usd(spec, usd):
    """(charged USD, USD at the standard price | None, discount %) of a fixed-price model under the current provider-discount state."""
    f = provider_prices.charge_factor(spec.key)
    bf = provider_prices.base_factor(spec.key)
    info = provider_prices.promo_info(spec.key)
    return usd * f, (usd * bf if bf != 1 else None), (info["pct"] if info and info["active"] else 0)


def _pinned(spec, q):
    """A coin price the admin kept after a provider switch is a floor: never below the pin, never below the live-priced quote."""
    pin = provider_prices.price_pin(spec.key)
    return dc_replace(q, credits=pin) if pin and q.credits < pin else q


def _promo_old(spec, old_usd, extra_usd, cbr, pct):
    if old_usd is None or not pct:
        return {}
    return {"old_credits": fixed_price(old_usd + extra_usd, cbr, spec.category), "discount_pct": pct}


def media_state(spec: ModelSpec, media, model=None) -> tuple[bool, Decimal]:
    """(sellable, USD floor from the specialised catalog). Photo/video need an entry in the specialised image/video
    list (listing in /models is irrelevant) unless they were sold before Sprint 5; a listed video must support
    5 seconds, and a new video model also needs a computable per-second cost (token-priced ones have no safe bound)."""
    row = (media or {}).get(model or spec.model)
    if row is None:
        return spec.legacy_media, Decimal(0)
    if spec.kind == "video" and row.get("kind") == "video" and "skus" in row:
        durs, res = row.get("durs"), row.get("res")
        if (durs is not None and spec.duration not in durs) or (res and spec.resolution and spec.resolution not in res):
            return False, Decimal(0)
        got = openrouter_pricing.video_quote(row, spec.duration, spec.resolution, audio=spec.audio)
        if got is None:
            return False, Decimal(0)
        return True, got[0]
    if row.get("kind") != ("image" if spec.kind == "edit" else spec.kind) or row.get("ok5") is False:
        return False, Decimal(0)
    usd5 = row.get("usd5")
    if spec.kind == "video" and usd5 is None and not spec.legacy_media:
        return False, Decimal(0)
    return True, Decimal(usd5) if usd5 else Decimal(0)


async def quote(spec: ModelSpec, catalog=None, cbr=None, media=None, chars=None, refs=0, resolution="", uid=None, ref_seconds=0) -> Quote:
    """Resolve the model against the live OpenRouter catalogs and price it dynamically."""
    if catalog is None:
        catalog = await openrouter_pricing.get_catalog()
    cbr = cbr if cbr is not None else await get_usd_rub()
    tier_usd = res_tier_usd(spec, resolution)
    if resolution and (spec.kind != "image" or tier_usd is None or not tier_route_ready(spec)):
        return Quote(spec, spec.model, Decimal(0), 0, available=False)   # a tier the slot does not sell / cannot serve is never swapped for another one
    if spec.provider == "local":
        return Quote(spec, spec.model, Decimal(0), rmbg_local_credits(), available=True)   # flat fee, zero API cost, independent of the FX rate
    if spec.kind == "voice":
        # per-character tariff: `chars` = the exact length of the text being voiced (None -> the 1000-character reference price)
        count = 1000 if chars is None else int(chars)
        if count < 0 or (chars is not None and not 1 <= count <= spec.max_chars):
            return Quote(spec, spec.model, Decimal(0), 0, available=False)
        usd = voice_cost_usd(count, spec.usd_per_1k)
        if spec.key == "voice_clone":   # flat product price per started 1000-character block; `usd` stays the real pro-rata provider cost
            return Quote(spec, spec.model, usd, CLONE_BLOCK_CREDITS * math.ceil(max(1, count) / 1000), available=fal_enabled())
        return Quote(spec, spec.model, usd, voice_price(count, spec.usd_per_1k, cbr), available=fal_enabled())
    if spec.kind == "music" or spec.provider in ("fal", "suno", "kie", "vmodel"):
        # fal.ai / Suno models: flat USD per generation; sellable only while FAL_KEY is configured (never swapped for another model)
        usd = live_or_fallback(provider_prices.cached_override_usd(spec), spec.fallback_usd)  # a live tariff moves the price up and down
        if tier_usd is not None:
            usd = max(tier_usd, usd)   # the verified tier tariff; a higher live tariff still wins (never sell below cost)
        if spec.model == V2V_MODEL:
            usd = v2v_usd(spec, usd, ref_seconds)   # billed by the source clip, not by a nominal duration
        if spec.model == MOTION_MODEL:
            usd = motion_usd(spec, usd, ref_seconds)   # billed by the driving clip, not by a nominal duration
        if spec.model == FACESWAP_VIDEO_MODEL:
            usd = faceswap_video_usd(spec, usd, ref_seconds)   # billed by the target clip, not by a nominal duration
        if spec.model == TALKING_MODEL:
            usd = talking_photo_usd(spec, usd, ref_seconds)   # billed by the speech's length, not by a nominal duration
        if spec.model == OMNI_MODEL:
            usd = omni_usd(spec, ref_seconds)   # verified per-second tariff; an observed task cost includes input seconds and is not a slot price
        usd, old, pct = _promo_usd(spec, usd)
        extra_usd = ref_surcharge_usd(spec.ref_input_usd, refs)
        return _pinned(spec, Quote(spec, spec.model, usd + extra_usd, fixed_price(usd + extra_usd, cbr, spec.category), available=provider_enabled(spec),
                                   **_promo_old(spec, old, extra_usd, cbr, pct)))
    if spec.kind == "text":
        # Text may fall back to a same-family reserve (shown to the user by name); media models are never swapped.
        model = openrouter_pricing.pick_model(catalog, spec.model, spec.reserves)
        live = openrouter_pricing.ceiling(catalog, model)
        if live:
            inp, out, request, window, search = live
            rates, extra = (inp, out), request + (max(spec.request_usd, search) if spec.request_usd else Decimal(0))
        else:
            rates, extra, window = tuple(_m(x) for x in spec.fallback_rates), spec.request_usd, None
        f = provider_prices.charge_factor(spec.key)   # a detected but unpublished provider discount keeps the standard price
        if f != 1:
            rates, extra = (rates[0] * f, rates[1] * f), extra * f
        usd = start_cost_usd(rates) + extra
        available = catalog is None or model in catalog
        credits = text_price(usd, cbr, spec.category)
        old_credits = None
        bf = provider_prices.base_factor(spec.key)
        if bf != 1:
            old_credits = text_price(start_cost_usd((rates[0] * bf, rates[1] * bf)) + extra * bf, cbr, spec.category)
        # Worst case of one browser answer: a long context in, the explicit completion ceiling out (+ flat request fees).
        top = text_price(tokens_cost_usd(rates, TEXT_CEILING_PROMPT_TOKENS, TEXT_CEILING_COMPLETION_TOKENS) + extra, cbr, spec.category)
        promo = provider_prices.promo_info(spec.key)
        return Quote(spec, model, usd, credits, rates, live is not None, available, extra,
                     window or spec.window, ceiling=max(credits, top),
                     **({"old_credits": old_credits, "discount_pct": promo["pct"]} if old_credits and old_credits > credits and promo else {}))
    if media is None:
        media = await openrouter_pricing.get_media_catalog()
    # A same-family reserve serves the slot only when the preferred slug is absent from every live list.
    model, reserve_used = spec.model, False
    if spec.reserves and media is not None:
        known = lambda slug: slug in (media or {}) or slug in (catalog or {})
        alt = next((r for r in spec.reserves if known(r)), None) if not known(spec.model) else None
        if alt:
            model, reserve_used = alt, True
    sellable, floor = media_state(spec, media, model)
    api_usd = openrouter_pricing.flat_usd(catalog, model) if model in (catalog or {}) else None
    usd = max(effective_usd(api_usd, spec.fallback_usd), floor)
    if reserve_used and spec.reserve_usd:
        usd = max(usd, spec.reserve_usd)  # the reserve may cost more than the preferred model
    switched = provider_prices.switched_usd(spec)   # the admin moved this slot to Kie: the price follows Kie's live tariff
    if tier_usd is not None:
        usd = tier_usd if spec.res_route == "kie" else max(tier_usd, floor)   # a chosen tier is priced from its own verified tariff, never from the 1K price or a switched tariff
    elif switched:
        usd = switched
    else:
        usd = live_raise_usd(spec, usd)
    usd, old, pct = _promo_usd(spec, usd)
    extra_usd = ref_surcharge_usd(spec.ref_input_usd, refs) + ref_video_usd(spec, usd, ref_seconds)   # a reference VIDEO is billed by the provider per input second
    result = Quote(spec, model, usd + extra_usd, fixed_price(usd + extra_usd, cbr, spec.category), available=sellable,
                   **_promo_old(spec, old, extra_usd, cbr, pct))
    cut = provider_prices.price_margin(spec.key)
    if cut:   # an admin-applied price cut (competitor advisor): the same graduated shape and floors, only the base margin differs
        result = dc_replace(result, credits=price_at_margin(usd + extra_usd, cbr, spec.category, cut))
    arm = price_experiments.assignment(spec, uid, tier=bool(resolution)) if uid is not None else None
    if arm:   # a cohort price test of a Kie-served image model: the arm's target margin replaces the category margin (the provider cost is unchanged)
        return dc_replace(result, credits=price_at_margin(usd + extra_usd, cbr, spec.category, arm[2]), exp=arm[0], arm=arm[1])
    return _pinned(spec, result)


async def storefront() -> list[dict]:
    """Compact, display-only price list embedded in the signed Mini App payload."""
    catalog = await openrouter_pricing.get_catalog()
    media = await openrouter_pricing.get_media_catalog()
    cbr = await get_usd_rub()
    music_on = fal_enabled()
    items = []
    for spec in CATALOG:
        if spec.kind == "edit" and not edit_tier_enabled(next(t for t, v in EDIT_TIERS.items() if v is spec)):
            continue   # switched off by the admin (Photo editor models)
        q = await quote(spec, catalog, cbr, media)
        item = {"key": spec.key, "kind": spec.kind, "ref": spec.ref_image, "name": spec.title, "desc": spec.desc, "glyph": spec.glyph,
                "price": q.credits, **({"old": q.old_credits, "disc": q.discount_pct} if q.old_credits and q.old_credits > q.credits else {}),
                "paid_only": spec.paid_only and not bonus_media(spec, q.credits), "bonus_ok": (spec.bonus_ok and not spec.paid_only) or bonus_media(spec, q.credits),
                "from": spec.kind == "text", "brand": spec.brand, "hint": spec.hint,
                "recommended": spec.recommended, "is_new": spec.is_new}
        if spec.ref_input_usd > 0:  # exact prices for 0..N attached photos: the live calculator under the capsule shows the surcharge, never an estimate
            item["refprices"] = [fixed_price(q.api_usd + ref_surcharge_usd(spec.ref_input_usd, n), cbr, spec.category) for n in range(ref_limit(spec) + 1)]
        if spec.kind == "video" and "ref_video" in spec.inputs:   # exact coins of a request with a reference clip of 0..15 s (index = whole seconds, rounded up)
            item["refsecprices"] = [(await quote(spec, catalog, cbr, media, ref_seconds=n)).credits for n in range(REF_VIDEO_SECONDS[1] + 1)]
        if spec.model == V2V_MODEL:   # exact coins by the source clip's whole seconds 0..20 (0 -> the 3 s minimum); the studio shows them live
            item["v2v"] = True
            item["refsec"] = list(V2V_SECONDS)
            item["refsecprices"] = [(await quote(spec, catalog, cbr, media, ref_seconds=n)).credits for n in range(V2V_SECONDS[1] + 1)]
        if spec.model == MOTION_MODEL:   # exact coins by the driving clip's whole seconds 0..30 (0 -> the 3 s minimum); the studio shows them live
            item["motion"] = True
            item["refsec"] = list(MOTION_SECONDS)
            item["refsecprices"] = [(await quote(spec, catalog, cbr, media, ref_seconds=n)).credits for n in range(MOTION_SECONDS[1] + 1)]
        if spec.model == FACESWAP_VIDEO_MODEL:   # exact coins by the target clip's whole seconds 0..30 (0 -> the 2 s minimum)
            item["faceswap"] = True
            item["refsec"] = list(FACESWAP_SECONDS)
            item["refsecprices"] = [(await quote(spec, catalog, cbr, media, ref_seconds=n)).credits for n in range(FACESWAP_SECONDS[1] + 1)]
        if spec.model == TALKING_MODEL:   # exact coins by the speech's whole seconds 0..30 (0 -> the 2 s minimum)
            item["talking"] = True
            item["refsec"] = list(TALKING_SECONDS)
            item["refsecprices"] = [(await quote(spec, catalog, cbr, media, ref_seconds=n)).credits for n in range(TALKING_SECONDS[1] + 1)]
        if spec.provider == "vmodel":
            item["vmodel"] = True
            if spec.key in VMODEL_PROMPT_REQUIRED:
                item["need_prompt"] = True
            item["inputs"] = list(spec.inputs)   # the studio draws its dual-slot tiles from this
        if spec.res_usd and tier_route_ready(spec):   # exact coins of every tier (x photos when the provider bills references): the live estimate never guesses
            limit = ref_limit(spec) if spec.ref_input_usd > 0 else 0
            item["resolutions"] = list(spec.resolutions)
            item["resprices"] = {t: [(await quote(spec, catalog, cbr, media, refs=n, resolution=t)).credits for n in range(limit + 1)] for t in spec.resolutions}
            if spec.res_route == "kie":
                item["resnorefs"] = True   # the Kie twin is text-to-image only: a tier cannot be combined with reference photos
        if spec.kind == "text" and q.ceiling and q.ceiling > q.credits:
            item["ceil"] = q.ceiling
        if spec.kind == "text":
            supported, off = reasoning_caps.caps(spec)
            if q.window:
                item["window"] = int(q.window)   # context window (tokens) for the «Как считается стоимость» breakdown
            item["reasoning"] = reasoning_caps.mode(spec, q.model)
            item["reasoning_supported"] = supported
            item["reasoning_off"] = off
            if spec.category == "flagship_text":
                item["lmin"] = [LENGTH_MIN[x] for x in ("short", "medium", "long")]   # answer floors per length preset (the browser re-prices with them)
            if q.rates:  # credits per token / per request before rounding up: the browser re-prices the answer live with these
                item["k"] = [credit_coefficient(q.rates[0], cbr, spec.category), credit_coefficient(q.rates[1], cbr, spec.category),
                             credit_coefficient(q.extra_usd, cbr, spec.category)]
                item["rate500"] = rate500(item["k"])
        if spec.kind == "edit":
            item["edit_tier"] = next(t for t, v in EDIT_TIERS.items() if v is spec)
            if spec is UPSCALE:
                item["scen"] = "upscale"   # not a quality tier: the browser sells it as the «Апскейл» scenario, never in the model picker
            item["edit_default"] = item["edit_tier"] == default_edit_tier()
        if spec.vision:
            item["vision"] = True
        if spec.web_search:
            item["web"] = True
        item.update(ref_caps(spec))
        if spec.kind in ("image", "video", "edit"):
            item["maxprompt"] = prompt_cap(spec)
        if spec.kind == "music":
            import music_provider   # lazy: music_provider imports this module's neighbours
            item["style_cap"] = music_provider.STYLE_LIMIT.get(spec.key, 500)   # description limit with own lyrics (the server check)
            item["style_cap_auto"] = music_provider.AUTO_STYLE_LIMIT.get(spec.key, item["style_cap"])   # description limit in auto-lyrics mode
        if spec.group:
            item["group"], item["seconds"] = spec.group, spec.duration
        if spec.kind == "video":
            item["res"] = spec.resolution or spec.res_label   # quality tier of the slot: the composer's quality pill switches between the slots of a group
            item["inputs"] = list(spec.inputs)               # reference slots the composer may show (start_frame / end_frame)
            item["audio"] = bool(spec.audio)                  # native sound is part of the price (status pill); `audio_toggle` = the user may switch it off at the same price
            if spec.audio_toggle:
                item["audio_toggle"] = True
            if spec.audio_pair:
                item["audio_pair"] = True   # the sound pill switches to the twin slot of the other sound setting (the price differs)
        if spec.bot_only:
            item["bot_only"] = True
        if spec.hidden:
            item["hidden"] = True
        if spec.kind == "voice":
            item.update(per1k=True, max_chars=spec.max_chars)  # price = reference price of 1000 characters; the exact one comes from /api/voice/quote
            if spec.key == "voice_tts":
                item["voices"] = voice_public()
        if spec.kind in ("music", "voice") and not (provider_enabled(spec) if spec.kind == "music" else music_on):
            item["soon"] = True
        elif not q.available:
            item["unavailable"] = True
        if q.model != spec.model:
            item["actual"] = q.model.split("/")[-1]
        items.append(item)
    sellable = {i["key"] for i in items if not i.get("unavailable") and not i.get("soon") and not i.get("hidden")}
    for item in items:  # one-click replacement when the model cannot take the user's photos (never an unavailable one)
        if item["kind"] in ("image", "video", "edit"):
            alt = suggest_alternative(ALL[item["key"]], 1, available=sellable)
            if alt:
                item["alt"] = alt
    return items


def static_meta() -> dict:
    """Display-only data duplicated into index.html / docs/index.html (checked by tests, rewritten by `--sync-html`)."""
    meta = {}
    for spec in CATALOG:
        if spec.web_only:
            continue  # browser-studio models are not offered in the Telegram Mini App
        meta[spec.key] = {"k": spec.kind, "n": spec.title, "d": spec.desc, "g": spec.glyph, "b": spec.brand,
                          "p": int(spec.paid_only), "bn": int(spec.bonus_ok and not spec.paid_only), "h": spec.hint,
                          "r": int(spec.recommended), "w": int(spec.is_new), **({"v": 1} if spec.vision else {})}
    return meta


def compact_catalog(items: list[dict]) -> list[list]:
    """[[key, price, flags]] for the signed URL; flags: 1 = soon, 2 = unavailable, 8 = recommended, 16 = new, optional 4th item = real version of a reserve. Names/icons live in the page."""
    rows = []
    for i in items:
        if getattr(ALL.get(i["key"]), "web_only", False):
            continue  # kept out of the signed Mini App URL (size budget); the browser reads the full catalog
        row = [i["key"], i["price"], int(bool(i.get("soon"))) | (2 if i.get("unavailable") else 0)
               | (8 if i.get("recommended") else 0) | (16 if i.get("is_new") else 0)]
        if i.get("actual"):
            row.append(i["actual"])  # reserve version actually serving the slot
        rows.append(row)
    return rows


META_MARK = ("/*META*/", "/*END*/")


def sync_html(paths=("index.html", "docs/index.html")):
    import json
    import re
    text = json.dumps(static_meta(), ensure_ascii=False, separators=(",", ":"))
    for path in paths:
        html = open(path, encoding="utf-8").read()
        html = re.sub(re.escape(META_MARK[0]) + ".*?" + re.escape(META_MARK[1]), lambda _: META_MARK[0] + text + META_MARK[1], html, flags=re.S)
        open(path, "w", encoding="utf-8", newline="\n").write(html)


if __name__ == "__main__":
    import sys
    if "--sync-html" in sys.argv:
        sync_html()


def price_label(item: dict) -> str:
    """'от 🪙 1' for text, '🪙 18' for fixed-price operations, 'Скоро' for unavailable music."""
    if item.get("soon"):
        return "Скоро"
    if item.get("unavailable"):
        return "Временно недоступна"
    return ("от " if item.get("from") else "") + f"🪙 {item['price']}"


def hint_line(spec: ModelSpec, item: dict) -> str:
    """One-line dynamic caption for a select/switch: 'DeepSeek V4 • от 🪙 1 — быстрые ответы, можно с бонусов'."""
    line = f"{spec.title} • {price_label(item)}"
    if spec.hint:
        line += f" — {spec.hint}"
        if spec.kind != "edit":
            line += ", можно с бонусов" if spec.bonus_ok and not spec.paid_only else ", основной баланс"
    return line
