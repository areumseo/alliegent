# alliegent

A personal agent that keeps a Notion Weekly Agenda up to date, digests the day's AI news, and reports to Discord. Ask it in plain language or drive it with slash commands.

The Discord bot and the job scheduler share a single asyncio loop, so the whole thing runs as one process on one small machine.

## What it does

| Job | Default time (Asia/Seoul) | Description |
| --- | --- | --- |
| Daily brief | 08:00 daily | The whole day and anything overdue, in one message. Projects are not in it: they have `#build` to themselves |
| AI news digest | 09:00 daily | Five of yesterday's AI stories, read from publication feeds — a topics line, then linked headlines with a short summary in English and Korean |
| Incomplete alert | 14:00 and 19:30 daily | The day so far — what is left, what is done — and anything past its date. Two runs: one while the day can still change, one to close it out |
| Weekly planning | Sat 10:00 | Prompts you to plan the coming week, showing what's in it, which days are empty, and what's carrying over |
| Week scaffolding | *off* | Copies last week's `Recurring` items onto the coming week. Disabled until something actually repeats |
| Project week | Sun 20:00 | Every open project's last seven days in the `#build` Overview post — done, last active, next — with the stalled ones flagged under the table. Silent unless `NOTION_PROJECTS_DB_ID` is set |
| English quiz | 20:30 daily | Five questions, answered by replying: three on today's lesson (and anything corrected with `?` that day) and two earlier phrases that are due for review. On days without either, only the due reviews, if any |
| Bonus rollover | 1 Apr and 1 Oct, 09:00 | Moves the half-yearly bonus from Expected into Savings once it has been paid |
| ESPP rollover | Day after each purchase date, 09:00 | Moves ESPP contributions into Vested once they have become shares |
| Asset prompt | Mon 09:00 | Asks for this week's balances, carrying last week's figures to edit |
| Plan check | 1st of the month, or the first day after it with a snapshot, 09:00 | The month just finished against its row in Plans: each half against its target, where Total sits between Low and High, the change split into savings, company inflows and market, and the warnings the plan sets |
| Build costs | 1st of the month, 09:30 | The cost report for the month just ended: what it cost against the month before, the year so far, and what the year is expected to come to, by tool and by project. Silent unless `NOTION_BUILD_TOOLS_DB_ID` is set |
| Project open | 08:00 daily | What is open in every project — in review, then to-do — in the `#build` Overview post. Silent when nothing is open anywhere |
| Project log | 22:00 daily | Each project with a GitHub repository gets its day in its own `#build` forum post: what reached the default branch, what is in review, what is next. Silent on a day with nothing done |
| Karrot candidates | Mon 09:00 | What is decided on but not yet listed. Silent when there is nothing waiting |
| Karrot sales | Sat 20:00 | The week's sales, with the month, the year and the running total. Silent when nothing sold and nothing is owed |
| Weekly review | Sun 21:00 | Completion stats for the past week as a review draft |
| Mood week | Sun 21:30 | The last seven days in `#mood`: each day's score beside what the agenda got done, the average against the week before, and words that came up in more than one note. Silent on a week with no check-ins |
| Mood cleanup | 04:30 daily | Clears long entries and transcripts older than 14 days (`[mood] raw_retention_days`); scores and notes stay |
| Mood backup | Sun 22:00 | An encrypted copy of `mood.db` on the external disk, with `data/calendar_imported.json` and `data/ask_threads.json` sealed beside it. Says so in `#mood` when the disk is not connected. Off unless `[mood] backup_dir` is set |
| Mood check-in | 21:00 daily | One question in `#mood`. Silent on a day already checked in or already asked. Off unless `DISCORD_MOOD_CHANNEL_ID` is set |

The evening alert stays silent when there is nothing pending. A daily "all clear" ping trains you to ignore the channel, so only the morning brief is unconditional — and it distinguishes a day you finished from a day with nothing on it, rather than reporting both as empty.

### Slash commands

| Command | Description |
| --- | --- |
| `/today` | Show today's agenda |
| `/tomorrow` | Show tomorrow's agenda, numbered |
| `/status [when]` | Completion for a day and the week containing it, plus what's left on it. `when` defaults to today |
| `/add <task> [when] [at] [category] [priority] [project] [cal]` | Add an item, optionally at a time. `category` is offered from the database's own options; left out, it is inferred from how the same activity was filed before. `priority` is optional and offered from the Priority column's options (High / Medium / Low suggested). `project` is offered from the open projects, and linking is what makes a project's next action and last activity readable at all. `when` accepts `오늘` / `내일` / `모레`, `today` / `tomorrow` / `tmr` (any capitalisation), `2026-08-15`, `08-15`, or `08/15`; defaults to today. `cal` also puts it in the calendar, and is off unless you ask |
| `/done <numbers> [when]` | Complete items by their listed number — one or several (`3` or `3,5`). `when` picks the day, or `overdue` for the backlog; defaults to today |
| `/delete <numbers> [when]` | Move items to Notion's trash by number — recoverable there. Takes `when` the same way, `overdue` included |
| `/cleanup [numbers] [cancel\|delete]` | Agenda rows copied from the calendar whose event is gone (moved to another day or cancelled). Without numbers, lists them; with numbers, marks those Canceled (default) or moves them to the trash. The list also comes every Saturday at 09:50, and is only a suggestion: nothing changes until you pick |
| `/change <numbers> [day] [at] [category] [priority] [project] [name] [status] [from]` | Change what an item is or when it is — any combination of day, time, status, category, priority, project and title in one edit. `status` takes any status the agenda offers (In progress, Not started, Canceled, …) or the words `todo`, `in progress`, `done`, `cancel`, `진행중`, `취소`, `안함`. The time is what orders an item within its day; priority never reorders it, so the numbers stay put. `at`, `priority` and `project` take `none` to clear the value; `name` takes one item at a time. `from` picks the list the numbers came off, `overdue` included |
| `/overdue` | Overdue, unfinished items — numbered, so they can be cleared |
| `/build summary` · `open` · `costs [month]` · `tools` · `spend <tool> <amount> [month] [note]` · `log <project>` · `status <project> <status>` | The last seven days of every open project; what is open in each; the cost report for a month (last month by default); the tools as they stand, a month each; a usage charge recorded in Build Spend; one project's day so far, as tonight's post will say it; set a project's status in Notion (a Done one can be reopened). Typed inside a project's forum post, they answer in that post |
| `/brief` | Run the daily brief now |
| `/ops` | Is the bot actually running? Each scheduled job's last run (✅ sent, 💤 quiet, ❌ failed, with its duration), its last success when the last run failed, and its next run; the instance (host, commit, pid, uptime); and which features are on. Answered only to you. See [Is it quiet or broken?](#is-it-quiet-or-broken) |
| `/ask <question>` | Ask alliegent what it thinks, from any channel. It answers where it was asked, from that channel's own reports — costs and project status in `#build`, the snapshot and plan in `#assets`, sales in `#karrot`, the day anywhere else — and from the last two weeks of messages in every channel but `#mood`, and gives a view first, then the reasons. It has no tools and writes nothing |
| `/assets show` · `/assets trend` · `/assets plan` · `/assets gain <amount> [month]` · `/assets retirement` | Latest snapshot with what changed, the recent history, the latest snapshot against the month it is heading for, a realised gain on foreign shares recorded against the year's allowance, and income after retirement in won a month |
| `/karrot …` | Second-hand listings: `list`, `add`, `sold`, `sent`, `paid`, `spent`, `bought`, `sales`, `summary` |
| `/news` | Build the AI news digest now — acknowledges immediately and posts to the news channel when ready (under a minute) |
| `/week` | The last seven days in `#mood`, as Sunday's post has them. Posted to `#mood` wherever it is typed |
| `/talk` | The last two weeks of `#mood` as one block of text to paste into a conversation elsewhere: scores, averages, sharp changes, low stretches, repeated words and notes. Never includes long entries or transcripts. Seen only by you unless typed in `#mood` |
| `/forget <when>` | Delete one day's `#mood` check-in (`2026-10-18`, `10-18`, `today`, `yesterday`) or `all` of them. Answered only to you |
| `/checkin <score> [note]` | Record today's mood, 1 to 5 or a face, with an optional one-line note. A second check-in the same day replaces the score. Seen only by you unless typed in `#mood`. See [Mood check-in](#mood-check-in) |

Everything the bot writes in Discord is English, so nothing needs an input-method switch — except English quiz situations, for the reason given below. Data keeps the language it arrived in — Karrot item names are Korean because they are quoted from a Korean marketplace. Korean date words are still accepted as `when` values.

**Every list is rendered as a fixed-width table** in a code block — the day (number, time, priority, task, category), the backlog, the weekly review and plan, the calendar and the project lists — by the same rules as the asset table: ASCII only inside the block, and column widths measured from the values rather than fixed. Items with no time show `-`, since an empty cell there reads as a value that went missing rather than a task that deliberately has no hour. Titles are frequently Korean, where one glyph occupies two monospace cells, so width is counted in cells and not characters; the title column is the one that gives way when a row would pass 40 columns, which is what a phone shows unwrapped. The priority column shows `H` / `M` / `L` and is left out of any table where no row has one. A list long enough to split across two Discord messages closes the block and reopens it.

The weekly review is one table for the whole week rather than a block per day, with the date printed on each day's first row: the date column groups it just as well, and a dozen two-row blocks is harder to read down than a single column of dates. The weekly plan gives every day of the coming week a row, empty ones included — the shape of the week is the thing being planned, and a day with nothing on it is the row that most needs to be seen.

Every message that shows the day shows all of it: **Left today**, then **Done**, then **Canceled** when anything was called off. What you have already finished is context for how the day is going, but it is not what you are reading the list to decide, so it sits below rather than ticked in among the open items. The Done table drops the state column — every row in it is done — and every section keeps the day's own numbers, which is what `/done` and `/delete` resolve against. That is why the numbers skip within each section rather than restarting at 1. Canceled is listed apart from Done because called off is not finished: it is closed — never left, never overdue — but a day that dropped half its plans should not read like one that did them all. For the same reason it leaves completion rates on both sides: `/status` and the weekly review count done out of what was not canceled, and say how many were.

`overdue` is a list in its own right: `/done 2 overdue`, `/delete 1,3 overdue`. Type it straight through — Discord only moves to the next option when you press Tab, so the day usually lands in the numbers field, and the commands read it back out from there rather than answering "Not a number". Delayed items span days, so no day argument reaches them, and a backlog that can only be looked at is a backlog that stays.

Every message that shows the backlog numbers it identically — the brief, the evening alert, the weekly plan, and `/overdue` — because those numbers get typed into a command that recounts the list itself. The brief stops at ten and points at `/overdue` for the rest; `/overdue` never truncates, since a number the list doesn't show is a number nothing can resolve.

Numbers are per-day, and `/done` and `/delete` take the day as an argument (`/done 2 tomorrow`), so any day's list can be numbered and acted on. Their confirmations name the date, which is what makes a wrong day obvious immediately. A list for a day other than today repeats the argument you'd need.

`/done` and `/delete` take several numbers at once (`3,5` or `3 5`) and resolve them against a single snapshot of the day. Running them one at a time would not be equivalent: completing or trashing item 3 shortens the list, so the item that was 5 becomes 4 and the next command would hit the wrong row.

**Commands post to the same channel their scheduled equivalent uses**, wherever you invoke them from — agenda commands to the agenda channel, `/build` to the build channel, `/news` to the news channel. Run one from somewhere else and you get a one-line "Posted to #channel" instead, so the archive never splits across whichever channel you happened to be in. Run it from the destination channel and it just answers in place.

`/add`, `/done`, `/delete`, and `/change` are the exception: they answer where you typed them, since routing a one-line confirmation would turn every write into two messages.

## Setup

### 1. Notion token

1. Go to <https://www.notion.so/developers/tokens> → **New token** → name it `alliegent` → select the **Notion API** capability → **Create token**
   - The older `notion.so/my-integrations` URL now 404s. If the developer portal is unavailable to you, the equivalent lives in Settings → **Connections** → *Develop or manage integrations*, which only workspace owners can see. On Business and Enterprise plans an owner must first enable token creation there.
2. Copy the token (starts with `ntn_`)
3. Grant it access to your Weekly Agenda and Projects databases — either by selecting them while creating the token, or afterwards from each database's `···` → **Connections**
   - Without this the API returns 404. A valid token does not grant access to databases it hasn't been given.
4. Copy each database's 32-character hex ID from its URL: `notion.so/myworkspace/<DATABASE_ID>?v=...`

### 2. Discord app

1. Go to <https://discord.com/developers/applications> → **New Application**
2. **Bot** → **Reset Token** → copy the token
3. **Installation** → add the `bot` and `applications.commands` scopes → open the generated URL to invite it to your server
4. **Bot** → **Privileged Gateway Intents** → enable **MESSAGE CONTENT INTENT**, if you want the bot to answer when mentioned (see [Talking to it](#talking-to-it))
5. Enable **Developer Mode** (Settings → Advanced), then right-click your server icon → **Copy Server ID**, and each channel → **Copy Channel ID**

Inviting the bot to a server does not give it access to private channels — add it to each one individually (**Edit Channel** → **Permissions**), or its messages fail with `50001`.

Each job posts to the channel matching its kind:

| Variable | Receives |
| --- | --- |
| `DISCORD_AGENDA_CHANNEL_ID` | Daily brief, incomplete alert, weekly planning, week scaffolding |
| `DISCORD_BUILD_CHANNEL_ID` | The `#build` forum: a post per project for its daily log, and an Overview post for `/build`, the weekly summary and the costs. An ordinary text channel still works, without the posts. `DISCORD_PROJECTS_CHANNEL_ID`, its name when it was `#projects`, is read if this is blank |
| `DISCORD_REVIEW_CHANNEL_ID` | Weekly review (falls back to the agenda channel) |
| `DISCORD_NEWS_CHANNEL_ID` | Daily AI news digest |
| `DISCORD_KARROT_CHANNEL_ID` | Karrot listings report |
| `DISCORD_ASSETS_CHANNEL_ID` | Weekly asset prompt |
| `DISCORD_ENGLISH_CHANNEL_ID` | English lesson material in, quizzes and grading out |
| `DISCORD_MOOD_CHANNEL_ID` | The private `#mood` check-in. The one channel with no fallback: left blank, the feature is off |
| `DISCORD_CHANNEL_ID` | Fallback for anything left blank |

### 3. Run locally

```bash
uv sync
```

```bash
cp .env.example .env
```

Fill in `.env`, then dump your real Notion schema:

```bash
uv run python scripts/inspect_notion.py
```

It prints every property with its type, plus a ready-to-paste TOML block. Copy that into the `[agenda.props]` and `[projects.props]` tables in `alliegent.toml` — nothing works until those names match the properties your databases actually have. `[projects.props]` needs only the title and the status: what a project is waiting on and when it last moved are derived from the agenda items linked to it, not read from columns of the Project database. What does have to match is `agenda.props.project`, the relation that carries those links.

Preview any job in the terminal without posting to Discord:

```bash
uv run python -m alliegent.cli brief
```

Jobs: `brief`, `news`, `incomplete`, `planning`, `scaffold`, `projectweek`, `review`, `plan`, `projectlog`, `projectopen`.

Add `--send` to actually post the result to the Discord channel that job uses. This checks the bot token, the channel IDs, and the bot's channel permissions in one go, rather than waiting until 08:00 to discover one of them is wrong:

```bash
uv run python -m alliegent.cli brief --send
```

`scaffold` is the only job that writes to Notion, so it previews by default and needs `--commit` to actually create rows:

```bash
uv run python -m alliegent.cli scaffold --commit
```

`feeds` is a check rather than a job: it fetches each news feed and prints what came back, so a publication missing from the digest can be told apart from one that simply had a quiet day. It needs no Notion token, and exits non-zero if any feed returned nothing usable:

```bash
uv run python -m alliegent.cli feeds
```

Start the bot:

```bash
uv run alliegent
```

### 4. Run it on the Mac mini

The bot runs from a checkout at `~/work/alliegent` on a Mac mini reachable over Tailscale, under launchd. Install the jobs for whoever is logged in:

```bash
./scripts/install_service.sh
```

The plists in `scripts/` are templates: launchd expands neither `~` nor `$HOME`, so a committed plist would have to hardcode one person's home directory — and name them, in a public repo. `install_service.sh` fills `__HOME__` in at install time.

To restart the bot:

```bash
launchctl kickstart -k gui/$(id -u)/com.alliegent.bot
```

Logs are in `~/Library/Logs/alliegent/` — `stderr.log` for the bot, `update.log` for the updater.

**Staying current.** The code is edited on the laptop and runs on the mini, so the two drift apart with every push. `scripts/self_update.sh` runs every 15 minutes: it fetches `main`, runs the test suite, and restarts the bot only if the tests pass. A commit that fails is reset back to the previous one, so a bad push leaves the running version serving rather than taking the bot down, and the next good push recovers on its own without anyone logging in.

It skips entirely when the working tree on the mini is dirty. Editing directly on the server and auto-pulling do conflict, and of the two failures, losing work in progress is the one that can't be undone by rerunning.

### 5. Deploy to Fly.io

Fly is no longer where this runs — the mini replaced it, and the machines were destroyed on 2026-08-19. The app and its secrets still exist, so `fly deploy` would bring it back; these notes are kept for that case.

**Only ever run one instance.** Two copies of the bot both hold a gateway connection and both run the scheduler, so every scheduled message is posted twice and slash commands race: whichever loses the race logs `404 (10062) Unknown interaction` followed by `400 (40060) Interaction has already been acknowledged`. That pair in the log means a second instance is running somewhere, not a bug in the command.

This is exactly how the mini migration went wrong, twice. `fly scale count 0` was run, but machines were present and `started` afterwards, and Fly kept serving alongside the mini until the duplicate posts gave it away. Destroying them didn't hold either: `.github/workflows/fly-deploy.yml` deployed on every push to `main`, so the next commit rebuilt the machines within a minute — including the commit that documented them as destroyed.

That workflow was cut back to `workflow_dispatch`, and has since been deleted along with its `FLY_API_TOKEN`. With the mini pulling `main` itself, a push is already a deploy, and a second automatic one lands a second bot — a deploy to Fly is now something that has to be run by hand, with the mini stopped first. `fly status` showing no machines is the check — not that a scale or destroy command was issued at some point.


```bash
fly launch --no-deploy --copy-config
```

Secrets go to Fly, never into the repo:

Rather than retyping them, pipe the filled-in `.env`:

```bash
grep -E '^[A-Z_]+=.+' .env | fly secrets import
```

```bash
fly deploy && fly status
```

The machine must not auto-stop. A Discord gateway connection is long-lived and takes no inbound HTTP, so `fly.toml` deliberately has no `[http_service]` — if the machine suspends, the bot goes offline and scheduled jobs never fire. `fly launch` re-adds that block every time it runs; remove it again.

**That is also why `fly status` belongs in the deploy command.** With no HTTP service, Fly has no reason to start a stopped machine, so deploying onto one succeeds with no error and leaves the bot down. If the state is `stopped`, start it:

```bash
fly machine start <machine-id>
```

## Talking to it

Mention the bot and it answers, using the same agenda underneath:

```
@alliegent 내일 뭐 있지?
@alliegent 장보기 내일 추가해줘
@alliegent Diary 끝냈어
```

It can read any day, list what's overdue, add items, mark them done, set their status (`@alliegent Hyun 진행 중으로 바꿔줘` — in progress, on hold, back to not started, canceled, or any status the database has, matched as `/change status` matches it), move them to Notion's trash, and create calendar events.

Adding takes what `/add` takes, said in words: a time ("오후 3시"), a category, a priority, a project — `@alliegent 내일 오후 3시 치과 예약, Personal, 중요도 High`. Only what you say is filled in. Category, priority and project must be values Notion already has (matched ignoring case, projects the way `/add` matches them); anything else is left empty and the reply says so, rather than a new option appearing in Notion. Without a category it is guessed from how the same activity was filed before, as on `/add`; a time typed into the title ("Cafe shift 11AM") counts too. No day means today, and the reply says so. A day that has already passed is not added: it asks which day you meant. Deleting is a trash move, not a hard delete — the row is recoverable in Notion, which is what makes it safe to expose. Changing an item's date is not exposed: a silently moved item is hard to notice and hard to undo, unlike a trashed one you can see in the trash.

Tasks and events go to different places, and it decides which: something happening at a set time ("dentist at 3pm tomorrow") becomes a calendar event, while something to get done ("book a dentist appointment") becomes an agenda item. When a request could be either, it asks.

It answers in English whichever language you ask in, matching the rest of the Discord surface — but item titles are quoted back exactly as they appear in Notion, since a translated title no longer names the row it refers to.

Only mentions trigger it. Replying to everything would talk over conversations and bill for the privilege. Context is kept per channel for about six exchanges, so follow-ups ("then move that one to Wednesday") resolve without repeating yourself.

Runs on Sonnet 5 at low effort — chat is latency-sensitive and each turn is small. Roughly $1–2/month at twenty messages a day.

**This needs the Message Content intent**, which is privileged: discord.com/developers → your app → **Bot** → **Privileged Gateway Intents** → enable **MESSAGE CONTENT INTENT**. Without it, messages arrive with empty content and the bot looks like it's ignoring you. If the app requests the intent without it being enabled, Discord refuses the connection outright — so when that happens the bot logs the fix, drops the chat feature, and starts anyway rather than taking the scheduled jobs down with it.

Chat is skipped entirely when `ANTHROPIC_API_KEY` is unset, and the intent isn't requested at all.

## The calendar

Read over CalDAV with an app-specific password, not an ICS subscription link. An ICS link is unauthenticated — anyone holding it can read that calendar, and an iCloud one is revocable only by unpublishing the calendar — whereas an app password publishes nothing and can be revoked on its own from the Apple ID account page. ICS feeds still work as a fallback (`CALENDAR_ICS_URLS`) and log a warning when used.

Today's events appear at the top of the daily brief, above the to-do list: that part of the day is already committed, and the tasks have to fit around it. All calendars are read and merged into one time-ordered list, with all-day events first; the same event in two calendars prints once. Reminder lists are skipped — they hold no events.

Recurring events are expanded client-side by the same code for both sources, rather than trusting whatever a server chose to expand, so "every Tue and Thu at 19:10" and the weeks that were cancelled behave identically either way.

Writing is opt-in and narrow. `ICLOUD_WRITE_CALENDAR` names the one calendar new events go into and has no default — writing into whichever calendar came back first is not a guess worth making on a real calendar. The bot can create events but not edit or delete them: a created event is easy to spot and remove, while a misread request that alters an existing one is not.

`/add … cal: true` mirrors the item into `ICLOUD_WRITE_CALENDAR`, as a 30-minute event when it has a time and an all-day entry when it does not. **Nothing goes into the calendar unless asked.** It used to follow the time — an item at an hour went in, a bare task stayed out — on the reasoning that something happening at an hour is what a calendar is for. In practice most timed rows are shifts and classes that are *already* in the calendar, so the rule wrote a second copy of them and each one had to be deleted twice. Typing `cal: true` on the few items that are genuinely new appointments is less work than that, and the distinction between the two tools survives either way: a chore belongs on a list, and a calendar filled with chores stops showing what the day is committed to.

Thirty minutes because an agenda item carries a start and nothing else. A wrong end is easy to drag in the calendar; a missing event is not.

The Notion row is written first, so a calendar failure reports itself on its own line rather than failing the whole command — the task is in the agenda either way.

**Events put in the calendar are copied into the agenda.** Every 15 minutes the next 14 days of every calendar are read, and each occurrence not already in the Weekly Agenda becomes a row: its title, its day, its start time when it has one, and a category. A recurring event gives one row per day it falls on. Rows are added only — a moved event appears on its new day as a new row and the old one stays; a cancelled one stays in the agenda. Following edits and deletions would mean deleting rows on the calendar's say-so, and a misread deletion costs more than a stale row you can tick off. It needs CalDAV (an ICS feed is read for the brief but not synced from) and a `Calendar ID` text column in the agenda (`agenda.props.calendar_id`; `""` switches the import off). `[calendar_import]` in `alliegent.toml` sets how often (`every_minutes`, `0` for off) and how far ahead (`days`).
- **All-day events are not copied.** Holidays, birthdays and trips mark the day rather than being something to do in it, and as rows they only crowd the agenda. `include_all_day = true` under `[calendar_import]` copies them too.

- **The category comes from the calendar it is in.** The calendar's groupings are not the agenda's, so `CALENDAR_CATEGORIES` in `.env` says which calendar files under which category, as `Calendar=Category` pairs separated by `;` — in `.env` rather than `alliegent.toml` because calendar names are personal and that file is public. A calendar left out takes the category inferred from how the same title was filed before, as `/add` does. A mapping that names a category the agenda does not have is ignored rather than written, since writing it would quietly add a new option. `uv run python -m alliegent.cli calendars` lists the account's calendars against the agenda's categories and shows what each currently maps to.
- **An occurrence is added once.** Its key — the event's UID and its day — is written in `Calendar ID`, and also kept in `data/calendar_imported.json`, so a row deleted in Notion because it was not wanted does not come back on the next run. A row already there under the same title on the same day is taken to be the event: that is how an item added with `/add … cal: true`, which went into the agenda first, is not imported back as a second copy.
- **The brief prints it once.** An event that is in today's agenda list is left out of the brief's calendar block, since the list is where it can be ticked off.
- **It says what it added, and fails quietly.** A run that adds rows posts them to the agenda channel; a run that adds nothing posts nothing. A calendar that cannot be read says so once a day rather than every 15 minutes. `uv run python -m alliegent.cli calendarimport` previews what the next run would add, and `--commit` adds it.

**A calendar that can't be read says so in the brief.** The block is simply absent otherwise, which is indistinguishable from a day with no events — that hid an expired app password for a week. An authorisation failure is named specifically, because it will not clear up on its own: only a new app-specific password from appleid.apple.com fixes it.


## The AI news digest

At 09:00 the digest covers **yesterday** — at nine in the morning the day's own stories have barely been filed, and the day that just finished is the one worth reading about.

The digest is built to be scanned, not read through. A `🏷️` line of the day's subjects comes first, so the question "is there anything for me today" is answered without scrolling; each headline is itself the link, which removes a line per item; and summaries are a sentence or two rather than three. Link previews are suppressed on send — five articles would otherwise drag in five cards, each taller than the entry above it.

Stories come from the feeds listed in `news_feeds.py` (TechCrunch, The Verge, Ars Technica, MIT Technology Review). The model picks five and writes them up in English and Korean; it does not go looking for news itself.

**VentureBeat was dropped on 2026-09-24.** Its feed answers 429 to one request a day, and to a browser user agent as well, so it is a bot check rather than a rate limit and there is no URL to move to. This is the failure `cli feeds` exists for: the feed had been quiet since around the 18th and the morning log could only say it had contributed nothing, which reads the same as a slow news day.

**It used to search, and that is worth knowing about before changing it back.** Letting the model search read well, but every search result stayed in its context and was re-read on each following step, so the input grew with roughly the square of the search count. One digest measured anywhere from 89k to 437k input tokens with no way to predict which, and on 2026-08-21 the call ran past its fifteen-minute ceiling and delivered nothing at all. Below about seven searches the model would rather stop than guess, and it started citing "top AI news today" roundups instead of articles.

Reading feeds instead fixes those by construction rather than by tuning:

| | Search | Feeds |
| --- | --- | --- |
| Input tokens | 89k–437k, unpredictable | ~1.2k |
| Time | 5–15+ min, sometimes never | under a minute |
| "Yesterday" | an instruction to honour | a filter on the feed's own date |
| Links | sometimes roundup pages | always the article |

The cost is a list to maintain. A feed that moves or dies goes quiet rather than failing, so any feed contributing nothing is named in a `no articles from:` warning — worth reading if the digest starts looking thin.

Delivery is Discord, plus Gmail if `AI_NEWS_EMAIL_TO` is set.

## English lesson review

Post what a lesson left behind into `#english-review` — the PDF, screenshots, pasted notes, a reference link — and it becomes four linked Notion databases: the lesson, the expressions worth keeping, the corrections, and every quiz question asked. That evening a five-question quiz goes out; reply to it with your answers and each is graded against what the tutor taught. This is the one channel the bot reads without being mentioned, because receiving material is its whole job.

**The PDF is the lesson; a reference link is background.** They are sent to the model labelled apart, and expressions and corrections come only from the lesson material. A public grammar page is the same for everyone, so a quiz built from it would be a grammar exercise, not a review of what you said. A link posted on its own is attached to today's lesson instead of creating a second one — the PDF and its link usually arrive as two messages.

**British Council's pages refuse requests from servers** — HTTP/2 streams reset, HTTP/1.1 never answers, from both the laptop and the server. When the page cannot be read, its address is passed instead: it names the grammar topic, and standard grammar is something the model already knows.

Cost is kept down deliberately. PDF text is extracted on the server with `pypdf` and only the text is sent; sending the file makes the model process every page as an image as well, several times the tokens for the same words. The original goes only when a PDF has no text layer. Quiz questions come from the stored context, so asking costs nothing — only extracting a lesson and grading call the model.

**Quiz situations are the one place the bot writes Korean.** Tried in English they leaked the answer through the words that set the scene — "how would you say you're *willing* to do that" defines *be up for* rather than asking for it. A Korean situation makes you produce the English instead of recognising it. The heading, the instruction and the feedback around it stay English.

Answers are read as a **reply to the quiz message**, which is how they are told apart from new lesson material posted while a quiz is open. Numbered lines land on their numbers, plain lines fill in order, and a skipped number stays empty rather than shifting every later answer onto the wrong question.

**Earlier phrases come back on a schedule.** Each evening the Reviews history is read and every phrase gets a next date by a fixed rule, with no model involved: 1 day after it was asked, then 3, 7 and 21 days for each Correct answer in a row. A Missed answer starts it over at 1 day; Close keeps the current gap without growing it. A quiz left unanswered changes nothing. The quiz is three questions from today's lesson and two due reviews, most overdue first, each side topping up the other when it runs short; reviews are marked 🔁. The schedule is recomputed rather than stored, so editing a result in Notion moves the phrase too.

On days without a lesson a short review-only quiz of up to two due phrases goes out, and nothing at all otherwise. `english_review_without_lesson = false` under `[schedule]` makes those days silent again, leaving due reviews for the next lesson's quiz.

A lesson counts as today's until it has been quizzed: material that reaches Notion a day or two after the lesson, because it was reviewed later, is quizzed that evening, for up to `english_quiz_catch_up_days` (default 7) after the lesson's date.

`english_quiz_today_only = true` under `[schedule]` keeps earlier phrases out of lesson-day quizzes: the quiz is today's lesson alone, up to five questions, and three expressions make three questions. Results are still recorded, so the schedule keeps running if review-only days are turned on.

Each Reviews row carries a **Position**, the question's number in its quiz, and answers are matched back by it. The rows of one quiz are written within the same second, so Notion's created time ties and once put answers on the wrong questions. The bot adds the Number column itself the first time it records a quiz; if the integration may not change the database, add a Number property named `Position` by hand.

**Between lessons, start a message with `?`.** `? I am boring today` comes back corrected, `? 약속을 미루다 영어로?` comes back as the natural English, each with a line or two on why. Up to two expressions worth practising and any correction are saved under a `Practice` lesson for the day, so they are quizzed that evening like a lesson's and then join the review schedule. A question asked after the evening quiz has gone out is saved for tomorrow's. English that was already natural is said to be, and nothing is saved. The prefix is what tells a question from pasted lesson notes, which are plain text too; a message with a PDF or image attached is always lesson material.

The pre-lesson review and the monthly mistake report are still to come.

## Mood check-in

A low-effort daily record of mood and energy, kept so patterns can be seen and, when wanted, handed to a longer conversation elsewhere. The bot records, notices and summarises; it does not counsel, diagnose or interpret, and it does not offer advice nobody asked for.

**Everything stays on the machine.** Check-ins live in a SQLite file, `data/mood.db` by default (`[mood] db_path` in `alliegent.toml`), created owner-only (`0600`) in an owner-only directory. Nothing is written to Notion. `data/` is gitignored and survives the updater's `git reset --hard`, which leaves ignored files alone.

**`#mood` should be private**, with the bot and you as its only members. Its channel never falls back to `DISCORD_CHANNEL_ID`, so a missing ID switches the feature off rather than sending check-ins somewhere shared. `/checkin` used from any other channel answers only to you.

A score is a digit from 1 to 5 or a face (😞 1, 😕 2, 😐 3, 😊 4, 😁 5, and a few more of each). The confirmation is one line with the date and the score; what you wrote is acknowledged, never echoed back.

**Answering in `#mood`.** At 21:00 the bot asks one question. Everything posted in `#mood` is read as that day's check-in, without a mention:

- `4` or `😊` scores the day; `2 couldn't focus` scores it and keeps a one-line note.
- One short line (up to 200 characters) is a note. A score can follow in a second message.
- Anything longer, or on more than one line, is kept whole as the day's entry. The bot does not summarise it or guess a score from it; send a number or a face to score the day.
- A voice memo is transcribed on the Mac mini with [mlx-whisper](https://github.com/ml-explore/mlx-examples/tree/main/whisper) and kept as an entry, like long text. It needs Apple Silicon and `brew install ffmpeg`; the model (`[mood] whisper_model`, about 1.6 GB) downloads from Hugging Face the first time. The audio is deleted once transcribed.
- A second answer the same day overwrites what it carries and keeps the rest. Anything sent before 04:00 counts for the day before.

**The week** is worked out on the machine, with no model involved. It states what the scores were, how much of the agenda got done on low and high days, and which words repeated in notes; it does not say what any of that means. Long entries and transcripts are never read for it.

**Noticing.** Three rules, kept as constants at the bottom of `mood.py` so they can be tuned once there is data:

- three days in a row scored 2 or lower,
- three evening questions in a row left unanswered,
- the last seven days averaging a point or more below the four weeks before.

When one fires, `#mood` gets one line, once: an offer to talk, with `/talk` to start from. It is not repeated for seven days and never followed up. After three unanswered evenings the offer goes out instead of a fourth question.

**The safety line.** Seven or more days in a row scored 2 or lower, or anything written in `#mood` that suggests danger (죽고 싶다, 자해, *want to die*, and similar), gets a different message instead: reach someone close, or call 자살예방상담전화 **109** (24 hours), or 112 / 119 in an emergency. The danger message is sent every time, with no cooldown. These are the one place `#mood` writes Korean, because the line it points to is a Korean service. The bot does not diagnose, assess or interpret, and gives no advice nobody asked for.

**Keeping and forgetting.** Long entries and transcripts are cleared after 14 days; scores and one-line notes are kept. Deleted and cleared text is overwritten in the file (`secure_delete`), and `/forget all` also vacuums it. Copies in backups made before a `/forget` remain until those backups rotate out.

**Backups** go to a folder on the external disk, once a week, encrypted. Set it up once:

```bash
uv run python -m alliegent.mood newkey     # prints a key
```

Put the key in `.env` as `MOOD_BACKUP_KEY`, and keep a second copy somewhere other than the Mac mini (a password manager): without it the backups cannot be read. Then set `backup_dir` under `[mood]` in `alliegent.toml` to a folder on the disk, for example `/Volumes/Backup/alliegent-mood`, and create that folder. The bot never creates it, because a folder created while the disk is unplugged would land on the internal drive. The last eight backups are kept (`backup_keep`). To restore one:

```bash
uv run python -m alliegent.mood restore /Volumes/Backup/alliegent-mood/mood-2026-10-18.db.enc restored.db
```

**The small state files ride along.** `data/calendar_imported.json` (so a row deleted in Notion is not imported again) and `data/ask_threads.json` (so a reply still continues an `/ask` answer) live only on the Mac mini too. Each week they are sealed into one more file in the same folder, `state-YYYY-MM-DD.json.enc`, with the same key and the same eight-week rotation. Losing them would not lose anything personal: deleted calendar rows would come back once and follow-ups would start afresh. A file that does not exist yet is left out.

**Rehearse a restore** once after setting this up, and again after changing the key or the disk. It reads the newest backups and writes nothing:

```bash
uv run python -m alliegent.state_backup check /Volumes/Backup/alliegent-mood
# mood: mood-2026-12-13.db.enc — 58 check-ins, last 2026-12-13
# state: state-2026-12-13.json.enc — calendar_imported.json (212 entries), ask_threads.json (14 entries)
```

It exits non-zero when either backup is missing or cannot be decrypted, which is usually a key that does not match the one in `.env` or the password manager. To actually restore, stop the bot first (it holds both files in memory and would write its own copy back), decrypt into a new folder, and copy what you need into `data/`:

```bash
launchctl bootout gui/$(id -u)/com.alliegent.bot
uv run python -m alliegent.state_backup restore /Volumes/Backup/alliegent-mood/state-2026-12-13.json.enc /tmp/restore
uv run python -m alliegent.mood restore /Volumes/Backup/alliegent-mood/mood-2026-12-13.db.enc /tmp/restore/mood.db
cp /tmp/restore/* data/
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.alliegent.bot.plist
```

**What may leave the machine.** Nothing, as built: no part of `#mood` calls a model. The rule if one is ever added is that only scores and one-line notes may be sent; long entries and transcripts stay in `mood.db`. `/talk` is for carrying elsewhere by hand, so it follows the same rule. Mentioning the bot in `#mood` is still a check-in, so nothing written there goes to the chat agent. The one exception is the weekly backup when `backup_dir` points at a synced folder such as iCloud Drive, which is how this setup runs: what leaves is the encrypted file, unreadable without `MOOD_BACKUP_KEY`.

## Assets

A weekly snapshot, typed in by hand. Korean banks have no personal API worth building on and scraping survives neither the certificates nor the one-time codes, so the division of labour is the other way round from everything else here: a person writes seven numbers into Notion once a week, and the bot does the part a person will not — compare, weigh, and show the trend.

**Locked money is in the total and shown apart from it.** `Pension`, `Deposit` and `Mom` are assets that cannot be drawn on; a single net-worth figure reads as money you could spend. Both numbers appear together every time, which is half the point of the feature. **Expected money is kept out of the total.** `ESPP` still accruing, a `Bonus` not yet paid and a `Reimbursement` spent on the company's behalf and not yet paid back are real but not held; inside the total, every weekly change would mix money earned with an estimate revised. They get their own section, summed as `EXPECTED`, with `TOTAL+EXP` beneath for the combined figure. Separate columns rather than one, because they move differently — ESPP builds up each payday, a bonus is a single estimate, a reimbursement comes back with a pay run — and one column would hide which had changed. `Reimbursement` is a Number column in the Assets database; it is the newest, so a rollover writes it only when it holds something, and a database without it still works.

**`Vested` is company stock actually owned** — vested RSUs and ESPP shares once bought. They sit in the same brokerage account as the same shares, so they share a column. ESPP contributions that have not been used to buy anything yet are `Expected`. When an offering period closes the purchase price is set, and the next day the contributions move into `Vested`. The dates are listed in `espp_purchase_dates` rather than recurring, because the plan sets each cycle's dates and they drift. What moves is the amount paid in; the shares are usually worth more, so `Vested` needs updating to their market value once they arrive.

The bonus is paid at the end of September and March, and on the first of the following month it moves into `Savings` on its own. The move is written as that day's row with every other figure carried over, never as an edit to an earlier row: that row recorded what was held on its own date. It is announced in `#assets` with the amounts, since balances are also entered by hand — once the bonus is in `Savings`, adding it again from the bank balance would count it twice.

**A rollover due before the next Monday is announced in Monday's prompt.** The move takes whatever the bucket holds when it runs, which between two Mondays is the figure typed into Monday's row — so an estimate left in `Bonus` on the 29th is the estimate that lands in `Savings` on the 1st. The warning names both buckets and the date, and gives the entry for both ways the money can stand that week: already arrived — count it in the target and set the source to 0, so the move has nothing to carry — or not yet — real amount in the source, left out of the target. Pay can land before the move, a bonus with the month's salary, and advice written only for the second case put the money in twice. It appears only in the week the move falls in: a warning repeated for a month is one that is no longer read.

Monday's prompt carries last week's figures rather than presenting a blank form: editing numbers is faster than recalling them, and a bucket you forgot shows up as one that did not change. Recording twice in the same week corrects that week's row instead of adding a second — otherwise the next comparison would measure a change of zero.

Every amount lives in Notion. Nothing in this repository contains one, and the examples and fixtures are invented.

## Monthly plan check

A 💰 Plans database holds one row per month (`Month` titled `YYYY-MM`) with the targets for that month's end — `Target Total`, `Target Liquid`, `Target Locked`, and a `Low`–`High` range — what the plan expects to arrive from the employer — `RSU Vest (net)`, `ESPP Buy`, `DC` — and `Auto Invest`, the standing orders into IRP and funds. `Realized Gain` is filled in by hand in a month when shares are sold. `NOTION_PLANS_DB_ID` switches it on, and it needs the Assets database as well.

**A month closes on the first snapshot dated on or after the following 1st.** The 1st usually has nothing on it, so the next snapshot stands in: the check runs daily and reports once, on the day that snapshot exists, then links the month's row to it through `Actual Snapshot`. The link is the record that the report went out — the next day's run finds the row linked and says nothing. On the 1st itself, with no snapshot yet, it asks for one.

**The month's change is split by where the money came from, and the parts add up.** Savings is the change in Savings. Auto invest is `Auto Invest` in the plan: what leaves pay by standing order into IRP and funds. It is saving, but it lands in Pension and Stock/Funds, where it would otherwise read as returns. Company inflows are the plan's RSU, ESPP and DC for the month — DC included because a pension that grew only by its contribution earned nothing. Market is what Stock/Funds, Vested and Pension did beyond all of that. Deposit and Mom are none of these and get a line of their own when they move, so the parts always sum to the change in Total. Auto invest and the inflows are the *planned* figures; when what arrived differs, the difference lands in Market, and the report says so.

**What it warns about**, with the thresholds in `[plans]` in `alliegent.toml`:

- **SNOW over 30% of Liquid.** SNOW here is Vested plus the `SNOW` column in Assets — company stock sold out of Vested and kept in Stock/Funds is still the same company, and Vested alone would understate it. `SNOW` is a detail of Stock/Funds, never a bucket of its own, and is never added to a total.
- **Three months in a row closing under Low.** The month's row is marked `Revised` and the report says to recompute the remaining targets. A month nobody linked breaks the run rather than counting either way.
- **Cash saved against `Cash Save Target`.** The change in Savings is what the month's spending left behind, so it measures spending without anyone keeping a list — and spending that changes month to month is hard to average and easy to guess wrong. A short month is flagged; a vesting or bonus month shows the number without judging it, since the RSU tax and the bonus rollover move Savings too.
- **A vesting month** — any row with `RSU Vest (net)` — reminds you to check 35–40% was sold to cover the tax.
- **A month with a sale** shows the year's realised foreign-stock gains against the ₩2,500,000 allowance, and warns once they pass it.

Preview it without writing anything — no link, no `Revised`:

```bash
uv run python -m alliegent.cli plan
```

On a day with nothing to report it says how many months of plan it read, which is enough to prove the database id, the integration's access and the column names before the first real run.

**Between checks, from Discord.** `/assets plan` holds the latest snapshot against the month it is heading for — the first row not yet behind it — and writes nothing, so a look taken mid-month cannot change what the 1st finds. A snapshot part-way through a month reads short until that month's pay and inflows land, and the reply says so. `/assets gain <amount> [month]` adds a realised gain to the month's `Realized Gain` (a loss as a negative number; added, not replaced, since a month can hold more than one sale) and answers with the year's total against the allowance. A month with no row of its own — a sale before the plan began — goes on the first row of the same year, because the allowance counts the year, not the month.

## Asking for an opinion

`/ask <question>` is the other half of the mention chat. The chat agent manages the agenda — it looks things up and adds, completes and deletes. `/ask` gives a view: "should I cancel this?", "is the Stockpulse work slowing down?", "can I move more into the funds this month?" It works in every channel and answers in the one it was typed in, never routed elsewhere.

A view is only worth having if it is made from your numbers, so the command reads the channel it was typed in and gives the model the same reports the bot would post there: the project week and the cost report in `#build`, the latest snapshot and the plan in `#assets`, the sales report in `#karrot`, and the day's brief in the agenda and review channels or any channel it does not recognise. A post inside a forum counts as the forum. The model is told not to invent a figure that is not in them, and to say so when they do not answer. It talks the way a thoughtful colleague would — what it thinks first, then why, in plain sentences with no headings or verdict-and-reasons labels — and disagrees, kindly, when it thinks you are wrong.

**It also reads the channels themselves.** Besides the reports, it reads what was recently written in every configured channel — the last 14 days, up to 150 messages each, and the 8 most recently active posts in a forum — so "what did I decide about the pricing?" or "did anyone post about the move?" can be answered from what was actually said, wherever it was said. The model is told to name the channel it relied on, and to say so when the answer is not there. The budget is shared across channels (about 36,000 characters together), so a busy channel loses its oldest messages rather than crowding out the others. Channels are read together, a complete read is reused for five minutes, and one the bot cannot read (it needs *Read Message History* there) is named as unreadable instead of failing the answer. Other people's messages are only readable with the message-content intent, which is on whenever the mention chat is. **`#mood` is never read**: it was built on the rule that what is written there stays on this machine, and `/ask` sends what it reads to the Anthropic API, so it is left out by id — even if it shares an id with another setting — along with any thread under it.

**Follow up by replying.** Reply to one of its answers (Discord's *Reply*) and it carries the conversation on: the earlier questions and answers go to the model with the new one, and the reports and channels are read afresh. A mention is not needed. Replying to an earlier answer picks up from that point, and only the last six exchanges are sent. Which messages are answers is kept in `data/ask_threads.json` (the 300 newest), so a conversation survives the restarts that come with each update. A mention still goes to the agenda chat as before, and a reply to an answer never reaches it, so a follow-up question can never change a row.

**It stays quick, and gives up politely.** The reports are read together rather than one after another, a complete set is reused for five minutes so a follow-up in the same channel is fast, and anything still running after 25 seconds is left out and named to the model (`Not available just now: costs`) instead of holding the answer up. The model call itself gives up after a minute with a short apology. The log says where the time went (`ask in build: reports 3.2s, answer 6.1s`), so a slow one can be told from a slow model.

It has no tools and writes nothing, which is why it is kept apart from the chat agent: asking for an opinion can never change a row. A report that cannot be read is left out rather than failing the answer. The reports go to the Anthropic API together with the question — amounts included, in `#build` and `#assets` — as the agenda does when the bot is mentioned. It needs `ANTHROPIC_API_KEY`. It answers in the language you ask in — the one place the bot does not default to English, since an opinion is a conversation and is easier to take in your own language — and quotes names and item titles exactly as the reports have them.

## Retirement income

A 🌅 Retirement Income database holds one row per source of income after work stops — a public pension at home or abroad, a company pension, what the investments will be drawn down as — with `Monthly` in the currency it will be paid in, `Currency`, `Start Age`, `Status` (`Confirmed`, `Estimate`, `Unknown`) and a `Note`. `NOTION_RETIREMENT_DB_ID` switches it on, alongside the Assets database.

It is kept out of both the snapshots and the plan on purpose: those measure what is held now, and income that starts decades away would read there as money on hand. `/assets retirement` lists every source in its own currency and in won a month, converted at the day's European Central Bank reference rate ([Frankfurter](https://frankfurter.dev), no key) and never stored, since a rate written down would be wrong the next day. A source with no amount yet stays in the table as `?` and is named under it, so a total over what is known so far is not mistaken for the whole.

## Build costs

A 🛠 Build Tools database holds one row per tool used to build and run the services — `Cost` in the currency it is billed in, `Currency`, `Billing` (any of `Monthly`, `Yearly` and `Usage`), `Usage (mo)`, `Since`, `Renews`, `Status` (`Active`, `Trial`, `Cancelled`) and a `Note`. `NOTION_BUILD_TOOLS_DB_ID` switches it on. Two sources, because the bills behave differently:

- **Subscriptions are typed once.** The bot does the arithmetic: `Cost` is the plan fee, and a yearly plan is a twelfth a month. A tool billed by use on top of a plan has both `Monthly` (or `Yearly`) and `Usage` chosen, and a typical month's usage is added to the plan fee. That usage is `Usage (mo)` if you type one, and otherwise an average of what Build Spend has recorded (below) — so it needs no typing once a month or two of charges are in. With neither, it is counted at the plan fee alone and named as such. A tool billed by `Usage` alone has no plan, and until it has a record its `Cost` is read as the monthly estimate. Each foreign currency is converted at the day's European Central Bank rate, looked up and never stored. The fixed total is also given in dollars (`In dollars: ≈ $… a month · ≈ $… a year`) at the same day's rate, since many of the tools are billed in them; the won figure is the one the rest of the bot works in. A `Cancelled` row stays as history and leaves the sums; a `Trial` is named and costs nothing until it converts.
- **The Anthropic API is read live.** Usage moves every day, so a figure typed last week is stale. With `ANTHROPIC_ADMIN_KEY` set — an organisation admin key (`sk-ant-admin…`) from the Console, which is not the key the bot calls the model with and can read usage and nothing else here — the bot reads the cost report. Without it, nothing is missing but the line; keep the API in the database as a `Usage` row if you want an estimate there instead, and not both, or it is counted twice.

**What a month really cost.** The real charge is recorded in a 🧾 Build Spend database, one row per tool per month — titled `YYYY-MM` (as the plan rows are), with a `Tool` relation to Build Tools and an `Amount` in that tool's own currency. Only tools billed by usage need rows; plan fees are calculated from Build Tools. `NOTION_BUILD_SPEND_DB_ID` switches it on, and it is optional. `/build spend <tool> <amount> [month]` writes a row from Discord, so Notion need not be opened: the tool is offered from those billed by usage, the month defaults to this one, and the reply gives the tool's total for that month. Two rows for one tool in a month are added, since a second invoice is a second row and not a correction; a row whose title is not a month is skipped rather than guessed.

**The average.** The usage estimate is the sum of the three complete calendar months before the month being estimated, divided by the months counted. The month in progress is left out, since it is not finished. A month in that span with no row counts as nothing, but only from the tool's first record on, so a tool recorded for two months is averaged over two. Calendar months rather than "the last three with a row", because a prepaid credit bought in May would otherwise sit in every estimate until three newer rows pushed it out. A computed figure shows a `~` in the table (`20+~15`), and a `Usage (mo)` you type overrides it. For the settlement the average stops before the month being settled, so October's actual is never inside the estimate it is held against.

**The live figure stays out of the fixed total.** A month still running has only part of its bill, and inside a monthly total it would climb all month and reset. It sits beneath the table next to last month's full figure, and the total *with the API* uses the last complete month. Months are cut at midnight UTC, which is how the report is bucketed, so the first and last day of a month can differ from the invoice by a few hours.

**By project.** A `Projects` relation on each row says what the tool is for. A tool for several projects is split equally between them — the one rule that needs no weights kept up to date, and it adds back to the fixed total to the won, the odd won going to the first projects rather than being rounded away. A tool with no project is **Shared**, listed last and not spread across all of them: the editor or the Claude plan serves everything, and who a tool is for is exactly what the column records. The API is not split, since the cost report is by organisation, not by project. The table appears once any tool is linked.

**The report.** `/build costs` — and the same text on the 1st, for the month just ended — says what was spent, not what the running rate is:

- the month against the month before, by tool and by project;
- **the year so far**, January to that month;
- **the year expected**: the year so far plus the months left at the current rate — plan fees and each usage tool's average, and the API's mean of its last three months.

Amounts are in won with an approximate `≈ $` beside the totals. A few rules keep the figures honest:

- **Plan fees are spread evenly.** A yearly plan is a twelfth of its price in every month, so months compare; paid in one go in March it is still counted from January.
- **A month with no row counts as nothing** — except the month being reported, which takes the tool's estimate and is named (`No record for September, counted at the estimate: …`), so an estimate is never mistaken for an invoice.
- **A tool counts from its `Since` month**, or from January when that is empty. Set `Since` for anything started this year, or the year so far is overstated.
- **Cancelled tools and trials are not counted, in past months either.** There is no end date to say when a cancelled tool stopped; keep a tool `Active` until the year's figures no longer need it.
- **Everything is converted at today's rate**, not each month's own: a rate history is not kept, and the figures are for planning, not for the books.

`/build tools` is the table of tools as they stand, a month each, with the fixed total and the dollars. The Sunday summary carries one line under the week: the fixed total, the API so far this month, and anything renewing within two weeks. A renewal inside that window is the point of the `Renews` column — long enough to cancel in time.

## Projects forum

`#build` is a Discord **forum**, and each project with a repository has a post in it that collects its days. A project is in the forum when its row in the Projects database has `GitHub` filled in — `owner/repo`, several separated by commas, or the URLs as copied from the browser (`/pulls` and all). A project without one stays out, which is how the forum is limited to the projects there is code to report on.

At 22:00 each such project gets one message in its post:

- **Work done** — what reached each repository's default branch that day, one line per pull request however many commits it had, a line for anything pushed straight to the branch, and any agenda item linked to the project that was finished that day — the work that is not code. Merge commits with no pull request say nothing and are left out. Pull requests are found through their commits rather than by listing merged pull requests, because a merge-commit merge keeps its commits' original dates and a pull request merged today would otherwise land on the day it was written, when it was not on the branch yet.
- **In review** — open pull requests.
- **To-do** — agenda items linked to the project and not finished, then open issues, five at most.

A day with nothing done posts nothing: review and to-do change slowly, and a post repeating the same open list every night stops being read. A repository that cannot be read is the exception — it says so even on a quiet day, because it will stay quiet until someone fixes it. Public repositories need no token; a private one answers 404 without `GITHUB_TOKEN`, and the post says that rather than reporting an empty day.

The bot makes the post the first time a project has something to say and writes its id into `Discord Thread`, so a renamed project keeps its post; a post deleted by hand is made again. A forum takes posts, not messages, so what used to go into the channel itself — `/build` and the weekly summary — goes into a post called **Overview**, found by name and made once.

**The weekly summary** replaced a Wednesday check that named only the stalled projects: the ones moving were invisible, and a project's standing only means something beside the others'. On Sunday evening every open project gets a row — done in the last seven days, counting both finished linked agenda items and GitHub work, the last active day, and the next step — and a project that has not moved in `stale_after_days`, or has nothing linked, gets a ⚠️ line under the table.

**The Projects database keeps itself current.** It was barely updated because every column had to be typed, and a hand-kept Last Active sat at 8/13 while the project moved daily. Each night, after the posts, the bot writes every open project's row from the same sources: `Last Active` (the later of its last linked agenda day and the last day GitHub saw work — read back as a floor, so a project busy only in code is not taken for stalled), `Next Action` (a relation to the soonest unfinished linked item), `Done (7d)`, `Open`, and `Progress` (finished over not canceled). Only what differs is written, so a quiet night writes nothing. These are written by the bot rather than built as Notion rollups: the API creates a rollup without its calculation — it shows the raw statuses — and a rollup over the status group would count Canceled as complete. Each column is named in `[projects.props]`; `""` leaves one alone, and the bot owns the ones named, so edits by hand are overwritten.

**Mornings are the other half.** The nightly post records what was done; at 08:00 the Overview post gets what is left — each project's open pull requests, then its to-do, linked agenda items first and open issues after — read when the day is being planned. Every open project is in it, with or without a repository, since to-do comes from the agenda too. A project with nothing open is left out, and a morning with nothing open anywhere posts nothing. It is one message in Overview rather than one per project post, so the posts stay a record of work done rather than a daily repeat of the same open list.

**Everything about projects is answered in `#build`.** The daily brief no longer carries a project table. `/build` is a group: `summary` for the weekly table now, `open` for the morning's list now, `log <project>` for a project's day so far, `costs`, `tools` and `spend` for what the tools cost, and `status <project> <status>` to set its status in Notion — any capitalisation of an offered status, an unknown one refused rather than created, and a Done project reachable so it can be reopened. A command typed inside a project's post answers in that post rather than in Overview.

Preview without posting or making anything:

```bash
uv run python -m alliegent.cli projectlog
uv run python -m alliegent.cli projectopen
```

## Karrot listings

Second-hand sales live in two Notion databases of their own — **Karrot Items**, everything being sold, and **Karrot Expenses**, what selling costs and what was bought — and in their own channel, and **this one channel is in Korean**. Every item name and category in that database is Korean already; a listing translated into "Clothing" is one the reader cannot search for. The slash commands keep ASCII names so nothing needs an input-method switch — only what they say is Korean.

The commands describe themselves in English even here — the picker is where you choose a command before any reply exists, and one that switches language mid-list is harder to scan. Only the replies and the morning report are Korean. Statuses follow the order a sale moves through: `Not listed` → `Listed` → `Reserved` → `Sent` → `Sold`.

`Not listed` is a candidate — decided on, not yet put up — and Monday's report is the list of them, because a week is the unit you would act in. `Sent` is posted and waiting on delivery. Both keep a number in `/karrot list`, because both still have something left to do.

**`Listed At` and `Bumped` were removed from the database on 2026-09-13**, and staleness went with them. This is a record of what sold for how much, not of how long a listing sat; nothing else could stand in for those dates, so rather than approximate them the feature is gone. `/karrot bump` went too.

`Status` and `Category` are both English in the database — they are fixed choices, which makes them interface rather than data. Item names stay in the language they were listed in.

`/karrot list` numbers one working set: everything still listed or reserved, plus anything sold but not yet paid for. That is exactly the set with something left to do, which is what makes a single number space workable — a sold and settled item is worth reading but never worth acting on. `/karrot list Sold` is a read-only view and is deliberately unnumbered, so its numbers cannot be confused with the actionable ones.

Three judgements carried over from the script this was ported from, each earned:

- `Sold At` is stamped only on the **first** move into Sold, so changing the status twice does not push the sale date to today.
- Idleness counts from `Bumped` when there is one, else `Listed At` — bumping restarts the clock, which is the point of bumping.
- Items with **no date at all** are reported separately rather than as stale. Nineteen migrated rows have no `Listed At`, and letting them appear as stale every morning is how a daily report becomes one you stop reading. Filling the date in moves them into the normal count automatically.

`/karrot sales` breaks revenue down by week, month and year, and **names the money it could not place**. A sale with no `Sold At` belongs to no period, and 109 of them had none when this was written — reporting "이번 달 ₩0" without saying why would read as a month with no sales rather than a month with no dates. Unpaid sales count as revenue, with the outstanding amount on its own line: the item is gone and the price is settled, so netting it out would hide a sale that happened.

`NOTION_KARROT_DB_ID` switches the whole feature off when blank.

**Selling costs come off revenue.** Neighbourhood ads and packaging are recorded in Karrot Expenses rather than in Karrot Items — an expense has no price, no buyer and no status, so keeping it as a row in the item list would mean teaching every count to skip it, and giving it a number in `/karrot list`. `/karrot spent <amount> <kind>` records one; `sales` and the Saturday report then show revenue and net side by side, with the cost named once underneath rather than repeated as a column against every period — it is the same few purchases being divided up over and over, and a column of them buries the two numbers being compared. Without `NOTION_KARROT_EXPENSES_DB_ID` the revenue reported is gross, and no net figure is shown at all.

**What you buy on Karrot is tracked, and deliberately kept out of net.** `/karrot bought <item> <amount>` files a purchase in Karrot Expenses too, under the `Purchase` kind, and the Saturday report gives it its own line: `Bought on Karrot: ₩X this week, ₩Y all time. Not in Net.` Packaging is what a sale cost to make and a purchase is not, so a single net covering both would move without saying which half moved it — a week of buying would read as a week that sold badly. It is a separate command rather than a third choice on `/karrot spent` for the same reason: the two are one mistyped option apart, and the mistake is invisible once it is in.

The history before 2026-09-20 is two aggregate rows, one for ads and one for packaging, because the per-purchase receipts were never kept. They are dated 2026-08-15 — when the ads stopped — so they fall in the month the money was actually spent rather than flattening the current one.

## The agenda database

The Weekly Agenda is a Notion database, one row per item:

| Property | Type | Purpose |
| --- | --- | --- |
| `Name` | title | The item |
| `Date` | date | Which day it belongs to |
| `Status` | status | `Not started` / `In progress` / `Done` |
| `Recurring` | checkbox | Repeats weekly — the scaffolding job uses these as its template |
| `Category` | select | Lesson / Work / Exercise / Study / Contact / Personal / Admin — filled in automatically on `/add`, see below |
| `Note` | text | Optional |

A database rather than a hand-built page means past weeks accumulate instead of being overwritten, which is what makes the weekly review possible at all. It also means there is no week to "set up" — a date view draws the days on its own.

`Recurring` is unused for now, since nothing in the agenda repeats on a fixed weekly slot. If that changes, tick it on the rows that come back every week and give `week_scaffold_time` a value in `alliegent.toml`; the job then recreates them on the same weekday without retyping. Scaffolded rows stay ticked, so the following week works from them in turn, and re-running never duplicates because it matches on title and date.

`Category` is inferred when you add an item, from how the same activity was filed before. Titles carry their time — "Cafe shift 6PM", "Cafe shift 11AM" — so the clock is stripped before comparing and both count as the same activity; a "— Prep" suffix still separates preparation from the lesson itself. The most common past category wins, and an unrecognised activity gets none: an empty Category is obvious, while a confidently wrong one stays invisible until it skews a filter.

This is a history lookup, not a model call. Which categories exist and what belongs in them are facts about these entries, not something to reason about — and it costs one query rather than an API round trip on every add. The lookback is `category_lookback_days` in `alliegent.toml`.

**A day is ordered by the clock**, and `Date` carries the time when an item has one. Items without a time follow the timed ones, in the order they were added — Notion's `created_time` settles that, so adding a task can never renumber the ones already listed. That matters because the numbers printed in one message get typed into another (`/done 3`), and while ordering was left to Notion those numbers shifted whenever anything was added.

Ordering therefore has to happen here rather than in the query. Notion's date sort compares full timestamps, so an item with a time and one without are never tied and no second sort key is ever consulted — a `Date, Order` sort silently degrades to `Date` alone. An earlier `Order` number property was removed for that reason.

The same timestamp comparison makes date *filters* unreliable: an item at 06:30 on the 24th is 21:30 UTC on the 23rd, so a query for the 23rd returns it, while a 06:00 item on the 23rd is missed. Queries therefore ask for a day either side and narrow the range in `items_between`. Nothing about this is visible until items start carrying times, which is exactly when it starts to matter.

Any job can be switched off the same way: blank its time in `alliegent.toml`.

**Status is read as three states, not two.** Notion groups its status options into To-do / In progress / Complete, and each group means something different to whoever reads the list:

| Group | Shown as | Why |
| --- | --- | --- |
| Complete (`Done`, `Canceled`) | `✅` / `❌`, or `v` / `x` in a table |  Needs no more attention. Cancelling is a decision, not an omission — until this was read properly, cancelled items kept appearing in the brief and the overdue list |
| In progress (`In progress`, `On hold`) | `🔸`, or `>` in a table |  Already begun, so it needs finishing rather than starting. "2 of 7 done" reads the same whether two things are half-finished or nothing has been touched |
| To-do (`Not started`, `Ready`) | *nothing* | An unchecked box on every line of a mostly-unstarted list is noise |

`/status` counts the middle group separately for the same reason: `2 of 7 done (29%), 2 in progress`.

Both groups are read from the schema at runtime, and each is found by which group holds a known member (the configured `done` and `doing` values) rather than by name. So renaming `Cancelled` to `Canceled`, adding a `Dropped` status beside it, or renaming a group itself all work with no change here.


## Configuration

- `.env` — secrets only. Never committed; this repo is public.
- `alliegent.toml` — schedule times, Notion property name mappings, staleness threshold. Safe to commit. It lists every setting the model has; a test fails if the two drift apart.

To see what will actually run — the file merged over the defaults in
`config.py`, which features that switches on and why the rest are off, and
which secrets are present (never their values):

```bash
uv run python -m alliegent.cli config
```

That output is safe to paste into a chat or an issue when asking why
something is off.

### Is it quiet or broken?

The bot stays silent when there is nothing to say, which from the outside
looks exactly like a bot that has stopped. Every scheduled run therefore
leaves a row in a local SQLite ledger (`data/ops.db`, `[ops]` in
`alliegent.toml`, kept 30 days): when it started, how long it took, and
whether it **sent** something, stayed **quiet**, or **failed**. `/ops` reads
it back. When Discord itself is what's down, the same report is available
over SSH on the Mac mini:

```bash
uv run python -m alliegent.cli ops
```

Every failure notice ends with the instance that posted it
(`host@commit pid N`), and `/ops` warns when another instance has run jobs
since this one started — two copies of the bot each look healthy from inside.

The ledger cannot report a process that is not running at all; an external
heartbeat (a ping after the morning brief, alerting from outside Discord
when it doesn't arrive) is the planned next step.

## Notes on the Notion API

Pinned to version `2026-03-11`. Two things in recent versions break older examples:

- Since `2025-09-03` a database no longer holds a schema. It contains one or more **data sources**, and queries, schema reads, and page creation all target a `data_source_id` — not the database ID from the URL. The client resolves this for you.
- Since `2026-03-11` the trash flag is `in_trash`, not `archived`.

Status is read from the schema rather than assumed, so a checkbox, a select, or a status property all work for marking things done.

## Troubleshooting

**`ModuleNotFoundError: No module named 'alliegent'`** — the editable install intermittently stops being applied to `sys.path`, even though `uv pip list` shows the package installed. Prefix the command instead of reinstalling every time:

```bash
PYTHONPATH=src uv run python -m alliegent.cli brief
```

`uv sync --reinstall-package alliegent` also fixes it, but not durably. Production is unaffected: the Docker image installs a real wheel and `fly.toml` sets `PYTHONPATH` anyway.

**`403 Forbidden (error code: 50001): Missing Access` when sending** — the bot is in the server but cannot see that channel. Inviting the bot to a server does not grant access to private channels. Right-click the channel → **Edit Channel** → **Permissions** → **Add members or roles** → pick the bot → allow **View Channel** and **Send Messages**. The channel ID is not the problem.

**Notion returns 404 for a database that exists** — the token has not been given access to it. Open the database → `···` → **Connections** → add your integration. A valid token alone grants nothing.

**Deploy succeeded but the bot is offline** — check `fly status`. With no `[http_service]`, `fly deploy` will not start a machine that was stopped when the deploy began; it reports success and leaves the new version stopped. `fly machine start <id>`.

**The bot ignores mentions** — either `ANTHROPIC_API_KEY` is unset, or the Message Content intent is off in the developer portal. `fly logs` says which: a missing intent is logged explicitly at startup, and the bot keeps running without the chat feature rather than failing to connect.

**`Could not find database with ID …` on every Notion job.** The token in use has no access to that database — which is not always the token you think you set. `.env` keeps the **last** definition of a key, so a second `NOTION_TOKEN=` pasted at the bottom silently replaces a working one further up, and the file still looks correct. A duplicate key is now logged as an error at startup; check the log before the login line.

**A scheduled job that stops arriving.** Jobs stay silent when there is nothing to say, so a broken one looks the same as a quiet one. Failures are now announced in the channel the message belonged to, once per run. That is how a two-day outage went unnoticed in September: the AI news digest kept arriving because it is the one job that never touches Notion.


## Development

```bash
uv run pytest
```

```bash
uv run ruff check .
```

### Dependency updates

Dependabot (`.github/dependabot.yml`) opens a PR every Monday morning for `uv.lock` (minor and patch bumps grouped into one, majors one at a time) and once a month for the CI actions. Nothing merges by itself: CI runs ruff and pytest on each, and a merged one reaches the Mac mini like any other change, where the updater runs `uv sync` and the tests again before restarting. The actions in `ci.yml` are pinned to a commit SHA with the tag beside it, so a moved tag cannot change what CI runs; Dependabot updates the SHA and the comment together.

### Releases

The mini follows `main`, so a release does not deploy anything — it names a
state that worked, so there is somewhere to go back to. Cut one from a clean,
pushed `main`:

```bash
scripts/release.sh 1.1.0
```

It runs the tests, shows the commits since the last tag, bumps the version in
`pyproject.toml`, writes a [CHANGELOG](CHANGELOG.md) entry from those commits
and opens it in `$EDITOR` to edit, then tags, pushes and creates the GitHub
release from the entry as edited.

If a release turns out to be broken, put the server back on the last good one.
The updater has to be stopped as well as the code changed, or it would
fast-forward to `main` again within the hour:

```bash
ssh <server> 'bash ~/work/alliegent/scripts/rollback.sh v1.0.0'
```

Once `main` carries the fix, `--resume` returns the server to it and starts
the updater again.

### Secrets and personal data

This repo is public. Enable the hooks once per clone:

```bash
./scripts/install_hooks.sh
```

`scripts/check_secrets.sh` then runs before every commit and refuses one that contains a credential-shaped string, an email address, a phone number, a Discord/Notion id, an `.env`/key file, or — the strongest check, and only possible locally — any value that is actually in your `.env`. Run it with `all` to check the whole tree instead of what is staged. It never prints a matched value; scrollback and CI logs are places a secret would spread to.

Two things worth being explicit about:

- **A leaked API token is not protected by the account's passkey or MFA.** The token *is* the authentication, so account-level protection does nothing here. That is why the check runs before the commit rather than in CI: once pushed, a secret is public immediately and stays in the history after any later fix.
- **Agenda item names are personal data.** A week of them says where someone is and when. Examples and fixtures use invented ones for that reason.

