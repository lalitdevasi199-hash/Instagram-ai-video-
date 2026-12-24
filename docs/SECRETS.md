# GitHub Secrets and Variables

Repo > **Settings > Secrets and variables > Actions**. Secrets are hidden after saving; values you paste must have
no spaces or quotes around them.

| Secret name | Required? | What it is | Where to get it |
|---|---|---|---|
| `GEMINI_API_KEY` | one of Gemini/Groq | Google AI Studio key (free tier) | aistudio.google.com/apikey |
| `GROQ_API_KEY` | one of Gemini/Groq | Groq key (free tier, backup) | console.groq.com/keys |
| `PEXELS_API_KEY` | strongly recommended | stock footage; without it you only get gradient backgrounds | pexels.com/api |
| `PIXABAY_API_KEY` | optional | second footage source | pixabay.com/api/docs |
| `IG_USER_ID` | yes | Instagram professional account ID (numbers) | Meta app dashboard > Use cases > Customise > API setup with Unified login > Generate access tokens (shown under the account name) |
| `IG_ACCESS_TOKEN` | yes | system-user token for the account (Unified Login; never expires) | same page > Generate token (shown once) |
| `GH_PAT` | recommended | lets the weekly workflow save a refreshed token | see below |
| `NTFY_TOPIC` | recommended | long random topic for phone alerts | choose it; subscribe in the ntfy app |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional | Telegram alerts instead of/in addition to ntfy | @BotFather |

`GITHUB_TOKEN` is provided automatically; do not create it.

## Optional Variables (Variables tab, not Secrets)
`GEMINI_MODEL`, `GROQ_MODEL` (force a model name if the defaults stop working), `IG_API_VERSION` (default `v25.0`;
try `v23.0` if Instagram complains about the version).

## Creating `GH_PAT` (only to auto-save the refreshed Instagram token)
GitHub > profile photo > Settings > Developer settings > Personal access tokens > **Fine-grained tokens** >
Generate new token. Repository access: **Only select repositories** > this repo. Permissions > Repository
permissions: **Secrets: Read and write**. Copy the token into the `GH_PAT` secret. Set an expiry reminder.
Without `GH_PAT` the refresh still runs, but a changed token string cannot be stored.

## Safety
* Secrets are only given to the workflow steps that need them and are masked in logs; the code also redacts them.
* Never paste tokens into issues, `config.yaml` or chat. If a token leaks, regenerate it in the Meta dashboard.
