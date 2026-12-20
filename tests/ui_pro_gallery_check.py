"""Headless-browser check (not part of `unittest discover`) of the pro gallery: seamless masonry on the Studio start screen and in Trends,
the floating glass capsule + bottom shader, the progress plate during a generation, the card chrome (logo / 3 glass buttons / «•••» menu / model badge),
the Library header (search, «✓ Выбрать», bulk bar, empty state), «❓ FAQ» instead of «+ Пополнить», the admin tab «⚑ Жалобы на ошибки» and the doubled landing showcase.

    python tests/ui_pro_gallery_check.py [--channel msedge] [--shots DIR]

Serves app.html / landing.html with a mocked API (no network, no paid calls).
"""
import argparse
import copy
import json
import os
import sys
import threading
import http.server

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_trends_launch_check as base_check  # noqa: E402

PNG, CARDS, STATE = base_check.PNG, base_check.CARDS, base_check.STATE
JOB = "00000000-0000-4000-8000-000000000001"
MODE = {"history": "running"}   # running | two | empty
REPORTS = [{"id": 7, "user_id": 42, "account": "alice", "job_id": JOB, "model": "Nano Banana Pro", "error": "HTTP 503: upstream unavailable", "prompt": "cat in space",
            "created_at": "2026-12-15T10:00:00+00:00"}]


def job(n, status="succeeded"):
    return {"id": f"00000000-0000-4000-8000-00000000010{n}", "action": "generate", "status": status, "model": "banana_pro", "model_name": "Nano Banana Pro",
            "prompt": f"prompt {n}", "created_at": "2026-12-15T10:00:00+00:00", "files": [{"mime": "image/png", "size": 10}] if status == "succeeded" else [], "credits": 5}


class Handler(base_check.Handler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path.startswith("/api/miniapp/history/") and "/download" in path:
            return self.send(200, PNG, "image/png")
        if path == "/api/miniapp/history":
            items = {"running": [{**job(1, "running"), "files": []}], "two": [job(2), job(3)], "empty": []}[MODE["history"]]
            return self.send(200, {"ok": True, "items": items, "next": None})
        if path == "/api/web/admin/error-reports":
            return self.send(200, {"ok": True, "unresolved": len(REPORTS), "items": REPORTS})
        return super().do_GET()

    def do_POST(self):
        if "/error-reports/" in self.path:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            REPORTS.clear()
            return self.send(200, {"ok": True})
        return super().do_POST()


def run(args):
    from playwright.sync_api import sync_playwright
    base_check.load_cards(None)
    for i in range(28, 101):   # a pool large enough to show that the landing showcase now takes up to 80 cards
        c = copy.deepcopy(CARDS[0])
        c.update(id=i, title=f"Card {i}", sort_order=i * 10, ref_id=f"x-{i}")
        CARDS.append(c)
    for c in CARDS:
        c["stars"] = 78
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    failures, seq = [], iter(range(1000))
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h}"
            mobile = w < 700
            ctx = browser.new_context(viewport={"width": w, "height": h}, has_touch=mobile, is_mobile=mobile)
            ctx.add_init_script(base_check.SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            shot = lambda name: page.screenshot(path=os.path.join(args.shots, f"{tag}-{name}.png")) if args.shots else None  # noqa: E731
            fail = lambda msg: failures.append(f"{tag}: {msg}")  # noqa: E731
            css = lambda sel, prop, pseudo=None: page.evaluate("([s,p,ps]) => getComputedStyle(document.querySelector(s), ps)[p]", [sel, prop, pseudo])  # noqa: E731

            # 1. Studio start: one seamless masonry, shader, glass capsule
            MODE["history"] = "empty"
            page.goto(base + f"/studio?n={next(seq)}#images", wait_until="domcontentloaded")
            page.wait_for_selector(".smas .tmc", timeout=8000)
            page.wait_for_timeout(500)
            if page.locator(".lsgrid").count():
                fail("old 6-card grid is still on the start screen")
            if css(".smas", "paddingBottom") != "160px" or css(".smas", "columnGap") != "10px":
                fail(f"masonry padding/gap: {css('.smas', 'paddingBottom')} / {css('.smas', 'columnGap')}")
            if css(".smas .tmc", "borderTopLeftRadius") != "16px":
                fail("card radius is not 16px")
            if page.evaluate("() => document.querySelector('.smas').offsetHeight") < h:
                fail("masonry is lower than the screen (not 100vh)")
            sh = (css("body", "height", "::after"), css("body", "position", "::after"), css("body", "zIndex", "::after"), css("body", "pointerEvents", "::after"))
            if sh != ("145px", "fixed", "40", "none"):
                fail(f"bottom shader: {sh}")
            if "rgba(10, 11, 16, 0.96)" not in css("body", "backgroundImage", "::after"):
                fail("bottom shader gradient")
            cap = page.evaluate("() => { const e = document.querySelector('.ucomp'), c = getComputedStyle(e); return [c.backdropFilter, c.borderRadius, c.backgroundColor, c.boxShadow, getComputedStyle(document.querySelector('.ucomposer')).zIndex, getComputedStyle(document.querySelector('.ucomp-bar')).zIndex] }")
            if "blur(28px)" not in cap[0] or "saturate(1.7)" not in cap[0] or cap[1] != "22px" or "0.68" not in cap[2] or cap[4] != "50" or cap[5] != "50":
                fail(f"floating glass capsule: {cap}")
            if page.evaluate("() => document.querySelector('.ucomposer').getBoundingClientRect().bottom") > h + 1:
                fail("capsule is outside the screen")
            if page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"):
                fail("horizontal overflow on the start screen")
            shot("studio-start")

            # 2. generation in progress: compact plate, trends stay scrollable and openable
            MODE["history"] = "running"
            page.goto(base + f"/studio?n={next(seq)}#images", wait_until="domcontentloaded")
            page.wait_for_selector(".cvgen", timeout=8000)
            txt = page.inner_text(".cvgen")
            if "Генерируем в Nano Banana Pro" not in txt or "В Библиотеку" not in txt:
                fail(f"progress plate text: {txt!r}")
            page.wait_for_selector(".smas .tmc")
            top0 = page.evaluate("() => document.querySelector('.ustage').scrollTop")
            page.evaluate("() => document.querySelector('.ustage').scrollBy(0, 600)")
            page.wait_for_timeout(300)
            if page.evaluate("() => document.querySelector('.ustage').scrollTop") <= top0:
                fail("trends cannot be scrolled during a generation")
            if not page.evaluate("() => { const r = document.querySelector('.cvgen').getBoundingClientRect(); return r.top >= 72 && r.top < 140 }"):
                fail("progress plate does not stay on top while scrolling")
            if page.locator(".ufeed.cv").count():
                fail("the screen is blocked by a canvas during the generation")
            page.locator(".smas .tmc").nth(1).scroll_into_view_if_needed()
            page.locator(".smas .tmc").nth(1).click(position={"x": 30, "y": 60})
            if mobile and not page.locator(".tlb").count():
                page.locator(".smas .tmc").nth(1).click(position={"x": 30, "y": 60})
            page.wait_for_selector(".tlb", timeout=3000)
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)
            shot("generating")
            page.click(".cvgen-b")
            page.wait_for_function("() => location.hash === '#library'")

            # 3. Trends: same masonry + shader, chrome on a card
            page.goto(base + f"/studio?n={next(seq)}#trends", wait_until="domcontentloaded")
            page.wait_for_selector(".tmas .tmc")
            page.wait_for_timeout(400)
            if css(".tmas", "paddingBottom") != "160px" or page.evaluate("() => document.querySelector('.tmas').offsetHeight") < h:
                fail("Trends masonry: padding / 100vh")
            if css("body", "height", "::after") != "145px":
                fail("no bottom shader in Trends")
            card = page.locator(".tmc").first
            card.scroll_into_view_if_needed()
            if mobile:
                card.click(position={"x": 20, "y": 80})   # first tap reveals the controls
            else:
                card.hover()
            page.wait_for_timeout(450)
            btns = page.evaluate("() => [...document.querySelector('.tmc .cc-col').querySelectorAll('.ccb')].map(b => { const r = b.getBoundingClientRect(), c = getComputedStyle(b); return [Math.round(r.width), Math.round(r.height), c.backdropFilter, c.borderRadius] })")
            if len(btns) != 3 or any(b[0] != 34 or b[1] != 34 or "blur(20px)" not in b[2] for b in btns):
                fail(f"card button column: {btns}")
            if not page.locator(".tmc .cc-logo svg").count() or not page.locator(".tmc .cc-badge").first.inner_text().strip().startswith("Nano Banana"):
                fail("card logo / model badge")
            if "⭐" not in page.locator(".tmc .cc-badge").first.inner_text():
                fail("badge has no star counter")
            page.locator(".tmc .ccb").nth(2).click()
            page.wait_for_selector(".cc-menu")
            items = page.locator(".cc-menu button").all_inner_texts()
            if items != ["Изменить / Редактировать", "Снять с публикации", "Поделиться", "Добавить в папку"]:
                fail(f"••• menu: {items}")
            if not page.evaluate("() => { const r = document.querySelector('.cc-menu').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight }"):
                fail("••• menu is outside the screen")
            shot("trends-menu")
            page.keyboard.press("Escape")
            page.evaluate("() => { window.scrollTo(0, 0); }")

            # 4. Library
            MODE["history"] = "two"
            page.goto(base + f"/studio?n={next(seq)}#library", wait_until="domcontentloaded")
            page.wait_for_selector(".lcell")
            if page.locator(".ltab").all_inner_texts() != ["Библиотека", "Корзина"]:
                fail("library tabs")
            if page.locator(".lsrch input").get_attribute("placeholder") != "Поиск по своим генерациям" or not page.locator(".lsrch input").is_visible():
                fail("library search row")
            if not page.locator(".lpill").is_visible() or page.locator(".lpill").inner_text() != "✓ Выбрать":
                fail("«✓ Выбрать» pill")
            page.click(".lpill")
            if "Выбрано: 0" not in page.inner_text(".lselbar"):
                fail("bulk bar does not show «Выбрано: 0»")
            page.locator(".lcell").first.click(position={"x": 60, "y": 120})
            page.locator(".lcell").nth(1).click(position={"x": 60, "y": 120})
            bar = page.inner_text(".lselbar")
            if "Выбрано: 2" not in bar or "Удалить" not in bar or "Добавить в папку" not in bar:
                fail(f"bulk bar: {bar!r}")
            page.click(".lselbar button:has-text('Добавить в папку')")
            page.fill(".pdlg input", "Любимое")
            page.keyboard.press("Enter")
            page.wait_for_selector(".lfold button:has-text('Любимое')")
            if not page.locator(".lselbar").is_hidden():
                fail("selection mode does not end after adding to a folder")
            card = page.locator(".lcell").first
            if mobile:
                card.click(position={"x": 20, "y": 80})
            else:
                card.hover()
            page.wait_for_timeout(450)
            if page.locator(".lcell .cc-col .ccb").count() < 6 or not page.locator(".lcell .cc-badge").first.inner_text().startswith("Nano Banana Pro"):
                fail("library card chrome")
            shot("library")
            MODE["history"] = "empty"
            page.goto(base + f"/studio?n={next(seq)}#library", wait_until="domcontentloaded")
            page.wait_for_selector(".lempty")
            if "Здесь хранятся все ваши генерации — создайте первую генерацию, и она появится в библиотеке" not in page.inner_text(".lempty") or page.locator(".lempty .btn").count() != 2:
                fail("library empty state")
            shot("library-empty")

            # 5. FAQ replaces «+ Пополнить»
            page.goto(base + f"/studio?n={next(seq)}#faq", wait_until="domcontentloaded")
            page.wait_for_selector(".faqi")
            if page.locator("#side a[data-k=wallet]").count() or "Пополнить" in page.inner_text("#side"):
                fail("«+ Пополнить» is still in the sidebar")
            if page.locator("#side a[data-k=faq]").inner_text().strip() != "❓ FAQ" and not mobile:
                fail("sidebar FAQ label")
            if page.locator(".faqi").count() != 8:
                fail("FAQ does not have 8 items")
            page.locator(".faqi summary").nth(2).click()
            if "ст. 32" not in page.locator(".faqi").nth(2).inner_text():
                fail("FAQ answer 3 lacks ст. 32 ЗоЗПП")
            shot("faq")

            # 6. admin complaints tab
            REPORTS[:] = [{"id": 7, "user_id": 42, "account": "alice", "job_id": JOB, "model": "Nano Banana Pro", "error": "HTTP 503: upstream unavailable", "prompt": "cat in space",
                           "created_at": "2026-12-15T10:00:00+00:00"}]
            page.goto(base + f"/studio?n={next(seq)}#admin", wait_until="domcontentloaded")
            page.wait_for_selector(".vseg-b[data-id=reports]")
            page.wait_for_function("() => document.querySelector('.vseg-b[data-id=reports]').textContent.includes('(1)')")
            page.click(".vseg-b[data-id=reports]")
            page.wait_for_selector(".admrep")
            card_text = page.inner_text(".admrep")
            for part in ("alice", JOB, "Nano Banana Pro", "HTTP 503: upstream unavailable", "cat in space"):
                if part not in card_text:
                    fail(f"complaint card lacks {part!r}")
            shot("admin-reports")
            page.click(".admrep button:has-text('Отметить решённым')")
            page.wait_for_function("() => !document.querySelector('.admrep')")

            # 7. landing: the trends showcase takes up to 80 cards (was 40)
            page.goto(base + "/landing", wait_until="domcontentloaded")
            page.wait_for_function("() => document.querySelectorAll('#trends-flow .tfl:first-child .tc').length > 20", timeout=8000)
            n = page.evaluate("() => document.querySelectorAll('#trends-flow .tfl:first-child .tc').length")
            if n != 100:
                fail(f"landing showcase shows {n} cards, expected all 100")
            if page.locator("#faq details").count() != 8:
                fail("landing FAQ does not have 8 items")
            if errors:
                fail(f"page errors: {errors[:3]}")
            ctx.close()
        browser.close()
    server.shutdown()
    print("\n".join(failures) if failures else "all checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel")
    ap.add_argument("--shots")
    sys.exit(run(ap.parse_args()))
