from __future__ import annotations

from email.message import EmailMessage

from mailctl.engine.emlx import (
    body_text,
    describe_parts,
    extract_urls,
    html_to_text,
    parse_emlx_bytes,
    parse_emlx_path,
    parse_vevents,
    snippet,
)
from tests.fixtures.builders import write_emlx


def _plain() -> bytes:
    message = EmailMessage()
    message["From"] = "a@example.test"
    message["Subject"] = "Plain"
    message.set_content("hello body")
    return message.as_bytes()


def test_framing_padded_byte_count(tmp_path):
    rfc = _plain()
    path = tmp_path / "1.emlx"
    write_emlx(path, rfc, {"conversation-id": 1, "flags": 0, "remote-id": 9, "date-received": 1, "date-last-viewed": 0})
    raw = path.read_bytes()
    first, _rest = raw.split(b"\n", 1)
    assert len(first) == 10
    assert int(first.strip()) == len(rfc)
    parsed = parse_emlx_path(path)
    assert parsed.byte_count == len(rfc)
    assert parsed.rfc822 == rfc
    assert parsed.trailer["conversation-id"] == 1
    assert set(parsed.trailer) >= {"conversation-id", "date-last-viewed", "date-received", "flags", "remote-id"}


def test_plain_and_html_conversion():
    html = "<html><head><style>x{}</style></head><body><p>Hi <a href='https://example.test'>there</a></p><script>bad()</script></body></html>"
    text, urls = html_to_text(html)
    assert "Hi" in text and "there" in text
    assert "bad()" not in text
    assert "https://example.test" in urls


def test_html_only_body(tmp_path):
    message = EmailMessage()
    message["From"] = "a@example.test"
    message.set_content("<p>Invoice</p>", subtype="html")
    path = tmp_path / "3.emlx"
    write_emlx(path, message.as_bytes(), {})
    parsed = parse_emlx_path(path)
    text, fmt, _urls = body_text(parsed.message)
    assert fmt == "text"
    assert "Invoice" in text


def test_multipart_alternative_prefers_plain(tmp_path):
    message = EmailMessage()
    message["From"] = "a@example.test"
    message.set_content("plain choice")
    message.add_alternative("<p>html choice</p>", subtype="html")
    path = tmp_path / "4.emlx"
    write_emlx(path, message.as_bytes(), {})
    parsed = parse_emlx_path(path)
    text, fmt, _urls = body_text(parsed.message)
    assert "plain choice" in text
    html, html_fmt, _ = body_text(parsed.message, html=True)
    assert html_fmt == "html"
    assert "html choice" in html


def test_base64_and_quoted_printable(tmp_path):
    raw = (
        b"From: a@example.test\nSubject: Enc\nMIME-Version: 1.0\n"
        b"Content-Type: text/plain; charset=utf-8\n"
        b"Content-Transfer-Encoding: base64\n\n"
        + __import__("base64").b64encode(b"base64 body")
        + b"\n"
    )
    parsed = parse_emlx_bytes(f"{len(raw):10d}\n".encode() + raw)
    text, _fmt, _ = body_text(parsed.message)
    assert "base64 body" in text

    qp = (
        b"From: a@example.test\nSubject: Cafe\nMIME-Version: 1.0\n"
        b"Content-Type: text/plain; charset=iso-8859-1\n"
        b"Content-Transfer-Encoding: quoted-printable\n\nCaf=E9\n"
    )
    parsed = parse_emlx_bytes(f"{len(qp):10d}\n".encode() + qp)
    text, _fmt, _ = body_text(parsed.message)
    assert "Caf" in text


def test_partial_cut_part_apple_length(tmp_path):
    message = EmailMessage()
    message["From"] = "a@example.test"
    message.set_content("see photo")
    image = EmailMessage()
    image.set_content(b"", maintype="image", subtype="png")
    image["X-Apple-Content-Length"] = "502878"
    image["Content-Disposition"] = 'attachment; filename="photo.png"'
    message.make_mixed()
    message.attach(image)
    path = tmp_path / "5.partial.emlx"
    write_emlx(path, message.as_bytes(), {"flags": 0})
    parsed = parse_emlx_path(path)
    parts = describe_parts(parsed.message)
    stubs = [part for part in parts if part.is_stub]
    assert stubs
    assert stubs[0].size == 502878
    assert stubs[0].payload == b""


def test_vevent_parse():
    events = parse_vevents(
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nSUMMARY:Meet\nDTSTART:20260901T100000Z\nEND:VEVENT\nEND:VCALENDAR\n"
    )
    assert events[0]["uid"] == "x"
    assert events[0]["summary"] == "Meet"


def test_a_blank_plain_part_gives_way_to_the_html(tmp_path):
    """Mail writes every draft made over an Apple Event with an empty text/plain."""
    message = EmailMessage()
    message["From"] = "a@example.test"
    message.set_content("\n")
    message.add_alternative("<div>Words only here</div>", subtype="html")
    path = tmp_path / "5.emlx"
    write_emlx(path, message.as_bytes(), {})
    text, fmt, _urls = body_text(parse_emlx_path(path).message)
    assert fmt == "text"
    assert text == "Words only here"


def test_text_attachment_is_not_the_message_body():
    from email.message import EmailMessage
    from mailctl.engine.emlx import body_text
    message = EmailMessage()
    message.set_content("Actual message", subtype="html")
    message.add_attachment("Attachment text", subtype="plain", filename="notes.txt")
    assert body_text(message)[0] == "Actual message"


def test_emlx_rejects_impossible_lengths():
    import pytest
    from mailctl.engine.emlx import parse_emlx_bytes
    from mailctl.engine.errors import EngineError
    for value in (b"-1\nSubject: x\n", b"999\nshort"):
        with pytest.raises(EngineError, match="byte-count"):
            parse_emlx_bytes(value)


def _emlx(raw: bytes):
    return parse_emlx_bytes(f"{len(raw):10d}\n".encode() + raw)


def test_mixed_body_keeps_every_inline_text_part():
    """Mail splits text around an inline photo; gateways append a plain footer to HTML."""
    split = _emlx(
        b'Content-Type: multipart/mixed; boundary="M"\n\n'
        b"--M\nContent-Type: text/plain; charset=utf-8\n\nBefore photo.\n"
        b'--M\nContent-Type: image/png\nContent-Disposition: inline; filename="pic.png"\n\nPNG\n'
        b"--M\nContent-Type: text/plain; charset=utf-8\n\nAfter photo: due Friday.\n"
        b"--M--\n"
    )
    assert body_text(split.message)[0] == "Before photo.\n\nAfter photo: due Friday."
    footer = _emlx(
        b'Content-Type: multipart/mixed; boundary="M"\n\n'
        b"--M\nContent-Type: text/html\n\n<p>Approve the budget by Monday.</p>\n"
        b"--M\nContent-Type: text/plain\n\nCONFIDENTIALITY NOTICE\n"
        b"--M--\n"
    )
    text, fmt, _ = body_text(footer.message)
    assert (text, fmt) == ("Approve the budget by Monday.\n\nCONFIDENTIALITY NOTICE", "text")
    html, html_fmt, _ = body_text(footer.message, html=True)
    assert html_fmt == "html"
    assert "<p>Approve the budget by Monday.</p>" in html and "CONFIDENTIALITY NOTICE" in html


def test_an_attached_email_is_one_part_not_the_body():
    parsed = _emlx(
        b'Content-Type: multipart/mixed; boundary="F"\n\n'
        b"--F\nContent-Type: text/html\n\n<p>Outer message.</p>\n"
        b'--F\nContent-Type: message/rfc822\nContent-Disposition: attachment; filename="original.eml"\n\n'
        b"From: alice@example.test\nSubject: Original\n\nInner body.\n"
        b"--F--\n"
    )
    assert body_text(parsed.message)[0] == "Outer message."
    attached = describe_parts(parsed.message)[1]
    assert (attached.part_id, attached.content_type, attached.filename) == ("2", "message/rfc822", "original.eml")
    assert attached.downloaded
    assert attached.payload == b"From: alice@example.test\nSubject: Original\n\nInner body."


def test_an_attached_email_sent_in_base64_comes_back_decoded():
    """Some mailers base64 an attached email; its bytes came back still encoded."""
    inner = b"From: alice@example.test\nSubject: Original\n\nInner body.\n"
    parsed = _emlx(
        b'Content-Type: multipart/mixed; boundary="F"\n\n'
        b"--F\nContent-Type: text/plain\n\nOuter.\n"
        b'--F\nContent-Type: message/rfc822\nContent-Transfer-Encoding: base64\n'
        b'Content-Disposition: attachment; filename="original.eml"\n\n'
        + __import__("base64").encodebytes(inner)
        + b"--F--\n"
    )
    assert describe_parts(parsed.message)[1].payload.strip() == inner.strip()


def test_text_inside_an_attached_multipart_is_not_the_body():
    parsed = _emlx(
        b'Content-Type: multipart/mixed; boundary="F"\n\n'
        b"--F\nContent-Type: text/plain\n\nOuter text\n"
        b'--F\nContent-Type: multipart/alternative; boundary="G"\n'
        b'Content-Disposition: attachment; filename="attached.mime"\n\n'
        b"--G\nContent-Type: text/plain\n\nAttached text\n--G--\n"
        b"--F--\n"
    )
    assert body_text(parsed.message)[0].strip() == "Outer text"


def test_charset_labels_decode_the_way_mail_reads_them():
    def body(charset: str, payload: bytes) -> str:
        raw = f"Content-Type: text/plain; charset={charset}\nContent-Transfer-Encoding: base64\n\n".encode()
        return body_text(_emlx(raw + __import__("base64").b64encode(payload) + b"\n").message)[0]

    assert body("iso-8859-1", "“Smart” €50 — dash".encode("cp1252")) == "“Smart” €50 — dash"
    assert body("x-mac-roman", "Café — “hi”".encode("mac_roman")) == "Café — “hi”"
    assert body("windows-31j", "①②こんにちは".encode("cp932")) == "①②こんにちは"
    assert body("gb2312", "汉字镕€".encode("gb18030")) == "汉字镕€"


def test_links_keep_whole_urls_and_html_text_keeps_words_apart():
    parsed = _emlx(
        b"Content-Type: text/html; charset=utf-8\n\n"
        b"<html><head><title>Invoice</title></head><body>"
        b"<table><tr><th>Item</th><th>Amount</th></tr><tr><td>Hosting</td><td>$29.00</td></tr></table>"
        b"<h2>Next Steps</h2>Pay at "
        b'<a href="https://en.wikipedia.org/wiki/Apple_(company)">Apple</a> <a href="#">Top</a> '
        b'<a href="javascript:void(0)">JS</a> <a href="   ">Blank</a> '
        b'<a href=" https://example.test/pay ">Pay</a> <a href="mailto:billing@example.test">Mail</a> '
        b"or see (https://example.test/faq_(billing)).</body></html>\n"
    )
    text = body_text(parsed.message)[0]
    assert text.splitlines()[:5] == ["Invoice", "", "Item Amount", "", "Hosting $29.00"]
    assert "Next Steps\nPay at" in text
    assert extract_urls(parsed.message) == [
        "https://en.wikipedia.org/wiki/Apple_(company)",
        "https://example.test/pay",
        "mailto:billing@example.test",
        "https://example.test/faq_(billing)",
    ]


# --- Hostile message text -------------------------

import time

import pytest

from mailctl.engine.emlx import TEXT_PART_MAX_BYTES, _trim_text_url, decode_payload


def test_a_url_followed_by_200_kb_of_brackets_is_trimmed_in_linear_time():
    started = time.perf_counter()
    assert _trim_text_url("http://x/" + ")" * 200_000) == "http://x/"
    assert time.perf_counter() - started < 1
    assert _trim_text_url("https://en.wikipedia.org/wiki/Apple_(company)).") == "https://en.wikipedia.org/wiki/Apple_(company)"


@pytest.mark.parametrize("charset", ["undefined", "idna", "punycode", "unicode_escape", "raw-unicode-escape", "base64", "rot13", "no-such-charset", "\x00"])
def test_a_charset_that_is_not_a_mail_text_codec_reads_as_utf8(charset):
    assert decode_payload("café \\N{x} -abc".encode(), charset) == "café \\N{x} -abc"


@pytest.mark.parametrize("before", ["I" * 100, "İ" * 100, "İ" * 5 + "x" * 200])
def test_a_snippet_shows_the_match_after_letters_that_grow_in_lowercase(before):
    """İ becomes two characters in lowercase, which used to push the excerpt past the match."""
    text = f"{before} Invoice {'x' * 200}"
    start = text.index("Invoice")
    assert snippet(text, ["invoice"]) == f"…{text[start - 80:start + 80]}…"
    assert snippet("İstanbul", ["i̇stanbul"]) == "İstanbul"


def test_mail_charsets_still_decode():
    assert decode_payload("café".encode("iso-8859-1"), "ISO-8859-1") == "café"
    assert decode_payload("日本".encode("shift_jis"), "shift_jis") == "日本"
    assert decode_payload(b"+AGEAYQ-", "utf-7") == "aa"


def test_a_text_part_is_decoded_up_to_its_cap():
    assert len(decode_payload(b"a" * (TEXT_PART_MAX_BYTES + 10), "utf-8")) == TEXT_PART_MAX_BYTES


def test_a_header_of_nested_comments_is_kept_as_text():
    raw = (
        b"From: a@example.test\nContent-Type: text/plain\n"
        b"Content-Disposition: inline; filename=x " + b"(" * 3000 + b"\n\nwidget\n"
    )
    parsed = parse_emlx_bytes(b"%10d\n" % len(raw) + raw)
    body_text(parsed.message)  # Raised RecursionError.
    assert parsed.header_map()["Content-Disposition"].endswith("(" * 10)
    part = describe_parts(parsed.message)[0]
    assert part.content_type == "text/plain" and part.payload == b"widget\n"
    assert parsed.raw_headers().startswith("From: a@example.test")
