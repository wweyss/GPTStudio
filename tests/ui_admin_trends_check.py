"""Headless-browser check (not part of `unittest discover`) of: the needs_review plate, Seedream 5.5 reference price, the sliding
capsule indicators, the rotating hero cards of landing.html.

    python tests/ui_admin_trends_check.py [--channel msedge] [--shots DIR]

Serves app.html / landing.html with a mocked API (no network, no paid calls).
"""
import argparse
import http.server
import json
import os
import re
import sys
import threading
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import models_catalog as mc  # noqa: E402
from pricing import fixed_price, ref_surcharge_usd  # noqa: E402

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001249444154789c633cc1c5c5c0c0c0c40006000b3800e03193e22f0000000049454e44ae426082")
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
CARDS = {}   # id -> admin card (mock database)
STATE = {"review": True, "nid": 0}
SKIP_TOUR = "try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}"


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
        if spec.kind in ("image", "video", "edit"):
            item.update(mc.ref_caps(spec))
        if spec.ref_input_usd > 0:
            item["refprices"] = [fixed_price(usd + ref_surcharge_usd(spec.ref_input_usd, n), Decimal(90), spec.category) for n in range(mc.ref_limit(spec) + 1)]
        if spec.group:
            item["group"], item["seconds"] = spec.group, spec.duration
        items.append(item)
    return {"ok": True, "items": items, "edit_presets": [{"key": k, "label": v[0], "needs_text": v[2]} for k, v in mc.EDIT_ACTIONS.items()]}


def public(card):
    out = {k: card[k] for k in ("id", "placement", "kind", "title", "badge", "category", "description", "prompt", "model", "official", "sort_order")}
    out.update(mode="video" if card["kind"] == "video" else "image", label=card["badge"], mime="image/png",
               media_url=f"/api/public/site-trends/{card['id']}/media", enabled=card["enabled"])
    if card["kind"] == "before_after":
        out["before_url"] = f"/api/public/site-trends/{card['id']}/media?part=before"
    return out


def field(body, name):
    m = re.search(rb'name="%s"\r\n\r\n(.*?)\r\n--' % name.encode(), body, re.S)
    return m.group(1).decode() if m else None


class Handler(http.server.BaseHTTPRequestHandler):
    def send(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_GET(self):
        path = self.path.split("#")[0]
        if path in ("/", "/studio", "/app.html"):
            return self.send(200, open(os.path.join(ROOT, "app.html"), "rb").read(), "text/html; charset=utf-8")
        if path in ("/landing", "/landing.html"):
            return self.send(200, open(os.path.join(ROOT, "landing.html"), "rb").read(), "text/html; charset=utf-8")
        if path.startswith("/api/public/site-trends/") and "/media" in path:
            return self.send(200, PNG, "image/png")
        if path.startswith("/api/public/site-trends"):
            pl = "hero" if "placement=hero" in path else "trend"
            return self.send(200, {"ok": True, "items": [public(c) for c in sorted(CARDS.values(), key=lambda c: c["sort_order"]) if c["placement"] == pl and c["enabled"]]})
        if path.startswith("/api/web/admin/site-trends"):
            pl = "hero" if "placement=hero" in path else "trend"
            return self.send(200, {"ok": True, "items": [public(c) for c in sorted(CARDS.values(), key=lambda c: c["sort_order"]) if c["placement"] == pl],
                                   "models": [{"key": s.key, "name": s.title, "kind": s.kind} for s in mc.CATALOG if s.kind in ("image", "video")]})
        if path.startswith("/api/auth/me"):
            return self.send(200, {"ok": True, "csrf": "x", "enhance_prices": {"fast": 1, "creative": 2},
                                   "user": {"id": "1", "name": "Админ", "paid": 500, "bonus": 20, "telegram_linked": True, "history_retention": "30d", "is_admin": True}})
        if path.startswith("/api/miniapp/catalog"):
            return self.send(200, catalog())
        if path.startswith("/api/auth/methods"):
            return self.send(200, {"ok": True, "methods": {"email": True, "telegram": True, "yandex": False}})
        if path.startswith("/api/web/topup"):
            return self.send(200, {"ok": True, "bot": "GPTStudio_bot", "channel": "", "methods": {"stars": True}, "packages": []})
        if path.startswith("/api/miniapp/history"):
            items = [{"id": "00000000-0000-0000-0000-000000000009", "action": "generate", "model": "seedream55", "model_name": "Seedream 5.5", "prompt": "кот",
                      "status": "needs_review", "provider": "fal.ai", "credits": None, "refunded": False, "created_at": "2026-01-01T10:00:00+00:00",
                      "files": [], "text": None, "error": None}] if STATE["review"] else []
            return self.send(200, {"ok": True, "items": items, "next": None})
        return self.send(200, {"ok": True})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/api/web/support"):
            STATE["ticket"] = json.loads(body or b"{}")
            return self.send(200, {"ok": True})
        if self.path.startswith("/api/web/admin/site-trends"):
            STATE["nid"] += 1
            card = {"id": STATE["nid"], "placement": field(body, "placement"), "kind": field(body, "kind"), "title": field(body, "title"),
                    "badge": field(body, "badge") or "", "category": field(body, "category") or "", "description": field(body, "description") or "",
                    "prompt": field(body, "prompt") or "", "model": field(body, "model") or "", "official": field(body, "official") == "1",
                    "sort_order": int(field(body, "sort_order") or 0), "enabled": field(body, "enabled") != "0"}
            STATE["last_upload"] = len(body)
            CARDS[card["id"]] = card
            return self.send(201, {"ok": True, "item": public(card)})
        return self.send(202, {"ok": True})

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        card = CARDS.get(int(self.path.rsplit("/", 1)[1]))
        if not card:
            return self.send(404, {"ok": False})
        for name in ("title", "badge", "category", "description", "prompt", "model", "kind"):
            if field(body, name) is not None:
                card[name] = field(body, name)
        if field(body, "enabled") is not None:
            card["enabled"] = field(body, "enabled") != "0"
        if field(body, "sort_order") is not None:
            card["sort_order"] = int(field(body, "sort_order"))
        return self.send(200, {"ok": True, "item": public(card)})

    def do_DELETE(self):
        CARDS.pop(int(self.path.rsplit("/", 1)[1]), None)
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
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h}"
            ctx = browser.new_context(viewport={"width": w, "height": h})
            ctx.add_init_script(SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            # 1. needs_review plate
            STATE["review"] = True
            page.goto(base + "/studio#images")
            page.wait_for_selector(".cvreview", timeout=5000)
            plate = page.locator(".cvreview")
            box = plate.bounding_box()
            if not box or box["x"] < 0 or box["x"] + box["width"] > w + 1 or "занимает больше обычного" not in plate.inner_text():
                failures.append(f"{tag}: review plate missing or out of the viewport: {box}")
            if shots:
                page.screenshot(path=os.path.join(shots, f"{tag}-review.png"))
            page.click(".cvreview button")
            page.wait_for_timeout(300)
            t = STATE.get("ticket") or {}
            if t.get("kind") != "job_review" or t.get("job_id") != "00000000-0000-0000-0000-000000000009":
                failures.append(f"{tag}: support ticket was not sent: {t}")
            STATE["review"] = False
            # 2. Seedream 5.5 price with 1..3 photos
            page.goto(base + "/studio#images")
            page.wait_for_selector("#st-price")
            page.evaluate("""() => { const d=state.drafts.images||(state.drafts.images={prompt:'',model:'',preset:'',files:[]}); d.model='seedream55'; route(); }""")
            page.wait_for_timeout(400)
            prices = []
            spec = mc.ALL["seedream55"]
            for n in range(0, 4):
                page.evaluate("""n => { const d=state.drafts.images; d.files=Array.from({length:n},(_, i)=>new File([new Uint8Array([1])],'p'+i+'.png',{type:'image/png'})); if(window.__sync)window.__sync(); }""", n)
                page.evaluate("() => { const b=document.querySelector('.ucomp'); }")
                # re-render the price through the same code path the file picker uses
                page.evaluate("() => route()")
                page.wait_for_timeout(250)
                prices.append(int("".join(c for c in page.inner_text("#st-price").split("(")[0] if c.isdigit())))
            want = [fixed_price(spec.fallback_usd + ref_surcharge_usd(spec.ref_input_usd, n), Decimal(90), "image") for n in range(4)]
            if prices != want:
                failures.append(f"{tag}: seedream price with 0..3 photos {prices}, expected {want}")
            if shots:
                page.screenshot(path=os.path.join(shots, f"{tag}-seedream.png"))
            # 3. capsule indicator slides and the capsule height eases
            page.goto(base + "/studio#chat")
            page.click(".wstart")  # the mode capsule appears together with the composer after «Начать общение»
            page.wait_for_selector(".umodes .uind")
            before = page.evaluate("() => document.querySelector('.uind').getBoundingClientRect().left")
            page.evaluate("() => { document.querySelectorAll('.umodes button')[2].click() }")
            page.wait_for_timeout(60)
            mid = page.evaluate("() => document.querySelector('.uind').getBoundingClientRect().left")
            page.wait_for_timeout(500)
            after = page.evaluate("() => document.querySelector('.uind').getBoundingClientRect().left")
            if not (before != after and (mid != after)):
                failures.append(f"{tag}: capsule indicator did not glide ({before}, {mid}, {after})")
            page.goto(base + "/studio#voice")
            page.wait_for_selector(".vseg .vind")
            page.evaluate("() => document.querySelectorAll('.vseg-b')[1].click()")
            page.wait_for_selector(".vseg .vind")
            page.wait_for_timeout(500)
            on = page.evaluate("() => { const a=document.querySelector('.vseg-b.on').getBoundingClientRect(), i=document.querySelector('.vind').getBoundingClientRect(); return Math.abs(a.left-i.left)<2 && Math.abs(a.width-i.width)<2 }")
            if not on:
                failures.append(f"{tag}: sub-mode indicator is not under the active tab")
            # (the unified admin catalog, import and the trends / hero pool are covered by tests/ui_trends_launch_check.py)
            # 5. landing: rotation of the floating hero cards
            page.goto(base + "/landing")
            page.wait_for_selector("#hbg .fc")
            page.wait_for_timeout(300)
            if w > 700:
                first = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].map(f => f.cur && f.cur.id)")
                page.wait_for_timeout(8500)
                second = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].map(f => f.cur && f.cur.id)")
                if first == second:
                    failures.append(f"{tag}: hero cards did not rotate: {first}")
                layers = page.evaluate("() => Math.max(...[...document.querySelectorAll('#hbg .fc')].map(f => f.querySelectorAll('.fl').length))")
                if layers > 2:
                    failures.append(f"{tag}: stale hero layers are not removed ({layers})")
                # hover pauses the rotation
                page.evaluate("() => { window.__f = document.querySelector('#hbg .fc'); }")
                page.hover("#hbg .fc >> nth=0", force=True)
                snap = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].map(f => f.cur && f.cur.id)")
                page.wait_for_timeout(4200)
                snap2 = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].map(f => f.cur && f.cur.id)")
                if snap != snap2:
                    failures.append(f"{tag}: hero rotation did not pause on hover")
            if shots:
                page.screenshot(path=os.path.join(shots, f"{tag}-landing.png"))
            if errors:
                failures.append(f"{tag}: page errors: {errors[:3]}")
            ctx.close()
            CARDS.clear()
        browser.close()
    print("FAIL" if failures else "OK")
    for f in failures:
        print(" -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="")
    ap.add_argument("--shots", default="")
    sys.exit(run(ap.parse_args()))
