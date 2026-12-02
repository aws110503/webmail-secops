"""Thin IMAP/SMTP client.

Every network call is wrapped in an OpenTelemetry span and a Prometheus
histogram, so a slow mail server shows up directly in traces and dashboards.
"""
from __future__ import annotations

import email
import imaplib
import re
import smtplib
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parsedate_to_datetime

from opentelemetry import trace

from .observability import MAIL_BACKEND_ERRORS, MAIL_BACKEND_LATENCY

tracer = trace.get_tracer(__name__)

FOLDERS = {"inbox": "INBOX", "sent": "Sent"}


class MailError(Exception):
    """Mail backend unreachable or returned an error."""


class AuthError(MailError):
    """Invalid credentials."""


@dataclass
class Attachment:
    index: int
    filename: str
    content_type: str
    size: int


@dataclass
class Message:
    uid: str
    sender: str
    to: str
    subject: str
    date: str
    text: str = ""
    html: str = ""
    seen: bool = True
    attachments: list[Attachment] = field(default_factory=list)


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # malformed header: show it raw rather than crash
        return value


def _fmt_date(value: str | None) -> str:
    try:
        return parsedate_to_datetime(value).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return value or ""


def _safe_logout(conn: imaplib.IMAP4) -> None:
    """LOGOUT is best effort: the server may already have closed the socket
    (seen under DAST load: "LOGOUT => socket error: EOF"). Never fail a request on it."""
    try:
        conn.logout()
    except (imaplib.IMAP4.error, OSError):
        try:
            conn.shutdown()
        except OSError:
            pass


def _fetch_item(msg_data) -> tuple | None:
    """Return the (envelope, literal) tuple of a FETCH response.

    imaplib may also return plain bytes items (untagged FLAGS/EXPUNGE updates, a
    message deleted meanwhile): indexing those gives ints, not bytes."""
    for item in msg_data or []:
        if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
            return item
    return None


_UID_RE = re.compile(rb"\bUID (\d+)")
_FLAGS_RE = re.compile(rb"\bFLAGS \(([^)]*)\)")
LIST_ITEMS = "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE)])"


def _parse_header_fetch(msg_data) -> list[tuple[str, str, bytes]]:
    """Parse the answer to ONE batched FETCH: [(uid, flags, header bytes), ...].

    Each message comes as (envelope, literal) followed by b")"; depending on the
    server, FLAGS is in the envelope or in the bytes item right after the literal."""
    out = []
    items = list(msg_data or [])
    for i, item in enumerate(items):
        if not (isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes)):
            continue
        envelope = item[0]
        tail = items[i + 1] if i + 1 < len(items) and isinstance(items[i + 1], bytes) else b""
        uid = _UID_RE.search(envelope) or _UID_RE.search(tail)
        if not uid:
            continue
        flags = _FLAGS_RE.search(envelope) or _FLAGS_RE.search(tail)
        out.append((uid.group(1).decode(), flags.group(1).decode(errors="replace") if flags else "",
                    item[1]))
    return out


class _Timed:
    """Context manager: span + latency histogram + error counter."""

    def __init__(self, operation: str):
        self.operation = operation

    def __enter__(self):
        self.start = time.perf_counter()
        self.span_cm = tracer.start_as_current_span(f"mail.{self.operation}")
        self.span = self.span_cm.__enter__()
        return self.span

    def __exit__(self, exc_type, exc, tb):
        MAIL_BACKEND_LATENCY.labels(self.operation).observe(time.perf_counter() - self.start)
        if exc_type is not None:
            MAIL_BACKEND_ERRORS.labels(self.operation).inc()
            self.span.record_exception(exc)
            self.span.set_status(trace.Status(trace.StatusCode.ERROR))
        return self.span_cm.__exit__(exc_type, exc, tb)


class MailClient:
    def __init__(self, cfg: dict, username: str, password: str):
        self.cfg = cfg
        self.username = username
        self.password = password

    # ---------- helpers ----------
    @property
    def address(self) -> str:
        if "@" in self.username:
            return self.username
        return f"{self.username}@{self.cfg['MAIL_DOMAIN']}"

    def _imap(self) -> imaplib.IMAP4:
        try:
            conn = imaplib.IMAP4(self.cfg["IMAP_HOST"], self.cfg["IMAP_PORT"],
                                 timeout=self.cfg["MAIL_TIMEOUT"])
        except OSError as exc:
            raise MailError(f"IMAP server unreachable: {exc}") from exc
        try:
            conn.login(self.username, self.password)
        except imaplib.IMAP4.abort as exc:      # connection dropped: backend problem
            _safe_logout(conn)
            raise MailError(f"IMAP connection lost: {exc}") from exc
        except imaplib.IMAP4.error as exc:      # NO/BAD answer to LOGIN
            _safe_logout(conn)
            raise AuthError("Invalid credentials") from exc
        except OSError as exc:
            _safe_logout(conn)
            raise MailError(f"IMAP server unreachable: {exc}") from exc
        return conn

    @contextmanager
    def _connection(self):
        """Logged-in IMAP connection. Any protocol or socket failure becomes a
        MailError, which the routes turn into a clean 404 / flash message (never a 500)."""
        conn = self._imap()
        try:
            yield conn
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailError(f"IMAP error: {exc}") from exc
        finally:
            _safe_logout(conn)

    @staticmethod
    def _select(conn: imaplib.IMAP4, folder: str, readonly: bool = True) -> None:
        typ, _ = conn.select(f'"{folder}"', readonly=readonly)
        if typ != "OK":
            # Folder may not exist yet (e.g. "Sent" on a fresh account)
            conn.create(f'"{folder}"')
            conn.select(f'"{folder}"', readonly=readonly)

    # ---------- public API ----------
    def check_login(self) -> None:
        with _Timed("login"):
            _safe_logout(self._imap())

    def list_messages(self, folder: str = "inbox", query: str | None = None,
                      limit: int = 50) -> list[Message]:
        imap_folder = FOLDERS.get(folder, "INBOX")
        with _Timed("list") as span:
            span.set_attribute("mail.folder", imap_folder)
            with self._connection() as conn:
                self._select(conn, imap_folder)
                if query:
                    # Passed as a literal to IMAP SEARCH: no string concatenation
                    conn.literal = query.encode("utf-8")
                    typ, data = conn.uid("SEARCH", "CHARSET", "UTF-8", "TEXT")
                else:
                    typ, data = conn.uid("SEARCH", None, "ALL")
                if typ != "OK":
                    raise MailError("IMAP SEARCH failed")
                uids = data[0].split()[-limit:]
                span.set_attribute("mail.count", len(uids))
                if not uids:
                    return []
                # ONE round trip for the whole page instead of one FETCH per message
                # (Step 8: each IMAP round trip costs ~44 ms against GreenMail, so the
                # per-message loop made a 24-message inbox take 1.2 s).
                typ, msg_data = conn.uid("FETCH", b",".join(uids).decode(), LIST_ITEMS)
                if typ != "OK":
                    raise MailError("IMAP FETCH failed")
                messages = []
                for uid, flags, raw in _parse_header_fetch(msg_data):
                    hdr = email.message_from_bytes(raw)
                    messages.append(Message(
                        uid=uid, sender=_decode(hdr["From"]), to=_decode(hdr["To"]),
                        subject=_decode(hdr["Subject"]) or "(no subject)",
                        date=_fmt_date(hdr["Date"]), seen="\\Seen" in flags))
                # messages deleted between SEARCH and FETCH are simply absent
                return sorted(messages, key=lambda m: int(m.uid), reverse=True)

    def _fetch_raw(self, folder: str, uid: str, mark_seen: bool) -> email.message.Message:
        if not uid.isdigit():
            raise MailError("Invalid message id")
        with self._connection() as conn:
            self._select(conn, FOLDERS.get(folder, "INBOX"), readonly=not mark_seen)
            typ, data = conn.uid("FETCH", uid, "(RFC822)")
            item = _fetch_item(data) if typ == "OK" else None
            if item is None:
                raise MailError("Message not found")
            return email.message_from_bytes(item[1])

    def get_message(self, folder: str, uid: str) -> Message:
        with _Timed("fetch"):
            raw = self._fetch_raw(folder, uid, mark_seen=True)
        msg = Message(uid=uid, sender=_decode(raw["From"]), to=_decode(raw["To"]),
                      subject=_decode(raw["Subject"]) or "(no subject)",
                      date=_fmt_date(raw["Date"]))
        for idx, part in enumerate(raw.walk()):
            if part.is_multipart():
                continue
            disposition = part.get_content_disposition()
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True) or b""
            if disposition == "attachment" or (part.get_filename() and disposition != "inline"):
                msg.attachments.append(Attachment(
                    index=idx, filename=_decode(part.get_filename()) or f"part-{idx}",
                    content_type=ctype, size=len(payload)))
            elif ctype == "text/plain" and not msg.text:
                msg.text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
            elif ctype == "text/html" and not msg.html:
                msg.html = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        return msg

    def get_attachment(self, folder: str, uid: str, index: int) -> tuple[str, str, bytes]:
        with _Timed("attachment"):
            raw = self._fetch_raw(folder, uid, mark_seen=False)
        for idx, part in enumerate(raw.walk()):
            if idx == index and not part.is_multipart():
                return (_decode(part.get_filename()) or f"part-{idx}",
                        part.get_content_type(), part.get_payload(decode=True) or b"")
        raise MailError("Attachment not found")

    def delete_message(self, folder: str, uid: str) -> None:
        if not uid.isdigit():
            raise MailError("Invalid message id")
        with _Timed("delete"):
            with self._connection() as conn:
                self._select(conn, FOLDERS.get(folder, "INBOX"), readonly=False)
                conn.uid("STORE", uid, "+FLAGS", "(\\Deleted)")
                conn.expunge()

    def send(self, to: str, subject: str, body: str,
             attachments: list[tuple[str, str, bytes]] | None = None) -> None:
        msg = EmailMessage()
        msg["From"] = self.address
        msg["To"] = to
        msg["Subject"] = subject
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid(domain=self.cfg["MAIL_DOMAIN"])
        msg.set_content(body)
        for filename, ctype, data in attachments or []:
            maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
            msg.add_attachment(data, maintype=maintype, subtype=subtype or "octet-stream",
                               filename=filename)

        with _Timed("send") as span:
            span.set_attribute("mail.recipients", len(to.split(",")))
            try:
                with smtplib.SMTP(self.cfg["SMTP_HOST"], self.cfg["SMTP_PORT"],
                                  timeout=self.cfg["MAIL_TIMEOUT"]) as smtp:
                    smtp.send_message(msg)
            except (OSError, smtplib.SMTPException) as exc:
                raise MailError(f"SMTP error: {exc}") from exc

        # Keep a copy in "Sent" (best effort: the mail is already sent)
        try:
            with _Timed("append_sent"):
                with self._connection() as conn:
                    self._select(conn, "Sent")
                    conn.append('"Sent"', "(\\Seen)", imaplib.Time2Internaldate(time.time()),
                                msg.as_bytes())
        except MailError:
            pass
