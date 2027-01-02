# DESIGN.md — GPT Studio

Dark, warm-copper, glassmorphism UI. Source of truth: `app.html`, `index.html` (= `docs/index.html`), `landing.html`, `admin_panel.js`, `themes.css`. Reuse what exists; do not invent new styles.

## 1. Color Palette & Tokens

Base `:root` (app.html / landing.html):

| Token | Value | Use |
|---|---|---|
| `--bg` | `#0b0d10` | page background |
| `--panel` | `#151518` (landing `#141416`) | cards, dialogs, sidebar |
| `--line` | `#26262a` | all borders/dividers |
| `--text` | `#f4efe9` | primary text |
| `--muted` | `#a39a90` | secondary text, hints |
| `--copper` / `--copper2` | `#ff923f` / `#ffb87f` | brand accent / accent text, hover |
| `--ac` / `--cu` | `245,158,11` / `255,146,63` | RGB triplets for `rgba(var(--ac),.35)` |
| `--ac-hi` `--ac-mid` `--ac-lo` | `#FBBF24` `#F59E0B` `#EA580C` | accent gradient stops |
| `--on-ac` | `#1a0f05` | text on accent fills |
| `--ga` `--gb` `--gc` | `#FFB020` `#F59E0B` `#FF6A00` | primary-button gradient |
| `--hdr` | `rgba(11,11,13,.78)` | sticky header |
| `--glass` / `--glass-line` | `rgba(14,15,20,.96)` / `rgba(255,255,255,.14)` | themes.css glass surfaces |
| `--side` / `--side-c` | `256px` / `68px` | sidebar width / collapsed |
| `--motion-fast/normal/slow` | `150ms / 240ms / 450ms` | durations |
| `--ease-premium` | `cubic-bezier(.22,1,.36,1)` | easing |

Themes (`themes.css`): `html[data-theme=indigo|burgundy|emerald|sapphire|ruby|orchid|platinum|titanium|crimson|aqua|amethyst]` override `--bg --panel --panel-hi --line --text --muted --copper(2) --ac --ac-hi(-rgb) --ac-mid --ac-lo --cu --on-ac --ga/gb/gc --glow --aur`. Never hardcode accent hex; use tokens so every theme works. Status colors: error `#ff8a80`, ok `#2fd47a`, warn `#ff9f3c`, star `#F5B301`.

## 2. Glassmorphism & Elevation

- Glass dialog: `rgba(14,16,22,.88)` + `blur(28px) saturate(160%)` + `1px solid rgba(255,255,255,.12)`; backdrop `rgba(0,0,0,.5)` + `blur(4px)`.
- Glass chips/buttons: `rgba(255,255,255,.04–.06)` + `blur(12–14px)` + border `rgba(255,255,255,.1–.14)` + `inset 0 1px 0 rgba(255,255,255,.08)`.
- Hero cards (`.vcard`): `linear-gradient(160deg,rgba(255,255,255,.08),rgba(255,255,255,.02))`, `blur(18px)`, shadow `0 18px 50px rgba(0,0,0,.32)`.
- Accent panels (`.pbox`, `.cbox`): `linear-gradient(160deg,#1a140d,#100d09)`, border `rgba(var(--ac),.35)`.
- Admin tables: wrapper `rgba(11,17,29,.86)`, `blur(14px)`, border `rgba(255,255,255,.08)`, radius `18px`.
- Popovers: shadow `0 14px 34px rgba(0,0,0,.5)`; header `blur(12–14px)`. Heavy blur is dropped under `.gs-lite`. On iOS and screens ≤768px (`html.gs-flat`, rules at the end of `themes.css`) there is no `backdrop-filter` at all: floating surfaces get a 96% `--panel` fill, the studio wall is not blurred, and at most two card videos play.

## 3. Typography & Sizing

- Studio: `--font` = `"Roboto",system-ui,-apple-system,"Segoe UI",Arial,sans-serif` (dyslexia variant `"Andika"`); code uses `--mono`. Landing: `system-ui,-apple-system,"Segoe UI",Roboto,sans-serif`, body `16px/1.55`.
- Hierarchy: dialog `h2` 21–22px; card title 19px; body 14.5–16px; descriptions/inputs/table cells **14px**; hints/specs 13px; pills/captions 12px.
- Minimum readable: 12px for secondary text; badges 9–11px only for tiny icon-badges (`NEW`, `.soon`). Admin table cells and controls ≥14px (buttons inside may be 13px).
- Weights: 600 buttons/prices, 700 avatars/badges, 800 micro-badges. `font-variant-numeric:tabular-nums` for times/prices.

## 4. Shape, Radius & Components

- Radii: input/button `10–12px`; small card `14px`; card `16px` (landing `20px`); panels `18–20px`; hero card `24px`; pills/chips/badges `999px`; avatars/round buttons `50%`; micro-badge `6px`.
- Buttons: `.btn` (border `--line`, bg `--panel`, 10px); `.btn.main` (`linear-gradient(135deg,var(--copper),var(--copper2))`, `--on-ac`, no border); `.abtn` auth button 46px min height; icon buttons `.ib`/`.cbtn` round 32–36px.
- Modals: **always** `<dialog class="mdlg glassdlg">` — `width:min(460px,94vw)`, radius `24px`, `h2` 21px, close `.cbtn` 32px round, CTA `.btn.main` (radius 14px, 16px/700). Base `dialog`: radius 18px, padding 24px, anim `dlg .22s`.
- Pills/badges: `.cat`, `.st`, `.tag`, `.chips button`, `.mb` — `border:1px solid var(--line)`, radius 999px, padding `2–7px 9–14px`. Segmented `.vseg` with `.on` gradient.
- Audio: `.gplayer` bar (radius 14px, `rgba(255,255,255,.05)`, border `rgba(255,255,255,.1)`, 48px cover grid); `.gplate` global pill (`rgba(18,18,20,.7)`, blur 14px); native `audio{height:36–40px;color-scheme:dark;accent-color:var(--copper)}`.
- Cards: `.card` = `1px solid var(--line)` + radius + `--panel` + padding 18px (landing 26px).
- Сайдбар (desktop): рейка 64 px, подписи `.lb` схлопываются в `max-width:0` + `overflow:hidden`, у ссылок в рейке `gap:0` — ничего не выходит за стеклянную панель. Мини-плеер `.gplayer`: свёрнутый — обложка 40 px, × `.gp-x`; появление/скрытие — `.off` (opacity + max-height), не `hidden`.
- Публичная страница шеринга `/s/{code}`: токены `:root` (`--bg --panel --text --muted --copper(2) --ac --on-ac`), glass-карточка radius 24px, CTA как `.btn.main`, блок текста для музыки.
- **Фокус (a11y)**: сырой белый прямоугольник браузера (`outline` по умолчанию) нигде не показываем — ни на `<summary>` (FAQ), ни на `button/a/input/textarea/[tabindex]`. Глобально `:focus{outline:none}`, при клике ничего; для клавиатуры `:focus-visible{outline:none;box-shadow:0 0 0 2px rgba(var(--ac),.5)}` (токен `--ac`, работает во всех темах). Белые `outline:#fff` запрещены; точечные кольца `2px solid var(--copper2)` допустимы.
- **Мобильные поповеры (≤640px)**: всплывашки шапки (тема `.tqp`, баланс `.bpop`, профиль `.ppop`) якорятся к шапке, а не к кнопке: предки (`.acct`, `.acc-bal`, `.balwrap`, `.tq`) — `position:static`, поповер `position:absolute; top:64px; left/right:12px` (тема — `right:12px`, `max-width:calc(100vw - 24px)`). Не `position:fixed` внутри предка с `transform/filter/backdrop-filter`: он станет контейнером и расширит страницу. Открытый поповер скрывает остальные через `header:has(...)`. Проверка Playwright на 320/390 px: `scrollWidth == innerWidth`, края поповеров в пределах 12..(vw−12).
- **Окна со скроллом**: `dialog` с длинным содержимым (пополнение `.topupdlg`) — `overflow:hidden`, `display:flex; flex-direction:column`, `max-height:min(92vh,92dvh,880px)`; прокручивается только тело (`header ~ *`: `overflow-y:auto; overflow-x:hidden; min-width:0; overscroll-behavior:contain`) с полосой 6px (`margin:4px 0` у трека), а не само окно: полоса не лежит на скруглённом крае, горизонтального скролла нет. Раскрывающиеся списки меню на телефоне — `max-height`/`opacity` на `--motion-*`, не `display:none`; кнопка меню — `☰` 36×36 без текста. Поле ввода композера: скролла нет, пока текст помещается (`overflow-y:hidden`, `auto` только на лимите 180px).
- **Forbidden:** sharp-cornered/unstyled native dialogs; a bordered card nested inside a bordered card (double borders — use background tint or divider instead); one-off colors/radii.

## 5. Layout & Responsive Rules

- Desktop (≥900px): fixed sidebar `--side` 256px (collapsible to 68px), `main` offset by it, 72px fixed top bar, studio grid `minmax(340px,400px) 1fr`.
- Mobile (<900px): sidebar becomes off-canvas drawer (`body.drawer`, backdrop `rgba(0,0,0,.55)`), ☰ button, single-column cards, 16px side gutters, no horizontal scroll. Overlays/pickers on phones open as bottom sheets, full-width, top radius ≥18px.
- Breakpoints in use: 520/560, 640, 700, 860, 899/900, 1100px. Landing nav collapses at 900px.
- Touch targets ≥36px (primary 44–46px). Respect `prefers-reduced-motion` and `@media (hover:hover)` for hover effects.
- **Rule:** reuse existing CSS variables and component classes. New UI needs a class in the stylesheet using tokens above; no ad-hoc inline `style`, hardcoded accent colors, or new radius/blur values. Keep `index.html` and `docs/index.html` identical.
### Слои (z-index, `app.html`)


| Слой | z-index |
|---|---|
| Композер `.ucomposer` (studiomode) / `:focus-within` / открытый пикер (`:has(.mpick.open, .pp2.open)`, выше `aside.chatpanel` 25) | 8 / 70 / 70 |
| Сайдбар `aside` | 25 |
| Шапка `.top` | 30 (`.edge` на мобильном 31) |
| `.chatpanel` (мобильный slide-over), `.selbar` | 60, 90 |
| `.tour` | 3000 |
| Чат поддержки: `.sw-fab` (лендинг, правый нижний угол; выше баннера cookies `.ckn` (60) на ≤560px через `.ckn:not([hidden])~.sw-fab`) / панель `.sw-panel` (лендинг `--sw-z` 61, студия 75 — выше `.ucomposer:focus-within` 70, ниже `.selbar` 90) | 60 / 61 · 75 |
| `#ny-snow-canvas` | 9999 |
| `.litebar` | 10000 |
| Портал «Вселенной идей» `.universe-portal-overlay` | 99999 |

Лайтбокс `dialog.lib-dlg` и модалки — нативный top layer (`showModal`), z-index не нужен. Boot veil и `.gspane` на `main` отсутствуют: при появлении добавить в таблицу. Новый слой — по этой шкале, без произвольных значений.
- **Shift-выделение (все страницы, включая Mini App)**: `html,body{user-select:none}`, текст включается только для пузырей чата, `pre/code`, `input/textarea/[contenteditable=true]`; `*:focus:not(:focus-visible){outline:none!important}`; `mousedown` (capture) вне текстовых зон сбрасывает `getSelection()`, чтобы поздний `Shift` не подсвечивал контейнеры.

## 6. Дополнения по областям (читать только нужную при UI-задаче)


| Файл | О чём |
|---|---|
| [docs/design/studio.md](docs/design/studio.md) | Студия: композер, витрины, видео, лайтбокс, проекты, роли, панель чатов, генерации |
| [docs/design/music-reels.md](docs/design/music-reels.md) | Музыка и голос (`gs-music.css`), рилсы, 2D-тренды, «До / После» |
| [docs/design/ideas-landing.md](docs/design/ideas-landing.md) | «Вселенная идей», портал и варп, лендинг |
| [docs/design/admin-support.md](docs/design/admin-support.md) | Админка (цены, провайдеры, балансы), чат поддержки, карточки поддержки |
