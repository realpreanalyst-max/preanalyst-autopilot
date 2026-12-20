# Pre-Analyst autopilot

Posts one Instagram carousel a day for @preanalyst through Instagram's official API, with no server and no monthly bill. Everything runs on free GitHub Actions.

- `content/posts.json` is the queue: 30 posts, dated Dec 26, 2026 to Jan 24, 2027.
- `rendered/` holds the finished 1080×1350 slides. They rebuild themselves when you edit a post.
- `scripts/publish.py` posts the next due carousel every evening at about 7:23 pm New York time, with a backup run at about 9:53 pm in case GitHub skips the first.
- `content/state.json` is the posting log. The workflow updates it after every post.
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

**6. Dry run.** Repo → **Actions → Post to Instagram → Run workflow**, leave **Dry run** ticked → **Run workflow**. A green run means the token works, it reached the right account, and every slide loads from its public link; the summary names the next post and its date. Nothing is posted. After that it posts on its own every evening, starting on the first post's date.

If the run is red, its summary says what to fix: a bad or expired token (make a new one, step 3.7), the account ID (step 4), images that don't load (the repo isn't public), or slides that show a different handle than the account (change `handle` in `config.json`).

## Day to day

| You want to | Do this |
| --- | --- |
| Stop posting for a while | In `config.json` set `"paused": true`. Set it back to `false` to resume. |
| Fix a typo on a slide | Edit `content/posts.json` on github.com. The slides re-render within a few minutes. |
| See what went out | `content/state.json`, or the Actions tab. GitHub emails you if a run fails. |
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
- This only uses official tools. No follow, like or comment bots: they break Instagram's terms and get accounts restricted.

## Files

```
config.json                 handle, schedule settings, call-to-action text
content/posts.json          the queue
content/state.json          the posting log
brand/                      template, CSS and fonts (SIL Open Font License)
rendered/<id>/              slide images and alt text
scripts/publish.py          posts the next carousel (standard library only)
scripts/render.py           turns posts.json into images
scripts/refresh_token.py    renews IG-type tokens (EAA tokens don't expire)
scripts/reschedule.py       re-dates the queue
.github/workflows/          the three scheduled jobs
tests/                      offline tests: python3 -m unittest discover tests
```
