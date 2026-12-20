"""Headless-browser check (not part of `unittest discover`) of the unified trends catalog: the live pool of the Studio start screen,
the Trends section, the landing hero, compact glass result buttons + model badge, thin scrollbars, the per-model prompt counter and the admin.

    python tests/ui_trends_launch_check.py --package path/to/trends.zip [--channel msedge] [--shots DIR]

Serves app.html / landing.html with a mocked API (no network, no paid calls). With --package the 27 real launch cards are parsed through
trend_import (the parser of the admin import); without it 27 synthetic cards are used.
"""
import argparse
import http.server
import json
import os
import sys
import threading
import urllib.parse
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import models_catalog as mc  # noqa: E402
import trend_import as ti  # noqa: E402
from pricing import fixed_price  # noqa: E402

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000002000000020802000000fdd49a730000001249444154789c633cc1c5c5c0c0c0c40006000b3800e03193e22f0000000049454e44ae426082")
SKIP_TOUR = "try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}"
CARDS, MEDIA, STATE = [], {}, {"scopes": [], "imports": []}


def load_cards(package):
    if package:
        pkg = ti.Package(open(package, "rb").read())
        items, errors = ti.parse_items(pkg)
        assert not errors, errors
    else:
        items = [{"num": n, "title": f"Card {n}", "category": "A" if n % 2 else "B", "description": "", "badge": "Nano Banana Pro", "prompt": "prompt " * 20,
                  "model": "banana_pro", "reference_count": 1, "kind": "image", "media": PNG, "media_mime": "image/png", "before": None, "sort_order": n * 10}
                 for n in range(1, 28)]
    for n, it in enumerate(items, 1):
        MEDIA[(n, "media")] = (it["media"], it["media_mime"])
        if it.get("before"):
            MEDIA[(n, "before")] = (it["before"], it["before_mime"])
        CARDS.append({"id": n, "placement": "trend", "kind": it["kind"], "title": it["title"], "badge": it["badge"], "category": it["category"],
                      "description": it["description"], "prompt": it["prompt"], "model": it["model"], "mode": "image", "label": it["badge"], "official": False,
                      "mime": it["media_mime"], "sort_order": it["sort_order"], "in_trends": True, "in_hero": True, "refs": it["reference_count"],
                      "ref_id": f"launch-{it['num']:02d}", "enabled": True, "mine": n <= 20, "manual": False, "disabled_reason": "",
                      "media_url": f"/api/public/site-trends/{n}/media?v=1",
                      **({"before_url": f"/api/public/site-trends/{n}/media?part=before&v=1"} if it.get("before") else {})})


def catalog():
    out = []
    for spec in mc.CATALOG:
        if spec.bot_only:
            continue
        usd = spec.fallback_usd or Decimal("0.01")
        item = {"key": spec.key, "kind": spec.kind, "name": spec.title, "desc": spec.desc, "glyph": spec.glyph,
                "price": fixed_price(usd, Decimal(90), spec.category) if spec.kind != "text" else 2, "paid_only": spec.paid_only, "bonus_ok": spec.bonus_ok,
                "from": spec.kind == "text", "brand": spec.brand, "hint": spec.hint, "recommended": spec.recommended, "is_new": spec.is_new, "ref": spec.ref_image}
        if spec.kind in ("image", "video", "edit"):
            item.update(mc.ref_caps(spec))
            item["maxprompt"] = mc.prompt_cap(spec)
        if spec.group:
            item["group"], item["seconds"] = spec.group, spec.duration
        out.append(item)
    return {"ok": True, "items": out, "edit_presets": [{"key": k, "label": v[0], "needs_text": v[2]} for k, v in mc.EDIT_ACTIONS.items()]}


def public(card):
    return {k: v for k, v in card.items() if k not in ("enabled", "mine", "manual", "disabled_reason")}


class Handler(http.server.BaseHTTPRequestHandler):
    def send(self, status, body, kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        path, qs = url.path, urllib.parse.parse_qs(url.query)
        if path in ("/", "/studio", "/app.html"):
            return self.send(200, open(os.path.join(ROOT, "app.html"), "rb").read(), "text/html; charset=utf-8")
        if path in ("/landing", "/landing.html"):
            return self.send(200, open(os.path.join(ROOT, "landing.html"), "rb").read(), "text/html; charset=utf-8")
        if path.startswith("/api/public/site-trends/") and path.endswith("/media"):
            n = int(path.split("/")[4])
            data, mime = MEDIA.get((n, "before" if qs.get("part") == ["before"] else "media"), (PNG, "image/png"))
            return self.send(200, data, mime)
        if path == "/api/public/site-trends":
            key = "in_hero" if qs.get("placement") == ["hero"] else "in_trends"
            return self.send(200, {"ok": True, "items": [public(c) for c in sorted(CARDS, key=lambda c: c["sort_order"]) if c[key] and c["enabled"]]})
        if path == "/api/public/trends":
            return self.send(200, {"ok": True, "items": []})
        if path == "/api/web/admin/site-trends":
            scope = (qs.get("scope") or ["all"])[0]
            STATE["scopes"].append(scope)
            rows = [c for c in CARDS if scope == "all" or c["mine"]]
            return self.send(200, {"ok": True, "items": rows, "models": [{"key": s.key, "name": s.title, "kind": s.kind, "max_prompt": mc.prompt_cap(s)}
                                                                        for s in mc.CATALOG if s.kind in ("image", "video")]})
        if path == "/api/web/admin/trend-submissions":
            return self.send(200, {"ok": True, "items": [{"id": "00000000-0000-0000-0000-000000000001", "kind": "image", "model": "Seedream 5.5", "prompt": "cat", "created_at": "2026-12-15T10:00:00+00:00",
                                                          "media_url": "/api/public/site-trends/1/media"}]})
        if path.startswith("/api/auth/me"):
            return self.send(200, {"ok": True, "csrf": "x", "enhance_prices": {"fast": 1, "creative": 2},
                                   "user": {"id": "1", "name": "Admin", "paid": 500, "bonus": 20, "telegram_linked": True, "history_retention": "30d", "is_admin": True}})
        if path.startswith("/api/miniapp/catalog"):
            return self.send(200, catalog())
        if path.startswith("/api/auth/methods"):
            return self.send(200, {"ok": True, "methods": {"email": True, "telegram": True}})
        if path.startswith("/api/web/topup"):
            return self.send(200, {"ok": True, "bot": "x", "channel": "", "methods": {"stars": True}, "packages": []})
        if path.startswith("/api/miniapp/history"):
            return self.send(200, {"ok": True, "items": [], "next": None})
        return self.send(200, {"ok": True})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/api/web/admin/site-trends/import"):
            STATE["imports"].append(1)
            items = [{"ref": f"launch-{i:02d}", "title": c["title"], "action": "create", "reason": "", "kind": c["kind"], "model": c["model"], "model_name": c["badge"], "enabled": True, "disabled_reason": ""}
                     for i, c in enumerate(CARDS, 1)]
            return self.send(200, {"ok": True, "dry_run": True, "counts": {"create": len(items), "update": 0, "adopt": 0, "skip": 0, "conflict": 0, "error": 0, "disabled": 0}, "items": items})
        return self.send(202, {"ok": True})

    def do_PUT(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        return self.send(200, {"ok": True})

    def log_message(self, *a):
        pass


def run(args):
    from playwright.sync_api import sync_playwright
    load_cards(args.package)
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
            mobile = w < 700
            ctx = browser.new_context(viewport={"width": w, "height": h}, has_touch=mobile, is_mobile=mobile)
            ctx.add_init_script(SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            shot = lambda name: page.screenshot(path=os.path.join(shots, f"{tag}-{name}.png")) if shots else None  # noqa: E731
            fail = lambda msg: failures.append(f"{tag}: {msg}")  # noqa: E731

            # 1. Studio start screen: the old emoji stubs are gone, the live pool is there and rotates
            page.goto(base + "/studio#images")
            page.wait_for_selector(".lshow .tmas .tmc img", timeout=8000)
            page.wait_for_timeout(900)
            text = page.inner_text("body")
            for stub in ("Золотой дракон", "Акварельная кофейня", "Ретро-постер", "Идеи и тренды", "Кот-космонавт"):
                if stub in text:
                    fail(f"old stub still on the start screen: {stub}")
            n = page.locator(".lshow .tmas .tmc").count()
            if n != min(60, len(CARDS)):
                fail(f"start-screen masonry shows {n} cards")
            if not page.evaluate("() => [...document.querySelectorAll('.lshow img')].filter(i => i.getBoundingClientRect().top < innerHeight).every(i => i.complete && i.naturalWidth > 0)"):
                fail("a pool image did not load")
            if page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"):
                fail("horizontal overflow on the start screen")
            shot("studio-start")

            # 2. Trends: all cards of the catalog, shuffled on every open, lightbox with the three actions
            page.goto(base + "/studio#trends")
            page.wait_for_selector(".tmc", timeout=8000)
            page.wait_for_timeout(500)
            t1 = page.evaluate("() => [...document.querySelectorAll('.tmc')].map(c => c.getAttribute('aria-label'))")
            if len(t1) != len(CARDS):
                fail(f"Trends shows {len(t1)} of {len(CARDS)} cards")
            page.goto(base + "/studio#chat")
            page.goto(base + "/studio#trends")
            page.wait_for_selector(".tmc")
            page.evaluate("() => { _tpoolAt = 0 }")
            page.reload()
            page.wait_for_selector(".tmc")
            t2 = page.evaluate("() => [...document.querySelectorAll('.tmc')].map(c => c.getAttribute('aria-label'))")
            if t1 == t2:
                fail("Trends are not reshuffled between opens")
            if not page.locator(".tsug").count():
                fail("no «+ Предложить свой тренд» button")
            if page.locator(".tchips .uchip").count() < 3:
                fail("category chips are missing")
            shot("trends")
            pair = [c for c in CARDS if c["kind"] == "before_after"]
            target = (pair[0] if pair else CARDS[0])["title"]
            page.locator(".tmc", has=page.locator(f"b:text-is('{target}')")).first.click(force=True)
            if mobile:
                page.locator(".tmc", has=page.locator(f"b:text-is('{target}')")).first.click(force=True)
            page.wait_for_selector(".tlb.on", timeout=4000)
            labels = page.inner_text(".tlb-acts")
            for want in ("Применить со своим фото", "Повторить генерацию", "Скопировать промпт"):
                if want not in labels:
                    fail(f"lightbox lacks «{want}»")
            if pair and not page.locator(".tlb-ba input[type=range]").count():
                fail("before/after slider missing in the lightbox")
            shot("lightbox")
            page.click(".tlb-b.main")
            page.wait_for_timeout(700)
            if page.evaluate("() => location.hash") not in ("#images", "#editor") or not page.evaluate("() => (state.drafts.images||{}).prompt"):
                fail("«Применить» did not fill the Studio draft")
            if page.evaluate("() => (state.drafts.images||{}).files.length") != 0:
                fail("a template must never carry someone else's photo")

            # 3. chat welcome: the mode capsule is hidden until «Начать общение»
            page.goto(base + "/studio#chat")
            page.wait_for_selector(".wstart")
            vis = page.evaluate("() => { const e=document.querySelector('.umodes'); const s=getComputedStyle(e); return s.visibility!=='hidden' && +s.opacity>0 }")
            if vis:
                fail(".umodes is visible on the chat welcome screen")
            page.click(".wstart")
            page.wait_for_timeout(500)
            if not page.evaluate("() => { const s=getComputedStyle(document.querySelector('.umodes')); return s.visibility!=='hidden' && +s.opacity>0.9 }"):
                fail(".umodes did not appear after «Начать общение»")

            # 4. result canvas: five compact round glass buttons + close + model badge
            page.goto(base + "/studio#images")
            page.wait_for_selector("#st-prompt")
            page.evaluate("""() => { const j={id:'00000000-0000-0000-0000-0000000000aa',action:'generate',model:'banana_pro',model_name:'Nano Banana Pro',prompt:'cat',status:'succeeded',files:[{mime:'image/png'}]};
              const w=document.createElement('div');w.id='cvtest';w.style.cssText='position:fixed;inset:60px 60px auto 60px;height:420px;display:flex;justify-content:center;z-index:50';
              w.append(cvFrame(j,0,{mime:'image/png'},()=>{}));document.body.append(w);
              const v=cvFrame({...j,model:'seedance_flash',model_name:'Seedance 2.5 Flash'},0,{mime:'video/mp4'},null);v.style.marginLeft='20px';w.append(v); }""")
            page.hover("#cvtest .cvframe >> nth=0")
            page.wait_for_timeout(350)
            info = page.evaluate("""() => [...document.querySelectorAll('#cvtest .cvframe:first-child .cvic, #cvtest .cvframe:first-child .cvclose')].map(b => { const r=b.getBoundingClientRect(), s=getComputedStyle(b); return [Math.round(r.width), Math.round(r.height), s.borderRadius, s.backdropFilter || s.webkitBackdropFilter, b.getAttribute('aria-label')]; })""")
            icons = [i for i in info if i[4] != "Закрыть результат"]
            if len(icons) != 5 or len(info) != 6:
                fail(f"result buttons: {info}")
            for wd, ht, rad, bf, label in info:
                if (wd, ht) != (38, 38) or "blur(20px)" not in (bf or "") or float(rad.replace("px", "") or 0) < 19:
                    fail(f"button {label} is not a 38px round glass button: {wd}x{ht} {rad} {bf}")
            rows = page.evaluate("() => new Set([...document.querySelectorAll('#cvtest .cvframe:first-child .cvic')].map(b => Math.round(b.getBoundingClientRect().top))).size")
            if rows != 1:
                fail("result buttons are not in one row")
            page.hover("#cvtest .cvframe:first-child .cvic >> nth=1")
            page.wait_for_timeout(300)
            tip = page.evaluate("() => +getComputedStyle(document.querySelectorAll('#cvtest .cvframe:first-child .cvic')[1], '::after').opacity")
            if not mobile and tip < 0.9:
                fail("glass tooltip does not show on hover")
            badge = page.evaluate("() => { const f=document.querySelector('#cvtest .cvframe:first-child'); const b=f.querySelector('.cvmodel'); return [b.textContent, +getComputedStyle(b).opacity] }")
            if badge[0] != "Nano Banana Pro" or badge[1] < 0.9:
                fail(f"model badge: {badge}")
            page.hover("#cvtest .cvframe:nth-child(2)")
            page.wait_for_timeout(300)
            overlap = page.evaluate("""() => { const f=document.querySelector('#cvtest .cvframe:nth-child(2)'), b=f.querySelector('.cvmodel').getBoundingClientRect(), fr=f.getBoundingClientRect();
              return [f.querySelector('.cvmodel').textContent, Math.round(fr.bottom - b.bottom)] }""")
            if overlap[0] != "Seedance 2.5 Flash" or overlap[1] < 50:
                fail(f"video badge may overlap the player controls: {overlap}")
            shot("result-buttons")
            page.evaluate("() => document.getElementById('cvtest').remove()")

            # 5. scrollbars: 6px on the prompt field and the page, transparent track
            sb = page.evaluate("""() => { const ta=document.querySelector('#st-prompt'); return [getComputedStyle(ta,'::-webkit-scrollbar').width, getComputedStyle(document.body,'::-webkit-scrollbar').width, getComputedStyle(ta,'::-webkit-scrollbar-thumb').backgroundColor, getComputedStyle(ta,'::-webkit-scrollbar-thumb').borderRadius] }""")
            if sb[0] != "6px" or sb[1] != "6px" or "255, 255, 255, 0.16" not in sb[2]:
                fail(f"scrollbars are not thin glass: {sb}")

            # 6. the character counter follows the chosen model
            def counter(model, kind):
                page.evaluate("([m, k]) => { const d=draftOf(k); d.model=m; route(); }", [model, kind])
                page.wait_for_selector("#st-len")
                page.wait_for_timeout(200)
                return page.inner_text("#st-len"), page.evaluate("() => document.querySelector('#st-prompt').maxLength")
            for model, kind, cap in (("kling_5", "video", 2500), ("veo31", "video", 4000), ("kling_image", "images", 2500), ("banana_pro", "images", 4000), ("seedream55", "images", 4000), ("flux31", "images", 4000)):
                page.goto(base + f"/studio#{kind}")
                page.wait_for_selector("#st-prompt")
                txt, ml = counter(model, kind)
                if f"/ {cap}" not in txt or ml != cap:
                    fail(f"{model}: counter {txt!r}, maxLength {ml}, expected {cap}")
            page.fill("#st-prompt", "x" * 120)
            if "120 / 4000" not in page.inner_text("#st-len"):
                fail("the counter does not follow typing")
            shot("counter")

            # 7. admin: unified catalog
            page.goto(base + "/studio#admin")
            page.wait_for_selector(".admform", timeout=6000)
            page.wait_for_selector(".admrow")
            if "Мои карточки" not in page.inner_text(".vseg-b.on >> nth=1") and not page.locator(".admtools .vseg-b.on:has-text('Мои карточки')").count():
                fail("«Мои карточки» is not the default scope")
            if STATE["scopes"][:1] != ["mine"]:
                fail(f"admin list did not request scope=mine: {STATE['scopes']}")
            rows_n = page.locator(".admrow").count()
            if rows_n != 20:
                fail(f"«Мои карточки» shows {rows_n}, expected 20")
            if page.locator(".admrow .chk2").count() != rows_n * 2:
                fail("every card needs exactly two switches")
            first = page.inner_text(".admrow >> nth=0")
            for want in ("В витрине Тренды", "В ротации на главной (Hero)"):
                if want not in first:
                    fail(f"switch «{want}» is missing")
            if "Летающие карточки" in page.inner_text("body") or page.locator("text=Каталог Тренды").count():
                fail("the old separate Hero / Trends lists are still there")
            th = page.evaluate("() => [...document.querySelectorAll('.admrow .admth img')].every(i => i.complete && i.naturalWidth > 0 && i.getBoundingClientRect().width > 40)")
            if not th:
                fail("admin thumbnails are broken")
            page.click(".admtools .vseg-b:has-text('Все карточки проекта')")
            page.wait_for_function("n => document.querySelectorAll('.admrow').length === n", arg=len(CARDS))
            fw = page.evaluate("() => { const e=document.querySelector('.admform'), s=getComputedStyle(e), f=e.getBoundingClientRect(), p=document.querySelector('.admform textarea[name=prompt]').getBoundingClientRect(); return p.width / (f.width - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight)) }")
            if fw < 0.97:
                fail(f"prompt field is not full width ({fw:.2f})")
            if page.evaluate("() => document.querySelector('.admform textarea[name=prompt]').maxLength") != 4000:
                fail("admin prompt limit is not 4000")
            gap = page.evaluate("""() => { const l=[...document.querySelectorAll('.admform .chk2')].find(x => x.textContent.includes('Показывать')), c=l.querySelector('input').getBoundingClientRect(), t=l.querySelector('span').getBoundingClientRect(); return t.left - c.right }""")
            if gap > 14 or gap < 0:
                fail(f"the «Показывать» checkbox is not next to its label ({gap}px)")
            if page.evaluate("() => { const i=document.querySelector('.admform input[type=file]'); return getComputedStyle(i).opacity }") != "0" or not page.locator(".admform .fzone").count():
                fail("the raw white file button is still visible")
            page.click("text=Импорт из ZIP / JSON")
            page.set_input_files(".admimp input[type=file]", {"name": "p.zip", "mimeType": "application/zip", "buffer": b"PK\x03\x04"})
            page.click("text=Проверить (ничего не записывается)")
            page.wait_for_selector(".admsum")
            if f"Создать: {len(CARDS)}" not in page.inner_text(".admsum"):
                fail("import preview did not show the counts")
            shot("admin")
            page.click(".vseg-b:has-text('Заявки пользователей')")
            page.wait_for_selector(".admrow:has-text('Seedream 5.5')")
            if not page.locator("text=Одобрить").count():
                fail("no moderation buttons in «Заявки пользователей»")

            # 8. landing hero: live pool, 4-6 cards on desktop / up to 3 on mobile, rotation
            page.goto(base + "/landing")
            page.wait_for_selector("#hbg .fc .fl.in img", timeout=8000)
            page.wait_for_timeout(1500)
            visible = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].filter(f => getComputedStyle(f).display !== 'none').length")
            if (mobile and not 2 <= visible <= 3) or (not mobile and not 4 <= visible <= 6):
                fail(f"hero shows {visible} cards")
            real = page.evaluate("() => [...document.querySelectorAll('#hbg .fc img')].filter(i => /site-trends/.test(i.src) && i.naturalWidth > 0).length")
            if not real:
                fail("hero uses no catalog media")
            if not mobile:
                a = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].map(f => f.cur && f.cur.id)")
                page.wait_for_timeout(8500)
                b = page.evaluate("() => [...document.querySelectorAll('#hbg .fc')].map(f => f.cur && f.cur.id)")
                if a == b:
                    fail("hero cards did not rotate")
            if page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"):
                fail("horizontal overflow on the landing")
            shot("landing")
            if errors:
                fail(f"page errors: {errors[:3]}")
            ctx.close()
        browser.close()
    print("FAIL" if failures else "OK")
    for f in failures:
        print(" -", f)
    return 1 if failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="")
    ap.add_argument("--package", default="")
    ap.add_argument("--shots", default="")
    sys.exit(run(ap.parse_args()))
