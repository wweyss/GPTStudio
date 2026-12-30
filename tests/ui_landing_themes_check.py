"""Headless-browser check (not part of `unittest discover`) for landing.html at 1920x1080, 1366x768 and 390x844:
three themes (?theme=), persistence in gs_theme, footer switcher, A/B auto-split + view/switch beacons, taller trends gallery with hover-only captions,
broken images hidden, snow off, models showcase below the gallery and clickable, Telegram footer card, ?ref=WEB-7, no horizontal scroll, no console errors.

    python tests/ui_landing_themes_check.py [--channel msedge] [--shots DIR]

Serves landing.html with a mocked API (no network, no paid calls)."""
import argparse
import http.server
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ui_perf_auth_privacy_check as base_check  # noqa: E402

STATE = {"auto_split": False, "events": [], "user": False}
BROKEN = "/api/public/site-trends/3/media"


class Handler(base_check.Handler):
    def do_GET(self):
        path = self.path.split("#")[0]
        if path == "/api/auth/me":
            user = {"id": "1", "name": "Тест", "paid": 500, "bonus": 20, "telegram_linked": True, "web_label": "#WEB-4"} if STATE["user"] else None
            return self.send(200, {"ok": True, "csrf": "x", "user": user,
                                   "links": {"bot": "https://t.me/GPTStudio_bot", "miniapp": "https://t.me/GPTStudio_bot?startapp", "ref": ""}})
        if path.startswith("/api/public/theme-config"):
            return self.send(200, {"ok": True, "auto_split": STATE["auto_split"], "arms": ["default", "titanium", "platinum", "sapphire"]})
        if path.startswith(BROKEN):
            return self.send(404, {"ok": False})
        return super().do_GET()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path.startswith("/api/web/theme-event"):
            STATE["events"].append(json.loads(raw or b"{}"))
            return self.send(200, {"ok": True})
        return self.send(200, {"ok": True})


def theme_of(page):
    return page.evaluate("() => document.documentElement.getAttribute('data-theme')")


def run(args):
    from playwright.sync_api import sync_playwright
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    shots = args.shots or tempfile.mkdtemp(prefix="landing-themes-")
    os.makedirs(shots, exist_ok=True)
    failures = []

    def fail(tag, msg):
        failures.append(f"{tag}: {msg}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h}"
            colors = {}
            for theme in ("default", "burgundy", "emerald", "sapphire", "ruby", "orchid", "indigo", "platinum", "titanium", "crimson", "aqua", "amethyst"):
                ctx = browser.new_context(viewport={"width": w, "height": h})
                ctx.add_init_script("try{localStorage.setItem('gptstudio_onboarding_done','1');localStorage.setItem('gs_cookie_ok','1')}catch(e){}")
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "Failed to load resource" not in m.text else None)
                STATE.update(auto_split=False, events=[])
                page.goto(f"{base}/landing?theme={theme}&ref=WEB-7")
                page.wait_for_selector(".mc", timeout=8000)
                page.wait_for_timeout(700)
                if theme_of(page) != theme:
                    fail(tag, f"data-theme != {theme}")
                colors[theme] = page.evaluate("() => [getComputedStyle(document.body).backgroundColor, getComputedStyle(document.documentElement).getPropertyValue('--copper').trim()].join('|')")
                if page.evaluate("() => localStorage.getItem('gs_theme')") != theme:
                    fail(tag, f"gs_theme not stored for {theme}")
                if page.evaluate("() => localStorage.getItem('gs_ref')") != "WEB-7":
                    fail(tag, "ref=WEB-7 was not stored")
                if not any(e.get("event") == "view" and e.get("theme") == theme and 12 <= len(e.get("visitor_id", "")) <= 32 for e in STATE["events"]):
                    fail(tag, f"no view beacon for {theme}: {STATE['events']}")
                if page.evaluate("() => document.documentElement.scrollWidth > document.documentElement.clientWidth + 1"):
                    fail(tag, f"horizontal scroll in {theme}")
                if not page.locator("#ny-snow-canvas").count():
                    fail(tag, "snow canvas is not running by default")
                blank = page.evaluate("""() => [...document.querySelectorAll('#mtiles .mi')].filter(e => {
                    const s = e.querySelector('svg'); if (!s) return true; const b = s.getBoundingClientRect();
                    const u = s.querySelector('use'); const t = u && document.querySelector(u.getAttribute('href'));
                    return b.width < 10 || (u && (!t || !t.children.length)) || (!u && !s.children.length);}).map(e => e.textContent.trim().slice(0, 20))""")
                if blank:
                    fail(tag, f"blank brand icons: {blank}")
                ty = page.evaluate("() => document.getElementById('trends').getBoundingClientRect().top")
                my = page.evaluate("() => document.getElementById('models').getBoundingClientRect().top")
                if not 0 < ty < my:
                    fail(tag, f"models ({my}) not below trends ({ty})")
                if page.locator(".marq, #mrun").count():
                    fail(tag, "the marquee is still there")
                if page.locator("#mshow").count() or page.locator(".mshead").count():
                    fail(tag, "the supported-models chip grid should be gone (models live in the header mega menu)")
                if page.locator("#mtiles .mtile").count() != 5:
                    fail(tag, "expected 5 flagship model cards")
                if page.get_attribute("#tg-card", "href") != "https://t.me/GPTStudio_bot?startapp":
                    fail(tag, f"Telegram card href {page.get_attribute('#tg-card', 'href')}")
                if "Открыть в Telegram" not in page.inner_text("footer"):
                    fail(tag, "footer Telegram card missing")
                if theme == "default":
                    # seamless panoramic wall: 4 rows (3 on phones), cards touch each other (no gap, no radius, no border)
                    wall = page.evaluate("""() => { const rows = [...document.querySelectorAll('#trends-flow .trow')]; if (!rows.length) return null;
                        const cs = [...rows[0].querySelectorAll('.mtrack > .mc')].slice(0, 6), st = getComputedStyle(cs[0]);
                        const gaps = cs.slice(1).map((c, i) => Math.abs(c.getBoundingClientRect().left - cs[i].getBoundingClientRect().right));
                        return {rows: rows.length, cards: cs.length, gap: Math.max(...gaps), radius: st.borderTopLeftRadius, border: st.borderTopWidth, ba: document.querySelectorAll('#trends-flow .mc.ba .bef').length} }""")
                    if not wall or wall["rows"] < (3 if w < 700 else 4) or wall["gap"] > 1 or wall["radius"] != "0px" or wall["border"] != "0px":
                        fail(tag, f"trends wall is not seamless {wall}")
                    if wall and not wall["ba"]:
                        fail(tag, "no Before/After curtain cards in the trends wall")
                    page.locator("#trends").scroll_into_view_if_needed()
                    cap = page.evaluate("() => getComputedStyle(document.querySelector('.mc .mt')).opacity")
                    if w > 800:
                        if cap != "0":
                            fail(tag, f"caption visible without hover ({cap})")
                        pt = page.evaluate("""() => { const c = [...document.querySelectorAll('#trends-flow .mc')].find(e => { const r = e.getBoundingClientRect(); return r.left > 40 && r.right < innerWidth - 40 && r.top > 80 && r.bottom < innerHeight - 20; });
                            if (!c) return null; const r = c.getBoundingClientRect(); return [r.left + r.width * .8, r.top + r.height / 2]; }""")
                        if not pt:
                            fail(tag, "no fully visible trend card to hover")
                            pt = [w / 2, h / 2]
                        page.mouse.move(*pt)
                        page.wait_for_timeout(600)
                        if page.evaluate("() => { const m = [...document.querySelectorAll('#trends-flow .mc')].find(e => e.matches(':hover')); return m ? getComputedStyle(m.querySelector('.mt')).opacity : null }") != "1":
                            fail(tag, "caption not shown on hover")
                    bad = page.evaluate("() => [...document.querySelectorAll('.mc img')].filter(i => i.complete && i.naturalWidth === 0 && getComputedStyle(i).display !== 'none').length")
                    if bad:
                        fail(tag, f"{bad} broken images are still displayed")
                    page.evaluate("() => window.scrollTo(0, 0)")
                    if page.locator(".tq").count():
                        fail(tag, "the round theme button is still next to the send button")
                    STATE["user"] = True
                    page.goto(base + "/landing?theme=default")
                    page.wait_for_selector(".mc")
                    if w >= 700:  # on phones the profile chip has no width; the theme persists through gs_theme instead
                        page.click(".pchip")  # themes live in the profile menu: 12 swatches as a 6-column grid
                        page.wait_for_selector(".pm-prow .tdots", state="visible")
                        cols = page.evaluate("() => getComputedStyle(document.querySelector('.pm-prow .tdots')).gridTemplateColumns.split(' ').length")
                        if cols != 6:
                            fail(tag, f"profile theme grid has {cols} columns")
                        page.click(".pm-prow .tdots [data-t=burgundy]")
                        if theme_of(page) != "burgundy" or page.evaluate("() => localStorage.getItem('gs_theme')") != "burgundy":
                            fail(tag, "quick theme picker did not apply / persist")
                        page.wait_for_timeout(300)
                        if not any(e.get("event") == "switch" and e.get("theme") == "burgundy" for e in STATE["events"]):
                            fail(tag, "no switch beacon")
                    else:
                        page.evaluate("() => window.gsTheme && localStorage.setItem('gs_theme', 'burgundy')")
                    STATE["user"] = False
                    page.goto(base + "/landing")
                    page.wait_for_selector(".mc")
                    if theme_of(page) != "burgundy":
                        fail(tag, "theme did not persist after reload")
                page.evaluate("() => window.scrollTo(0,0)")
                page.screenshot(path=os.path.join(shots, f"{tag}-{theme}-top.png"))
                page.locator("#trends").scroll_into_view_if_needed()
                page.screenshot(path=os.path.join(shots, f"{tag}-{theme}-trends.png"))
                page.locator("#models").scroll_into_view_if_needed()
                page.screenshot(path=os.path.join(shots, f"{tag}-{theme}-models.png"))
                page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(300)
                page.screenshot(path=os.path.join(shots, f"{tag}-{theme}-footer.png"))
                if errors:
                    fail(tag, f"{theme} console errors: {errors[:3]}")
                ctx.close()
            if len(set(colors.values())) < 8:  # 12 themes; some share a background but never fewer than 8 distinct looks
                fail(tag, f"themes do not differ: {colors}")
            # A/B split: auto_split + nothing saved -> one of the three themes is stored; without it everyone gets default
            for split in (True, False):
                ctx = browser.new_context(viewport={"width": w, "height": h})
                page = ctx.new_page()
                STATE.update(auto_split=split, events=[])
                page.goto(base + "/landing")
                page.wait_for_selector(".mc")
                page.wait_for_timeout(700)
                st = page.evaluate("() => localStorage.getItem('gs_theme')")
                if split and (st not in ("default", "burgundy", "emerald", "sapphire", "ruby", "orchid", "indigo", "platinum", "titanium", "crimson", "aqua", "amethyst") or theme_of(page) != st):
                    fail(tag, f"auto split did not assign a theme ({st})")
                if not split and (theme_of(page) != "default" or st):
                    fail(tag, "without auto_split everyone must get default")
                ctx.close()
        # snow switches: ?snow=0 saved, gs_lite disables snow, FPS bar -> lite
        ctx = browser.new_context(viewport={"width": 1366, "height": 768})
        page = ctx.new_page()
        page.goto(base + "/landing?snow=0")
        page.wait_for_selector(".mc")
        if page.locator("#ny-snow-canvas").count() or page.evaluate("() => localStorage.getItem('gptstudio_snow_enabled')") != "0":
            fail("snow", "?snow=0 did not disable and save")
        page.goto(base + "/landing")
        page.wait_for_selector(".mc")
        if page.locator("#ny-snow-canvas").count():
            fail("snow", "saved snow=0 ignored")
        ctx.close()
        ctx = browser.new_context(viewport={"width": 390, "height": 844})
        page = ctx.new_page()
        page.add_init_script("""(() => { const r = window.requestAnimationFrame.bind(window);
            window.requestAnimationFrame = f => r(t => { const e = performance.now() + 40; while (performance.now() < e); f(t); }); })()""")
        page.goto(base + "/landing")
        page.wait_for_selector(".mc")
        page.wait_for_selector(".perfbar", timeout=20000)
        page.screenshot(path=os.path.join(shots, "perfbar-390.png"))
        page.click(".perfbar button.go")
        if page.evaluate("() => localStorage.getItem('gs_lite')") != "1" or page.locator("#ny-snow-canvas").count() \
                or not page.evaluate("() => document.documentElement.classList.contains('gs-lite')"):
            fail("lite", "Перейти did not enable lite mode / stop snow")
        page.reload()
        page.wait_for_selector(".mc")
        if page.locator("#ny-snow-canvas").count() or page.locator("#lite-back").is_hidden():
            fail("lite", "lite not persisted or restore link hidden")
        ctx.close()
        browser.close()
    server.shutdown()
    print(f"screenshots: {shots}")
    if failures:
        print("FAILED")
        print("\n".join(failures))
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default=None)
    ap.add_argument("--shots", default=None)
    sys.exit(run(ap.parse_args()))
