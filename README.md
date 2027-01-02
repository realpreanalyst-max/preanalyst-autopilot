# Pre-Analyst autopilot

Posts two Instagram reels a day (midday and late afternoon) for @realpreanalyst through Instagram's official API, with no server and no monthly bill. Everything runs on free GitHub Actions.

- `content/posts.json` is the queue: 30 posts, dated Dec 23, 2026 to Jan 21, 2027.
- `rendered/` holds the finished 1080×1350 slides. They rebuild themselves when you edit a post.
- `scripts/publish.py` posts the next carousel when someone runs **Post to Instagram** by hand. Its nightly schedule stopped on January 1, 2027: the first nine carousels reached 5 to 13 people each. The comment in `.github/workflows/post.yml` says how to bring it back.
- `content/state.json` is the posting log. The workflow updates it after every post.
- `scripts/dm_bot.py` answers comments every hour: anyone who comments TIMELINE or PLAYBOOK gets the matching Gumroad link by DM, once. GPA, WEAKNESS, EMAIL, QUESTIONS, SUPERDAY and TECHNICALS each send a free card, written out in the DM, with the Playbook link under it. Those six are everyday words, so they count only when the comment says nothing else.
- It works with the token new Meta apps get (Unified login, starts with `EAA`, never expires) and with older Instagram-login tokens (start with `IG`, refreshed weekly by a job).

## Setup, once (about 45 minutes)

You do these steps yourself because they involve your logins and passwords.

**1. Instagram account.** Create it in the Instagram phone app (new accounts made on a phone look more normal to Instagram). Then: profile → ☰ → **Account type and tools** → **Switch to professional account** → category **Education** → **Creator**. Skip the contact and Facebook Page steps.
Name `Pre-Analyst / IB Recruiting`, bio and profile picture from the launch plan (`assets/profile.jpg`).

**2. GitHub repo.** It must be **public**: Instagram fetches each image from a public URL. Nothing secret lives in the repo; tokens go in GitHub Secrets. Use a GitHub account made with the brand email if you don't want your own name on a public repo.

With GitHub Desktop (easiest): **File → Add local repository** → choose this folder → click **create a repository** in the message → leave README, Git ignore and License as they are → **Create repository** → **Publish repository** → untick **Keep this code private** → **Publish repository**.

Or from a terminal:

```bash
cd preanalyst-autopilot
git init && git add . && git commit -m "Pre-Analyst autopilot"
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/preanalyst-autopilot.git
git push -u origin main
```

(With the GitHub CLI: `gh repo create preanalyst-autopilot --public --source . --push`.)

**3. Meta token (Unified login).** Since late October 2026, new Meta apps only offer *API setup with Unified login*, which needs a business portfolio.

1. business.facebook.com → create a business portfolio (a name without symbols, such as `Pre Analyst`).
2. In it: **Settings → Accounts → Instagram accounts → Add** → log in as the brand account.
3. developers.facebook.com → **My Apps → Create app**. Use case: **Manage messaging & content on Instagram**. Business: the portfolio from step 1. App names can't contain "Instagram", "IG" or "Facebook".
4. In the app: **Use cases → Customize** (Instagram) → **API setup with Unified login**.
5. **1. Configure your app → Create new configuration**: Login variation **General**, Access token **System-user access token**, Expiration **Never**; keep `instagram_basic` and `instagram_content_publish`; pick the Instagram account if it asks.
6. **2. Generate access tokens → Add account** → role **Instagram Tester** → the account's username → Add. Accept the invite at instagram.com in a browser (not the app): Settings → Website permissions → Apps and websites → Tester invites. Skip this if the account already shows in the table.
7. Click **Generate token** next to the account, finish the prompts and copy the token (starts with `EAA`; Meta shows it once). Also copy the long number under the username in that table (17 digits, starts `1784`): the Instagram account ID.

**4. Add them to GitHub.** Repo → **Settings → Secrets and variables → Actions → New repository secret**:
- `IG_ACCESS_TOKEN` = the token
- `IG_USER_ID` = the account ID

**5. Only if your token starts with `IG`** (an older app with *API setup with Instagram login*): those tokens last 60 days. Create a fine-grained token at github.com/settings/personal-access-tokens with access to only this repository and the permission **Secrets: Read and write**, and save it as a third secret, `GH_PAT`. The "Refresh Instagram token" job then renews the Instagram token every Monday. With an `EAA` token, skip this; that job just reports there's nothing to refresh.

**6. Dry run.** Repo → **Actions → Post to Instagram → Run workflow**, leave **Dry run** ticked → **Run workflow**. A green run means the token works, it reached the right account, and every slide loads from its public link; the summary names the next post and its date. Nothing is posted. 

If the run is red, its summary says what to fix: a bad or expired token (make a new one, step 3.7), the account ID (step 4), images that don't load (the repo isn't public), or slides that show a different handle than the account (change `handle` in `config.json`).

**7. Keyword DMs.** Every post ends with "Comment TIMELINE" or "Comment PLAYBOOK". The *Answer keyword comments* job sends the link by private reply, once per comment, within an hour. It ships switched off (`"dm": {"enabled": false}` in `config.json`) until the token can read comments and send messages:

1. In the Meta app: **Use cases → Customize → API setup with Unified login → your configuration**, add `instagram_manage_comments` and `instagram_manage_messages`, then **Generate token** again and paste the new token into the `IG_ACCESS_TOKEN` secret.
2. In the Instagram app: **Settings → Messages and story replies → Message controls → Connected tools → Allow access to messages**: on.
3. **Actions → Answer keyword comments → Run workflow** with **Dry run** ticked. Green means it can read comments and lists who would get a DM.
4. Set `"enabled": true` under `"dm"` in `config.json`.

The links, the DM text and the rotating public replies are in `config.json` under `"dm"`. It sends one DM per person per post. It replaces ManyChat: don't run both, or people get two DMs. Instagram allows one private reply per comment, within 7 days of the comment, so a comment made while the job was off still gets its DM if the job is turned on within the week. `content/dm_state.json` logs which comments were answered, by id only.

## Day to day

| You want to | Do this |
| --- | --- |
| Stop posting for a while | In `config.json` set `"paused": true`. Set it back to `false` to resume. |
| Fix a typo on a slide | Edit `content/posts.json` on github.com. The slides re-render within a few minutes. |
| See what went out | `content/state.json`, or the Actions tab. GitHub emails you if a run fails. |
| See which comments got a DM | `content/dm_state.json`, or the *Answer keyword comments* runs in the Actions tab. |
| Change the DM text or links | Edit `"dm"` in `config.json`. `{TIMELINE}` and `{PLAYBOOK}` in a message become the links. |
| Move the schedule | `python3 scripts/reschedule.py --start 2027-01-02` (add `--every 2` for every other day). |
| Post something now | Actions → Post to Instagram → Run workflow, untick Dry run, type the post id. |
| Add more posts | Append to `content/posts.json` in the same format, or ask Claude for the next 30. |

Rules the autopilot follows: one post a day at most, oldest due date first. A post's date is the earliest it can go out, so if the autopilot starts late it works through the backlog one a day. A post with an `expires` date (p02 has one) is skipped, never posted late.

## Writing a post

Each post in `content/posts.json` has an `id`, a `date`, optional `expires`, a `pillar` (shown on the cover), `slides`, a `caption` and up to 5 `hashtags`. Instagram allows 10 slides per carousel.

Slide types:

| type | fields |
| --- | --- |
| `cover` | `kicker`, `title`, `sub`, optional `"theme": "light"` |
| `point` | `kicker`, optional `num`, `title`, `body`, `note` |
| `template` | `kicker`, `title`, `subject`, `mail`, `note` (an email in a card; `[brackets]` get highlighted) |
| `compare` | `kicker`, `title`, `left_label`, `right_label`, `rows` of `[weak, strong]` |
| `timeline` | `kicker`, `title`, `rows` of `[when, what]` |
| `table` | `kicker`, `title`, `header`, `rows` |
| `cta` | `keyword`: `TIMELINE` or `PLAYBOOK` (text comes from `config.json`) |

Text markup: `==words==` gets the lime highlight, `**words**` is bold, lines starting with `- ` become bullets, a blank line starts a new paragraph. Text shrinks to fit; if the renderer warns that a slide still overflows, cut words.

To render on your own computer: `pip install -r requirements-render.txt`, then `python3 scripts/render.py --sheet grid.jpg` (needs Google Chrome or `playwright install chromium`).

## Limits worth knowing

- Instagram's API takes JPEG only, between 4:5 and 1.91:1, up to 10 items per carousel, and 100 API posts per 24 hours.
- Instagram caps hashtags at 5 per post.
- Licensed music can't be added through the API. If you repost a carousel as a Reel with trending audio, do it in the app.
- This only uses official tools. No follow, like or comment bots: they break Instagram's terms and get accounts restricted. The DM job only messages people who asked for the link, once, through Instagram's private-reply API.

## Reels

`reels/queue.json` lists reels to post, in order. Each has a folder with `reel.mp4` and `caption.txt`. The *Post reels* job checks every hour, and posts the next one with Instagram's AI label: one for each of the `times` in that file (New York time), at least 3 hours apart. While Meta refuses the token it waits and tries again, so nothing is lost. To stop it, set `"paused": true` in `config.json`.

## Files

```
config.json                 handle, schedule settings, call-to-action text
content/posts.json          the queue
content/state.json          the posting log
content/dm_state.json       which keyword comments got a DM (comment ids only)
brand/                      template, CSS and fonts (SIL Open Font License)
rendered/<id>/              slide images and alt text
scripts/publish.py          posts the next carousel (standard library only)
scripts/dm_bot.py           DMs the link to TIMELINE and PLAYBOOK comments (standard library only)
scripts/render.py           turns posts.json into images
scripts/refresh_token.py    renews IG-type tokens (EAA tokens don't expire)
scripts/reschedule.py       re-dates the queue
.github/workflows/          the four scheduled jobs
tests/                      offline tests: python3 -m unittest discover tests
```
