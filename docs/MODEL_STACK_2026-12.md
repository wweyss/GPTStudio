# Модели и цены: стек 2026-12-15

Сверено с живым каталогом OpenRouter (`/api/v1/models`, `/images/models`, `/videos/models`) и страницами моделей fal.ai. Цена в монетках
считается только формулой `pricing.py` (курс ЦБ × 1.035 × 1.055 × 1.15 / ((1 − маржа) × 0.10)); числа ниже — при курсе 83.48 ₽/$ и
должны сверяться с реальными счетами провайдеров.

| Ключ | ID API | Провайдер | Себестоимость | Монет |
|---|---|---|---|---|
| `flux31` FLUX 3.1 | `blackforestlabs/flux-3.1/text-to-image` (+ `/edit-image`) | fal.ai | $0.03 / изображение 1K | 20 |
| `flux31_fast` FLUX 3.1 Fast | `blackforestlabs/flux-3.1/fast/text-to-image` (+ `/fast/edit-image`) | fal.ai | $0.015 / изображение 1K | 10 |
| `seedream55` Seedream 5.5 | `bytedance/seedream/v5.5/text-to-image` | fal.ai | $0.03 до 2 601 123 px (запрашиваем ~1.5 Мп) | 20 |
| `kling_image` Kling Image O3 | `fal-ai/kling-image/o3/text-to-image` (+ `/image-to-image`) | fal.ai | $0.028 / изображение 1K–2K | 19 |
| `seedance_flash` Seedance 2.5 Flash | `bytedance/seedance-2.5-flash` | OpenRouter | $0.000007 / токен видео, 480p × 5 с ≈ $0.336 (в каталоге $0.34) | 138 |
| `wan3` Wan 3.0 | `alibaba/wan-3.0` | OpenRouter | $0.05 / с (480p) × 5 с | 101 |
| `voice_tts` Озвучка текста | `fal-ai/elevenlabs/tts/multilingual-v2` | fal.ai | $0.10 / 1000 символов | 53 за 1000, 6 за 100 |
| `voice_clone` Клонирование голоса | `fal-ai/chatterbox/text-to-speech/multilingual` | fal.ai | $0.025 / 1000 символов, до 300 символов | 4 за 300 |

Проверены без изменений: Nano Banana (`google/gemini-nano-banana-3`, `google/gemini-3-pro-image-preview`, `google/gemini-2.5-flash-image`,
`google/gemini-3.1-flash-lite-image`), Seedream 5.0 (`bytedance-seed/seedream-5-0-flash`), Seedance 2.5 (`bytedance/seedance-2.5`),
HappyWan (`alibaba/happywan`). Claude Sonnet 4.6 убран, слот `claude` ведёт на `sonnet55` (`anthropic/claude-sonnet-5.6`, $2 / $10 за 1M токенов).

## Улучшатор промптов

Цена не зашита. Раз в сутки (`enhance_pricing.py`) из прайс-листа OpenRouter берётся:

* «Быстро» — самая дешёвая по живому тарифу модель из `FAST_CANDIDATES` (DeepSeek V4.1 Flash / V4, Claude Haiku 5.5, Gemini 2.5 Flash Lite /
  3.1 Flash Lite, GPT-4o mini) для типового объёма 300 + 250 токенов;
* «Креативно» — `anthropic/claude-sonnet-5.6`.

Модель и цена сохраняются в `openrouter_price_cache`; запрос улучшения уходит именно в сохранённую модель, цена приходит на фронтенд в
`/api/auth/me` → `enhance_prices`. На 2026-12-15: «Быстро» = `deepseek/deepseek-v4.1-flash-1214` → 1 монета, «Креативно» = Sonnet 5.6 → 3 монеты.

## Голос

* Цена считается на сервере по числу символов (`pricing.voice_price`, категория `voice`, маржа 60 %, только основной баланс); экран получает её из
  `GET /api/voice/quote?model=…&chars=…`, а при запуске сервер считает и резервирует её заново.
* Диктор: 8 голосов ElevenLabs (allowlist `models_catalog.VOICES`), язык `ru`, до 2000 символов. Клонирование: образец MP3/WAV 16 КБ – 5 МБ
  (WAV 5–60 с), передаётся data-URI, удаляется после задания; до 300 символов за запрос (лимит модели).
* Результат (mp3 / wav) сохраняется в приватное хранилище и показывается в «Библиотеке» (фильтр «Голос»), скачивание — штатное.
* Без `FAL_KEY` раздел недоступен (`503`), резерв не создаётся.
