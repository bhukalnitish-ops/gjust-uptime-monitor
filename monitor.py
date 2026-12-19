#!/usr/bin/env python3
"""
Website uptime monitor.

- Checks every site in config.json
- Logs every check to logs/checks.csv
- Logs every outage (start, end, duration, cause) to logs/incidents.csv
- Sends Telegram and/or email alerts when a site goes DOWN and when it is BACK UP

Usage:
  python monitor.py                 # one round of checks (used by GitHub Actions)
  python monitor.py --loop 300      # keep checking every 300 s (run on your own PC / Termux)
  python monitor.py --test-alert    # send a test notification

Only the Python standard library is used - nothing to install.
"""
import argparse
import csv
import json
import os
import smtplib
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(ROOT, "config.json")
LOG_DIR = os.path.join(ROOT, "logs")
CHECKS_CSV = os.path.join(LOG_DIR, "checks.csv")
INCIDENTS_CSV = os.path.join(LOG_DIR, "incidents.csv")
STATE_JSON = os.path.join(LOG_DIR, "state.json")

IST = timezone(timedelta(hours=5, minutes=30))
TIME_FMT = "%Y-%m-%d %H:%M:%S"
CHECK_FIELDS = ["time_ist", "site", "url", "ok", "status_code", "response_ms", "error"]
INCIDENT_FIELDS = ["site", "url", "started_ist", "ended_ist", "duration_min", "cause"]
USER_AGENT = "Mozilla/5.0 (UptimeMonitor; +https://github.com)"


# ----------------------------------------------------------------- helpers
def now():
    return datetime.now(IST)


def fmt(dt):
    return dt.strftime(TIME_FMT)


def parse(s):
    return datetime.strptime(s, TIME_FMT).replace(tzinfo=IST)


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def append_csv(path, fields, row):
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerow(row)


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write_csv(path, fields, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def human_duration(minutes):
    minutes = int(round(minutes))
    h, m = divmod(minutes, 60)
    d, h = divmod(h, 24)
    parts = []
    if d:
        parts.append(f"{d}d")
    if h:
        parts.append(f"{h}h")
    parts.append(f"{m}m")
    return " ".join(parts)


# ----------------------------------------------------------------- checking
def check_once(site, cfg):
    """One HTTP request. Returns dict(ok, status_code, response_ms, error)."""
    ctx = ssl.create_default_context()
    if not cfg.get("verify_ssl", True):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    req = urllib.request.Request(site["url"], headers={"User-Agent": USER_AGENT})
    start = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("timeout_seconds", 30), context=ctx) as r:
            body = r.read(2_000_000)
            ms = int((time.monotonic() - start) * 1000)
            code = r.status
            keyword = (site.get("keyword") or "").strip()
            if keyword and keyword.lower() not in body.decode("utf-8", "ignore").lower():
                return dict(ok=False, status_code=code, response_ms=ms,
                            error=f"Page loaded but keyword '{keyword}' not found")
            return dict(ok=True, status_code=code, response_ms=ms, error="")
    except urllib.error.HTTPError as e:
        ms = int((time.monotonic() - start) * 1000)
        return dict(ok=False, status_code=e.code, response_ms=ms, error=f"HTTP {e.code} {e.reason}")
    except urllib.error.URLError as e:
        ms = int((time.monotonic() - start) * 1000)
        reason = e.reason
        if isinstance(reason, ssl.SSLError):
            msg = f"SSL error: {reason}"
        elif isinstance(reason, socket.gaierror):
            msg = "DNS failure (domain not resolving)"
        elif isinstance(reason, (socket.timeout, TimeoutError)):
            msg = "Timed out"
        elif isinstance(reason, ConnectionRefusedError):
            msg = "Connection refused"
        else:
            msg = f"Connection error: {reason}"
        return dict(ok=False, status_code="", response_ms=ms, error=msg)
    except (socket.timeout, TimeoutError):
        ms = int((time.monotonic() - start) * 1000)
        return dict(ok=False, status_code="", response_ms=ms, error="Timed out")
    except Exception as e:  # anything unexpected still gets logged
        ms = int((time.monotonic() - start) * 1000)
        return dict(ok=False, status_code="", response_ms=ms, error=f"{type(e).__name__}: {e}")


def check(site, cfg):
    """Check with retries so one network blip doesn't raise a false alarm."""
    result = check_once(site, cfg)
    for _ in range(int(cfg.get("retries", 2))):
        if result["ok"]:
            break
        time.sleep(cfg.get("retry_delay_seconds", 15))
        result = check_once(site, cfg)
    return result


# ----------------------------------------------------------------- alerts
def send_telegram(text):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                               data=data, timeout=20).read()
        return True
    except Exception as e:
        print(f"[alert] Telegram failed: {e}")
        return False


def send_email(subject, text):
    host = os.environ.get("SMTP_HOST", "").strip()
    to = os.environ.get("ALERT_EMAIL_TO", "").strip()
    user = os.environ.get("SMTP_USER", "").strip()
    pwd = os.environ.get("SMTP_PASS", "")
    if not host or not to:
        return False
    port = int(os.environ.get("SMTP_PORT", "587") or 587)
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = user or to
    msg["To"] = to
    msg.set_content(text)
    try:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ssl.create_default_context())
            if user:
                s.login(user, pwd)
            s.send_message(msg)
        return True
    except Exception as e:
        print(f"[alert] Email failed: {e}")
        return False


def alert(subject, text):
    print(f"[alert] {subject}")
    sent = [name for name, ok in (("telegram", send_telegram(f"{subject}\n\n{text}")),
                                  ("email", send_email(subject, text))) if ok]
    if not sent:
        print("[alert] No alert channel configured or all failed (alert still logged).")


# ----------------------------------------------------------------- incidents
def open_incident(site, started, cause):
    append_csv(INCIDENTS_CSV, INCIDENT_FIELDS, dict(
        site=site["name"], url=site["url"], started_ist=fmt(started),
        ended_ist="", duration_min="", cause=cause))


def close_incident(site, ended):
    rows = read_csv(INCIDENTS_CSV)
    for row in reversed(rows):
        if row["site"] == site["name"] and not row["ended_ist"]:
            row["ended_ist"] = fmt(ended)
            row["duration_min"] = round((ended - parse(row["started_ist"])).total_seconds() / 60, 1)
            break
    write_csv(INCIDENTS_CSV, INCIDENT_FIELDS, rows)


def prune_checks(keep_days):
    if not keep_days:
        return
    cutoff = now() - timedelta(days=keep_days)
    rows = read_csv(CHECKS_CSV)
    kept = [r for r in rows if parse(r["time_ist"]) >= cutoff]
    if len(kept) != len(rows):
        write_csv(CHECKS_CSV, CHECK_FIELDS, kept)


# ----------------------------------------------------------------- main round
def run_round(cfg):
    os.makedirs(LOG_DIR, exist_ok=True)
    state = load_json(STATE_JSON, {})
    reminder_min = cfg.get("still_down_reminder_minutes", 60)
    slow_ms = cfg.get("slow_threshold_ms", 0)

    # Check all sites in parallel, then record results in config order.
    from concurrent.futures import ThreadPoolExecutor

    def timed(site):
        t = now()
        return site, t, check(site, cfg)

    with ThreadPoolExecutor(max_workers=int(cfg.get("parallel_checks", 10))) as pool:
        results = list(pool.map(timed, cfg["sites"]))

    for site, t, r in results:
        if site.get("group"):
            site = dict(site, name=f"{site['group']} · {site['name']}")
        append_csv(CHECKS_CSV, CHECK_FIELDS, dict(
            time_ist=fmt(t), site=site["name"], url=site["url"], ok="yes" if r["ok"] else "no",
            status_code=r["status_code"], response_ms=r["response_ms"], error=r["error"]))

        s = state.get(site["name"], {"status": "up", "since": fmt(t), "last_alert": ""})
        line = f"{site['name']}: {'UP' if r['ok'] else 'DOWN'} " \
               f"({r['status_code'] or '-'}, {r['response_ms']} ms) {r['error']}"
        print(f"[{fmt(t)}] {line}")

        if not r["ok"] and s["status"] == "up":
            open_incident(site, t, r["error"])
            alert(f"🔴 DOWN: {site['name']}",
                  f"{site['url']}\nReason: {r['error']}\nDetected: {fmt(t)} IST")
            s = {"status": "down", "since": fmt(t), "last_alert": fmt(t), "cause": r["error"]}

        elif not r["ok"] and s["status"] == "down":
            down_for = (t - parse(s["since"])).total_seconds() / 60
            last = parse(s["last_alert"]) if s.get("last_alert") else parse(s["since"])
            if reminder_min and (t - last).total_seconds() / 60 >= reminder_min:
                alert(f"🟠 STILL DOWN: {site['name']}",
                      f"{site['url']}\nDown for {human_duration(down_for)}\nLatest: {r['error']}")
                s["last_alert"] = fmt(t)

        elif r["ok"] and s["status"] == "down":
            down_for = (t - parse(s["since"])).total_seconds() / 60
            close_incident(site, t)
            alert(f"🟢 BACK UP: {site['name']}",
                  f"{site['url']}\nWas down for {human_duration(down_for)}\n"
                  f"Recovered: {fmt(t)} IST ({r['response_ms']} ms)")
            s = {"status": "up", "since": fmt(t), "last_alert": ""}

        elif r["ok"] and slow_ms and r["response_ms"] > slow_ms:
            print(f"   (slow: {r['response_ms']} ms > {slow_ms} ms)")

        s["last_check"] = fmt(t)
        s["last_response_ms"] = r["response_ms"]
        s["last_status_code"] = r["status_code"]
        s["url"] = site["url"]
        state[site["name"]] = s

    # Console summary of this round (shows in the GitHub Actions log).
    current = {f"{x.get('group')} · {x['name']}" if x.get("group") else x["name"] for x, _, _ in results}
    state = {n: s for n, s in state.items() if n in current}  # forget sites removed from config
    down_now = [n for n, s in state.items() if s.get("status") == "down"]
    print(f"Summary: {len(results) - len(down_now)}/{len(results)} up"
          + (f"; down: {', '.join(down_now)}" if down_now else ""))

    save_json(STATE_JSON, state)
    prune_checks(cfg.get("keep_days", 90))


def main():
    p = argparse.ArgumentParser(description="Website uptime monitor")
    p.add_argument("--loop", type=int, metavar="SECONDS", help="keep running, checking every N seconds")
    p.add_argument("--test-alert", action="store_true", help="send a test notification and exit")
    args = p.parse_args()

    if args.test_alert:
        alert("✅ Test alert from Uptime Monitor", f"Alerts are working. Sent {fmt(now())} IST.")
        return

    cfg = load_json(CONFIG_PATH, None)
    if not cfg or not cfg.get("sites"):
        raise SystemExit("config.json is missing or has no sites.")

    if args.loop:
        print(f"Checking every {args.loop} s. Press Ctrl+C to stop.")
        while True:
            run_round(cfg)
            time.sleep(args.loop)
    else:
        run_round(cfg)


if __name__ == "__main__":
    main()
