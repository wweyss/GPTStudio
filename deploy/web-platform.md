# Web platform rollout (Sprint 6) — checklist

Nothing here is deployed automatically. Merge and production rollout need the owner's approval.

1. **Backup first**: `pg_dump` the production database before migration `0008_web_platform`.
2. **Migration** (`python deploy_db.py migrate`, migrator role): additive only — `users.telegram_id` (backfilled with
   `user_id`), `users.display_name`, `web_account_seq` (starts at 5·10^15, above every Telegram id), tables
   `auth_identities`, `web_sessions`, `auth_challenges`, `generation_jobs`. Re-running is a no-op (Alembic revision).
   The migration also grants the app role `gptstudio_app` (when it exists) SELECT/INSERT/UPDATE (+DELETE on sessions and
   challenges only). The app role gets **no** DELETE/TRUNCATE on `ledger`, `auth_identities`, `generation_jobs`.
   `python deploy_db.py app-check` verifies this under the application role.
3. **Rollback**: the schema is additive, so the previous image keeps working only if its strict schema check is relaxed;
   the supported rollback is "restore the backup". Downgrades are disabled on purpose.
4. **Env** (see `.env.example`): leave `WEB_PLATFORM_ENABLED=0` until Nginx and secrets are ready. Email needs
   `WEB_SESSION_SECRET`, `EMAIL_OTP_SECRET` (>= 32 chars) and SMTP; Yandex needs the three `YANDEX_*` values.
5. **Nginx**: proxy `/`, `/studio` (`/app` redirects to it), `/miniapp`, `/api/` to `127.0.0.1:8080`; do not log query strings of `/api/auth/yandex/callback`
   and of `/?tok=`/`data=`/`sig=`; keep `client_max_body_size 60m` (reference clips up to 50 MB; the app limits other uploads to 25 MB itself); send `X-Real-IP $remote_addr` (rate limits use it) and set `TRUSTED_PROXY_IPS=127.0.0.1,::1,172.16.0.0/12` when the bot runs in Docker behind host Nginx (the header is ignored from any other peer). In the YooKassa dashboard also subscribe the webhook to `refund.succeeded`.
6. **Telegram**: BotFather menu URL may stay `https://gptstudioai.ru` (landing redirects launches that carry
   `tgWebApp*` in the fragment) — safer is to set it to `https://gptstudioai.ru/miniapp`.
7. **Linking conflict**: when a Telegram id already owns another account, `link_telegram` returns `conflict` and changes nothing.
   `merge_empty_web_account` merges automatically ONLY a web account with nothing to lose (zero main / bonus / expiring balances,
   no open reservation, no unsettled job, no fresh unfinished payment intent, no clashing request ids or identity providers); in one
   transaction (wallet rows `FOR UPDATE`, lower id first) it moves sign-in identities, generations, saved prompts and payment intents to the
   Telegram account and sets `users.merged_into`. Ledger rows and chat dialogs stay under the old id (audit). Any other case is a
   manual, audited operation: stop both accounts' activity, copy balances with ledger entries naming both ids, re-point history, revoke sessions.
8. **Storage**: `GENERATION_STORAGE_PATH` must be a private volume owned by the bot user (mode 0700), included in backups.
