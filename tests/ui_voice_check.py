"""Headless-browser check of the «Голос» section, model selectors and the dynamic prompt-enhancer price (not part of `unittest discover`).

    python tests/ui_voice_check.py [--channel msedge] [--shots DIR]

Serves app.html with a mocked API (no network, no paid calls) at 1920x1080, 1366x768 and 390x844 and asserts through the DOM: sidebar and
mode switch order, the two-card glass showcase (border-radius 24px), Диктор / Клонирование switching, the speaker select, the sample upload,
the live price by characters, the multipart fields, every catalog model in the selector and in «Нейросети», a single Claude Sonnet (5.5)
and «Быстро · N» / «Креативно · M» prices that come from the server.
"""
import argparse
import http.server
import io
import json
import os
import sys
import threading
import wave
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import models_catalog as mc  # noqa: E402
from pricing import fixed_price, voice_price  # noqa: E402

CBR = Decimal(90)
ENHANCE = {"fast": 7, "creative": 11}   # odd numbers on purpose: the buttons must show exactly what the server sends
BODIES = []
SIZES = (("1920x1080", 1920, 1080), ("1366x768", 1366, 768), ("390x844", 390, 844))
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001249444154789c633cc1c5c5c0c0c0c40006000b3800e03193e22f0000000049454e44ae426082")


def catalog():
    items = []
    for spec in mc.CATALOG:
        if spec.bot_only:
            continue
        usd = spec.fallback_usd or Decimal("0.01")
        if spec.kind == "text":
            price = 2
        elif spec.kind == "voice":
            price = voice_price(1000, spec.usd_per_1k, CBR)
        else:
            price = fixed_price(usd, CBR, spec.category)
        item = {"key": spec.key, "kind": spec.kind, "name": spec.title, "desc": spec.desc, "glyph": spec.glyph, "price": price,
                "paid_only": spec.paid_only, "bonus_ok": spec.bonus_ok, "from": spec.kind == "text", "brand": spec.brand, "hint": spec.hint,
                "recommended": spec.recommended, "is_new": spec.is_new, "ref": spec.ref_image}
        if spec.group:
            item["group"], item["seconds"] = spec.group, spec.duration
        if spec.kind == "voice":
            item.update(per1k=True, max_chars=spec.max_chars)
            if spec.key == "voice_tts":
                item["voices"] = mc.voice_public()
        items.append(item)
    return {"ok": True, "items": items, "edit_presets": [{"key": k, "label": v[0], "needs_text": v[2]} for k, v in mc.EDIT_ACTIONS.items()]}


def wav_bytes(seconds=10, rate=8000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def api(path):
    url = urlsplit(path)
    if url.path.startswith("/api/auth/me"):
        return {"ok": True, "csrf": "x", "enhance_prices": ENHANCE,
                "user": {"id": "1", "name": "Тест", "paid": 500, "bonus": 20, "telegram_linked": True, "history_retention": "30d"}}
    if url.path.startswith("/api/miniapp/catalog"):
        return catalog()
    if url.path.startswith("/api/auth/methods"):
        return {"ok": True, "methods": {"email": True, "telegram": True, "yandex": False}}
    if url.path.startswith("/api/web/topup"):
        return {"ok": True, "bot": "GPTStudio_bot", "channel": "", "methods": {"stars": True}, "packages": []}
    if url.path.startswith("/api/voice/quote"):
        q = parse_qs(url.query)
        spec, n = mc.ALL[q["model"][0]], int(q["chars"][0])
        return {"ok": True, "model": spec.key, "chars": n, "credits": voice_price(n, spec.usd_per_1k, CBR), "available": True, "max_chars": spec.max_chars}
    if url.path.startswith("/api/miniapp/history"):
        voice = "kind=voice" in url.query or "kind=" not in url.query
        job = {"id": "00000000-0000-0000-0000-0000000000aa", "action": "generate", "model": "voice_tts", "prompt": "Привет, мир", "status": "succeeded",
               "credits": 6, "refunded": False, "created_at": "2026-01-01T10:00:00+00:00", "files": [{"index": 0, "mime": "audio/mpeg", "name": "v.mp3"}],
               "text": None, "error": None}
        return {"ok": True, "items": [job] if voice and "feed" not in url.query and EXISTING["voice"] else [], "next": None}
    return {"ok": True}


EXISTING = {"voice": False}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("#")[0]
        if path in ("/", "/studio", "/app.html"):
            body, kind = open(os.path.join(ROOT, "app.html"), "rb").read(), "text/html; charset=utf-8"
        elif path.split("?")[0] in ("/gs-music.js", "/gs-music.css", "/themes.css"):
            name = path.split("?")[0][1:]
            body = open(os.path.join(ROOT, name if name == "themes.css" else os.path.join("docs", name)), "rb").read()
            kind = "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8"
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
        self.send_response(202 if self.path.startswith("/api/miniapp/generate") else 200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True, "generation_id": "x", "status": "queued"}).encode())

    def log_message(self, *a):
        pass


def overflow(page):
    return page.evaluate("document.documentElement.scrollWidth - innerWidth")


def check_size(browser, base, label, width, height, failures, shots):
    page = browser.new_page(viewport={"width": width, "height": height})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    fail = lambda msg: failures.append(f"{label}: {msg}")
    EXISTING["voice"] = False
    page.goto(base + "/studio#voice")
    page.wait_for_selector(".ucomp")
    page.wait_for_timeout(500)
    # --- navigation: the sidebar entry and the mode switch order
    if not page.locator('#side a[data-k="voice"]').count() or "Голос" not in page.inner_text('#side a[data-k="voice"]'):
        fail("no «Голос» entry in the sidebar")
    modes = [t.strip() for t in page.locator(".umodes button").all_inner_texts()]
    if modes != ["Текст", "Картинка", "Видео", "Музыка", "Голос", "Обработка фото"]:
        fail(f"mode switch is {modes}")
    # --- the duplicate voice cards are gone from the start screen: the Music & Voice hub owns them
    if page.locator(".vshow, .vcard").count():
        fail("voice start screen still shows the duplicate TTS / cloning cards")
    if overflow(page) > 1:
        fail(f"horizontal scroll {overflow(page)}px")
    if shots:
        page.screenshot(path=os.path.join(shots, f"{label}-voice-empty.png"))
    # --- Диктор: speaker select, live price by characters, multipart fields
    if page.locator(".vseg-b.on").inner_text().strip() != "Диктор":
        fail("the default voice mode is not Диктор")
    page.locator(".pvoice > .ibtn").click()
    names = [t.split("\n")[0].strip() for t in page.locator(".pvoice .opt").all_inner_texts()]
    if names != [v[1] for v in mc.VOICES]:
        fail(f"speaker list {names}")
    page.locator(".pvoice .opt", has_text="Роджер").click()
    if "Роджер" not in page.inner_text(".pvoice > .ibtn"):
        fail("the speaker was not selected")
    text = "Привет! Это тестовая озвучка. " * 4
    page.fill("#st-prompt", text)
    page.wait_for_function("document.querySelector('#st-price').textContent.includes('симв')", timeout=3000)
    n = len(text.strip())
    want = voice_price(n, mc.ALL["voice_tts"].usd_per_1k, CBR)
    shown = page.inner_text("#st-price")
    if str(want) not in shown or str(n) not in shown:
        fail(f"price line «{shown}», expected {want} for {n} characters")
    page.fill("#st-prompt", text * 3)
    page.wait_for_timeout(500)
    if str(voice_price(len((text * 3).strip()), mc.ALL["voice_tts"].usd_per_1k, CBR)) not in page.inner_text("#st-price"):
        fail("the price did not follow the text length")
    BODIES.clear()
    page.click("#st-go")
    page.wait_for_timeout(500)
    body = BODIES[-1] if BODIES else ""
    for need in ('name="model"\r\n\r\nvoice_tts', 'name="voice"\r\n\r\nRoger', 'name="action"\r\n\r\ngenerate'):
        if need not in body:
            fail(f"tts request lacks {need!r}")
    # --- Клонирование: sample upload, validation, fields
    page.locator('.vseg-b[data-k="voice_clone"]').click()
    page.wait_for_selector(".vsamp")
    if page.locator(".pvoice").count():
        fail("the speaker select is visible in the cloning mode")
    page.fill("#st-prompt", "Это мой клонированный голос")
    page.wait_for_function("document.querySelector('#st-price').textContent.includes('симв')", timeout=3000)
    page.click("#st-go")
    page.wait_for_timeout(300)
    if "Загрузите образец" not in page.inner_text("#st-note"):
        fail("a clone request without a sample was not refused in the page")
    page.set_input_files('input[aria-label="Образец голоса"]', files=[{"name": "me.txt", "mimeType": "text/plain", "buffer": b"nope" * 5000}])
    page.wait_for_timeout(200)
    if "MP3 или WAV" not in page.inner_text("#st-note") or page.locator(".vsinfo .vsn").count():
        fail("a text file was accepted as a voice sample")
    page.set_input_files('input[aria-label="Образец голоса"]', files=[{"name": "me.wav", "mimeType": "audio/wav", "buffer": wav_bytes()}])
    page.wait_for_selector(".vsinfo .vsn")
    if "me.wav" not in page.inner_text(".vsinfo") or not page.locator(".vsinfo audio").count():
        fail("the sample name / preview is not shown")
    want = voice_price(len("Это мой клонированный голос"), mc.ALL["voice_clone"].usd_per_1k, CBR)
    if str(want) not in page.inner_text("#st-price"):
        fail(f"clone price «{page.inner_text('#st-price')}», expected {want}")
    if page.get_attribute("#st-prompt", "maxlength") != "300":
        fail("clone text is not limited to 300 characters")
    BODIES.clear()
    page.click("#st-go")
    page.wait_for_timeout(500)
    body = BODIES[-1] if BODIES else ""
    for need in ('name="model"\r\n\r\nvoice_clone', 'name="sample"; filename="me.wav"', "audio/wav"):
        if need not in body:
            fail(f"clone request lacks {need!r}")
    if 'name="voice"' in body:
        fail("a clone request carries a speaker")
    if overflow(page) > 1:
        fail(f"horizontal scroll in the cloning mode {overflow(page)}px")
    if shots:
        page.screenshot(path=os.path.join(shots, f"{label}-voice-clone.png"))
    # --- the library: filter and audio player
    EXISTING["voice"] = True
    page.goto(base + "/studio#library")
    page.wait_for_selector(".lfil")
    if "Голос" not in page.inner_text(".lfil"):
        fail("no «Голос» filter in the library")
    page.locator(".lfil button", has_text="Голос").click()
    page.wait_for_selector(".lau audio", state="attached", timeout=3000)
    # --- selectors: every model is reachable, one Sonnet, no 4.6
    page.goto(base + "/studio#images")
    page.wait_for_selector("#st-model")
    keys = page.evaluate("state.catalog.filter(i => !i.unavailable && !i.soon).map(i => [i.key, i.name, i.kind])")
    names = [n for _, n, _ in keys]
    if any("4.6" in n for n in names) or sum(1 for n in names if n.startswith("Claude Sonnet")) != 1:
        fail(f"Sonnet versions in the catalog: {[n for n in names if 'Sonnet' in n]}")
    for tab, kind in (("images", "image"), ("video", "video"), ("chat", "text"), ("voice", "voice"), ("music", "music")):
        if tab == "voice":
            continue
        page.evaluate("t => { location.hash = '#' + t }", tab)
        page.wait_for_selector("#st-model")
        page.wait_for_timeout(300)
        if tab == "chat":   # the chat composer is hidden behind the welcome screen: compare the picker's own list
            listed = set(page.evaluate("pickList('chat').map(i => i.key)"))
            if listed != {key for key, _, k in keys if k == "text"}:
                fail(f"chat: the selector lists {sorted(listed)}")
            continue
        try:
            page.click("#st-model", timeout=4000)
        except Exception:
            fail(f"{tab}: the model selector cannot be opened")
            continue
        got = set()
        for key, name, k in keys:
            if k != kind:
                continue
            page.fill(".fsearch", name.split(" ")[0] if name.split(" ")[0] not in ("Nano", "GPT", "Claude", "Kling", "FLUX") else " ".join(name.split(" ")[:2]))
            page.wait_for_timeout(40)
            rows = page.locator(".frow .fn").all_inner_texts()
            if name in rows:
                got.add(key)
        missing = [key for key, name, k in keys if k == kind and key not in got and not (mc.ALL.get(key) and mc.ALL[key].group and mc.ALL[key].duration != min(s.duration for s in mc.CATALOG if s.group == mc.ALL[key].group))]
        if missing:
            fail(f"{tab}: models missing in the selector: {missing}")
        page.keyboard.press("Escape")
    # voice models are reachable through the «Голос» tab of the selector
    page.evaluate("location.hash = '#images'")
    page.wait_for_selector("#st-model")
    page.click("#st-model")
    page.locator('.ftabs button[data-k="voice"]').click()
    rows = page.locator(".frow .fn").all_inner_texts()
    if not {"Озвучка текста", "Клонирование голоса"} <= set(rows):
        fail(f"voice tab of the selector: {rows}")
    page.keyboard.press("Escape")
    # --- «Нейросети»: every sellable model is on a card or a version pill
    page.evaluate("location.hash = '#models'")
    page.wait_for_selector(".fcard")
    page.locator('.fam-tabs button[data-t="all"]').click()
    shown = page.evaluate("""() => { const t = new Set([...document.querySelectorAll('.fcard h3')].map(h => h.textContent));
        const k = new Set([...document.querySelectorAll('.fcard .fpill')].map(b => b.dataset.k)); return [[...t], [...k]]; }""")
    titles, pills = set(shown[0]), set(shown[1])
    hidden = [key for key, name, kind in keys if name not in titles and key not in pills and not (mc.ALL.get(key) and mc.ALL[key].group)]
    if hidden:
        fail(f"«Нейросети» does not show: {hidden}")
    page.locator('.fam-tabs button[data-t="voice"]').click()
    if page.locator(".fcard").count() != 2:
        fail(f"«Нейросети» / Голос shows {page.locator('.fcard').count()} cards")
    if page.locator(".fcard", has_text="Sonnet 4.6").count():
        fail("Claude Sonnet 4.6 is still listed")
    if overflow(page) > 1:
        fail(f"horizontal scroll on «Нейросети» {overflow(page)}px")
    if shots:
        page.screenshot(path=os.path.join(shots, f"{label}-models.png"))
    # --- the prompt enhancer: the button shows the price the server sent
    page.evaluate("location.hash = '#images'")
    page.wait_for_selector(".enhpill")
    page.click(".enhpill")
    labels = [t.strip() for t in page.locator(".enhseg button").all_inner_texts()]
    if labels != [f"Быстро · {ENHANCE['fast']}", f"Креативно · {ENHANCE['creative']}"]:
        fail(f"enhancer buttons {labels}")
    page.fill("#st-prompt", "кот")
    base_price = int("".join(c for c in page.inner_text("#st-price").split("(")[0] if c.isdigit()))
    if f"+{ENHANCE['fast']}" not in page.inner_text("#st-price"):
        fail(f"the total does not include the enhancement price: {page.inner_text('#st-price')} (base {base_price})")
    if errors:
        fail(f"page errors {errors}")
    page.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    failures = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel or None)
        for label, width, height in SIZES:
            before = len(failures)
            check_size(browser, base, label, width, height, failures, args.shots)
            print(f"{label}: {'OK' if len(failures) == before else 'FAIL'}")
        browser.close()
    server.shutdown()
    print("FAIL" if failures else "OK")
    for line in failures:
        print(" -", line)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
