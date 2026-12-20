# Testing and troubleshooting

Always start with **Actions > Doctor (check setup)**. Each line is PASS/FAIL with the reason.

## Test order
1. Doctor (no posting)  2. Daily Reel with `dry_run=true`, watch the Artifact video  3. Real run  4. Wait for the schedule.
Tests of the code itself: **Actions > Tests** (runs 53 offline tests) or `python -m pytest` locally.

## Where to look
Run page > failed step log. Run page > **Summary** (title, link, status). `data/posts.jsonl` for history.
Open Issues titled "AutoReels failure". The failed job is in `data/jobs/<id>.json` and is retried automatically.

## Common problems
| Symptom | Cause / fix |
|---|---|
| Doctor: `LLM ... All LLM providers failed` | Wrong/missing key, or free quota used up (429). Try the other provider key; set Variable `GEMINI_MODEL` to a model listed in AI Studio. |
| Doctor: Pexels FAIL 401/403 | Wrong `PEXELS_API_KEY`. |
| Doctor: Edge TTS FAIL | Microsoft blocked the runner IP or the service changed. The run falls back to gTTS/espeak (lower quality). Re-run later. |
| Doctor: Instagram `code=190` | Token expired/invalid. Meta dashboard > Generate token again, update `IG_ACCESS_TOKEN`. |
| Instagram `code=10` / permission | Missing `instagram_business_content_publish`; regenerate the token and approve both permissions; make sure your account is an app tester (accepted). |
| Doctor: "repository is PRIVATE" | Make the repo public (Instagram must download the video). |
| Run: `Hosted video never became reachable` | Repo private, or branch protection blocks the `media` branch, or Workflow permissions are read-only (Settings > Actions > General). |
| Instagram error subcode 2207026 / "unsupported format" | Video rejected. Check the dry-run video plays; open an issue with the log. |
| 2207003 / timeout downloading media | Instagram could not fetch the raw GitHub URL in time; it is retried on the next run. If it always happens, raw hosting is not accepted for you: tell me and a different host can be added. |
| `2207042` / rate limit | Daily API publishing limit; retried later automatically. |
| Hindi subtitles show boxes | Font missing. The workflows install `fonts-noto-core`; locally install a Devanagari font. |
| No Reel posted today, no error | A Reel was already posted today (guard), or the schedule was skipped: the 22:00 IST run covers it. Use **Run workflow** with `force`. |
| Job marked `dead` | 3 failed attempts. The topic stays blocked. Read the Issue/ntfy message, fix the cause, then Run workflow (a new topic is created). |
| Scheduled runs stopped | GitHub disabled the schedule after 60 days without repo activity or you disabled Actions. Re-enable under the Actions tab. |
| "Token expires soon" alert | Run **Refresh Instagram token**; add `GH_PAT` for automatic saving. |
| Low quality voice | Check log line `TTS:`; `gtts`/`espeak-ng` means Edge TTS failed. |

## Pausing or stopping
Actions > Daily Reel > **⋯ > Disable workflow**. To delete a wrong post, do it in the Instagram app.
