"""Synchronize generated inline marks and favicon from brand/gptstudio-logo.svg.

Run from anywhere: python scripts/sync_gptstudio_logo.py [--check].
The inline instances have distinct SVG ids (app header and sidebar coexist).
"""
import argparse
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "brand/gptstudio-logo.svg"


def inline_logo(source, instance, size):
    body = re.sub(r"<!--.*?-->", "", source, flags=re.S)
    body = re.sub(r"<title\b.*?</title>", "", body, flags=re.S)
    body = re.sub(r">\s+<", "><", body)
    body = re.sub(r"\s+", " ", body).strip()
    body = re.sub(r"<svg[^>]*>", f'<svg class="lgsvg" viewBox="0 0 800 800" width="{size}" height="{size}" aria-hidden="true" focusable="false">', body, count=1)
    return body.replace("gs-logo-", f"gs-logo-{instance}-")


def outputs():
    source = SOURCE.read_text(encoding="utf-8")
    result = {}
    for page, size in (("landing.html", 32), ("glossary.html", 32), ("app.html", 30)):
        text = (ROOT / page).read_text(encoding="utf-8")
        text, count = re.subn(r'(<span class="lg-mark">)<svg class="lgsvg".*?</svg>', lambda m: m[1]+inline_logo(source, "header", size), text, flags=re.S)
        if count != 1:
            raise ValueError(f"{page}: expected exactly one header mark, got {count}")
        if page == "app.html":
            text, count = re.subn(r"const BRAND_SVG='.*?';", lambda _: "const BRAND_SVG='"+inline_logo(source, "sidebar", 28)+"';", text, flags=re.S)
            if count != 1:
                raise ValueError("app sidebar mark missing")
        result[page] = text
    index = (ROOT / "index.html").read_text(encoding="utf-8")
    index, count = re.subn(r'(<span class="mark">)(?:✳|<svg class="lgsvg".*?</svg>)(</span>)', lambda m: m[1]+inline_logo(source, "mini", 30)+m[2], index, flags=re.S)
    if count != 1:
        raise ValueError("Mini App mark missing")
    result["index.html"] = result["docs/index.html"] = index
    # Keep the favicon transparent, matching the source mark.
    favicon = source
    result["favicon.svg"] = favicon
    result["docs/favicon.svg"] = favicon
    result["docs/themes.css"] = (ROOT / "themes.css").read_text(encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = []
    for name, value in outputs().items():
        path = ROOT / name
        if not path.exists() or path.read_text(encoding="utf-8") != value:
            if args.check:
                stale.append(name)
            else:
                path.write_text(value)
    if stale:
        parser.error("Stale brand files: "+", ".join(stale))


if __name__ == "__main__":
    main()
