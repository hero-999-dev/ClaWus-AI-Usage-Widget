# ClaWus 3.8.0

See how much of your AI limits you have used, next to the Windows clock. ClaWus shows Claude, Codex, Cursor, Mistral, Antigravity and Copilot in one small window, and what your own API costs if you connect a key.

**[Download for Windows](https://github.com/hero-999-dev/ClaWus-AI-Usage-Widget/releases/latest)** · [Guide in eight languages](https://hero-999-dev.github.io/ClaWus-AI-Usage-Widget/)

[![downloads](https://img.shields.io/github/downloads/hero-999-dev/ClaWus-AI-Usage-Widget/total?style=flat-square&label=downloads)](https://github.com/hero-999-dev/ClaWus-AI-Usage-Widget/releases)
[![stars](https://img.shields.io/github/stars/hero-999-dev/ClaWus-AI-Usage-Widget?style=flat-square&label=stars)](https://github.com/hero-999-dev/ClaWus-AI-Usage-Widget/stargazers)
[![release](https://img.shields.io/github/v/release/hero-999-dev/ClaWus-AI-Usage-Widget?style=flat-square&label=release)](https://github.com/hero-999-dev/ClaWus-AI-Usage-Widget/releases/latest)
![Windows](https://img.shields.io/badge/Windows-175ed0?style=flat-square)
[![Support the dev](https://img.shields.io/badge/Support%20the%20dev-ffdd00?style=flat-square&logo=buymeacoffee&logoColor=000000)](https://buymeacoffee.com/hero999)

![The ClaWus window with four subscriptions, two API cards and example numbers](screenshot.png)

![The token chart of the last 30 days with example numbers](screenshot-tokens.png)

![The page with the API costs of a month, with example numbers](screenshot-api.png)

*The numbers in the pictures are made up.* Cursor and Antigravity appear in the token chart only when you use them through Pixel AI Orchestra.

## What it does

- Shows the used percentage and the reset time of every limit.
- Sends a Windows message when a limit passes 80% and 95%, or the levels you choose, and when it is available again. Quiet hours keep ClaWus silent.
- Shows whether you use a limit faster than its time passes.
- Shows how many tokens Claude Code, Codex, Mistral Vibe and Copilot CLI used per day and what they would cost at public API prices, and Antigravity and Cursor when you use them through Pixel AI Orchestra. OpenCode and Hermes Agent appear as soon as they have counts, also without a card. Once you have shown their card, turning it off stops the counting.
- Shows what your own API costs, or the balance that is left, if you connect a key: Claude, OpenAI, OpenRouter, DeepSeek, Kimi, Mistral, Together AI, Vercel AI Gateway or xAI.
- Finds the services that are signed in on your computer.
- Tells you when a new version is out and installs it when you click **Update**.

**Cursor:** newer versions of Cursor lock their own sign-in. The card then says **Sign in required**: click **Sign in**, confirm on Cursor’s page in your browser, and ClaWus reads the monthly usage. You can also enter the numbers by hand.

**Claude, Codex, Mistral, Antigravity and Copilot:** when nobody is signed in, the card says **Sign in required**. **Sign in** opens the service's own program, which signs you in through your browser. If the program is missing, **Install** opens its page.

**Claude or Codex in another folder:** click **...** on the card, then **Choose…** beside **Sign-in folder**. Limits and tokens are then read from that folder. Tokens already counted stay.

**Several accounts of one service:** this works for every service except Antigravity. Open **Settings**, click **Add**, then **another account**, and give it a name, which you can change later in the card's settings. After you save, press the button on the new card. Each account has its own card, limits and messages; up to five for each service. In **Token usage**, the list of services also has each account whose logs are on this computer; the tokens of Cursor and Mistral accounts are not told apart.

- **Claude, ChatGPT, Copilot, Grok, OpenCode and Hermes** get a sign-in folder for each account. To use the account in a terminal, set `CLAUDE_CONFIG_DIR`, `CODEX_HOME`, `COPILOT_HOME`, `GROK_HOME` or `HERMES_HOME` to that folder. OpenCode needs two: `XDG_DATA_HOME` and `XDG_STATE_HOME`.
- **Cursor** opens its page in your browser. Sign in there with the other account.
- **Mistral** needs an API key of that account, because Vibe keeps only one sign-in on a computer. The key is saved encrypted in the Windows Credential Manager.
- **GLM, Kimi Code and MiniMax** need an API key of each account, kept the same way.
- **Antigravity** has one account only, because `agy` keeps a single sign-in.

 Claude Code renews a sign-in only while the account is used, so the card of an unused account shows its last numbers. **Remove** in the card's settings takes away the card. A sign-in folder stays; a Cursor sign-in or an API key that was kept only for ClaWus is deleted.

**Antigravity:** ClaWus reads its limits only through Antigravity's own command-line program, `agy`. Without it the card says **agy is not installed**, and you can enter the numbers by hand. The Gemini limits of a Google plan are on this card.

**Copilot:** ClaWus reads the month's premium requests, chat and code completions through GitHub's own program, Copilot CLI. If you updated from an older ClaWus, open **Settings** and click **Add** to show the card.

**OpenCode and Hermes:** ClaWus shows the limits of an OpenCode Go plan and of a Nous plan in Hermes Agent. A sign-in without such a plan says **no limits on this plan**. If you updated from an older ClaWus, open **Settings** and click **Add** to show the cards.

## Install

1. Download `ClaWus-Setup-<version>.exe` from the [latest release](https://github.com/hero-999-dev/ClaWus-AI-Usage-Widget/releases/latest) and run it. You do not need administrator rights.
2. Windows may show a warning, because the program is not code-signed. Choose **More info**, then **Run anyway**.
3. Click the ClaWus icon next to the clock.

A newer Setup keeps your settings. You can uninstall ClaWus under Windows Settings, Apps. This also removes its settings. If there is a token history, the uninstaller asks whether to keep it. A silent uninstall (`/S`) does not ask and deletes it.

## Use it

- **Open:** click the tray icon. Right-click it for the menu.
- **Colours:** a bar flows from green over yellow (70%) to red (90%) as the limit fills up. The tray icon uses the same colours.
- **White line:** it shows how much of the time has passed. If the bar is past the line, you are using the limit faster than the time passes. Rest the mouse on a bar to read this in words.
- **Icon colour:** the tray icon flows from green over yellow (70%) to red (90%) as a limit fills up. It follows the fullest limit of all services. To follow one service, right-click the icon, open **Icon colour follows** and choose it. A connected API can be followed too: its colour comes from the limit or budget, and turns red when the balance is low. Its numbers are also in the text you see when you rest the mouse on the icon. Grey means there is no current reading.
- **Messages:** right-click the tray icon. Under **Warn at** tick the percentages that give a message, from 50% to 95%. Under **Quiet hours** choose from when until when ClaWus stays silent. If a limit passes a level in that time, the message comes afterwards, as long as the limit is still that full. A message that a limit is available again is not sent later. Connected APIs give messages too: when your monthly budget or the provider's limit passes one of these levels, and when the balance falls below 5, in the provider's currency. Change that amount on the page of the API; 0 turns it off.
- **Settings:** the button to the left of the language opens the style, theme and colour filter, **Used** or **Left**, **Start with Windows**, **Add** and **Refresh**. A click beside it or Escape closes it.
- **Used or Left:** the switch in **Settings** changes between the used and the remaining percentage.
- **Token usage:** click **Token usage** to see a chart in the place of the limits, and **Limits** to go back. Choose today, the last 7, 10, 15, 30, 60 or 90 days, or all time. Today is shown hour by hour, over 24 hours; a Mistral Vibe session counts in the hour it began. All time goes back as far as the logs on your computer; when it is long, a bar stands for a week. Each service has its company's colour. Point at a day to read its numbers, and click it to see its hours; a click on a week shows its days. **Back** or Esc goes one step back. Choose one service to see which models used how much. **At API prices** estimates what the tokens would cost at the public API prices of the date named under the chart. A subscription does not cost that. Models without a known price are left out, and their tokens are named beside the sum. **Unknown model** means that nothing on your computer names the model; older Mistral Vibe sessions do not. The first count can take a few minutes if you have many logs; a bar shows how far it is. Cursor and Antigravity keep no counts on your computer. If you use them through Pixel AI Orchestra, the chart shows that use; what you do in their own apps is missing. Orchestra's calls to Claude and Codex are counted too.
- **API costs:** in **Token usage** click **API**, choose the provider and paste a key. You see the dollars of this month and today, the last 31 days, the models, and how much of your limit or balance is used where the provider tells it. You can also enter a monthly budget. Claude and OpenAI show costs only to an **Admin key** of an organization, or for Claude Enterprise to a key with `read:analytics`; an individual Claude Console account has to set up an organization first. Any OpenRouter key shows its own spending, and a management key every day and model. Where the provider tells it, a list under the bar splits the costs by model, workspace or project, key or person: Claude and OpenAI do. The drop-down with **This month** shows earlier months: Claude, OpenAI and Together AI also tell the months before you connected the key, the others only what ClaWus has kept. **+** connects a key of another organization of the same provider, up to five; each one has its own name, budget, messages and card. The costs are asked for once an hour, also while the window is closed. Claude's numbers come up to 24 hours late. Each connected provider also has a card beside your subscriptions, such as **Claude API**, with the costs of this month or the balance, and a bar if there is a limit or a budget; click the card to open its page. These costs are not added to the counted tokens, because the same use can be in both. **Delete key**, clicked twice, deletes the key and the numbers from this computer; a tick in the list marks the connected providers.
- **Shown cards:** the first start asks whether you use subscriptions, an API or both. To change this, right-click the tray icon and open **Shown cards**. **API** turns the subscription cards off; choose **Subscriptions** or **Both** to get them back.
- **Subscriptions:** the tab **Subscriptions**, beside **Limits** at the top, shows their sum per month and the price of each card. Choose your region there. **Save** and **Cancel** appear as soon as you change something. ClaWus fills in the web prices it knows for the plan and region, with VAT (in the US before tax). They were read on 2 January 2027 on the makers' own pages, except Claude outside Poland and the US, which comes from price lists. ChatGPT's are from OpenAI's App Store entry. An empty field means that ClaWus knows no price; type what you pay there, also if you have a discount or pay through an app store. Your own price stays when you change the region. You can also change the price of one card in its own settings (**...**); empty the field to get the known price back. If you have a **student discount**, tick it in either place. ClaWus then fills in the two it knows, Mistral Pro (5.99 instead of 14.99 before tax, for up to 12 months) and GitHub Copilot (free for verified students); for any other enter the percentage yourself. **You pay** shows the price after the discount, and the sums use it. ClaWus does not check whether you are entitled to one, and does not notice when it ends. Enter the month a subscription began, such as `03.2026`, to see about how much you have paid so far: every month counts at the price shown, so earlier prices, breaks and plan changes are not in it. Amounts in different currencies are added up with the daily rates of the European Central Bank.
- **Look:** in **Settings** choose one of six themes, a colour filter, and the Classic or Pixel style.
- **Add a service:** open **Settings** and click **Add**. **API** opens the page with the API costs, where you connect a key.
- **Change a card:** click **...** on it to turn it off, choose the plan or enter the numbers by hand.

## Privacy

**Grok:** ClaWus reads the limit of your Grok plan through xAI's own program, `grok`. **Sign in** on the card opens it. This is not the Grok inside Cursor, which counts on the Cursor card.

**GLM, Kimi Code and MiniMax:** ClaWus reads the limits of these coding plans with an API key of the plan. Press **Connect** on the card, paste the key and save. The key is kept encrypted in the Windows Credential Manager and goes only to its own company; **Delete key** in the card's settings removes it. ClaWus asks the international addresses (`api.z.ai`, `api.kimi.com`, `minimax.io`), not the ones for mainland China.

To show one of these four cards, open **Settings** and click **Add**.

The first start shows what ClaWus reads, whom it asks and what it never sends. To read it again, right-click the tray icon and choose **What ClaWus reads**.

ClaWus reads your limits with the logins that are already on your computer. The logins stay where they are, and ClaWus renews none of them. Only for Cursor can you give ClaWus a sign-in of its own. It asks Anthropic, Mistral, Cursor, OpenCode and Nous (Hermes) itself. Codex is read through its own program or from its session files, Antigravity only through its own program, `agy`, and Copilot only through GitHub's Copilot CLI. ClaWus does not contact Google itself, and OpenAI only if you connect an API key. It looks at the stored Codex login only to find the service, and at both stored logins to notice a change of account. When you open the prices of your subscriptions, ClaWus asks the European Central Bank for the exchange rates; your prices are not sent. ClaWus does not send chat messages to measure a limit. It does not estimate: a card without a reading shows no number. The logs of a service whose card is turned off are not read; what was counted before stays in the chart. The token chart is counted from the logs on your computer and from Pixel AI Orchestra's records, if you have it, and from the databases of OpenCode and Hermes Agent. If a Codex log does not name its model, ClaWus takes the name from Codex's own list of sessions. For Mistral Vibe it looks in both files that Vibe writes for a session, and counts a model's alias from Vibe's settings as the model itself. ClaWus keeps only the numbers and the names of the models, no text. If Pixel AI Orchestra is on the computer, ClaWus passes the token totals per day on to it.

An API key that you connect is encrypted for your Windows user and kept in the Windows Credential Manager of this computer, not in a file. This does not protect it from a program that runs under your own Windows user and is made to get it. It is sent only to its provider, and only to read costs, use and limits. For an organization's key the provider also tells the names of workspaces, projects, keys and members and what each one cost, but no chats. ClaWus keeps these names and costs only on this computer, in `clawus-api.json`, encrypted for your Windows user like the key; **Delete key** removes them. An Admin key can do more than read, so treat it with care: create one only for ClaWus, let it expire if the provider offers that, and delete it at the provider when you no longer need it.

## Help

Something does not work? [Open an issue](https://github.com/hero-999-dev/ClaWus-AI-Usage-Widget/issues).

<details>
<summary><b>Technical details</b></summary>

### Where the numbers come from

| Subscription | Preferred reading | Interpretation |
|---|---|---|
| Claude | Usage service and last successful cached observation | Five-hour and weekly windows plus the model-specific weekly window if supplied. Credits you added are a fourth row, shown only while there are any. |
| Codex | Live answer of the installed Codex program; the latest rate-limit record in its session files is the fallback | The reported duration identifies each window. A weekly-only primary stays weekly. Credits have a row of their own, shown only while there are any. |
| Cursor | ClaWus's own sign-in in the browser, else an active CLI login or a supported legacy editor session | Grok shares this account. Monthly Auto, API and Total usage. Total shows the dollars included in the plan when they measure the same as its percentage; if not, they are in the note of its bar. A dash means no reading. |
| Mistral Vibe | Read-only budget and subscription calls | Mistral 4 and GLM 5.3 through Vibe share this pool. Spend stays in the service currency. No completion is sent to measure limits. |
| Antigravity | Local `agy usage --json`, nothing else. If it fails, the last answer stays for up to an hour. | Separate Gemini and third-party scopes, including both five-hour and weekly windows where available. |
| Copilot | The quota answer of the installed Copilot CLI, asked at most every half hour. No chat is started. | The month's premium requests, chat and code completions. What has no limit says **unlimited**. |
| OpenCode | The usage answer of OpenCode Go, asked with the sign-in OpenCode keeps | Five-hour, weekly and monthly windows. |
| Grok | The usage answer of the installed `grok` program, asked at most every half hour. No chat is started. | The one window the plan reports, weekly or monthly. |
| GLM, Kimi Code, MiniMax | The usage answer of z.ai, Kimi or MiniMax, asked with your key at most every five minutes | Five-hour, weekly and monthly windows, as far as the plan has them. GLM's monthly row counts its MCP tools. |
| Hermes | The account answer of the Nous portal, asked with the sign-in Hermes keeps. An expired sign-in is not sent; Hermes renews it when you use it. | The daily, weekly and monthly windows the plan reports. |

Cursor preserves renewal times down to the millisecond. The widget rejects invalid numbers that would otherwise round to zero. The exported USD amount retains fractional cents when supplied.

If Cursor manages its login in the operating system, ClaWus does not unlock it. The card says **Sign in required** and offers a sign-in of its own: Cursor's page opens in your browser, you confirm there, and ClaWus never sees your password. ClaWus keeps the access token encrypted for your Windows user in the Credential Manager and sends it only to Cursor. The token gives access to your Cursor account, not only to the usage. **Sign out** on the card, or in its settings, deletes it from this computer. Cursor does not document this way to sign in, so it can stop working. When the sign-in ends, the card asks again.

For the billing data contract see [Mistral billing](https://docs.mistral.ai/api/endpoint/beta/billing).

Nothing is estimated from conversations: a card without a live reading says so and shows no number. Codex limits are asked from the installed Codex program (its app-server, no model call) at most every five minutes; the rate-limit record in its session files is the fallback. Only provider observations and intentional manual readings go to Pixel AI Orchestra. A missing window is unknown. A passed reset needs a new measurement. The current-window summary uses age limits of one hour for 5h, twelve hours for weekly and one day for monthly. A stale percentage has its original timestamp.

### Pixel AI Orchestra and the local feed

ClaWus is also the local quota source for **Pixel AI Orchestra**. If that program is installed on the computer, a panel with a summary of the feed appears in the popup. Open **All windows** in it for the source and the observation time of every row.

`%LOCALAPPDATA%\ClaWus\office-usage-v1.json` is a versioned feed of provider status and measurements. Times are UTC milliseconds. A window contains `period`, `scope`, `used`, `observed`, `reset`, `source` and optionally `money`. Monetary records contain only `used`, `cap` and `currency`. A provider can also have `models`: `ids` (names only), `at`, and `from`, which is `list` for all the models the tool offers and `used` for those seen in its logs (Claude Code keeps no list). When Orchestra has been used on the computer, `tokens` holds what ClaWus counted: `days` with `[input, cache, output]` per provider and local date for the last 370 days since `since`, `before` with one sum of the older days, and `at`, the time of the count. ClaWus counts for this at most every ten minutes. Orchestra's own calls are part of the totals. The empty sibling lock file serializes writes. The last successful data survives temporary failures without receiving a newer timestamp.

Run `python -X utf8 office_bridge.py` to read a sanitized view with a local fallback for Claude and Codex. The optional `--refresh` reads supported usage endpoints and respects the tray settings. The local feed excludes prompts, filenames, account identifiers, access tokens and raw API responses.

The feed lists six accounts. Grok uses Cursor. GLM uses Mistral Vibe. The app drops retired standalone readings, including signed-in and manual states in an older feed, without moving those readings into the two host budgets.

Pixel AI Orchestra includes the three reader modules. It checks their build hashes and runs the local wrapper with isolated Python. Set CLAWUS_ROOT to the optional tray data folder if you keep settings outside the workspace. The reader obtains percentages and reset times from the shared feed. When settings are missing, the feed still suppresses remote reads for disabled, blocked and manually managed services.

ClaWus notices a new sign-in, a sign-out or a reinstall by itself within about ten seconds and reads the account again. **Refresh** in **Settings** does the same on demand.

### Reliability

- Reads are incremental. A per-file offset handles appends and truncation. An unfinished final line waits for the next scan. The index of Codex session files drops files older than forty days.
- A single scan runs at a time. Provider results can reach Pixel AI Orchestra while other providers are still being read. A settings change invalidates in-flight results from the previous configuration.
- On Claude 401 or 429 responses, allow ten minutes before the next request. The program never creates a chat to obtain quota headers.
- Provider credentials stay in their respective local stores or the Windows credential store. Keep private settings, snapshots, logs and meter files outside version control.
- An answer that ClaWus does not recognise does not replace a good reading. Claude and the live answer of Codex are judged window by window, and a kept window keeps its own time. Cursor and Mistral are judged as a whole. ClaWus then waits two minutes before it asks Claude again, and five minutes for the others. The log names the reason once, without any value from the answer.
- The log gets one line at every start and one at every normal end with its cause. Apart from the first one, a start without an end before it means that ClaWus was stopped from outside or crashed. The log holds the type of an error, for an unexpected one also its place in the code, never its text.
- Providers can change their quota formats. A local CLI, a signed-in billing dashboard and an API key represent different kinds of access. Billing windows cannot always be attributed exactly to one Orchestra task.

### Screens and scaling

The popup opens above the taskbar of the screen where the tray icon was clicked, drawn at that screen's Windows scaling (a little smaller where it would not fit). Dialogs stay on the same screen. The tray icon is checked every 30 seconds and added again if Windows lost it, for example when Explorer restarted.

### Updates

ClaWus asks GitHub for a newer release half a minute after its start and then daily. **Check for updates** in the tray menu asks at once. **Update** downloads the Setup and compares its SHA-256 with the one GitHub lists before it starts it. A copy that was not installed by the Setup opens the release page instead.

### Files

| Path | Responsibility |
|---|---|
| `widget.py` | Tray, popup, configuration, local fallbacks, refresh scheduling |
| `collectors.py` | Incremental activity readers, service quotas, backoff and timing |
| `office_dashboard.py` | Orchestra summary, detail table and manual-reading validation |
| `office_bridge.py` | Allow-listed data contract, window normalization and atomic writes |
| `token_usage.py` | Counts the tokens per day from the local logs, each log once and then only what is new |
| `token_chart.py` | The token chart that takes the place of the cards |
| `subscriptions.py` | Monthly prices of the subscriptions per region, their sums and the exchange rates |
| `prices.py` | Public API prices per model, with the date they were read |
| `api_usage.py` | Asks the nine providers for the costs or the balance of the user's API; keeps the key encrypted in the Credential Manager |
| `api_chart.py` | The page with the API costs, over the token chart |
| `model_list.py` | Names of the models each tool offers, for the feed |
| `language.py` | The words of the app in eight languages |
| `pace.py` | Pace of a limit and which readings deserve a message |
| `screens.py` | The clicked screen, its scaling and the check of the tray icon |
| `updater.py` | Newer release: find, download, verify, start the Setup |
| `settings.json` | Local preferences, schema 5 |
| `clawus-claude-snapshot.json` | Last successful Claude reading |
| `clawus-tokens.db` | Token counts per answer: numbers, times and hashes, no text |
| `clawus-tokens-damaged-*.db` | The newest damaged token database, set aside; the tokens are then counted again from the logs |
| `clawus-api.json` | Costs, token counts and names of connected APIs, and the budget, encrypted for your Windows user; no keys |
| `clawus-debug.log` | Short diagnostics, at most 256 KB |
| `clawus-fault.log` | What Python writes down when the program crashes, cut back when it passes 64 KB. It can hold paths of program files. |
| `requirements.txt`, `requirements-build.txt` | The packages of the program and of the build, with fixed versions |
| `tests` | Offline fixtures with fake data and an unmapped Tk test window |
| `installer/ClaWus.nsi` | The Windows setup program (NSIS) |
| `.github/workflows/release.yml` | Started by hand: tests, builds and tries the setup; on a `v*` tag it also publishes the release |
| `.github/workflows/tests.yml` | Runs the tests on every push to `main` and on pull requests |
| `site/index.html`, `.github/workflows/pages.yml` | The public guide and its publishing on GitHub Pages |
| `screenshot.png`, `screenshot-tokens.png`, `screenshot-api.png` | The pictures above, with made-up numbers |
| `logo.ico`, `logo.png`, `logo-small.png`, `ClaWus.exe` + `_internal/` | Tray branding and bundled Windows application |

### Run and build

```powershell
python -m pip install -r requirements.txt
pythonw widget.py
python -X utf8 -W error::ResourceWarning -m unittest discover -s tests -v
```

Only one ClaWus runs at a time; starting it again opens the popup. Start with Windows updates the current user's Run entry only when changed. To prepare a separate executable, run this in the source folder. The first line installs the build tools in the fixed versions that GitHub uses too.

```powershell
python -m pip install -r requirements.txt -r requirements-build.txt
python version_info.py $env:TEMP\clawus-build\version.txt
python -m PyInstaller --noconfirm --onedir --windowed --name ClaWus --icon "$PWD\logo.ico" `
  --version-file $env:TEMP\clawus-build\version.txt `
  --add-data "$PWD\logo-small.png;." --exclude-module numpy --hidden-import keyring.backends.Windows `
  --distpath $env:TEMP\clawus-build\dist --workpath $env:TEMP\clawus-build\work `
  --specpath $env:TEMP\clawus-build widget.py
```

Back up the previous executable, stop the exact tray application, copy the new executable and its `_internal` folder from the staging directory and restart it. Keep the existing settings. Check the tray and the **observed** timestamps before considering the update complete.

</details>
