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
ACTIONS = (DRAFT, RENDER)
FORMATS = ("9:16", "16:9")
MAX_SCENES, DEFAULT_SCENES = 6, 4
MAX_IDEA = 2000
MAX_VISUAL, MAX_NARRATION = 900, 300
SCRIPT_SLOT, IMAGE_SLOT, VIDEO_SLOT = "primary", "flux", "wan"
SCRIPT_TOKENS_IN, SCRIPT_TOKENS_OUT = 1500, 2500   # the script is one flat-priced step: the worst case of a six-scene answer
STEP_TIMEOUT = 1800                                # one provider call (web_jobs.LIVE_WAIT)
MUSIC_PROMPT = "instrumental cinematic background music, soft, no vocals"

SYSTEM = ("Ты сценарист коротких видео. Ответь ТОЛЬКО JSON без пояснений и без markdown: "
          '{"scenes":[{"visual":"...","narration":"..."}]}. Ровно %d сцен, формат кадра %s. '
          "visual — что видно в кадре (до 600 символов): повторяй в каждой сцене одинаковое описание героев, стиля и места, "
          "без надписей в кадре. narration — одна фраза диктора на русском, не длиннее 90 символов: короткие живые разговорные фразы, запятые и точки, без тире (— и –).")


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
            out.append({"visual": visual, "narration": narration})
        return out
    except (AttributeError, KeyError, TypeError, ValueError):
        raise AIError("bad reel script") from None


def validate_form(fields, form_error):
    """Strict schema of the two browser actions (mini_app.validate_form delegates here); `form_error` is mini_app.FormError."""
    action, prompt = fields["action"], fields.get("prompt", "").strip()
    allowed = {"initData", "token", "action", "request_id", "prompt", "model"}
    allowed |= {"ratio", "count"} if action == DRAFT else {"draft", "voice", "narrations"}
    if set(fields) - allowed:
        raise form_error("Неподдерживаемый параметр.")
    out = {"action": action, "request_id": fields["request_id"]}
    model = fields.get("model") or (IMAGE_SLOT if action == DRAFT else VIDEO_SLOT)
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
        return {**out, "prompt": prompt, "ratio": fields["ratio"], "count": int(count), "model": model}
    if spec is None or spec.kind != "video" or "start_frame" not in spec.inputs:
        raise form_error("Эта модель не умеет оживлять кадр.")
    voice = fields.get("voice") or mc.DEFAULT_VOICE
    if voice not in mc.VOICE_KEYS:
        raise form_error("Выберите голос из списка.")
    try:
        draft = str(uuid.UUID(fields.get("draft", "")))
    except ValueError:
        raise form_error("Некорректный черновик.") from None
    out = {**out, "prompt": "", "draft": draft, "voice": voice, "model": model}
    if fields.get("narrations"):   # the script lines edited by the user before rendering: voiced and burned in as subtitles
        try:
            lines = json.loads(fields["narrations"])
            lines = [speakable(line) for line in lines] if isinstance(lines, list) else []
        except (AttributeError, ValueError, TypeError):
            lines = []
        if not 1 <= len(lines) <= MAX_SCENES or not all(1 <= len(line) <= MAX_NARRATION for line in lines):
            raise form_error(f"Текст каждой сцены — от 1 до {MAX_NARRATION} символов.")
        out["narrations"] = lines
    return out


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


async def _live(jobs, spec, uid, text=""):
    q = await jobs._quote(spec, uid, spec.kind == "voice", text, 0, {})
    if not q.available:
        raise LookupError(spec.key)
    return q


async def quote_draft(jobs, uid, form):
    """({'script': step, 'keyframe': step}, total coins, total USD). LookupError: a model cannot be sold right now."""
    text_spec = mc.TEXT_BY_KEY[SCRIPT_SLOT]
    q = await _live(jobs, text_spec, uid)
    script = _step(q, text_spec.key)
    if getattr(q, "rates", None):   # the start price covers ~500 tokens; a script is longer
        usd = tokens_cost_usd(q.rates, SCRIPT_TOKENS_IN, SCRIPT_TOKENS_OUT) + q.extra_usd
        script = {**script, "usd": float(usd), "credits": max(q.credits, mc.text_price(usd, await mc.get_usd_rub(), text_spec.category))}
    image = mc.ALL[form["model"]]
    keyframe = _step(await _live(jobs, image, uid), image.key)
    n = form["count"]
    return ({"script": script, "keyframe": keyframe}, script["credits"] + n * keyframe["credits"],
            script["usd"] + n * keyframe["usd"])


async def quote_render(jobs, uid, form, scenes):
    """({'video': step, 'tts': [step per scene], 'music': step}, total coins, total USD). Narration is priced by its exact length."""
    video_spec, voice_spec = mc.ALL[form["model"]], mc.ALL["voice_tts"]
    music_spec = mc.ALL["suno" if mc.suno_enabled() else "ace_step"]
    video = _step(await _live(jobs, video_spec, uid), video_spec.key)
    tts = [_step(await _live(jobs, voice_spec, uid, s["narration"]), voice_spec.key) for s in scenes]
    music = _step(await _live(jobs, music_spec, uid), music_spec.key)
    steps = {"video": video, "tts": tts, "music": music}
    n = len(scenes)
    return (steps, n * video["credits"] + sum(t["credits"] for t in tts) + music["credits"],
            n * video["usd"] + sum(t["usd"] for t in tts) + music["usd"])


async def preview(jobs, uid, form):
    """(status, body): the exact price of an action before anything is reserved; `form` comes from validate_form."""
    try:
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
    return "Рилс-мейкер · " + ("раскадровка" if form["action"] == DRAFT else "сборка видео")


async def load_draft(jobs, uid, draft_id, read=True):
    """(script, ratio, [(bytes, mime)] keyframes) of the caller's OWN finished draft, else None (no difference between
    missing and someone else's: ids are not probed)."""
    job = await jobs.db.job_by_id(draft_id)
    if not job or job["user_id"] != uid or job["action"] != DRAFT or job["status"] != "succeeded":
        return None
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    reel, files = result.get("reel") or {}, result.get("files") or []
    scenes = reel.get("scenes") or []
    if not scenes or len(files) != len(scenes) or reel.get("format") not in FORMATS:
        return None
    frames = []
    for item in files if read else ():
        data = jobs.storage.read(item["key"])
        if not data:
            return None   # the retention period is over: nothing to animate
        frames.append((data, item["mime"]))
    return job["prompt"], scenes, reel["format"], frames


async def submit(jobs, uid, form):
    from web_jobs import fingerprint
    action = form["action"]
    if not jobs.backend.available() or not jobs.storage.root:
        return 503, {"ok": False, "error": "Генерация временно недоступна."}
    if not mc.fal_enabled() and action == RENDER:
        return 503, {"ok": False, "error": fal_client.UNAVAILABLE}
    if action == RENDER and not video_stitch.available():
        return 503, {"ok": False, "error": "Сборка видео временно недоступна."}
    if jobs.guard is not None and await jobs.guard.heavy_paused():
        return 503, {"ok": False, "error": aa.ERR_OVERLOAD}
    frames, draft = [], None
    if action == DRAFT:
        prompt, ratio = form["prompt"], form["ratio"]
        if not await moderation.is_allowed(prompt, visual=True):
            return 422, {"ok": False, "error": moderation.BLOCK_MESSAGE}
    else:
        draft = await load_draft(jobs, uid, form["draft"])
        if draft is None:
            return 404, {"ok": False, "error": "Черновик раскадровки не найден. Создайте его заново."}
        prompt, scenes, ratio, frames = draft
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
           "params": {"inputs": keys, "ratio": ratio, "count": form.get("count") if action == DRAFT else len(frames),
                      "voice": form.get("voice"), "draft": form.get("draft"),
                      "scenes": scenes if action == RENDER else None, "quote": {"steps": steps, "total": total}, "lane": "heavy"}}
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
        return STEP_TIMEOUT * (n + 1)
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
            log.warning("reel step %s/%s failed: %s", step, scene, type(error).__name__)
            entry["failed"] = True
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
    return await (_draft if job["action"] == DRAFT else _render)(jobs, job, params, Steps(jobs, job))


async def _draft(jobs, job, params, steps):
    prices, count, ratio = params["quote"]["steps"], params["count"], params["ratio"]

    async def write_script(on_request, resume):
        price = prices["script"]
        spec = mc.TEXT_BY_KEY[price["slot"]]
        frozen = await _frozen(jobs, job, spec, price, resume)
        text, usd, estimated = await jobs.backend.reel_script(spec, frozen.q, SYSTEM % (count, ratio), job["prompt"])
        scenes = parse_script(text, count)
        if not await moderation.is_allowed("\n".join(f"{s['visual']}\n{s['narration']}" for s in scenes), visual=True):
            raise AIError("reel script refused by the safety filter")
        return {"key": None, "usd": float(usd), "est": bool(estimated), "credits": frozen.credits, "scenes": scenes}

    script = await steps.run("script", 0, prices["script"], write_script)
    if script is None:
        raise AIError("reel script failed")
    frames = []
    for number, scene in enumerate(script["scenes"], 1):
        async def draw(on_request, resume, scene=scene):
            price = prices["keyframe"]
            spec = mc.ALL[price["slot"]]
            frozen = await _frozen(jobs, job, spec, price, resume)
            async with jobs._api_slots:
                out = await jobs.backend.image(frozen.model, scene["visual"][:mc.prompt_cap(spec)], ratio)
            reported = getattr(out, "api_usd", None)
            mime = jobs._sniff(out.data, "image/png")
            key = jobs._store(out.data, mime)
            return _done(key, reported, frozen, await jobs.actual_credits(spec, frozen, reported), mime=mime)

        entry = await steps.run("keyframe", number, prices["keyframe"], draw)
        if entry is None:
            break
        frames.append((scene, entry))
    if not frames:
        raise AIError("reel keyframes failed")
    files = [{"key": e["key"], "mime": e["mime"], "name": f"scene-{i}.{e['key'].rsplit('.', 1)[-1]}"} for i, (_, e) in enumerate(frames, 1)]
    stored = {"files": files, "reel": {"format": ratio, "requested": count, "scenes": [scene for scene, _ in frames]}}
    return _result([script, *(e for _, e in frames)], stored, job.get("actual_model"))


async def _render(jobs, job, params, steps):
    prices, scenes, ratio = params["quote"]["steps"], params["scenes"], params["ratio"]
    inputs = params.get("inputs") or []
    video_spec = mc.ALL[prices["video"]["slot"]]
    clips = []   # (scene, video entry, tts entry | None)
    for number, scene in enumerate(scenes, 1):
        async def animate(on_request, resume, number=number, scene=scene):
            price = prices["video"]
            frozen = await _frozen(jobs, job, video_spec, price, resume)
            data = jobs.storage.read(inputs[number - 1]["key"]) if len(inputs) >= number else None
            if data is None:
                raise AIError("reel keyframe is gone")
            sound = {"audio": not video_spec.audio_toggle} if video_spec.audio else {}   # the clip's sound is dropped by the assembly
            out = await jobs._call(jobs.backend.video, frozen.model, scene["visual"][:mc.prompt_cap(video_spec)], video_spec.duration,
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

        clips.append((scene, video, await steps.run("tts", number, prices["tts"][number - 1], speak)))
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
    return await _assemble(jobs, job, clips, music, scenes, ratio, steps.degrade)


async def _check_audio(jobs, key):
    try:
        info = await video_stitch.probe(jobs.storage.path(key))
    except video_stitch.StitchError:
        info = {}
    if not info.get("audio") or info.get("duration", 0) <= 0:
        jobs.storage.delete(key)
        raise AIError("bad audio")


async def _assemble(jobs, job, clips, music, scenes, ratio, degrade):
    """ffmpeg only, no AI: a failure keeps every paid step on disk and is retried by reconciliation (StitchPending). Once that
    gives up, the raw clips are delivered and only the video steps are charged."""
    used = [e for _, video, tts in clips for e in (video, tts)] + [music]
    meta = {"format": ratio, "requested": len(scenes), "scenes": [scene for scene, _, _ in clips], "assembled": True}
    key, tmp = jobs.storage.new_target("video/mp4")
    try:
        await video_stitch.render_reel(
            [{"video": jobs.storage.path(v["key"]), "narration": jobs.storage.path(t["key"]) if t else None, "text": s["narration"]}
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
