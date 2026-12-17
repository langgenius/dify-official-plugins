import mimetypes
import threading
import time


class FileCache:
    """In-memory, thread-safe cache with lazy expiry-based eviction.

    Replaces the original disk-backed JSON implementation, which re-read and
    re-wrote the whole file on every exists/get/setex call with no locking
    (concurrent workers could lose updates or corrupt the file) and paid
    blocking disk I/O on every multimodal content check.

    Intentional trade-off: entries no longer survive a process restart, so
    identical files may be re-uploaded to the Files API after a restart.
    The upload is free and only costs a little latency, so in-memory storage
    is the safer, faster choice.
    """

    _EVICT_AFTER_ENTRIES = 500
    _EVICT_MIN_INTERVAL_SECONDS = 600
    # Hard cap on live entries: the lazy sweep only purges expired entries, so
    # without this bound a burst of distinct uploads could grow the cache
    # without limit for the lifetime of the TTL (the plugin is capped at
    # 256 MB). Oldest entries (insertion order) are dropped first.
    _MAX_LIVE_ENTRIES = 5000

    def __init__(self, cache_file="file_cache.json"):
        # kept for backward-compatible signature; no longer used for storage
        self.cache_file = cache_file
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._last_evict_at = time.time()

    def _maybe_evict_locked(self):
        now = time.time()
        if (
            len(self._cache) > self._EVICT_AFTER_ENTRIES
            and now - self._last_evict_at > self._EVICT_MIN_INTERVAL_SECONDS
        ):
            expired = [
                k for k, v in self._cache.items() if v.get("expires_at", 0) <= now
            ]
            for k in expired:
                del self._cache[k]
            self._last_evict_at = now
        # Enforce the hard cap on live entries regardless of the sweep interval
        # (insertion order = oldest first).
        overflow = len(self._cache) - self._MAX_LIVE_ENTRIES
        if overflow > 0:
            for k in list(self._cache.keys())[:overflow]:
                del self._cache[k]

    def exists(self, key):
        with self._lock:
            entry = self._cache.get(key)
            return entry is not None and entry.get("expires_at", 0) > time.time()

    def get(self, key):
        with self._lock:
            entry = self._cache.get(key)
            if entry is not None and entry.get("expires_at", 0) > time.time():
                return entry["value"]
            return None

    def setex(self, key, expires_in_seconds, value):
        with self._lock:
            self._cache[key] = {
                "value": value,
                "expires_at": time.time() + expires_in_seconds,
            }
            self._maybe_evict_locked()


# Gemini API File Type Support
# Based on the official Gemini API documentation. As of the Gemini 2.5 / 3 / 4
# model generations the API natively processes PDFs, Microsoft Office and
# OpenDocument files, plus plain-text formats (read as text only). The old
# blacklist was added when the API rejected Office documents; it is obsolete
# and silently dropped user documents, so it has been replaced by a positive
# table of documented formats used to normalise Dify payloads to a MIME type.

# Format/extension -> canonical MIME type, for MIME-less or
# application/octet-stream payloads coming from Dify's file server.
DOCUMENT_FORMAT_MIME_TYPES = {
    # PDF
    "pdf": "application/pdf",
    # Microsoft Word
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "dotx": "application/vnd.openxmlformats-officedocument.wordprocessingml.template",
    # Microsoft PowerPoint
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    # Microsoft Excel
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    # OpenDocument
    "odt": "application/vnd.oasis.opendocument.text",
    "ods": "application/vnd.oasis.opendocument.spreadsheet",
    "odp": "application/vnd.oasis.opendocument.presentation",
    # Plain text / structured text (read as text by the API)
    "txt": "text/plain",
    "md": "text/markdown",
    "markdown": "text/markdown",
    "html": "text/html",
    "htm": "text/html",
    "rtf": "text/rtf",
    "csv": "text/csv",
    "tsv": "text/tab-separated-values",
    "xml": "text/xml",
    "json": "application/json",
}

# MIME types treated as "no usable MIME type" — the payload must then be
# resolved through DOCUMENT_FORMAT_MIME_TYPES (or mimetypes.guess_type).
GENERIC_MIME_TYPES = frozenset({"", "application/octet-stream"})

# Max inline request sizes per modality (Google Gemini API docs):
#   - PDFs/documents: 50 MB per request
#   - images & audio: 20 MB per request (docs say the inline request total,
#     including prompt and system instructions, is capped at 20 MB)
#   - video / other: 100 MB per request
# The image/audio cap is enforced as an *aggregate* over the request (all
# image/audio parts together), matching the documented "20 MB total request
# size" rule; documents keep the per-file 50 MB and the 100 MB general cap
# stays as the aggregate for document/video/other parts.
INLINE_DOCUMENT_MAX_BYTES = 50 * 1024 * 1024
INLINE_IMAGE_MAX_BYTES = 20 * 1024 * 1024
INLINE_AUDIO_MAX_BYTES = 20 * 1024 * 1024
INLINE_VIDEO_MAX_BYTES = 100 * 1024 * 1024
INLINE_OTHER_MAX_BYTES = 100 * 1024 * 1024
# Aggregate cap for all inline parts in a single request (base64 expands the
# payload by ~33%, and the plugin container is capped at 256 MB).
INLINE_REQUEST_MAX_BYTES = 100 * 1024 * 1024
# When the request contains image or audio parts, the documented inline limit
# is 20 MB total (including prompt/system instructions); this tighter cap
# applies to the accumulated inline bytes in that case.
INLINE_MEDIA_REQUEST_MAX_BYTES = 20 * 1024 * 1024


def _is_generic_mime(mime_type: str | None) -> bool:
    """Return True for MIME types that carry no usable type information.

    RFC 9110 §8.3.1: MIME type/subtype comparisons are case-insensitive, so
    ``APPLICATION/OCTET-STREAM`` is the same as ``application/octet-stream``.
    """
    return (mime_type or "").strip().lower() in GENERIC_MIME_TYPES


def normalize_document_mime_type(format: str | None, mime_type: str | None) -> str | None:
    """Return a canonical MIME type for a document payload, or ``None``.

    ``mime_type`` wins when it is usable (not empty and not
    ``application/octet-stream``). Otherwise the ``format``/extension is
    resolved through ``DOCUMENT_FORMAT_MIME_TYPES``; if it is still unknown,
    the OS registry fallback (``mimetypes.guess_type``) is tried so that code
    and structured text files (``.py``, ``.yaml``, ``.sql``, ...) reach the
    API instead of failing. Returns ``None`` when nothing yields a usable type
    (caller must decide how to fail).
    """
    if not _is_generic_mime(mime_type):
        return mime_type
    normalized_format = (format or "").strip().lower().lstrip(".")
    if normalized_format:
        resolved = DOCUMENT_FORMAT_MIME_TYPES.get(normalized_format)
        if resolved:
            return resolved
    if normalized_format:
        guessed, _ = mimetypes.guess_type(f"file.{normalized_format}")
        if guessed:
            return guessed
    return None
