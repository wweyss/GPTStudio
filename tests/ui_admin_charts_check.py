"""Headless-browser check (not part of `unittest discover`): admin finance charts and the theme-stats block
at 1920x1080, 1366x768 and 390x844 with a mocked API (no network, no paid calls).

    python tests/ui_admin_charts_check.py [--channel msedge] [--shots DIR]"""
import argparse
import http.server
import json
import os
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ui_perf_auth_privacy_check as base_check  # noqa: E402

POSTS = []
SKIP_TOUR = base_check.SKIP_TOUR


def finance():
    day = lambda i: {"openrouter_usd": 0.5 + i * 0.1, "fal_usd": 1.0 + (i % 4) * 0.7, "total_usd": 0, "estimated_usd": 0, "spent_credits": 100 + i * 9, "margin_usd": 0.8 + (i % 5) * 0.6 - (1.5 if i == 6 else 0), "topup_stars": 0, "topup_rub": 0}
    series = [dict(day=f"2026-12-{i + 1:02d}", **day(i)) for i in range(14)]
    models = [{"model": f"m{i}", "name": f"Нейросеть длинное название {i}", "usd": 12.5 - i, "credits": 900 - i * 70, "provider": "fal" if i % 2 else "openrouter"} for i in range(10)]
    return {"ok": True, "today": day(1), "all_time": day(5), "series": series, "models": models}


def themes():
    t = lambda v, r, p: {"views": v, "switches": 3, "registrations": r, "paid_users": p, "revenue_rub": p * 499}
    return {"ok": True, "auto_split": False, "totals": {"default": t(1000, 80, 10), "indigo": t(500, 50, 7), "burgundy": t(400, 0, 0), "titanium": t(300, 12, 1), "crimson": t(200, 8, 0), "aqua": t(100, 4, 0), "amethyst": t(100, 5, 0)}, "days": []}


class H(base_check.Handler):
    def do_GET(self):
        p = self.path.split("?")[0]
        if base_check.STATE["admin"] and p == "/api/admin/finance":
            return self.send(200, finance())
        if base_check.STATE["admin"] and p == "/api/admin/theme-stats":
            return self.send(200, themes())
        return super().do_GET()

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/api/admin/theme-split":
            POSTS.append(json.loads(body))
            return self.send(200, {"ok": True, "auto_split": json.loads(body)["enabled"]})
        return self.send(200, {"ok": True})


def run(args):
    from playwright.sync_api import sync_playwright
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    failures = []
    if args.shots:
        os.makedirs(args.shots, exist_ok=True)
    base_check.STATE["admin"] = True
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel) if args.channel else pw.chromium.launch()
        for w, h in ((1920, 1080), (1366, 768), (390, 844)):
            tag = f"{w}x{h}"
            ctx = browser.new_context(viewport={"width": w, "height": h})
            ctx.add_init_script(SKIP_TOUR)
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.goto(base + "/studio?adm=1#admin")
            page.wait_for_selector(".vseg-b[data-id=fin]", timeout=8000)
            page.click(".vseg-b[data-id=fin]")
            page.wait_for_selector(".admch svg", timeout=5000)
            page.wait_for_timeout(300)
            if page.locator(".admch svg g.bar").count() != 14 or page.locator(".admch svg polyline").count() != 1:
                failures.append(f"{tag}: bars/line missing")
            if page.locator(".admrk .tr b").count() != 10:
                failures.append(f"{tag}: ranking bars {page.locator('.admrk .tr b').count()}")
            if page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"):
                failures.append(f"{tag}: horizontal overflow (finance)")
            if args.shots:
                page.screenshot(path=os.path.join(args.shots, f"{tag}-fin.png"), full_page=True)
            page.click(".vseg-b[data-id=themes]")
            page.wait_for_selector(".admtt table", timeout=5000)
            if page.locator(".admtt tbody tr").count() != 12 or "Бургунди" not in page.inner_text(".admtt tbody"):
                failures.append(f"{tag}: theme rows")
            if "8.0%" not in page.locator(".admtt").inner_text():
                failures.append(f"{tag}: conversion not shown")
            POSTS.clear()
            page.locator(".admch .chk2:has(input)").click()
            page.wait_for_timeout(300)
            if POSTS != [{"enabled": True}] or not page.locator(".admch .chk2 input").first.is_checked():
                failures.append(f"{tag}: toggle posted {POSTS}")
            if page.evaluate("() => document.documentElement.scrollWidth > innerWidth + 1"):
                failures.append(f"{tag}: horizontal overflow (themes)")
            if args.shots:
                page.screenshot(path=os.path.join(args.shots, f"{tag}-themes.png"), full_page=True)
            if errors:
                failures.append(f"{tag}: console errors {errors[:3]}")
            ctx.close()
        browser.close()
    server.shutdown()
    print("FAILED\n" + "\n".join(failures) if failures else "OK: admin charts checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="")
    ap.add_argument("--shots", default="")
    sys.exit(run(ap.parse_args()))
