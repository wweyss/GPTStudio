"""Tokenomics V2 price formula (see docs/TOKENOMICS_V2.md). Pure functions, no I/O."""
import math
import os
from decimal import Decimal

SPREAD = Decimal("1.035")
GATEWAY_FEE = Decimal("1.055")
VOLATILITY_BUFFER = Decimal("1.15")
NET_RUB_PER_CREDIT = Decimal("0.10")   # V2.1: 10 credits = 1 RUB


def credits_to_rub(credits) -> float:
    """Net RUB value of coins at the canonical rate (10 coins = 1 RUB). The only place that converts coins to RUB for reports."""
    return float(Decimal(str(credits)) * NET_RUB_PER_CREDIT)

# One Telegram Star is worth about 0.013 USD to the seller; its RUB value follows the official CBR USD rate.
STAR_USD = Decimal("0.013")


def star_rub_rate(usd_rub) -> Decimal:
    """RUB per Telegram Star = 0.013 * CBR USD/RUB. The STAR_RUB_RATE env variable is a manual override, honoured only
    when it is explicitly set to a positive number."""
    raw = (os.getenv("STAR_RUB_RATE") or "").strip()
    if raw:
        try:
            value = Decimal(raw)
            if value > 0:
                return value
        except ArithmeticError:
            pass
    return STAR_USD * Decimal(str(usd_rub))


# Target margins per category; every credit price is derived from these on the fly.
MARGINS = {
    "mass_text": Decimal("0.78"),
    "flagship_text": Decimal("0.75"),   # V2.2: ~77% net margin after the 12.5% top-up fees (74% when the whole FX buffer is used)
    "image": Decimal("0.63"),       # locomotive / base images
    "image_pro": Decimal("0.68"),   # flagship pro images
    "image_value": Decimal("0.42"), # flagship image (Nano Banana Pro): gross ~54 % at 1K Kie cost, a 4 pt cushion over margin_watchdog's 50 % floor (0.38 left only 0.6 pt)
    "video": Decimal("0.48"),
    "music": Decimal("0.68"),
    "voice": Decimal("0.68"),
    # VModel.ai: micro-utilities ($0.002-$0.005 per run) keep ~90 % NET margin (watchdog formula: top-up fee 12.5 %), heavier models ~75 %.
    "vmodel_micro": Decimal("0.89"),
    "vmodel_heavy": Decimal("0.73"),
}
# Category minimum charge in credits (mass text 1.00 RUB, flagship text 2.00 RUB). A flagship ANSWER is floored by its length preset instead (LENGTH_MIN).
CATEGORY_MIN = {"mass_text": 10, "flagship_text": 20}
# Flagship answer floor per length preset: Short 2 RUB, Standard 3 RUB, Long 4 RUB.
LENGTH_MIN = {"short": 20, "medium": 30, "long": 40}
# Categories that may only be paid from paid_credits.
PAID_ONLY_CATEGORIES = {"flagship_text", "image", "image_pro", "image_value", "video", "music", "voice", "vmodel_micro", "vmodel_heavy"}
# Any billable operation costs at least one credit (a rounding floor, not a price list).
MIN_CHARGE = 1
# Token volumes used to derive the "from X" start price of a text request.
START_PROMPT_TOKENS = 400
START_COMPLETION_TOKENS = 400


# Graduated margin for expensive per-generation operations: {category: (threshold USD, softer margin above it)}. Only the part of the
# provider cost ABOVE the threshold uses the softer margin, so the price is continuous and strictly increasing in the cost (no cliff: more
# reference photos or a higher tier never cost less). 0.38 keeps the gross margin above margin_watchdog.LOW_MARGIN_PCT (50 %).
TIERS = {
    "video": (Decimal("0.45"), Decimal("0.38")),
    "image": (Decimal("0.10"), Decimal("0.62")),
    "image_pro": (Decimal("0.10"), Decimal("0.62")),
}


def _raw_credits(api_usd, cbr_usd, margin) -> Decimal:
    margin = Decimal(str(margin))
    if not 0 <= margin < 1:
        raise ValueError("margin must be in [0, 1)")
    cost_rub = Decimal(str(api_usd)) * (Decimal(str(cbr_usd)) * SPREAD) * GATEWAY_FEE * VOLATILITY_BUFFER
    return cost_rub / ((1 - margin) * NET_RUB_PER_CREDIT)


def calc_credits(api_usd, cbr_usd, margin) -> int:
    """ROUNDUP((API_USD * (CBR_USD * 1.035) * 1.055 * 1.15) / ((1 - margin) * 0.10)) at ONE flat margin."""
    return math.ceil(_raw_credits(api_usd, cbr_usd, margin))


def graduated_credits(api_usd, cbr_usd, category, margin=None) -> int:
    """calc_credits with the graduated margin of TIERS: the first `threshold` USD at `margin` (default MARGINS[category]), the rest at
    min(margin, softer margin). Rounded up once at the end. Categories without a tier are a plain calc_credits."""
    margin = MARGINS[category] if margin is None else Decimal(str(margin))
    usd = Decimal(str(api_usd))
    tier = TIERS.get(category)
    if tier is None or usd <= tier[0]:
        return calc_credits(usd, cbr_usd, margin)
    threshold, soft = tier
    return math.ceil(_raw_credits(threshold, cbr_usd, margin) + _raw_credits(usd - threshold, cbr_usd, min(margin, soft)))


def text_price(api_usd, cbr_usd, category, length=None) -> int:
    """Credits for a text answer, never below the category minimum (a flagship answer of a known length: never below that length's floor)."""
    floor = LENGTH_MIN.get(length, 0) if category == "flagship_text" else 0
    return max(MIN_CHARGE, CATEGORY_MIN.get(category, 0), floor, calc_credits(api_usd, cbr_usd, MARGINS[category]))


def fixed_price(api_usd, cbr_usd, category) -> int:
    """Exact credits for a per-generation operation (photo, edit, video, music)."""
    return max(MIN_CHARGE, CATEGORY_MIN.get(category, 0), graduated_credits(api_usd, cbr_usd, category))


def price_at_margin(api_usd, cbr_usd, category, margin) -> int:
    """fixed_price with an explicit target margin (price experiments): the same graduated shape, floors and rounding, only the base margin differs."""
    return max(MIN_CHARGE, CATEGORY_MIN.get(category, 0), graduated_credits(api_usd, cbr_usd, category, margin))


def ref_surcharge_usd(per_ref_usd, refs) -> Decimal:
    """Provider fee for reference photos (billed per input image with every output): added to the base USD cost BEFORE the margin
    formula, so the credit price of a request with photos is exactly fixed_price(base + surcharge) — no hidden difference."""
    refs = max(0, int(refs or 0))
    return Decimal(str(per_ref_usd or 0)) * refs


def voice_cost_usd(chars, usd_per_1k) -> Decimal:
    """Provider cost of speech: fal.ai bills text-to-speech per 1000 input characters (pro rata, no rounding up)."""
    chars = int(chars)
    if chars < 0:
        raise ValueError("chars must not be negative")
    return Decimal(str(usd_per_1k)) * chars / 1000


def voice_price(chars, usd_per_1k, cbr_usd) -> int:
    """Exact credits for a voice-over of `chars` characters at the provider's per-1000-characters tariff (voice margin)."""
    return fixed_price(voice_cost_usd(chars, usd_per_1k), cbr_usd, "voice")


def tokens_cost_usd(rates, prompt_tokens, completion_tokens) -> Decimal:
    """rates = (USD per prompt token, USD per completion token)."""
    inp, out = rates
    return Decimal(str(inp)) * int(prompt_tokens) + Decimal(str(out)) * int(completion_tokens)


def start_cost_usd(rates) -> Decimal:
    return tokens_cost_usd(rates, START_PROMPT_TOKENS, START_COMPLETION_TOKENS)


def actual_api_usd(usage, rates) -> Decimal:
    """usage.cost if OpenRouter returned it, else computed from token counts and live rates."""
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    if isinstance(cost, (int, float, str)) and not isinstance(cost, bool):
        try:
            value = Decimal(str(cost))
            if value >= 0:
                return value
        except ArithmeticError:
            pass
    return tokens_cost_usd(rates, usage.get("prompt_tokens") or 0, usage.get("completion_tokens") or 0)


def bonus_risk_usd(bonus_credits, usd_rub) -> Decimal:
    """Worst-case API spend (USD) if every active bonus credit is spent on mass text (the only bonus-eligible
    category): each credit then costs 0.10 RUB x (1 - margin) of API cost, converted back through the reserves."""
    reserves = Decimal(str(usd_rub)) * SPREAD * GATEWAY_FEE * VOLATILITY_BUFFER
    return Decimal(int(bonus_credits)) * NET_RUB_PER_CREDIT * (1 - MARGINS["mass_text"]) / reserves


def api_cost(usage, rates, extra_usd=0):
    """(usd, estimated). A provider-reported usage.cost is an actual cost; without it the cost is an ESTIMATE:
    tokens x the worst-case live rates plus the flat per-request surcharge (e.g. Sonar web search)."""
    usage = usage if isinstance(usage, dict) else {}
    cost = usage.get("cost")
    if isinstance(cost, (int, float, str)) and not isinstance(cost, bool):
        try:
            value = Decimal(str(cost))
            if value >= 0:
                return value, False
        except ArithmeticError:
            pass
    prompt_tokens = usage.get("prompt_tokens") or 0
    hit = usage.get("prompt_cache_hit_tokens") or 0   # DeepSeek direct: automatic prefix cache; billed at a lower, operator-verified rate
    if hit and hit <= prompt_tokens:
        discount = cache_hit_factor()
        inp, out = rates
        return (Decimal(str(inp)) * (prompt_tokens - hit) + Decimal(str(inp)) * hit * discount
                + Decimal(str(out)) * int(usage.get("completion_tokens") or 0) + Decimal(str(extra_usd))), True
    return tokens_cost_usd(rates, prompt_tokens, usage.get("completion_tokens") or 0) + Decimal(str(extra_usd)), True


def cache_hit_factor() -> Decimal:
    """Share of the prompt rate billed for cached prompt tokens when the provider did not report usage.cost. 1 = no discount assumed
    (the safe default: an unverified discount is never used); set PROMPT_CACHE_HIT_FACTOR (e.g. 0.1) only from the provider's price page."""
    try:
        value = Decimal(os.getenv("PROMPT_CACHE_HIT_FACTOR") or "1")
    except ArithmeticError:
        return Decimal(1)
    return value if Decimal(0) < value <= 1 else Decimal(1)


# ---------------------------------------------------------------- answer length modes (browser «Текст» / «Чат»)
# (answer tokens, extra tokens a thinking model may spend on its chain of thought) for «Короткий / Средний / Длинный».
LENGTH_TOKENS = {"short": (600, 800), "medium": (2000, 2500), "long": (5000, 5000)}
LENGTH_STYLE = {   # soft system hint; «Средний» leaves the model's own style alone
    "short": "Отвечай коротко: 1–2 абзаца, без вступлений и лишних деталей.",
    "medium": "",
    "long": "Дай подробный, хорошо структурированный разбор: разделы, списки и таблицы там, где они уместны.",
}


THINK_FACTOR = {"low": 1, "medium": 2, "high": 3}  # chain-of-thought depth: multiples of the light-level thinking allowance


def length_out_tokens(length, thinking=False) -> int:
    """Worst-case completion tokens of an answer length, chain-of-thought included when the model is thinking."""
    answer, think = LENGTH_TOKENS.get(length, LENGTH_TOKENS["medium"])
    return answer + (think * THINK_FACTOR.get(thinking, 1) if thinking else 0)


def length_price(rates, extra_usd, cbr_usd, category, tokens_in, length, thinking=False, share=1) -> int:
    """Credits for `share` (0..1) of the worst-case answer of this length at the model's live rates: input tokens in full,
    output tokens x share, plus flat per-request fees. share=1 is the price ceiling of the length mode."""
    out = math.ceil(length_out_tokens(length, thinking) * Decimal(str(share)))
    return text_price(tokens_cost_usd(rates, tokens_in, out) + Decimal(str(extra_usd)), cbr_usd, category, length if length in LENGTH_TOKENS else "medium")


def credit_coefficient(usd, cbr_usd, category) -> float:
    """Credits per one USD unit before rounding up (linear part of calc_credits) — the browser re-prices a request with it."""
    cost_rub = Decimal(str(usd)) * (Decimal(str(cbr_usd)) * SPREAD) * GATEWAY_FEE * VOLATILITY_BUFFER
    return float(cost_rub / ((1 - MARGINS[category]) * NET_RUB_PER_CREDIT))
