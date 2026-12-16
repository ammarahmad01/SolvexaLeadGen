# Solvexa Gmail API Sender

Complete guide and code to send personalized cold emails from `info.solvexa@gmail.com` using the Gmail API, with safe limits, follow-ups, reply detection, and opt-out handling.

This plugs into the lead pipeline from the architecture file. Input is `ready_to_send.csv`. Output is sent emails, a tracking database, and a daily report.

---

## 1. Rules this system follows

These are built into the code so you cannot break them by accident.

| Rule | Value |
|---|---|
| Daily limit, days 1 to 14 | 25 emails |
| Daily limit, days 15 to 21 | 35 emails |
| Daily limit, day 22 onward | 45 emails (hard max) |
| Delay between emails | Random 60 to 180 seconds |
| Send window | 9:00 to 16:00 in the lead's local time, Monday to Friday |
| Format | Plain text only, no images, one link at most |
| Footer | Business address and a clear opt-out line in every email |
| Header | `List-Unsubscribe` mailto header added |
| Replies | Detected automatically, sequence stops for that lead |
| Opt-outs and bounces | Added to a suppression list, never emailed again |
| Auto pause | Sending stops if bounce rate goes above 5 percent |
| Follow-up timing | Day 1, day 4, day 8, day 12 |

Your account can technically send up to about 500 recipients a day, but cold email from a free Gmail address gets flagged long before that. Stay at the limits above.

---

## 2. What you need before starting

- Access to the Gmail account `info.solvexa@gmail.com`
- 2-step verification turned on for that account
- Python 3.10 or newer
- A real business postal address for the email footer (CAN-SPAM requires it)
- Your `ready_to_send.csv` file from the lead pipeline
- A small server (VPS) if you want it to run daily without your laptop. Your laptop works for testing.

---

## 3. Google Cloud setup (one time, about 15 minutes)

Menu names in Google Cloud change now and then. If something looks different, search for the setting name.

### 3.1 Create a project
1. Go to `console.cloud.google.com` and sign in as `info.solvexa@gmail.com`.
2. Create a new project named `solvexa-outreach`.

### 3.2 Enable the Gmail API
1. Open **APIs & Services > Library**.
2. Search for **Gmail API** and click **Enable**.

### 3.3 Set up the consent screen
1. Open **OAuth consent screen** (also called **Google Auth platform**).
2. User type: **External**.
3. App name: `Solvexa Outreach`. Support email and developer email: `info.solvexa@gmail.com`.
4. Add these scopes:
   - `https://www.googleapis.com/auth/gmail.send`
   - `https://www.googleapis.com/auth/gmail.readonly`
5. Add `info.solvexa@gmail.com` as a **test user**.
6. Publishing status: when everything works, click **Publish app** (move it to "In production").

Important: while the app is in "Testing" status, Google expires your login token every 7 days and the sender will stop working. Publishing it fixes that. You do not need Google's verification for personal use. You will just see an "unverified app" warning when you log in once. Click **Advanced**, then **Go to Solvexa Outreach (unsafe)**. It is your own app, so this is fine.

### 3.4 Create the credentials
1. Open **Credentials > Create credentials > OAuth client ID**.
2. Application type: **Desktop app**. Name: `solvexa-desktop`.
3. Download the JSON file and save it as `secrets/credentials.json` in your project folder.

---

## 4. Project structure

```
gmail-sender/
  config.py
  auth.py
  db.py
  import_csv.py
  mailer.py
  sender.py
  replies.py
  report.py
  run_daily.sh
  requirements.txt
  .env
  .gitignore
  secrets/
    credentials.json      (from Google Cloud)
    token.json            (created on first login)
  data/
    outreach.db           (created automatically)
  imports/
    ready_to_send.csv
  logs/
```

### requirements.txt

```
google-api-python-client
google-auth-oauthlib
google-auth-httplib2
pandas
python-dotenv
tzdata
```

### .gitignore

```
.env
secrets/
data/
logs/
imports/
venv/
__pycache__/
```

### Install

```bash
mkdir gmail-sender && cd gmail-sender
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
mkdir -p secrets data imports logs
```

### .env

```
SENDER_EMAIL=info.solvexa@gmail.com
SENDER_NAME=Your Name
BUSINESS_ADDRESS=Your business street address, city, country
MAX_PER_RUN=15
MIN_DELAY_SECONDS=60
MAX_DELAY_SECONDS=180
```

---

## 5. Code

### config.py

```python
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE = Path(__file__).parent
(BASE / "data").mkdir(exist_ok=True)
(BASE / "secrets").mkdir(exist_ok=True)
DB_PATH = BASE / "data" / "outreach.db"

SENDER_EMAIL = os.getenv("SENDER_EMAIL", "info.solvexa@gmail.com")
SENDER_NAME = os.getenv("SENDER_NAME", "Your Name")
BUSINESS_ADDRESS = os.getenv("BUSINESS_ADDRESS", "Your business postal address")

MAX_PER_RUN = int(os.getenv("MAX_PER_RUN", "15"))
MIN_DELAY = int(os.getenv("MIN_DELAY_SECONDS", "60"))
MAX_DELAY = int(os.getenv("MAX_DELAY_SECONDS", "180"))

SEND_START_HOUR = 9  # lead local time
SEND_END_HOUR = 16  # lead local time, last send before 4 pm
BOUNCE_PAUSE_RATE = 0.05

FOOTER = f"""--
{SENDER_NAME}
Solvexa
{BUSINESS_ADDRESS}

Not interested? Reply "no thanks" and I won't email you again."""
```

### auth.py

```python
from pathlib import Path
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/gmail.readonly",
]
TOKEN = Path("secrets/token.json")
CREDS = Path("secrets/credentials.json")


def get_service():
    creds = None
    if TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(str(CREDS), SCOPES)
            creds = flow.run_local_server(port=0)
        TOKEN.write_text(creds.to_json())
    return build("gmail", "v1", credentials=creds)


if __name__ == "__main__":
    get_service()
    print("Authorized. token.json saved.")
```

### db.py

```python
import sqlite3
from config import DB_PATH


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init():
    with conn() as c:
        c.executescript(
            """
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  email TEXT UNIQUE,
  first_name TEXT, last_name TEXT, company TEXT,
  city TEXT, state TEXT, website TEXT, linkedin_url TEXT,
  score INTEGER DEFAULT 0,
  subject TEXT, body TEXT,
  followup_1 TEXT, followup_2 TEXT, followup_3 TEXT,
  status TEXT DEFAULT 'queued',   -- queued, active, finished, replied, bounced, unsubscribed
  step INTEGER DEFAULT 0,         -- number of emails already sent (0 to 4)
  thread_id TEXT,
  last_message_id TEXT,
  first_subject TEXT,
  last_sent_at TEXT
);

CREATE TABLE IF NOT EXISTS suppression (
  email TEXT PRIMARY KEY,
  reason TEXT,
  added_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS sends (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  lead_id INTEGER,
  step INTEGER,
  gmail_message_id TEXT,
  sent_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""
        )
```

### import_csv.py

Loads `ready_to_send.csv` into the database. It skips duplicates, suppressed emails, empty bodies, and any email that still has placeholder text like `[Name]`.

```python
import re
import sys
import pandas as pd
from db import conn, init

PLACEHOLDER = re.compile(r"\[[A-Za-z _]+\]")


def main(path):
    init()
    df = pd.read_csv(path).fillna("")
    added = skipped = 0
    with conn() as c:
        suppressed = {r[0] for r in c.execute("SELECT email FROM suppression")}
        for _, r in df.iterrows():
            email = str(r.get("email", "")).strip().lower()
            subject = str(r.get("email_subject", "")).strip()
            body = str(r.get("email_body", "")).strip()
            if not email or not subject or not body or email in suppressed:
                skipped += 1
                continue
            if PLACEHOLDER.search(subject + body):
                print(f"Skipped (placeholder text left): {email}")
                skipped += 1
                continue
            cur = c.execute(
                """INSERT OR IGNORE INTO leads
                (email, first_name, last_name, company, city, state, website,
                 linkedin_url, score, subject, body, followup_1, followup_2, followup_3)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    email,
                    r.get("first_name", ""),
                    r.get("last_name", ""),
                    r.get("company", ""),
                    r.get("city", ""),
                    r.get("state", ""),
                    r.get("website", ""),
                    r.get("linkedin_url", ""),
                    int(r.get("score") or 0),
                    subject,
                    body,
                    r.get("followup_1", ""),
                    r.get("followup_2", ""),
                    r.get("followup_3", ""),
                ),
            )
            added += cur.rowcount
            skipped += 1 - cur.rowcount
    print(f"Added {added}, skipped {skipped}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "imports/ready_to_send.csv")
```

### mailer.py

Builds a plain text email and sends it through the Gmail API. Follow-ups stay in the same thread.

```python
import base64
from email.message import EmailMessage
from email.utils import formataddr
from config import SENDER_EMAIL, SENDER_NAME, FOOTER


def build_message(to, subject, body, in_reply_to=None):
    msg = EmailMessage()
    msg["To"] = to
    msg["From"] = formataddr((SENDER_NAME, SENDER_EMAIL))
    msg["Subject"] = subject
    msg["List-Unsubscribe"] = f"<mailto:{SENDER_EMAIL}?subject=unsubscribe>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body.strip() + "\n\n" + FOOTER)
    return msg


def send_message(service, msg, thread_id=None):
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    payload = {"raw": raw}
    if thread_id:
        payload["threadId"] = thread_id
    sent = service.users().messages().send(userId="me", body=payload).execute()
    meta = (
        service.users()
        .messages()
        .get(
            userId="me",
            id=sent["id"],
            format="metadata",
            metadataHeaders=["Message-ID"],
        )
        .execute()
    )
    message_id_header = next(
        (
            h["value"]
            for h in meta["payload"]["headers"]
            if h["name"].lower() == "message-id"
        ),
        None,
    )
    return sent["id"], sent["threadId"], message_id_header
```

### sender.py

The main job. It picks due follow-ups first, then new leads, and respects the daily limit, send window, and delays.

```python
import argparse
import random
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from googleapiclient.errors import HttpError

from auth import get_service
from config import (
    MAX_PER_RUN,
    MIN_DELAY,
    MAX_DELAY,
    SEND_START_HOUR,
    SEND_END_HOUR,
    BOUNCE_PAUSE_RATE,
)
from db import conn, init
from mailer import build_message, send_message

STATE_TZ = {}
for tz, states in {
    "America/New_York": "CT DC DE FL GA IN KY MA MD ME MI NC NH NJ NY OH PA RI SC VA VT WV",
    "America/Chicago": "AL AR IA IL KS LA MN MO MS ND NE OK SD TN TX WI",
    "America/Denver": "CO ID MT NM UT WY",
    "America/Phoenix": "AZ",
    "America/Los_Angeles": "CA NV OR WA",
    "America/Anchorage": "AK",
    "Pacific/Honolulu": "HI",
}.items():
    for s in states.split():
        STATE_TZ[s] = tz

# Follow-ups: wait 3 days after email 1, 4 days after email 2, 4 days after email 3
# (so emails go out on about day 1, 4, 8, 12).
FOLLOWUP_SQL = """
SELECT * FROM leads
WHERE status = 'active' AND step IN (1, 2, 3)
  AND (julianday('now') - julianday(last_sent_at)) >=
      CASE step WHEN 1 THEN 3 WHEN 2 THEN 4 WHEN 3 THEN 4 END
ORDER BY last_sent_at
"""
NEW_SQL = "SELECT * FROM leads WHERE status = 'queued' ORDER BY score DESC, id"


def within_window(state):
    tz = ZoneInfo(STATE_TZ.get((state or "").upper(), "America/New_York"))
    now = datetime.now(tz)
    return now.weekday() < 5 and SEND_START_HOUR <= now.hour < SEND_END_HOUR


def daily_cap():
    with conn() as c:
        first = c.execute("SELECT MIN(sent_at) FROM sends").fetchone()[0]
    if not first:
        return 25
    start = datetime.strptime(first, "%Y-%m-%d %H:%M:%S")
    days = (datetime.now(timezone.utc).replace(tzinfo=None) - start).days
    if days < 14:
        return 25
    if days < 21:
        return 35
    return 45


def sent_today():
    with conn() as c:
        return c.execute(
            "SELECT COUNT(*) FROM sends WHERE date(sent_at) = date('now')"
        ).fetchone()[0]


def health_ok():
    with conn() as c:
        sent = c.execute("SELECT COUNT(*) FROM leads WHERE step >= 1").fetchone()[0]
        bounced = c.execute(
            "SELECT COUNT(*) FROM leads WHERE status = 'bounced'"
        ).fetchone()[0]
    return sent < 20 or (bounced / sent) <= BOUNCE_PAUSE_RATE


def is_suppressed(c, email):
    return (
        c.execute("SELECT 1 FROM suppression WHERE email = ?", (email,)).fetchone()
        is not None
    )


def send_one(service, lead):
    step = lead["step"]
    if step == 0:
        subject, body = lead["subject"], lead["body"]
        thread_id, reply_to = None, None
    else:
        body = lead[f"followup_{step}"]
        subject = "Re: " + lead["first_subject"]
        thread_id, reply_to = lead["thread_id"], lead["last_message_id"]

    msg = build_message(lead["email"], subject, body, reply_to)
    gmail_id, tid, header_id = send_message(service, msg, thread_id)

    new_step = step + 1
    status = "finished" if new_step >= 4 else "active"
    with conn() as c:
        c.execute(
            """UPDATE leads SET step = ?, status = ?, thread_id = ?, last_message_id = ?,
               first_subject = COALESCE(first_subject, ?), last_sent_at = datetime('now')
               WHERE id = ?""",
            (new_step, status, tid, header_id, lead["subject"], lead["id"]),
        )
        c.execute(
            "INSERT INTO sends (lead_id, step, gmail_message_id) VALUES (?, ?, ?)",
            (lead["id"], new_step, gmail_id),
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="show what would be sent")
    ap.add_argument(
        "--limit", type=int, default=MAX_PER_RUN, help="max emails this run"
    )
    args = ap.parse_args()

    init()
    if not health_ok():
        print(
            "PAUSED: bounce rate is above the limit. Clean your list before sending more."
        )
        return

    cap = daily_cap()
    left = cap - sent_today()
    if left <= 0:
        print(f"Daily cap reached ({cap}). Nothing to send.")
        return
    limit = min(left, args.limit)

    targets = []
    with conn() as c:
        rows = list(c.execute(FOLLOWUP_SQL)) + list(c.execute(NEW_SQL))
        for lead in rows:
            if is_suppressed(c, lead["email"]):
                c.execute(
                    "UPDATE leads SET status = 'unsubscribed' WHERE id = ?",
                    (lead["id"],),
                )
                continue
            if within_window(lead["state"]):
                targets.append(lead)
            if len(targets) >= limit:
                break

    if not targets:
        print("No leads are due right now (or none are inside their send window).")
        return

    service = None if args.dry_run else get_service()
    print(f"Cap today: {cap}. Already sent: {cap - left}. Sending {len(targets)} now.")

    for i, lead in enumerate(targets):
        label = f"email {lead['step'] + 1} to {lead['email']} ({lead['company']})"
        if args.dry_run:
            print("DRY RUN:", label)
            continue
        try:
            send_one(service, lead)
            print("Sent", label)
        except HttpError as e:
            print("Gmail error:", e.resp.status, label)
            if e.resp.status in (403, 429):
                print("Rate or quota problem. Stopping this run.")
                break
        if i < len(targets) - 1:
            time.sleep(random.randint(MIN_DELAY, MAX_DELAY))


if __name__ == "__main__":
    main()
```

### replies.py

Checks every active thread. If the lead replied, the sequence stops. If a bounce message appears, the email goes to the suppression list. Opt-out words in a reply also add the lead to the suppression list. It also scans your inbox for anyone who emails an opt-out request outside the thread.

```python
import re
from email.utils import parseaddr

from auth import get_service
from config import SENDER_EMAIL
from db import conn, init

OPT_OUT = re.compile(
    r"\b(?:unsubscribe|remove me|take me off|no thanks|not interested|"
    r"stop (?:emailing|sending|contacting)|do not (?:contact|email)|"
    r"don't (?:contact|email))",
    re.I,
)


def header(msg, name):
    for h in msg["payload"]["headers"]:
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def suppress(c, email, reason):
    c.execute(
        "INSERT OR IGNORE INTO suppression (email, reason) VALUES (?, ?)",
        (email, reason),
    )


def check_threads(service):
    with conn() as c:
        leads = c.execute(
            "SELECT * FROM leads WHERE status IN ('active', 'finished') AND thread_id IS NOT NULL"
        ).fetchall()
        for lead in leads:
            thread = (
                service.users()
                .threads()
                .get(
                    userId="me",
                    id=lead["thread_id"],
                    format="metadata",
                    metadataHeaders=["From"],
                )
                .execute()
            )
            result, snippet = None, ""
            for m in thread["messages"]:
                frm = header(m, "From").lower()
                if "mailer-daemon" in frm or "postmaster" in frm:
                    result = "bounced"
                    break
                if SENDER_EMAIL.lower() not in frm:
                    result = "replied"
                    snippet = m.get("snippet", "")

            if result == "bounced":
                c.execute(
                    "UPDATE leads SET status = 'bounced' WHERE id = ?", (lead["id"],)
                )
                suppress(c, lead["email"], "bounce")
                print("BOUNCE:", lead["email"])
            elif result == "replied":
                if OPT_OUT.search(snippet):
                    c.execute(
                        "UPDATE leads SET status = 'unsubscribed' WHERE id = ?",
                        (lead["id"],),
                    )
                    suppress(c, lead["email"], "opt-out reply")
                    print("OPT-OUT:", lead["email"])
                else:
                    c.execute(
                        "UPDATE leads SET status = 'replied' WHERE id = ?",
                        (lead["id"],),
                    )
                    print(
                        "REPLY (answer this one yourself):",
                        lead["email"],
                        "|",
                        snippet[:100],
                    )


def inbox_optouts(service):
    q = 'in:inbox newer_than:7d (unsubscribe OR "remove me" OR "stop emailing")'
    res = service.users().messages().list(userId="me", q=q).execute()
    with conn() as c:
        for m in res.get("messages", []):
            meta = (
                service.users()
                .messages()
                .get(
                    userId="me", id=m["id"], format="metadata", metadataHeaders=["From"]
                )
                .execute()
            )
            _, addr = parseaddr(header(meta, "From"))
            addr = addr.lower()
            if addr and addr != SENDER_EMAIL.lower():
                suppress(c, addr, "inbox opt-out")
                c.execute(
                    "UPDATE leads SET status = 'unsubscribed' WHERE email = ? AND status != 'unsubscribed'",
                    (addr,),
                )


if __name__ == "__main__":
    init()
    svc = get_service()
    check_threads(svc)
    inbox_optouts(svc)
    print("Reply check done.")
```

Note: out-of-office auto replies also count as replies and stop the sequence for that lead. If you see one, set that lead back to `active` in the database, or just leave it.

### report.py

```python
from db import conn, init

init()
with conn() as c:
    print("Leads by status:")
    for r in c.execute("SELECT status, COUNT(*) AS n FROM leads GROUP BY status"):
        print(f"  {r['status']:<14} {r['n']}")
    sent = c.execute("SELECT COUNT(*) FROM leads WHERE step >= 1").fetchone()[0]
    bounced = c.execute(
        "SELECT COUNT(*) FROM leads WHERE status = 'bounced'"
    ).fetchone()[0]
    replied = c.execute(
        "SELECT COUNT(*) FROM leads WHERE status = 'replied'"
    ).fetchone()[0]
    optout = c.execute(
        "SELECT COUNT(*) FROM leads WHERE status = 'unsubscribed'"
    ).fetchone()[0]
    today = c.execute(
        "SELECT COUNT(*) FROM sends WHERE date(sent_at) = date('now')"
    ).fetchone()[0]
    print(f"\nEmails sent today: {today}")
    if sent:
        print(f"Leads contacted:  {sent}")
        print(f"Bounce rate:      {bounced / sent:.1%}  (keep under 3%)")
        print(f"Reply rate:       {replied / sent:.1%}  (2 to 5% is typical)")
        print(f"Opt-out rate:     {optout / sent:.1%}")
```

### run_daily.sh

```bash
#!/bin/bash
cd /opt/gmail-sender || exit 1
source venv/bin/activate
python replies.py && python sender.py
```

Make it executable: `chmod +x run_daily.sh`

---

## 6. First time setup, step by step

1. Put `credentials.json` in `secrets/` and fill in `.env`.
2. Log in once:
   ```bash
   python auth.py
   ```
   A browser opens. Sign in as `info.solvexa@gmail.com`, click through the unverified app warning, and allow access. `secrets/token.json` is created.
3. Copy your CSV to `imports/ready_to_send.csv` and import it:
   ```bash
   python import_csv.py imports/ready_to_send.csv
   ```
4. Do a dry run and read what it says:
   ```bash
   python sender.py --dry-run
   ```
   Note: dry run only shows leads currently inside their send window (9 to 4 local time, weekdays). If it says none are due, that is why.
5. Send a test to yourself first (see section 8).
6. Send the first small batch for real:
   ```bash
   python sender.py --limit 5
   ```
7. Check replies later the same day:
   ```bash
   python replies.py
   python report.py
   ```

### Running on a server

The login needs a browser, which a server does not have. Do step 2 on your laptop, then copy `secrets/token.json` and `secrets/credentials.json` to the server. The token refreshes itself after that.

---

## 7. Automatic daily schedule

Run three times a day so leads in different US time zones get emails inside their own business hours. Server time should be UTC.

```cron
# Monday to Friday, UTC
30 14 * * 1-5 /opt/gmail-sender/run_daily.sh >> /opt/gmail-sender/logs/daily.log 2>&1
30 17 * * 1-5 /opt/gmail-sender/run_daily.sh >> /opt/gmail-sender/logs/daily.log 2>&1
30 20 * * 1-5 /opt/gmail-sender/run_daily.sh >> /opt/gmail-sender/logs/daily.log 2>&1
```

Each run sends up to 15 emails with random gaps, and the daily cap stops the total. In Pakistan time, these runs are about 7:30 pm, 10:30 pm, and 1:30 am.

---

## 8. Test before the real campaign

1. Import a CSV with 3 test rows using your own other email addresses (a second Gmail, an Outlook, a work address).
2. Send them and check:
   - It lands in the inbox, not spam.
   - The subject, body, and footer look right, with no `[placeholder]` text.
   - The follow-up shows up in the same thread (change `last_sent_at` back a few days in the database to test this, or wait).
3. Reply to one test email from the other address. Run `python replies.py` and confirm it stops the sequence.
4. Reply "unsubscribe" from another test address and confirm it lands in the suppression list.
5. Send one email to `mail-tester.com` to see your spam score. Aim for 8 out of 10 or better.

---

## 9. What an email looks like

```
Subject: quick question about Davis Realty leads

Hi Mark,

I noticed the contact form on davisrealty.com is the only way to reach you
after hours. When a lead fills it out at 9pm, how long until they hear back?

We build AI follow-up systems that reply to every inquiry in under a minute
and book showings into your calendar. Worth a quick look?

--
Your Name
Solvexa
123 Example Street, City, Country

Not interested? Reply "no thanks" and I won't email you again.
```

Keep the body under 90 words, with one specific problem you actually found.

---

## 10. Daily routine for you (about 10 minutes)

1. Check the log or run `python report.py`.
2. Read any `REPLY` lines from `replies.py` and answer them yourself from Gmail, in the same thread, within a few hours.
3. If a lead is interested, move them to your CRM or tracker and book the call.
4. Once a week, import a fresh batch of verified leads.

---

## 11. Stop rules

Stop and fix things if any of these happen:

| Signal | What to do |
|---|---|
| Bounce rate above 3 percent | Re-verify the list. The sender pauses itself above 5 percent |
| Emails going to spam in your tests | Stop for a few days, shorten emails, remove links, lower volume |
| Google warning or "suspicious activity" message | Stop sending for 48 hours and review the account |
| Spam complaints or angry replies | Add them to suppression, review your targeting and wording |
| Reply rate under 1 percent after 100 emails | Rewrite the first line and offer before sending more |

---

## 12. Compliance checklist (US)

- Real business name and postal address in every email (done in the footer)
- Clear opt-out method, honored quickly (the reply "no thanks" line plus the header)
- Honest subject lines that match the content
- Do not email anyone on the suppression list
- Do not send to people who replied with an opt-out
- Keep your list sourced from business contacts and public business information

This is general guidance and not legal advice. If Solvexa grows its outreach, ask a lawyer to review it.

---

## 13. Common problems

| Problem | Fix |
|---|---|
| `invalid_grant` or login stops working after a week | The app is still in Testing status. Publish it in the consent screen, then delete `token.json` and log in again |
| `access_denied` on login | Add `info.solvexa@gmail.com` as a test user, or publish the app |
| 403 `Daily user sending quota exceeded` | You hit Gmail's limit. Stop for 24 hours and lower your daily cap |
| Follow-up does not show in the same thread | Check that the subject is exactly `Re: ` plus the first subject, and that `thread_id` was saved |
| Dry run shows nothing | Leads are outside their 9 to 4 local window, or it is a weekend |
| Timezone error on Windows | Run `pip install tzdata` |
| Many replies marked as bounces | Check the sender name in the thread. Only `mailer-daemon` and `postmaster` senders count as bounces |

---

## 14. Moving to a separate domain later

When you are ready to scale past 50 a day, buy a separate domain, set up Google Workspace inboxes with SPF, DKIM, and DMARC, and warm them up. The code stays the same. You only need to:

1. Create a new OAuth login for each new inbox.
2. Change `SENDER_EMAIL` in `.env`.
3. Add a loop in `sender.py` to rotate between inboxes (each with its own token file and its own daily cap).

Or hand the sending to Instantly or Smartlead and keep this project for lead finding, personalization, and tracking.
