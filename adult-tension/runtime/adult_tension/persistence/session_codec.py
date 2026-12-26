"""Internal session JSON. Keep a single ordinary zlib stream for older readers.

Every read starts with a SQL snapshot and returns newly parsed objects. Only
immutable text and bytes, plus a private compressor, survive between calls.
"""

import json
import marshal
import sqlite3
import zlib

# One entry of each kind per connection. Large custom snapshots still work
# without retaining their data. Text limits count characters, blob limits bytes.
_MAX_ENTRY = 128 * 1024
_BUFFER = 64 * 1024
# Smaller casts rarely fill even one compressed SQLite overflow page.
_MIN_PREFIX = 8 * 1024
_CAST = ("characters", "relationships")
_encode_tree = json.JSONEncoder(check_circular=False, ensure_ascii=False, separators=(",", ":")).encode


def _encode(value):
    """Internal state is a finite JSON tree. Preserve circular-input diagnostics."""
    try:
        return _encode_tree(value)
    except RecursionError:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Connection(sqlite3.Connection):
    _state = _content = _prefix = None
    _has_written = False

    def close(self):
        self._state = self._content = self._prefix = None
        super().close()


def _entry(blob, text):
    if len(blob) <= _MAX_ENTRY and len(text) <= _MAX_ENTRY:
        return blob, text
    return None


def _load(conn, blob, attr):
    previous = getattr(conn, attr, None)
    # A rollback or another writer can leave the id and revision unchanged.
    if previous and previous[0] == blob:
        return json.loads(previous[1])
    text = zlib.decompress(blob, bufsize=_BUFFER).decode("utf-8")
    value = json.loads(text)
    if isinstance(conn, Connection):
        setattr(conn, attr, _entry(blob, text))
    return value


def load_state(conn, blob):
    return _load(conn, blob, "_state")


def _copy_world(value, original):
    """Make independent copies for repeated reads of a fixed JSON document.

    The closure can only use bytes generated here in this process from a
    freshly parsed tree of JSON builtins. It never loads bytes from a file,
    database, argument or cache entry. Never store the intermediate format.
    """
    data = marshal.dumps(value, 4)
    if len(data) <= _MAX_ENTRY:
        return lambda: marshal.loads(data)
    return lambda: json.loads(original)


def load_content(conn, blob):
    cached = getattr(conn, "_content", None)
    if not cached or cached[0] != blob:
        return _load(conn, blob, "_content")
    if callable(cached[1]):
        return cached[1]()
    # Keep single-use CLI reads on the direct path.
    value = json.loads(cached[1])
    conn._content = (blob, _copy_world(value, cached[1]))
    return value


def _resume(blob, prefix, tail):
    """A fresh CLI process has no live compressor to copy.

    Z_SYNC_FLUSH ends on a byte boundary. Try the previous compressed cast
    followed by a raw DEFLATE block with the same history and the RFC 1950
    checksum of the complete JSON. A marker can also occur inside unrelated
    compressed data. Require an exact, bounded round trip before using it.
    """
    marker = b"\x00\x00\xff\xff"
    pos = blob.find(marker)
    if pos < 0:
        return None
    # The raw block can refer to preceding bytes. Limit dictionary setup
    # to the final 16 KiB of the verified cast.
    history = prefix[-16 * 1024:]
    stream = zlib.compressobj(1, wbits=-zlib.MAX_WBITS, zdict=history)
    checksum = zlib.adler32(tail, zlib.adler32(prefix))
    candidate = blob[:pos + len(marker)] + stream.compress(tail) + stream.flush() + checksum.to_bytes(4, "big")
    check = zlib.decompressobj()
    try:
        decoded = check.decompress(candidate, len(prefix) + len(tail) + 1)
    except zlib.error:
        return None
    if check.eof and not check.unused_data and decoded == prefix + tail:
        return candidate
    return None


def _cast_key(cast):
    """Compare JSON trees without keeping mutable values or losing type/order.

    Plain Python equality merges 1 with True, 0.0 with -0.0, and differently
    ordered mappings. Marshal v2 records order and types without reference
    ids. The bytes are only compared, never loaded or persisted.
    """
    try:
        key = marshal.dumps(cast, 2)
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None
    return key if len(key) <= _MAX_ENTRY else None


class _Prefix:
    """One reusable compressed prefix per connection, independent of SQL state."""

    def __init__(self, text, start, stream):
        self.text = text
        self.start = start
        self.stream = stream.copy()
        self.key = None
        self.repeated = False

    def encode(self, cast):
        if self.key is not None and _cast_key(cast) == self.key:
            return self.text
        text = _encode(cast)[:-1]
        # Delay the extra comparison until the same prefix has recurred.
        # Continuously changing casts then pay only for JSON encoding.
        if self.key is None and text == self.text:
            if self.repeated:
                self.key = _cast_key(cast)
            self.repeated = True
        return text


def _compress(conn, prefix, tail):
    """Keep cast data before volatile fields so small edits can leave whole pages unchanged."""
    cached = getattr(conn, "_prefix", None)
    suffix = tail.encode("utf-8")
    if cached and cached.text == prefix:
        start, stream = cached.start, cached.stream.copy()
    else:
        head = prefix.encode("utf-8")
        if isinstance(conn, Connection) and not conn._has_written and conn._state:
            blob, text = conn._state
            if text.startswith(prefix + ","):
                reused = _resume(blob, head, suffix)
                if reused is not None:
                    return reused
        stream = zlib.compressobj(1)
        start = stream.compress(head) + stream.flush(zlib.Z_SYNC_FLUSH)
        # Most CLI invocations write once. Copy a compressor only when this
        # connection is actually used across writes.
        if isinstance(conn, Connection) and conn._has_written:
            conn._prefix = None
            if len(start) <= _MAX_ENTRY and len(prefix) <= _MAX_ENTRY:
                conn._prefix = _Prefix(prefix, start, stream)
    return start + stream.compress(suffix) + stream.flush()


def pack_state(conn, fields):
    """Consume a private shallow copy, already without the fact rows."""
    if len(fields) > len(_CAST) and all(k in fields for k in _CAST):
        # Join two nonempty objects inside their outer braces. Every key
        # and value, including any user-supplied text, goes through JSON.
        cast = {k: fields.pop(k) for k in _CAST}
        cached = getattr(conn, "_prefix", None)
        prefix = cached.encode(cast) if cached else _encode(cast)[:-1]
        tail = "," + _encode(fields)[1:]
        text = prefix + tail
        if len(prefix) >= _MIN_PREFIX:
            blob = _compress(conn, prefix, tail)
        else:
            blob = zlib.compress(text.encode("utf-8"), 1)
    else:
        text = _encode(fields)
        blob = zlib.compress(text.encode("utf-8"), 1)
    padded = blob + bytes(-len(blob) % 512)
    if isinstance(conn, Connection):
        conn._state = _entry(padded, text)
        conn._has_written = True
    return padded
