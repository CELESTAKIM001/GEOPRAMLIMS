# GEOPRAM LIMS

Online quizzes, CATs, RATs and exams for schools, colleges and universities, by
**GEOPRAM TECHNOLOGIES**. Live address: **https://lims.geopram-technologies.co.ke**

Flask + MongoDB Atlas + M-Pesa Daraja (STK push) + Gmail SMTP. Built for Vercel.

---

## What it does

| Who | What they do |
|---|---|
| **GEOPRAM admin** | Signs in on the secret `ADMIN_ROUTE` with a code emailed to `ADMIN_EMAILS`. Sets the rates, verifies institutions, reviews documents, sees invoices and payments, records manual payments, resets passwords. |
| **Tutor** | Registers an institution (or joins one with its code), confirms their email with a 6-digit code, creates assessments, pays the invoice by M-Pesa, shares the link or QR code, gets results, CSV and reports by email. Creates courses with Google Drive links and enrols students. |
| **Student** | Gets login details by email when enrolled; sees course materials (Drive links) and emails documents to the tutor. |
| **Candidate** | Opens an assessment link or QR code. Gets in with an access code, a school email domain, an email list or a name / reg. no. list; optionally confirms their email with a code first. |

### Signing up (/register)
* **School:** registers the institution, becomes its owner, gets a **school code**, and is verified by GEOPRAM.
* **Tutor:** joins a school with the **school code** (instant), or **picks the school from the list** (the owner
  approves the request), or chooses **No school** to work independently (GEOPRAM verifies them; they pay themselves).
* **Student:** joins a school with the school code (instant) or by picking it (owner approves), then joins
  courses with a **course code** or from the school's open course list.
* Owners see join requests, tutors and students on Institution → Tutors & verification, and can approve,
  decline, remove, and switch who pays for each tutor.

### Course enrolment (per course)
Students join with the course code · any approved student of the school can join · only students the tutor adds.

### Who pays
* A tutor who **registered themselves** (new institution, or joined with the institution code) pays their own invoices.
* A tutor **added by the institution** (invited from Institution → Tutors) is billed to the **institution**: the
  invoice goes to the institution owner by email (tutor copied), only the owner can pay it, and the receipt goes to
  the owner with the tutor copied. The tutor can publish as soon as it is paid.

### Institution analytics (owner → Analytics)
Average score, pass rate, attempts and candidates; charts of activity and average score by month, the score
distribution and recent assessments; per-tutor and per-course tables; every student with attempts, passes,
average and best score (search, sort, CSV), and a page per student with a scores-over-time chart and course
progress. Charts are drawn on the server (no chart library).

### Courses as learning paths
A course is an ordered path of **lessons, CATs and a final exam**. Each lesson can hold notes, optional video or
file links (Google Drive video, a zip of videos, PDFs) and an optional quiz.
* Items open strictly in order; passing an item opens the next.
* Lesson: the student opens it, studies, and confirms "I have finished" (after the tutor's minimum study time,
  if set). Then the lesson quiz opens. **Failing sends the student back to the lesson** (minimum study time again)
  before the next try. Correct answers are never shown.
* CAT / exam: wait time after a fail, attempt limit, time limit, pass mark; the tutor can reset a student.
* Passing the last item completes the course (emails to student and tutor). Tutors see a progress grid + CSV.
* Course quizzes run in the same secure exam mode as shared assessments.
* Note: a website cannot see whether a Google Drive video was actually watched; the minimum study time is
  what enforces time on the lesson.

### Self-serve billing
1. The tutor sets the assessment type, **number of candidates**, and whether to add **results analysis**.
2. The invoice is calculated from **GEOPRAM settings** (admin → GEOPRAM settings):
   setup fee per type + candidates × per-candidate rate + analysis fee + analysis per candidate + VAT,
   rounded up to whole shillings for M-Pesa. Only the **difference** from what is already paid is charged,
   so tutors can top up candidates or add analysis later.
3. The tutor pays with an **M-Pesa STK prompt**. A pop-up shows the progress live
   (request → enter PIN → confirming → done) and ends as **successful, failed, cancelled or no response**.
4. On success the invoice is marked paid, the assessment unlocks, and a **receipt is emailed**
   (copy to admin if set). If all rates are 0, the assessment is activated free.
5. The number of candidates is enforced: once the paid places are used, new candidates are turned away.

### Documents are emailed, not stored
* Institution verification documents → `DOCS_EMAIL`, marked *pending* for the admin to mark viable or not.
* Student submissions → the course tutor's email.
* Admin can get a copy of every upload (GEOPRAM settings).
* Only a log line (who, what, when, to whom) is kept. Max size `MAX_UPLOAD_MB` (default 4 MB)
  because Vercel functions accept request bodies up to 4.5 MB by default.

### Emails sent
6-digit codes (registration, password reset, admin sign-in, candidate email check), welcome / invitation
with temporary password, invoice, receipt, verification result, new-institution notice, document
forwarding, results report with CSV attached. All use one branded HTML design.

### Automatic backups (admin → Backups)
* **What:** every collection (users, institutions, assessments with questions, attempts and answers,
  invoices, payments, courses, documents log, settings, counters). One-time email codes are left out.
* **Formats (2):** `json/` MongoDB Extended JSON, one document per line, which restores exactly;
  `csv/` the same data for Excel, with password hashes removed. Plus `manifest.json` (counts + SHA-256
  checksums) and `RESTORE.txt`, all in one zip.
* **When:** Vercel Cron calls `/api/cron/backup` once a day (`vercel.json`, 00:00 UTC = 03:00 Nairobi).
  The admin chooses **daily, weekly or monthly** (or off) and whether to send **only when data changed**
  (compared by a fingerprint of all data). "Email a backup now" and "Download now" are on the page.
* **To:** the backup email the admin sets, or else the first `ADMIN_EMAILS` address.
* **Safety:** set `BACKUP_ZIP_PASSWORD` to AES-encrypt the zip (open with 7-Zip). Zips bigger than
  `BACKUP_MAX_MB` are split into several emails. If a backup cannot be sent, the admins get a
  "Backup FAILED" email and the dashboard shows a warning; the next day's run tries again.
* **Restore:** `python scripts/restore_backup.py --zip FILE.zip --uri "mongodb+srv://..." --db GEOPRAMLIMS [--password ...] [--drop]`
  checks every checksum first, then restores (without `--drop` it never overwrites existing records).

### Anti-cheating on student pages
No copy / paste / right-click / printing / dev-tools shortcuts; screenshot keys and leaving the page
blur the questions and are logged; auto-submit after N violations; name watermark on every screen;
full screen and Safe Exam Browser options. Correct answers never reach the browser, and marking and
deadlines run on the server. (A website cannot block the operating system's screenshot tool or a
second phone's camera.)

### Not included (by request)
No video hosting: lessons link to Google Drive (single videos or a zip). Courses are not billed.

---

## Run on your computer

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows   (source .venv/bin/activate on Linux/macOS)
pip install -r requirements-dev.txt
copy .env.example .env             # then fill it in
flask --app app run --debug
```

Without `MONGODB_URI` the app uses an in-memory database (data is lost on restart) and prints
emails to the console instead of sending them. Set `MPESA_SIMULATE=1` to try the payment pop-up
without Safaricom: a number ending in **0** cancels, **9** fails, anything else succeeds.
Both shortcuts are refused when `APP_ENV=production`.

Load `.env` with your editor/terminal, or `pip install python-dotenv` (Flask then reads `.env` automatically).

## Deploy on Vercel

1. Push this folder to GitHub (GEOPRAMTECHNOLOGIES account) and import it at vercel.com/new.
   Vercel detects Flask from `app.py` automatically; no `vercel.json` is needed. Files in `public/`
   (CSS, JS, images) are served from Vercel's CDN.
2. Add every variable from `.env.example` in **Project → Settings → Environment Variables (Production)**.
3. **Domains:** add `lims.geopram-technologies.co.ke` and follow Vercel's DNS instructions.
   With `APP_ENV=production`, the app sends any other host (for example the `*.vercel.app` address)
   to `PUBLIC_BASE_URL` with a 301 redirect. The M-Pesa callback path is exempt.
4. **MongoDB Atlas → Network Access:** Vercel functions do not come from one fixed IP address on the
   standard plans, so allow access from anywhere (`0.0.0.0/0`) and use a long database password.
5. **Daraja:** leave `MPESA_CALLBACK_URL` empty. The app uses
   `{PUBLIC_BASE_URL}/api/mpesa/callback/{MPESA_CALLBACK_SECRET}`.
   `DARAJA_ACCOUNT_REFERENCE` is cut to 12 characters.
6. **Gmail:** turn on 2-Step Verification for the sending account and create an App Password for `SMTP_PASSWORD`.
7. Redeploy, open `https://lims.geopram-technologies.co.ke{ADMIN_ROUTE}`, sign in with the emailed
   code, and set the rates in **GEOPRAM settings** (they start at 0 = free).
8. Set `CRON_SECRET` (and `BACKUP_ZIP_PASSWORD`). After deploying, **Settings → Cron Jobs** in Vercel
   lists `/api/cron/backup`. Open admin → Backups, choose the email and frequency, and press
   "Email a backup now" once to confirm it arrives.
9. Check `https://lims.geopram-technologies.co.ke/healthz` returns `{"ok": true}` (database reachable).

## Files

```
app.py              Flask app (Vercel entry), security headers, host redirect
core.py             env config, MongoDB, time zone, login, OTP codes, settings
mailer.py           Gmail SMTP, upload checks (emailed, never stored)
mpesa.py            Daraja STK push / query (+ local simulator)
billing.py          invoice calculation from GEOPRAM settings, mark paid
backup.py           daily/weekly/monthly backups (JSON + CSV zip) by email
scripts/restore_backup.py  restore a backup zip into MongoDB
vercel.json         daily cron for /api/cron/backup
analysis.py         results analysis (grades, pass rate, question difficulty)
routes_auth.py      register, email codes, login, reset, admin sign-in
routes_admin.py     admin console
routes_tutor.py     assessments, billing, sharing, results, courses
courses.py          learning paths (lessons, quizzes, CATs, exam), tutor + student pages
routes_inst.py      institution analytics (owner)
routes_exam.py      public assessment entry and attempt
routes_pay.py       M-Pesa pay, live status, callback, receipts
templates/          pages and emails (templates/email/)
public/static/      CSS, JS (ui, pay pop-up, protect, exam), images (WebP)
.env.example        all environment variables
```
