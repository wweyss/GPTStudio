"""Builds static/reel-demos/index.json for the «Рилсы и фильмы» intro (three-stage showcase in app.html).

    python scripts/make_reel_demo_manifest.py [--dir static/reel-demos] [--dry-run]

Drop the files into the folder under fixed names, then run the script and commit the folder:
  f1.webp f2.webp f3.webp   - three storyboard frames (webp / jpg / png)
  motion.mp4 + motion.webp  - stage 2: vertical motion clip and its poster
  cut.mp4 + cut.webp        - stage 3: final cut and its poster
  the same names with a t_ prefix (t_f1.webp, t_motion.mp4, t_cut.mp4 ...) form the «Мультик» set (index.json key toon)
Texts (lines, cut subtitle / meta, idea) are kept from an existing index.json and can be edited there by hand.
No network and no paid calls: the script only reads the folder.
"""
import argparse
import json
import os
import re
import sys

NAME = re.compile(r"[a-z0-9_-]{1,40}\.(?:webp|jpg|png|mp4)")   # the same rule as the /static/reel-demos/{name} route
IMAGE_EXT = ("webp", "jpg", "png")
MAX_MP4 = 3 * 1024 * 1024
TEXT_KEYS = ("lines", "idea")


def find(directory, stem, exts):
    for ext in exts:
        if os.path.isfile(os.path.join(directory, f"{stem}.{ext}")):
            return f"{stem}.{ext}"
    return ""


def section(directory, prefix, old, problems):
    """One showcase set: «Кино» uses f1.webp / motion.mp4 / cut.mp4, «Мультик» the same names with the t_ prefix (t_f1.webp ...)."""
    out = {}
    frames = [find(directory, f"{prefix}f{i}", IMAGE_EXT) for i in (1, 2, 3)]
    if all(frames):
        out["frames"] = frames
    elif any(frames):
        problems.append(f"Нужны все три кадра {prefix}f1, {prefix}f2, {prefix}f3 — иначе используются встроенные.")
    for key in ("motion", "cut"):
        item = {}
        poster, video = find(directory, prefix + key, IMAGE_EXT), find(directory, prefix + key, ("mp4",))
        if poster:
            item["poster"] = poster
        if video:
            item["video"] = video
        if video and not poster:
            problems.append(f"{prefix}{key}.mp4 без постера {prefix}{key}.webp: до загрузки и при «уменьшении движения» будет пусто.")
        if key == "cut":
            for text in ("subtitle", "meta"):
                if isinstance(old.get("cut"), dict) and old["cut"].get(text):
                    item[text] = old["cut"][text]
        if item:
            out[key] = item
    for key in TEXT_KEYS:
        if old.get(key):
            out[key] = old[key]
    return out


def build_manifest(directory):
    """-> (manifest dict, problems list). Only files that exist and pass the checks are listed."""
    problems, out = [], {}
    old = {}
    path = os.path.join(directory, "index.json")
    if os.path.isfile(path):
        try:
            old = json.load(open(path, encoding="utf-8")) or {}
        except (OSError, ValueError):
            problems.append("index.json повреждён — тексты взяты по умолчанию.")
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        if name == "index.json":
            continue
        full = os.path.join(directory, name)
        if not NAME.fullmatch(name):
            problems.append(f"{name}: допустимы имена a-z, 0-9, _ и -, форматы webp, jpg, png, mp4.")
        elif name.endswith(".mp4") and os.path.getsize(full) > MAX_MP4:
            problems.append(f"{name}: {os.path.getsize(full) // 1024} КБ — больше 3 МБ, сожмите ролик.")
    for prefix, key_out, prior in (("", None, old), ("t_", "toon", old.get("toon") if isinstance(old.get("toon"), dict) else {})):
        part = section(directory, prefix, prior, problems)
        if key_out:
            if part:
                out[key_out] = part
        else:
            out.update(part)
    return out, problems


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "static", "reel-demos"))
    ap.add_argument("--dry-run", action="store_true", help="показать результат, не записывая index.json")
    args = ap.parse_args(argv)
    os.makedirs(args.dir, exist_ok=True) if not args.dry_run else None
    manifest, problems = build_manifest(args.dir)
    for line in problems:
        print("ПРОБЛЕМА:", line)
    print(json.dumps(manifest, ensure_ascii=False, indent=1))
    if problems:
        print("Исправьте замечания и запустите скрипт снова: index.json не записан.")
        return 1
    if args.dry_run:
        print("Пробный запуск: index.json не записан.")
        return 0
    with open(os.path.join(args.dir, "index.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print("Готово: index.json записан. Закоммитьте папку static/reel-demos/ — студия подхватит ролики сама.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
