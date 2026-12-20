"""Headless-browser check (not part of `unittest discover`) at 1920x1080 and 390x844: all 8 themes (landing + cabinet), the «GPT Studio» mark,
the notification centre (bell, history, top-right glass card), the «Создаётся» card, the library viewer (no «null», prompt card, full-screen zoom),
«Мои шаблоны» (target menu, category badge) and chat Markdown tables.

    python tests/ui_notifications_library_check.py [--channel msedge] [--shots DIR]

Serves app.html / landing.html with a mocked API (no network, no paid calls)."""
import argparse
import http.server
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ui_app_themes_trial_check as base  # noqa: E402

THEMES = ("default", "burgundy", "emerald", "sapphire", "ruby", "orchid", "indigo", "platinum", "titanium", "crimson", "aqua", "amethyst")
LONG = "Фотореалистичный портрет космонавта на закате, мягкий свет, глубокая резкость, детальная кожа, кинематографичная цветокоррекция, " * 3
NOTES = [{"id": 3, "kind": "generation_done", "title": "Генерация завершена", "body": "Nano Banana 3", "link": "#library", "ref": "j1", "at": "2026-12-16T10:00:00+00:00", "read": False},
         {"id": 2, "kind": "bonus", "title": "Начислено 50 бонусных монеток", "body": "Бонус за привязку Telegram", "link": "#wallet", "ref": None, "at": "2026-12-16T09:00:00+00:00", "read": False},
         {"id": 1, "kind": "trend_approved", "title": "Работа опубликована в Трендах", "body": "", "link": "#library", "ref": None, "at": "2026-12-15T09:00:00+00:00", "read": True}]
BASE_HISTORY = base.history


def jobs():
    done = {"id": "j1", "status": "succeeded", "action": "generate", "model": "banana3", "model_name": "Nano Banana 3", "prompt": LONG,
            "created_at": "2026-12-16T10:00:00+00:00", "files": [{"index": 0, "mime": "image/png", "name": "x.png"}]}
    run = {"id": "j2", "status": "running", "action": "generate", "model": "flux", "model_name": "FLUX", "prompt": LONG, "created_at": "2026-12-16T10:01:00+00:00", "files": []}
    return [run, done]


class Handler(base.Handler):
    def do_GET(self):
        bare = self.path.split("#")[0].split("?")[0]
        if bare == "/api/web/notifications":
            return self.send(200, {"ok": True, "items": NOTES, "unread": 2, "promos": False})
        if bare == "/api/prompts/saved":
            return self.send(200, {"ok": True, "prompts": [{"id": 1, "title": "Космонавт", "category": "image", "prompt_text": "Портрет космонавта на закате", "created_at": "2026-12-16T10:00:00+00:00"}]})
        if bare == "/api/miniapp/history":
            return self.send(200, {"ok": True, "items": jobs(), "next": None})
        if bare.startswith("/landing"):
            return self.send(200, open(os.path.join(base.ROOT, "landing.html"), "rb").read(), "text/html; charset=utf-8")
        return super().do_GET()


def run(args):
    from playwright.sync_api import sync_playwright
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{server.server_address[1]}"
    shots = args.shots or tempfile.mkdtemp(prefix="gs-notify-")
    os.makedirs(shots, exist_ok=True)
    failures = []

    def fail(tag, msg):
        failures.append(f"{tag}: {msg}")
    base.reset(history="empty")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (390, 844)):
            tag = f"{w}x{h}"
            ctx = browser.new_context(viewport={"width": w, "height": h})
            ctx.add_init_script(base.SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
            bgs = set()
            for theme in THEMES:
                page.goto(f"{root}/landing?theme={theme}")
                page.wait_for_timeout(500)
                if page.evaluate("() => document.documentElement.getAttribute('data-theme')") != theme:
                    fail(tag, f"landing theme {theme}")
                if not page.evaluate("() => !!document.querySelector('header .lg-mark svg.lgsvg')"):
                    fail(tag, "landing logo mark missing")
                page.screenshot(path=os.path.join(shots, f"landing-{theme}-{tag}.png"))
                page.goto(f"{root}/studio?theme={theme}#library")
                page.wait_for_selector(".lcell", timeout=8000)
                bgs.add(page.evaluate("() => getComputedStyle(document.body).backgroundColor"))
                page.screenshot(path=os.path.join(shots, f"library-{theme}-{tag}.png"))
            if len(bgs) != 8:
                fail(tag, f"cabinet backgrounds {bgs}")
            page.goto(f"{root}/studio?theme=emerald#library")
            page.wait_for_selector(".lcell.lpend", timeout=8000)
            # logo: 28 px mark in the sidebar (desktop) / header (mobile)
            box = page.evaluate("() => { const s = document.querySelector(w => 0) ; return 0 }") if False else None
            sel = "header.top .logo .lg-mark svg"
            r = page.evaluate("(s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect(); return [b.width, b.height]; }", sel)
            if not r or r[0] < 20 or r[1] < 20:
                fail(tag, f"logo mark not visible {r}")
            if w >= 900:
                lb = page.evaluate("() => getComputedStyle(document.querySelector('.sbrand .lb')).opacity")
                if lb != "0":
                    fail(tag, f"sidebar text visible while collapsed: {lb}")
                page.hover("aside")
                page.wait_for_timeout(500)
                if page.evaluate("() => getComputedStyle(document.querySelector('.sbrand .lb')).opacity") != "1":
                    fail(tag, "sidebar brand text does not appear on hover")
                page.mouse.move(900, 600)
            # «Создаётся» card: badge never overlaps the prompt
            g = page.evaluate("""() => { const c = document.querySelector('.lcell.lpend'), b = c.querySelector('.lst').getBoundingClientRect(), t = c.querySelector('.ltxt').getBoundingClientRect();
                return {gap: t.top - b.bottom, lines: Math.round(t.height / parseFloat(getComputedStyle(c.querySelector('.ltxt')).lineHeight || 18))}; }""")
            if g["gap"] < 0:
                fail(tag, f"badge overlaps prompt {g}")
            # bell + history + top-right glass card
            page.wait_for_selector("#nc-badge:not([hidden])", timeout=6000)
            page.click("#nc-bell")
            page.wait_for_selector(".ncitem")
            if len(page.query_selector_all(".ncitem")) != 3:
                fail(tag, "notification history rows")
            alpha = page.evaluate("() => getComputedStyle(document.getElementById('nc-panel')).backgroundColor")
            if "0.9" not in alpha and not alpha.startswith("rgb("):
                fail(tag, f"panel not dense glass: {alpha}")
            page.wait_for_timeout(300)
            page.screenshot(path=os.path.join(shots, f"bell-{tag}.png"))
            page.keyboard.press("Escape")
            page.evaluate("() => notifyDone({id: 'j7', model: 'banana3', model_name: 'Nano Banana 3', files: [{mime: 'image/png'}]})")
            page.wait_for_selector(".ncard.on")
            cr = page.evaluate("() => { const b = document.querySelector('.ncard').getBoundingClientRect(); return [b.top, innerWidth - b.right, document.querySelector('.ncard').innerText]; }")
            if cr[0] > 160 or cr[1] > 40 or "Генерация завершена" not in cr[2] or "В Библиотеку" not in cr[2]:
                fail(tag, f"card position/text {cr}")
            page.wait_for_timeout(500)
            page.screenshot(path=os.path.join(shots, f"card-{tag}.png"))
            # viewer
            page.evaluate("() => document.querySelector('.ncstack').remove()")
            page.click(".lcell:not(.lpend)", position={"x": 20, "y": 20})
            page.wait_for_selector("dialog.lbox[open]")
            txt = page.evaluate("() => document.querySelector('dialog.lbox').innerText")
            if "null" in txt or "undefined" in txt:
                fail(tag, f"null/undefined in viewer: {txt[:200]}")
            if not page.query_selector("dialog.lbox .lpcard") or "+ В шаблоны" not in txt or "Копировать" not in txt:
                fail(tag, "viewer prompt card")
            page.wait_for_timeout(500)
            page.screenshot(path=os.path.join(shots, f"viewer-{tag}.png"))
            page.click("dialog.lbox .lmedia img")
            page.wait_for_selector("dialog.zoomdlg[open]")
            page.keyboard.press("Escape")
            page.wait_for_timeout(200)
            if page.query_selector("dialog.zoomdlg"):
                fail(tag, "zoom does not close on Esc")
            page.keyboard.press("Escape")
            # templates
            page.goto(f"{root}/studio?theme=sapphire#prompts")
            page.wait_for_selector(".pcard")
            page.click(".puse")
            labels = page.eval_on_selector_all(".umenu:not(.cmenu) button", "els => els.map(e => e.textContent)")
            if labels != ["Вставить в Чат", "Вставить в Изображения", "Вставить в Видео", "Вставить в Фоторедактор"]:
                fail(tag, f"use menu {labels}")
            page.mouse.click(w - 5, h - 5)
            page.click(".catb")
            if len(page.eval_on_selector_all(".cmenu button", "els => els.map(e => e.textContent)")) != 4:
                fail(tag, "category menu")
            page.screenshot(path=os.path.join(shots, f"templates-{tag}.png"))
            # markdown table
            page.evaluate("""() => { chatHooks = {quote() {}, report() {}}; const m = bubble('ai', 'Итог:\\n\\n| Модель | Цена |\\n|---|:---:|\\n| GPT | 5 |\\n| Claude | 8 |\\n\\n```js\\nlet a = 1\\n```'); m.id = 'tbl'; document.body.append(m); }""")
            if page.evaluate("() => document.querySelectorAll('#tbl table th').length") != 2 or "|---" in page.evaluate("() => document.getElementById('tbl').innerText"):
                fail(tag, "markdown table not rendered")
            if page.evaluate("() => document.querySelectorAll('#tbl .code .cbtn').length") != 2:
                fail(tag, "code block lacks Copy + «+ В шаблоны»")
            if errors:
                fail(tag, f"console errors {errors[:3]}")
            ctx.close()
        browser.close()
    server.shutdown()
    print("screenshots:", shots)
    if failures:
        print("FAILED")
        print("\n".join(failures))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel")
    ap.add_argument("--shots")
    sys.exit(run(ap.parse_args()))
