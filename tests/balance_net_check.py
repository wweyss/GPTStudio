"""Headless check (real HTTP mock server, not file://): a failed /api/auth/me never resets the balance to 0,
and the balance popover shows expiring / reserved credits.   python tests/balance_net_check.py [--channel msedge]"""
import argparse
import http.server
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ui_composer_check as u  # noqa: E402


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), u.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    bad = []
    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        pg = br.new_page()
        pg.goto(base + "/studio#chat")
        pg.wait_for_selector("#st-go")
        pg.wait_for_timeout(400)
        bal = lambda: pg.evaluate("document.getElementById('balance').textContent")
        before = bal()
        pg.route("**/api/auth/me", lambda r: r.abort())
        pg.evaluate("refresh()")
        pg.wait_for_timeout(300)
        if bal() != before:
            bad.append(("network failure changed the balance", before, bal()))
        pg.unroute("**/api/auth/me")
        pg.route("**/api/auth/me", lambda r: r.fulfill(status=503, body="{}"))
        pg.evaluate("refresh()")
        pg.wait_for_timeout(300)
        if bal() != before:
            bad.append(("HTTP 503 changed the balance", before, bal()))
        pg.evaluate("state.user={...state.user,bonus_expiring:20,bonus_expires_at:'2027-01-10T00:00:00+00:00',reserved:7};paintBalanceExtra(state.user)")
        text = pg.evaluate("document.getElementById('bp-extra').textContent")
        if "20" not in text or "7" not in text:
            bad.append(("balance details missing", text))
        br.close()
    print("balance_net_check:", "FAIL " + str(bad) if bad else "ok")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
