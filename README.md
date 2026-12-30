# Garmin Weight Coach

Personal web app that syncs Garmin scale/watch data, tracks daily nutrition against suggested targets, projects weight change over the next 4 weeks, and includes a Claude coach. It runs on one Windows PC or Linux server and is reached from a desktop browser or a phone over Tailscale. See [docs/PLAN.md](docs/PLAN.md) for the full design.

- **Today**: the food log for any day (step through days or pick one): progress bars for calories, protein, carbs, fat, fiber, sugar and sodium, and the day's entries. A food day ends when you fall asleep, per Garmin. Workouts raise that day's targets once they sync (see below). Tap an entry to change its amount, portion, time or food day, or how sure its calories are; a one-off entry can be saved to your library from there. On a past day, **Add to this day** opens Log for that day, and the **+** beside an entry logs it again for today.
- **Log**: log what you ate, either **from your library** (search, filter by category; favorites and recent foods come first) or by **describing or scanning** it. Describe a meal in plain English, optionally with a photo of your plate (taken on the spot or picked from the gallery), and Claude itemizes it for review, matching items to your library or USDA. Name a chain restaurant ("Chipotle chicken bowl, no cheese") and Claude looks up the chain's published nutrition on the web and links the source; if it can't find published numbers, you type them in from the menu or receipt. For packaged food, scan the barcode with the phone camera (Chrome on Android, over the Tailscale HTTPS address) or type its number: it's looked up in your library, USDA's branded foods, then Open Food Facts. For a product neither database has (or gets wrong), photograph the Nutrition Facts and Claude reads it. For food you can't weigh, like a meal at a friend's, log your best guess and mark it **Rough guess** (±30%) or **Very rough** (±60%); Claude suggests the mark. The day still counts, its total shows the ±, and the burn estimate trusts that day less, so **Not fully logged** is only for food that's missing altogether. Described and scanned items are one-offs unless you tick **Add to library**, so food you won't eat again doesn't clutter the library.
- **Before & after** (the switch at the top of Log): for food like a bowl of cereal, weigh each ingredient before you eat and again when you're done, and the difference is logged. The starting amounts are saved as you type, so you can close the page and come back later; Today and Log show the unfinished meal, which counts toward nothing until you log it. Weighing the container too is fine, as long as it's in both weights. An ingredient you didn't weigh both times can be entered as the **Amount eaten** instead. Tap foods in your library, or describe or scan them ("60 g Cheerios and 300 g milk" fills in the starting weights) and press **Add to meal**; an item needn't be in your library.
- **Discussing a lookup** (Log, Ask and Library): reply to what Claude found to question a number, change an item or answer a question it asks when a detail like the size matters. It tests a disputed number rather than simply accepting it, and changes only the rows involved. Each row shows its source and whether it's official. You have the final say: **Use my own numbers** or a reply overrides a published number, and the log note keeps both. The conversation ends when you log or discard the rows.
- **Ask**: the same describe-or-scan input for food you're thinking of eating. It shows the nutrition and what today's totals would be after eating it, with **Log** and **Save to library** buttons if you go ahead.
- **Library**: the foods and recipes you log from. Browse, favorite, edit or remove them; add one by describing or scanning it, or type one in by hand (**New food**) or build a recipe from ingredients (**New recipe**, which can also search USDA or scan an ingredient's barcode). A barcode is remembered once its product is in the library, so the next scan finds it straight away.
- **Trends** and **Projection**: smoothed weight trend, Garmin's burn corrected by your weigh-ins, and a 4-week projection with an uncertainty band.
- **Gout** (under More on a phone): log a flare with when it started, which joint, how bad it is (1 twinge to 5 worst) and what you took, then rate each day until it's over; Today asks how bad it is while one is going. A trigger load rates the last 24–48 hours from published studies of what precedes flares: purines (meat and seafood count double plant purines), alcohol, sweet drinks, fast weight loss or a very large deficit, and long or very hard workouts. Each past flare shows those 48 hours next to the same hours on ordinary days. USDA has no purine data, so Claude estimates purines and alcohol for every food in the background (every 10 minutes, or **Estimate now**); tap a source to correct one. It's a rough guide, not a prediction.
- **Coach**: chat about your data, plus an automatic weekly summary. Tap **Question these numbers** on a logged entry to discuss it: the coach can look it up on the web and suggest a change, which you **Apply** or **Dismiss**. Nothing changes without your say, and the entry's note keeps the old numbers.

## Setup

Needs [uv](https://docs.astral.sh/uv/) and, for the default coach backend, [Claude Code](https://claude.com/claude-code) logged in on this PC.

```bash
uv sync
cp .env.example .env   # then fill in your values
```

In `.env`:

| Setting | What it's for |
|---|---|
| `GARMIN_EMAIL`, `GARMIN_PASSWORD` | Used only when you click **Connect** in Settings |
| `USDA_API_KEY` | Free key from <https://api.data.gov/signup/> for food search |
| `GWC_LLM_BACKEND` | `subscription` (your Claude Code login) or `api` (needs `ANTHROPIC_API_KEY`) |
| `GWC_HOST`, `GWC_PORT` | Keep `127.0.0.1:8060`; use Tailscale for the phone (below) |
| `GWC_TZ` | IANA time zone; blank uses the system's |

Units, goals, targets, sync time and coach models are set in the app under **Settings**.

## Connect Garmin

1. Start the app, open **Settings**, click **Connect**, and enter the 2FA code if Garmin asks.
2. The first sync downloads the last 30 days. After that the app syncs daily at 09:01, catches up on startup or wake if it missed a run, and offers a rate-limited **Sync now** button.

The login token is saved in `data/garmin_tokens/`; your password is only used when you click Connect. Garmin allows only a few logins a day, so the app never logs in on its own.

## Run

```bash
uv run gwc serve          # http://127.0.0.1:8060 (applies DB migrations first)
uv run gwc serve --debug  # Dash dev server with hot reload
```

### Start at log on

`scripts/install_autostart.ps1` registers a Task Scheduler task, for your user only, that runs `uv run gwc serve` 30 seconds after you log on, with no console window. It restarts the app up to 3 times if it crashes. No admin rights are needed.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1             # install
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -StartNow   # install and start now
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Restart    # restart, e.g. after pulling new code
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Stop       # stop the app
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1 -Uninstall  # stop and remove
```

Use `-StartNow` only after stopping any copy you started by hand, since both would need port 8060. Output goes to `data/logs/gwc.log`. Stop or restart it with `-Stop` / `-Restart`, not Task Scheduler's **End**: that only ends the hidden console wrapper, and uv and the app keep running. `-Stop` also stops a copy started from a terminal.

### Run on a Linux server

`scripts/gwc.service` is a systemd user service that runs `uv run --no-dev gwc serve` at boot and restarts it if it crashes. It expects the checkout at `~/git_repos/garmin_weight_coach` and uv in `~/.local/bin`.

```bash
git clone https://github.com/buckeye17/garmin_weight_coach.git ~/git_repos/garmin_weight_coach
cd ~/git_repos/garmin_weight_coach && uv sync --no-dev
cp .env.example .env                       # set GWC_TZ: servers usually run on UTC
mkdir -p ~/.config/systemd/user && cp scripts/gwc.service ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now gwc
sudo loginctl enable-linger "$USER"        # start at boot without logging in
```

For the subscription coach backend, use the Claude Code CLI bundled in the venv (`.venv/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude`). A `/login` works, but its sign-in expires every so often and the coach then fails with "Claude login failed". For a login that lasts a year, run that CLI with `setup-token`, then save the token where the service reads it:

```bash
mkdir -p ~/.config/gwc && chmod 700 ~/.config/gwc
read -rsp "Token: " t && printf "CLAUDE_CODE_OAUTH_TOKEN=%s\n" "$t" > ~/.config/gwc/claude.env && chmod 600 ~/.config/gwc/claude.env
systemctl --user restart gwc
```

The token is tied to your Max plan, like `/login`; the app still never uses an API key. To move from another PC, stop the app there and copy `.env`, `data/gwc.db` and `data/garmin_tokens/`. After pulling new code, run `systemctl --user restart gwc`; logs are in `data/logs/gwc.log` and `journalctl --user -u gwc`. For Tailscale Serve without sudo, run `sudo tailscale set --operator=$USER` once.

## Phone access with Tailscale

The app listens only on `127.0.0.1`. [Tailscale Serve](https://tailscale.com/kb/1312/serve) publishes it over HTTPS to devices on your tailnet and nothing else: not your LAN, not the internet.

1. Install Tailscale on this PC and the phone, and sign in to the same tailnet on both.
2. In the [admin console](https://login.tailscale.com/admin/dns), turn on **MagicDNS** and **HTTPS Certificates** (needed once).
3. On this PC:

   ```bash
   tailscale serve --bg 8060
   ```

   It prints the address, e.g. `https://my-pc.tail1234.ts.net`. `--bg` keeps it running across reboots. No change to `GWC_HOST` is needed.
4. Open that address on the phone. In Chrome, use **⋮ → Add to Home screen** for an app-like shortcut.

Check it with `tailscale serve status`, and turn it off with `tailscale serve --https=443 off` (or `tailscale serve reset`). Don't use `tailscale funnel`, which makes the app public.

The layout is tuned for the OnePlus Open: folded and unfolded both get bottom navigation and full-width pages; the sidebar appears from 992 px wide.

## Workouts and targets

Calorie targets start from your burn **without** workouts. Each Garmin activity recorded during a food day then adds 75% of its calories above resting to that day's target, with the extra going mostly to carbs. The percentage is set in **Settings → Goal and targets**. To see a workout's credit right away, let the watch upload to Garmin Connect, then click **Sync now** in Settings. Rest days are a little lower than your all-in Garmin burn, and a workout is credited once, on its own day, rather than again through next week's average.

## Backups

After each successful Garmin sync the database is copied to `data/backups/gwc-YYYY-MM-DD.db` with SQLite's online backup API, which is safe while the app is running. There is one copy per day, refreshed by later syncs that day, and the newest 14 are kept.

To restore:

1. Stop the app.
2. Delete `data/gwc.db-wal` and `data/gwc.db-shm` if they exist.
3. Copy the backup you want over `data/gwc.db`.
4. Start the app.

`data/backups/` is on the same disk as the database, so copy it elsewhere too (OneDrive, an external drive) if you want protection from disk failure.

## Coach

**Settings → Coach** picks the backend and, for each feature (chat, food logging, weekly summary), a model and effort level. The `subscription` backend uses your Claude Code login through the Claude Agent SDK and never bills an API key. Health and food data you send to the coach goes to Anthropic.

## Development

```bash
uv run pytest
uv run ruff check src tests
uv run ruff format src tests
uv run gwc db revision -m "describe change"   # after editing src/gwc/db/models.py
```

Tests never touch Garmin, USDA or Claude; they use fakes and a throwaway data directory.

While the app is running it locks `.venv\Scripts\gwc.exe`, so `uv sync` and `uv run` (which syncs first) fail. Use `uv run --no-sync ...`, and add packages with `uv add --no-sync <pkg>` followed by `uv pip install <pkg>`.

All personal data (database, Garmin tokens, logs, backups) lives in `data/`, which is git-ignored along with `.env`.
