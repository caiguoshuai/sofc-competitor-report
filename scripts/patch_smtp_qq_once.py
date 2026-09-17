from pathlib import Path

path = Path("scripts/report_v3.py")
text = path.read_text(encoding="utf-8")

old = '''    user = os.getenv("GMAIL_USER", "").strip()\n    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()\n    recipients = os.getenv("REPORT_TO", "").strip()\n    if not user or not password or not recipients:\n        print("[WARN] Gmail secrets incomplete; skipping email.", file=sys.stderr)\n        return False\n'''
new = '''    smtp_host = os.getenv("SMTP_HOST", "smtp.qq.com").strip() or "smtp.qq.com"\n    smtp_port = int(os.getenv("SMTP_PORT", "465"))\n    user = os.getenv("SMTP_USER", "").strip()\n    password = os.getenv("SMTP_PASSWORD", "").replace(" ", "").strip()\n    recipients = os.getenv("REPORT_TO", "").strip()\n    if not user or not password or not recipients:\n        print("[WARN] SMTP secrets incomplete; skipping email.", file=sys.stderr)\n        return False\n'''

old2 = '''    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=40) as smtp:\n        smtp.login(user, password)\n        smtp.send_message(msg)\n    print(f"[INFO] Email sent to {recipients}")\n'''
new2 = '''    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=40) as smtp:\n        smtp.login(user, password)\n        smtp.send_message(msg)\n    print(f"[INFO] Email sent via {smtp_host}:{smtp_port} to {recipients}")\n'''

if old not in text:
    if 'os.getenv("SMTP_USER"' in text and 'SMTP_SSL(smtp_host, smtp_port' in text:
        print("SMTP migration already applied")
        raise SystemExit(0)
    raise SystemExit("Could not find Gmail credential block")

if old2 not in text:
    raise SystemExit("Could not find Gmail SMTP block")

text = text.replace(old, new, 1).replace(old2, new2, 1)
path.write_text(text, encoding="utf-8")
print("Applied QQ/generic SMTP migration to scripts/report_v3.py")
