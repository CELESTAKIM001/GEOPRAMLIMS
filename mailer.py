"""GEOPRAM LIMS - email (Gmail SMTP). Uploaded documents travel by email only."""
import html
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from flask import current_app, render_template

from core import cfg, is_prod

ALLOWED_UPLOADS = {
    "pdf": "application/pdf", "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "zip": "application/zip",
    "csv": "text/csv", "txt": "text/plain",
}


def read_upload(file_storage):
    """Validate an uploaded file. Returns (filename, bytes, mimetype) or raises ValueError."""
    if not file_storage or not file_storage.filename:
        raise ValueError("Choose a file to upload.")
    name = re.sub(r"[^\w.\- ]", "_", file_storage.filename)[-120:]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED_UPLOADS:
        raise ValueError("Allowed files: " + ", ".join(sorted(ALLOWED_UPLOADS)) + ".")
    data = file_storage.read()
    limit = cfg("MAX_UPLOAD_MB")
    if len(data) > limit * 1024 * 1024:
        raise ValueError(f"The file is {len(data) / 1048576:.1f} MB. The limit is {limit:g} MB; please compress it.")
    if not data:
        raise ValueError("The file is empty.")
    return name, data, ALLOWED_UPLOADS[ext]


def _plain(html_body):
    t = re.sub(r"(?is)<(style|script).*?</\1>", "", html_body)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</tr>|</h\d>", "\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    return re.sub(r"\n\s*\n+", "\n\n", t).strip()


def send_email(to, subject, template, attachments=None, cc=None, reply_to=None, **ctx):
    """Render templates/email/<template>.html and send. Returns (ok, error)."""
    to_list = [t for t in ([to] if isinstance(to, str) else to) if t]
    cc_list = [c for c in (cc or []) if c and c not in to_list]
    if not to_list:
        return False, "No recipient."
    ctx.setdefault("base_url", cfg("PUBLIC_BASE_URL"))
    ctx.setdefault("email", to_list[0])
    ctx.setdefault("contact_email", cfg("CONTACT_EMAIL"))
    body = render_template(f"email/{template}.html", subject=subject, **ctx)

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr(("GEOPRAM LIMS", cfg("SMTP_FROM") or "no-reply@localhost"))
    msg["To"] = ", ".join(to_list)
    if cc_list:
        msg["Cc"] = ", ".join(cc_list)
    if reply_to:
        msg["Reply-To"] = reply_to
    msg["Message-ID"] = make_msgid(domain="geopram-lims")
    msg.set_content(_plain(body))
    msg.add_alternative(body, subtype="html")
    for fname, data, mime in attachments or []:
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=fname)

    if not (cfg("SMTP_HOST") and cfg("SMTP_USERNAME") and cfg("SMTP_PASSWORD")):
        if is_prod():
            current_app.logger.error("SMTP is not configured; email not sent: %s", subject)
            return False, "Email is not configured on the server."
        # Development: keep the message so it can be inspected (and tested).
        current_app.config.setdefault("OUTBOX", []).append(
            {"to": to_list, "cc": cc_list, "subject": subject, "html": body,
             "attachments": [a[0] for a in attachments or []]})
        current_app.logger.warning("DEV EMAIL to %s: %s", to_list, subject)
        return True, None
    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(cfg("SMTP_HOST"), cfg("SMTP_PORT"), timeout=20) as s:
            s.starttls(context=context)
            s.login(cfg("SMTP_USERNAME"), cfg("SMTP_PASSWORD"))
            s.send_message(msg)
        return True, None
    except Exception as e:  # noqa: BLE001
        current_app.logger.exception("Email failed")
        return False, f"Email could not be sent ({e.__class__.__name__})."
