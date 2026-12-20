"""Headless check of landing.html: no #models wall, grouped mega menu with family chips, font switcher. Not in `unittest discover`."""
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as base  # noqa: E402


class H(base.Handler):
    def do_GET(self):
        if self.path.split("?")[0] == "/landing":
            body = open(os.path.join(base.ROOT, "landing.html"), "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    from playwright.sync_api import sync_playwright
    shots = sys.argv[1] if len(sys.argv) > 1 else ""
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fails = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge")
        for label, size in (("1920", (1920, 1080)), ("1366", (1366, 768)), ("390", (390, 844))):
            page = browser.new_page(viewport={"width": size[0], "height": size[1]})
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(f"http://127.0.0.1:{server.server_port}/landing")
            page.wait_for_timeout(800)
            if page.locator("#models").count():
                fails.append(f"{label}: #models still present")
            if size[0] >= 900:
                page.hover("#dd2")
                page.wait_for_timeout(400)
                if page.locator("#ddm2 .mgfam").count() < 4 or page.locator("#ddm2 .mgchip").count() < 10:
                    fails.append(f"{label}: mega menu not grouped ({page.locator('#ddm2 .mgfam').count()})")
                if page.locator("#ddm2 .mgall").get_attribute("href") != "/studio?tab=models":
                    fails.append(f"{label}: bad all-link")
                if shots:
                    page.screenshot(path=os.path.join(shots, f"landing-{label}-mega.png"))
                page.mouse.move(5, 600)
            page.locator("header .fsw > button").first.click(force=True) if size[0] >= 900 else None
            if size[0] >= 900:
                page.locator("header .fsw .fsl button").nth(1).click()
                if page.evaluate("document.documentElement.dataset.font") != "manrope":
                    fails.append(f"{label}: font switch failed")
            if not page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"):
                fails.append(f"{label}: horizontal overflow")
            if errors:
                fails.append(f"{label}: {errors}")
            page.close()
    print("\n".join(fails) or "ALL OK")
    sys.exit(1 if fails else 0)


main()
