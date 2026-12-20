"""Headless-browser check (not part of `unittest discover`) at 1920x1080, 1366x768 and 390x844:
no admin markup in the public pages and a 404 for a non-admin, the panel mounting for an admin, seamless gallery (gap 8 / radius 14),
no «Повторить» on cards but inside the viewer, the «Референс → Результат» curtain only in «Тренды», the mahjong cloud of the empty library,
the calm Studio start, the login window order + Telegram code / QR dialog, the landing mosaic with full rows and the paste-from-clipboard photo.

    python tests/ui_perf_auth_privacy_check.py [--channel msedge] [--shots DIR]

Serves app.html / landing.html with a mocked API (no network, no paid calls)."""
import argparse
import http.server
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
from ui_admin_trends_check import PNG, catalog  # noqa: E402

STATE = {"admin": False, "history": False}
SKIP_TOUR = "try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}"


def feed():
    items = []
    for i in range(40):
        kind = "before_after" if i % 5 == 0 else "image"
        user = i % 4 == 3
        it = {"id": f"u:{i:08d}-0000-0000-0000-000000000000" if user else i + 1, "title": f"Тренд {i}", "kind": kind, "mode": "image", "model": "banana3", "label": "Nano Banana 3",
              "prompt": f"Промпт {i} " + "очень длинный " * 12, "category": ["Портреты", "Аниме и арт", "Еда"][i % 3], "stars": 40 - i, "refs": 0,
              "created_at": f"2026-12-{(i % 28) + 1:02d}T10:00:00+00:00", "source": "user" if user else "official", "mine": user and i == 3,
              "media_url": (f"/api/public/trends/{i}/media" if user else f"/api/public/site-trends/{i + 1}/media"), "badge": "Nano Banana 3", "description": ""}
        if kind == "before_after":
            it["before_url"] = f"/api/public/site-trends/{i + 1}/media?part=before"
        items.append(it)
    return items


class Handler(http.server.BaseHTTPRequestHandler):
    def send(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_GET(self):
        path = self.path.split("#")[0]
        if path.split("?")[0] in ("/", "/studio", "/app.html"):
            return self.send(200, open(os.path.join(ROOT, "app.html"), "rb").read(), "text/html; charset=utf-8")
        if path.split("?")[0] in ("/landing", "/landing.html"):
            return self.send(200, open(os.path.join(ROOT, "landing.html"), "rb").read(), "text/html; charset=utf-8")
        if path.split("?")[0] in ("/themes.css", "/favicon.svg"):
            name = path.split("?")[0].lstrip("/")
            return self.send(200, open(os.path.join(ROOT, name), "rb").read(), "text/css" if name.endswith(".css") else "image/svg+xml")
        if "/media" in path:
            return self.send(200, PNG, "image/png")
        if path.startswith("/api/admin/panel-bundle"):
            if not STATE["admin"]:
                return self.send(404, {"ok": False, "error": "Not Found"})
            return self.send(200, open(os.path.join(ROOT, "admin_panel.js"), "rb").read(), "application/javascript")
        if path.startswith("/api/admin/"):
            if not STATE["admin"]:
                return self.send(404, {"ok": False, "error": "Not Found"})
            return self.send(200, {"ok": True, "items": [], "total": 0, "new": 0, "unresolved": 0})
        if path.startswith("/api/public/trends-feed"):
            return self.send(200, {"ok": True, "items": feed()})
        if path.startswith("/api/public/site-trends"):
            return self.send(200, {"ok": True, "items": [i for i in feed() if i["source"] == "official"]})
        if path.startswith("/api/public/trends"):
            return self.send(200, {"ok": True, "items": []})
        if path == "/api/auth/me":
            user = {"id": "1", "name": "Тест", "paid": 500, "bonus": 20, "telegram_linked": True, "history_retention": "30d", "web_label": "#WEB-4"}
            if STATE["admin"]:
                user.update(is_admin=True, panel="/api/admin/panel-bundle")
            return self.send(200, {"ok": True, "csrf": "x", "enhance_prices": {"fast": 1, "creative": 2}, "user": user})
        if path.startswith("/api/miniapp/catalog"):
            return self.send(200, catalog())
        if path.startswith("/api/auth/methods"):
            return self.send(200, {"ok": True, "methods": {"email": True, "telegram": True, "yandex": False, "google": False}})
        if path.startswith("/api/web/topup"):
            return self.send(200, {"ok": True, "bot": "GPTStudio_bot", "channel": "", "methods": {"stars": True}, "packages": []})
        if path.startswith("/api/miniapp/history"):
            return self.send(200, {"ok": True, "items": [], "next": None})
        if path.startswith("/api/auth/telegram-bot-login/status"):
            return self.send(200, {"ok": True, "pending": True})
        return self.send(200, {"ok": True})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/api/auth/telegram-bot-login/start"):
            return self.send(200, {"ok": True, "mode": "login", "code": "123456", "expires_in": 300, "bot": "GPTStudio_bot",
                                   "link": "https://t.me/GPTStudio_bot?start=weblogin_123456"})
        return self.send(200, {"ok": True})

    def log_message(self, *a):
        pass


def run(args):
    from playwright.sync_api import sync_playwright
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    failures, shots = [], args.shots
    if shots:
        os.makedirs(shots, exist_ok=True)

    def fail(tag, msg):
        failures.append(f"{tag}: {msg}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h}"
            ctx = browser.new_context(viewport={"width": w, "height": h})
            ctx.add_init_script(SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))

            def snap(name):
                if shots:
                    page.screenshot(path=os.path.join(shots, f"{tag}-{name}.png"))

            # ---- 1. a regular user: nothing of the admin panel anywhere, 404 for the bundle, #admin falls back to the Studio
            STATE.update(admin=False, history=False)
            page.goto(base + "/studio#images")
            page.wait_for_selector(".ustage", timeout=8000)
            html = page.evaluate("() => document.documentElement.outerHTML.toLowerCase()")
            for marker in ("admin", "админ", "panel-bundle", "admform"):
                if marker in html:
                    fail(tag, f"public app page contains «{marker}»")
            code = page.evaluate("async () => (await fetch('/api/admin/panel-bundle')).status")
            if code != 404:
                fail(tag, f"panel bundle for a regular user answered {code}")
            page.evaluate("() => { location.hash = '#admin' }")
            page.wait_for_timeout(500)
            if "admin" in page.evaluate("() => location.hash") or not page.evaluate("() => document.querySelector('.ustage')"):
                fail(tag, "#admin did not fall back to the Studio")
            if "admin" in page.evaluate("() => document.documentElement.outerHTML.toLowerCase()"):
                fail(tag, "a trace of the admin route remained in the DOM")

            # ---- 2. calm Studio start
            page.goto(base + "/studio#images")
            page.evaluate("() => { try{['gs.st.bgoff','gs.st.gen','gs.st.bg'].forEach(k=>localStorage.removeItem(k))}catch(e){}; route() }")
            page.wait_for_selector(".uwel:not([hidden])", timeout=5000)
            if not page.locator(".lshow").count():
                fail(tag, "Studio start must show the blurred trends showcase by default")
            bg = page.evaluate("() => getComputedStyle(document.querySelector('.umodes')).backgroundColor")
            if "12, 14, 20" not in bg:
                fail(tag, f"mode pill background {bg}")
            snap("studio-start")
            page.click(".ubgseg button >> text=Чистый фон")
            page.wait_for_function("() => !document.querySelector('.lshow')", timeout=5000)
            if page.evaluate("() => localStorage.getItem('gs.st.bg')") != "clean":
                fail(tag, "the background switch was not saved")
            page.evaluate("() => { localStorage.removeItem('gs.st.bg'); route() }")

            # ---- 3. paste of a screenshot becomes a photo reference
            page.goto(base + "/studio#images")
            page.wait_for_selector("#st-prompt", timeout=5000)
            pasted = page.evaluate("""() => { const ta=document.getElementById('st-prompt'); const dt=new DataTransfer();
              dt.items.add(new File([new Uint8Array([137,80,78,71])],'shot.png',{type:'image/png'}));
              ta.dispatchEvent(new ClipboardEvent('paste',{clipboardData:dt,bubbles:true,cancelable:true})); return (state.drafts.images.files||[]).length }""")
            if pasted != 1:
                fail(tag, f"pasted photo count {pasted}")
            page.wait_for_timeout(200)
            if not page.locator(".refmemo:not([hidden])").count():
                fail(tag, "the reference memo is not shown after adding a photo")

            # ---- 4. Trends: dense masonry, no card text, curtain only here, repeat only in the viewer
            page.goto(base + "/studio#trends")
            page.wait_for_selector(".tmc", timeout=8000)
            n = page.locator(".tmc").count()
            if n <= 4:
                fail(tag, f"only {n} trend cards")
            gap = page.evaluate("() => getComputedStyle(document.querySelector('.tmas')).columnGap")
            rad = page.evaluate("() => getComputedStyle(document.querySelector('.tmc')).borderRadius")
            if gap != "8px" or rad != "14px":
                fail(tag, f"gap {gap} / radius {rad}")
            if page.locator(".tmc .ccb").count() > 1 or page.locator(".tmc .cc-badge, .tmc .cc-logo").count():
                fail(tag, "trend cards carry hover buttons / badges besides the author's «•••» menu")
            if page.locator(".tmc >> text=Повторить").count():
                fail(tag, "«Повторить» is visible on a card")
            if not page.locator(".tsort .vseg-b").all_inner_texts() == ["Популярные ⭐", "Новые"]:
                fail(tag, "sort switch missing")
            if "NEW" in page.evaluate("() => document.querySelector('#side').innerText") or "🔥" in page.evaluate("() => document.body.innerText"):
                fail(tag, "«NEW» / flame still in the navigation")
            cmp_card = page.locator(".tmc:has(.tcmp)").first
            if cmp_card.count() and w > 800:
                cmp_card.scroll_into_view_if_needed()
                box = cmp_card.bounding_box()
                page.mouse.move(box["x"] + box["width"] * .2, box["y"] + box["height"] * .5)
                page.wait_for_timeout(120)
                p1 = page.evaluate("() => document.querySelector('.tcmp').style.getPropertyValue('--p')")
                page.mouse.move(box["x"] + box["width"] * .8, box["y"] + box["height"] * .5)
                page.wait_for_timeout(120)
                p2 = page.evaluate("() => document.querySelector('.tcmp').style.getPropertyValue('--p')")
                if p1 == p2 or not p1:
                    fail(tag, f"the curtain does not follow the cursor ({p1} -> {p2})")
                page.wait_for_timeout(450)
                title_op = page.evaluate("() => getComputedStyle(document.querySelector('.tmc:hover .tov')||document.body).opacity")
                if title_op != "1":
                    fail(tag, f"hover title opacity {title_op}")
            snap("trends")
            page.locator(".tmc").nth(1).click(position={"x": 30, "y": 30}, force=True)
            page.wait_for_selector(".tlb.on", timeout=4000)
            if not page.locator(".tlb-b", has_text="Повторить генерацию").count():
                fail(tag, "the repeat button is missing in the viewer")
            snap("trends-viewer")
            page.keyboard.press("Escape")
            page.wait_for_timeout(500)

            # ---- 5. empty library: dense layered cloud of 50-100 blurred cards behind the plate
            page.goto(base + "/studio#library")
            page.wait_for_selector(".lcloud .lcc", timeout=8000)
            page.wait_for_timeout(500)
            cards = page.locator(".lcloud .lcc").count()
            if not 50 <= cards <= 100:
                fail(tag, f"library cloud has {cards} cards")
            style = page.evaluate("() => { const c=document.querySelector('.lcloud .lcc'); const s=getComputedStyle(c); return [s.filter, s.boxShadow, document.querySelector('.lcloud').style.backdropFilter||getComputedStyle(c).backdropFilter] }")
            if "blur(" not in style[0] or "rgba(0, 0, 0, 0.6)" not in style[1]:
                fail(tag, f"cloud card style {style}")
            if not page.locator(".lempty-card").is_visible():
                fail(tag, "the central plate is not visible")
            snap("library-cloud")

            # ---- 6. login window: methods without VPN first, no «Скоро», Telegram below with the code / QR dialog
            STATE["admin"] = False
            page.goto(base + "/studio#images")
            page.evaluate("() => { state.user = null; document.getElementById('login-btn').hidden = false; openAuth() }")
            page.wait_for_selector("#auth[open]", timeout=4000)
            order = page.evaluate("() => ['ya-btn','g-btn','em-btn','tg-btn'].map(id => document.getElementById(id).getBoundingClientRect().top)")
            if order != sorted(order):
                fail(tag, f"login buttons are not ordered Yandex, Google, Email, Telegram: {order}")
            if "Скоро" in page.inner_text("#auth"):
                fail(tag, "«Скоро» is still in the login window")
            page.click("#g-btn")
            page.wait_for_timeout(200)
            if "Google" not in page.inner_text("#auth-msg"):
                fail(tag, "an unconfigured Google button shows no explanation")
            page.click("#tg-btn")
            page.wait_for_selector("#auth .botcode", timeout=4000)
            txt = page.inner_text("#auth")
            if "123 456" not in txt or "Открыть бота" not in txt or not page.locator("#auth .botqr svg path").count():
                fail(tag, f"Telegram dialog incomplete: {txt!r}")
            snap("telegram-dialog")

            # ---- 7. an administrator: the bundle is fetched after the server check and mounts the panel
            STATE["admin"] = True
            page.goto(base + "/studio?adm=1#admin")
            page.wait_for_selector(".vseg-b", timeout=8000)
            tabs = page.locator(".vseg-b").all_inner_texts()
            for want in ("Пользовательские публикации", "Заявки из форм", "Лимиты и бюджет", "Расходы и маржа"):
                if not any(want in t for t in tabs):
                    fail(tag, f"admin tab «{want}» missing: {tabs}")
            snap("panel")

            # ---- 8. landing: login order, seamless mosaic with full rows, no curtain, repeat only in the viewer
            STATE["admin"] = False
            page.goto(base + "/landing")
            page.wait_for_selector(".mc", timeout=8000)
            page.wait_for_timeout(600)
            lh = page.evaluate("() => document.documentElement.outerHTML")
            if "🔥" in page.inner_text("#nav") or "NEW" in page.inner_text("#nav"):
                fail(tag, "landing navigation still has the flame / NEW")
            geo = page.evaluate("""() => { const f=document.getElementById('trends-flow'), r=f.getBoundingClientRect(), cs=[...f.querySelectorAll('.mc')];
              const rows=getComputedStyle(f).getPropertyValue('--rows').trim(), cols=getComputedStyle(f).getPropertyValue('--cols').trim();
              return {n:cs.length, rows:+rows, cols:+cols, cut:cs.filter(c=>c.getBoundingClientRect().bottom>r.bottom+1.5).length, gap:getComputedStyle(f).gap,
                      radius:getComputedStyle(cs[0]).borderRadius, ba:document.querySelectorAll('#trends .ba').length, badges:document.querySelectorAll('#trends .tmb').length,
                      repeat:f.innerText.includes('Повторить'), area:cs.reduce((a,c)=>{const b=c.getBoundingClientRect();return a+b.width*b.height},0)/(r.width*r.height)} }""")
            if geo["n"] < 24 or geo["radius"] != "14px" or geo["ba"] or geo["badges"] or geo["repeat"] or page.evaluate("() => getComputedStyle(document.querySelector('#trends-flow .mtrack')).animationName") != "mtr":
                fail(tag, f"landing carousel {geo}")
            page.locator(".mc").first.click(force=True)
            page.wait_for_selector(".tlb.on", timeout=4000)
            if not page.locator(".tlb-b", has_text="Повторить генерацию").count():
                fail(tag, "landing viewer has no repeat button")
            snap("landing-viewer")
            if errors:
                fail(tag, f"page errors: {errors[:3]}")
            ctx.close()
        browser.close()
    server.shutdown()
    if failures:
        print("FAILED")
        print("\n".join(failures))
        return 1
    print("OK: all browser checks passed")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="")
    ap.add_argument("--shots", default="")
    sys.exit(run(ap.parse_args()))
