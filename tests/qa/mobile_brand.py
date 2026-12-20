"""Offline brand regression: all themes, actual pages and responsive Mini App."""
import sys
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

root = Path(sys.argv[1])
themes = ("default", "indigo", "burgundy", "emerald", "sapphire", "ruby", "orchid",
          "platinum", "titanium", "crimson", "aqua", "amethyst")
with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path=sys.argv[2], args=["--no-sandbox"])
    for name in ("landing", "app", "glossary", "index"):
        page = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)

        def respond(route):
            url = urlparse(route.request.url)
            if url.netloc != "local.test":
                return route.abort()
            path = url.path.lstrip("/")
            mapped = {"": name + ".html", "app": "app.html", "studio": "app.html", "themes.css": "themes.css",
                      "favicon.svg": "favicon.svg", "gs-library.js": "docs/gs-library.js",
                      "gs-mobile.js": "docs/gs-mobile.js", "gs-studio.js": "docs/gs-studio.js",
                      "gs-music.js": "docs/gs-music.js", "gs-music.css": "docs/gs-music.css"}
            if path in mapped:
                return route.fulfill(path=root / mapped[path])
            if path.startswith("api/"):
                return route.fulfill(json={"ok": False})
            return route.abort()

        page.route("**/*", respond)
        page.add_init_script("sessionStorage.setItem('gs_adblock_hint_closed','1');localStorage.setItem('gs_cookie_ok','1');localStorage.setItem('gs_theme','default')")
        page.goto("https://local.test/" + ("studio#profile" if name == "app" else ""))
        selector = ".brand .mark .lgsvg" if name == "index" else "header .lg-mark .lgsvg"
        page.locator(selector).first.wait_for()
        if name == "index":
            page.locator("gs-mobile").wait_for()
        for width in (390, 1280, 390):
            page.set_viewport_size({"width": width, "height": 844})
            seen = set()
            for theme in themes:
                page.evaluate("(t) => document.documentElement.dataset.theme=t", theme)
                mark = page.locator(selector).first
                assert mark.is_visible(), (name, width, theme)
                assert mark.evaluate("e => e.getAttribute('viewBox')") == "0 0 800 800"
                stops = mark.evaluate("""e => ['hi','mid','lo'].map(k => {
                    const el=e.querySelector('.gs-brand-'+k);
                    const paint=document.createElement('span');
                    paint.style.color=getComputedStyle(document.documentElement).getPropertyValue('--ac-'+k).trim();
                    document.body.append(paint);
                    const expected=getComputedStyle(paint).color;
                    paint.remove();
                    const actual=getComputedStyle(el).stopColor;
                    if(actual!==expected)throw Error(k+': '+actual+' != '+expected);
                    return actual;
                })""")
                seen.add(tuple(stops))
                if name == "app":
                    side = page.locator(".sbrand .lgsvg")
                    assert side.count() == 1
                    assert side.evaluate("e=>!!e.querySelector('#gs-logo-sidebar-glass')")
            assert len(seen) == len(themes), (name, width, seen)
        print(f"PASS brand {name}: twelve live colours, 390/1280/390 px")
        page.close()
    browser.close()
