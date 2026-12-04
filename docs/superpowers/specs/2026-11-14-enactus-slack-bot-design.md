# Enactus Slack Bot — v1 Design

Date: 2026-11-14 (revision 2)
Status: awaiting review

## Goal

Members and VPs handle event attendance, weekly hour reporting and
availability scheduling from Slack, instead of Slack polls, an Excel sheet and
LettuceMeet.

## Scope

In v1:

- Event announcements with attend / can't-attend responses and reasons
- Weekly hour totals, with an automatic end-of-week prompt
- Availability polls with a LettuceMeet-style drag grid
- Optional Google Calendar connection that fills availability automatically

Not in v1 (each can be added without reworking v1):

- AI question-answering over Slack and bot data
- Nudging members who have not answered an event or a poll
- Recording who actually showed up at an event
- VP approval of submitted hours
- Writing to the existing Excel workbook (see "Storage")

## Architecture

One Slack app, one always-on Python process with three parts:

- **Slack:** Bolt for Python in Socket Mode.
- **Web pages:** a small Flask server in the same process. It serves the
  availability grid and receives the Google sign-in callback. Slack forms
  cannot do a drag grid, and Google sign-in needs a web address to return to,
  so the bot needs a public HTTPS address.
- **Weekly timer:** a background thread that sends the end-of-week hours
  prompt.

Storage is one Google Sheet, accessed with `gspread` through a Google service
account. Google Calendar tokens are the one exception (see "Google Calendar").

Config (environment variables): `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`,
`GOOGLE_CREDENTIALS_FILE`, `SHEET_ID`, `CLUB_TIMEZONE`, `MEMBERS_CHANNEL`,
`REMINDER_DAY`, `REMINDER_HOUR`, `PUBLIC_URL`, `LINK_SECRET`,
`GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`.

### Files

| File | Purpose | Depends on |
|---|---|---|
| `app.py` | Slack commands, buttons and forms; starts the web server and the weekly timer. | Bolt, `logic`, `store`, `web` |
| `logic.py` | Pure functions: validate hours, week boundaries, rank availability slots, turn calendar busy times into free slots, sign and check personal links. No Slack or Google calls. | nothing |
| `store.py` | All Google Sheet reads and writes. The only file that knows about Sheets. | `gspread` |
| `web.py` | Flask routes: grid page, save grid, Google sign-in start and callback. | Flask, `logic`, `store`, `gcal` |
| `gcal.py` | Google sign-in, token storage, free/busy lookup. | Google API client |
| `grid.html` | The grid page: plain HTML and JavaScript, no framework. | — |
| `test_logic.py` | Tests for `logic.py`. | `logic` |
| `requirements.txt`, `.env.example`, `README.md` | Setup. | — |

`store.py` is the swap point: moving to the Excel workbook later means
rewriting this one file behind the same functions.

## Storage

One Google Sheet with these tabs. Row 1 of each tab is the header.

| Tab | Columns | Notes |
|---|---|---|
| `VPs` | `slack_user_id`, `name` | Who may run VP-only actions. Edited by hand. |
| `Events` | `event_id`, `name`, `starts_at`, `details`, `channel_id`, `message_ts`, `created_by` | One row per event. |
| `RSVPs` | `event_id`, `event_name`, `slack_user_id`, `name`, `attending`, `reason`, `updated_at` | One row per member per event. |
| `Hours` | `week_start`, `slack_user_id`, `name`, `hours`, `submitted_at` | One row per member per week. |
| `Polls` | `poll_id`, `name`, `start_date`, `end_date`, `day_start`, `day_end`, `channel_id`, `message_ts`, `created_by` | One row per availability poll. |
| `Availability` | `poll_id`, `slack_user_id`, `name`, `source`, `slots`, `updated_at` | One row per member per poll. `slots` is a comma-separated list of free half-hour start times. `source` is `manual` or `calendar`. |
| `Meta` | `key`, `value` | Bot bookkeeping, e.g. the last week a reminder was sent for. |

VPs can open, sort, chart and correct the Sheet directly, so v1 has no edit or
delete commands.

The VP list is a Sheet tab because Slack user groups are not available on the
free plan.

**Existing Excel workbook:** deferred until its location is known. If it is
on OneDrive or SharePoint and app registration is allowed, `store.py` can be
rewritten against it. Otherwise the Google Sheet stays, and can be downloaded
as `.xlsx` from Google Sheets at any time.

## Features

### Events

1. A VP runs `/event new` in a channel. A form asks for the event name, date
   and time, and details.
2. The bot posts the announcement in that channel with three buttons:
   "I can attend", "I can't attend" and "View responses". The message shows
   running counts of each answer.
3. "I can attend" records the answer and confirms privately.
4. "I can't attend" opens a form asking for a reason. The reason is required.
   The answer is recorded only when the form is submitted.
5. A member can change their answer at any time; the later answer replaces
   the earlier one.
6. "View responses" is VP only. It privately shows three lists: attending,
   not attending with each reason, and no response yet.

Rules:

- Reasons are visible only to VPs: in "View responses" and in the Sheet.
  The channel sees counts only.
- "No response yet" means a human member of the announcement channel with no
  recorded answer.

### Hours

Members report one number per week: total hours spent on Enactus activities.
There is no description and no breakdown.

- A week runs Monday to Sunday in `CLUB_TIMEZONE`.
- **Weekly prompt:** at `REMINDER_HOUR` on `REMINDER_DAY` (default Sunday
  18:00) the bot sends each human member of `MEMBERS_CHANNEL` a direct
  message with a "Submit hours" button. The button opens a form with one
  number field and records the answer against the week the prompt was sent
  for, however late it is pressed.
- `/hours submit <number>` — records the caller's total for the current week
  without waiting for the prompt.
- `/hours me` — the caller's total for the current week and for the semester
  to date, shown privately.
- `/hours report` — VP only. Every member's total for the current week and
  overall, plus who has not submitted this week.

Rules:

- The number must be between 0 and 168; decimals allowed. Zero is a valid
  answer.
- Submitting again for the same week replaces the earlier number.
- The last week prompted is stored in `Meta`, so a restart neither repeats
  nor skips a prompt. If the bot was down at the scheduled time, it sends
  the prompt when it next starts, provided that week has not been prompted.

### Availability

1. A VP runs `/availability new`. A form asks for the poll name, start date,
   end date, earliest time and latest time.
2. The bot posts a message with two buttons: "Add my availability" and
   "Show best times".
3. "Add my availability" privately gives the member a personal link to the
   grid page.
4. The grid shows days across and half-hour rows down. The member drags to
   paint the times they are free, by mouse or touch, and presses Save. The
   same page shows the group view: each cell shaded by how many people are
   free, with names on hover or tap.
5. Reopening the link shows the member's saved choices for editing.
6. "Show best times" privately shows the top five slots by number of people
   free, with names. Ties are ordered by earliest date and time.

Rules:

- A poll covers at most 14 days.
- All times are in `CLUB_TIMEZONE`.
- A personal link is signed for one member and one poll, so it cannot be
  altered to submit as someone else. Anyone holding the link can edit that
  member's availability for that poll only.

### Google Calendar (optional, per member)

A member who connects Google Calendar never has to fill in a grid again.

- The grid page has a "Connect Google Calendar" button. It sends the member
  through Google sign-in, which grants the bot free/busy access only: the
  bot sees when the member is busy, never event titles or details.
- From then on, whenever a poll is created, the bot fills that member's
  availability as every half-hour in the poll window that is not busy on
  their calendar. The row is marked `calendar`.
- Calendar-filled rows are refreshed whenever "Show best times" or the grid's
  group view is opened, so later calendar changes are picked up.
- If the member edits the grid by hand and saves, the row becomes `manual`
  and is no longer refreshed for that poll.
- `/calendar disconnect` deletes the member's token.

Token storage: Google tokens are kept in a file on the bot's host
(`tokens.json`), never in the Sheet, because VPs can read the Sheet. If the
host loses its disk, members reconnect.

Known risks, to be checked before this part is built:

- Google shows an "unverified app" warning during sign-in and caps an
  unverified app at 100 users. Removing both requires Google's verification
  process.
- University Google accounts may block sign-in to apps the school has not
  approved. If so, only personal Google accounts can connect.

This part is built last, so events, hours and the grid do not wait on it.

## Permissions

VP-only actions (`/event new`, "View responses", `/hours report`,
`/availability new`) check the caller's Slack user ID against the `VPs` tab.
Anyone else gets a private "VPs only" reply. The tab is re-read on each check,
so edits take effect at once.

Slack scopes: `commands`, `chat:write`, `im:write`, `users:read`,
`channels:read`, `groups:read`. Socket Mode needs an app-level token with
`connections:write`.

## Error handling

- Slack requires a reply within 3 seconds. Every handler acknowledges first,
  then writes to the Sheet, then confirms to the user.
- The bot never confirms an answer, an hours total or a saved grid until the
  Sheet write has succeeded. On failure the user sees "Not saved, please try
  again".
- Google limits Sheet writes to roughly 60 per minute. Writes are retried
  with a short backoff for up to 30 seconds before reporting failure.
- A weekly prompt that fails to reach one member is logged and does not stop
  the prompts to the others.
- If a calendar lookup fails for a member, their last saved availability is
  kept and the results note that it may be out of date.
- An invalid or tampered grid link shows an error page and saves nothing.
- Invalid command text gets a private reply showing the correct usage.

## Testing

- `test_logic.py` covers: hours validation (valid, zero, negative, over 168,
  non-number); week boundaries across a timezone and a year end; whether a
  prompt is due given the last week sent; slot ranking including ties and an
  empty poll; busy times to free slots, including events that span days or
  fall outside the poll window; link signing and rejection of altered links.
- Slack flows, the grid page on desktop and phone, and Sheet writes are
  tested by hand in a free test Slack workspace with a test Sheet before
  installing in the Enactus workspace.

## Setup needed from the club

- Permission to install a custom app in the Enactus Slack workspace.
- A Google account to own the Sheet, the service account and the sign-in
  app.
- A host that keeps the process running and gives it a public HTTPS address.

## Open items

- Where the existing Excel workbook lives, and its column layout.
- Which host runs the bot.
- Whether university Google accounts can sign in to an unapproved app.
