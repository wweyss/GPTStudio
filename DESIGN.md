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
- Музыка → Suno «Свой вокал» (`.mcover`): галочка + блок загрузки на существующих `.uup.uwide.vsamp` / `.uadd` / `.vsinfo` / `.cbtn`; без новых радиусов и цветов, чекбокс `accent-color:var(--copper)`.
- Строка цены ответа в чате: «Стоимость ответа: ~X–Y 🪙 · макс. резерв Z 🪙 (неиспользованное вернётся)» — `.uenh`, число — `tabular-nums`.
- Карточки поддержки (`.sup .scard`): кнопка `a.btn` — `inline-flex`, min-height 40px, нижний отступ 14px, чтобы не слипаться со следующим абзацем.
- Музыка и голос (`docs/gs-music.css`, общий для app и лендинга): **2.5D-сцена** `.gm-stage > .gm-track > .gm-slot` — `scroll-snap` + только `transform:scale()`/`opacity` (активный `.d0` 1/1, соседний `.d1` .9/.72, остальные .82/.45, без `perspective`, на `.gs-lite` блюр снят). Карточка Player `.gm-pc` (glass `rgba(14,16,22,.88)` + blur 28px, radius 24px); ≡ переключает её содержимое в `.gm-list` с тёмным фоном `rgba(12,13,18,.86)`. Карточки режимов — существующий `.vcard` (+`.gm-mode`), чарт — `.gm-tc`. Иконки плеера — только монохромные inline-SVG `GSMusic.icon` (`currentColor`; кнопка play — `--ac-hi→--ac-mid`, ползунок — `--copper`), заглушки обложек — `.gm-g0…4` на токенах; эмодзи и случайные HSL-градиенты запрещены.
- **Track Overlay**: `dialog.mdlg.glassdlg.gm-dlg` (обложка, управление, текст, действия `.btn`/`.btn.main`); открывается кликом по обложке любого плеера.
- Сайдбар (desktop): рейка 64 px, подписи `.lb` схлопываются в `max-width:0` + `overflow:hidden`, у ссылок в рейке `gap:0` — ничего не выходит за стеклянную панель. Мини-плеер `.gplayer`: свёрнутый — обложка 40 px, × `.gp-x`; появление/скрытие — `.off` (opacity + max-height), не `hidden`.
- Композер `.ucomp`: нижний padding 8px (mobile — 6px), `.ucomp-bar` `margin-top:6px; min-height:34px` — панель пилюль прижата к нижней границе.
- Публичная страница шеринга `/s/{code}`: токены `:root` (`--bg --panel --text --muted --copper(2) --ac --on-ac`), glass-карточка radius 24px, CTA как `.btn.main`, блок текста для музыки.
- **Витрина «Стили / Сценарии»** (Studio, `images` и `editor`): `section.ushow` над `.ucomp` — стекло `rgba(18,19,22,.82)` + blur 18px, radius 18px, высота ≤ 136px, `.ushow-track` со `scroll-snap`, карточки `.ushow-c` (radius 14px, миниатюра `.ushow-i` 64px / 56px на мобильном; `.sel` — `rgba(var(--cu),.16)`), лента открыта по умолчанию, пилюля-переключатель сворачивает/раскрывает её «Стили» / «Сценарии» (`.ustog.ushow-tg`) в `.ucomp-bar` (один контрол на режим, поповера «Стили» нет); повторный клик по выбранной карточке снимает сценарий. На `.gs-lite` блюр снят, `prefers-reduced-motion` отключает переход. Выбранный стиль/сценарий — стеклянная пилюля `.ushow-chip` «Стили: <название> ×» в `.ucomp` над полем ввода (один тап по пилюле снимает выбор). Без inline-стилей и новых цветов.
- Админка, цены и провайдеры: строка модели — название, `Модель: <slug>`, кнопка `.btn.sm.admchain` «Цепочка: A → B → C»; шапка — `.admprov` с пилюлями `.tag` (● ключ задан / ○ нет) и строка «Сработал fallback: N за 24 ч».
- **Фокус (a11y)**: сырой белый прямоугольник браузера (`outline` по умолчанию) нигде не показываем — ни на `<summary>` (FAQ), ни на `button/a/input/textarea/[tabindex]`. Глобально `:focus{outline:none}`, при клике ничего; для клавиатуры `:focus-visible{outline:none;box-shadow:0 0 0 2px rgba(var(--ac),.5)}` (токен `--ac`, работает во всех темах). Белые `outline:#fff` запрещены; точечные кольца `2px solid var(--copper2)` допустимы.
- **Черновики** (Студия, `images` и `video`): отдельной пилюли нет — один контрол вместе с шаблонами. Кнопка-закладка у поля открывает «Мои шаблоны», внутри `.btn.sm.tpl-drafts` «Черновики: запрос с фото и настройками →» открывает окно `dialog.mdlg.glassdlg.draftdlg`: h2, `.cbtn` закрытия, счётчик `.draftcnt` «N из 10», строки `.draftrow` (`.draftopen` + `.cbtn` удаления), CTA `.btn.main` «Сохранить текущий запрос». Mini App использует прежний диалог.
- **Таймлайн сцен**: ползунок `.tl-scrub` стоит в `.tl-nle` под линейкой секунд и показывается только когда у выбранной сцены есть готовый клип; в мониторе `.tl-mon` его нет.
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

## 6. Studio & Library: дополнения
- **Lightbox библиотеки** `dialog.lib-dlg`: две колонки (медиа / детали и действия), зум `1x–4x` колесом мыши и pinch; на мобильном — одна колонка.
- **«Как считается стоимость» (`ⓘ`)**: модалка `.pinfo-dlg` с живой разбивкой цены; цвет «ок/выгода» — токен `--ok` (`--ok-rgb`), не хардкод.
- **Шапка**: единая правая капсула (аккаунт, баланс, тема) вместо россыпи кнопок.
- **Витрины `Стили` / `Сценарии`** (пилюля «Стили» остаётся в композере как переключатель витрины): сворачиваются/раскрываются одной пилюлей-переключателем `.ustog.ushow-tg` в `.ucomp-bar` (рядом с `+`; по одному контролу на режим), лента `.ushow` плавно схлопывается (`.off`: max-height/opacity/transform), дорожка листается колесом мыши (`deltaY → scrollLeft`).
- **Анимации студии**: карточка `.uwel` и пилюли фона `.ubgseg` появляются через `--motion-*` + `--ease-premium`; композер (`.studio-compose-fold`) при прокрутке вниз плавно уезжает в язычок `.studio-compose-tab` и возвращается при прокрутке вверх/клике, оставаясь выше медиа-сцены (`z-index`). `prefers-reduced-motion` отключает переходы.
- **Тренды**: колонки бесконечной ленты зациклены и движутся с разной скоростью.
- **Референс стиля**: окно предложения в тренды `dialog.mdlg.glassdlg.srefdlg` при 2+ входных фото — сетка `.sref-grid` кнопок `.sref` (`aria-pressed`, выбранная — `--copper` + `rgba(var(--ac),.35)`) и карточка «Без фото-референса» (`.sref.none`); ничего не выбрано заранее, CTA `.btn.main` неактивна до выбора. В просмотре тренда — `.tlb-sref` (миниатюра 56px + «Референс стиля»).
- **Роли чата**: пункт «Роли» под «Новый чат» (`.cdrolesb`, в рейке — `railAction`), диалог `dialog.mdlg.glassdlg.roledlg` (`.roleitem`, `.rolehead`, `.roleform`), на пустом чате сетка `.rolegrid` из `.ibtn` (10 готовых + «+ Своя роль»), активная роль — одна пилюля `.rolepill` «Роль: X ×» в `.ucomp-bar` (без дублей). Цвета и радиусы — токены.

- **Видео-композер**: в `.ucomp-bar` рядом — «Формат» (`Авто / 16:9 / 9:16 / 1:1`, при стартовом кадре «По кадру»), «Длительность», «Качество» (`480p … 4K`, только у моделей с несколькими качествами) и пилюля звука `.ibtn` («🔊 Со звуком» / «🔇 Без звука»); у моделей без переключателя звука она статусная (`.astat`, без hover-акцента), у PixVerse V7 — кнопка. Без новых цветов и inline-стилей.

- **Плитки `.vslots` видео**: свёрнуты, пока не нажат `+` (или не прикреплён файл); показывают только слоты из `inputs` модели — «Первый кадр», «Последний кадр», «Референс-картинка», «Референс-видео», «Референс-аудио» (`.vtile` 72px, монохромные inline-SVG, `×` у каждой, у видео/аудио — длительность). Кадры и референсы взаимоисключающие, аудио — после картинки/видео; несовместимые вложения откладываются при смене модели и возвращаются при возврате к совместимой.
- **Карточка `.uwel`, пилюля `.ureopen`, панель `.ustop`/`.ubgseg` (канон, не дублировать правила)**: скрытие — только атрибут `hidden` + единственное правило `.uwel[hidden],.ureopen[hidden],.ustop[hidden]{display:none!important}`; состояние переключает одна функция `sync()` в `app.html` (`box.hidden`, `bar.hidden`, `reopen.hidden`, `show-job`). Появление — `uwelin` (`--motion-slow`/`--motion-normal` + `--ease-premium`), сдвиг `.ureopen` — `transition: left/top` на тех же токенах. Новые `display:none`/`!important` для этих элементов не добавлять — править канонические правила.
- **Лайтбокс `lib-dlg`** (Библиотека и результат в Студии): `min(96vw,1520px)` × `min(92vh,960px)`, боковая колонка 340px; `‹ ›` (`.lnav`) — полноростовые матовые зоны 56px (40px на мобильном); переключение работ — `swap(n)` без пересоздания диалога. Результат в Студии (`.cvframe`, клик по картинке или «Открыть крупно») открывает тот же `openLightbox`. Корзина: миниатюра `.ltrash-th`.

- **«Вселенная идей»** (бывш. «Тренды», только пользовательские строки; API и таблицы не менялись): на `landing.html` заголовок `.unihead` над стеной — h2, подзаголовок `.lead` и главная CTA `.btn.main.unijump` «Прыгнуть во вселенную идей →». При скролле `.uniscene` (`perspective`) выводит стену из глубины через `--uni` (только `translate3d` + `opacity`, rAF, затем `.done` снимает transform). Переход в `/studio` (CTA, «Применить со своим фото», «Повторить генерацию») — `warpTo()`: `body.warping` + оверлей `.uniwarp` (`scale`/`opacity`, ~1.1 с). На ≤768px глубина меньше, CTA на всю ширину; `prefers-reduced-motion` — без анимации.

- **Варп «Вселенной идей» (доп.)**: `warpReset()` вызывается на `pagehide`/`pageshow`/`visibilitychange`: отменяет rAF, снимает `warping` и удаляет оверлей, чтобы после «Назад» (bfcache) не оставалось белой пелены. CTA «Прыгнуть…» доступна гостям без входа.
- **Админка, балансы провайдеров**: вкладка «Балансы провайдеров» — `.card.admch` с таблицей (провайдер / баланс / порог / статус), статус — пилюля `.tag` (OK / Низкий / N/A), кнопка `.btn.sm` «Обновить сейчас».
- **«Вселенная идей»**: стена полноширинная (`100vw`), без scroll-анимации и без фона у заголовка; остаётся только переход-варп ~1.0 с по клику (CTA и действия в лайтбоксе). Свёрнутая `aside.chatpanel` скрыта полностью (`width:0`, `opacity:0`, `pointer-events:none`; на мобильном уезжает за экран), кнопка «Мои чаты» в `.uhead` и `×` `.cpx` внутри панели всегда доступны.
- **Панель чатов**: «+ Новый чат», «Роли», поиск и «Мои чаты» больше не живут в глобальном `#side`, а находятся в `aside.chatpanel#side-chats` внутри вида чата (вторая колонка `.ustage.chatgrid.hasp`, 280px; кнопка `.hbchats` «🗂 Мои чаты» в `.uhead` сворачивает её, `.chatp-off`). На ≤768px это стеклянный slide-over (`.chatp-open`, `translateX` + `--motion-normal`, закрытие `.cpx`); `prefers-reduced-motion` отключает переход. Пилюля «🎭 Роль» в композере и карточки ролей работают как раньше.
- **Проекты (PR 2)**: пилюля `.prjpill` в `.prjwrap` (`.uhead` чата, `.lbar` Библиотеки, шапка проекта): «+ Проект» при 0 проектов, иначе «Все работы ▾» / «<иконка> <название> ▾»; поповер `.prjpop` — стекло как у popover-ов, на ≤640px bottom sheet. Диалог `dialog.mdlg.glassdlg.prjdlg` (10 иконок `.prjico`, название ≤60, описание, удаление с пояснением «чаты и работы останутся в Все работы»). Вид `#project/<id>`: `.prjhead`, фильтры `.lfil`, сетка `.prjgrid` из `.card.prjcard` (миниатюры, `audioPlayer`, `openLightbox`), пустое состояние `.prjempty`. Плашка `.litebar` стоит над композером (`--lite-b`), панель Библиотеки `.lglass` — непрозрачное стекло, «Идеи» `.gbar` без верхнего зазора, вход в студию — `html::after` `gswarpin` (отключается `prefers-reduced-motion`).
- **Проекты (PR 3)**: активный проект (`sessionStorage gs.project`) показывает в `.ucomp` бейдж `button.ibtn.prjbadge` «<иконка> <название> ×» (клик — отключить; одна пилюля, не в `.ucomp-bar`). В меню чата — кнопка `.chat-proj` 📁 («В проект…», тот же `pickProject`); в `pickFolder` у каждой папки `.folderrow` с «Преобразовать в проект»; на карточках фото в `#project/<id>` — `.prjqa` «В видео / В обработку / В чат». Только существующие токены и компоненты.

- **Список генераций** (`GQ` в `app.html`): отправка фото/видео/музыки/голоса/правки больше не переключает экран и не подменяет вид результатом. Кнопка `.gqbtn` «⚡ Генерации» с бейджем `.gqbadge` в правой капсуле шапки открывает стеклянную панель `.gqpanel` (radius 20px, glass как у поповеров) со строками `.gqrow`: миниатюра `.gqth`, модель, статус с таймером, «Открыть» (`openLightbox` поверх текущего экрана) и «В библиотеку». При новой генерации панель раскрывается на ~6 с; `—` / Esc сворачивают. На ≤640px — на всю ширину. Только токены, без inline-стилей.
- **UI-полировка**: переключатель проектов — «Все проекты»; `от N` в выборе нейросети = цена тира по умолчанию (самый дешёвый, `activeRes`); `.chatpanel` прижата к правому краю (0 px в свёрнутом виде); `.ustop` прозрачна; подсказка карточки `.ushow-c` — до 4 строк + `title`; `.selbar` — стеклянная пилюля; неактивная `.rolepill` — одна пилюля; `‹ ›` лайтбокса по центру (`top:50%`, `translateY(-50%)`); пополнение — «Подбор пакета под задачу» `.pktasks` (`.pktask`) и строка `.pkeq` с эквивалентом по живому каталогу.

- **Портал «Вселенной идей» и студия (web, не Mini App)**: `landing.html` → `/studio#ideas` (на `localhost:8765` — `app.html#ideas`; алиас `#trends`) — чистый кроссфейд без blur/SVG: 240 мс пульс кнопки + opacity `.universe-portal-overlay` (радиальный градиент на токенах темы, z-index 99999), передача через `sessionStorage gs_portal_warp`, в студии 240 мс раскрытие (оверлей → 0, сайдбар/композер `portalin`). Только `opacity`/`transform`. `pagehide`/`pageshow`/`visibilitychange` сбрасывают оверлей и `.is-transitioning`. Пилюли-переключатели (`.ubgseg`, `.umodes`) используют общий ползунок `--pill-left`/`--pill-width`; верхний переключатель центрируется (≥900px). Отправка генерации: капсула 24×12 (`.gqfly`, 420 мс, `--ac-hi/--ac-lo`) летит к `#gq-btn`, затем `.queue-pulse` (250 мс). На стене идей при наведении колонки замедляются (`playbackRate`), соседние `.mc` — `opacity:.7`. «Стили/Сценарии» открыты по умолчанию, карточка `.ushow-c` — миниатюра + название. `user-select:none` для карточек/сайдбара/табов/фильтров. `prefers-reduced-motion` отключает всё.
- **Shift-выделение (все страницы, включая Mini App)**: `html,body{user-select:none}`, текст включается только для пузырей чата, `pre/code`, `input/textarea/[contenteditable=true]`; `*:focus:not(:focus-visible){outline:none!important}`; `mousedown` (capture) вне текстовых зон сбрасывает `getSelection()`, чтобы поздний `Shift` не подсвечивал контейнеры.
- **Лендинг, меню «Нейросети»**: заголовок группы не дублирует пилюлю модели; Grok 4.3 / 4.7 объединены в одну запись «Grok 4.3/4.7»; голосовые инструменты показаны под нейросетью, которая их обеспечивает (`VOICE_FAM`: ElevenLabs, Chatterbox).
- Ссылки на студию — `/studio[#…]` (`/app` → 301 с query), не `app.html#…`.
- **Чат поддержки** (`docs/gs-support.css|js`, общий для `landing.html` и `app.html`): стеклянная панель `.sw-panel` (radius 24px, glass как у модалок, не `dialog`: не блокирует страницу), шапка со статусом `.sw-dot` (В сети / Не в сети, часы «05:00–17:00 МСК» в тексте статуса, отдельной строки часов внизу нет), четыре пилюли `.sw-chip` с быстрыми ответами, пузыри `.sw-m`, поле контакта для гостя `.sw-contact`, отправка `.btn.main`. Лендинг: круглая `.sw-fab` 56px справа снизу; студия: кнопка `.ncbell.sw-trg` в правой капсуле шапки (перед «Очередью») и пункты «Чат с поддержкой» в меню профиля и разделе «Поддержка»; панель под шапкой справа (`.sw-top`), на ≤640px — bottom sheet со скруглением сверху 24px. Бейдж `.sw-badge` — токен `--ac-hi`. Только токены, без inline-стилей; `.gs-lite` снимает блюр.

- **«До / После»** в `lib-dlg`: `.ibtn.ba-tg` + `.ba-view` (перетаскиваемый разделитель `--p`, стрелки с клавиатуры). **Рилс-мейкер** `.reel`: `.reel-steps`, `.card`, `.btn.main` с точной ценой. Выпадающие списки моделей — непрозрачный `--panel`.
- **«Рилсы и фильмы»** (`#reel`): пункт сайдбара под «Музыка и голос» и пилюля `.umodes`; крошки `.crumbs` в шапке (скрыты ≤640px); шаг 1 — `.reel.intro`: сетка `.reel-get` из трёх `.card`, формат `.mseg`, идеи `.chips`, строка цены этапа 1.
- **2D-тренды** (`.fx`): сцена `.fx-canvas` 9:16 (radius 20px, `--line`) и панель `.card.fx-panel`; пресеты `.fx-pet` 64px, выбранный — `--copper` + `rgba(var(--cu),.16)`; на ≤899px одна колонка, сцена ≤ 300px. Карточки шаблонов во «Вселенной идей» — `.card.fx-card`.
