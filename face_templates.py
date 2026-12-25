"""Admin-scanned video templates. The client never supplies provider URLs or detection tokens."""
import asyncio
import base64
import io
import json
import math
from decimal import Decimal
from urllib.parse import urlsplit

from PIL import Image, ImageOps

import anti_abuse as aa
import models_catalog as mc
import moderation
import pricing
import reel
import signed_input
import vmodel_client as vm
import video_stitch
from ai_provider import AIError, note_provider
from video_presets import digest, enqueue, error

MULTI = "faceswap_multi"
SINGLE = "faceswap_video"
RATES = {vm.DETECT: Decimal("0.0005"), vm.MULTIPLE: Decimal("0.016")}


def setting(row):
    return f"face_roles:{row['id']}"


def binding(row, settings):
    cfg = json.loads(settings.get(setting(row)) or "{}")
    return cfg if cfg.get("drive") == row.get("drive_key") and cfg.get("roles") else None


async def configured(db, row):
    return binding(row, await db.get_settings(setting(row)))


def visible(platform, row, admin):
    return (row and row.get("drive_key") and row["model"] in (MULTI, SINGLE)
            and (admin or row["enabled"] and any(platform.in_place(row, p) for p in ("trend", "hero"))))


async def listing(platform, admin):
    rows = [r for r in await platform.db.list_site_trends(None, enabled_only=not admin)
            if visible(platform, r, admin)]
    keys = [setting(r) for r in rows if r["model"] == MULTI]
    settings = await platform.db.get_settings(*keys) if keys else {}
    items = []
    for row in rows:
        multi = row["model"] == MULTI
        cfg = binding(row, settings) if multi else {"roles": [{"name": "Ваше фото"}]}
        if not cfg:
            continue
        items.append(dict(id=f"f{row['id']}", title=row["title"], caption=row["description"],
                          preview=row["id"], swap=True,
                          private_url=None if row["enabled"] else f"/api/web/admin/site-trends/{row['id']}/preview",
                          photos=[dict(role=r["name"], required=True) for r in cfg["roles"]],
                          variants=[dict(id="swap", model="Замена двух лиц" if multi else "Замена лица")]))
    return items


def contact_sheet(pictures):
    out = Image.new("RGB", (432, 132 * math.ceil(len(pictures) / 4)), "#252631")
    from PIL import ImageDraw
    draw = ImageDraw.Draw(out)
    for i, (face_id, raw) in enumerate(pictures):
        x, y = 108 * (i % 4), 132 * (i // 4)
        with Image.open(io.BytesIO(raw)) as im:
            if im.width * im.height > 8_000_000:
                raise AIError(vm.FAILED)
            out.paste(ImageOps.pad(im.convert("RGB"), (104, 104)), (x, y))
        draw.text((x+4, y+108), f"ID {face_id}", fill="white")
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=90)
    return buf.getvalue()


async def detection(session, task):
    output = task.get("output")
    data = output[0] if isinstance(output, list) and output else None
    if not isinstance(data, dict) or not vm.TASK_ID.fullmatch(str(data.get("id") or "")):
        raise AIError(vm.FAILED)
    faces = data.get("faces")
    if not isinstance(faces, list) or not 1 <= len(faces) <= 12:
        raise AIError(vm.FAILED)
    pictures = {}
    for face in faces:
        ident, link = face.get("id"), face.get("link")
        if (type(ident) is not int or ident < 0 or ident in pictures
                or urlsplit(link or "").hostname != "cdn.vmimgs.com"):
            raise AIError(vm.FAILED)
        pictures[ident] = await vm._download(session, link, "лицо", limit=2*1024*1024)
    return dict(id=str(data["id"]), ids=list(pictures)), await asyncio.to_thread(contact_sheet, list(pictures.items()))


async def status(platform, prior, uid):
    result = dict(ok=True, status=prior["status"], id=str(prior["id"]))
    stored = prior.get("result") or {}
    if stored.get("detection") and await platform.is_admin(uid):
        raw = await asyncio.to_thread(platform.jobs.storage.read, stored["files"][0]["key"])
        if raw:
            result.update(ids=stored["detection"]["ids"], sheet=base64.b64encode(raw).decode())
    return 200, result


def roles_from(text, ids):
    try:
        roles = json.loads(text)
    except ValueError:
        return None
    if not isinstance(roles, list) or len(roles) != 2:
        return None
    for role in roles:
        if (not isinstance(role, dict) or set(role) != {"id", "name"} or type(role["id"]) is not int
                or role["id"] not in ids or not isinstance(role["name"], str)
                or not 1 <= len(role["name"].strip()) <= 40):
            return None
        role["name"] = role["name"].strip()
    if roles[0]["id"] != roles[1]["id"] and roles[0]["name"].casefold() != roles[1]["name"].casefold():
        return roles


async def handle(platform, uid, fields, images, tid, prior, admin):
    from mini_app import REQUEST_ID, check_reference_media, FormError
    jobs, db = platform.jobs, platform.db
    action, card = fields["action"], fields["trend"]
    if not card[1:].isascii() or not card[1:].isdigit():
        return error("Неверная карточка.")
    row = await db.get_site_trend(int(card[1:]))
    if not visible(platform, row, admin):
        return error("Шаблон недоступен.", 404)
    drive = row["drive_key"]
    multi = row["model"] == MULTI
    if action == "preset_bind":
        if not admin or not multi or not prior or row["enabled"]:
            return error("Нужна скрытая карточка и права администратора.", 403)
        recipe = prior["params"]["preset"]
        found = (prior.get("result") or {}).get("detection")
        if (prior["status"] != "succeeded" or not found or recipe.get("operation") != vm.DETECT
                or recipe.get("id") != card or recipe.get("drive") != drive):
            return error("Распознайте лица для текущего видео.", 409)
        roles = roles_from(fields.get("clips", ""), found["ids"])
        if not roles:
            return error("Выберите два разных лица и дайте им разные названия.")
        await db.set_setting(setting(row), json.dumps(dict(drive=drive, detect_id=found["id"], roles=roles)))
        return 200, {"ok": True}
    scan = fields.get("model") == "scan"
    if prior or fields.get("model") not in ("scan", "swap") or scan and (not admin or not multi or row["enabled"]):
        return error("Режим недоступен.", 403)
    cfg = await configured(db, row) if multi and not scan else None
    if multi and not scan and not cfg:
        return error("Сначала назначьте роли.", 409)
    operation = vm.DETECT if scan else vm.MULTIPLE if multi else mc.FACESWAP_VIDEO_MODEL
    if not vm.enabled() or not signed_input.sign("probe") or not jobs.storage.root or not platform.site_storage():
        return error("Замена лиц временно недоступна.", 409)
    try:
        raw = await asyncio.to_thread(platform.site_storage().read, drive)
        if not raw:
            raise ValueError
        data, mime, sec = check_reference_media("ref_video", raw, *mc.FACESWAP_SECONDS)
    except (ValueError, FormError, OSError):
        return error("Исходное видео недоступно.", 409)
    seconds = math.ceil(sec)
    q = await jobs._quote(mc.ALL[SINGLE], uid, False, "", 0, {}, seconds)
    if not q.available or q.model != mc.FACESWAP_VIDEO_MODEL:
        return error("Модель недоступна.", 409)
    if multi:
        usd = RATES[operation] * seconds
        total = pricing.fixed_price(usd, await mc.get_usd_rub(), "vmodel_heavy")
        price = dict(slot=SINGLE, model=operation, credits=total, usd=float(usd))
    else:
        price = reel._step(q, SINGLE)
        total = price["credits"]
    if total <= 0:
        return error("Цена недоступна.", 409)
    signature = digest([uid, card, drive, cfg, price, row["title"], row["enabled"]])
    if action == "preset_quote":
        return 200, dict(ok=True, credits=total, video=total, confirmation=signature, seconds=seconds,
                         roles=[r["name"] for r in cfg["roles"]] if cfg else [])
    rid = fields.get("request_id", "")
    if action != "preset_run" or not REQUEST_ID.fullmatch(rid) or signature != fields.get("confirmation"):
        return error("Обновите цену и подтвердите заново.", 409)
    if fields.get("clips") != "yes" or len(images) != (0 if scan else 2 if multi else 1):
        return error("Проверьте согласие и число фотографий.")
    if jobs.guard and (await jobs.guard.heavy_paused() or await jobs.guard.user_over_limit(uid, total)):
        return error("Лимит генераций.", 429)
    prompt = ("Распознавание лиц · " if scan else "Замена лиц · ") + row["title"]
    if not await moderation.is_allowed(prompt, visual=True, has_photo=True):
        return error(moderation.BLOCK_MESSAGE, 422)
    try:
        photos = [await asyncio.to_thread(aa.shrink_image, raw) for raw in images]
    except aa.ImageRejected as exc:
        return error(str(exc))
    recipe = dict(id=card, signature=signature, variant=dict(prompt=prompt), operation=operation, drive=drive, config=cfg)
    return await enqueue(jobs, uid, rid, tid, photos, [(data, mime, sec)],
                         {"video": price}, total, signature, recipe)


async def run(jobs, job, params):
    recipe = params["preset"]
    op, cfg = recipe["operation"], recipe["config"]
    scan = op == vm.DETECT
    price = params["quote"]["steps"]["video"]
    mime = "image/jpeg" if scan else "video/mp4"

    async def execute(on_request, resume):
        async def accepted(task):
            await on_request(vm.TASK_PREFIX + task)

        body = {}
        if not resume:
            urls = [signed_input.url(i["key"]) for i in params["inputs"] + ([] if cfg else params["refs"])]
            if not all(urls):
                raise AIError(vm.FAILED)
            if scan:
                body = {"source": urls[0]}
            elif cfg:
                pairs = [dict(face_id=r["id"], target=u) for r, u in zip(cfg["roles"], urls, strict=True)]
                body = dict(detect_id=cfg["detect_id"], face_map=json.dumps(pairs), disable_safety_checker=False)
            else:
                body = dict(ref_image=urls[0], ref_video=urls[1])
        async with jobs._api_slots:
            raw = await vm.run(op, body, "результат", on_request=accepted,
                               resume=resume.removeprefix(vm.TASK_PREFIX) if resume else None)
        note_provider("vmodel")
        extra = {}
        if scan:
            extra["detection"], raw = raw
        else:
            raw = await video_stitch.restore_swap_audio(raw, jobs.storage, params.get("refs", []))
        key = jobs._store(raw, mime)
        if not scan:
            await jobs._check_segment(key)
        return dict(key=key, usd=price["usd"], credits=price["credits"], est=True, **extra)

    entry = await reel.Steps(jobs, job).run("video", 1, price, execute)
    if not entry:
        raise AIError(vm.FAILED)
    stored = {"files": [dict(key=entry["key"], mime=mime, name="faces.jpg" if scan else "trend.mp4")]}
    if scan:
        stored["detection"] = entry["detection"]
    return reel._result([entry], stored, op)
