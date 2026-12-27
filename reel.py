"""«Рилсо- и фильмомейкер»: two web jobs on the ordinary queue (web_jobs.WebJobs).

reel_draft   idea + format -> scene script -> one keyframe per scene
reel_render  the draft's keyframes -> image-to-video + narration per scene + background music -> video_stitch.render_reel

Money: the whole quote is reserved up front, every step's price is frozen with the job, and one capture charges only the steps that
are in the delivered result. Every paid step is written to generation_jobs.progress BEFORE the call and completed after it:
{step, scene, request_id, key, usd, credits}. A completed step is never repeated; a started step with a provider request id is
polled again; a started step without one has an unknown outcome and is neither re-sent nor charged.
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import uuid
from decimal import Decimal
from types import SimpleNamespace

import anti_abuse as aa
import fal_client
import moderation
import models_catalog as mc
import video_stitch
from ai_provider import PROVIDER_USED, AIError, UnknownOutcome
from pricing import NET_RUB_PER_CREDIT, tokens_cost_usd

log = logging.getLogger(__name__)

DRAFT, RENDER = "reel_draft", "reel_render"
ESTIMATE = "reel_estimate"   # a price preview only (never submitted): stage 2 before the script exists
FRAME = "reel_frame"   # a price preview only (never submitted): one timeline keyframe image with up to 3 visual references
FRAME_SLOT = "banana_pro"   # default keyframe model of the timeline; any other tier-selling model with >= 3 reference photos replaces it when needed
FRAME_TIERS = ("1K", "2K", "4K")
FRAME_ROLES = ("hero", "item", "style")   # reference slots: «Герой» · «Предмет / Товар» · «Стиль и фон»
ROLE_HINTS = {"hero": "the main character exactly as in the reference photo", "item": "the object / product exactly as in the reference photo",
              "style": "the style, setting and background of the reference photo"}
SCENE, STITCH = "reel_scene", "reel_stitch"   # interactive timeline: one scene clip on a chosen model / the ordered join of own clips
# Camera motion of a scene: key -> short hint appended to the outgoing prompt only (the stored prompt is unchanged).
CAMERA = {"push": "Camera: smooth slow push-in toward the subject.", "orbit": "Camera: orbit / pan around the subject.",
          "cuts": "Camera: dynamic cuts between angles.", "follow": "Camera: tracking shot that follows the main character."}
KEYFRAMES = (1, 2, 3)   # 1 = start frame only; 2 = F1 -> F2 in one clip; 3 = F1 -> F2 -> F3 as two clips joined into the scene
KEYFRAME_MODELS_NOTE = "Доступно для Seedance 2.5, Veo 3.1 и HappyWan"
ACTIONS = (DRAFT, RENDER, SCENE, STITCH)
CLIP_ACTIONS = (SCENE, STITCH)
FORMATS = ("9:16", "16:9")
VARIANT_HINT = ". Alternative composition: a different camera angle and framing of the same moment."
MAX_SCENES, DEFAULT_SCENES = 6, 4
MAX_CLIPS = 12
MAX_SEGMENTS = 4
MIN_TRIM = 0.5   # shortest piece of a trimmed scene, seconds
STITCH_SLOT, STITCH_MODEL, STITCH_CREDITS = "stitch", "local/stitch", 5   # ffmpeg on our own server: a flat fee, no provider cost (a known zero)
MAX_IDEA = 2000
MAX_VISUAL, MAX_NARRATION = 900, 300
MAX_SHOT, MAX_BIBLE = 300, 160   # a scene's camera plan / one line of the story card (hero, outfit, world, light)
BIBLE_KEYS = ("hero", "outfit", "world", "light")
SCRIPT_SLOT, IMAGE_SLOT, VIDEO_SLOT = "primary", "flux", "wan"
HERO_SLOT = "flux31_fast"   # the default keyframe model when a main-character photo is attached: it takes up to 4 references (flux_dev takes one)
# The video models offered on step 1 -> how the scriptwriter paces the scenes. Kling 4.5 Preview is not offered: its Kie route takes
# text only (no start frame), and the reel animates the drawn keyframes.
VIDEO_CHOICES = {"wan": "dynamic", "seedance": "dynamic", "seedance26_720p_5": "dynamic", "veo31_fast_720_m": "smooth"}
PACE = {"dynamic": " Темп: динамичный, 2–3 быстрые смены плана в сцене, энергичное действие, без долгих статичных кадров.",
        "smooth": " Темп: плавный и кинематографичный, один-два спокойных плана в сцене, медленное движение камеры."}
NARRATION_ESTIMATE = 90   # characters of one narration line the script prompt asks for: the stage-2 estimate before the script exists
NO_VOICE = "none"           # voice="none": no narration is synthesised; music and subtitles stay
SCRIPT_TOKENS_IN, SCRIPT_TOKENS_OUT = 1500, 2500   # the script is one flat-priced step: the worst case of a six-scene answer
STEP_TIMEOUT = 1800                                # one provider call (web_jobs.LIVE_WAIT)
MUSIC_PROMPT = "instrumental cinematic background music, soft, no vocals"

SYSTEM = ("Ты сценарист коротких видео. Ответь ТОЛЬКО JSON без пояснений и без markdown: "
          '{"bible":{"hero":"...","outfit":"...","world":"...","light":"..."},"scenes":[{"visual":"...","shot":"...","narration":"..."}]}. '
          "Ровно %d сцен, формат кадра %s. "
          "bible — карточка истории, одинаковая для всех сцен, по-английски, каждое поле до 150 символов: hero — внешность главного героя "
          "(возраст, волосы, черты, особые приметы), outfit — его одежда, world — место и время действия, light — свет и палитра. "
          "Одна сцена — одна цельная идея, но показанная 2–3 сменами плана за 5 секунд: не смешивай два разных действия и не растягивай короткую идею, лучше меньше сцен, чем пустые. "
          "shot — по-английски порядок смены плана: «1) wide establishing, 2) close-up on face, 3) dramatic low angle» (2–3 плана, до 250 символов). "
          "visual — что видно в кадре (до 600 символов): повторяй в каждой сцене одинаковое описание героев, стиля и места, "
          "без надписей в кадре. narration — одна фраза диктора на русском, не длиннее 90 символов: короткие живые разговорные фразы, запятые и точки, без тире (— и –).")


# Server-side whitelist: the browser sends only the key, the style text never comes from the client.
GENRES = {
    "pixar": {"title": "3D-мультфильм (Pixar)", "hint_ru": "объёмная 3D-анимация, мягкий свет, выразительные герои",
              "style_en": "3D animated feature film style, Pixar-like, soft cinematic lighting, expressive characters, rich colours"},
    "anime": {"title": "Аниме", "hint_ru": "японская анимация, крупные глаза, динамичные ракурсы",
              "style_en": "anime style, cel shading, clean line art, vibrant colours, dynamic camera angles"},
    "comic": {"title": "Комикс / 2D", "hint_ru": "плоская 2D-графика, контуры, яркая заливка",
              "style_en": "2D comic book illustration, bold ink outlines, flat vivid colours, halftone shading"},
    "clay": {"title": "Пластилин", "hint_ru": "пластилиновая стоп-моушен анимация",
             "style_en": "claymation stop-motion style, plasticine characters, visible fingerprints texture, handmade miniature set"},
    "cinema": {"title": "Кинематограф", "hint_ru": "кинокадр, реалистичный свет, глубина резкости",
               "style_en": "cinematic live-action film still, anamorphic lens, shallow depth of field, dramatic realistic lighting"},
    "horror": {"title": "Хоррор / Триллер", "hint_ru": "мрачная атмосфера, тени, напряжение",
               "style_en": "dark horror thriller film style, low-key lighting, deep shadows, desaturated cold palette, tense atmosphere"},
}


# Ready-made one-tap stories. Server-side: the browser shows them and sends the usual fields back, nothing here is trusted from it.
# `genre` is a key of GENRES, `video` is the model for the second step (it must take a start frame).
PRESETS = {
    "coffee": {"title": "Реклама кофейни · 20 с", "hint": "Уютный рекламный ролик: утро, аромат, улыбка гостя",
               "idea": "Рекламный ролик уютной кофейни: бариста готовит капучино, гости улыбаются, утренний свет, призыв зайти за чашкой кофе",
               "ratio": "9:16", "count": 4, "genre": "cinema", "video": "seedance"},
    "cat3d": {"title": "3D-мультик про кота", "hint": "Добрая история про рыжего кота-путешественника",
              "idea": "Добрый 3D-мультик: рыжий кот находит волшебный ключ и отправляется в путешествие по крышам ночного города",
              "ratio": "9:16", "count": 4, "genre": "pixar", "video": "wan"},
    "noir": {"title": "Трейлер нуар-фильма", "hint": "Дождь, неон, детектив и тайна",
             "idea": "Трейлер нуар-фильма: дождливый ночной город, детектив в плаще получает загадочное письмо и идёт по следу",
             "ratio": "16:9", "count": 3, "genre": "cinema", "video": "seedance"},
    "product": {"title": "Вау-товар для WB/Ozon", "hint": "Короткий ролик, который хочется купить",
                "idea": "Эффектный ролик о новом товаре для маркетплейса: товар крупным планом, им пользуются в жизни, главная выгода в конце",
                "ratio": "9:16", "count": 3, "genre": "cinema", "video": "seedance"},
    "space": {"title": "Факты о космосе", "hint": "Три удивительных факта для Shorts",
              "idea": "Три удивительных факта о космосе для Shorts: размеры планет, чёрные дыры, тишина вакуума",
              "ratio": "9:16", "count": 3, "genre": "cinema", "video": "wan"},
}


def preset_form(key):
    """The validated DRAFT form of a preset (what the browser would send for its stage-1 price); None for an unknown key."""
    item = PRESETS.get(key)
    if item is None:
        return None
    return {"action": DRAFT, "request_id": "quote", "prompt": item["idea"], "ratio": item["ratio"], "count": item["count"],
            "model": IMAGE_SLOT, "genre": item["genre"], "hero": False}


def preset_card(key):
    item = PRESETS[key]
    return {"key": key, **{k: item[k] for k in ("title", "hint", "idea", "ratio", "count", "genre", "video")}}


def video_choices():
    """[{key, title, pace}] the step-1 video model selector offers (only models that are sold and take a start frame)."""
    return [{"key": k, "title": mc.ALL[k].title, "pace": pace, "seconds": mc.ALL[k].duration} for k, pace in VIDEO_CHOICES.items() if k in mc.ALL and not mc.ALL[k].hidden]


async def preset_quotes(jobs, uid):
    """[{..preset.., credits}]: the live stage-1 price of every preset (credits None while a model cannot be sold, or without a user)."""
    out = []
    for key in PRESETS:
        credits = None
        if uid is not None:
            try:
                credits = (await quote_draft(jobs, uid, preset_form(key)))[1]
            except LookupError:
                pass
        out.append({**preset_card(key), "credits": credits})
    return out


def script_system(count, ratio, genre=None, pace=None):
    """The script instruction; a chosen genre locks the visual style and the same hero in every scene; `pace` adapts the shots to the video model."""
    system = SYSTEM % (count, ratio) + PACE.get(pace, "")
    if genre in GENRES:
        system += (f" Жанр и стиль: {GENRES[genre]['title']} ({GENRES[genre]['hint_ru']}). Выдерживай этот стиль во всех сценах; "
                   "в каждой сцене начинай visual с одного и того же краткого описания главного героя.")
    return system


def bible_prefix(bible):
    """One short line of the story card (same hero, outfit, place and light) put before every frame / clip prompt; '' without a card."""
    if not isinstance(bible, dict):
        return ""
    parts = [str(bible[k]).strip() for k in BIBLE_KEYS if isinstance(bible.get(k), str) and bible[k].strip()]
    return ("Consistent story: " + "; ".join(parts) + ". ") if parts else ""


def styled(visual, genre=None, bible=None):
    """The keyframe / clip prompt: the story card, the scene text and the genre's style lock (the saved script text stays as written)."""
    text = f"{visual}. Style: {GENRES[genre]['style_en']}" if genre in GENRES else visual
    return bible_prefix(bible) + text


def motion_prompt(scene, bible=None, limit=MAX_VISUAL):
    """The video-model prompt of a scene: story card + what is seen + the camera plan; the card and the plan survive the length cap."""
    shot = scene.get("shot") or ""
    prefix = bible_prefix(bible)
    room = max(limit - len(prefix) - (len(shot) + 10 if shot else 0), 0)
    text = scene["visual"][:room].rstrip()
    return prefix + text + (f". Camera: {shot}" if shot else "")


def speakable(text):
    """Narration without em/en dashes (Russian TTS stumbles over them): ' — ' becomes a comma, no doubled punctuation."""
    text = re.sub(r"\s*[—–]\s*", ", ", text or "")
    text = re.sub(r"([,.!?:;…])(?:\s*,)+", r"\1", text)
    return " ".join(text.strip(" ,").split())


# ------------------------------------------------------------------ schema
def parse_script(text, count):
    """[{visual, narration}] (1..count scenes) from the model's answer; AIError on anything else. Extra scenes are never billed."""
    try:
        start, end = text.index("{"), text.rindex("}")
        data = json.loads(text[start:end + 1])
        scenes = data["scenes"]
        if not isinstance(scenes, list) or not scenes:
            raise ValueError("scenes")
        out = []
        for item in scenes[:min(count, MAX_SCENES)]:
            visual, narration = item["visual"], item["narration"]
            if not isinstance(visual, str) or not isinstance(narration, str):
                raise ValueError("type")
            visual, narration = " ".join(visual.split()), speakable(narration)
            if not 1 <= len(visual) <= MAX_VISUAL or not 1 <= len(narration) <= MAX_NARRATION:
                raise ValueError("length")
            scene = {"visual": visual, "narration": narration}
            shot = item.get("shot")   # optional: drafts and models without a camera plan still work
            if isinstance(shot, str) and shot.strip():
                scene["shot"] = " ".join(shot.split())[:MAX_SHOT]
            out.append(scene)
        return out
    except (AttributeError, KeyError, TypeError, ValueError):
        raise AIError("bad reel script") from None


def parse_bible(text):
    """The story card {hero, outfit, world, light} of the model's answer; {} when it is absent or malformed (older drafts, weak models)."""
    try:
        card = json.loads(text[text.index("{"):text.rindex("}") + 1]).get("bible")
    except (AttributeError, ValueError, TypeError):
        return {}
    if not isinstance(card, dict):
        return {}
    return {k: " ".join(card[k].split())[:MAX_BIBLE] for k in BIBLE_KEYS if isinstance(card.get(k), str) and card[k].strip()}


def scene_model_ok(spec):
    """A video slot that can start from a frame (last-frame continuity): never the face swap / Motion Control / Omni / video-to-video models."""
    return bool(spec and spec.kind == "video" and not getattr(spec, "hidden", False) and spec.provider != "vmodel" and "start_frame" in spec.inputs)


def _uuid(value, form_error, message):
    try:
        return str(uuid.UUID(value or ""))
    except (ValueError, AttributeError, TypeError):
        raise form_error(message) from None


def _parse_trims(raw, count):
    """'[null | [[a,b],...], ...]' -> per clip None or ascending, non-overlapping keep-segments of >= MIN_TRIM seconds; None if malformed."""
    try:
        data = json.loads(raw)
        if not isinstance(data, list) or len(data) != count:
            return None
        out = []
        for entry in data:
            if entry is None:
                out.append(None)
                continue
            segs = [(round(float(a), 2), round(float(b), 2)) for a, b in entry]
            ok = 1 <= len(segs) <= MAX_SEGMENTS and all(0 <= a < b <= 600 and b - a >= MIN_TRIM for a, b in segs) \
                and all(segs[n][1] <= segs[n + 1][0] for n in range(len(segs) - 1))
            if not ok:
                return None
            out.append(segs)
        return out if any(out) else [None] * count
    except (ValueError, TypeError):
        return None


def _validate_timeline(fields, form_error):
    action, out = fields["action"], {"action": fields["action"], "request_id": fields["request_id"]}
    if action == STITCH:
        try:
            ids = json.loads(fields.get("clips") or "")
        except ValueError:
            ids = None
        if not isinstance(ids, list) or not 2 <= len(ids) <= MAX_CLIPS or not all(isinstance(i, str) for i in ids):
            raise form_error(f"Для склейки нужно от 2 до {MAX_CLIPS} готовых сцен.")
        ids = [_uuid(i, form_error, "Некорректная сцена.") for i in ids]
        if fields.get("crossfade", "0") not in ("0", "1"):
            raise form_error("Некорректный переход.")
        trims = None
        if fields.get("trims"):
            trims = _parse_trims(fields["trims"], len(ids))
            if trims is None:
                raise form_error(f"Обрезка: фрагменты от {MIN_TRIM} с, по порядку и без наложений.")
        return {**out, "prompt": "", "clips": ids, "crossfade": fields.get("crossfade", "0") == "1", "trims": trims}
    prompt = fields.get("prompt", "").strip()
    spec = mc.ALL.get(fields.get("model", ""))
    if not 1 <= len(prompt) <= MAX_VISUAL:
        raise form_error(f"Опишите сцену (до {MAX_VISUAL} символов).")
    if fields.get("ratio") not in FORMATS:
        raise form_error("Выберите формат 9:16 или 16:9.")
    if not scene_model_ok(spec):
        raise form_error("Эта модель не умеет продолжать сцену с кадра.")
    if fields.get("prev") and fields.get("draft"):
        raise form_error("Выберите одно: продолжение сцены или кадр раскадровки.")
    keyframes = fields.get("keyframes", "1")
    if keyframes not in [str(n) for n in KEYFRAMES]:
        raise form_error("Кадров в сцене может быть 1, 2 или 3.")
    camera = fields.get("camera") or ""
    if camera and camera not in CAMERA:
        raise form_error("Выберите движение камеры из списка.")
    if int(keyframes) > 1 and (spec.model not in mc.END_FRAME_MODELS or "end_frame" not in spec.inputs):   # strict: never a silent single-frame fallback
        raise form_error(KEYFRAME_MODELS_NOTE + ".")
    out = {**out, "prompt": prompt, "ratio": fields["ratio"], "model": spec.key, "keyframes": int(keyframes), "camera": camera}
    if fields.get("prev"):
        out["prev"] = _uuid(fields["prev"], form_error, "Некорректная предыдущая сцена.")
    if fields.get("draft"):
        out["draft"] = _uuid(fields["draft"], form_error, "Некорректный черновик.")
        if fields.get("scene") not in [str(n) for n in range(1, MAX_SCENES + 1)]:
            raise form_error("Некорректный номер кадра.")
        out["scene"] = int(fields["scene"])
    return out


def validate_form(fields, form_error, hero=False):
    """Strict schema of the browser actions (mini_app.validate_form delegates here); `form_error` is mini_app.FormError."""
    action, prompt = fields["action"], fields.get("prompt", "").strip()
    allowed = {"initData", "token", "action", "request_id", "prompt", "model"}
    allowed |= ({"ratio", "count", "genre", "hero", "variants", "vmodel"} if action == DRAFT else {"ratio", "prev", "draft", "scene", "keyframes", "camera"} if action == SCENE
                else {"clips", "crossfade", "trims"} if action == STITCH else {"draft", "voice", "narrations", "picks", "subs"})
    if set(fields) - allowed:
        raise form_error("Неподдерживаемый параметр.")
    if action in CLIP_ACTIONS:
        return _validate_timeline(fields, form_error)
    out = {"action": action, "request_id": fields["request_id"]}
    hero = hero or fields.get("hero") == "1"   # a main-character photo comes as a file; a price quote carries only the flag
    model = fields.get("model") or ((HERO_SLOT if hero else IMAGE_SLOT) if action == DRAFT else VIDEO_SLOT)
    spec = mc.ALL.get(model)
    if action == DRAFT:
        if not 1 <= len(prompt) <= MAX_IDEA:
            raise form_error(f"Опишите идею (до {MAX_IDEA} символов).")
        if fields.get("ratio") not in FORMATS:
            raise form_error("Выберите формат 9:16 или 16:9.")
        count = fields.get("count", str(DEFAULT_SCENES))
        if count not in [str(n) for n in range(1, MAX_SCENES + 1)]:
            raise form_error(f"Число сцен — от 1 до {MAX_SCENES}.")
        if spec not in (*mc.IMAGE, *mc.IMAGE_WEB):
            raise form_error("Модель недоступна.")
        if hero and not spec.ref_image:
            raise form_error("Эта модель не принимает фото героя.")
        genre = fields.get("genre") or ""
        if genre and genre not in GENRES:
            raise form_error("Выберите жанр из списка.")
        variants = fields.get("variants", "1")
        if variants not in ("1", "2"):
            raise form_error("Вариантов кадра может быть 1 или 2.")
        vmodel = fields.get("vmodel") or ""
        if vmodel and vmodel not in VIDEO_CHOICES:
            raise form_error("Выберите модель видео из списка.")
        return {**out, "prompt": prompt, "ratio": fields["ratio"], "count": int(count), "model": model, "genre": genre or None, "hero": hero,
                "variants": int(variants), "vmodel": vmodel or None}
    if spec is None or spec.kind != "video" or "start_frame" not in spec.inputs:
        raise form_error("Эта модель не умеет оживлять кадр.")
    voice = fields.get("voice") or mc.DEFAULT_VOICE
    if voice != NO_VOICE and voice not in mc.VOICE_KEYS:
        raise form_error("Выберите голос из списка.")
    subs = fields.get("subs", "1")
    if subs not in ("0", "1"):
        raise form_error("Некорректный режим титров.")
    if subs == "0":
        voice = NO_VOICE   # «Чистое видео»: no narration and no burned-in text
    try:
        draft = str(uuid.UUID(fields.get("draft", "")))
    except ValueError:
        raise form_error("Некорректный черновик.") from None
    out = {**out, "prompt": "", "draft": draft, "voice": voice, "model": model, "subs": subs == "1"}
    if fields.get("narrations"):   # the script lines edited by the user before rendering: voiced and burned in as subtitles
        try:
            lines = json.loads(fields["narrations"])
            lines = [speakable(line) for line in lines] if isinstance(lines, list) else []
        except (AttributeError, ValueError, TypeError):
            lines = []
        if not 1 <= len(lines) <= MAX_SCENES or not all(1 <= len(line) <= MAX_NARRATION for line in lines):
            raise form_error(f"Текст каждой сцены — от 1 до {MAX_NARRATION} символов.")
        out["narrations"] = lines
    if fields.get("picks"):   # which variant of every scene to animate; the range is checked against the draft on submit
        try:
            picks = json.loads(fields["picks"])
        except (ValueError, TypeError):
            picks = None
        if not isinstance(picks, list) or not 1 <= len(picks) <= MAX_SCENES or not all(type(p) is int and p in (1, 2) for p in picks):
            raise form_error("Некорректный выбор кадров.")
        out["picks"] = picks
    return out


def chosen(frames, scenes, variants, picks):
    """The frames to animate, one per scene: `picks[i]` (1..variants) of scene i; None on a wrong list. Frames are stored scene by scene."""
    picks = picks or [1] * len(scenes)
    if len(picks) != len(scenes) or not all(type(p) is int and 1 <= p <= variants for p in picks):
        return None
    return [frames[i * variants + p - 1] for i, p in enumerate(picks)]


def edited(scenes, form):
    """The draft's scenes with the user's narration lines applied; None when their number does not match."""
    lines = form.get("narrations")
    if not lines:
        return scenes
    if len(lines) != len(scenes):
        return None
    return [{**scene, "narration": line} for scene, line in zip(scenes, lines)]


# ------------------------------------------------------------------ quote (per-step coins, several models)
def _step(q, slot, credits=None):
    return {"slot": slot, "model": q.model, "credits": int(q.credits if credits is None else credits), "usd": float(q.api_usd)}


async def _live(jobs, spec, uid, text="", refs=0):
    q = await jobs._quote(spec, uid, spec.kind == "voice", text, refs if getattr(spec, "ref_input_usd", 0) else 0, {})
    if not q.available:
        raise LookupError(spec.key)
    return q


def uses_anchor(spec, form):
    """Scene 1 becomes the look reference of scenes 2..N: on a reference model, with several scenes and no photo of the user's own hero."""
    return bool(spec.ref_image) and not form.get("hero") and form.get("count", 1) > 1


async def quote_draft(jobs, uid, form):
    """({'script': step, 'keyframe': step}, total coins, total USD). LookupError: a model cannot be sold right now."""
    text_spec = mc.TEXT_BY_KEY[SCRIPT_SLOT]
    q = await _live(jobs, text_spec, uid)
    script = _step(q, text_spec.key)
    if getattr(q, "rates", None):   # the start price covers ~500 tokens; a script is longer
        usd = tokens_cost_usd(q.rates, SCRIPT_TOKENS_IN, SCRIPT_TOKENS_OUT) + q.extra_usd
        script = {**script, "usd": float(usd), "credits": max(q.credits, mc.text_price(usd, await mc.get_usd_rub(), text_spec.category))}
    image = mc.ALL[form["model"]]
    keyframe = _step(await _live(jobs, image, uid, refs=1 if form.get("hero") else 0), image.key)   # a hero photo is billed per reference by some providers
    n = form["count"]
    steps = {"script": script, "keyframe": keyframe}
    if uses_anchor(image, form) and getattr(image, "ref_input_usd", 0):   # scenes 2..N carry scene 1 as a reference: some providers bill it
        steps["keyframe_ref"] = _step(await _live(jobs, image, uid, refs=1), image.key)
    follow = steps.get("keyframe_ref", keyframe)
    v = form.get("variants", 1)   # every scene is drawn `v` times; the user later picks one per scene
    return (steps, script["credits"] + v * (keyframe["credits"] + (n - 1) * follow["credits"]),
            script["usd"] + v * (keyframe["usd"] + (n - 1) * follow["usd"]))


async def quote_render(jobs, uid, form, scenes):
    """({'video': step, 'tts': [step per scene] ([] without narration), 'music': step}, total coins, total USD). Narration is priced by its exact length."""
    video_spec, voice_spec = mc.ALL[form["model"]], mc.ALL["voice_tts"]
    music_spec = mc.ALL["suno" if mc.suno_enabled() else "ace_step"]
    video = _step(await _live(jobs, video_spec, uid), video_spec.key)
    tts = [] if form.get("voice") == NO_VOICE else [_step(await _live(jobs, voice_spec, uid, s["narration"]), voice_spec.key) for s in scenes]
    music = _step(await _live(jobs, music_spec, uid), music_spec.key)
    steps = {"video": video, "tts": tts, "music": music}
    n = len(scenes)
    return (steps, n * video["credits"] + sum(t["credits"] for t in tts) + music["credits"],
            n * video["usd"] + sum(t["usd"] for t in tts) + music["usd"])


def validate_estimate(fields, form_error):
    """The stage-2 price shown on step 1, before any script exists: {model, count, subs} -> a validated form."""
    if set(fields) - {"action", "request_id", "model", "count", "subs"}:
        raise form_error("Неподдерживаемый параметр.")
    count, model, subs = fields.get("count", str(DEFAULT_SCENES)), fields.get("model") or VIDEO_SLOT, fields.get("subs", "1")
    if count not in [str(n) for n in range(1, MAX_SCENES + 1)] or subs not in ("0", "1"):
        raise form_error("Некорректный запрос стоимости.")
    spec = mc.ALL.get(model)
    if model not in VIDEO_CHOICES or spec is None or "start_frame" not in spec.inputs:
        raise form_error("Выберите модель видео из списка.")
    return {"action": ESTIMATE, "model": model, "count": int(count), "voice": mc.DEFAULT_VOICE if subs == "1" else NO_VOICE, "subs": subs == "1"}


async def estimate(jobs, uid, form):
    """(status, body): the stage-2 price of `count` scenes of ~NARRATION_ESTIMATE characters each. Display only."""
    try:
        _, total, _ = await quote_render(jobs, uid, form, [{"narration": "а" * NARRATION_ESTIMATE}] * form["count"])
    except LookupError:
        return 409, {"ok": False, "error": "Эта модель сейчас недоступна. Выберите другую."}
    return 200, {"ok": True, "credits": total}


def clip_count(form):
    """Provider clips behind one scene: 1 for one or two keyframes (the second is the clip's last frame), 2 for three."""
    return 2 if form.get("keyframes", 1) == 3 else 1


async def quote_scene(jobs, uid, form):
    """({'video': step}, coins, USD) of ONE scene clip on the model the user picked for it."""
    spec = mc.ALL[form["model"]]
    step = _step(await _live(jobs, spec, uid), spec.key)
    clips = clip_count(form)   # three keyframes = two transition clips, each billed at the full clip price
    return {"video": step}, step["credits"] * clips, step["usd"] * clips


def quote_stitch():
    """The join runs on our own ffmpeg: a flat fee and a known-zero cost (the clips were paid when they were made)."""
    step = {"slot": STITCH_SLOT, "model": STITCH_MODEL, "credits": STITCH_CREDITS, "usd": 0.0}
    return {"stitch": step}, STITCH_CREDITS, 0.0


async def preview(jobs, uid, form):
    """(status, body): the exact price of an action before anything is reserved; `form` comes from validate_form."""
    try:
        if form["action"] == STITCH:
            return 200, {"ok": True, "credits": quote_stitch()[1]}
        if form["action"] == SCENE:
            return 200, {"ok": True, "credits": (await quote_scene(jobs, uid, form))[1]}
        if form["action"] == DRAFT:
            _, total, _ = await quote_draft(jobs, uid, form)
            return 200, {"ok": True, "credits": total}
        draft = await load_draft(jobs, uid, form["draft"], read=False)
        if draft is None:
            return 404, {"ok": False, "error": "Черновик раскадровки не найден. Создайте его заново."}
        scenes = edited(draft[1], form)
        if scenes is None:
            return 400, {"ok": False, "error": "Число сцен не совпадает с черновиком."}
        _, total, _ = await quote_render(jobs, uid, form, scenes)
        return 200, {"ok": True, "credits": total}
    except LookupError:
        return 409, {"ok": False, "error": "Одна из моделей сейчас недоступна. Попробуйте позже."}


# ------------------------------------------------------------------ submit
def label(form):
    return "Рилс-мейкер · " + {DRAFT: "раскадровка", SCENE: "сцена", STITCH: "склейка сцен"}.get(form["action"], "сборка видео")


async def load_clip(jobs, uid, clip_id):
    """{key, path, format} of the caller's OWN finished scene / stitched clip that is still on disk, else None (a missing and
    someone else's id are indistinguishable: ids are not probed)."""
    job = await jobs.db.job_by_id(clip_id)
    if not job or job["user_id"] != uid or job["action"] not in CLIP_ACTIONS or job["status"] != "succeeded":
        return None
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    files, meta = result.get("files") or [], result.get("reel") or {}
    if len(files) != 1 or not isinstance(files[0], dict) or not files[0].get("key") or meta.get("format") not in FORMATS:
        return None
    path = jobs.storage.path(files[0]["key"])
    if not path or not os.path.isfile(path):
        return None
    return {"key": files[0]["key"], "path": path, "format": meta["format"], "seconds": float(meta.get("seconds") or 0)}


async def _submit_timeline(jobs, uid, form):
    """reel_scene (one clip, optionally seeded with the last frame of an own clip or a draft keyframe) and reel_stitch."""
    from web_jobs import fingerprint
    action = form["action"]
    if action == STITCH or form.get("prev") or form.get("keyframes", 1) == 3:
        if not video_stitch.available():
            return 503, {"ok": False, "error": "Сборка видео временно недоступна."}
    if jobs.guard is not None and await jobs.guard.heavy_paused():
        return 503, {"ok": False, "error": aa.ERR_OVERLOAD}
    frames, params, sig = [], {"lane": "heavy"}, f"{form['prompt']}|{form.get('keyframes', 1)}|{form.get('camera') or ''}"
    if action == SCENE:
        spec = mc.ALL[form["model"]]
        if mc.needs_fal(spec) and not mc.fal_enabled():
            return 503, {"ok": False, "error": fal_client.UNAVAILABLE}
        if not await moderation.is_allowed(form["prompt"], visual=True):
            return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
        if form.get("prev"):
            clip = await load_clip(jobs, uid, form["prev"])
            if clip is None:
                return 404, {"ok": False, "error": "Предыдущая сцена не найдена или срок хранения истёк."}
            if clip["format"] != form["ratio"]:
                return 400, {"ok": False, "error": "Формат новой сцены должен совпадать с предыдущей."}
            try:
                frames = [await video_stitch.last_frame_file(clip["path"])]
            except video_stitch.StitchError:
                return 503, {"ok": False, "error": "Не удалось взять последний кадр предыдущей сцены."}
        elif form.get("draft"):
            draft = await load_draft(jobs, uid, form["draft"])
            if draft is None or form["scene"] > len(draft[1]):
                return 404, {"ok": False, "error": "Кадр раскадровки не найден."}
            if draft[2] != form["ratio"]:
                return 400, {"ok": False, "error": "Формат сцены должен совпадать с раскадровкой."}
            frames = [draft[3][(form["scene"] - 1) * draft.variants]]
        elif form.get("start"):   # the user's own optional start frame (scene 1): same checks and downscale as any photo
            try:
                frames = [await asyncio.to_thread(aa.shrink_image, form["start"][0])]
            except aa.ImageRejected as error:
                return 400, {"ok": False, "error": str(error)}
        if form.get("keyframes", 1) > 1:   # F2 (and F3): own files or generated keyframes; F1 is the start frame above
            try:
                frames += [await asyncio.to_thread(aa.shrink_image, data) for data, _ in form.get("frames") or ()]
            except aa.ImageRejected as error:
                return 400, {"ok": False, "error": str(error)}
            if len(frames) != form["keyframes"]:
                return 400, {"ok": False, "error": f"Добавьте все кадры сцены: {form['keyframes']}."}
        try:
            steps, total, usd = await quote_scene(jobs, uid, form)
        except LookupError:
            return 409, {"ok": False, "error": "Эта модель сейчас недоступна. Выберите другую."}
        prompt, ratio, main = form["prompt"], form["ratio"], steps["video"]
    else:
        clips = []
        for clip_id in form["clips"]:
            clip = await load_clip(jobs, uid, clip_id)
            if clip is None:
                return 404, {"ok": False, "error": "Одна из сцен не найдена или срок хранения истёк."}
            clips.append(clip)
        if len({c["format"] for c in clips}) != 1:
            return 400, {"ok": False, "error": "Все сцены должны быть в одном формате."}
        steps, total, usd = quote_stitch()
        ratio, main = clips[0]["format"], steps["stitch"]
        prompt = f"Склейка: {len(clips)} сцен"
        trims = form.get("trims") if form.get("trims") and any(form["trims"]) else None
        params.update(clips=[c["key"] for c in clips], crossfade=form["crossfade"], trims=trims,
                      seconds=round(sum(sum(b - a for a, b in t) if t else c["seconds"] for c, t in zip(clips, trims or [None] * len(clips))), 2))
        sig = hashlib.sha256(json.dumps([form["clips"], form["crossfade"], trims]).encode()).hexdigest()
    if jobs.guard is not None and await jobs.guard.user_over_limit(uid, total):
        return 429, {"ok": False, "error": aa.ERR_USER_LIMIT.format(limit=jobs.guard.user_cr_per_hour)}
    keys = [{"key": jobs.storage.save(data, mime), "mime": mime} for data, mime in frames]
    hashes = [hashlib.sha256(data).hexdigest() for data, _ in frames]
    job = {"id": str(uuid.uuid4()), "request_id": form["request_id"], "fingerprint": fingerprint({**form, "prompt": sig}, hashes),
           "action": action, "model_slot": main["slot"], "actual_model": main["model"], "prompt": prompt,
           "params": {**params, "inputs": keys, "ratio": ratio, "keyframes": form.get("keyframes", 1), "camera": CAMERA.get(form.get("camera") or ""),
                      "quote": {"steps": steps, "total": total}}}
    budget = jobs.guard.budget(total, Decimal(str(usd)), True) if jobs.guard is not None else None
    try:
        state, row = await jobs.db.create_job(uid, job, total, label(form), paid_only=True, budget=budget)
    except Exception:
        jobs._drop_inputs(keys)
        raise
    if state != "created":
        jobs._drop_inputs(keys)
    refusal = jobs._refusal(state, total)
    if refusal:
        return refusal
    if state == "created":
        jobs._enqueue(row)
    return 202, {"ok": True, "generation_id": str(row["id"]), "status": row["status"], "credits": total}


class Draft(tuple):
    """(prompt, scenes, ratio, frames) of a draft; `.bible` is its story card ({} for drafts made before the card existed)."""

    def __new__(cls, items, bible=None, variants=1):
        self = super().__new__(cls, items)
        self.bible = bible or {}
        self.variants = variants
        return self


async def load_draft(jobs, uid, draft_id, read=True):
    """(script, ratio, [(bytes, mime)] keyframes) of the caller's OWN finished draft, else None (no difference between
    missing and someone else's: ids are not probed)."""
    job = await jobs.db.job_by_id(draft_id)
    if not job or job["user_id"] != uid or job["action"] != DRAFT or job["status"] != "succeeded":
        return None
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    reel, files = result.get("reel") or {}, result.get("files") or []
    scenes = reel.get("scenes") or []
    variants = reel.get("variants") if reel.get("variants") in (1, 2) else 1   # drafts made before the choice hold one frame per scene
    if not scenes or len(files) != len(scenes) * variants or reel.get("format") not in FORMATS:
        return None
    frames = []
    for item in files if read else ():
        data = jobs.storage.read(item["key"])
        if not data:
            return None   # the retention period is over: nothing to animate
        frames.append((data, item["mime"]))
    return Draft((job["prompt"], scenes, reel["format"], frames), bible=reel.get("bible") if isinstance(reel.get("bible"), dict) else {}, variants=variants)


async def submit(jobs, uid, form):
    from web_jobs import fingerprint
    action = form["action"]
    if not jobs.backend.available() or not jobs.storage.root:
        return 503, {"ok": False, "error": "Генерация временно недоступна."}
    if action in CLIP_ACTIONS:
        return await _submit_timeline(jobs, uid, form)
    if not mc.fal_enabled() and action == RENDER:
        return 503, {"ok": False, "error": fal_client.UNAVAILABLE}
    if action == RENDER and not video_stitch.available():
        return 503, {"ok": False, "error": "Сборка видео временно недоступна."}
    if jobs.guard is not None and await jobs.guard.heavy_paused():
        return 503, {"ok": False, "error": aa.ERR_OVERLOAD}
    frames, draft, bible = [], None, {}
    if action == DRAFT:
        prompt, ratio = form["prompt"], form["ratio"]
        if not await moderation.is_allowed(prompt, visual=True):
            return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
        if isinstance(form.get("hero"), tuple):   # the optional main-character photo: same checks and downscale as a start frame
            try:
                frames = [await asyncio.to_thread(aa.shrink_image, form["hero"][0])]
            except aa.ImageRejected as error:
                return 400, {"ok": False, "error": str(error)}
    else:
        draft = await load_draft(jobs, uid, form["draft"])
        if draft is None:
            return 404, {"ok": False, "error": "Черновик раскадровки не найден. Создайте его заново."}
        prompt, scenes, ratio, frames = draft
        bible = draft.bible
        frames = chosen(frames, scenes, draft.variants, form.get("picks"))
        if frames is None:
            return 400, {"ok": False, "error": "Выбор кадров не совпадает с раскадровкой."}
        scenes = edited(scenes, form)
        if scenes is None:
            return 400, {"ok": False, "error": "Число сцен не совпадает с черновиком."}
        if form.get("narrations") and not await moderation.is_allowed("\n".join(form["narrations"]), visual=True):
            return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
        spec = mc.ALL[form["model"]]
        if mc.needs_fal(spec) and not mc.fal_enabled():
            return 503, {"ok": False, "error": fal_client.UNAVAILABLE}
    try:
        steps, total, usd = await (quote_draft(jobs, uid, form) if action == DRAFT else quote_render(jobs, uid, form, scenes))
    except LookupError:
        return 409, {"ok": False, "error": "Одна из моделей сейчас недоступна. Попробуйте позже."}
    if jobs.guard is not None and await jobs.guard.user_over_limit(uid, total):
        return 429, {"ok": False, "error": aa.ERR_USER_LIMIT.format(limit=jobs.guard.user_cr_per_hour)}
    keys = [{"key": jobs.storage.save(data, mime), "mime": mime} for data, mime in frames]   # copies: the draft keeps its own files
    main = steps["keyframe" if action == DRAFT else "video"]
    hashes = [hashlib.sha256(data).hexdigest() for data, _ in frames]
    job = {"id": str(uuid.uuid4()), "request_id": form["request_id"], "fingerprint": fingerprint({**form, "prompt": prompt if action == DRAFT else ""}, hashes),
           "action": action, "model_slot": main["slot"], "actual_model": main["model"], "prompt": prompt,
           "params": {"inputs": keys, "ratio": ratio, "count": form.get("count") if action == DRAFT else len(frames), "variants": form.get("variants", 1) if action == DRAFT else None,
                      "voice": form.get("voice"), "genre": form.get("genre"), "draft": form.get("draft"),
                      "pace": VIDEO_CHOICES.get(form.get("vmodel")) if action == DRAFT else None, "subs": form.get("subs", True) if action == RENDER else None,
                      "scenes": scenes if action == RENDER else None, "bible": bible or None, "quote": {"steps": steps, "total": total}, "lane": "heavy"}}
    budget = jobs.guard.budget(total, Decimal(str(usd)), True) if jobs.guard is not None else None
    try:
        state, row = await jobs.db.create_job(uid, job, total, label(form), paid_only=True, budget=budget)
    except Exception:
        jobs._drop_inputs(keys)
        raise
    if state != "created":
        jobs._drop_inputs(keys)
    refusal = jobs._refusal(state, total)
    if refusal:
        return refusal
    if state == "created":
        jobs._enqueue(row)
    return 202, {"ok": True, "generation_id": str(row["id"]), "status": row["status"], "credits": total}


# ------------------------------------------------------------------ execution
def timeout(job):
    n = (job.get("params") or {}).get("count") or MAX_SCENES
    if job["action"] == DRAFT:
        return STEP_TIMEOUT * (n * ((job.get("params") or {}).get("variants") or 1) + 1)
    if job["action"] == SCENE:
        return STEP_TIMEOUT + video_stitch.FFMPEG_TIMEOUT
    if job["action"] == STITCH:
        return video_stitch.REEL_FFMPEG_TIMEOUT * (len((job.get("params") or {}).get("clips") or []) + 1)
    return STEP_TIMEOUT * (2 * n + 1) + video_stitch.REEL_FFMPEG_TIMEOUT * (n + 1)


class Steps:
    """The durable step list of one job (generation_jobs.progress)."""

    def __init__(self, jobs, job):
        self.jobs, self.job = jobs, job
        self.items = [dict(p) for p in (job.get("progress") or []) if isinstance(p, dict) and p.get("step")]
        self.degrade = bool(job.get("_degrade"))   # reconciliation gave up waiting: deliver what exists, call nothing

    def find(self, step, scene):
        return next((p for p in self.items if p["step"] == step and p["scene"] == scene), None)

    async def save(self):
        await self.jobs.db.save_progress(self.job["id"], self.items)

    async def run(self, step, scene, price, call):
        """The completed entry of this step, or None (it failed for good / will not be attempted). `call(on_request, resume)`
        returns the fields of the finished step: {key, usd, credits, ...}. An unknown outcome propagates (reconciliation)."""
        entry = self.find(step, scene)
        if entry and "credits" in entry:
            return entry
        if self.degrade or (entry and entry.get("failed")):
            return None
        resume = entry.get("request_id") if entry else None
        if entry and not resume:   # started before a restart, no provider id: never re-sent, never charged
            entry["failed"] = True
            await self.save()
            return None
        if not entry:
            entry = {"step": step, "scene": scene, "request_id": None}
            self.items.append(entry)
            await self.save()

        async def on_request(request_id):
            entry["request_id"] = str(request_id)
            await self.save()
            await self.jobs.db.set_provider_task(self.job["id"], request_id)

        holder = {}
        try:
            holder["max_usd"] = Decimal(price["credits"]) * NET_RUB_PER_CREDIT / Decimal(str(await mc.get_usd_rub()))   # per step, not per job
        except Exception:
            log.warning("fallback ceiling unavailable: only operator-verified link costs are enforced")
        PROVIDER_USED.set(holder)
        try:
            done = await asyncio.wait_for(call(on_request, resume), STEP_TIMEOUT)
        except (UnknownOutcome, asyncio.TimeoutError, asyncio.CancelledError):
            raise
        except Exception as error:
            log.warning("reel step %s/%s failed: %s: %.200s", step, scene, type(error).__name__, getattr(error, "raw", "") or "")
            entry["failed"] = True
            self.last_error = f"{error} {getattr(error, 'raw', '') or ''}"[:300]   # lets classify_error show the real reason (e.g. a real-person photo)
            await self.save()
            return None
        entry.update(done, provider=holder.get("provider"), fallback=bool(holder.get("fallback")))
        await self.save()
        return entry


async def _frozen(jobs, job, spec, price, resume, text=""):
    """The live quote for the call, billed at the price frozen with the job. A changed model is never substituted."""
    q = await jobs._quote(spec, job["user_id"], spec.kind == "voice", text, 0, {})
    if not resume and (not q.available or q.model != price["model"]):
        raise AIError("model changed since the quote")
    return SimpleNamespace(q=q, model=price["model"] if resume else q.model, credits=price["credits"], usd=price["usd"])


def _done(key, reported, frozen, credits=None, **extra):
    return {"key": key, "usd": float(reported or frozen.usd), "est": not reported,
            "credits": int(frozen.credits if credits is None else credits), **extra}


def _result(entries, stored, model, segments=()):
    used = [e for e in entries if e]
    stored["final"] = sum(e["credits"] for e in used)   # only the steps that are in the delivered result
    return {"stored": stored, "usd": sum(Decimal(str(e["usd"])) for e in used), "estimated": any(e.get("est") for e in used),
            "model": model, "segments": list(segments), "provider": used[-1].get("provider"), "fallback": any(e.get("fallback") for e in used)}


async def run(jobs, job, params):
    if job["action"] == STITCH:
        return await _stitch(jobs, job, params)
    return await {DRAFT: _draft, SCENE: _scene}.get(job["action"], _render)(jobs, job, params, Steps(jobs, job))


async def _scene(jobs, job, params, steps):
    """One scene on the model chosen for it. Frames: [F1] = image-to-video (none = text-to-video); [F1, F2] = one clip F1 -> F2 (last frame);
    [F1, F2, F3] = two clips F1 -> F2 and F2 -> F3 joined into the scene's segment (each clip is its own paid step at the frozen price)."""
    price, ratio, inputs = params["quote"]["steps"]["video"], params["ratio"], params.get("inputs") or []
    spec = mc.ALL[price["slot"]]
    camera = params.get("camera") or ""
    cap = mc.prompt_cap(spec)
    text = (job["prompt"][:max(1, cap - len(camera) - 1)] + " " + camera) if camera else job["prompt"][:cap]
    pairs = [(0, None)] if len(inputs) < 2 else [(i, i + 1) for i in range(len(inputs) - 1)]   # (first, last) frame index per clip

    def frame(i):
        data = jobs.storage.read(inputs[i]["key"])
        if data is None:
            raise AIError("scene keyframe is gone")
        return data, inputs[i]["mime"]

    def animate_for(first, last):
        async def animate(on_request, resume):
            frozen = await _frozen(jobs, job, spec, price, resume)
            extra = {"last_frame": frame(last)} if last is not None else {}
            sound = {"audio": not spec.audio_toggle} if spec.audio else {}
            out = await jobs._call(jobs.backend.video, frozen.model, text, spec.duration, spec.resolution,
                                   first_frame=frame(first) if inputs else None, ratio=ratio, on_request=on_request, resume=resume, **extra, **sound)
            reported = getattr(out, "api_usd", None)
            key = jobs._store(out.data, "video/mp4")
            await jobs._check_segment(key)
            return _done(key, reported, frozen, await jobs.actual_credits(spec, frozen, reported))
        return animate

    entries = []
    for number, (first, last) in enumerate(pairs, 1):
        entry = await steps.run("video", number, price, animate_for(first, last))
        if entry is None:
            raise AIError("reel scene failed: " + (getattr(steps, "last_error", "") or ""))   # no half scene: the whole reserve is returned
        entries.append(entry)
    if len(entries) == 1:
        files = [{"key": entries[0]["key"], "mime": "video/mp4", "name": "scene.mp4"}]
    else:
        paths = [jobs.storage.path(e["key"]) for e in entries]
        if not all(p and os.path.isfile(p) for p in paths):
            raise AIError("scene transition clip is gone")
        key, tmp = jobs.storage.new_target("video/mp4")
        try:
            await video_stitch.concat_files(paths, tmp)
            jobs.storage.commit(key, tmp)
        except Exception as error:
            try:
                os.remove(tmp)
            except OSError:
                pass
            log.warning("reel scene join failed: %s %s", type(error).__name__, str(error)[:200])
            if job.get("_degrade"):
                raise AIError("scene join failed") from None
            raise video_stitch.StitchPending() from None   # both clips are paid and stored: repeat only the ffmpeg join
        files = [{"key": key, "mime": "video/mp4", "name": "scene.mp4"}]
    stored = {"files": files,
              "reel": {"format": ratio, "requested": 1, "scene": True, "seconds": spec.duration * len(entries), "keyframes": max(1, len(inputs)),
                       "scenes": [{"visual": job["prompt"], "narration": ""}]}}
    return _result(entries, stored, job.get("actual_model"))


async def _stitch(jobs, job, params):
    """ffmpeg only, no AI: the clips were verified as the caller's own at submit. A failed join is retried (StitchPending);
    once reconciliation gives up the whole fee is refunded."""
    paths = [jobs.storage.path(k) for k in params.get("clips") or []]
    if len(paths) < 2 or not all(p and os.path.isfile(p) for p in paths):
        raise AIError("stitch clip is gone")
    key, tmp = jobs.storage.new_target("video/mp4")
    try:
        extra = {"trims": params["trims"]} if params.get("trims") else {}
        await video_stitch.join_clips(paths, tmp, params["ratio"], bool(params.get("crossfade")), **extra)
        jobs.storage.commit(key, tmp)
    except Exception as error:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log.warning("reel stitch failed: %s %s", type(error).__name__, str(error)[:200])
        if job.get("_degrade"):
            raise AIError("stitch failed") from None
        raise video_stitch.StitchPending() from None
    stored = {"files": [{"key": key, "mime": "video/mp4", "name": "reel.mp4"}],
              "reel": {"format": params["ratio"], "requested": len(paths), "scene": False, "seconds": params.get("seconds") or 0,
                       "assembled": True, "scenes": []}}
    return _result([{"credits": STITCH_CREDITS, "usd": 0.0, "est": False}], stored, STITCH_MODEL)


async def _draft(jobs, job, params, steps):
    prices, count, ratio = params["quote"]["steps"], params["count"], params["ratio"]
    genre = params.get("genre") if params.get("genre") in GENRES else None
    inputs = params.get("inputs") or []   # the optional main-character photo
    hero = None
    if inputs:
        data = jobs.storage.read(inputs[0]["key"])
        if data is None:
            raise AIError("reel hero photo is gone")
        hero = [(data, inputs[0]["mime"])]

    async def write_script(on_request, resume):
        price = prices["script"]
        spec = mc.TEXT_BY_KEY[price["slot"]]
        frozen = await _frozen(jobs, job, spec, price, resume)
        text, usd, estimated = await jobs.backend.reel_script(spec, frozen.q, script_system(count, ratio, genre, params.get("pace")), job["prompt"])
        scenes, bible = parse_script(text, count), parse_bible(text)
        if not await moderation.is_allowed("\n".join(f"{s['visual']}\n{s.get('shot', '')}\n{s['narration']}" for s in scenes) + "\n" + "\n".join(bible.values()), visual=True):
            raise AIError("reel script refused by the safety filter")
        return {"key": None, "usd": float(usd), "est": bool(estimated), "credits": frozen.credits, "scenes": scenes, "bible": bible}

    script = await steps.run("script", 0, prices["script"], write_script)
    if script is None:
        raise AIError("reel script failed")
    bible = script.get("bible") or {}
    variants = params.get("variants") or 1
    frames, anchor = [], None   # anchor: scene 1's picture, the look reference of the next scenes (not with the user's own hero photo)
    for number, scene in enumerate(script["scenes"], 1):
        row = []
        for variant in range(1, variants + 1):
            async def draw(on_request, resume, scene=scene, anchor=anchor, variant=variant):
                price = prices["keyframe_ref"] if anchor and "keyframe_ref" in prices else prices["keyframe"]
                spec = mc.ALL[price["slot"]]
                frozen = await _frozen(jobs, job, spec, price, resume)
                refs = hero or ([anchor] if anchor and spec.ref_image else None)
                async with jobs._api_slots:
                    text = styled(scene["visual"][:mc.prompt_cap(spec) - 200], genre, bible)
                    if variant == 2:   # same story card and anchor, another framing
                        text = (text + VARIANT_HINT)
                    prompt = text[:mc.prompt_cap(spec)]
                    out = await (jobs.backend.image(frozen.model, prompt, ratio, refs=refs) if refs else jobs.backend.image(frozen.model, prompt, ratio))
                reported = getattr(out, "api_usd", None)
                mime = jobs._sniff(out.data, "image/png")
                key = jobs._store(out.data, mime)
                return _done(key, reported, frozen, await jobs.actual_credits(spec, frozen, reported), mime=mime)

            entry = await steps.run("keyframe", number + (variant - 1) * MAX_SCENES, prices["keyframe_ref"] if anchor and "keyframe_ref" in prices else prices["keyframe"], draw)
            if entry is None:
                break
            row.append(entry)
        if len(row) < variants:
            break
        frames.extend((scene, e) for e in row)
        if number == 1 and not hero and mc.ALL[prices["keyframe"]["slot"]].ref_image:
            data = jobs.storage.read(row[0]["key"])
            anchor = (data, row[0]["mime"]) if data else None
    if not frames:
        raise AIError("reel keyframes failed")
    shown = [scene for scene, _ in frames[::variants]]
    files = [{"key": e["key"], "mime": e["mime"], "name": f"scene-{i // variants + 1}-{i % variants + 1}.{e['key'].rsplit('.', 1)[-1]}"} for i, (_, e) in enumerate(frames)]
    stored = {"files": files, "reel": {"format": ratio, "requested": count, "scenes": shown, "genre": genre, "hero": bool(hero), "bible": bible, "anchor": bool(anchor), "variants": variants}}
    return _result([script, *(e for _, e in frames)], stored, job.get("actual_model"))


async def _render(jobs, job, params, steps):
    prices, scenes, ratio = params["quote"]["steps"], params["scenes"], params["ratio"]
    inputs = params.get("inputs") or []
    video_spec = mc.ALL[prices["video"]["slot"]]
    bible = params.get("bible") or {}
    clips = []   # (scene, video entry, tts entry | None)
    for number, scene in enumerate(scenes, 1):
        async def animate(on_request, resume, number=number, scene=scene):
            price = prices["video"]
            frozen = await _frozen(jobs, job, video_spec, price, resume)
            data = jobs.storage.read(inputs[number - 1]["key"]) if len(inputs) >= number else None
            if data is None:
                raise AIError("reel keyframe is gone")
            sound = {"audio": not video_spec.audio_toggle} if video_spec.audio else {}   # the clip's sound is dropped by the assembly
            out = await jobs._call(jobs.backend.video, frozen.model, motion_prompt(scene, bible, mc.prompt_cap(video_spec)), video_spec.duration,
                                   video_spec.resolution, first_frame=(data, inputs[number - 1]["mime"]), ratio=ratio,
                                   on_request=on_request, resume=resume, **sound)
            reported = getattr(out, "api_usd", None)
            key = jobs._store(out.data, "video/mp4")
            await jobs._check_segment(key)
            return _done(key, reported, frozen, await jobs.actual_credits(video_spec, frozen, reported))

        video = await steps.run("video", number, prices["video"], animate)
        if video is None:
            break

        async def speak(on_request, resume, number=number, scene=scene):
            price = prices["tts"][number - 1]
            spec = mc.ALL[price["slot"]]
            text = speakable(scene["narration"])   # drafts saved before the rule may still hold dashes
            frozen = await _frozen(jobs, job, spec, price, resume, text)
            out = await jobs._call(jobs.backend.voice, "tts", text, params.get("voice") or mc.DEFAULT_VOICE, None,
                                   on_request=on_request, resume=resume)
            reported = getattr(out, "api_usd", None)
            key = jobs._store(out.data, jobs._sniff(out.data, "audio/mpeg"))
            await _check_audio(jobs, key)
            return _done(key, reported, frozen, await jobs.actual_credits(spec, frozen, reported))

        silent = params.get("voice") == NO_VOICE or not prices["tts"]   # "Без озвучки": no synthesis, subtitles and music stay
        clips.append((scene, video, None if silent else await steps.run("tts", number, prices["tts"][number - 1], speak)))
    if not clips:
        raise AIError("reel video failed")

    async def compose(on_request, resume):
        price = prices["music"]
        spec = mc.ALL[price["slot"]]
        frozen = await _frozen(jobs, job, spec, price, resume)
        extra = {"model": spec.key}
        out = await jobs._call(jobs.backend.music, MUSIC_PROMPT, "", spec.duration, on_request=on_request, resume=resume, **extra)
        reported = getattr(out, "api_usd", None)
        key = jobs._store(out.data, jobs._sniff(out.data, "audio/mpeg"))
        await _check_audio(jobs, key)
        return _done(key, reported, frozen, await jobs.actual_credits(spec, frozen, reported))

    music = await steps.run("music", 0, prices["music"], compose)
    return await _assemble(jobs, job, clips, music, scenes, ratio, steps.degrade, params.get("subs") is not False)


async def _check_audio(jobs, key):
    try:
        info = await video_stitch.probe(jobs.storage.path(key))
    except video_stitch.StitchError:
        info = {}
    if not info.get("audio") or info.get("duration", 0) <= 0:
        jobs.storage.delete(key)
        raise AIError("bad audio")


async def _assemble(jobs, job, clips, music, scenes, ratio, degrade, subs=True):
    """ffmpeg only, no AI: a failure keeps every paid step on disk and is retried by reconciliation (StitchPending). Once that
    gives up, the raw clips are delivered and only the video steps are charged."""
    used = [e for _, video, tts in clips for e in (video, tts)] + [music]
    meta = {"format": ratio, "requested": len(scenes), "scenes": [scene for scene, _, _ in clips], "assembled": True}
    key, tmp = jobs.storage.new_target("video/mp4")
    try:
        await video_stitch.render_reel(
            [{"video": jobs.storage.path(v["key"]), "narration": jobs.storage.path(t["key"]) if t else None, "text": s["narration"] if subs else ""}   # no text = no burned-in subtitles
             for s, v, t in clips], jobs.storage.path(music["key"]) if music else None, tmp, ratio)
        jobs.storage.commit(key, tmp)
    except Exception as error:
        try:
            os.remove(tmp)
        except OSError:
            pass
        log.warning("reel assembly failed: %s %s", type(error).__name__, str(error)[:200])
        if not degrade:
            raise video_stitch.StitchPending() from None
        files = [{"key": v["key"], "mime": "video/mp4", "name": f"scene-{i}.mp4"} for i, (_, v, _) in enumerate(clips, 1)]
        return _result([v for _, v, _ in clips], {"files": files, "reel": {**meta, "assembled": False}}, job.get("actual_model"))
    stored = {"files": [{"key": key, "mime": "video/mp4", "name": "reel.mp4"}], "reel": meta}
    return _result(used, stored, job.get("actual_model"), segments=[e["key"] for e in used if e])


# ------------------------------------------------------------------ timeline keyframe: model, tier and 3 reference slots
def frame_prompt(prompt, roles):
    """The scene prompt with one short role hint per filled reference slot, in photo order: 'photo 1 - ...; photo 2 - ...'."""
    hints = [f"photo {i} - {ROLE_HINTS[r]}" for i, r in enumerate(roles, 1)]
    return f"Combine: {'; '.join(hints)}. {prompt}".strip() if hints else prompt


def frame_model(refs, resolution, preferred=FRAME_SLOT):
    """The image slot that serves `refs` photos at `resolution`: the preferred one when it sells the tier together with that many photos
    (a Kie-route tier takes no photos), else the first image model with >= 3 reference photos that does."""
    def fits(spec):
        return bool(spec.ref_image and mc.ref_limit(spec) >= refs and resolution in spec.resolutions and mc.tier_route_ready(spec)
                    and not (spec.res_route == "kie" and refs) and not getattr(spec, "hidden", False))
    first = mc.ALL.get(preferred)
    if first is not None and first.kind == "image" and fits(first):
        return first
    return next((m for m in (*mc.IMAGE, *mc.IMAGE_WEB) if m.key != preferred and mc.ref_limit(m) >= 3 and fits(m)), None)


def validate_frame(fields, form_error):
    """{roles: 'hero,item', resolution, model?, prompt?} -> a validated frame-quote form."""
    if set(fields) - {"action", "roles", "resolution", "model", "prompt"}:
        raise form_error("Неподдерживаемый параметр.")
    resolution = fields.get("resolution", "1K")
    roles = [r for r in fields.get("roles", "").split(",") if r]
    if resolution not in FRAME_TIERS or len(set(roles)) != len(roles) or any(r not in FRAME_ROLES for r in roles):
        raise form_error("Некорректный запрос стоимости.")
    return {"action": FRAME, "resolution": resolution, "roles": roles, "model": fields.get("model") or FRAME_SLOT, "prompt": fields.get("prompt", "")[:MAX_VISUAL]}


async def quote_frame(jobs, uid, form):
    """(status, body): coins of ONE keyframe at the chosen tier with every filled reference slot (a provider's per-photo fee included),
    the model that serves it and the prompt text. Display only; the frame itself goes through the normal image generation."""
    refs = len(form["roles"])
    spec = frame_model(refs, form["resolution"], form["model"])
    if spec is None:
        return 409, {"ok": False, "error": "Для этого качества и референсов сейчас нет доступной модели. Уберите фото или выберите другое качество."}
    q = await jobs._quote(spec, uid, False, "", refs if getattr(spec, "ref_input_usd", 0) else 0, {"resolution": form["resolution"]})
    if not q.available:
        return 409, {"ok": False, "error": "Эта модель сейчас недоступна. Выберите другую."}
    return 200, {"ok": True, "credits": int(q.credits), "model": spec.key, "resolution": form["resolution"], "refs": refs,
                 "max_refs": mc.ref_limit(spec), "prompt": frame_prompt(form["prompt"], form["roles"])}
