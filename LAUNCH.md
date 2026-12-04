# Launch checklist: Enactus workspace

Do these in order once the Enactus Slack has room for one more app.

## 1. Railway (before touching anything else)

1. **Plan:** make sure the Railway project is on the Hobby plan (about $5/month).
   The free trial ends about 30 days after sign-up, and the bot stops with it.
2. **Start command:** done (Custom Start Command `python app.py`;
   `railway.json` removed).

## 2. Google Sheet

1. Create a new blank Google Sheet for the real data (File → Settings → locale
   United States).
2. Share it as **Editor** with
   `enactus-bot@project-112c1504-a322-4668-9a4.iam.gserviceaccount.com`
   (untick "Notify people").
3. Copy its ID: the part of the address between `/d/` and `/edit`.

## 3. Slack app

1. api.slack.com/apps → **Create New App → From a manifest** → pick the
   **Enactus** workspace → **YAML** tab → paste `slack-manifest.yml`
   (optionally delete the three `/calendar` lines first) → Create.
2. **Basic Information → Display Information:** add the logo (square PNG/JPG,
   512–2000 px) and Save.
3. **Basic Information → App-Level Tokens → Generate Token and Scopes:** name
   `socket`, scope `connections:write`, Generate. Keep the `xapp-...` token.
4. **Install App → Install to Enactus → Allow.** Keep the **Bot User OAuth
   Token** (`xoxb-...`). If admin approval is required, the workspace owner
   approves it first.
5. In Slack, in the members channel: `/invite @Enactus Bot`. Click the channel
   name and copy the **Channel ID** at the bottom (starts with `C`).

## 4. Point Railway at Enactus

In Railway → the service → **Variables**, replace these four and click
**Deploy**:

| Variable | New value |
|---|---|
| `SLACK_BOT_TOKEN` | the Enactus `xoxb-...` token |
| `SLACK_APP_TOKEN` | the Enactus `xapp-...` token |
| `MEMBERS_CHANNEL` | the Enactus channel ID |
| `SHEET_ID` | the new Sheet's ID |

(Or put the four lines in a file named `.env.enactus` in this folder and ask
Claude to load them. Never paste tokens into chat.)

After a minute: **Deployments → View logs** should show `Bolt app is running!`.
The new Sheet now has its tabs.

## 5. VPs

Put **your own** member ID in the Sheet's **VPs** tab once (Slack profile → ⋮
→ Copy member ID). Then add the others from Slack: `/vp add @name @name`.

## 6. Test, then announce

As a VP, in the members channel:
- `/event` → post a test event, press the buttons, then delete the post.
- `/availability` → post a test poll, add availability, Show best times, then
  delete the post.
- Skip `/hours` here: as a VP it pings the whole channel. Use `/hours me`.

Then clear the test rows from the Sheet (keep the header rows and VPs) and
pin a short how-to in the channel.

## Afterwards

- Your personal workspace is no longer served by Railway. To test changes
  there, run the bot on your computer (`.venv\Scripts\python app.py`), whose
  `.env` still has the personal workspace's values.
- Code changes go live with `railway up` from this folder.
