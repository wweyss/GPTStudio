# Маркетинг, балансы, хранение, AI Radar — часть ARCHITECTURE

Индекс: [ARCHITECTURE.md](../../ARCHITECTURE.md)

### Marketing attribution (P0)

`marketing/` is mounted by WebPlatform before the admin catch-all. Admin-gated
`/api/admin/marketing/{campaigns,placements,report,performance}` and CSV reports
use existing admin authorization; public `/r/{placement_id}/{platform}`
redirects use a bounded per-IP limiter. A direct ad visit to `/` or `/studio` (`?utm_source`/`yclid`/`gclid`) is measured by `direct_web` and sent through
`/r/{placement}/web[?to=studio]` back to the same page (allowlist `WEB_DESTINATIONS`, the `#section` is kept by the browser).
`gs_mkt_v` is a first-party secure
HttpOnly 30-day pseudonym; verified account creation/login and verified Telegram
payloads claim immutable touches. Referral rewards are unchanged. Account
aliases follow `users.merged_into`. Marketing reports aggregate authoritative
captured ledger operations and free succeeded jobs; payment counts use unique
charge IDs, not client events. Migration `0040_marketing_p0` adds nullable
settlement paid split/time and separate marketing tables. `MARKETING_ENABLED=0`
disables collection; the startup coverage marker prevents historical zeroes.
See `docs/tasks/MARKETING_ANALYTICS_P0.md` for scope, verification and gaps.

### Балансы провайдеров
`provider_balances.py`: раз в час читает баланс OpenRouter (`/credits`), Kie (`GET /api/v1/chat/credit`, кредиты × $0.005) и DeepSeek (`/user/balance`, только USD); fal, Requesty, ProxyAPI без публичного API — статус `N/A`, без ключа — «нет ключа». Порог: `<PROVIDER>_LOW_BALANCE_USD` > `PROVIDER_LOW_BALANCE_USD` > $10. Ниже порога — Telegram всем `ADMIN_IDS` (`main.start_balance_monitor`), кулдаун 6 ч на провайдера в Redis (`gs:balance_alert:<name>`, SET NX EX; без Redis — в памяти), сброс при возврате выше порога. Админка → «Балансы провайдеров»: `GET /api/admin/provider-balances[?refresh=1]` (admin gate, лимит AbuseGuard, no-store, ручное обновление не чаще раза в 15 с).

### Хранение результатов
`GENERATION_RETENTION_DAYS` (по умолчанию 90) — срок файлов (`ResultStorage.sweep`) и потолок истории (`history_retention`: 1h/24h/7d/30d/90d, миграция `0043_retention_90d`). Работы, опубликованные в Трендах (`trend_status='approved'`), исключены из очистки: файл результата, обложка и копия «До» (`result.before`) остаются (`Database.approved_trend_keys` передаётся в `sweep(keep=…)`; при сбое запроса очистка пропускается), а TTL-скрытие истории их не трогает. Админские карточки (`<root>/site`) постоянные.

### AI Radar (`ai_radar.py`)
`MAX_ALERTS` = 6 уведомлений за цикл опроса (остаток помечается просмотренным), `SEND_DELAY` 1.2 с между отправками в Telegram, `TelegramRetryAfter` — один повтор после паузы (≤ 60 с), записи старше `MAX_AGE_DAYS` = 7 дней помечаются просмотренными без уведомления (без даты — сохраняются); `SEEN_LIMIT` 3000. Один и тот же релиз из разных источников не дублируется 48 ч (`DEDUP_WINDOW`): `model_mentions` сводит «claude-sonnet-5-6» и «Sonnet 5.6» к одному ключу семейство/версия/вариант, отметки — в `announced` файла состояния; версия без номера не дедуплицируется. Уведомление — Telegram HTML с одним копируемым шаблоном поста в `<code>`, автопубликации нет.


### Прод: проверка прокси и вебхука (только чтение)
Сервер: Nginx → `127.0.0.1:8080` → контейнер `gptstudio_bot` (сеть `gptstudio_app_net`, шлюз `172.18.0.1`). Проверено 2027-01-02: Nginx ставит `proxy_set_header X-Real-IP $remote_addr;`, порт слушается только на loopback, `TRUSTED_PROXY_IPS=127.0.0.1,::1,172.16.0.0/12` (покрывает шлюзы docker). `YOOKASSA_VERIFY_IP` не задан: allowlist источников ЮKassa выключен, подлинность держится на перечитывании платежа через API.
```bash
sudo nginx -T 2>/dev/null | grep -n -E "X-Real-IP|X-Forwarded-For|proxy_pass"
sudo ss -ltnp | grep -E ":8080\b"
docker exec gptstudio_bot printenv | grep -E "^(TRUSTED_PROXY_IPS|YOOKASSA_VERIFY_IP)="
docker inspect gptstudio_bot --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{$v.Gateway}}{{"\n"}}{{end}}'
```
