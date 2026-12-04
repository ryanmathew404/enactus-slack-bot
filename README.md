# Enactus Slack Bot

Event RSVPs, weekly hours and availability polls for Enactus, inside Slack.
Data lives in a Google Sheet that VPs can open directly.

## Commands

| Command | Who | What it does |
|---|---|---|
| `/event` | VPs | Posts an event announcement with attend / can't-attend buttons |
| `/hours` | VPs | Posts an @channel message with a Submit hours button for this week |
| `/hours` | Members | Opens the form to enter your total hours for this week |
| `/hours submit <number>` | Everyone | Records your total Enactus hours for this week |
| `/hours me` | Everyone | Shows your hours this week and in total |
| `/hours report` | VPs | Everyone's hours, and who has not submitted this week |
| `/availability` | VPs | Posts an availability poll |
| `/vp add @person` | VPs | Makes someone a VP (`/vp list` shows them) |
| `/calendar disconnect` | Everyone | Removes your Google Calendar connection |

Every week the bot messages each member of the members channel asking for
their hours. VPs are the people listed in the Sheet's `VPs` tab.

## Setup

1. Install Python 3.11 or newer, then:

   Windows:

   ```bash
   python -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   ```

   macOS / Linux:

   ```bash
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env` and fill it in. Besides the tokens below it
   holds `CLUB_TIMEZONE` (for example `America/New_York`),
   `GOOGLE_CREDENTIALS_FILE` (the service-account key file), `PORT` (default
   8080), and the optional automatic weekly DM: `WEEKLY_REMINDER=on` turns it
   on (it is off by default; VPs use `/hours` instead),
   `REMINDER_DAY` (0 = Monday ... 6 = Sunday) and `REMINDER_HOUR` (0-23). The
   weekly prompt asks about the week that contains `REMINDER_DAY`, so choose
   the end of the week (the default is Sunday 18:00).
3. **Google Sheet:** create a Sheet; create a Google Cloud service account with
   the Sheets API enabled; save its JSON key as `service-account.json`; share
   the Sheet with the service account's email as Editor. Set `SHEET_ID`. The
   Sheet should use an English (US) locale (File > Settings).
4. **Slack:** at api.slack.com/apps create an app from `slack-manifest.yml`.
   Generate an app-level token with `connections:write` (`SLACK_APP_TOKEN`),
   install the app (`SLACK_BOT_TOKEN`), and invite the bot to every channel it
   will post in. Set `MEMBERS_CHANNEL` to the ID of the channel whose members
   should get the weekly hours prompt.
5. **Google Calendar (optional):** enable the Calendar API, configure the OAuth
   consent screen, add the `calendar.freebusy` scope, create an OAuth web
   client with redirect URI `<PUBLIC_URL>/gcal/callback`, and set
   `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`. If both are
   blank, Google Calendar is switched off. Choose the consent screen's
   publishing status:
   - **In production**, without Google verification: members see a warning
     screen at sign-in, the app is capped at 100 users for the life of the
     Google project, and connections do not expire.
   - **Testing**: no warning screen, but every member must be listed as a test
     user (up to 100), and connections expire after 7 days; members reconnect
     from the grid.
6. Set `LINK_SECRET` to a long random string and `PUBLIC_URL` to the address
   members will reach the bot at. The process must sit behind an HTTPS address
   that matches `PUBLIC_URL` exactly.
7. Add each VP's Slack member ID to the Sheet's `VPs` tab.

## Running

```bash
python app.py
```

The process must stay running, be reachable at `PUBLIC_URL` over HTTPS, and
keep `tokens.json` between restarts. If `tokens.json` is lost, members
reconnect their calendars; nothing else is affected.

### On Railway

The start command (`python app.py`) is set in the service's **Settings →
Deploy → Custom Start Command**; `.railwayignore` keeps `.env` and the key
file out of the upload.

1. Install the CLI (`npm i -g @railway/cli`), then `railway login`.
2. In this folder: `railway init` (new project), then `railway up`.
3. In the service's **Settings → Networking**, click **Generate Domain**.
4. In **Variables**, add every value from `.env` except
   `GOOGLE_CREDENTIALS_FILE` and `PORT` (Railway sets `PORT`). Paste the whole
   key file's contents into `GOOGLE_CREDENTIALS_JSON`, and set `PUBLIC_URL` to
   the generated `https://...up.railway.app` address.
5. Railway redeploys when variables change. Check **Deployments → Logs** for
   `Bolt app is running!`.

Run only one copy per Slack app: if the bot is also running on your computer
with the same tokens, stop it.

## Tests

```bash
python -m pytest -q
```

## Files

| File | Purpose |
|---|---|
| `app.py` | Slack commands, buttons, forms; weekly timer; starts everything |
| `logic.py` | Pure decision logic |
| `store.py` | Google Sheet reads and writes (the only file to change to use another store) |
| `web.py`, `grid.html` | Availability grid and Google sign-in pages |
| `gcal.py` | Google Calendar sign-in and free/busy lookups |
| `test_*.py` | Automated tests |
| `slack-manifest.yml` | Slack app definition |

## Known limits

- Events record who said they would attend, not who showed up.
- Availability is in 30-minute blocks and a poll covers at most 14 days.
- A personal grid link lets anyone holding it edit that member's availability
  for that one poll.
- An unverified Google app shows a warning screen at sign-in and is limited to
  100 users for the life of the Google project. Removing both requires
  Google's verification review.
- The bot refuses to save if a VP renames, reorders or inserts columns in the
  Sheet's header rows, until the header is restored. Extra columns to the
  right are fine.
- Any Slack workspace member can submit hours; the members channel only
  decides who receives the weekly prompt.
- Anyone who has a member's grid link can also connect a Google calendar under
  that member's name, so links must not be shared.
- Calendar availability is rechecked at most every 10 minutes.
- A new semester starts cleanly by clearing the `Hours` tab below its header.

## Not yet verified

The Slack, Google Sheet and Google Calendar flows have only been tested with
automated tests and stand-ins, not against live services. Make these checks
first:

- `/event` reads the form's date and time correctly.
- `/availability` reads its date and time pickers correctly.
- Posting in a channel the bot is not in produces the "invite me" message.
- A real Sheet stores Slack message timestamps and IDs unchanged.
- A real Google sign-in fills the grid.
- Dragging on the grid works on a real phone.
- The weekly direct-message prompt arrives and its form saves hours.
- View responses and Show best times reply as expected.
- The Google free/busy lookup returns real busy times.
- Direct messages from the bot appear in its Messages tab.
