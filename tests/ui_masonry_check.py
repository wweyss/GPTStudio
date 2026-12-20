"""Headless check: Masonry «Тренды», trend lightbox (landing + app), capsule visibility by active view, Library switch, brand logos.
Not part of `unittest discover`.   python tests/ui_masonry_check.py [shots_dir]
Mocked API only (no network, no paid calls). Needs `pip install playwright` and an installed Edge/Chrome.
"""
import http.server
import json
import os
import struct
import sys
import threading
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as base  # noqa: E402

SIZES = [(200, 300), (300, 200), (240, 240), (200, 360), (320, 180), (220, 280), (260, 200), (180, 300)]


def png(w, h, rgb):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


ITEMS = [{"id": i + 1, "kind": "image", "title": f"Тренд {i + 1}", "category": "Фото", "badge": "Nano Banana 3", "model": "banana3", "mode": "image",
          "prompt": "Длинный промпт для проверки раскрытия. " * 8, "media_url": f"/api/public/site-trends/{i + 1}/media?v=1"} for i in range(8)]


class H(base.Handler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/landing":
            self.reply(open(os.path.join(base.ROOT, "landing.html"), "rb").read(), "text/html; charset=utf-8")
        elif path.startswith("/api/public/site-trends/") and path.endswith("/media"):
            n = int(path.split("/")[4]) - 1
            self.reply(png(*SIZES[n % len(SIZES)], (40 + n * 25, 90, 200 - n * 15)), "image/png")
        elif path == "/api/public/site-trends":
            self.reply(json.dumps({"ok": True, "items": ITEMS}).encode(), "application/json")
        elif path == "/api/auth/methods":
            self.reply(json.dumps({"ok": True, "methods": {"email": True, "telegram": True, "yandex": True, "google": True}}).encode(), "application/json")
        else:
            super().do_GET()

    def reply(self, body, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from playwright.sync_api import sync_playwright
    shots = sys.argv[1] if len(sys.argv) > 1 else ""
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    root = f"http://127.0.0.1:{srv.server_port}"
    fails = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for label, (w, h), cols in (("1920", (1920, 1080), 4), ("1366", (1366, 768), 3), ("390", (390, 844), 2)):
            ctx = browser.new_context(viewport={"width": w, "height": h})
            ctx.add_init_script(base.SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            # ---- app: masonry
            page.goto(root + "/studio#trends")
            page.wait_for_selector(".tmas .tmc")
            page.wait_for_timeout(700)
            lefts = {round(x) for x in page.eval_on_selector_all(".tmc", "els => els.map(e => e.getBoundingClientRect().left)")}
            if len(lefts) != cols:
                fails.append(f"{label}: masonry has {len(lefts)} columns, expected {cols}")
            radius = page.eval_on_selector(".tmc", "e => getComputedStyle(e).borderRadius")
            if radius != "22px":
                fails.append(f"{label}: card radius {radius}")
            if page.locator(".tmc button, .tmc .btn").count():
                fails.append(f"{label}: buttons under the photo")
            bad = page.eval_on_selector_all(".tmc", "els => els.filter(e => { const i = e.querySelector('img'); const r = e.getBoundingClientRect(); return !i || Math.abs(r.width / r.height - i.naturalWidth / i.naturalHeight) > .03 }).length")
            if bad:
                fails.append(f"{label}: {bad} cards do not follow the natural photo proportions")
            if shots:
                page.screenshot(path=os.path.join(shots, f"trends-{label}.png"))
            first = page.locator(".tmc").first
            if w > 800:
                first.hover()
                page.wait_for_timeout(500)
                if float(page.eval_on_selector(".tmc .tov", "e => getComputedStyle(e).opacity")) < .9:
                    fails.append(f"{label}: overlay is not shown on hover")
            first.click()
            page.wait_for_selector(".tlb.on .tlb-card")
            page.wait_for_timeout(700)
            if page.locator(".tlb .tlb-b").count() != 3:
                fails.append(f"{label}: lightbox has {page.locator('.tlb .tlb-b').count()} actions")
            bf = page.eval_on_selector(".tlb", "e => getComputedStyle(e).backdropFilter || getComputedStyle(e).webkitBackdropFilter")
            if "28px" not in (bf or ""):
                fails.append(f"{label}: lightbox backdrop-filter is {bf}")
            if shots:
                page.screenshot(path=os.path.join(shots, f"lightbox-app-{label}.png"))
            page.click(".tlb .tlb-b:has-text('Повторить генерацию')")
            page.wait_for_timeout(500)
            if not page.url.endswith("#images") or page.locator(".tlb").count():
                fails.append(f"{label}: repeat did not open the studio ({page.url})")
            # ---- capsule by view
            page.wait_for_selector(".ucomposer .ucomp-bar")
            if page.eval_on_selector(".ucomp-bar", "e => getComputedStyle(e).display") != "flex":
                fails.append(f"{label}: capsule is not visible in the studio")
            for key in ("library", "chat", "models", "trends"):
                page.evaluate("k => { location.hash = '#' + k }", key)
                page.wait_for_timeout(500)
                vis = page.evaluate("[...document.querySelectorAll('.ucomp-bar,.ucomp,.libdock,.libdockhost')].filter(e => getComputedStyle(e).display !== 'none').length")
                if vis:
                    fails.append(f"{label}: capsule visible in #{key} ({vis})")
            page.evaluate("location.hash = '#library'")
            page.wait_for_selector(".ltab")
            tr = page.eval_on_selector(".ltab", "e => getComputedStyle(e).transitionDuration + ' ' + getComputedStyle(e).transitionTimingFunction")
            if "0.25s" not in tr:
                fails.append(f"{label}: library tab transition {tr}")
            page.locator(".lfil button").nth(2).click()
            page.wait_for_timeout(120)
            page.locator(".ltab").nth(1).click()
            page.wait_for_timeout(120)
            page.locator(".ltab").nth(0).click()
            if page.locator(".lfil button").count() != 7:
                fails.append(f"{label}: library filters were rebuilt ({page.locator('.lfil button').count()})")
            page.evaluate("location.hash = '#chat'")
            page.wait_for_selector(".wstart")
            page.wait_for_timeout(300)
            if page.eval_on_selector(".ucomp-bar", "e => e ? getComputedStyle(e).display : 'none'") != "none":
                fails.append(f"{label}: capsule shown on chat welcome")
            page.click(".wstart")
            page.wait_for_timeout(300)
            if page.eval_on_selector(".ucomp-bar", "e => getComputedStyle(e).display") != "flex":
                fails.append(f"{label}: capsule hidden after «Начать общение»")
            # ---- auth logos
            page.evaluate("openAuth()")
            page.wait_for_selector("#g-btn")
            page.wait_for_timeout(300)
            fills = page.eval_on_selector_all("#g-btn path", "els => els.map(e => e.getAttribute('fill'))")
            if sorted(fills) != sorted(["#4285F4", "#34A853", "#FBBC05", "#EA4335"]):
                fails.append(f"{label}: google logo colours {fills}")
            if page.get_attribute("#g-btn", "href") != "/api/auth/google/start" or page.get_attribute("#ya-btn svg circle", "fill") != "#FC3F1D":
                fails.append(f"{label}: auth buttons wrong")
            if shots:
                page.screenshot(path=os.path.join(shots, f"auth-{label}.png"))
            # ---- landing
            page2 = ctx.new_page()
            page2.on("pageerror", lambda e: errors.append(str(e)))
            page2.goto(root + "/landing")
            page2.wait_for_selector("#trends-flow .tc")
            page2.wait_for_timeout(1200)
            page2.locator("#trends-flow").scroll_into_view_if_needed()
            page2.wait_for_timeout(400)
            box = page2.evaluate("(() => { const c = [...document.querySelectorAll('#trends-flow .tc:not(.cmp)')].find(e => { const r = e.getBoundingClientRect(); return r.left > 60 && r.right < innerWidth - 60 }); const r = c.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2] })()")
            page2.mouse.move(box[0], box[1])
            page2.wait_for_timeout(200)
            page2.mouse.click(box[0], box[1])
            page2.wait_for_selector(".tlb.on .tlb-card")
            page2.wait_for_timeout(700)
            if page2.locator(".tlb .tlb-b").count() != 3:
                fails.append(f"{label}: landing lightbox actions {page2.locator('.tlb .tlb-b').count()}")
            if shots:
                page2.screenshot(path=os.path.join(shots, f"lightbox-landing-{label}.png"))
            page2.click(".tlb .tlb-b:has-text('Повторить генерацию')")
            page2.wait_for_url("**/studio#trends?open=*", timeout=4000)
            page2.wait_for_selector(".tlb.on", timeout=4000)
            if errors:
                fails.append(f"{label}: page errors {errors[:2]}")
            ctx.close()
        browser.close()
    print("FAIL:\n" + "\n".join(fails) if fails else "OK")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
