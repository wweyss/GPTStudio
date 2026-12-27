"""Safe bulk import of trend cards from a ZIP package (launch_catalog.json + media) or a bare JSON catalog.

Pure functions, no I/O besides reading the uploaded bytes: the web layer owns storage, the database and authorisation.
Defences: Zip Slip / absolute / drive / backslash names, symlinks, entry-count / total-size / per-file / compression-ratio limits (zip bomb),
real image / MP4 signatures (never the file extension), SHA-256 of every asset, strict field schema and limits.
"""
import hashlib
import io
import json
import posixpath
import re
import stat
import zipfile

import models_catalog as mc

MAX_PACKAGE = 40 * 1024 * 1024          # uploaded archive
MAX_ENTRIES = 300
MAX_TOTAL = 120 * 1024 * 1024           # sum of the declared uncompressed sizes
MAX_IMAGE, MAX_VIDEO = 8 * 1024 * 1024, 20 * 1024 * 1024
MAX_JSON = 2 * 1024 * 1024
MAX_RATIO = 200                          # declared / compressed size of one big entry
MAX_ITEMS = 100
CATALOG_NAME = "launch_catalog.json"
REF_PREFIX = "launch-"
LIMITS = {"title": 80, "badge": 30, "category": 40, "description": 400, "prompt": 4000}
# name in the archive -> catalog model key. An unversioned «Nano Banana» is the current Nano Banana generation of the catalog.
MODEL_ALIASES = {"nano banana pro": "banana_pro", "nano banana 3": "banana3", "nano banana": "banana3", "seedream 5.5": "seedream55",
                 "seedream": "seedream55", "gpt image 2": "gpt_image", "flux 3.1": "flux31"}
# the demo prompts describe a concrete avatar (gender, hair, eyes): the reference photo always wins over the description
IDENTITY_NOTE = ("PRIORITY NOTE: the gender, age, hair colour, eye colour and distinguishing marks of the subject must come from the uploaded "
                 "reference photo(s), not from the description below. Keep the style, composition, lighting and wardrobe mood.\n\n")
# Hero showcase order requested by the owner; every other card follows in catalog order
FEATURED_HERO = (42, 26, 22, 44, 47, 14, 45, 13, 33, 46)
EXAMPLE_NOTES = ("вымышлен", "лист стикеров", "визуализация")


class ImportError_(ValueError):
    """The whole package is unusable (reported as one error, nothing is written)."""


def sniff(data):
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp":
        return "video/mp4"
    return None


def clean_name(name):
    """Normalised relative POSIX path of an archive member, or None when it is unsafe (traversal, absolute, drive, backslash, NUL, control)."""
    if not isinstance(name, str) or not name or "\\" in name or "\x00" in name or any(ord(c) < 32 for c in name) or ":" in name:
        return None
    if name.startswith("/"):
        return None
    parts = name.split("/")
    if any(p in ("..",) for p in parts):
        return None
    norm = posixpath.normpath(name)
    return None if norm in (".", "") or norm.startswith("../") or norm.startswith("/") else norm


class Package:
    """Read-only view over the uploaded bytes: .catalog (parsed JSON) and .read(relative path) -> bytes with every limit enforced."""

    def __init__(self, data, filename=""):
        self.zip, self.files, self.base = None, {}, ""
        if not data:
            raise ImportError_("Пустой файл.")
        if len(data) > MAX_PACKAGE:
            raise ImportError_("Архив слишком большой (до 40 МБ).")
        if data[:2] == b"PK":
            self._open_zip(data)
        else:
            self.catalog = self._json(data)

    @staticmethod
    def _json(data):
        if len(data) > MAX_JSON:
            raise ImportError_("JSON-каталог слишком большой.")
        try:
            return json.loads(data.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError):
            raise ImportError_("Каталог не является корректным JSON (UTF-8).")

    def _open_zip(self, data):
        try:
            self.zip = zipfile.ZipFile(io.BytesIO(data))
            infos = self.zip.infolist()
        except (zipfile.BadZipFile, ValueError, OSError):
            raise ImportError_("Файл не является ZIP-архивом.")
        if len(infos) > MAX_ENTRIES:
            raise ImportError_(f"В архиве слишком много файлов (до {MAX_ENTRIES}).")
        total = 0
        for info in infos:
            if info.is_dir():
                continue
            name = clean_name(info.filename)
            if name is None:
                raise ImportError_("Небезопасное имя файла в архиве: " + repr(info.filename[:60]))
            mode = info.external_attr >> 16
            kind = stat.S_IFMT(mode)
            if kind and kind != stat.S_IFREG:
                raise ImportError_("В архиве есть символическая ссылка или спецфайл: " + name)
            if info.flag_bits & 0x1:
                raise ImportError_("Зашифрованные архивы не поддерживаются.")
            total += info.file_size
            if total > MAX_TOTAL:
                raise ImportError_("Распакованный объём архива слишком велик.")
            if info.file_size > MAX_VIDEO or (info.file_size > 1024 * 1024 and info.file_size > MAX_RATIO * max(1, info.compress_size)):
                raise ImportError_("Подозрительный файл в архиве (размер или степень сжатия): " + name)
            if name in self.files:
                raise ImportError_("Повторяющееся имя файла в архиве: " + name)
            self.files[name] = info
        roots = [n for n in self.files if posixpath.basename(n) == CATALOG_NAME]
        if len(roots) != 1:
            raise ImportError_(f"В архиве должен быть ровно один {CATALOG_NAME}.")
        self.base = posixpath.dirname(roots[0])
        self.catalog = self._json(self.read(CATALOG_NAME, MAX_JSON))

    def read(self, rel, limit=MAX_VIDEO):
        """Bytes of a member (path relative to the catalog); None when it does not exist; ImportError_ when it is unsafe or over `limit`."""
        if self.zip is None:
            return None
        norm = clean_name(rel)
        if norm is None:
            raise ImportError_("Небезопасный путь к файлу: " + repr(str(rel)[:60]))
        info = self.files.get(posixpath.join(self.base, norm) if self.base else norm)
        if info is None:
            return None
        if info.file_size > limit:
            raise ImportError_("Файл слишком большой: " + norm)
        with self.zip.open(info) as handle:
            data = handle.read(limit + 1)  # never trust the declared size: stop at the cap
        if len(data) > limit or len(data) != info.file_size:
            raise ImportError_("Размер файла не совпадает с заявленным: " + norm)
        return data

    def close(self):
        if self.zip:
            self.zip.close()


def resolve_model(name):
    """-> (catalog key or '', note). Only models the catalog really sells; nothing is substituted silently."""
    raw = str(name or "").strip()
    key = raw if raw in mc.ALL else MODEL_ALIASES.get(raw.lower(), "")
    return key, ("" if key else f"Модель «{raw}» не найдена в каталоге.")


def model_problem(key, refs, allow_video=False):
    """Reason why a card must stay switched off, '' when the model can serve it. allow_video: the card's media is an MP4 made by a video model."""
    spec = mc.ALL.get(key)
    if spec is None:
        return "Модель не найдена в каталоге."
    if spec.kind == "video" and allow_video and refs == 0:
        return ""
    if spec.kind != "image":
        return "Видео и музыка пока не публикуются в трендах."
    if refs > 0 and (not spec.ref_image or mc.ref_limit(spec) < refs):
        return f"Модель не принимает {refs} фото-референс(а)."
    return ""


def _text(value, name, limit, required=True):
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"поле «{name}» должно быть строкой")
    value = value.replace("\r", "").strip() if name == "prompt" else " ".join(value.split())
    if required and not value:
        raise ValueError(f"поле «{name}» пустое")
    if len(value) > limit:
        raise ValueError(f"поле «{name}» длиннее {limit} символов")
    return value


def parse_items(pkg):
    """-> (items, errors). item = dict ready for planning (see below); errors = [{'ref','title','error'}]. Never raises for one bad card."""
    catalog = pkg.catalog
    raw = catalog.get("items") if isinstance(catalog, dict) else catalog
    if not isinstance(raw, list) or not raw:
        raise ImportError_("Каталог должен быть непустым списком карточек.")
    if len(raw) > MAX_ITEMS:
        raise ImportError_(f"В каталоге слишком много карточек (до {MAX_ITEMS}).")
    items, errors, seen = [], [], set()
    for entry in raw:
        ref, title = "?", ""
        try:
            if not isinstance(entry, dict) or not isinstance(entry.get("id"), int) or isinstance(entry.get("id"), bool) or not 0 < entry["id"] < 10000:
                raise ValueError("нет числового id")
            num = entry["id"]
            ref, title = f"{REF_PREFIX}{num:02d}", str(entry.get("title") or "")[:80]
            if ref in seen:
                raise ValueError("повторяющийся id")
            seen.add(ref)
            items.append(parse_item(pkg, entry, num, ref))
        except ImportError_ as exc:
            errors.append({"ref": ref, "title": title, "error": str(exc)})
        except (ValueError, KeyError, TypeError) as exc:
            errors.append({"ref": ref, "title": title, "error": str(exc) or "некорректная запись"})
    return items, errors


def assets_of(entry):
    raw = entry.get("assets")
    return [a for a in raw if isinstance(a, dict)] if isinstance(raw, list) else []


def parse_item(pkg, entry, num, ref):
    title = _text(entry.get("title"), "title", LIMITS["title"])
    category = _text(entry.get("category"), "category", LIMITS["category"], False)
    demo = entry.get("prompt")
    if not isinstance(demo, str) or not demo.strip():
        pf = entry.get("prompt_file")
        blob = pkg.read(pf, 64 * 1024) if isinstance(pf, str) else None
        demo = blob.decode("utf-8", "replace") if blob else ""
    demo = demo.replace("\r", "").strip()
    if prompt_title(title, demo):
        raise ValueError("Укажите название вместо начала промпта.")
    if not demo:
        raise ValueError("нет промпта (ни prompt, ни prompt_file)")
    refs = entry.get("reference_count_min", 0)
    if not isinstance(refs, int) or isinstance(refs, bool) or not 0 <= refs <= 4:
        raise ValueError("reference_count_min: целое число 0–4")
    prompt = (IDENTITY_NOTE + demo) if refs > 0 else demo
    prompt = _text(prompt, "prompt", LIMITS["prompt"])
    key, _note = resolve_model(entry.get("model"))
    problem = model_problem(key, refs)
    if problem and mc.ALL.get(key) is not None and mc.ALL[key].kind == "video":
        problem = model_problem(key, refs, allow_video=any(str(a.get("file", "")).lower().endswith(".mp4") for a in assets_of(entry)))
    if entry.get("status") not in (None, "accepted", "approved") or entry.get("publish_candidate") is False:
        problem = problem or "Карточка не отмечена к публикации."
    assets = entry.get("assets")
    if not isinstance(assets, list) or not assets or len(assets) > 4:
        raise ValueError("assets: 1–4 файла")
    loaded = []
    for asset in assets:
        if not isinstance(asset, dict) or not isinstance(asset.get("file"), str):
            raise ValueError("assets: некорректная запись")
        data = pkg.read(asset["file"], MAX_VIDEO)
        if data is None:
            loaded.append((asset["file"], None, None, None))
            continue
        mime = sniff(data)
        if mime is None or len(data) > (MAX_VIDEO if mime == "video/mp4" else MAX_IMAGE):
            raise ValueError(f"файл {asset['file']}: нужен JPG, PNG, WEBP (до 8 МБ) или MP4 (до 20 МБ)")
        sha = hashlib.sha256(data).hexdigest()
        if asset.get("sha256") and str(asset["sha256"]).lower() != sha:
            raise ValueError(f"файл {asset['file']}: контрольная сумма не совпадает")
        loaded.append((asset["file"], data, mime, sha))
    pair = entry.get("presentation") == "before_after"
    before = after = None
    if pair:
        for name, data, mime, sha in loaded:
            low = name.lower()
            if "before" in low:
                before = (data, mime, sha)
            elif "after" in low:
                after = (data, mime, sha)
        if not before or not after:
            raise ValueError("для «До / После» нужны файлы *_before* и *_after*")
        if (before[0] is None) != (after[0] is None) or before[1] == "video/mp4":
            raise ValueError("для «До / После» нужны оба фото")
    else:
        first = loaded[0]
        after = (first[1], first[2], first[3])
    kind = "before_after" if pair else ("video" if after[1] == "video/mp4" else "image")
    notes = str(entry.get("review_notes") or "")
    description = notes if notes and any(w in notes.lower() for w in EXAMPLE_NOTES) else ""
    description = _text(description, "description", LIMITS["description"], False)
    spec = mc.ALL.get(key)
    badge = (spec.title if spec else str(entry.get("model") or ""))[:LIMITS["badge"]]
    canon = json.dumps({"t": title, "c": category, "p": demo, "m": key, "r": refs, "d": description, "k": kind,
                        "a": after[2], "b": before[2] if before else None}, ensure_ascii=False, sort_keys=True)
    order = FEATURED_HERO.index(num) if num in FEATURED_HERO else len(FEATURED_HERO) + num
    return {"ref_id": ref, "num": num, "title": title, "category": category, "description": description, "badge": badge, "prompt": prompt,
            "demo_prompt": demo, "model": key, "reference_count": refs, "kind": kind, "media": after[0], "media_mime": after[1], "media_sha": after[2],
            "before": before[0] if before else None, "before_mime": before[1] if before else None, "before_sha": before[2] if before else None,
            "enabled": not problem and after[0] is not None, "disabled_reason": problem or ("" if after[0] is not None else "Нет файла медиа в пакете."),
            "sort_order": order * 10, "source_hash": hashlib.sha256(canon.encode("utf-8")).hexdigest()}


def prompt_title(title, prompt):
    prefix = " ".join((title or "").split()).rstrip(".…").casefold()
    return len(prefix) >= 24 and " ".join((prompt or "").split()).casefold().startswith(prefix)


def idea_title(prompt):
    text = " ".join((prompt or "").split())
    if text.casefold().startswith("replace the woman in the first reference"):
        return "Замена героини по образцу"
    return "Идея для творчества"


def norm_title(value):
    return re.sub(r"[^0-9a-zа-яё]+", " ", str(value or "").lower()).strip()


CONTENT_FIELDS = ("title", "category", "description", "badge", "prompt", "demo_prompt", "model", "reference_count", "kind", "disabled_reason")


def plan(items, rows, overwrite=False):
    """Compare parsed items with the existing catalog rows. -> list of {item, action, reason, row}.
    action: create | update | adopt | skip | conflict. Matching: ref_id, then identical media hash, then the same title of a hand-made card."""
    by_ref = {r["ref_id"]: r for r in rows if r.get("ref_id")}
    by_sha = {r["media_sha"]: r for r in rows if r.get("media_sha") and not r.get("ref_id")}
    by_title = {norm_title(r["title"]): r for r in rows if not r.get("ref_id")}
    out = []
    for item in items:
        row = by_ref.get(item["ref_id"]) or by_sha.get(item["media_sha"] or "") or by_title.get(norm_title(item["title"]))
        if row is None:
            if item["media"] is None:
                out.append({"item": item, "action": "error", "reason": "Нет файла медиа для новой карточки.", "row": None})
            else:
                out.append({"item": item, "action": "create", "reason": "", "row": None})
        elif row.get("ref_id") == item["ref_id"]:
            if row.get("source_hash") == item["source_hash"]:
                out.append({"item": item, "action": "skip", "reason": "Без изменений.", "row": row})
            elif row.get("manual_edit") and not overwrite:
                out.append({"item": item, "action": "conflict", "reason": "Карточка правилась вручную — пропущена (включите «Перезаписать»).", "row": row})
            else:
                out.append({"item": item, "action": "update", "reason": "Обновление содержимого.", "row": row})
        else:  # a hand-made card of the same work: reuse it, never create a duplicate
            out.append({"item": item, "action": "update" if overwrite else "adopt",
                        "reason": "Найдена такая же карточка, созданная вручную: " + ("перезапись." if overwrite else "привязка без изменения содержимого."), "row": row})
    return out
