"""emlx framing, trailer plist, MIME via email.policy.default (guarded: SAFE_POLICY). stdlib only."""

from __future__ import annotations

import base64
import binascii
import codecs
import email
import email.policy
import quopri
import re
from dataclasses import dataclass
from email.headerregistry import BaseHeader, UnstructuredHeader
from email.message import EmailMessage, Message
from html import escape as _escape_html
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable

import plistlib

from .errors import EngineError

_SCRIPT_STYLE = frozenset({"script", "style"})
_BLOCK = frozenset({"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table", "title"})
_CELL = frozenset({"td", "th"})
_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_LINK_RE = re.compile(r"(?:https?://|mailto:)", re.IGNORECASE)
_LINE_BREAK = re.compile(r"\r\n|\r|\n")


class _PlainHeader(UnstructuredHeader, BaseHeader):
    """A header the email package could not parse, kept as its text."""


def _plain_header(name: str, value: Any) -> Any:
    text = "".join(_LINE_BREAK.split(str(value)))
    try:
        return _PlainHeader(name, text)
    except Exception:
        return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


class _SafePolicy(email.policy.EmailPolicy):
    """email.policy.default, except that a header it cannot parse stays text.

    The stdlib header parser recurses once per nested comment, so one
    `Content-Disposition: inline; filename=x ((((...` with 500 `(` raised
    RecursionError and failed every read of the message, including the `info`
    each change runs first. The email package
    reads headers lazily, on every `msg[...]`, so the guard sits here, where
    each header is parsed, folded, or stored.
    """

    def header_fetch_parse(self, name, value):  # type: ignore[override]
        try:
            return super().header_fetch_parse(name, value)
        except Exception:
            return _plain_header(name, value)

    def header_store_parse(self, name, value):  # type: ignore[override]
        try:
            return super().header_store_parse(name, value)
        except Exception:
            return (name, _plain_header(name, value))

    def fold(self, name, value):  # type: ignore[override]
        try:
            return super().fold(name, value)
        except Exception:
            return f"{name}: {_plain_header(name, value)}{self.linesep}"

    def fold_binary(self, name, value):  # type: ignore[override]
        try:
            return super().fold_binary(name, value)
        except Exception:
            text = "".join(_LINE_BREAK.split(str(value)))
            return f"{name}: {text}{self.linesep}".encode("utf-8", "surrogateescape")


# Every message the engine parses uses this policy.
SAFE_POLICY = _SafePolicy()


class _HTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.urls: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        name = tag.lower()
        if name in _SCRIPT_STYLE:
            self._skip += 1
            return
        if name in _BLOCK:
            self.parts.append("\n")
        elif name in _CELL:
            # Cells sit side by side: a space keeps "Hosting" and "$29.00" apart.
            self.parts.append(" ")
        if name == "a":
            href = dict(attrs).get("href")
            if href:
                self.urls.append(href)

    def handle_endtag(self, tag: str) -> None:
        name = tag.lower()
        if name in _SCRIPT_STYLE and self._skip:
            self._skip -= 1
        if name in _BLOCK and name != "br":
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str, *, collect_urls: bool = True) -> tuple[str, list[str]]:
    parser = _HTMLText()
    try:
        parser.feed(html)
        parser.close()
    except Exception:
        text = re.sub(r"<[^>]+>", " ", html)
        urls = _URL_RE.findall(html) if collect_urls else []
        return re.sub(r"\n{3,}", "\n\n", text).strip(), urls
    text = re.sub(r"[ \t\f\r]+", " ", "".join(parser.parts))
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    urls = parser.urls if collect_urls else []
    return text, urls


@dataclass
class MimePart:
    part_id: str
    content_type: str
    filename: str | None
    size: int | None
    downloaded: bool
    is_stub: bool
    payload: bytes
    charset: str | None
    is_attachment: bool


@dataclass
class ParsedEmlx:
    byte_count: int
    rfc822: bytes
    trailer: dict[str, Any]
    message: EmailMessage
    path: Path | None = None
    kind: str | None = None

    def header_map(self, *, folded: Iterable[str] = ()) -> dict[str, str]:
        """Each header's value; repeated headers joined by a newline.

        The headers named in `folded` keep their line breaks as the message
        has them, so a reader can tell a folded line from a space the sender
        wrote (List-Unsubscribe: see unsubscribe.parse_list_unsubscribe).
        """
        keep = {name.lower() for name in folded}
        result: dict[str, str] = {}
        raw: dict[str, list[str]] = {}
        for key, value in (self.message.raw_items() if keep else ()):
            raw.setdefault(key.lower(), []).append(_sanitized(str(value)))
        for key, value in self.message.items():
            if key.lower() in keep:
                result[key] = "\n".join(raw.get(key.lower()) or [str(value)])
                continue
            existing = result.get(key)
            if existing:
                result[key] = existing + "\n" + value
            else:
                result[key] = value
        return result

    def raw_headers(self) -> str:
        for separator in (b"\r\n\r\n", b"\n\n"):
            if separator in self.rfc822:
                return self.rfc822.split(separator, 1)[0].decode("utf-8", "replace")
        # No blank line: the message is all headers.
        return self.rfc822.rstrip(b"\r\n").decode("utf-8", "replace")


def _sanitized(text: str) -> str:
    """Raw header text with any undecodable byte as U+FFFD, so JSON can carry it."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def parse_emlx_bytes(data: bytes, *, path: Path | None = None, kind: str | None = None) -> ParsedEmlx:
    if not data:
        raise EngineError("empty emlx", code="emlx_invalid")
    newline = data.find(b"\n")
    if newline < 0:
        raise EngineError("emlx missing byte-count line", code="emlx_invalid")
    try:
        byte_count = int(data[:newline].strip())
    except ValueError as exc:
        raise EngineError("emlx byte-count is not an integer", code="emlx_invalid") from exc
    start = newline + 1
    if byte_count < 0 or byte_count > len(data) - start:
        raise EngineError("emlx byte-count is outside the file", code="emlx_invalid")
    end = start + byte_count
    rfc822 = data[start:end]
    trailer_raw = data[end:]
    trailer: dict[str, Any] = {}
    if trailer_raw.strip():
        try:
            loaded = plistlib.loads(trailer_raw)
            if isinstance(loaded, dict):
                trailer = loaded
        except Exception:
            trailer = {}
    message = email.message_from_bytes(rfc822, policy=SAFE_POLICY)
    if not isinstance(message, EmailMessage):
        message = EmailMessage(policy=SAFE_POLICY)
        parsed = email.message_from_bytes(rfc822)
        for key, value in parsed.items():
            message[key] = value
        message.set_payload(parsed.get_payload())
    return ParsedEmlx(
        byte_count=byte_count,
        rfc822=rfc822,
        trailer=trailer,
        message=message,
        path=path,
        kind=kind,
    )


def parse_emlx_path(path: Path | str, *, kind: str | None = None) -> ParsedEmlx:
    target = Path(path)
    data = target.read_bytes()
    inferred = kind
    if inferred is None:
        name = target.name
        if name.endswith(".partial.emlx"):
            inferred = "partial.emlx"
        elif name.endswith(".emlxpart"):
            inferred = "emlxpart"
        else:
            inferred = "emlx"
    return parse_emlx_bytes(data, path=target, kind=inferred)


def _part_id(prefix: str, index: int) -> str:
    return f"{prefix}.{index}" if prefix else str(index)


def _is_container(part: Message) -> bool:
    """A multipart to walk into. The email package also calls message/rfc822
    multipart, but an attached email is one part of this message, like a file."""
    return part.is_multipart() and part.get_content_maintype() == "multipart"


def _children(part: Message) -> list[Message]:
    payload = part.get_payload()
    if not isinstance(payload, list):
        return []
    return [child for child in payload if isinstance(child, Message)]


def iter_body_parts(message: Message, prefix: str = "") -> Iterable[tuple[str, Message]]:
    if _is_container(message):
        payload = message.get_payload()
        if not isinstance(payload, list):
            return
        for index, child in enumerate(payload, start=1):
            if isinstance(child, Message):
                yield from iter_body_parts(child, _part_id(prefix, index))
        return
    yield (prefix or "1", message)


def _apple_length(part: Message) -> int | None:
    raw = part.get("X-Apple-Content-Length")
    if raw is None:
        return None
    try:
        return int(str(raw).strip())
    except ValueError:
        return None


def _payload_bytes(part: Message) -> bytes:
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        payload = None
    if payload is None:
        raw = part.get_payload()
        if isinstance(raw, bytes):
            return raw
        if isinstance(raw, str):
            return raw.encode("utf-8", "replace")
        if isinstance(raw, list):
            data = _messages_bytes(raw)
            # message/rfc822 should never be transfer-encoded, but some mailers
            # base64 it anyway, and the email package then parses the encoded
            # text as the attached message.
            encoding = str(part.get("Content-Transfer-Encoding") or "").strip().lower()
            if data and encoding == "base64":
                try:
                    return base64.b64decode(b"".join(data.split()))
                except (binascii.Error, ValueError):
                    return data
            if data and encoding == "quoted-printable":
                return quopri.decodestring(data)
            return data
        return b""
    if isinstance(payload, bytes):
        return payload
    return bytes(payload)


# Writes source headers back as they were read, not refolded.
_AS_READ = SAFE_POLICY.clone(refold_source="none")


def _messages_bytes(messages: list[Any]) -> bytes:
    """A message/rfc822 (or delivery-status) part's bytes: the email package
    parsed them into messages, so write those back out. A part Mail did not
    download parses as an empty message, and has no bytes."""
    try:
        data = b"".join(item.as_bytes(policy=_AS_READ) for item in messages if isinstance(item, Message))
    except Exception:
        return b""
    return data if data.strip() else b""


def describe_parts(message: Message) -> list[MimePart]:
    parts: list[MimePart] = []
    for part_id, part in iter_body_parts(message):
        payload = _payload_bytes(part)
        apple_len = _apple_length(part)
        disposition = (part.get_content_disposition() or "").lower()
        filename = part.get_filename()
        content_type = part.get_content_type() or "application/octet-stream"
        is_stub = bool(apple_len is not None and len(payload) == 0)
        size = apple_len if is_stub else (len(payload) if payload else apple_len)
        parts.append(
            MimePart(
                part_id=part_id,
                content_type=content_type,
                filename=filename,
                size=size,
                downloaded=not is_stub and bool(payload),
                is_stub=is_stub,
                payload=payload,
                charset=part.get_content_charset(),
                is_attachment=disposition == "attachment" or bool(filename),
            )
        )
    return parts


# Charset labels mailers write, mapped to the codec that reads what they send.
# Like Mail and browsers, read Latin-1 and ASCII as Windows-1252 (curly quotes,
# euro, dashes) and the Chinese and Japanese labels as their Microsoft
# supersets. The rest are labels Python's codec table lacks.
_CHARSET_ALIASES = {
    "us-ascii": "cp1252",
    "ascii": "cp1252",
    "iso-8859-1": "cp1252",
    "iso8859-1": "cp1252",
    "iso_8859-1": "cp1252",
    "latin-1": "cp1252",
    "latin1": "cp1252",
    "win-1252": "cp1252",
    "gb2312": "gb18030",
    "gbk": "gb18030",
    "x-gbk": "gb18030",
    "shift_jis": "cp932",
    "shift-jis": "cp932",
    "sjis": "cp932",
    "x-sjis": "cp932",
    "windows-31j": "cp932",
    "x-mac-roman": "mac_roman",
    "iso-8859-8-i": "iso-8859-8",
    "windows-874": "cp874",
}


# Python counts these as text codecs, but no mailer means them as a charset,
# and a sender can name any of them: idna and undefined raise on ordinary
# bytes, punycode takes time that grows with the square of the input, and the
# escape codecs read backslashes as code.
_REFUSED_CODECS = frozenset({"idna", "punycode", "undefined", "unicode-escape", "raw-unicode-escape"})

# The most of one text part that is decoded. Mail text is rarely over 1 MB;
# a part past this cap is read up to it, so one huge part cannot hold the
# host's single read slot. `show` and `body` cut far shorter by default.
TEXT_PART_MAX_BYTES = 8 * 1024 * 1024


def _text_codec(label: str) -> str:
    """The codec for a charset label: a real text codec, else UTF-8."""
    name = _CHARSET_ALIASES.get(label, label)
    try:
        info = codecs.lookup(name)
    except (LookupError, ValueError, TypeError):
        return "utf-8"
    if not getattr(info, "_is_text_encoding", True) or info.name in _REFUSED_CODECS:
        return "utf-8"
    return info.name


def decode_payload(payload: bytes, charset: str | None) -> str:
    """A text part's bytes as text, by its charset label.

    UTF-8 when the label is unknown or names a codec that is not a mail
    charset, and never an exception: the label comes from the sender.
    """
    data = payload[:TEXT_PART_MAX_BYTES]
    label = (charset or "utf-8").strip().lower()
    try:
        return data.decode(_text_codec(label), "replace")
    except (LookupError, ValueError):
        return data.decode("utf-8", "replace")


def _decode_text(part: Message) -> str:
    return decode_payload(_payload_bytes(part), part.get_content_charset())


def _is_body_text(part: Message) -> bool:
    """Inline text/plain or text/html: the message's words, not a text file attached to it."""
    return (
        part.get_content_type() in {"text/plain", "text/html"}
        and part.get_content_disposition() != "attachment"
        and not part.get_filename()
    )


def _body_parts(part: Message, prefer: str) -> list[Message]:
    """The text parts that make up the body, in reading order.

    multipart/alternative is one body in several forms, so take one branch:
    the `prefer` subtype ("plain" or "html") unless that branch is blank, then
    the other. Every other multipart (mixed, related, signed) holds pieces
    read in order, so all their inline text parts count: text split around an
    inline photo, or an HTML body with a plain footer a list server added.
    """
    if not _is_container(part):
        return [part] if _is_body_text(part) else []
    # An attached multipart (a .mime file, a forwarded part) is a file, not text to read.
    if part.get_content_disposition() == "attachment" or part.get_filename():
        return []
    branches = [_body_parts(child, prefer) for child in _children(part)]
    if part.get_content_subtype() != "alternative":
        return [leaf for branch in branches for leaf in branch]
    # A blank plain branch says nothing about the message. Mail writes exactly
    # that for every draft made over an Apple Event: an empty text/plain and
    # the words only in text/html.
    for subtype in (prefer, "html" if prefer == "plain" else "plain"):
        for branch in branches:
            has_subtype = any(leaf.get_content_subtype() == subtype for leaf in branch)
            if has_subtype and any(_decode_text(leaf).strip() for leaf in branch):
                return branch
    return next((branch for branch in branches if branch), [])


def _join(pieces: list[str]) -> str:
    """One piece as it is; several with a blank line between them."""
    if len(pieces) == 1:
        return pieces[0]
    return "\n\n".join(piece.strip("\r\n") for piece in pieces if piece.strip())


def body_text(
    message: Message,
    *,
    html: bool = False,
    collect_urls: bool = False,
) -> tuple[str, str, list[str]]:
    """Return (text, format, urls). Prefer text/plain unless html=True.

    The body is every part `_body_parts` picks, joined. As text, HTML parts
    are converted; with html=True and any HTML part, plain parts are escaped
    into the HTML so none of the message is dropped.
    """
    urls: list[str] = []
    parts = _body_parts(message, "html" if html else "plain")
    if html and any(part.get_content_subtype() == "html" for part in parts):
        pieces = [
            _decode_text(part) if part.get_content_subtype() == "html" else f"<pre>{_escape_html(_decode_text(part))}</pre>"
            for part in parts
        ]
        return _join(pieces), "html", urls
    texts: list[str] = []
    for part in parts:
        if part.get_content_subtype() == "html":
            converted, found = html_to_text(_decode_text(part), collect_urls=True)
            texts.append(converted)
            if collect_urls:
                urls.extend(found)
        else:
            text = _decode_text(part)
            texts.append(text)
            if collect_urls:
                urls.extend(_URL_RE.findall(text))
    return _join(texts), "text", urls


def _trim_text_url(url: str) -> str:
    """Drop punctuation a URL in running text picked up from its sentence,
    keeping a `)` that closes a `(` inside the URL (Wikipedia's Apple_(company)).

    The brackets are counted once, so a URL followed by 200 KB of `)` takes
    linear time, not quadratic.
    """
    opens, closes = url.count("("), url.count(")")
    end = len(url)
    while end:
        last = url[end - 1]
        if last in ".,;]>\"'":
            end -= 1
        elif last == ")" and closes > opens:
            closes -= 1
            end -= 1
        else:
            break
    return url[:end]


def extract_urls(message: Message, text: str | None = None) -> list[str]:
    """Web and mailto links: HTML hrefs as written, then URLs in the body text."""
    found: list[str] = []
    seen: set[str] = set()

    def add(url: str) -> None:
        if url and url not in seen:
            seen.add(url)
            found.append(url)

    for part in _body_parts(message, "html"):
        if part.get_content_subtype() != "html":
            continue
        _converted, hrefs = html_to_text(_decode_text(part), collect_urls=True)
        for href in hrefs:
            # Browsers drop the spaces around an href and line breaks inside it.
            cleaned = re.sub(r"[\t\r\n]", "", href.strip())
            if _LINK_RE.match(cleaned):
                add(cleaned)
    source = text if text is not None else body_text(message)[0]
    for match in _URL_RE.findall(source or ""):
        add(_trim_text_url(match))
    return found


def calendar_payloads(message: Message) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for part_id, part in iter_body_parts(message):
        ctype = part.get_content_type() or ""
        if ctype in {"text/calendar", "application/ics"} or (part.get_filename() or "").lower().endswith(".ics"):
            results.append((part_id, _decode_text(part)))
    return results


def parse_vevents(ics_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    current: dict[str, str] = {}
    key = ""
    for raw_line in ics_text.replace("\r\n", "\n").split("\n"):
        if raw_line.startswith(" ") and key:
            current[key] = current.get(key, "") + raw_line[1:]
            continue
        if raw_line.upper() == "BEGIN:VEVENT":
            current = {}
            key = ""
            continue
        if raw_line.upper() == "END:VEVENT":
            if current:
                events.append(_vevent_json(current))
            current = {}
            key = ""
            continue
        if ":" not in raw_line:
            continue
        name, value = raw_line.split(":", 1)
        key = name.split(";", 1)[0].upper()
        current[key] = value
    return events


def _vevent_json(fields: dict[str, str]) -> dict[str, Any]:
    return {
        "source": "text/calendar",
        "uid": fields.get("UID"),
        "summary": fields.get("SUMMARY"),
        "location": fields.get("LOCATION"),
        "start": fields.get("DTSTART"),
        "end": fields.get("DTEND"),
        "description": fields.get("DESCRIPTION"),
    }


def _original_index(text: str, lowered_index: int) -> int:
    """Where in `text` the character at `lowered_index` of `text.lower()` came from.

    The two differ after a letter that grows in lowercase, as İ does.
    """
    end = 0
    for index, char in enumerate(text):
        end += len(char.lower())
        if lowered_index < end:
            return index
    return len(text)


def snippet(text: str, terms: Iterable[str], *, radius: int = 80) -> str:
    lowered = text.lower()
    index = -1
    for term in terms:
        if not term:
            continue
        index = lowered.find(term.lower())
        if index >= 0:
            break
    if index < 0:
        clipped = text[: radius * 2].strip()
        return clipped
    if len(lowered) != len(text):
        index = _original_index(text, index)
    start = max(0, index - radius)
    end = min(len(text), index + radius)
    piece = text[start:end].strip()
    if start > 0:
        piece = "…" + piece
    if end < len(text):
        piece = piece + "…"
    return piece
