"""Fast, cache-friendly delivery of the images, PDFs and video stored as BLOBs.

How a media request is served:

1. Only the tiny ``<field>_etag`` column is read from SQLite (never the BLOB),
   so ``If-None-Match`` revalidations are answered with ``304`` in ~1 ms.
2. The bytes are copied once into a disk cache (``.media_cache/``) named after
   the content hash, and then streamed with ``FileResponse``: no 40 MB video in
   memory per request, native HTTP Range support, and the OS page cache keeps
   hot files in RAM. If the folder is not writable we fall back to serving from
   the database.
3. URLs handed out by the API carry ``?v=<hash>``. When the ``v`` in a request
   matches the current content, the response is marked ``immutable`` for a
   year, so browsers and any CDN never ask again. Replacing an image changes
   its hash and therefore its URL, so nobody ever sees a stale file.
4. Images accept an optional ``?w=<width>`` (see ``ALLOWED_WIDTHS``) to get a
   resized copy, generated once and cached on disk like the original.
"""

import glob
import hashlib
import os
import tempfile
from io import BytesIO

from fastapi import HTTPException, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from database import BASE_DIR

MEDIA_CACHE_DIR = os.getenv("MEDIA_CACHE_DIR", os.path.join(BASE_DIR, ".media_cache"))
ALLOWED_WIDTHS = (160, 320, 480, 640, 960, 1280)

CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
# Unversioned URLs (old links, hard-coded URLs): short freshness, then a cheap
# 304 revalidation thanks to the ETag.
CACHE_REVALIDATE = "public, max-age=60, stale-while-revalidate=600"

_EXT = {"image/jpeg": "jpg", "application/pdf": "pdf", "video/mp4": "mp4"}


def compute_etag(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:20]


def set_blob(obj, field: str, data):
    """Store new media bytes and their content hash together."""
    setattr(obj, f"{field}_blob", data)
    setattr(obj, f"{field}_etag", compute_etag(data) if data else None)


def versioned(url: str, etag) -> str:
    return f"{url}?v={etag}" if etag else url


def backfill_etags(db: Session, models_and_fields):
    """Fill in hashes for media uploaded before this column existed."""
    for model, field in models_and_fields:
        blob_col = getattr(model, f"{field}_blob")
        etag_col = getattr(model, f"{field}_etag")
        ids = [r[0] for r in db.query(model.id).filter(etag_col.is_(None), blob_col.isnot(None)).all()]
        for ident in ids:
            blob = db.query(blob_col).filter(model.id == ident).scalar()
            if blob:
                db.query(model).filter(model.id == ident).update({etag_col: compute_etag(blob)}, synchronize_session=False)
        if ids:
            db.commit()


def _cache_prefix(model, field, ident) -> str:
    return os.path.join(MEDIA_CACHE_DIR, f"{model.__tablename__}-{field}-{ident}-")


def purge(model, field: str, ident):
    """Drop cached files for a row (after delete or re-upload)."""
    for path in glob.glob(_cache_prefix(model, field, ident) + "*"):
        try:
            os.remove(path)
        except OSError:
            pass


def _resize(data: bytes, width: int) -> bytes:
    from PIL import Image

    img = Image.open(BytesIO(data))
    if img.width <= width:
        return data
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    height = max(1, round(img.height * width / img.width))
    img = img.resize((width, height), Image.Resampling.LANCZOS)
    out = BytesIO()
    img.save(out, format="JPEG", quality=80, optimize=True, progressive=True)
    return out.getvalue()


def _write_cache(path: str, data: bytes, stale_prefix: str, keep_suffix: str) -> bool:
    try:
        os.makedirs(MEDIA_CACHE_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=MEDIA_CACHE_DIR, prefix=".tmp-")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)  # atomic: concurrent workers never see half a file
    except OSError:
        return False
    # Remove copies of older versions of the same row.
    for old in glob.glob(stale_prefix + "*"):
        if not old.startswith(stale_prefix + keep_suffix):
            try:
                os.remove(old)
            except OSError:
                pass
    return True


def _range_response(data: bytes, request: Request, media_type: str, headers: dict) -> Response:
    size = len(data)
    range_header = request.headers.get("range")
    headers = {**headers, "Accept-Ranges": "bytes"}
    if range_header and range_header.startswith("bytes="):
        try:
            start_s, end_s = range_header[6:].split(",")[0].strip().split("-")
            if start_s:
                start = int(start_s)
                end = min(int(end_s), size - 1) if end_s else size - 1
            else:  # suffix range: last N bytes
                start, end = max(0, size - int(end_s)), size - 1
            if start > end or start >= size:
                raise ValueError
        except ValueError:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        return Response(content=data[start:end + 1], status_code=206, media_type=media_type, headers=headers)
    return Response(content=data, media_type=media_type, headers=headers)


def serve_media(request: Request, db: Session, model, field: str, media_type: str,
                ident=None, not_found: str = "Not found", resizable: bool = False):
    blob_col = getattr(model, f"{field}_blob")
    etag_col = getattr(model, f"{field}_etag")

    q = db.query(model.id, etag_col, blob_col.isnot(None))
    row = q.filter(model.id == ident).first() if ident is not None else q.order_by(model.id).first()
    if not row or not row[2]:
        raise HTTPException(status_code=404, detail=not_found)
    ident, etag, _ = row

    if etag is None:  # uploaded before hashes existed
        blob = db.query(blob_col).filter(model.id == ident).scalar()
        etag = compute_etag(blob)
        db.query(model).filter(model.id == ident).update({etag_col: etag}, synchronize_session=False)
        db.commit()

    width = None
    if resizable and request.query_params.get("w"):
        try:
            requested = int(request.query_params["w"])
        except ValueError:
            requested = 0
        # Snap to the nearest allowed size so the cache can't be flooded.
        width = next((w for w in ALLOWED_WIDTHS if w >= requested), None)

    variant = etag + (f"-w{width}" if width else "")
    tag = f'"{variant}"'
    headers = {
        "ETag": tag,
        "Cache-Control": CACHE_IMMUTABLE if request.query_params.get("v") == etag else CACHE_REVALIDATE,
    }

    inm = request.headers.get("if-none-match")
    if inm and (inm.strip() == "*" or tag in [t.strip().removeprefix("W/") for t in inm.split(",")]):
        return Response(status_code=304, headers=headers)

    prefix = _cache_prefix(model, field, ident)
    path = f"{prefix}{variant}.{_EXT.get(media_type, 'bin')}"
    if os.path.exists(path):
        return FileResponse(path, media_type=media_type, headers=headers)

    data = db.query(blob_col).filter(model.id == ident).scalar()
    if data is None:
        raise HTTPException(status_code=404, detail=not_found)
    if width:
        try:
            data = _resize(data, width)
        except Exception:
            pass  # not decodable: serve the original

    if _write_cache(path, data, prefix, etag):
        return FileResponse(path, media_type=media_type, headers=headers)
    return _range_response(data, request, media_type, headers)
