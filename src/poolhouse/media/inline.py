"""The check that a model request carries its pictures, sounds, videos and files as its own bytes, shared by the model bridge, the daemon's relay and the
chat of the web interface."""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading

from poolhouse.json_objects import unique_object

__all__ = ["BUSY", "REFUSAL", "UNREADABLE", "Busy", "Refused", "inline_bytes", "parsed", "relayed", "written"]

KINDS = frozenset({"image_url", "image", "input_image", "input_audio", "audio", "audio_url", "file", "input_file", "video_url", "input_video", "video",
                   "document"})
"""The content parts that carry a picture, a sound, a video or a file, in a message or in a tool's result."""
LOCATIONS = frozenset({"image_url", "audio_url", "video_url", "file_url"})
"""The fields that name where a part's bytes are: a `data:` URL and nothing else."""
CARRIERS = frozenset({"input_audio", "input_video", "video_url", "audio_url", "audio", "video", "image", "input_image", "image_embeds"})
"""The fields whose text a server takes as base64 bytes or as a place to fetch (llama-server reads their `data`, and fetches it when it starts `http`)."""
UNTYPED = LOCATIONS | CARRIERS
"""The fields that make a part with no `type` a media part, as vLLM and SGLang read one."""
HOLDERS = frozenset({"content", "input", "documents", "query"})
"""The fields of a request under which a part with no `type` is read for media."""
TOOL_CALLS = frozenset({"tool_use", "server_tool_use", "mcp_tool_use"})
"""The parts whose `input` is the arguments of a call: text to a server, never media."""
SCHEMAS = frozenset({"tools", "tool_choice", "functions", "response_format", "text", "json_schema"})
"""The top-level fields that describe tools and the shape of an answer: a server reads no media from them."""
DEPTH = 24
OUTSIDE, HELD, MEDIA = 0, 1, 2
"""Where a value sits: outside any media, under a field of `HOLDERS`, or inside a media part."""
REFUSAL = "A picture, a sound or a file must be sent as its own bytes (a data: URL), never as an address."
UNREADABLE = "The body is not one JSON object with each field once."
BUSY = "This machine is reading as many large requests as it has room for; ask again in a moment."
TRANSCRIPTIONS = ("/v1/audio/transcriptions", "/audio/transcriptions")
LARGE = 1 << 18
"""A relayed body past this many bytes is read one at a time: reading JSON takes many times its size in memory. Chosen, with no measurement."""
WAIT_SECONDS = 20.0
"""How long such a body waits to be read before the relay answers it 429. Chosen, with no measurement."""
PIXELS = 1 << 26
"""The most pixels (width times height, about 8192 by 8192) a picture may declare: a model server decodes it to memory, and a few kilobytes that
declare more can take many gigabytes. Chosen, with no measurement."""
HEAD = 1 << 20
"""How many bytes of a picture are read to find the size it declares."""
SIZE_REFUSAL = "A picture may have at most 67 million pixels (about 8192 by 8192), and its size must be readable from its first bytes."
PIXELS_TOTAL = 1 << 28
"""The most pixels the pictures of one request may declare together (268 million: four of the largest): the sum, not each, is what a server holds
decoded while it reads the request. Chosen, with no measurement."""
TOTAL_REFUSAL = "The pictures of one request may have at most 268 million pixels together (four of 8192 by 8192)."
FORMAT_REFUSAL = ("A picture must be a PNG, JPEG, GIF, BMP or WebP, a sound a WAV, MP3 or FLAC, a video an MP4, MOV, WebM, Matroska or AVI and a "
                  "file a PDF or one of these, and the bytes must be what the part that carries them says: a model server decodes any other format, "
                  "some of which expand far past their size, and takes whatever it cannot read for a video.")
CONTAINERS = 1 << 20
"""The most objects and lists (every `{` and `[` of the bytes) one body may hold: reading JSON takes about 200 bytes of memory and a microsecond
for each, so a body of tiny objects holds the one reader for seconds. Chosen, with no measurement."""
CROWDED = "The body has more objects and lists than a model request needs."
SCHEMA_DEPTH = 64
"""How deep a request is searched for a schema's reference to another place."""
MEDIUM_OF = {"image_url": "image", "image": "image", "input_image": "image", "image_embeds": "image", "input_audio": "audio", "audio": "audio",
             "audio_url": "audio", "input_video": "video", "video": "video", "video_url": "video"}
"""The medium the bytes of a field or part type must be; the other carriers (`file`, `document`, a source of another media type) take any."""
PATHS = frozenset({"path", "file_path"})
"""Fields no media part has: a place on this computer's disk."""
LOOSE = ("image", "images", "audio", "audios", "video", "videos")
"""Fields a model server takes media from outside a typed part: at the top of a request and in a message part with no type."""
DATA = ("image_data", "audio_data", "multimodal_data")
"""Fields that hold media wherever a request has them."""
_JPEG_SIZED = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_READING = threading.BoundedSemaphore(1)


class Refused(ValueError):
    """A request body that is not passed to a model server; the text says why."""


class Busy(Exception):
    """A large body that found no room to be read in; the sender asks again."""

    def __init__(self) -> None:
        super().__init__(BUSY)


def parsed(body: bytes) -> object:
    """``body`` as one JSON document with each field once and no constant that is not a number, or `Refused`."""
    def reject(constant: str) -> None:
        raise ValueError(constant)

    if body.count(b"{") + body.count(b"[") > CONTAINERS:
        raise Refused(CROWDED)
    try:
        return json.loads(body, object_pairs_hook=unique_object, parse_constant=reject)
    except (ValueError, RecursionError):
        raise Refused(UNREADABLE) from None


def written(value: object) -> bytes:
    """``value`` as the JSON bytes a model server is sent, or `Refused`."""
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (ValueError, RecursionError):
        raise Refused(UNREADABLE) from None


def inline_bytes(request: object) -> int:
    """How long the media ``request`` carries is: the one check of a request that carries pictures, sounds, videos or files, for the bridge, the
    relay, the guests' and the members' requests and the chat. `Refused` when a media part names a place a server would read instead, holds a
    picture that is not a PNG, JPEG, GIF, BMP or WebP or declares more than `PIXELS` (all of the request's together more than `PIXELS_TOTAL`), when a
    schema refers to another place, or when it nests past `DEPTH`. The fields that describe tools (`SCHEMAS`) and the arguments of a tool call are
    not read for media."""
    tally = [0]
    if not isinstance(request, dict):
        return _carried(request, "", "", OUTSIDE, 0, tally)
    _references(request, 0)
    _unlisted(request)
    total = sum(_carried(each, name, name, HELD if name in HOLDERS else OUTSIDE, 1, tally) for name, each in request.items() if name not in SCHEMAS)
    if tally[0] > PIXELS_TOTAL:
        raise Refused(TOTAL_REFUSAL)
    return total


def _references(value: object, depth: int) -> None:
    """`Refused` when a schema anywhere in ``value`` refers to another place than itself (a model server might fetch it)."""
    if depth > SCHEMA_DEPTH:
        raise Refused(UNREADABLE)
    if isinstance(value, list):
        for each in value:
            _references(each, depth + 1)
    elif isinstance(value, dict):
        if isinstance(value.get("$ref"), str) and not value["$ref"].startswith("#"):
            raise Refused("A schema may refer only to itself.")
        for each in value.values():
            _references(each, depth + 1)


def _encoded(value: object) -> bool:
    """Whether ``value`` is the content itself in base64 or a `data:` URL, never a path or a link."""
    if isinstance(value, dict):
        value = value.get("data", value.get("url"))
        if value is None:
            return True
    if not isinstance(value, str):
        return False
    if value.startswith("data:"):
        return True
    if len(value) < 64 or len(value) % 4:
        return False
    try:
        base64.b64decode(value, validate=True)
    except ValueError:
        return False
    return True


def _unlisted(request: dict) -> None:
    """`Refused` for media a model server would take outside a typed part (`LOOSE`) that is not the content itself."""
    parts = [part for message in request.get("messages") or () if isinstance(message, dict) and isinstance(message.get("content"), list)
             for part in message["content"]]
    for held in (request, *(part for part in parts if isinstance(part, dict) and not part.get("type"))):
        for name in LOOSE + DATA:
            if name in held and not all(_encoded(row) for row in (held[name] if isinstance(held[name], list) else [held[name]])):
                raise Refused(REFUSAL)


def _carried(value: object, field: str, owner: str, place: int, depth: int, tally: list[int]) -> int:  # noqa: PLR0913 - the value, where it sits, how deep, the pixels so far
    """The media length under ``value``, found in ``field`` of ``owner``; ``place`` says whether a media part (`MEDIA`) or only a field of `HOLDERS`
    (`HELD`) encloses it. The pixels the pictures declare are added to ``tally``."""
    if isinstance(value, str):
        return _text(value, field, owner, tally) if place == MEDIA else 0
    if not isinstance(value, (dict, list)):
        return 0
    if depth > DEPTH:
        raise Refused(UNREADABLE)
    if isinstance(value, list):
        return sum(_carried(each, field, owner, place, depth + 1, tally) for each in value)
    kind = value.get("type")
    starts = isinstance(kind, str) and kind in KINDS   # a tool's schema has a property named `type` whose value is a dict, a list unhashable here
    untyped = place == HELD and not isinstance(kind, str) and not UNTYPED.isdisjoint(value)
    if (starts or untyped or (place == MEDIA and field in KINDS | UNTYPED)) and _held(value):
        raise Refused(REFUSAL)
    sourced = field == "source" and kind == "base64"
    named = kind if starts else MEDIUM_OF.get(str(value.get("media_type")).partition("/")[0], "base64") if sourced else field
    total = 0
    for name, each in value.items():
        if name == "input" and isinstance(kind, str) and kind in TOOL_CALLS:
            continue
        inside = place == MEDIA or starts or (untyped and name in UNTYPED)
        if inside and name in PATHS:
            raise Refused(REFUSAL)
        if name in DATA and not all(_encoded(row) for row in (each if isinstance(each, list) else [each])):
            raise Refused(REFUSAL)
        total += _carried(each, name, named, MEDIA if inside else HELD if place == HELD or name in HOLDERS else OUTSIDE, depth + 1, tally)
    return total


def _held(part: dict) -> bool:
    """Whether ``part`` points at a file the server holds, or its source at a place to fetch."""
    source = part.get("source")
    return "file_id" in part or (isinstance(source, dict) and (source.get("type") in ("url", "file") or "url" in source or "file_id" in source))


def _text(text: str, field: str, owner: str, tally: list[int]) -> int:
    """The length of ``text`` when it is a media part's bytes, 0 when it is something else; `Refused` when it names a place, or its bytes are not
    positively one of the formats a part of that kind may carry."""
    if field in LOCATIONS or (field == "url" and owner in KINDS | UNTYPED | {"url"}):   # `{"url": {"url": ...}}` names a place too
        if not text.startswith("data:"):
            raise Refused(REFUSAL)
    elif field in CARRIERS or field == "file_data" or (field == "data" and owner in CARRIERS):
        if not text.startswith("data:") and (text.startswith("http") or not _encoded(text)):   # base64 is the content, not a word that could name a path
            raise Refused(REFUSAL)
    elif not (field == "data" and owner == "base64"):
        return 0
    tally[0] += _sized(text, MEDIUM_OF.get(owner) or MEDIUM_OF.get(field, ""))
    return len(text)


def _sized(text: str, expected: str) -> int:
    """The pixels ``text`` (a `data:` URL or base64) declares when it is a picture, 0 for a sound, video or PDF; `Refused` when its first bytes are not
    positively a PNG, JPEG, GIF, BMP or WebP, a WAV, MP3 or FLAC sound, an MP4, MOV, WebM, Matroska or AVI video or a PDF (nothing else
    is let through, whatever it is said to be), are not what the part that carries them ``expected`` ('' for any), or declare more than `PIXELS`."""
    body = text.partition(",")[2] if text.startswith("data:") else text
    chunk = "".join(body[: HEAD * 4 // 3 + 8].split())
    try:
        head = base64.b64decode(chunk[: len(chunk) // 4 * 4])
    except (binascii.Error, ValueError):
        head = b""    # not base64: no medium
    declared = _declared(head)
    medium = "image" if declared is not None else _medium(head)
    if not medium or (expected and medium != expected):
        raise Refused(FORMAT_REFUSAL)
    if declared is None:
        return 0
    area = declared[0] * declared[1]
    if area > PIXELS or not area:
        raise Refused(SIZE_REFUSAL)
    return area


def _medium(head: bytes) -> str:
    """``audio``, ``video`` or ``document`` when ALL of the magic bytes of the first bytes ``head`` are those of a WAV, MP3 or FLAC (the sounds llama.cpp
    tells by their first bytes: it hands anything else to the picture decoders and then to ffmpeg as a video), an MP4 or MOV, a WebM or Matroska, an
    AVI, or a PDF; '' for any other bytes (a picture is `_declared`), and for a TGA, which has no magic (`_tga`)."""
    if _tga(head):
        return ""
    if _wav(head) or _id3(head) or _mp3(head) or _flac(head):
        return "audio"
    if _mp4(head) or _matroska(head) or (head.startswith(b"RIFF") and head[8:16] == b"AVI LIST"):
        return "video"
    return "document" if re.match(rb"%PDF-[12]\.\d", head) else ""


def _tga(head: bytes) -> bool:
    """Whether the first 18 bytes pass stb_image's test for a TGA (`stbi__tga_test`): the one format it decodes with no magic, which skips bytes 3 to 11
    and so lets any words stand at offset 4. A run-length TGA expands about 100 times, so no part that is not a picture may pass it. This is a
    second guard, not the first: every format `_medium` accepts is told by magic bytes no TGA can start with (the MP4 one forces bytes 0 to 2 to be
    zero, which no TGA type allows), so nothing it accepts passes this test; it is kept so that a sniff loosened later still cannot let a TGA through
    (`test_a_tga_is_told_from_the_headers_that_are_none`)."""
    if len(head) < 18 or head[1] > 1:
        return False
    kind, bits = head[2], head[16]
    mapped = head[1] == 1
    if mapped and not (kind in (1, 9) and head[7] in (8, 15, 16, 24, 32) and bits in (8, 16)):
        return False
    if not mapped and not (kind in (2, 3, 10, 11) and bits in (8, 15, 16, 24, 32)):
        return False
    return int.from_bytes(head[12:14], "little") > 0 and int.from_bytes(head[14:16], "little") > 0


def _wav(head: bytes) -> bool:
    return head.startswith(b"RIFF") and head[8:12] == b"WAVE" and re.fullmatch(rb"[ -~]{4}", head[12:16]) is not None   # then a chunk: `fmt `, `JUNK`, `LIST`


def _id3(head: bytes) -> bool:
    """An ID3v2 tag: the version, the flags and the four size bytes, each of which keeps its top bit clear."""
    return head.startswith(b"ID3") and len(head) >= 10 and head[3] in (2, 3, 4) and head[4] != 0xFF and all(byte < 0x80 for byte in head[6:10])


def _mp3(head: bytes) -> bool:
    """An MPEG audio frame header: the sync word, a version and a layer that are not reserved, and a bitrate and a sample rate that are not invalid.
    A second 0xFF byte is refused: stb_image's JPEG test skips a fill byte, so ``FF FF D8 FF`` is a JPEG to it and a frame to this."""
    if len(head) < 4 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0 or head[1] == 0xFF:
        return False
    return (head[1] >> 3) & 3 != 1 and (head[1] >> 1) & 3 != 0 and head[2] >> 4 != 0xF and (head[2] >> 2) & 3 != 3


def _flac(head: bytes) -> bool:
    """``fLaC`` and then the STREAMINFO block every FLAC starts with: type 0, 34 bytes long."""
    return head.startswith(b"fLaC") and head[4] & 0x7F == 0 and head[5:8] == b"\x00\x00\x22"


MP4_BRANDS = frozenset({b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42", b"avc1", b"dash", b"M4V ", b"qt  "})
"""The brands of an MP4 or MOV a model server decodes as a video; `M4A ` is a sound llama.cpp does not read as one."""


def _mp4(head: bytes) -> bool:
    """An ISO base media file: a first box ``ftyp`` of a size that fits a brand (16 to 255 bytes) and a known brand."""
    return len(head) >= 16 and head[:3] == b"\0\0\0" and head[3] >= 16 and head[4:8] == b"ftyp" and head[8:12] in MP4_BRANDS


def _matroska(head: bytes) -> bool:
    """The EBML id, a size that starts with a bit set, and the document type ``webm`` or ``matroska`` among the first bytes."""
    return head.startswith(b"\x1a\x45\xdf\xa3") and len(head) > 8 and head[4] != 0 and (b"webm" in head[5:64] or b"matroska" in head[5:64])


def _declared(head: bytes) -> tuple[int, int] | None:
    """The (width, height) the first bytes ``head`` of a PNG, JPEG, GIF, BMP or WebP declare; None for any other bytes, and (0, 0) for one of these
    whose size cannot be read."""
    unreadable = (0, 0)
    if head.startswith(b"\x89PNG\r\n\x1a\n"):   # then the header chunk every PNG starts with: 13 bytes long
        return (int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")) if len(head) >= 24 and head[8:16] == b"\0\0\0\rIHDR" else unreadable
    if head.startswith((b"GIF87a", b"GIF89a")):
        return (int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")) if len(head) >= 10 else unreadable
    if head.startswith(b"BM"):
        return _bmp(head)
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return _webp(head)
    if head.startswith(b"\xff\xd8\xff"):
        return _jpeg(head)
    return None


def _bmp(head: bytes) -> tuple[int, int]:
    """The size of a BMP by the header its size field names: the 12-byte one counts in sixteen bits, the others in thirty-two; (0, 0) for any other size."""
    size = int.from_bytes(head[14:18], "little")
    if size == 12 and len(head) >= 22:
        return int.from_bytes(head[18:20], "little"), int.from_bytes(head[20:22], "little")
    if size in (40, 56, 108, 124) and len(head) >= 26:   # the sizes stb_image reads; it refuses the others
        return abs(int.from_bytes(head[18:22], "little", signed=True)), abs(int.from_bytes(head[22:26], "little", signed=True))
    return 0, 0


def _webp(head: bytes) -> tuple[int, int]:
    kind = head[12:16]
    if kind == b"VP8X" and len(head) >= 30:
        return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
    if kind == b"VP8L" and len(head) >= 25 and head[20] == 0x2F:
        bits = int.from_bytes(head[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if kind == b"VP8 " and len(head) >= 30 and head[23:26] == b"\x9d\x01\x2a":
        return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
    return 0, 0


def _jpeg(head: bytes) -> tuple[int, int]:
    at = 2
    while at + 4 <= len(head):
        if head[at] != 0xFF:
            return 0, 0
        marker = head[at + 1]
        if marker == 0xFF:
            at += 1
        elif marker in _JPEG_SIZED:
            return (int.from_bytes(head[at + 7:at + 9], "big"), int.from_bytes(head[at + 5:at + 7], "big")) if at + 9 <= len(head) else (0, 0)
        elif marker == 0x01 or 0xD0 <= marker <= 0xD8:
            at += 2
        else:
            length = int.from_bytes(head[at + 2:at + 4], "big")
            if length < 2:
                return 0, 0
            at += 2 + length
    return 0, 0


def forwarded_type(path: str, content_type: str) -> str:
    """The Content-Type a body `relayed` is sent with: a multipart transcription's as it came, any other's `application/json`, since it was written
    again as UTF-8 whatever character set its sender named."""
    return content_type if path in TRANSCRIPTIONS and content_type.startswith("multipart/form-data") else "application/json"


def relayed(body: bytes, path: str, content_type: str) -> bytes:
    """``body`` as the daemon passes it to a model server at ``path``, or `Refused`; `Busy` when a large one finds no room. A multipart transcription
    goes as it came: llama-server reads a form's fields as text and its files as bytes, so none of them can name an address."""
    if path in TRANSCRIPTIONS and content_type.startswith("multipart/form-data"):
        return body
    if len(body) <= LARGE:
        return _checked(body)
    if not _READING.acquire(timeout=WAIT_SECONDS):
        raise Busy
    try:
        return _checked(body)
    finally:
        _READING.release()


def _checked(body: bytes) -> bytes:
    found = parsed(body)
    inline_bytes(found)
    return written(found)
