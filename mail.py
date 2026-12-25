"""Gmail SMTP and read-only IMAP for the mobile mail page."""
import imaplib
import json
import re
import smtplib
import ssl
from contextlib import suppress
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, make_msgid
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

TIMEOUT = 8
MAX_MAIL_BYTES = 1_048_576
TLS = ssl.create_default_context()
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
}


class InputError(ValueError):
    pass


class LoginError(Exception):
    pass


class TextFromHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = set()

    def handle_starttag(self, tag, attrs):
        if tag in {"head", "style", "script", "template"}:
            self.hidden.add(tag)
        if tag in {"br", "p", "div", "li", "tr"} and not self.hidden:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        self.hidden.discard(tag)
        if tag in {"p", "div", "li", "tr"} and not self.hidden:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def field(data, name, maximum):
    value = data.get(name, "")
    if not isinstance(value, str) or len(value) > maximum or "\x00" in value:
        raise InputError("Проверьте длину и формат полей.")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise InputError("Одно из полей содержит недопустимый символ.") from exc
    return value


def address(value):
    value = value.strip()
    if not re.fullmatch(r"[!-~]{3,254}", value):
        raise InputError("Введите один корректный адрес электронной почты.")
    try:
        parsed = Address(addr_spec=value)
    except ValueError as exc:
        raise InputError("Введите один корректный адрес электронной почты.") from exc
    if not parsed.username or "." not in parsed.domain or parsed.addr_spec != value:
        raise InputError("Введите один корректный адрес электронной почты.")
    return value


def extract_message(raw, partial):
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    part = msg.get_body(preferencelist=("plain", "html"))
    body = ""
    if part is not None:
        try:
            body = part.get_content(errors="replace")
        except (UnicodeError, LookupError):
            body = (part.get_payload(decode=True) or b"").decode("utf-8", "replace")
        if part.get_content_type() == "text/html":
            parser = TextFromHTML()
            parser.feed(body)
            parser.close()
            body = "".join(parser.parts)
    body = body.strip()
    if partial or len(body) > 20_000:
        body = body[:20_000].rstrip() + ("\n\n" if body else "") + "[Показан доступный фрагмент]"
    return {
        "from": str(msg.get("From", ""))[:1000],
        "subject": str(msg.get("Subject", ""))[:1000],
        "date": str(msg.get("Date", ""))[:100],
        "body": body or "В письме нет доступного текста.",
    }


def latest(user, password):
    server = imaplib.IMAP4_SSL("imap.gmail.com", 993, ssl_context=TLS, timeout=TIMEOUT)
    try:
        try:
            server.login(user, password)
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error as exc:
            raise LoginError from exc
        status, counts = server.select("INBOX", readonly=True)
        if status != "OK":
            raise OSError("INBOX unavailable")
        if counts == [b"0"]:
            return None
        status, parts = server.fetch("*", f"(BODY.PEEK[]<0.{MAX_MAIL_BYTES}>)")
        if status != "OK":
            raise OSError("Unable to fetch message")
        raw = next((part[1] for part in parts if isinstance(part, tuple)), None)
        if raw is None:
            raise OSError("Message unavailable")
        return extract_message(raw, len(raw) >= MAX_MAIL_BYTES)
    finally:
        with suppress(imaplib.IMAP4.error, OSError):
            server.logout()


def send(user, password, recipient, subject, body):
    message = EmailMessage()
    message["From"] = user
    message["To"] = recipient
    message["Subject"] = subject
    message["Date"] = formatdate()
    message["Message-ID"] = make_msgid(domain="gmail.com")
    message.set_content(body)
    server = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=TLS, timeout=TIMEOUT)
    try:
        server.login(user, password)
        server.send_message(message, from_addr=user, to_addrs=[recipient])
    finally:
        server.close()


class handler(BaseHTTPRequestHandler):
    def respond(self, status, content, content_type):
        self.send_response(status)
        for key, value in SECURITY_HEADERS.items():
            self.send_header(key, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def json(self, status, **data):
        content = json.dumps(data, ensure_ascii=False).encode("utf-8", "replace")
        self.respond(status, content, "application/json; charset=utf-8")

    def do_POST(self):
        if urlsplit(self.path).path != "/api/mail":
            return self.json(404, error="Страница не найдена.")
        if self.headers.get("Sec-Fetch-Site") not in {None, "same-origin"}:
            return self.json(403, error="Откройте само приложение.")
        if self.headers.get("X-Mail-Request") != "1":
            return self.json(403, error="Запрос отклонён.")
        if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self.json(415, error="Ожидается запрос JSON.")

        action = None
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 100_000:
                return self.json(413, error="Запрос слишком большой или пустой.")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise InputError("Заполните поля приложения.")
            action = field(data, "action", 10)
            user = address(field(data, "user", 254)).lower()
            if user.rsplit("@", 1)[1] not in {"gmail.com", "googlemail.com"}:
                raise InputError("Введите личный адрес Gmail.")
            password = "".join(field(data, "password", 32).split())
            if not re.fullmatch(r"[A-Za-z0-9]{16}", password):
                raise InputError("Введите 16-символьный пароль приложения Google.")

            if action == "latest":
                return self.json(200, message=latest(user, password))
            if action == "send":
                recipient = address(field(data, "to", 254))
                subject = field(data, "subject", 200).strip()
                body = field(data, "body", 12_000)
                if "\r" in subject or "\n" in subject or not body.strip():
                    raise InputError("Введите текст письма и проверьте тему.")
                send(user, password, recipient, subject, body)
                return self.json(200, sent=True)
            raise InputError("Неизвестное действие.")
        except InputError as exc:
            self.json(400, error=str(exc))
        except (ValueError, RecursionError):
            self.json(400, error="Некорректный запрос.")
        except (LoginError, smtplib.SMTPAuthenticationError):
            self.json(401, error="Gmail отклонил вход. Проверьте адрес и пароль приложения.")
        except smtplib.SMTPRecipientsRefused:
            self.json(422, error="Gmail отклонил адрес получателя. Проверьте его.")
        except (OSError, imaplib.IMAP4.error, smtplib.SMTPException):
            message = "Не удалось получить письмо. Попробуйте обновить входящие."
            if action == "send":
                message = "Нет подтверждения отправки. Проверьте «Отправленные» в Gmail перед повтором."
            self.json(502, error=message)

    def log_request(self, code="-", size="-"):
        # The local app does not log mail requests or credentials.
        pass


class LocalHandler(handler):
    def do_GET(self):
        assets = {
            "/": ("index.html", "text/html"),
            "/style.css": ("style.css", "text/css"),
            "/app.js": ("app.js", "text/javascript"),
        }
        asset = assets.get(urlsplit(self.path).path)
        if asset is None:
            return self.json(404, error="Страница не найдена.")
        filename, mime = asset
        source = Path(__file__).resolve().parents[1] / "public" / filename
        self.respond(200, source.read_bytes(), mime + "; charset=utf-8")


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8765), LocalHandler) as server:
        print("Gmail Mini — http://127.0.0.1:8765", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
