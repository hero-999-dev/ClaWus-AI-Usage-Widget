# ClaWus 2.8.0

ClaWus sits next to the Windows clock and shows the limits of Claude, Codex, Cursor, Mistral and Antigravity in one small window. Click the tray icon to open it. Right-click it for Open / Close, Refresh now or Quit. It is also the local quota source for **Pixel AI Orchestra**.

[Download](https://github.com/hero-999-dev/ClaWus-Claude-Usage-Widget/releases/latest) · [Guide in eight languages](https://hero-999-dev.github.io/ClaWus-Claude-Usage-Widget/)

![logo](logo.png)

## Install

Download `ClaWus-Setup-<version>.exe` from the Releases page and run it. It installs for the current user, without administrator rights. Choose the folder (`%LOCALAPPDATA%\Programs\ClaWus` is suggested; it must be one you can write to) and, at the end, whether you want a desktop shortcut. A newer Setup updates in the same folder: it closes ClaWus and keeps your settings. Uninstall it under Windows Settings, Apps; that removes the settings as well.

The program is not code-signed, so Windows SmartScreen can warn at the first start (More info, Run anyway).

## Read the dashboard

The card bars show **percent used**. Yellow starts at 70% and red at 90%. The tray uses the busiest active window, including scopes that do not fit on the three-row cards. The Pixel AI Orchestra panel summarizes the local feed. The panel is there only if Pixel AI Orchestra is installed on this computer (it appears and goes by itself); without it the cards take the whole popup. Open **All windows** in the panel for the provider, scope, cycle, usage, money, reset, observation time and source of every row. The time zone comes from the widget. Office uses the system time zone for its own display.

| Subscription | Preferred reading | Interpretation |
|---|---|---|
| Claude | Usage service and last successful cached observation | Five-hour and weekly windows plus the model-specific weekly window if supplied. Added credits are separate. |
| Codex | Latest local rate-limit event | The reported duration identifies each window. A weekly-only primary stays weekly. The credit balance is separate. |
| Cursor | Active CLI login, or a supported legacy editor session if no CLI login exists | Grok shares this account. Monthly Auto, API and Total usage. Only Total has the included USD pool. A dash means no reading. |
| Mistral Vibe | Read-only budget and subscription calls | Mistral 4 and GLM 5.3 through Vibe share this pool. Spend stays in the service currency. No completion is sent to measure limits. |
| Antigravity | Local `agy usage --json` and model quota fallback | Separate Gemini and third-party scopes, including both five-hour and weekly windows where available. |

Cursor preserves renewal times down to the millisecond. The widget rejects invalid numbers that would otherwise round to zero. The exported USD amount retains fractional cents when supplied.

If Cursor manages its login in the operating system, ClaWus displays **CLI-managed login**. You can still be connected to the CLI. This state clears old billing values and shows no monthly percentage. See Cursor Usage for the account total. Set a local call limit in Pixel AI Orchestra to control work when a reading is unavailable.

For the billing data contract see [Mistral billing](https://docs.mistral.ai/api/endpoint/beta/billing).

## First start and adding a service

The first start looks for the CLIs of this computer (stored logins and programs, nothing is run) and shows a card for each one that is signed in, then opens the popup. A folder copied with its settings notices the new computer and looks again.

**Add** in the bottom row lists the services without a card: *found* and *not signed in* are added with one click, *by hand* opens the manual fields. **Other…** adds any service under your own name with percentages you enter; **...** on its card has Remove. Such a card stays in ClaWus and is not part of the Office feed.

## Change a limit

1. Open a card's **...** button. Toggle Enabled, switch between Auto and Manual or choose a plan.
2. In Manual, enter the percentage already consumed. Use `YYYY-MM-DD HH:MM` for the optional local reset. An explicit zero is a reading. Clear both fields to omit the window.
3. Save confirms the manual observation time and updates the Office feed immediately. Cancel leaves the persisted values unchanged. Disable a service to remove its readings from the feed.
4. Choose Pixel or Classic, a theme (Dark, Light, Mocha, Macchiato, Frappe, Latte) and a color filter in the bottom row. Reset times follow the time zone and the clock format of Windows.

Nothing is estimated from conversations: a card without a live reading says so and shows no number. Codex limits are asked from the installed Codex program (its app-server, no model call) at most every five minutes; the rate-limit record in its session files is the fallback. Only provider observations and intentional manual readings go to Office. A missing window is unknown. A passed reset needs a new measurement. The current-window summary uses age limits of one hour for 5h, twelve hours for weekly and one day for monthly. A stale percentage has its original timestamp.

## Alerts, pace and updates

- **Limit alerts:** a Windows message when a live reading passes 80% and 95%, and when that limit is available again. Each is said once; the first reading of a limit is only remembered. Manual and old readings do not count. Turn it off in the tray menu (**Limit alerts**).
- **Pace:** the line on a bar is where even use of the window would be now. Rest the mouse on the bar to read when the limit would run out at the pace so far, if that is before its reset. There is no estimate during the first tenth of a window or of a limit.
- **Updates:** ClaWus asks GitHub for a newer release half a minute after its start and then daily (**Check for updates** in the tray menu asks at once). **Update** in the header downloads the Setup, compares its SHA-256 with the one GitHub lists, installs it and starts ClaWus again. Nothing is installed without that click. A copy that was not installed by the Setup opens the release page instead.

## Local connection

`%LOCALAPPDATA%\ClaWus\office-usage-v1.json` is a versioned feed of provider status and measurements. Times are UTC milliseconds. A window contains `period`, `scope`, `used`, `observed`, `reset`, `source` and optionally `money`. Monetary records contain only `used`, `cap` and `currency`. The empty sibling lock file serializes writes. The last successful data survives temporary failures without receiving a newer timestamp.

Run `python -X utf8 office_bridge.py` to read a sanitized view with a local fallback for Claude and Codex. The optional `--refresh` reads supported usage endpoints and respects the tray settings. The local feed excludes prompts, filenames, account identifiers, access tokens and raw API responses.

The feed lists five accounts. Grok uses Cursor. GLM uses Mistral Vibe. The app drops retired standalone readings, including signed-in and manual states in an older feed, without moving those readings into the two host budgets.

## Files

| Path | Responsibility |
|---|---|
| `widget.py` | Tray, popup, configuration, local fallbacks, refresh scheduling |
| `collectors.py` | Incremental activity readers, service quotas, backoff and timing |
| `office_dashboard.py` | Office summary, detail table and manual-reading validation |
| `office_bridge.py` | Allow-listed data contract, window normalization and atomic writes |
| `pace.py` | Pace of a limit and which readings deserve a message |
| `updater.py` | Newer release: find, download, verify, start the Setup |
| `settings.json` | Local preferences, schema 5 |
| `clawus-claude-snapshot.json` | Last successful Claude reading |
| `clawus-debug.log` | Short diagnostics |
| `tests` | Offline fixtures with fake data and an unmapped Tk test window |
| `installer/ClaWus.nsi` | The Windows setup program (NSIS) |
| `.github/workflows/release.yml` | Started by hand: tests, builds and tries the setup; on a `v*` tag it also publishes the release |
| `site/index.html`, `.github/workflows/pages.yml` | The public guide and its publishing on GitHub Pages |
| `logo.ico`, `logo.png`, `logo-small.png`, `ClaWus.exe` + `_internal/` | Tray branding and bundled Windows application |

## Run and build

```powershell
python -m pip install -r requirements.txt
pythonw widget.py
python -X utf8 -W error::ResourceWarning -m unittest discover -s tests -v
```

Only one ClaWus runs at a time; starting it again opens the popup. Start with Windows updates the current user's Run entry only when changed. To prepare a separate executable, install PyInstaller and run this in the source folder.

```powershell
python version_info.py $env:TEMP\clawus-build\version.txt
python -m PyInstaller --noconfirm --onedir --windowed --name ClaWus --icon "$PWD\logo.ico" `
  --version-file $env:TEMP\clawus-build\version.txt `
  --add-data "$PWD\logo-small.png;." --exclude-module numpy --hidden-import keyring.backends.Windows `
  --distpath $env:TEMP\clawus-build\dist --workpath $env:TEMP\clawus-build\work `
  --specpath $env:TEMP\clawus-build widget.py
```

Back up the previous executable, stop the exact tray application, copy the new executable and its `_internal` folder from the staging directory and restart it. Keep the existing settings. Check the tray and the **observed** timestamps before considering the update complete.

## The white line on a bar

The line shows the time: how much of it has passed, or with Left chosen how much is left until the reset. A used bar that is past the line is being used faster than the time passes. Rest the mouse on the bar to read this with the current numbers.

## Screens and scaling

The popup opens above the taskbar of the screen where the tray icon was clicked, drawn at that screen's Windows scaling (a little smaller where it would not fit). Dialogs stay on the same screen. The tray icon is checked every 30 seconds and added again if Windows lost it, for example when Explorer restarted.

## Reliability and privacy

- Reads are incremental. A per-file offset handles appends and truncation. An unfinished final line waits for the next scan. The index of Codex session files drops files older than forty days.
- A single scan runs at a time. Provider results can reach Office while other providers are still being read. A settings change invalidates in-flight results from the previous configuration.
- On Claude 401 or 429 responses, allow ten minutes before the next request. The program never creates a chat to obtain quota headers.
- Provider credentials stay in their respective local stores or the Windows credential store. Keep private settings, snapshots, logs and meter files outside version control.
- Providers can change their quota formats. A local CLI, a signed-in billing dashboard and an API key represent different kinds of access. Billing windows cannot always be attributed exactly to one Office task.

## Bundled Pixel AI Orchestra reader

Pixel AI Orchestra includes the three reader modules. It checks their build hashes and runs the local wrapper with isolated Python. Set CLAWUS_ROOT to the optional tray data folder if you keep settings outside the workspace. The reader obtains percentages and reset times from the shared feed. When settings are missing, the feed still suppresses remote reads for disabled, blocked and manually managed services.

ClaWus notices a new sign-in, a sign-out or a reinstall by itself within about ten seconds and reads the account again. **Refresh** in the bottom row does the same on demand.
