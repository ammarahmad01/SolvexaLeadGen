# Solvexa Lead Generation and Outreach System

Architecture for finding US real estate agency leads, saving them as CSV files, and sending personalized cold emails automatically.

## 1. What the system does

1. Finds real estate agencies and their owners or brokers.
2. Gets and verifies their emails.
3. Checks each agency's website to find real problems (slow site, no chat, no lead capture).
4. Scores the leads and exports clean CSV files.
5. Writes a personalized email for each lead with AI, using the problems found.
6. Sends the emails on a schedule, with follow-ups.
7. Tracks opens, replies, bounces, and opt-outs, and stops the sequence when needed.

## 2. High level flow

```
 [1 Sources]        [2 Enrichment]      [3 Verify]         [4 Audit]
 Google Places  -->  Apollo API    -->  ZeroBounce /   -->  PageSpeed API
 Apollo search       Hunter API         MillionVerifier     Wappalyzer
 State/local         Website scrape                         Site checks
 directories         (owner name)
        |                                                        |
        +-----------------------> [5 Database] <----------------+
                                   (Postgres or SQLite)
                                        |
                          +-------------+--------------+
                          |                            |
                    [6 Scoring]                  [7 CSV export]
                    1 point per trigger          raw / verified / ready
                          |
                    [8 Personalization]
                    Claude API writes the
                    problem + solution lines
                          |
                    [9 Review queue]  <-- you approve (first 50 at least)
                          |
                    [10 Sender]
                    Instantly / Smartlead API
                    or Gmail SMTP with rate limits
                          |
                    [11 Replies + tracking]
                    webhooks, stop rules, opt-outs
                          |
                    [12 Dashboard + CRM]
```

## 3. Components

### 3.1 Lead sources (Step 1)

| Source | What you get | How to access |
|---|---|---|
| Google Places API | Agency name, address, website, phone, rating | Official API (paid per request, has a free monthly credit) |
| Apollo.io API | Owner or broker name, title, email, LinkedIn URL | Official API (needs a paid plan for API access) |
| State real estate commission lookups | Broker owner names | Manual download or simple scraper if allowed by the site |
| Zillow and Realtor.com team pages | Team size, activity | Manual or light research only. Check their terms before scraping |

Input to this step is a config file:

```yaml
# config/targets.yaml
niche: real estate
country: US
cities: ["Austin, TX", "Dallas, TX", "Phoenix, AZ", "Tampa, FL"]
search_terms: ["real estate agency", "real estate brokerage", "property management"]
titles: ["Broker", "Owner", "Founder", "Managing Broker", "Team Lead"]
employee_range: [5, 100]
daily_lead_limit: 100
```

### 3.2 Enrichment (Step 2)

For each agency with a website:
- Pull the decision maker from Apollo using the domain.
- If Apollo has nothing, scrape the "About" or "Team" page and pull names and titles.
- Use Hunter to find the email pattern for the domain, then build the likely address.
- Save the LinkedIn URL if Apollo returns it. Do not scrape LinkedIn directly. It violates their terms and risks a ban.

### 3.3 Email verification (Step 3)

- Send every email through ZeroBounce or MillionVerifier API.
- Keep only `valid`. Drop `invalid`, `disposable`, and `catch-all` unless you accept the risk.
- Target a bounce rate below 3 percent.

### 3.4 Website audit (Step 4)

This step creates the personalized problems. Run these checks on each agency domain:

| Check | Tool | Problem to mention |
|---|---|---|
| Mobile speed score | Google PageSpeed Insights API (free) | "Your site scores 38/100 on mobile, which loses buyers" |
| Not mobile friendly or no HTTPS | PageSpeed / simple request | "Site is not secure or mobile ready" |
| No chat widget or lead capture | Wappalyzer or HTML check for Tidio, Intercom, Drift, LiveChat, etc. | "No instant reply when a lead visits at night" |
| No online booking or showing scheduler | HTML check for Calendly, Acuity, etc. | "No way to book a showing online" |
| Outdated copyright year | Regex on footer | "Site looks unmaintained" |
| CMS and builder | Wappalyzer | "Old WordPress or Wix, hard to scale" |
| No CRM tracking script | Wappalyzer | "No lead follow-up system detected" |
| Contact form only, no automation | HTML check | "Leads wait for a manual reply" |

Each failed check is stored as a trigger tag, for example `no_chat`, `slow_mobile`, `no_booking`.

Note: these are signals, not proof. The email should say "I noticed" and not claim certainty.

### 3.5 Database (Step 5)

Start with SQLite or Postgres. One table is enough for version 1.

```sql
CREATE TABLE leads (
  id               SERIAL PRIMARY KEY,
  company          TEXT,
  website          TEXT,
  domain           TEXT UNIQUE,
  city             TEXT,
  state            TEXT,
  first_name       TEXT,
  last_name        TEXT,
  title            TEXT,
  email            TEXT,
  email_status     TEXT,        -- valid, invalid, risky
  linkedin_url     TEXT,
  pagespeed_mobile INT,
  triggers         TEXT[],      -- no_chat, slow_mobile, no_booking ...
  score            INT,
  problem_summary  TEXT,
  email_subject    TEXT,
  email_body       TEXT,
  review_status    TEXT,        -- pending, approved, rejected
  send_status      TEXT,        -- queued, sent, replied, bounced, unsubscribed
  step             INT DEFAULT 0,
  last_sent_at     TIMESTAMP,
  created_at       TIMESTAMP DEFAULT now()
);

CREATE TABLE suppression (email TEXT PRIMARY KEY, reason TEXT, added_at TIMESTAMP);
```

The `suppression` table holds every unsubscribed, bounced, or "do not contact" address. The sender checks it before every send.

### 3.6 Scoring (Step 6)

```
score = 1 per trigger found
        +1 if title is Broker or Owner
        +1 if agency shows recent activity (reviews or listings in last 90 days)
```

Only leads with `score >= 2` and `email_status = valid` move on.

### 3.7 CSV export (Step 7)

The system writes three CSV files per run into `/exports/YYYY-MM-DD/`:

| File | Contents |
|---|---|
| `raw_leads.csv` | Everything found, before verification |
| `verified_leads.csv` | Valid emails only, with triggers and score |
| `ready_to_send.csv` | Verified, scored 2 or more, with personalized subject and body, approved |

Columns for `ready_to_send.csv`:

```
first_name,last_name,title,company,email,linkedin_url,city,state,website,
triggers,score,problem_summary,email_subject,email_body,followup_1,followup_2,followup_3
```

### 3.8 Personalization with AI (Step 8)

Use the Claude API to write each email from the audit results. Send the model only facts you found, and tell it not to invent anything.

Prompt template:

```
You write short cold emails for Solvexa, a software and AI agency.

Lead:
- Name: {first_name}
- Company: {company}, {city}, {state}
- Problems found on their website: {triggers_in_plain_english}
- Mobile speed score: {pagespeed_mobile}

Our offer: AI lead responder that replies to every inquiry in under a minute,
books showings, and follows up automatically. Also custom CRM and websites.

Rules:
- Under 90 words.
- Plain, friendly language. No buzzwords, no hype.
- Mention ONE specific problem we actually found. Say "I noticed".
- Do not claim anything that is not in the data above.
- Do not mention competitors or invent results or case studies.
- End with one simple question.
- No em dashes.

Return JSON: {"subject": "...", "body": "...", "followup_1": "...", "followup_2": "...", "followup_3": "..."}
```

Keep the model output in the `email_subject` and `email_body` columns.

Add basic checks before saving:
- Word count under 100.
- Company name and first name appear correctly.
- No placeholder text like `[Name]` left in.
- No banned words (guarantee, 100 percent, act now).

### 3.9 Human review queue (Step 9)

Do not skip this for the first 50 to 100 emails. A small review page (or even a Google Sheet) shows each lead, the findings, and the drafted email, with Approve and Reject buttons. Once you trust the quality, review a random 10 percent sample instead of every email.

### 3.10 Sender (Step 10)

Two options:

**Option A: Instantly or Smartlead (recommended).** Push approved leads through their API into a campaign. They handle inbox warm-up, rotation, scheduling, bounce handling, and reply detection. This is the safer path for deliverability.

**Option B: Own sender with Gmail or SMTP.** More control, more risk. You must build the following yourself:
- Daily limit of 30 to 50 emails per inbox.
- Random delays of 60 to 180 seconds between sends.
- Business hours only, recipient's time zone.
- Multiple inboxes on a separate domain, with SPF, DKIM, and DMARC.
- Unsubscribe link and your business address in every email.

Sequence timing:

| Email | Send on |
|---|---|
| Email 1 | Day 1 |
| Follow-up 1 | Day 4 |
| Follow-up 2 | Day 8 |
| Breakup email | Day 12 |

### 3.11 Replies and tracking (Step 11)

- Webhooks from the sender tool tell your system when an email is opened, replied to, bounced, or unsubscribed.
- On reply or unsubscribe, set `send_status` and stop the sequence immediately.
- Add unsubscribes and hard bounces to the `suppression` table.
- Send a Slack, WhatsApp, or email alert to you when a reply arrives.
- Optional: use Claude to label replies as interested, not now, wrong person, or opt-out, so you only look at the interested ones.

### 3.12 Dashboard and CRM (Step 12)

Keep it simple at first: a Google Sheet or Metabase/Grafana on top of the database. Track:

- Leads found, verified, approved, sent
- Open rate, reply rate, positive reply rate, bounce rate
- Demos booked and deals won
- Results per city and per trigger type (to learn which pitch works best)

Later, push interested leads into a CRM such as HubSpot, Pipedrive, or your own.

## 4. Suggested tech stack

| Layer | Choice |
|---|---|
| Language | Python (best for scraping and data work) or Node.js |
| Workflow runner | n8n (visual, quick to build) or a Python script with cron / Celery |
| Database | PostgreSQL (or SQLite to start) |
| Queue (optional) | Redis + BullMQ or Celery |
| AI | Claude API for personalization and reply labeling |
| Hosting | One small VPS with Docker Compose |
| Monitoring | Grafana, plus alerts for failed runs |
| Secrets | `.env` file or a secrets manager, never in the repo |

## 5. Project structure

```
solvexa-leadgen/
  config/
    targets.yaml
    settings.yaml
  src/
    sources/
      google_places.py
      apollo.py
      directories.py
    enrich/
      hunter.py
      site_contacts.py
    verify/
      email_verify.py
    audit/
      pagespeed.py
      tech_detect.py
      site_checks.py
    score.py
    personalize.py
    review/
      app.py            # small approve/reject page
    send/
      instantly.py
      smtp_sender.py
    webhooks/
      replies.py
    export/
      csv_export.py
    db.py
    main.py
  exports/
  docker-compose.yml
  .env.example
  README.md
```

## 6. Daily schedule

| Time | Job |
|---|---|
| 02:00 | Collect new agencies from sources |
| 03:00 | Enrich and find decision makers |
| 04:00 | Verify emails |
| 05:00 | Audit websites and score |
| 06:00 | Write personalized emails, export CSVs |
| Morning | You review and approve the queue |
| Business hours | Sender sends approved emails, spread across the day |
| Every 15 min | Webhook listener updates replies and bounces |

## 7. Rules and compliance

- **CAN-SPAM (US):** include your real business name and postal address, a working unsubscribe link, and honest subject lines. Honor opt-outs within 10 business days (do it immediately in practice).
- **Do not scrape LinkedIn** with bots. Use Apollo or Sales Navigator, and send LinkedIn messages by hand or with a tool that follows their rules.
- **Check each website's terms** before scraping it. Prefer official APIs.
- **Use a separate sending domain** (like `getsolvexa.com`), not your main domain.
- **Never invent facts** in the emails. Only mention problems the audit actually found.
- **Keep a suppression list** and check it before every send.
- **Limit volume.** Better 40 good emails per inbox per day than 500 that land in spam.

## 8. Build phases

| Phase | What to build | Time |
|---|---|---|
| 1 | Google Places + Apollo pull, database, CSV export | 2 to 3 days |
| 2 | Email verification, website audit, scoring | 3 to 4 days |
| 3 | AI personalization + review page | 3 to 4 days |
| 4 | Sender integration (Instantly or Smartlead), webhooks, suppression | 3 to 4 days |
| 5 | Dashboard, alerts, reply labeling | 2 to 3 days |

Start by running phases 1 to 3 and sending the first 50 emails by hand from the CSV. Once the quality looks good, connect the sender and automate the rest.

## 9. Costs to expect

Rough categories, check current pricing before you commit:
- Apollo plan with API access
- Hunter and email verification credits
- Google Places API usage (free monthly credit covers small runs)
- Claude API usage (small, since each email is short)
- Instantly or Smartlead subscription, plus a few inboxes and a separate domain
- A small VPS

## 10. Risks and how to handle them

| Risk | Fix |
|---|---|
| Emails land in spam | Separate domain, warm-up, low volume, verified lists, plain text emails |
| AI writes something false | Only feed it verified data, add checks, review the first batch |
| Bad leads (closed agencies, wrong person) | Activity check in scoring, manual review of top leads |
| Tool or API limits | Daily caps in config, retry with backoff, alerts on failures |
| Replying too slowly to interested leads | Instant alert to you when a positive reply arrives |
