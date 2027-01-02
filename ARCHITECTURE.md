# ARCHITECTURE.md — GPT Studio

## Карта частей (читать только нужную)
| Файл | О чём |
|---|---|
| [docs/arch/billing.md](docs/arch/billing.md) | Биллинг, платежи, чеки, пробы |
| [docs/arch/providers.md](docs/arch/providers.md) | Провайдеры, маршрутизация, цены, каталог |
| [docs/arch/music.md](docs/arch/music.md) | Музыка и голос |
| [docs/arch/studio.md](docs/arch/studio.md) | Студия: композер, видео, проекты, тренды, тема |
| [docs/arch/reels.md](docs/arch/reels.md) | Рилсы и фильмы |
| [docs/arch/support.md](docs/arch/support.md) | Поддержка и чат поддержки |
| [docs/arch/ops.md](docs/arch/ops.md) | Маркетинг, балансы, хранение, AI Radar |


Кратко о том, как устроен код. Цены и политика — в docs/, здесь не дублируются.

## 1. Репозиторий и синхронизация
- **Процесс**: `main.py` (aiogram-бот + провайдерный backend) поднимает aiohttp-сервер `mini_app.py` (:8080 за Nginx), который отдаёт страницы и подключает веб-API.
- **Веб-API**: `web_platform.py` (публичное API сайта, каталог, чат), `web_auth.py` (сессии, identities), `web_jobs.py` (генерации), `web_admin.py` (`/api/admin/*`, права по `ADMIN_IDS` на сервере), `web_storage.py` (приватные файлы).
- **Каталог и цены**: `models_catalog.py` (ключ → spec, `fallback_usd`), `pricing.py` (формулы), `provider_prices.py` (живые тарифы + DB-настройки), `provider_routing.py` (порядок и fallback).
- **Провайдеры**: `provider_registry.py` (шесть провайдеров: openrouter, deepseek, requesty, proxyapi, kie, fal; нет ключа — звено выпадает из цепочек), `ai_provider.py` (OpenRouter и прямые OpenAI-совместимые звенья, общий proxy Xray, `AIError/TransientError/UnknownOutcome`), `fal_client.py`, `kie_client.py`, `music_provider.py` (Suno/голос).
- **Деньги/БД**: `database.py` (класс `Database`), `payments.py`, `payment_gateways.py`, `anti_abuse.py`, `moderation.py`. Миграции — `migrations/` (Alembic).
- **Страницы** (`mini_app.py`): `landing.html` — публичная; `app.html` — веб-студия, канонический URL `/studio` (`/app` отдаёт 301 с сохранением query; статические серверы `tests/qa/*` должны отображать `/studio` → `app.html`) (SPA, `admin_panel.js` — админка внутри неё); `index.html` — Telegram Mini App.
- **Зеркало**: `index.html` ≡ `docs/index.html` (GitHub Pages, запасной вариант через `sendData`) — проверять `cmp`. `app.html` и `landing.html` не зеркалятся. Статика: `themes.css`, `docs/gs-*.js`, `docs/gs-music.css`, `static/`, `assets/` (явный allowlist `STATIC_FILES` в `mini_app.py`).

- **Бренд**: исходный прозрачный SVG — `brand/gptstudio-logo.svg` (публичный `/gptstudio-logo.svg`). `python scripts/sync_gptstudio_logo.py` синхронизирует встроенные SVG с отдельными ID для шапки и сайдбара, favicon и зеркала Mini App (`docs/index.html`, `docs/themes.css`, `docs/favicon.svg`). Три цветовых стопа используют существующие `--ac-hi/mid/lo`. `social-preview-v3.jpg` — утверждённое статичное изображение для OG/Twitter и аватарки Telegram; прежний URL v2 оставлен доступным. `brand_assets.sync_bot_avatar` при запуске в фоновой задаче меняет фотографию именно подключённого бота один раз на SHA-256 изображения (ключ `brand_avatar_sha256:<bot_id>` в существующей `app_settings`); при ошибке не блокирует polling, повторяет при следующем запуске. Настройки тем отдельных пользователей не меняют общую аватарку Telegram.

## 5. Справочник
- DESIGN.md — токены, компоненты, адаптив (читать перед любым UI); области — `docs/design/*.md`.
- `docs/TOKENOMICS_V2.md` — базовая финансовая политика и маржи.
- `docs/PROVIDER_COSTS.md` — сверка себестоимости Kie / OpenRouter / fal.
- `docs/MODEL_STACK_2026-12.md` — актуальные модели, ID API и цены.
- `docs/tasks/` — ТЗ; читать только нужное. Правила процесса — `AGENTS.md`.
