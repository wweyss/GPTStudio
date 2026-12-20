"""Image-only Telegram support attachments; no provider calls."""
import io
from PIL import Image, ImageOps

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 16_000_000


class LimitedBuffer(io.BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_BYTES:
            raise ValueError("attachment too large")
        return super().write(data)


def normalize_screenshot(data: bytes) -> bytes:
    """Decode actual image bytes and re-encode JPEG without user-supplied metadata."""
    if not data or len(data) > MAX_BYTES:
        raise ValueError("attachment size")
    with Image.open(io.BytesIO(data)) as original:
        if original.format not in ("JPEG", "PNG", "WEBP") or getattr(original, "is_animated", False):
            raise ValueError("attachment format")
        if original.width * original.height > MAX_PIXELS:
            raise ValueError("attachment dimensions")
        original.load()
        image = ImageOps.exif_transpose(original)
        image.thumbnail((3200, 3200))
        rgba = image.convert("RGBA")
        clean = Image.new("RGB", rgba.size, "white")
        clean.paste(rgba, mask=rgba.getchannel("A"))
        output = io.BytesIO()
        clean.save(output, "JPEG", quality=94, subsampling=0)
        if output.tell() > MAX_BYTES:
            raise ValueError("encoded attachment too large")
        return output.getvalue()


def notice_text(rid, *, source, updated=False, attachment=False):
    heading = "Дополнение к обращению" if updated else "Новое обращение"
    return (f"💬 {heading} №{int(rid)}\nИсточник: {source}"
            + ("\n📎 Есть скриншот" if attachment else "")
            + "\n\nGPT Studio → Админка → Поддержка\nhttps://gptstudioai.ru/studio")
