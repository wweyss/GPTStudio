"""One-time PAID generation of the «Рилсы и фильмы» intro showcase (static/reel-demos/).

    python scripts/generate_reel_demo_assets.py --dry-run [--set toon]            # plan + estimate, no network, no spend (--set toon = the «Мультик» set, files with a t_ prefix)
    python scripts/generate_reel_demo_assets.py --stage frames --yes              # 3 scenes x N 4K variants (Kie Nano Banana Pro) -> pick the best
    python scripts/generate_reel_demo_assets.py --stage video --pick a,b,a --yes  # 3 Veo 3.1 clips from the picked frames + local ffmpeg cut
    python scripts/generate_reel_demo_assets.py --stage all --yes                 # both

Safety: nothing is paid without --yes; --max-usd is a hard ceiling for ONE run (estimates are checked before every call, reported costs after);
every result is stored in scripts/reel_demo_assets/ and existing files are skipped, so a rerun never pays twice. Prices (OpenRouter live catalog
2026-12-26, Kie from kie_client.KNOWN_KIE_COSTS): Veo 3.1 1080p without audio $0.20/s (slots of 4 / 6 / 8 s), Nano Banana Pro 4K on Kie $0.12
(on OpenRouter a 4K image is token-priced, about $0.24, so Kie is used). Clip audio is not requested (the showcase is muted anyway). Final files are
re-encoded locally (free) to <= 3 MB into static/reel-demos/ and index.json is rebuilt by make_reel_demo_manifest.
Keys come from the environment or the repo-root .env (never printed); --proxy (or HTTPS_PROXY) is the explicit Xray proxy.
"""
import argparse
import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from decimal import Decimal

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
sys.stdout.reconfigure(encoding="utf-8")

ASSETS = os.path.join(HERE, "reel_demo_assets")
OUT = os.path.join(HERE, "..", "static", "reel-demos")
KIE_BASE = "https://api.kie.ai"
FADE = 0.4
MAX_MP4 = 3 * 1024 * 1024
VIDEO_USD = {"google/veo-3.1": {"720p": "0.20", "1080p": "0.20", "4K": "0.40"},   # without audio, $/s (OpenRouter /videos/models)
             "google/veo-3.1-fast": {"720p": "0.08", "1080p": "0.10", "4K": "0.25"}}
FRAME_MODELS = {"banana_pro": "4K", "banana3": "4K"}   # catalog key -> tier; USD from kie_client.KNOWN_KIE_COSTS

HERO = "the same hero in every scene: a middle-aged man with a stubble, a dark fedora and a long charcoal trench coat"
TOON_HERO = ("the same hero in every scene: a cute round orange fox barista cub with big expressive green eyes, a fluffy white-tipped tail, a small teal apron "
             "and a tiny red scarf, identical colors and proportions in every frame")
SETS = {
    "cine": {
        "prefix": "", "frame_model": "banana_pro", "video_model": "google/veo-3.1", "resolution": "1080p",
        "style": ("cinematic film still, vertical 9:16, neon-noir rainy night city, teal and magenta neon, wet asphalt reflections, shallow depth of field, "
                  "35mm anamorphic look, rich contrast, fine film grain, ultra detailed, photorealistic"),
        "scenes": [
            ("Неоновое кафе, дождь за окном",
             f"{HERO}, seen from behind at a rain-streaked window of a glowing neon coffee shop, a motorcycle passes on the wet street outside, steam, bokeh lights",
             "slow cinematic push-in towards the window, rain drops running down the glass, neon reflections shimmer, a motorcycle passes in the background, steam rises"),
            ("Бариста готовит кофе",
             f"a barista pours espresso at a night street coffee stall under a red umbrella in the rain, steam and neon signs, {HERO} waits in the blurred background",
             "smooth camera glide around the stall, steam swirls, coffee pours in a thin stream, rain falls through the neon light, people walk in the blurred background"),
            ("Первый глоток на рассвете",
             f"extreme cinematic close-up of {HERO} taking the first sip of coffee, first warm dawn light mixing with the last neon, drizzle on the fedora brim",
             "slow dolly-in on the face, he lifts the cup and sips, the neon fades into warm sunrise light, rain thins out, a faint smile"),
        ],
        "subtitle": "«Этот кофе меняет всё…»", "idea": "Рекламный ролик кофейни за 20 сек",
    },
    "toon": {
        "prefix": "t_", "frame_model": "banana3", "video_model": "google/veo-3.1-fast", "resolution": "1080p",
        "style": ("premium 3D animated feature film frame, Pixar-quality, vertical 9:16, warm golden-hour palette with a touch of teal, soft volumetric light, "
                  "glossy expressive materials, rounded friendly shapes, shallow depth of field, rich colorful details, no text"),
        "scenes": [
            ("Лисёнок открывает кофейню на рассвете",
             f"{TOON_HERO}, flipping the sign of his tiny cozy coffee shop to OPEN at sunrise, cobblestone street, warm light through morning mist, flower pots",
             "gentle camera push-in, the fox flips the sign and waves, his tail swishes, morning mist drifts, warm sunlight sweeps across the street"),
            ("Варит волшебный кофе",
             f"{TOON_HERO}, pouring glowing coffee into a cup at a cozy counter, the steam forms sparkling swirls and little stars, copper machine, warm lamps",
             "smooth orbit around the counter, the coffee pours, steam curls into sparkles and stars, the fox beams proudly, lights twinkle"),
            ("Гости улыбаются",
             f"{TOON_HERO}, serving cups to a happy crowd of cute animal guests, a bear, a rabbit and an owl at small tables, confetti and warm festive lights",
             "slow dolly-out revealing the joyful cafe, guests raise cups and cheer, confetti falls, the fox bows with a big smile"),
        ],
        "subtitle": "«Кофе с характером!»", "idea": "Мультяшный ролик про лисёнка-бариста за 20 сек",
    },
}
CUR = SETS["cine"]   # the set of this run (chosen by --set in main())
STYLE, SCENES, SUBTITLE = CUR["style"], CUR["scenes"], CUR["subtitle"]


def secret(name):
    value = os.getenv(name, "").strip()
    env = os.path.join(HERE, "..", ".env")
    if not value and os.path.isfile(env):
        for line in open(env, encoding="utf-8"):
            if line.startswith(name + "="):
                value = line.split("=", 1)[1].strip().strip("\"'")
    return value


class Budget:
    def __init__(self, cap):
        self.cap, self.spent = Decimal(str(cap)), Decimal(0)

    def ask(self, usd, what):
        if self.spent + Decimal(str(usd)) > self.cap:
            raise SystemExit(f"STOP: {what} (~${usd}) превысит потолок --max-usd {self.cap}; уже потрачено ~${self.spent}.")

    def pay(self, usd):
        self.spent += Decimal(str(usd))


def plan(args):
    import kie_client
    frame_usd = Decimal(kie_client.KNOWN_KIE_COSTS[args.frame_model][FRAME_MODELS[args.frame_model]])
    clip_usd = Decimal(VIDEO_USD[args.video_model][args.resolution]) * args.duration
    return frame_usd, clip_usd


def show_plan(args, frame_usd, clip_usd):
    n = len(SCENES)
    frames, clips = n * args.variants * frame_usd, n * clip_usd
    print(f"Кадры: {n} сцены x {args.variants} вар. x ${frame_usd} ({args.frame_model} {FRAME_MODELS[args.frame_model]}, Kie) = ${frames}")
    print(f"Видео: {n} клипа x {args.duration} с x ${VIDEO_USD[args.video_model][args.resolution]}/с ({args.video_model} {args.resolution}, без звука) = ${clips}")
    print(f"Итого этап(ы) '{args.stage}': ${(frames if args.stage != 'video' else 0) + (clips if args.stage != 'frames' else 0)}  (потолок --max-usd {args.max_usd})")
    for i, (name, _, _) in enumerate(SCENES, 1):
        print(f"  сцена {i}: {name}")


# ---------------------------------------------------------------- frames (Kie)
def kie(method, path, key, opener, body=None):
    req = urllib.request.Request(KIE_BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "gptstudio-reel-demo"})
    with opener.open(req, timeout=60) as resp:
        payload = json.load(resp)
    if payload.get("code") != 200:
        raise RuntimeError("Kie code %s" % payload.get("code"))   # the body may carry account details: never echoed
    return payload["data"]


def kie_frame(prompt, args, key, opener):
    import kie_client
    from PIL import Image
    model = kie_client.KNOWN_IMAGE_ROUTES[args.frame_model]
    body = kie_client.image_payload(model, prompt, ratio="9:16", resolution=FRAME_MODELS[args.frame_model])
    task = kie("POST", "/api/v1/jobs/createTask", key, opener, {"model": model, "input": body})["taskId"]
    for _ in range(120):
        time.sleep(5)
        info = kie("GET", "/api/v1/jobs/recordInfo?taskId=" + task, key, opener)
        if info.get("state") == "success":
            url = json.loads(info["resultJson"])["resultUrls"][0]
            with opener.open(urllib.request.Request(url, headers={"User-Agent": "gptstudio-reel-demo"}), timeout=120) as resp:
                return Image.open(io.BytesIO(resp.read())).convert("RGB")
        if info.get("state") == "fail":
            raise RuntimeError("Kie task failed: %s" % str(info.get("failMsg"))[:120])
    raise RuntimeError("Kie task timed out")


def frame_path(i, v):
    return os.path.join(ASSETS, f"{CUR['prefix']}frame{i}{v}.jpg")


def run_frames(args, budget, frame_usd):
    key = secret("KIE_API_KEY")
    if not key:
        raise SystemExit("KIE_API_KEY не задан (окружение или .env).")
    opener = urllib.request.build_opener(*([urllib.request.ProxyHandler({"https": args.proxy, "http": args.proxy})] if args.proxy else []))
    for i, (_, look, _) in enumerate(SCENES, 1):
        for v in "abcd"[:args.variants]:
            path = frame_path(i, v)
            if os.path.isfile(path):
                print("есть", os.path.basename(path))
                continue
            budget.ask(frame_usd, f"кадр {i}{v}")
            try:
                img = kie_frame(f"{look}. {STYLE}", args, key, opener)
            except Exception as error:   # one failed frame is not charged by Kie and does not stop the run
                print("сбой", f"{i}{v}", type(error).__name__, str(error)[:120])
                continue
            img.save(path, "JPEG", quality=92)
            budget.pay(frame_usd)
            print("записан", os.path.basename(path), img.size)


# ---------------------------------------------------------------- video (OpenRouter Veo)
def clip_path(i):
    return os.path.join(ASSETS, f"{CUR['prefix']}clip{i}.mp4")


def start_frame(path):
    from PIL import Image
    im = Image.open(path).convert("RGB")
    im.thumbnail((1080, 1920))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue(), "image/jpeg"


async def run_video(args, budget, clip_usd, picks):
    import ai_provider
    cfg = ai_provider.AIConfig(secret("OPENROUTER_API_KEY"))
    if not cfg.api_key:
        raise SystemExit("OPENROUTER_API_KEY не задан (окружение или .env).")
    for i, (_, _, motion) in enumerate(SCENES, 1):
        if os.path.isfile(clip_path(i)):
            print("есть", os.path.basename(clip_path(i)))
            continue
        src = frame_path(i, picks[i - 1])
        if not os.path.isfile(src):
            raise SystemExit(f"Нет кадра {os.path.basename(src)}: сначала --stage frames.")
        budget.ask(clip_usd, f"клип {i}")
        try:
            out = await ai_provider.generate_video(cfg, f"{motion}. {STYLE}. No text, no subtitles, no watermark.", args.video_model, args.duration, args.resolution,
                                                   start_frame(src), audio=False, ratio="9:16", max_wait=900)
        except ai_provider.UnknownOutcome:
            raise SystemExit(f"Клип {i}: исход неизвестен (задача могла пойти и списаться). Проверьте аккаунт OpenRouter, повторный платный запуск остановлен.")
        except ai_provider.AIError as error:
            print("сбой клипа", i, str(error)[:160])
            continue
        open(clip_path(i), "wb").write(out.data)
        budget.pay(out.api_usd if out.api_usd else clip_usd)
        print("записан", os.path.basename(clip_path(i)), f"{len(out.data) // 1024} КБ", f"(~${out.api_usd or clip_usd})")


# ---------------------------------------------------------------- local assembly (free)
def ffmpeg(*cmd):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *cmd], check=True, cwd=ASSETS)


def font_file():
    for p in ("C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.isfile(p):
            return p.replace(":", "\\:")
    raise SystemExit("Не найден шрифт с кириллицей (arialbd.ttf / DejaVuSans-Bold.ttf).")


def encode(filtergraph, inputs, out, last):
    for crf in (27, 30, 33, 36):
        ffmpeg(*inputs, "-filter_complex", filtergraph, "-map", last, "-an", "-c:v", "libx264", "-preset", "slow", "-crf", str(crf),
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", out)
        size = os.path.getsize(os.path.join(ASSETS, out))
        if size <= MAX_MP4:
            return size
    raise SystemExit(f"{out}: даже при crf 36 больше 3 МБ ({size // 1024} КБ). Уменьшите --duration.")


def assemble(args, picks):
    from PIL import Image
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg не найден в PATH.")
    d, n, pre = args.duration, len(SCENES), CUR["prefix"]
    clips = [clip_path(i) for i in range(1, n + 1)]
    if not all(os.path.isfile(c) for c in clips):
        raise SystemExit("Не все клипы готовы: запустите --stage video ещё раз (готовые не оплачиваются повторно).")
    names = [os.path.basename(c) for c in clips]
    # motion: stage 2 shows the second scene alive
    size = encode("[0:v]scale=540:960:flags=lanczos,fps=24,format=yuv420p[v]", ["-i", names[1]], f"{pre}motion.mp4", "[v]")
    print(f"{pre}motion.mp4", size // 1024, "КБ")
    # cut: three scenes cross-faded, with the subtitle over the last third of the clip
    open(os.path.join(ASSETS, "sub.txt"), "w", encoding="utf-8").write(SUBTITLE)
    sc = "".join(f"[{i}:v]scale=540:960:flags=lanczos,fps=24,format=yuv420p,setsar=1[s{i}];" for i in range(n))
    chain, prev, total = "", "s0", d
    for i in range(1, n):
        chain += f"[{prev}][s{i}]xfade=transition=fade:duration={FADE}:offset={total - FADE:.2f}[x{i}];"
        prev, total = f"x{i}", total + d - FADE
    draw = (f"[{prev}]drawtext=fontfile='{font_file()}':textfile=sub.txt:fontsize=34:fontcolor=white:borderw=3:bordercolor=black@0.7:"
            f"x=(w-text_w)/2:y=h*0.72:enable='gte(t,{total - d + 0.6:.2f})'[v]")
    size = encode(sc + chain + draw, [x for c in names for x in ("-i", c)], f"{pre}cut.mp4", "[v]")
    print(f"{pre}cut.mp4", size // 1024, "КБ,", f"{total:.1f} с")
    os.makedirs(OUT, exist_ok=True)
    for i in range(1, n + 1):
        im = Image.open(frame_path(i, picks[i - 1])).convert("RGB")
        im.thumbnail((720, 1280))
        im.save(os.path.join(OUT, f"{pre}f{i}.webp"), "WEBP", quality=86, method=6)
    shutil.copy(os.path.join(OUT, f"{pre}f2.webp"), os.path.join(OUT, f"{pre}motion.webp"))
    shutil.copy(os.path.join(OUT, f"{pre}f3.webp"), os.path.join(OUT, f"{pre}cut.webp"))
    for name in (f"{pre}motion.mp4", f"{pre}cut.mp4"):
        shutil.copy(os.path.join(ASSETS, name), os.path.join(OUT, name))
    index_path = os.path.join(OUT, "index.json")
    try:
        index = json.load(open(index_path, encoding="utf-8")) or {}
    except (OSError, ValueError):
        index = {}
    mine = {"lines": [f"Сцена {i}: {sc_[0]}…" for i, sc_ in enumerate(SCENES, 1)], "idea": CUR["idea"],
            "cut": {"subtitle": SUBTITLE, "meta": f"{round(total)} сек · 9:16"}}
    if pre:
        index["toon"] = mine   # the other set is kept untouched
    else:
        index = {**index, **mine}
    json.dump(index, open(index_path, "w", encoding="utf-8", newline="\n"), ensure_ascii=False, indent=1)
    import make_reel_demo_manifest as mk
    manifest, problems = mk.build_manifest(OUT)
    for line in problems:
        print("ПРОБЛЕМА:", line)
    with open(os.path.join(OUT, "index.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
        f.write("\n")
    print("Готово: static/reel-demos/ собрана (index.json обновлён). Проверьте на странице #reel и закоммитьте папку.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dry-run", action="store_true", help="план и смета без сети и трат")
    ap.add_argument("--yes", action="store_true", help="подтвердить платный запуск")
    ap.add_argument("--max-usd", type=float, default=7.0, help="потолок расхода за запуск, USD")
    ap.add_argument("--set", dest="set_", choices=sorted(SETS), default="cine", help="cine = «Кино», toon = «Мультик»")
    ap.add_argument("--stage", choices=("frames", "video", "all"), default="frames")
    ap.add_argument("--variants", type=int, default=2, choices=(1, 2, 3, 4), help="вариантов каждого кадра")
    ap.add_argument("--pick", default="a,a,a", help="какой вариант кадра брать для сцен 1,2,3 (например a,b,a)")
    ap.add_argument("--duration", type=int, default=6, choices=(4, 6, 8), help="секунд на сцену (слоты Veo)")
    ap.add_argument("--video-model", default=None, choices=sorted(VIDEO_USD), help="по умолчанию — по набору")
    ap.add_argument("--resolution", default=None, choices=("720p", "1080p", "4K"))
    ap.add_argument("--frame-model", default=None, choices=sorted(FRAME_MODELS))
    ap.add_argument("--proxy", default=os.getenv("HTTPS_PROXY", ""), help="явный прокси Xray")
    args = ap.parse_args(argv)
    global CUR, STYLE, SCENES, SUBTITLE
    CUR = SETS[args.set_]
    STYLE, SCENES, SUBTITLE = CUR["style"], CUR["scenes"], CUR["subtitle"]
    args.video_model = args.video_model or CUR["video_model"]
    args.resolution = args.resolution or CUR["resolution"]
    args.frame_model = args.frame_model or CUR["frame_model"]
    picks = [p.strip() for p in args.pick.split(",")]
    if len(picks) != len(SCENES) or any(p not in "abcd"[:args.variants] for p in picks):
        raise SystemExit(f"--pick: по одной букве из {'abcd'[:args.variants]} для каждой из {len(SCENES)} сцен.")
    frame_usd, clip_usd = plan(args)
    show_plan(args, frame_usd, clip_usd)
    if args.dry_run or not args.yes:
        print("Пробный запуск: ничего не отправлено." + ("" if args.dry_run else " Добавьте --yes для платного запуска."))
        return 0
    if args.proxy:
        os.environ["HTTPS_PROXY"] = args.proxy
    os.makedirs(ASSETS, exist_ok=True)
    budget = Budget(args.max_usd)
    if args.stage in ("frames", "all"):
        run_frames(args, budget, frame_usd)
    if args.stage in ("video", "all"):
        asyncio.run(run_video(args, budget, clip_usd, picks))
        assemble(args, picks)
    print(f"Потрачено за запуск: ~${budget.spent} из потолка ${budget.cap}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
