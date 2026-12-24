# AutoReels AI

An open-source agent that, every day and without your phone: finds a fresh topic, writes a script, makes a
vertical Reel (stock footage + AI voice + subtitles + music, edited with FFmpeg), writes the caption and hashtags,
and publishes it to your Instagram **Creator/Business** account through Instagram's **official API** (Instagram
Login, **no Facebook Page**). It runs on **GitHub Actions**.

## Honest status: what has and has not been tested

| Part | Status |
|---|---|
| FFmpeg video build (9:16, H.264/AAC, subtitles incl. Hindi, title card, gradient fallback, music) | **Tested** with synthetic inputs; 1080x1920, 15-30 s, frames inspected |
| Topic dedupe, job resume, failure handling, no-double-post logic | **Tested** (53 automated tests) |
| Instagram client logic (container, status polling, publish, error classes, lost-response recovery) | **Tested only against a mock server that I wrote from Meta's docs** |
| Gemini, Groq, Pexels, Pixabay, Edge TTS, Google Trends, Wikipedia, real Instagram, GitHub raw hosting | **NOT tested live** (blocked in the build environment). First real run is the real test. |

So: do the setup below, run **Doctor**, then a **dry run**, then one real post, before trusting the schedule.

## Limits you should know

* **Instagram needs a public URL for the video.** Meta documents publishing by `video_url`.
  AutoReels pushes each video to a throw-away `media` branch of your repo and gives Instagram the
  `raw.githubusercontent.com` link. **Your repository must be public.** (Meta's file-upload route is documented
  only for Facebook Login, so it is not used.) If Instagram rejects that URL type, the run fails with a clear error.
* **Meta developer app is required (free).** It needs a Facebook login to open developers.facebook.com
  (a normal profile is enough; **no Page**). Your Instagram account is added as a tester. Meta's screens change;
  follow the on-screen names and the docs link below if a label differs.
* **Token lifetime.** New Meta apps use *Unified Login* (host `graph.facebook.com`): the dashboard token is a system-user
  token that Meta documents as never expiring, so the weekly refresh job just records that and does nothing. If you use the
  older Instagram Login instead, set the variable/secret `IG_GRAPH_BASE=https://graph.instagram.com`; that token lasts
  60 days and the weekly job refreshes it (saving it needs the optional `GH_PAT` secret).
* **Instagram limits:** 50 API-posted items per 24 h (default here: 1/day).
* **Free tiers change.** Gemini/Groq quotas and model names are changed by their owners. The code tries several
  model names; override with repo Variables `GEMINI_MODEL` / `GROQ_MODEL`. One run uses ~3-5 LLM calls.
* **Edge TTS is unofficial** (it uses Microsoft Edge's read-aloud service). It can be blocked on cloud IPs; the code
  falls back to gTTS (also unofficial), then espeak-ng (robotic). Check `tts` in the log of your first run.
* **Music:** by default a synthesized ambient pad (copyright-free by construction). Add your own licensed tracks
  to `assets/music/` for better music. No copyrighted music is downloaded.
* **Footage:** Pexels/Pixabay videos are free to use under their own licences (no attribution needed; do not resell
  unmodified clips). Creator and page URL of each clip are saved in `data/posts.jsonl`. Check their licence pages.
* **Accuracy and reach are not guaranteed.** The AI can state wrong facts (it is given Wikipedia text and told to be
  conservative, but there is no human review). Fully automated, stock-footage-plus-TTS accounts may get low reach
  or be treated as unoriginal by Instagram. Meta may also ask you to label AI-generated content. You are responsible
  for what your account posts. Consider watching the first weeks.
* **GitHub scheduling is best-effort**: cron runs can start late or (rarely) be skipped; a second daily trigger acts
  as a safety net. In public repos GitHub disables schedules after 60 days of *no repo activity*; the daily data commit
  counts as activity. Actions minutes are free for public repos.
* **Notifications:** failures open a GitHub Issue (GitHub mobile app notifies you), GitHub emails failed runs, and
  optionally **ntfy** (free Android app) or Telegram push messages.

## Setup from an Android phone (about 30-45 minutes)

Use Chrome on Android. For GitHub Settings pages, tap the **⋮ menu > Desktop site** if a page looks cut down.

### 1. Repository
1. Put these files in your GitHub repository (see "Getting the files into GitHub" below).
2. Repo **Settings > General > Danger zone > Change visibility > Public** (needed for the video link).
3. **Actions tab** > enable workflows if GitHub asks.
4. Settings > Actions > General > Workflow permissions: **Read and write permissions** > Save.

### 2. Free API keys
* **Gemini**: https://aistudio.google.com/apikey > Create API key. (`GEMINI_API_KEY`)
* **Groq** (optional backup): https://console.groq.com/keys (`GROQ_API_KEY`)
* **Pexels**: https://www.pexels.com/api/ > request a key (`PEXELS_API_KEY`)
* **Pixabay** (optional): https://pixabay.com/api/docs/ (`PIXABAY_API_KEY`)

### 3. Instagram (official API, no Facebook Page)
1. Your Instagram must be **Professional (Creator)**: Instagram app > Settings > Account type and tools.
2. Open https://developers.facebook.com > log in > **My Apps > Create App**. Choose the use case for
   *Instagram / "Manage messaging & content on Instagram"* (wording varies), app type **Business**.
3. In the app dashboard open **Instagram > API setup with Instagram login**.
4. Add your Instagram account under *Generate access tokens* (add as **Instagram tester** if asked) and accept the
   invitation in Instagram: Settings > Website permissions > Apps and websites > Tester invites (or instagram.com
   on the web).
5. Tap **Generate token**, sign in, allow `instagram_business_basic` and `instagram_business_content_publish`.
   Copy the **access token** (`IG_ACCESS_TOKEN`) and your **Instagram user ID** (`IG_USER_ID`).
6. Keep the app in **Development mode**: publishing to your own tester account does not need App Review.
Docs: https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login

### 4. GitHub Secrets
Repo > Settings > Secrets and variables > Actions > **New repository secret**. Names and meaning are in
[docs/SECRETS.md](docs/SECRETS.md). Minimum: `GEMINI_API_KEY` (or `GROQ_API_KEY`), `PEXELS_API_KEY`,
`IG_USER_ID`, `IG_ACCESS_TOKEN`. Strongly recommended: `NTFY_TOPIC`, `GH_PAT`.

### 5. Phone alerts (free)
Install **ntfy** from Play Store / F-Droid, subscribe to a long random topic name, and put the same name in the
`NTFY_TOPIC` secret. (Anyone who knows the topic name can read it: make it long and random.)

### 6. Verify, in this order
1. **Actions > Doctor (check setup) > Run workflow.** Every line should say PASS. Fix FAILs first
   ([docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)). It posts nothing.
2. **Actions > Daily Reel > Run workflow** with **dry_run = true**. When it finishes open the run > **Artifacts >
   autoreels-output** and watch the video. Check the log for `TTS:` (engine used) and the clip lines.
3. **Run workflow** with dry_run = false. A Reel is posted. Check Instagram.
4. Done: it now runs every day at 18:00 IST (plus a 22:00 IST safety run). Change times in
   `.github/workflows/daily-reel.yml` (cron is UTC).

## How it works

```
 trend signals (Wikipedia, Google Trends, Hacker News) ─┐
 data/history.json (never repeat) ──────────────────────┤
                                                        ▼
 Gemini/Groq picks topic -> script (hook, scenes, ending) -> caption + hashtags
        │ Wikipedia text grounds the facts
        ▼
 Edge TTS voice + word timings -> Pexels/Pixabay clips per scene -> FFmpeg:
        scenes + subtitles + title card + voice + music -> 1080x1920 MP4
        ▼
 push to `media` branch -> Instagram container (REELS, video_url) -> poll FINISHED -> media_publish
        ▼
 data/posts.jsonl + data/history.json committed to the repo; failures -> Issue + ntfy
```

Safety rules built in: a topic is reserved the moment it is chosen (never reused, even if the job fails);
every job is saved stage by stage and **resumed** (no new LLM calls) by the next run; max 3 attempts, then "dead"
and you are told; before any retry the code asks Instagram whether the Reel is already live, so a lost response
cannot cause a duplicate; one post per day guard; a workflow-wide lock prevents overlapping runs.

## Android control app (optional APK)

A small phone app in `android-app/` (Hinglish UI) to control everything without opening GitHub: Doctor / Dry run /
Post now / Token refresh buttons, today's status, recent runs, published Reels and failures, edit `config.yaml`,
and an ON/OFF switch for the daily schedule. It talks only to `api.github.com` with a token you give it.

**Get the APK (built free in the cloud):**
1. Repo > **Actions > Build Android app (APK) > Run workflow**. Takes ~5-10 minutes.
2. On your phone open repo > **Releases > "AutoReels Control (APK)"** and download `AutoReelsControl.apk`
   (or Actions run > Artifacts). Allow "Install unknown apps" for your browser, then install.
3. In the app > **Settings**: enter `username/repo` and a **fine-grained GitHub token** limited to this one repo with
   *Actions: Read & write*, *Contents: Read & write*, *Metadata: Read*. (Make a separate token; do not reuse `GH_PAT`.)

Status: the app's logic is unit-tested (7 tests) and the Android project generation was checked, but the APK itself
has **not been built or run on a phone yet**. It is a debug-signed APK (fine for personal use, not for Play Store).
The token is stored inside the app on your phone; use a short expiry and remove it from Settings if you lose the phone.

## Customise (edit `config.yaml` in the GitHub mobile site)
Niche, audience, languages (`en`, `hi`), voices, hashtag count, length (15-30 s), music volume, topics to avoid,
posts per day. Add `assets/music/*.mp3` (music you are licensed to use) to replace the synthesized pad.

## Commands (also usable locally with FFmpeg + keys in env vars)
```
python -m autoreels doctor            # check everything, posts nothing
python -m autoreels run --dry-run     # build a video only (out/<job>/reel.mp4)
python -m autoreels run               # build and post
python -m autoreels status            # recent posts and unfinished jobs
python -m autoreels refresh-token
python -m pytest                      # 53 offline tests
```

## Logs
`data/posts.jsonl` (every event: topic selected, container created, published, failed, with title, caption, hashtags,
Instagram ids, clip credits), `data/history.json` (topics), `data/jobs/*.json` (full job state). Each run also writes
a summary on the run page.

## Getting the files into GitHub from Android
The GitHub mobile website cannot unzip archives. Easiest options: (a) ask Claude (me) to push the files to your
repository directly if you give the repo name, (b) on the repo page tap **Add file > Upload files** and select the
extracted files (hidden folder `.github/workflows/` needs the 4 YAML files added via **Add file > Create new file**
with the name `.github/workflows/daily-reel.yml`, pasting the contents), or (c) use the GitHub web editor
(press `.` on a repo page, desktop site) or the free Termux app with `git`.

## License
MIT. Stock footage and any music you add remain under their own licences.
