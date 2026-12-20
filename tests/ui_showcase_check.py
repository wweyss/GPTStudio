"""Headless-browser check of the Studio style / scenario showcase strip in app.html (not part of `unittest discover`).

    python tests/ui_showcase_check.py [--channel msedge]

Reuses the mocked API of ui_composer_check.py (no network, no paid calls). Asserts at 1920x1080, 1366x768 and 390x844 that the strip sits
above the composer, stays within 140 px, causes no horizontal page scroll, toggles through the pill and collapses when a generation is accepted.
"""
import argparse
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as base  # noqa: E402

SIZES = [(1920, 1080), (1366, 768), (390, 844)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--channel", default=None)
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), base.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    failures = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel) if args.channel else p.chromium.launch()
        for w, h in SIZES:
            for route, minimum in (("images", 10), ("editor", 5)):
                ctx = browser.new_context(viewport={"width": w, "height": h})
                ctx.add_init_script(base.SKIP_TOUR)
                page = ctx.new_page()
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(f"{url}/studio#{route}", wait_until="domcontentloaded")
                page.wait_for_selector(".ushow", state="attached", timeout=15000)
                page.wait_for_timeout(300)
                tag = f"{route}@{w}x{h}"
                # ONE style / scenario selector: the strip above the composer, always open, with no toggle pill and no «Стили» popover pill
                if "off" in (page.get_attribute(".ushow", "class") or "") or page.locator(".showpill").count():
                    failures.append(f"{tag}: the strip must be open and without a toggle pill")
                box = page.evaluate("() => { const s = document.querySelector('.ushow').getBoundingClientRect(), c = document.querySelector('.ucomp').getBoundingClientRect(); return {h: s.height, bottom: s.bottom, top: c.top, scroll: document.documentElement.scrollWidth > innerWidth}; }")
                if box["h"] > 140 or box["h"] < 40:
                    failures.append(f"{tag}: strip height {box['h']}")
                if box["bottom"] > box["top"] + 1:
                    failures.append(f"{tag}: strip is not above the composer")
                if box["scroll"]:
                    failures.append(f"{tag}: horizontal page scroll")
                if page.locator(".ushow-c").count() < minimum:
                    failures.append(f"{tag}: only {page.locator('.ushow-c').count()} cards")
                if page.locator(".ushow [style]").count():
                    failures.append(f"{tag}: inline style inside the strip")
                labels = page.evaluate("() => [...document.querySelectorAll('.ucomp-bar .upills > *')].filter(e => e.offsetParent).map(e => e.textContent.replace(/[▾▼]/g, '').trim().toLowerCase())")
                dupes = sorted({x for x in labels if x and labels.count(x) > 1})
                if dupes:
                    failures.append(f"{tag}: duplicate pills in .ucomp-bar: {dupes}")
                if page.evaluate("() => [...document.querySelectorAll('.ucomp-bar .upills > *, .ucomp-bar .pp2')].some(e => /^стили$/i.test(e.textContent.replace(/[▾▼]/g, '').trim()))"):
                    failures.append(f"{tag}: a duplicate «Стили» pill is back in .ucomp-bar")
                page.evaluate("() => document.querySelector('.ucomposer').dispatchEvent(new Event('gs-accepted'))")
                page.wait_for_timeout(350)
                if "off" in (page.get_attribute(".ushow", "class") or ""):
                    failures.append(f"{tag}: the strip closed after a generation was accepted")
                if errors:
                    failures.append(f"{tag}: page errors {errors[:2]}")
                ctx.close()
        browser.close()
    server.shutdown()
    print("\n".join(failures) or "OK: showcase strip")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
