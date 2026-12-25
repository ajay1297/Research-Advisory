#!/usr/bin/env python3
"""
send_telegram.py — deliver a finished report PDF to Telegram as the last action of
Step 3 (Memorize), after verify_report.py has passed and the PDF is confirmed on disk.

Credentials (TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID) are never stored in this plugin
directory — they live in ~/.report-generator/telegram.env, loaded at runtime. If that
file is missing, this script fails loudly rather than silently skipping delivery, so a
missing config is never mistaken for "the report wasn't ready."

Every attempt is recorded in ~/.report-generator/telegram_sent.json by the PDF's content
hash. A PDF that was already delivered, or whose last attempt ended without a clear answer
(it may have arrived), is refused unless --resend is given.

Usage:
  python3 send_telegram.py <path/to/Company_Name_report.pdf> [--caption "text"] [--resend]

Exit codes: 0 on confirmed delivery (Telegram API returned ok:true), 1 on any failure
(missing file, missing/invalid credentials, network/API error) — printed to stderr.
"""
import argparse
import hashlib
import json
import mimetypes
import os
import socket
import sys
import urllib.error
import urllib.request
import uuid
from datetime import datetime

ENV_PATH = os.path.expanduser("~/.report-generator/telegram.env")
LOG_PATH = os.path.expanduser("~/.report-generator/telegram_sent.json")


def file_hash(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load_log():
    if not os.path.exists(LOG_PATH):
        return {}
    with open(LOG_PATH, encoding="utf-8") as f:
        return json.load(f)


def record(pdf_path, digest, status):
    """status: "sending" (outcome unknown), "delivered", or None to forget the attempt."""
    log = load_log()
    log.pop(digest, None)
    if status:
        log[digest] = {"file": os.path.basename(pdf_path), "status": status,
                       "at": datetime.now().isoformat(timespec="seconds")}
    tmp = LOG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=2, ensure_ascii=False)
    os.replace(tmp, LOG_PATH)


def was_delivered(pdf_path):
    return load_log().get(file_hash(pdf_path), {}).get("status") == "delivered"


def load_env(path):
    values = {}
    if not os.path.exists(path):
        return values
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            values[key.strip()] = val.strip()
    return values


def build_multipart(fields, file_field, file_path):
    boundary = uuid.uuid4().hex
    parts = []
    for name, value in fields.items():
        parts.append(f"--{boundary}\r\n".encode())
        parts.append(f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode())
        parts.append(f"{value}\r\n".encode())

    filename = os.path.basename(file_path)
    ctype = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    parts.append(f"--{boundary}\r\n".encode())
    parts.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'.encode()
    )
    parts.append(f"Content-Type: {ctype}\r\n\r\n".encode())
    with open(file_path, "rb") as f:
        parts.append(f.read())
    parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())

    body = b"".join(parts)
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    return body, headers


def send_document(pdf_path, caption=None, resend=False):
    # A quoted "~/..." argument reaches us unexpanded by the shell.
    pdf_path = os.path.expanduser(pdf_path)
    if not os.path.isfile(pdf_path):
        raise SystemExit(f"send_telegram: file not found: {pdf_path}")

    env = {**load_env(ENV_PATH), **os.environ}
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = env.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise SystemExit(
            f"send_telegram: TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID not set — "
            f"expected in {ENV_PATH} or the environment"
        )

    digest = file_hash(pdf_path)
    earlier = load_log().get(digest)
    if earlier and not resend:
        what = ("was already delivered" if earlier["status"] == "delivered" else
                "may already have been delivered (that attempt never got an answer); check the chat")
        raise SystemExit(f"send_telegram: NOT SENT: this exact PDF {what}, {earlier['at']}. "
                         f"Use --resend only if the user wants it again.")

    fields = {"chat_id": chat_id}
    if caption:
        fields["caption"] = caption[:1024]  # Telegram caption limit

    body, headers = build_multipart(fields, "document", pdf_path)
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")

    # Written before sending, so a crash or lost connection can't lead to a silent second copy.
    record(pdf_path, digest, "sending")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            result = resp.read().decode()
    except urllib.error.HTTPError as e:
        if e.code < 500:  # refused outright, so nothing was delivered
            record(pdf_path, digest, None)
        raise SystemExit(f"send_telegram: HTTP {e.code} — {e.read().decode()}")
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.gaierror, ConnectionRefusedError)):  # never connected
            record(pdf_path, digest, None)
        raise SystemExit(f"send_telegram: network error — {e.reason}")
    except OSError as e:
        raise SystemExit(f"send_telegram: connection lost before Telegram answered — {e}")

    if '"ok":true' not in result:
        raise SystemExit(f"send_telegram: Telegram API did not confirm delivery — {result}")

    record(pdf_path, digest, "delivered")
    print(f"send_telegram: delivered {os.path.basename(pdf_path)} to chat {chat_id}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("pdf_path")
    parser.add_argument("--caption", default=None)
    parser.add_argument("--resend", action="store_true",
                        help="send even though this exact PDF was (or may have been) delivered")
    args = parser.parse_args()
    sys.exit(send_document(args.pdf_path, args.caption, args.resend))


if __name__ == "__main__":
    main()
