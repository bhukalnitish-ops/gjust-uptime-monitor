# GJUST Uptime Monitor

Checks all GJU (Guru Jambheshwar University, Hisar) websites and portals every 5 minutes,
sends a **Telegram alert** when any goes DOWN or comes BACK UP, and keeps full logs plus a
dashboard. It's free and runs on GitHub, so no server is needed.

## What's monitored (28 URLs, edit `config.json`)
| Group | Examples |
|---|---|
| Main site | gjust.ac.in (with and without www) |
| Results | dmc.gjuonline.ac.in result/DMC portal, web.gjuonline.ac.in webapp, DMC & Entrance Result pages |
| Admission | Admission 2026-27, Ph.D Admission |
| Exams | Exam forms, reappear forms, notices, datesheet, revaluation |
| Fees / Colleges | Fees-Dues, College Login Portal |
| Distance (CDOE) | ddegjust.ac.in home, student/staff/study-centre logins, results, online DMC, reappear form, LMS, HKCL skill courses |
| Other | Training & Placement (tpc.gjuonline.ac.in), Digital University, E-Flipbook |

These portals are the ones that usually crash around result days, admissions and exam-form deadlines.
To add a page, copy a line in `config.json`. Optional: `"keyword": "some text"`
marks the page DOWN if it loads but that text is missing (catches blank/error pages).

## Logs
- `logs/checks.csv`: every single check (time IST, site, OK/FAIL, HTTP code, response ms, error)
- `logs/incidents.csv`: every outage (went down, came back, duration, cause)
- `logs/state.json`: current status of each site
- The full history is in the repo's commit history too. Rows older than `keep_days` (60) are trimmed.

## Setup (about 10 minutes, works from phone)

### 1. Telegram bot (for alerts)
1. In Telegram, open **@BotFather**, send `/newbot`, follow steps, copy the **bot token**.
2. Open your new bot and send it any message (e.g. "hi").
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy the number
   after `"chat":{"id":` (that's your **chat ID**).
   *(For a group alert: add the bot to the group, send a message, use the group's id, which starts with `-`.)*

### 2. GitHub repo
1. Create a **public** repository on github.com (public = unlimited free Actions minutes;
   a private repo would run out of free minutes at 5-minute checks).
2. Upload all files from this folder, **keeping the `.github/workflows/` folder**.
3. Repo → **Settings → Secrets and variables → Actions → New repository secret**, add:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
4. Repo → **Actions** tab → enable workflows → open "Uptime Monitor" → **Run workflow** once.

### 3. Dashboard
Repo → **Settings → Pages** → Source: *Deploy from a branch* → `main` / root → Save.
Your dashboard: `https://<your-username>.github.io/<repo-name>/`

### Optional: email alerts too
Add secrets `SMTP_HOST` (e.g. smtp.gmail.com), `SMTP_PORT` (587), `SMTP_USER`,
`SMTP_PASS` (a Gmail *App Password*, not your normal password), `ALERT_EMAIL_TO`.

## Alerts you'll get
- 🔴 DOWN: site, reason (timeout / HTTP 503 / DNS failure / SSL error…), time
- 🟠 STILL DOWN: reminder every 60 min while it stays down
- 🟢 BACK UP: how long it was down

A site is marked down only after it fails **twice** (20 s apart), so you won't get false alarms from one slow load.

## Good to know
- GitHub's servers are outside India. If a portal blocks foreign traffic, it will show as
  down in this monitor even though it works in India. If one URL is *always* down, open it on your phone; if
  it works there, remove it or run the monitor locally (below).
- GitHub sometimes delays scheduled runs by 5–15 min during busy hours.
- Some pages (Admission 2026-27, Ph.D Admission) get new URLs each session, so update them when the university posts new links.

## Run on your own PC / Android (Termux) instead
```
export TELEGRAM_BOT_TOKEN=xxx TELEGRAM_CHAT_ID=yyy
python monitor.py --test-alert      # check alerts work
python monitor.py --loop 300        # check every 5 min, forever
```
Open `index.html` via `python -m http.server` in the folder to see the dashboard.
