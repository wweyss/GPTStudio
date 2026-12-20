"""Headless-browser layout check of the unified composer in app.html (not part of `unittest discover`).

    python tests/ui_composer_check.py [--channel msedge] [--shots DIR]

Serves app.html with a mocked API (no network, no paid calls) and asserts through getBoundingClientRect() that, in all five
modes, the capsule is wide enough and the bottom row (pills, model picker, send button) and the price line are visible.
Needs `pip install playwright` and an installed Edge/Chrome (or `playwright install chromium`).
"""
import argparse
import http.server
import json
import os
import sys
import threading
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import models_catalog as mc  # noqa: E402
from pricing import fixed_price  # noqa: E402


def catalog():
    items = []
    for spec in mc.CATALOG:
        if spec.bot_only:
            continue
        usd = spec.fallback_usd or Decimal("0.01")
        item = {"key": spec.key, "kind": spec.kind, "name": spec.title, "desc": spec.desc, "glyph": spec.glyph,
                "price": fixed_price(usd, Decimal(90), spec.category) if spec.kind != "text" else 2, "paid_only": spec.paid_only,
                "bonus_ok": spec.bonus_ok, "from": spec.kind == "text", "brand": spec.brand, "hint": spec.hint,
                "recommended": spec.recommended, "is_new": spec.is_new, "ref": spec.ref_image}
        if spec.group:
            item["group"], item["seconds"] = spec.group, spec.duration
        items.append(item)
    presets = [{"key": k, "label": v[0], "needs_text": v[2]} for k, v in mc.EDIT_ACTIONS.items()]
    return {"ok": True, "items": items, "edit_presets": presets}


def api(path):
    if path.startswith("/api/auth/me"):
        return {"ok": True, "csrf": "x", "enhance_prices": {"fast": 1, "creative": 2},
                "user": {"id": "1", "name": "Тест", "paid": 500, "bonus": 20, "telegram_linked": True, "history_retention": "30d"}}
    if path.startswith("/api/miniapp/catalog"):
        return catalog()
    if path.startswith("/api/auth/methods"):
        return {"ok": True, "methods": {"email": True, "telegram": True, "yandex": False}}
    if path.startswith("/api/web/topup"):
        return {"ok": True, "bot": "GPTStudio_bot", "channel": "", "methods": {"stars": True}, "packages": []}
    if path.startswith("/api/miniapp/history"):
        files = [{"index": i, "mime": "image/png", "name": f"{i}.png"} for i in range(4)]
        job = {"id": "00000000-0000-0000-0000-000000000001", "action": "generate", "model": "flux", "prompt": "кот", "status": "succeeded",
               "credits": 80, "refunded": False, "created_at": "2026-01-01T10:00:00+00:00", "files": files, "text": None, "error": None}
        single = dict(job, id="00000000-0000-0000-0000-000000000002", files=files[:1])
        items = [job] if "kind=image" in path else ([job, single, dict(single, id="00000000-0000-0000-0000-000000000003")] if "limit=24" in path else [])
        return {"ok": True, "items": items, "next": None}
    return {"ok": True}


SKIP_TOUR = "try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}"  # the first-visit tour is not under test
BODIES = []  # multipart bodies the mocked server received


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("#")[0]
        if path in ("/", "/studio", "/app.html"):
            body, kind = open(os.path.join(ROOT, "app.html"), "rb").read(), "text/html; charset=utf-8"
        elif path.split("?")[0] in ("/gs-music.js", "/gs-music.css", "/themes.css"):
            name = path.split("?")[0][1:]
            body = open(os.path.join(ROOT, name if name == "themes.css" else os.path.join("docs", name)), "rb").read()
            kind = "text/javascript; charset=utf-8" if ".js" in path.split("?")[0] else "text/css; charset=utf-8"
        elif "/download" in path:
            body, kind = PNG, "image/png"
        elif path.startswith("/api/"):
            body, kind = json.dumps(api(path)).encode(), "application/json"
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        BODIES.append(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("latin-1"))
        body = json.dumps({"ok": True, "generation_id": "00000000-0000-0000-0000-000000000001", "status": "queued"}).encode()
        self.send_response(202 if self.path.startswith("/api/miniapp/generate") else 200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001249444154789c633cc1c5c5c0c0c0c40006000b3800e03193e22f0000000049454e44ae426082")
MODES = [("chat", "Текст"), ("images", "Картинка"), ("video", "Видео"), ("music", "Музыка"), ("editor", "Обработка фото")]
RECT = """sel => { const e = document.querySelector(sel); if (!e) return null; const r = e.getBoundingClientRect();
  return {w: r.width, h: r.height, l: r.left, t: r.top, r: r.right, b: r.bottom, vw: innerWidth, vh: innerHeight}; }"""


def price_of(page):
    return int(page.inner_text("#st-price").split()[-1] if False else "".join(c for c in page.inner_text("#st-price") if c.isdigit()))


def pick(page, pill_title, option):
    page.click(f'.pp2 > button:has(+ .mppanel) >> nth=0') if False else None
    page.locator(f'.pp2[title="{pill_title}"] > .ibtn').click()
    page.locator(f'.pp2[title="{pill_title}"] .opt[data-v="{option}"]').first.click()
    page.wait_for_timeout(150)


def functional(browser, base, failures):
    ctx = browser.new_context(viewport={"width": 1366, "height": 768})
    ctx.add_init_script(SKIP_TOUR)
    page = ctx.new_page()
    posts = BODIES
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/studio#images")
    page.wait_for_selector("#st-price")
    page.wait_for_timeout(300)
    # header: only the profile menu logs out
    if page.locator("#login-btn").is_visible() or page.locator("header.top >> text=Выйти").count():
        failures.append("header still shows a logout/login button for a signed-in user")
    # photo batch: the price is multiplied on the fly, the form carries count
    one = price_of(page)
    pick(page, "Количество фото", "4")
    if price_of(page) != one * 4 or page.inner_text('.pp2[title="Количество фото"] > .ibtn').strip() != "4":
        failures.append(f"images: price {price_of(page)} after 4 photos, expected {one * 4}")
    pick(page, "Количество фото", "2")
    if price_of(page) != one * 2:
        failures.append("images: price is not x2")
    page.fill("#st-prompt", "кот в шляпе")
    page.click("#st-go")
    page.wait_for_timeout(400)
    if not any('name="count"\r\n\r\n2' in p for p in posts):
        failures.append("images: the request does not carry count=2")
    # result canvas: the finished batch fills the studio area; every photo has glass micro-buttons on hover
    page.wait_for_selector("#st-feed.cv .cvgrid .cvframe", timeout=3000)
    cells = page.locator("#st-feed .cvgrid .cvframe")
    if cells.count() != 4 or cells.first.locator(".cvbar button").count() != 4:
        failures.append("canvas: a batch must render 4 frames with 4 glass buttons each")
    cells.first.hover()
    page.wait_for_timeout(300)
    if page.locator("#st-feed .cvclose").count() != 1:
        failures.append("canvas: the close button is missing")
    # «Взять за основу»: the photo becomes the reference of the images capsule
    cells.first.locator("button", has_text="Взять за основу").click()
    page.wait_for_selector(".uthumbs img", timeout=3000)
    if page.locator("#st-feed.cv").count():
        failures.append("canvas: it must be dismissed after taking the photo as a reference")
    # editor batch
    page.evaluate("location.hash = '#editor'")
    page.wait_for_selector('.pp2[title="Количество фото"]')
    # long video
    page.evaluate("location.hash = '#video'")
    page.wait_for_selector('.pp2[title="Длительность"]')
    short = price_of(page)
    pick(page, "Длительность", "30")
    if "30 сек" not in page.inner_text('.pp2[title="Длительность"] > .ibtn') or price_of(page) <= short:
        failures.append(f"video: 30 s price {price_of(page)} is not above the 5 s price {short}")
    page.fill("#st-prompt", "океан")
    page.click("#st-go")
    page.wait_for_timeout(400)
    if not any('name="duration"\r\n\r\n30' in p for p in posts):
        failures.append("video: the request does not carry duration=30: ")
    # catalog: one ACE-Step card
    page.evaluate("location.hash = '#models'")
    page.wait_for_selector(".mcard")
    ace = page.locator(".mcard", has_text="ACE-Step Music")
    if ace.count() != 1 or "от" not in ace.inner_text():
        failures.append(f"models: {ace.count()} ACE-Step cards (expected one with 'от')")
    # support page
    page.evaluate("location.hash = '#support'")
    page.wait_for_selector(".sup")
    if "контакты будут добавлены" in page.inner_text("main") or not page.locator('.sup a[href^="https://t.me/"]').count():
        failures.append("support: placeholder text or missing Telegram link")
    if errors:
        failures.append(f"functional: page errors {errors}")
    page.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    failures = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel or None)
        for label, size in (("desktop", {"width": 1366, "height": 768}), ("mobile", {"width": 390, "height": 760})):
            ctx = browser.new_context(viewport=size)
            ctx.add_init_script(SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/studio#images")
            page.wait_for_selector(".ucomposer")
            for key, title in MODES:
                page.evaluate("k => { location.hash = '#' + k }", key)
                page.wait_for_selector(".ucomposer .ucomp-bar #st-go")
                page.fill("#st-prompt", "тест")  # the send button replaces the mic only once there is text
                page.wait_for_timeout(450)
                box = page.evaluate(RECT, ".ucomposer")
                checks = {"ucomposer": box, "ubar": page.evaluate(RECT, ".ucomposer .ucomp-bar"), "send": page.evaluate(RECT, "#st-go"),
                          "model": page.evaluate(RECT, ".ucomposer .ucomp-bar .mpick"), "price": page.evaluate(RECT, ".ucomposer .uprow")}
                tag = f"{label}/{title}"
                if label == "desktop" and box["w"] < 500:
                    failures.append(f"{tag}: .ucomposer is {box['w']:.0f}px wide")
                for name, r in checks.items():
                    if r is None or r["w"] <= 0 or r["h"] <= 0:
                        failures.append(f"{tag}: {name} is empty")
                    elif r["l"] < -1 or r["r"] > r["vw"] + 1 or r["t"] < -1 or r["b"] > r["vh"] + 1:
                        failures.append(f"{tag}: {name} is outside the viewport {r}")
                send = checks["send"]
                if send and (abs(send["w"] - 36) > 1 or abs(send["h"] - 36) > 1):
                    failures.append(f"{tag}: send button is {send['w']:.0f}x{send['h']:.0f}, expected 36x36")
                print(f"{tag}: capsule {box['w']:.0f}x{box['h']:.0f}, send {send['w']:.0f}x{send['h']:.0f}")
                if args.shots:
                    os.makedirs(args.shots, exist_ok=True)
                    page.screenshot(path=os.path.join(args.shots, f"{label}-{key}.png"))
            if errors:
                failures.append(f"{label}: page errors {errors}")
            page.close()
        functional(browser, base, failures)
        browser.close()
    server.shutdown()
    print("FAIL" if failures else "OK")
    for line in failures:
        print(" -", line)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
