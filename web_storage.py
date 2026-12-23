"""Private on-disk storage for browser generation inputs/results. Keys are server-made ('ab/<uuid>.<ext>'); never a client path."""
import os
import shutil
import time
import uuid

import web_auth as wa

EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "video/mp4": "mp4", "video/quicktime": "mov", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/mp4": "m4a"}


class ResultStorage:
    def __init__(self, root, retention_days=90):
        self.root, self.retention = root, max(1, int(retention_days))

    def save(self, data: bytes, mime: str) -> str:
        """Atomic write (temp file + rename). Returns the storage key."""
        ext = EXT.get(mime)
        if not self.root or not ext or not data:
            raise ValueError("unsupported result")
        name = str(uuid.uuid4())
        key = f"{name[:2]}/{name}.{ext}"
        path = wa.safe_result_path(self.root, key)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        return key

    def adopt(self, spooled, mime: str) -> str:
        """Move a provider download that already lives on disk into private storage (no copy through RAM). Returns the key."""
        key, tmp = self.new_target(mime)
        try:
            shutil.move(spooled.path, tmp)
            self.commit(key, tmp)
        except Exception:
            spooled.cleanup()
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        return key

    def path(self, key):
        """Absolute path of a stored object (None for an invalid key / no root). Large media is processed from disk, not RAM."""
        return wa.safe_result_path(self.root, key) if self.root else None

    def new_target(self, mime: str):
        """(key, tmp_path) for a file produced by a tool (ffmpeg); commit() publishes it atomically."""
        ext = EXT.get(mime)
        if not self.root or not ext:
            raise ValueError("unsupported result")
        name = str(uuid.uuid4())
        key = f"{name[:2]}/{name}.{ext}"
        path = wa.safe_result_path(self.root, key)
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        return key, path + ".tmp"

    def commit(self, key, tmp_path):
        path = wa.safe_result_path(self.root, key)
        if not path or os.path.getsize(tmp_path) <= 0:
            raise ValueError("empty result")
        os.replace(tmp_path, path)

    def read(self, key):
        path = wa.safe_result_path(self.root, key) if self.root else None
        if not path or not os.path.isfile(path):
            return None
        with open(path, "rb") as handle:
            return handle.read()

    def delete(self, key):
        path = wa.safe_result_path(self.root, key) if self.root else None
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def sweep(self, now=None, keep=()):
        """Retention: remove results older than the retention period and abandoned temp files (> 1 h). `keep` = storage keys that are never removed
        (works published in Trends). Returns the count."""
        if not self.root or not os.path.isdir(self.root):
            return 0
        now = time.time() if now is None else now
        removed = 0
        keep = {str(k).replace("\\", "/") for k in keep or ()}
        for folder, dirs, files in os.walk(self.root):
            if os.path.realpath(folder) == os.path.realpath(self.root):
                dirs[:] = [d for d in dirs if d not in ("site", "stars-pending")]  # admin trend media and uncredited payments are never swept
            for name in files:
                path = os.path.join(folder, name)
                if os.path.relpath(path, self.root).replace(os.sep, "/") in keep:
                    continue
                limit = 3600 if name.endswith(".tmp") else self.retention * 86400
                try:
                    if now - os.path.getmtime(path) > limit:
                        os.remove(path)
                        removed += 1
                except OSError:
                    pass
        return removed
