"""Server-owned video recipes. Normal paid video jobs with persistent reel steps."""
import asyncio
import hashlib
import json
import math
import uuid
from decimal import Decimal
from pathlib import Path

import anti_abuse as aa
import models_catalog as mc
import moderation
import reel
import signed_input
import video_stitch
from ai_provider import AIError

ROOT = Path(__file__).parent / "static"
CARDS = {str(p["id"]): p for p in json.loads((ROOT / "video_presets.json").read_text("utf8"))}
RETIRED = {"15"}  # Румпель uses a scanned clip, never the text-to-video approximation.
ACTIONS = ("preset_list", "preset_quote", "preset_run", "preset_status", "preset_bind")


def error(message, status=400):
    return status, {"ok": False, "error": message}


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def clip_path(v):
    return ROOT / "preset_motion" / (v["inputs"]["ref_video"] + ".mp4")


def listing(admin):
    items = []
    for p in CARDS.values():
        if str(p["id"]) in RETIRED or not (admin or p["enabled"]):
            continue
        item = {k: p[k] for k in ("id", "title", "photos", "caption")}
        item["preview"] = p.get("site_trend_id")
        item["variants"] = [dict(id=v["id"], model=mc.ALL[v["video_slot"]].title,
                                 seconds=v["seconds"], resolution=v["resolution"])
                            for v in p["variants"] if v["video_slot"] in mc.ALL
                            and ("ref_video" not in v["inputs"] or v.get("drive_id") or clip_path(v).is_file())]
        items.append(item)
    return items


async def previous(jobs, uid, jid):
    try:
        ident = str(uuid.UUID(jid))
    except (ValueError, TypeError):
        return None
    if not await jobs.db.get_generation(uid, ident):
        return None  # hidden, expired or foreign
    job = await jobs.db.job_by_id(ident)
    if job and job["user_id"] == uid and (job.get("params") or {}).get("preset"):
        return job


async def quote(jobs, uid, p, v, reuse):
    image, video = mc.ALL[v["image_slot"]], mc.ALL[v["video_slot"]]
    if not video_stitch.available():
        raise LookupError
    if not set(v["inputs"]).issubset(video.inputs) or not jobs.backend.available() or not jobs.storage.root:
        raise LookupError
    if "ref_image" in v["inputs"] and not signed_input.sign("probe"):
        raise LookupError
    if mc.needs_fal(video) and not mc.fal_enabled():
        raise LookupError
    steps = {}
    if not reuse:
        # Tiered Kie images reject references. Always quote the photo-capable route.
        if not image.ref_image or image.ref_input_usd or any(len(f["inputs"]) > mc.ref_limit(image) for f in p["frames"]):
            raise LookupError
        iq = await reel._live(jobs, image, uid)
        steps.update({f["id"]: reel._step(iq, image.key) for f in p["frames"]})
    seconds = v["seconds"] if "ref_video" in v["inputs"] else 0
    q = await jobs._quote(video, uid, False, "", 0, {}, seconds)
    if not q.available or (not seconds and video.duration != v["seconds"]):
        raise LookupError
    steps["video"] = reel._step(q, video.key)
    if any(s["credits"] <= 0 for s in steps.values()):
        raise LookupError
    return steps


async def handle(platform, uid, fields, images, tid=None):
    from mini_app import REQUEST_ID, check_reference_media
    import face_templates as ft
    jobs = platform.jobs
    action = fields["action"]
    allowed = {"action", "initData", "token"}
    if action == "preset_status":
        allowed.add("draft")
    elif action != "preset_list":
        allowed.update(("trend", "model", "draft"))
    if action == "preset_run":
        allowed.update(("request_id", "confirmation"))
    if action in ("preset_run", "preset_bind") and fields.get("trend", "").startswith("f"):
        allowed.add("clips")
    if set(fields) - allowed or (images and action != "preset_run"):
        return error("Лишние параметры.")
    prior = None
    if fields.get("draft") or action == "preset_status":
        prior = await previous(jobs, uid, fields.get("draft", ""))
        if not prior:
            return error("Работа недоступна.", 404)
        if action == "preset_status":
            return await ft.status(platform, prior, uid)
    admin = await platform.is_admin(uid)
    if action == "preset_list":
        return 200, dict(ok=True, items=await ft.listing(platform, admin) + listing(admin))
    if fields.get("trend", "").startswith("f"):
        return await ft.handle(platform, uid, fields, images, tid, prior, admin)
    if action == "preset_bind":
        return error("Неверная карточка.")
    p = CARDS.get(fields.get("trend"))
    if not p or str(p["id"]) in RETIRED or not (admin or p["enabled"]):
        return error("Тренд недоступен.", 404)
    v = next((v for v in p["variants"] if v["id"] == fields.get("model")), None)
    if not v:
        return error("Выберите вариант.")
    reuse = bool(prior)
    signature = digest([p["id"], p["frames"], v["image_slot"], "9:16"])
    if reuse and (prior["status"] != "succeeded" or prior["params"]["preset"]["signature"] != signature or images):
        return error("Для этого режима заново добавьте фото.")
    refs = []
    if "ref_video" in v["inputs"]:
        try:
            if v.get("drive_id"):
                row = await platform.db.get_site_trend(v["drive_id"])
                storage = platform.site_storage()
                if not storage or not row or not row["enabled"] or not row.get("drive_key"):
                    raise ValueError
                raw = await asyncio.to_thread(storage.read, row["drive_key"])
                if not raw:
                    raise ValueError
            else:
                raw = await asyncio.to_thread(clip_path(v).read_bytes)
            data, mime, sec = check_reference_media("ref_video", raw, 3, 30)
            if math.ceil(sec) != v["seconds"]:
                raise ValueError
            refs.append((data, mime, sec))
        except (OSError, ValueError):
            return error("Образец движения недоступен.", 409)
    try:
        steps = await quote(jobs, uid, p, v, reuse)
    except LookupError:
        return error("Модель недоступна. Выберите другой вариант.", 409)
    total = sum(s["credits"] for s in steps.values())
    confirmation = digest([uid, p, v, steps, fields.get("draft"), [hashlib.sha256(r[0]).hexdigest() for r in refs]])
    if action == "preset_quote":
        return 200, dict(ok=True, credits=total, video=steps["video"]["credits"], confirmation=confirmation)
    rid = fields.get("request_id", "")
    if not REQUEST_ID.fullmatch(rid) or fields.get("confirmation") != confirmation:
        return error("Условия изменились. Обновите цену и подтвердите заново.", 409)
    if not reuse and not sum(x["required"] for x in p["photos"]) <= len(images) <= len(p["photos"]):
        return error("Проверьте количество фотографий.")
    if jobs.guard and (await jobs.guard.heavy_paused() or await jobs.guard.user_over_limit(uid, total)):
        return error("Лимит генераций. Повторите позже.", 429)
    if not await moderation.is_allowed("\n".join([v["prompt"], *(f["prompt"] for f in p["frames"])]),
                                       visual=True, has_photo=True):
        return error(moderation.BLOCK_MESSAGE, 422)
    photos = []
    if reuse:
        saved = (prior.get("result") or {}).get("preset_frames") or []
        if len(saved) != len(p["frames"]):
            return error("Откройте исходную работу для повтора.", 409)
        for item in saved:
            data = jobs.storage.read(item["key"])
            if not data:
                return error("Срок хранения кадров истёк. Добавьте фото заново.", 409)
            photos.append((data, item["mime"]))
    else:
        try:
            for raw in images:
                photos.append(await asyncio.to_thread(aa.shrink_image, raw))
        except aa.ImageRejected as exc:
            return error(str(exc))
    return await enqueue(jobs, uid, rid, tid, photos, refs, steps, total, confirmation,
                         dict(signature=signature, frames=p["frames"], variant=v, reuse=reuse, id=p["id"]))


async def enqueue(jobs, uid, rid, tid, photos, refs, steps, total, confirmation, recipe):
    usd = sum(Decimal(str(s["usd"])) for s in steps.values())
    budget = jobs.guard.budget(total, usd, True) if jobs.guard else None
    keys, clips = [], []
    main = steps["video"]
    params = dict(preset=recipe, inputs=keys, refs=clips, ratio=None if recipe.get("operation") else "9:16", lane="heavy",
                  quote=dict(steps=steps, total=total))
    if tid:
        params["telegram_id"] = tid
    job = dict(id=str(uuid.uuid4()), request_id=rid, action="generate", params=params,
               fingerprint=digest([confirmation, tid, [hashlib.sha256(raw).hexdigest() for raw, _ in photos]]),
               model_slot=main["slot"], actual_model=main["model"], prompt=recipe["variant"]["prompt"])
    try:
        for raw, mime in photos:
            keys.append(dict(key=jobs.storage.save(raw, mime), mime=mime))
        for raw, mime, sec in refs:
            clips.append(dict(key=jobs.storage.save(raw, mime), mime=mime, seconds=sec, role="ref_video"))
        state, row = await jobs.db.create_job(uid, job, total, "Видеотренд", paid_only=True, budget=budget)
    except Exception:
        jobs._drop_inputs(keys + clips)
        raise
    if state == "created":
        jobs._enqueue(row)
    else:
        jobs._drop_inputs(keys + clips)
        refusal = jobs._refusal(state, total)
        if refusal:
            return refusal
    return 202, dict(ok=True, generation_id=str(row["id"]), credits=total, status=row["status"])


async def run(jobs, job, params):
    recipe = params["preset"]
    if recipe.get("operation"):
        import face_templates
        return await face_templates.run(jobs, job, params)
    steps = reel.Steps(jobs, job)
    prices = params["quote"]["steps"]
    sources = {"photo" + str(i): item for i, item in enumerate(params["inputs"], 1)}
    used, frames = [], []
    for i, frame in enumerate(recipe["frames"]):
        name = frame["id"]
        if recipe["reuse"]:
            item = params["inputs"][i]
        else:
            price = prices[name]

            async def draw(on_request, resume):
                if resume:
                    raise AIError("non-resumable image")
                spec = mc.ALL[price["slot"]]
                frozen = await reel._frozen(jobs, job, spec, price, resume)
                inputs = [sources[k] for k in frame["inputs"] if k in sources]
                photos = jobs._read_inputs({"inputs": inputs}, "Фото недоступно.")
                async with jobs._api_slots:
                    out = await jobs.backend.image(frozen.model, frame["prompt"], "9:16", refs=photos)
                mime = jobs._sniff(out.data, "")
                if not mime.startswith("image/"):
                    raise AIError("invalid frame")
                usd = getattr(out, "api_usd", None)
                credits = await jobs.actual_credits(spec, frozen, usd)
                return reel._done(jobs._store(out.data, mime), usd, frozen, credits, mime=mime)

            item = await steps.run("keyframe", i + 1, price, draw)
            if not item:
                raise AIError("preset frame failed")
            used.append(item)
        sources[name] = item
        frames.append({"key": item["key"], "mime": item["mime"]})

    v = recipe["variant"]
    spec = mc.ALL[v["video_slot"]]

    async def animate(on_request, resume):
        price = prices["video"]
        frozen = await reel._frozen(jobs, job, spec, price, resume)
        extra = {"ratio": "9:16"}
        if spec.audio:
            extra["audio"] = not spec.audio_toggle
        if "ref_image" in v["inputs"]:
            media = {"refs": [dict(frames[0], role="ref_image"), *params["refs"]], "audio": False}
            if not resume:
                await jobs._strip_ref_audio(media, spec)
            extra["references"] = jobs._reference_links(media, spec)
        else:
            images = jobs._read_inputs({"inputs": frames}, "Кадр недоступен.")
            extra["first_frame"] = images[0]
            if len(images) == 2:
                extra["last_frame"] = images[1]
        out = await jobs._call(jobs.backend.video, frozen.model, v["prompt"], spec.duration,
                               spec.resolution, on_request=on_request, resume=resume, **extra)
        key = jobs._store(out.data, "video/mp4")
        await jobs._check_segment(key)
        usd = getattr(out, "api_usd", None)
        return reel._done(key, usd, frozen, await jobs.actual_credits(spec, frozen, usd))

    video = await steps.run("video", 1, prices["video"], animate)
    if not video:
        raise AIError("preset video failed")
    stored = {"files": [dict(key=video["key"], mime="video/mp4", name="trend.mp4")]}
    if not recipe["reuse"]:
        stored["preset_frames"] = frames
    return reel._result([*used, video], stored, prices["video"]["model"])
