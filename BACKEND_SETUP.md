# Campus Alert backend setup

The site now runs through a Flask backend with SQLite. Student registration and
login, admin login, dashboards, course-based academic notices, emergency alerts,
and notification history use the backend. SMS delivery is sent through Termii
only when its API key and sender ID are configured.

## What you need

- A GitHub account/repository connected to Render.
- A Render web service. **SQLite requires a persistent disk** mounted at
  `/var/data`; without it, data can disappear after a restart or deployment.
- A Termii account, an API key, an approved sender ID, and the Termii base URL
  shown in your account dashboard. There is no Render API key requirement for
  the manual deployment below.
- The initial admin's name, serial number, phone number, and a strong password.
  Supply these as private environment variables; do not commit them.

The app does not require you to send API keys or passwords to the developer.
Student self-registration is open, and course announcements target students who
registered for the selected course codes. The available course list comes from
registered students. The current forms collect course codes, not course titles,
faculty, or email addresses.

## Run locally (Windows PowerShell)

From the project directory:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env`: set a unique `SECRET_KEY`, the four `ADMIN_*` values, and leave the
Termii values empty until your account is ready. Start the server:

```powershell
.\.venv\Scripts\python.exe -m flask --app app run
```

Open `http://127.0.0.1:5000`. Do not open the HTML files directly from File
Explorer; the JavaScript talks to the Flask API.

## Get Termii SMS credentials

1. Create/sign in to your account at [Termii](https://termii.com/).
2. Open the [Termii dashboard](https://app.termii.com/) and find the API key
   under the API/developer settings. Keep the key private.
3. In the dashboard, find the account's **base URL**. Put that exact URL in
   `TERMII_BASE_URL`; `https://api.ng.termii.com` is only the default example.
4. Request/register a sender ID in the Termii dashboard. Wait until it is
   approved, then set it as `TERMII_SENDER_ID`. It must meet Termii's sender-ID
   rules (alphanumeric sender IDs are 3–11 characters).
5. For the `dnd` route, contact Termii support to enable DND/transactional
   routing for your account. Set `TERMII_CHANNEL=dnd` only after it is enabled.
   Otherwise use `generic`; messages sent via the generic route may not reach
   numbers on Do Not Disturb.
6. Add the values to the local `.env` or Render environment settings. Never put
   the API key in HTML/JavaScript, Git, screenshots, or chat.
7. Test with a phone number you control. The backend shows whether Termii
   accepted a message; that is **not proof** that the carrier delivered it to a
   handset.

Termii API docs: [Messaging API](https://developers.termii.com/messaging-api).
This backend makes a server-side `POST` to
`{TERMII_BASE_URL}/api/sms/send`; it sends at most 100 recipients per request.

## Deploy on Render

1. Push this repository to GitHub, then in the
   [Render dashboard](https://dashboard.render.com/) choose **New → Web
   Service** and connect the repository.
2. Configure **Runtime: Python**, **Build command:**
   `pip install -r requirements.txt`, and **Start command:** `gunicorn app:app`.
3. In the service's **Environment** settings, add:
   - `SECRET_KEY`: a freshly generated random secret (do not reuse a public or
     example value).
   - `ADMIN_NAME`
   - `ADMIN_SERIAL_NUMBER`
   - `ADMIN_PHONE_NUMBER` (international format, e.g. `+234...`)
   - `ADMIN_PASSWORD`
   - `DATABASE_PATH=/var/data/campus-alert.sqlite3`
   - `TERMII_API_KEY`, `TERMII_SENDER_ID`, `TERMII_BASE_URL`, and
     `TERMII_CHANNEL` when Termii is ready.
4. Add a **persistent disk** to the service with mount path `/var/data`. Render
   persistent disks are available on paid web services; SQLite on an ephemeral
   filesystem is not a safe production database.
5. Deploy and wait for the service to become live. Visit
   `https://<your-service>.onrender.com/api/health`; it should return
   `{"status":"ok"}`. Open the service URL and sign in using the admin values
   you configured.
6. Test student registration, sign-in, course targeting, and emergency audience
   selection before adding real recipients or enabling SMS.

Render's web-service/API is **not needed** for this setup: connect the GitHub
repository and enter environment settings in the Render dashboard. If you later
want an automated deployment workflow, a Render API key can be created in your
Render account's API-key settings, but it is not needed by this application.

Official Render guides: [Deploy Flask](https://render.com/docs/deploy-flask)
and [Persistent Disks](https://render.com/docs/disks).

## Delivery behavior and current boundaries

- With no Termii API key/sender ID, notices are saved and appear in student
  notifications, but the response explicitly reports that SMS was **not sent**.
- With Termii configured, the history records provider acceptance/failure. It
  does not receive carrier delivery reports; message acceptance is not a
  delivery guarantee.
- Admins are bootstrapped once from the `ADMIN_*` environment values. The
  initial admin row is not overwritten on later restarts.
- The academic announcement page uses the course codes students entered; the
  four sample courses in the original page are not a complete official catalog.
- Do not use the SQLite setup for high-volume concurrent workloads. If you need
  multiple application instances or larger-scale production use, migrate to a
  managed database before scaling out.
