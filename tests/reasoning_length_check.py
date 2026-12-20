"""Headless-browser check (not part of `unittest discover`): «🧠 Размышления» for none / toggleable / always_on models, the default «Средний ▾»,
the glass length popover with descriptions, the live price under the capsule and the clean «от N 🪙» model list.

    python tests/reasoning_length_check.py [--channel msedge] [--shots DIR]

Serves app.html with a mocked API (no network, no paid calls). Needs `pip install playwright` and an installed Edge/Chrome.
"""
import argparse
import http.server
import os
import sys
import threading
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import photo_scenario_check as ps  # noqa: E402
import ui_composer_check as u  # noqa: E402
import models_catalog as mc  # noqa: E402
from pricing import credit_coefficient, text_price, tokens_cost_usd, start_cost_usd  # noqa: E402

VIEWPORTS = ((1920, 1080), (1366, 768), (390, 844))
base_catalog = ps.catalog


def catalog():
    data = base_catalog()
    cbr = Decimal(90)
    for item in data["items"]:
        spec = mc.ALL[item["key"]]
        if spec.kind != "text":
            continue
        rates = tuple(mc._m(x) for x in spec.fallback_rates)
        item["price"] = text_price(start_cost_usd(rates) + spec.request_usd, cbr, spec.category)
        item["ceil"] = text_price(tokens_cost_usd(rates, mc.TEXT_CEILING_PROMPT_TOKENS, mc.TEXT_CEILING_COMPLETION_TOKENS) + spec.request_usd, cbr, spec.category)
        item["reasoning"] = spec.reasoning
        item["k"] = [credit_coefficient(rates[0], cbr, spec.category), credit_coefficient(rates[1], cbr, spec.category),
                     credit_coefficient(spec.request_usd, cbr, spec.category)]
    return data


u.catalog = catalog


def main():
    from playwright.sync_api import sync_playwright
    ap = argparse.ArgumentParser()
    ap.add_argument("--channel", default="msedge")
    ap.add_argument("--shots", default="")
    args = ap.parse_args()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), u.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    bad = []

    def check(cond, text):
        if not cond:
            bad.append(text)
            print("FAIL:", text)

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel=args.channel or None)
        for w, h in VIEWPORTS:
            tag = f"{w}x{h}"
            pg = br.new_page(viewport={"width": w, "height": h})
            pg.add_init_script(u.SKIP_TOUR)
            shot = (lambda name: pg.screenshot(path=os.path.join(args.shots, f"{name}-{tag}.png"))) if args.shots else (lambda name: None)
            pg.goto(base + "/studio#chat")
            pg.wait_for_selector(".ucomposer .ucomp-bar", state="attached")
            pg.wait_for_timeout(500)

            def use(key):
                pg.evaluate("k => { draftOf('chat').model = k; draftOf('chat').think = false; route(); }", key)
                pg.wait_for_selector(".ucomposer .ucomp-bar", state="attached")
                pg.evaluate("() => document.querySelector('.ucomposer').classList.remove('introhide')")
                pg.wait_for_timeout(300)

            def vis(sel):
                loc = pg.locator(sel)
                return loc.count() > 0 and loc.first.is_visible()

            # ---- reasoning modes
            use("gpt4o")
            check(not vis(".thinkp") and not vis(".thinkbd"), f"{tag}: none -> no thinking control")
            use("r1")
            check(vis(".thinkbd") and not vis(".thinkp"), f"{tag}: always_on -> info badge only")
            check(pg.locator(".thinkbd").inner_text().strip() == "🧠 Всегда думает" and "встроены" in pg.locator(".thinkbd").get_attribute("title"), f"{tag}: badge text and hint")
            use("sonnet55")
            check(vis(".thinkp") and not vis(".thinkbd"), f"{tag}: toggleable -> pill")
            check(pg.locator(".thinkp").get_attribute("aria-pressed") == "false", f"{tag}: thinking is OFF by default")
            check("Средний" in pg.locator(".pp2.plen > .ibtn").inner_text(), f"{tag}: «Средний ▾» is the default")
            shot("think-off")
            before = pg.locator("#st-price").inner_text()
            check(before.strip().startswith("~") and "лимит до" in before, f"{tag}: live price format {before!r}")
            pg.locator(".thinkp").click()
            check(pg.locator(".thinkp").get_attribute("aria-pressed") == "true", f"{tag}: the pill switches thinking on")
            after = pg.locator("#st-price").inner_text()
            ceil = lambda t: int("".join(c for c in t.split("лимит до")[1] if c.isdigit()))
            check(ceil(after) > ceil(before), f"{tag}: thinking raises the ceiling {before!r} -> {after!r}")
            shot("think-on")
            pg.locator(".thinkp").click()

            # ---- length popover
            pg.locator(".pp2.plen > .ibtn").click()
            pg.wait_for_selector(".pp2.plen.open .mppanel", state="visible")
            pg.wait_for_timeout(350)
            rows = [[t.strip() for t in r.all_inner_texts()] for r in (pg.locator(".pp2.plen .opt .ot"), pg.locator(".pp2.plen .opt .od"))]
            check(rows[0] == ["Короткий", "Средний", "Длинный"], f"{tag}: length names {rows[0]}")
            check(rows[1] == ["Для быстрых ответов и справок (1–2 абзаца)", "Стандартный ответ (списки на 5–10 пунктов, письма, код)",
                              "Большие статьи, таблицы и списки на 20–30 пунктов"], f"{tag}: length captions {rows[1]}")
            st = pg.evaluate("() => { const c = getComputedStyle(document.querySelector('.pp2.plen .mppanel')); return {r: c.borderRadius, bg: c.backgroundColor, f: c.backdropFilter || c.webkitBackdropFilter, b: c.borderTopColor}; }")
            check(st["r"] == "22px" and st["bg"] == "rgba(14, 16, 22, 0.88)" and "blur(28px)" in st["f"], f"{tag}: glass style {st}")
            inside = pg.evaluate("() => { const r = document.querySelector('.pp2.plen .mppanel').getBoundingClientRect(); return r.left >= -1 && r.right <= innerWidth + 1 && r.top >= -1; }")
            check(inside, f"{tag}: the length popover stays inside the viewport")
            shot("length-popover")
            prices = [int(t.split("до")[1].split("🪙")[0]) for t in pg.locator(".pp2.plen .opt .op").all_inner_texts()]
            check(prices == sorted(prices) and len(set(prices)) == 3, f"{tag}: ceilings grow with the length {prices}")
            pg.locator(".pp2.plen .opt", has_text="Длинный").click()
            check("Длинный" in pg.locator(".pp2.plen > .ibtn").inner_text(), f"{tag}: the length is picked")
            check(ceil(pg.locator("#st-price").inner_text()) == prices[2], f"{tag}: the price line follows the length")

            # ---- live price follows the typed text (a pricey model, so the credits move)
            pg.evaluate("() => { draftOf('chat').len = 'short'; }")
            use("fable52")
            empty = pg.locator("#st-price").inner_text()
            pg.fill("#st-prompt", "слово " * 330)
            pg.wait_for_timeout(100)
            typed = pg.locator("#st-price").inner_text()
            check(typed != empty and ceil(typed) >= ceil(empty), f"{tag}: typing re-prices instantly {empty!r} -> {typed!r}")
            pg.fill("#st-prompt", "")

            # ---- model list: clean «от N» (no «· до M» spread)
            pg.locator("#st-model").first.click()
            pg.wait_for_timeout(350)
            tags = [t.strip() for t in pg.locator(".famp .fpr").all_inner_texts()]
            check(tags and all("·" not in t and "до" not in t for t in tags), f"{tag}: prices look like «от N 🪙» {tags[:4]}")
            check(any(t.startswith("от ") for t in tags), f"{tag}: start prices are shown")
            shot("models-text")
            pg.keyboard.press("Escape")
            pg.close()
        br.close()
    print("OK" if not bad else f"{len(bad)} problems")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
