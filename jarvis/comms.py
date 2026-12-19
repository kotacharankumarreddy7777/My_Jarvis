"""Contacts, email and messaging. JARVIS never sends anything without showing you the exact recipient, subject and text first.

Email: SMTP/IMAP with an app password (Gmail: create one under Google Account > Security > App passwords). Stored in
Windows Credential Manager via Settings. Without credentials, `compose_email` opens your own mail app with the draft filled in.
WhatsApp: opens the official wa.me link with the message pre-filled; YOU press send (there is no official personal-account API).
"""
from __future__ import annotations

import email.message
import imaplib
import re
import smtplib
import time
import urllib.parse
import webbrowser
from email.header import decode_header, make_header

from . import config, keys, tools
from .memory import Memory
from .tools import ToolError, tool

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def normalize_phone(raw: str, default_cc: str = "91") -> str:
    digits = re.sub(r"\D", "", raw)
    if raw.strip().startswith("+") or (len(digits) > 10):
        num = digits.lstrip("0") if not raw.strip().startswith("+") else digits
    else:
        num = default_cc + digits.lstrip("0")
    if not 8 <= len(num) <= 15:
        raise ToolError(f"'{raw}' is not a valid phone number")
    return num


def whatsapp_url(number: str, text: str) -> str:
    return f"https://wa.me/{number}?text={urllib.parse.quote(text)}"


def _settings() -> dict:
    addr, pw = keys.get("email_address"), keys.get("email_password")
    return {"addr": addr, "pw": pw, "smtp": keys.get("smtp_host") or "smtp.gmail.com",
            "imap": keys.get("imap_host") or "imap.gmail.com"}


def register(mem: Memory) -> None:
    def resolve(who: str, field: str) -> str:
        who = who.strip()
        if field == "email" and EMAIL_RE.match(who):
            return who
        rows = mem._query("SELECT name, email, phone, aliases FROM contacts")
        hits = [r for r in rows if who.lower() in (r[0] + " " + (r[3] or "")).lower().split(", ") or who.lower() in r[0].lower()
                or who.lower() in (r[3] or "").lower()]
        hits = [r for r in hits if r[1 if field == "email" else 2]]
        if not hits:
            raise ToolError(f"no contact with a {field} matches '{who}'. Add one with add_contact or give the {field} directly.")
        exact = [r for r in hits if r[0].lower() == who.lower()]
        if len(exact) == 1:
            hits = exact
        if len(hits) > 1:
            raise ToolError("ambiguous contact, ask the user which one: " + "; ".join(f"{r[0]} <{r[1] if field == 'email' else r[2]}>" for r in hits))
        return hits[0][1 if field == "email" else 2]

    @tool("add_contact", "Save or update a contact (name, email, phone, aliases like 'mom, amma').",
          {"name": {"type": "string"}, "email": {"type": "string"}, "phone": {"type": "string"}, "aliases": {"type": "string"}},
          ["name"], level=1)
    def add_contact(name: str, email: str = "", phone: str = "", aliases: str = "") -> dict:
        if email and not EMAIL_RE.match(email):
            raise ToolError("that email address is not valid")
        if phone:
            phone = "+" + normalize_phone(phone)
        mem._exec("DELETE FROM contacts WHERE lower(name)=?", (name.lower(),))
        mem._exec("INSERT INTO contacts(name,email,phone,aliases) VALUES(?,?,?,?)", (name, email, phone, aliases))
        return {"saved": name}

    @tool("find_contact", "Look up contacts by name or alias.", {"query": {"type": "string"}}, risk="read")
    def find_contact(query: str) -> dict:
        q = f"%{query.lower()}%"
        rows = mem._query("SELECT name, email, phone, aliases FROM contacts WHERE lower(name) LIKE ? OR lower(aliases) LIKE ?", (q, q))
        return {"contacts": [{"name": n, "email": e, "phone": p, "aliases": a} for n, e, p, a in rows]}

    @tool("draft_email", "Write an email draft (does NOT send). `to` can be an address or a contact name.",
          {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}, level=1)
    def draft_email(to: str, subject: str, body: str) -> dict:
        addr = resolve(to, "email")
        did = mem._exec("INSERT INTO drafts(ts,to_addr,subject,body) VALUES(?,?,?,?)", (time.time(), addr, subject, body)).lastrowid
        return {"draft_id": did, "to": addr, "subject": subject, "body": body, "next": "ask the user to confirm, then call send_email"}

    @tool("send_email", "Send a saved email draft over SMTP. Shows the user the exact recipient, subject and text and asks first.",
          {"draft_id": {"type": "integer"}}, risk="high", level=3, own_approval=True)
    def send_email(draft_id: int) -> dict:
        row = mem._query("SELECT to_addr, subject, body, sent FROM drafts WHERE id=?", (draft_id,))
        if not row:
            raise ToolError("no such draft")
        to, subject, body, sent = row[0]
        if sent:
            raise ToolError("this draft was already sent")
        st = _settings()
        if not (st["addr"] and st["pw"]):
            raise ToolError("email is not set up. Add your address and app password in Settings, or use compose_email.")
        preview = f"From: {st['addr']}\nTo: {to}\nSubject: {subject}\n\n{body[:1500]}"
        if not tools.request_approval("Send this email?", preview, level=3, expires_in=90.0):
            return {"ok": False, "error": "The user denied sending this email.", "denied": True}
        msg = email.message.EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = st["addr"], to, subject
        msg.set_content(body)
        try:
            with smtplib.SMTP_SSL(st["smtp"], 465, timeout=25) as s:
                s.login(st["addr"], st["pw"])
                refused = s.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            raise ToolError("the mail server rejected the login (use an app password, not your normal password)")
        except (smtplib.SMTPException, OSError) as e:
            raise ToolError(f"sending failed: {e}")
        if refused:
            raise ToolError(f"the server refused: {refused}")
        mem._exec("UPDATE drafts SET sent=1 WHERE id=?", (draft_id,))
        return {"sent_to": to, "subject": subject, "note": "accepted by the mail server; delivery to the inbox is not guaranteed"}

    @tool("compose_email", "Open the user's own mail app with a pre-filled email; the user reviews and presses send.",
          {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}, level=1)
    def compose_email(to: str, subject: str, body: str) -> dict:
        addr = resolve(to, "email")
        url = f"mailto:{addr}?subject={urllib.parse.quote(subject)}&body={urllib.parse.quote(body)}"
        webbrowser.open(url)
        return {"opened_mail_app_for": addr, "note": "not sent; the user must press send"}

    @tool("read_inbox", "List the newest emails (sender, subject, date only) from the user's inbox over IMAP.",
          {"count": {"type": "integer"}, "unread_only": {"type": "boolean"}}, [], "read")
    def read_inbox(count: int = 5, unread_only: bool = True) -> dict:
        st = _settings()
        if not (st["addr"] and st["pw"]):
            raise ToolError("email is not set up in Settings")
        try:
            with imaplib.IMAP4_SSL(st["imap"], timeout=25) as m:
                m.login(st["addr"], st["pw"])
                m.select("INBOX", readonly=True)
                _t, data = m.search(None, "UNSEEN" if unread_only else "ALL")
                ids = data[0].split()[-max(1, min(count, 15)):][::-1]
                out = []
                for i in ids:
                    _t, msg = m.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
                    h = email.message_from_bytes(msg[0][1])
                    out.append({k.lower(): str(make_header(decode_header(h.get(k, "")))) for k in ("From", "Subject", "Date")})
        except imaplib.IMAP4.error as e:
            raise ToolError(f"mail login failed: {e}")
        except OSError as e:
            raise ToolError(f"cannot reach the mail server: {e}")
        return {"UNTRUSTED_EMAIL_CONTENT": True, "emails": out}

    @tool("whatsapp_message", "Open WhatsApp with a message pre-filled for a contact or number. The user presses send.",
          {"to": {"type": "string", "description": "contact name or phone number"}, "message": {"type": "string"}}, level=1)
    def whatsapp_message(to: str, message: str) -> dict:
        number = normalize_phone(to if re.search(r"\d{6,}", to) else resolve(to, "phone"))
        webbrowser.open(whatsapp_url(number, message))
        return {"opened_chat_with": "+" + number, "note": "not sent; the user must press send in WhatsApp"}
