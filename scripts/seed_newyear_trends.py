"""One-off CLI: New Year 2027 showcase pack for the Ideas gallery (до/после, видео, открытки) — real, PAID provider calls.
Pipeline = the existing one: generate assets (resumable) -> build a ZIP for the admin importer (trend_import: ref ids launch-2701 ...,
so a repeated run updates the same cards and never duplicates) -> optionally upload it to /api/admin/site-trends/import.

    python scripts/seed_newyear_trends.py --dry-run                      # plan, catalog keys, estimated USD/RUB; no network, no spend
    python scripts/seed_newyear_trends.py [--per-category 7] [--max-usd 6]   # generate missing assets, build scripts/newyear_trends.zip
    python scripts/seed_newyear_trends.py --upload https://gptstudioai.ru --cookie gs_session=... --csrf TOKEN [--commit]   # dry import unless --commit

Models (catalog keys): Nano Banana 3 `banana3` (photos + cards), `edit_banana3` (After = image-to-image of Before), HappyWan 4.0 `wan` (5 s video).
Needs OPENROUTER_API_KEY (+ HTTPS_PROXY as in production). Files that already exist in scripts/newyear_assets/ are skipped (no second charge)."""
import argparse
import asyncio
import hashlib
import io
import json
import os
import sys
import zipfile
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
ASSETS = os.path.join(HERE, "newyear_assets")
OUT = os.path.join(HERE, "newyear_trends.zip")
BASE = 2700   # card ids 2701... -> refs launch-2701...
IMAGE, EDIT, VIDEO = "banana3", "edit_banana3", "wan"
VIDEO_SECONDS, VIDEO_RES = 5, "480p"

# (slug, title, base "Before" prompt, New Year transformation prompt)
PAIRS = [
    ("sparklers", "Новогодний вечер со бенгальскими огнями", "Natural unposed portrait of a young woman in a plain grey coat standing on a city street, daylight, neutral background, 3:4 photo.",
     "Transform into a snowy St. Petersburg evening: the same person holds glowing sparklers, falling snow, warm street lamps and garlands on historic buildings, magical bokeh, keep face and identity unchanged."),
    ("fireplace", "Уютный свитер у камина", "Natural portrait of a young man in a plain t-shirt sitting on a sofa in an ordinary living room, daylight, 3:4 photo.",
     "Restyle as a cozy New Year evening: the same person in a chunky knitted Christmas sweater by a crackling fireplace, decorated fir tree, mug of tea, warm glow, keep face and identity unchanged."),
    ("snowglobe", "Вы в снежном шаре", "Clean close portrait of a smiling woman against a plain wall, soft daylight, 3:4 photo.",
     "Turn the person into a detailed glass snow-globe figurine on a wooden shelf, tiny snowy village inside, falling snow flakes, glossy reflections, warm lights, the figurine clearly resembles the person."),
    ("zarubin", "Советская открытка 60-х", "Simple portrait of a couple standing together in a plain room, daylight, 4:5 photo.",
     "Repaint as a retro 1960s Soviet New Year postcard in the style of Zarubin: gouache texture, rosy cheeks, fur hats, snowy fir branches, Kremlin-like towers in the background, keep the likeness of both people, no text."),
    ("editorial", "Зимний люкс-эдитореал", "Natural portrait of a stylish woman in a dark coat against an ordinary street, overcast daylight, 3:4 photo.",
     "Luxury winter editorial: the same person in a white fur coat among snow-covered pines at blue hour, soft golden lights, high-fashion magazine look, sharp details, keep face and identity unchanged."),
    ("pet", "Праздничный портрет питомца", "Simple photo of a cute fluffy cat sitting on a plain floor, daylight, 1:1 photo.",
     "Festive portrait of the same pet wearing a tiny red Santa hat and a knitted scarf next to a decorated fir tree with garlands, warm bokeh, snowy window behind, keep the pet's fur and face unchanged."),
    ("skating", "Каток в огнях", "Casual portrait of a family of three (parents and a child) in plain winter jackets outdoors, daylight, 4:5 photo.",
     "Place the same family on an ice-skating rink at dusk with strings of glowing lights, falling snow, steam from hot drinks, happy mood, keep the faces and identities unchanged."),
]
# (slug, title, text prompt, ratio) — standalone cards; the first three also become first frames of the image-to-video clips
CARDS = [
    ("tree2027", "Открытка «С Новым 2027 годом»", "Viral New Year 2027 greeting card: glowing decorated fir tree with golden lights, snowy cozy window, elegant warm composition, the number 2027 in subtle gold lettering.", "4:5"),
    ("midnight", "Бой курантов", "Magical New Year night greeting visual: snowy Moscow evening, glowing Kremlin tower clock near midnight, golden fireworks, falling snow, festive and warm.", "4:5"),
    ("garland", "Гирлянды и снегопад", "Cozy winter aesthetic: warm string lights on a snowy porch, steaming cocoa, knitted blanket, soft bokeh, ready-to-send New Year postcard, no text.", "4:5"),
    ("champagne", "Шампанское 2027", "Two champagne flutes clinking with golden sparks and confetti, dark festive background, bokeh lights, luxurious New Year 2027 mood.", "4:5"),
    ("snowman", "Весёлый снеговик", "Cute handmade snowman in a red scarf on a snowy yard at twilight, glowing garlands, charming children's postcard illustration, warm colours, no text.", "4:5"),
    ("train", "Новогодний экспресс", "Vintage retro postcard: a festive steam train with lit windows passing a snowy forest under the stars, gouache style, nostalgic, no text.", "4:5"),
    ("gifts", "Подарки под ёлкой", "Overhead flat-lay of wrapped gifts, pine branches, cinnamon, star lights and a handwritten-style blank card, cozy New Year 2027 mood, no text.", "4:5"),
]
# (slug, title, prompt, first-frame card slug or None)
VIDEOS = [
    ("city", "Новогодний город в огнях", "Cinematic snowy city at night, glittering street lights, slow camera glide, falling snow, festive garlands, New Year atmosphere.", None),
    ("cabin", "Камин в лесном домике", "Cozy cabin interior, crackling fireplace, decorated fir tree twinkling lights, snow falling outside the window, slow push-in.", None),
    ("postcard", "Оживающая открытка со снегом", "Animated vintage New Year postcard, gently falling snow, glowing garlands pulsing softly, tiny stars twinkling.", None),
    ("fireworks", "Салют и шампанское 2027", "Sparkling champagne pouring into flutes, golden fireworks bursting over a night sky behind, celebratory mood, slow motion.", None),
    ("tree-live", "Ёлка оживает", "The tree glows, lights twinkle, snow drifts slowly past the window, a gentle camera push-in.", "tree2027"),
    ("midnight-live", "Куранты и салют", "Fireworks bloom over the towers, snow keeps falling, the clock glows, subtle camera movement.", "midnight"),
    ("garland-live", "Тёплые гирлянды", "Garland lights twinkle warmly, steam rises from the cocoa, snowflakes drift in the air, cozy slow motion.", "garland"),
]


def load_env():
    path = os.path.join(ROOT, ".env")
    if os.path.isfile(path):
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def jobs(n):
    """-> ordered list of dicts {kind, id, slug, path, ...}. Ids are stable: pairs 2701+, videos 2711+, cards 2721+ (launch-<id> refs)."""
    out = []
    for i, (slug, title, before, after) in enumerate(PAIRS[:n]):
        out.append({"kind": "pair", "id": BASE + 1 + i, "slug": slug, "title": title, "before": before, "prompt": after,
                    "files": (f"{BASE + 1 + i}_{slug}_before.png", f"{BASE + 1 + i}_{slug}_after.png")})
    for i, (slug, title, prompt, frame) in enumerate(VIDEOS[:n]):
        out.append({"kind": "video", "id": BASE + 11 + i, "slug": slug, "title": title, "prompt": prompt, "frame": frame,
                    "files": (f"{BASE + 11 + i}_{slug}.mp4",)})
    for i, (slug, title, prompt, ratio) in enumerate(CARDS[:n]):
        out.append({"kind": "card", "id": BASE + 21 + i, "slug": slug, "title": title, "prompt": prompt, "ratio": ratio,
                    "files": (f"{BASE + 21 + i}_{slug}.png",)})
    return out


def usd(key):
    import models_catalog as mc
    return Decimal(mc.ALL[key].fallback_usd)


def cost(job):
    """Estimated USD of the calls still missing for a job (existing files are free)."""
    todo = [not os.path.isfile(os.path.join(ASSETS, f)) for f in job["files"]]
    if job["kind"] == "pair":
        return (usd(IMAGE) if todo[0] else 0) + (usd(EDIT) if todo[1] else 0)
    if job["kind"] == "video":
        return usd(VIDEO) if todo[0] else 0
    return usd(IMAGE) if todo[0] else 0


def plan(todo, rate):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    import models_catalog as mc
    for key in (IMAGE, EDIT, VIDEO):
        spec = mc.ALL[key]
        print(f"модель {key}: {spec.title} ({spec.model}), оценка ${spec.fallback_usd}")
    total = Decimal(0)
    for job in todo:
        c = Decimal(cost(job))
        total += c
        print(f"  {job['id']} {job['kind']:5} {job['slug']:14} ≈ ${c:.3f}{'  (готово)' if not c else ''}")
    print(f"итого ≈ ${total:.2f} ≈ {total * Decimal(str(rate)):.0f} ₽ (курс {rate} ₽/$, оценка по fallback-ценам каталога; фактически — по счёту провайдера)")
    return total


async def generate(todo, max_usd):
    from ai_provider import AIConfig, edit_image, generate_image, generate_video
    import models_catalog as mc
    cfg = AIConfig.from_env()
    if cfg is None:
        sys.exit("Нет OPENROUTER_API_KEY (в .env или окружении).")
    os.makedirs(ASSETS, exist_ok=True)
    path = lambda name: os.path.join(ASSETS, name)
    spent, failed = Decimal(0), []

    def save(name, data):
        with open(path(name), "wb") as fh:
            fh.write(data)

    async def spend(call, key):
        nonlocal spent
        if spent >= Decimal(str(max_usd)):
            raise RuntimeError("лимит --max-usd достигнут")
        result = await call
        spent += Decimal(str(getattr(result, "api_usd", None) or usd(key)))
        return result

    # cards first: videos may use them as first frames
    for job in sorted(todo, key=lambda j: {"card": 0, "pair": 1, "video": 2}[j["kind"]]):
        try:
            if job["kind"] == "card" and not os.path.isfile(path(job["files"][0])):
                r = await spend(generate_image(cfg, mc.ALL[IMAGE].model, job["prompt"], job["ratio"]), IMAGE)
                save(job["files"][0], r.data)
            elif job["kind"] == "pair":
                before, after = job["files"]
                if not os.path.isfile(path(before)):
                    r = await spend(generate_image(cfg, mc.ALL[IMAGE].model, job["before"], "3:4"), IMAGE)
                    save(before, r.data)
                if not os.path.isfile(path(after)):
                    src = open(path(before), "rb").read()
                    r = await spend(edit_image(cfg, mc.ALL[EDIT].model, job["prompt"], src, "image/png"), EDIT)
                    save(after, r.data)
            elif job["kind"] == "video" and not os.path.isfile(path(job["files"][0])):
                frame = None
                if job["frame"]:
                    card = next(c for c in jobs(len(CARDS)) if c["kind"] == "card" and c["slug"] == job["frame"])
                    frame = (open(path(card["files"][0]), "rb").read(), "image/png")
                r = await spend(generate_video(cfg, job["prompt"], mc.ALL[VIDEO].model, VIDEO_SECONDS, VIDEO_RES, frame, ratio="16:9" if not frame else None), VIDEO)
                save(job["files"][0], r.data)
            print("ok", job["id"], job["slug"])
        except Exception as error:   # one failure never stops the batch; a rerun continues where it stopped
            failed.append(job["id"])
            print("FAIL", job["id"], job["slug"], type(error).__name__, str(error)[:100])
    print(f"готово, оценка расходов ≈ ${spent:.2f}; ошибок: {len(failed)}")


def build(todo):
    """-> (zip bytes, items, skipped files). A job missing any file is skipped and reported, never invented."""
    items, skipped = [], []
    for job in todo:
        paths = [os.path.join(ASSETS, f) for f in job["files"]]
        if not all(os.path.isfile(p) for p in paths):
            skipped.append(job["slug"])
            continue
        entry = {"id": job["id"], "title": job["title"], "category": "Новый год 2027", "status": "accepted", "publish_candidate": True,
                 "assets": [{"file": f"media/{f}", "sha256": hashlib.sha256(open(p, "rb").read()).hexdigest()} for f, p in zip(job["files"], paths)]}
        if job["kind"] == "pair":
            entry.update(model=IMAGE, reference_count_min=1, presentation="before_after", prompt=job["prompt"])
        elif job["kind"] == "video":
            entry.update(model=VIDEO, reference_count_min=0, presentation="image", prompt=job["prompt"])
        else:
            entry.update(model=IMAGE, reference_count_min=0, presentation="image", prompt=job["prompt"])
        items.append(entry)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("launch_catalog.json", json.dumps({"items": items}, ensure_ascii=False, indent=1))
        for entry in items:
            for a in entry["assets"]:
                z.write(os.path.join(ASSETS, os.path.basename(a["file"])), a["file"])
    return buf.getvalue(), items, skipped


def upload(blob, base, cookie, csrf, commit):
    import urllib.request
    boundary = "----ny" + hashlib.sha1(blob).hexdigest()[:12]
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
             for k, v in (("mode", "commit" if commit else "dry"), ("overwrite", "1"))]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="newyear_trends.zip"\r\nContent-Type: application/zip\r\n\r\n'.encode() + blob + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    base = base.rstrip("/")
    req = urllib.request.Request(base + "/api/admin/site-trends/import", data=b"".join(parts), method="POST",
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}", "Cookie": cookie, "X-CSRF-Token": csrf, "Origin": base})
    with urllib.request.urlopen(req, timeout=300) as resp:
        print(resp.status, resp.read()[:2000].decode("utf-8", "replace"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="only print the plan and the estimated cost")
    ap.add_argument("--per-category", type=int, default=7)
    ap.add_argument("--max-usd", type=float, default=6.0, help="stop generating after this much estimated spend")
    ap.add_argument("--usd-rub", type=float, default=85.0)
    ap.add_argument("--upload", default="")
    ap.add_argument("--cookie", default="")
    ap.add_argument("--csrf", default="")
    ap.add_argument("--commit", action="store_true")
    args = ap.parse_args(argv)
    if not 1 <= args.per_category <= 7:
        sys.exit("--per-category: 1..7")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    load_env()
    todo = jobs(args.per_category)
    plan(todo, args.usd_rub)
    if args.dry_run:
        return
    asyncio.run(generate(todo, args.max_usd))
    blob, items, skipped = build(todo)
    if not items:
        sys.exit("Нет готовых карточек.")
    open(OUT, "wb").write(blob)
    import trend_import as ti
    parsed, errors = ti.parse_items(ti.Package(blob, "newyear_trends.zip"))
    off = [p["ref_id"] for p in parsed if p.get("disabled_reason")]
    print(f"пакет {OUT}: карточек {len(items)}, пропущено (нет файлов) {len(skipped)}, ошибок {len(errors)}, будут выключены {off}")
    for e in errors:
        print("  ошибка", e)
    if args.upload:
        upload(blob, args.upload, args.cookie, args.csrf, args.commit)


if __name__ == "__main__":
    main()
