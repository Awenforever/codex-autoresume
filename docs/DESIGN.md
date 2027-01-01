# Design notes & prior-art survey

Date: 2026-10-24. Updated 2026-11-02 for 0.4.2 (guard lifecycle, resume
prompt, direct-drag panel order, one-hour manual-order hold). Target: OpenAI
Codex with the sqlite state layout
(codex-cli 0.15x+ / desktop app 26.x). This document records why the tool
exists, what was reused, and the ground-truth observations it is built on.

## 1. Problem

ChatGPT-plan Codex usage is metered in two windows: a **primary 5-hour
window** and a **secondary weekly window**. When a window is exhausted,
running turns fail and — crucially — nothing resumes them automatically:

- goal threads get parked (`thread_goals.status = 'usage_limited'`) and stay
  parked (an open-source Rust patch restoring goal auto-continuation exists,
  confirming this is by design);
- ordinary conversations just stop; the reset time is shown once in the
  error and forgotten.

Users who leave long tasks (or `/goal`-style goals) running overnight lose
the whole window between "limit hit" and "user comes back".

## 2. Ground truth (observed on a live install, codex-cli 0.163.0-alpha.11.2)

State layout under `~/.codex`:

- `thread_history_*.sqlite` → `thread_turns(thread_id, turn_id, status,
  error_json, completed_at, ...)`, `status ∈ {completed, failed,
  interrupted, inProgress}`. Failures carry a structured payload:
  `{"message": "You've hit your usage limit. ... try again at 1:51 PM.",
  "codexErrorInfo": "usageLimitExceeded", ...}` — the message embeds the
  reset time in **machine-local** time; weekly resets use a dated form
  ("try again at Oct 27th, 2026 3:38 PM"). Model capacity errors carry
  `"codexErrorInfo": "serverOverloaded"`.
- `goals_*.sqlite` → `thread_goals(..., status CHECK IN (active, paused,
  blocked, usage_limited, budget_limited, complete))` — first-class signal
  that a goal is parked by quota.
- `state_*.sqlite` → `threads(id, title, model, reasoning_effort,
  updated_at_ms, archived, ...)` — per-thread model settings and recency.

Resume paths:

- `codex exec resume <uuid|thread-name> [PROMPT]` — headless, accepts
  `--last`, `-m/--model`, `-c key=value` (incl.
  `model_reasoning_effort=...`), `-C/--cwd`, `--skip-git-repo-check`.
  Resolves desktop-app threads through the shared app-server (`thread/resume`
  RPC); requires the thread to have a rollout (all non-archived threads do)
  and to not be archived.
- `codex queue --thread <uuid> --message <text>` — official injection into a
  live session (ships since 0.149); keeps the thread's own settings.

Quota truth (via `codex app-server` JSON-RPC over stdio, schema dumped with
`codex app-server generate-json-schema --experimental`):

- `account/rateLimits/read` → `{ordinaryUsageAllowed, rateLimits:
  {primary: {usedPercent, resetsAt, windowDurationMins}, secondary: {...},
  planType, ...}, rateLimitResetCredits: {availableCount, credits:
  [{id, grantedAt, expiresAt, resetType, status}]}}`.
  The schema states clients **must not infer recovery from percentages or
  reset times** — `ordinaryUsageAllowed` is the gate. `resetsAt` is unix
  seconds.
- `account/rateLimitResetCredit/consume` exists for redeeming bonus credits
  (deliberately *not* invoked by this tool; surfaced read-only via `limits`).
- `turn/start` natively accepts `model` + `effort` overrides (future
  app-server-native mode).

Windows unattended hosting: Task Scheduler "at logon" running `pythonw.exe`
needs no admin and survives reboots; pipe/JSONL watchers work while the
desktop is locked (only UI-automation tools need an unlocked interactive
session).

## 3. Prior art (2026-10-24 survey)

| Tool | Mechanism | Missing for our goal |
|---|---|---|
| lutzkind/codex-auto-resume | rollout-JSONL scan, probe-verified `exec resume --last`, `-m/-c` overrides | `--last` only, single session; weekly not scheduled |
| songyb111/codex-auto-resume-windows (39★) | app-server pipe `account/rateLimits/read`, probe, `codex queue`, heavy safety engineering, Windows desktop | desktop-app-centric; no per-resume model override |
| 201224tlx-sketch/...-watchdog | spawns own app-server, resumes at `usedPercent<50`, `--last` | no model config, single session |
| Justin1491/codex-dashboard | undocumented `wham/usage` HTTP API + optional `--last` resume | no license, no model config |
| sybxxx/codex-auto-retry | IPC bounded-backoff retries | no reset-time strategy at all for 5h waits |
| unsnooze (204★) | multi-agent pane scanning, `codex resume` interactive | not headless exec, no overrides |
| zhh198903-ctrl/codex-cc-auto-continue | UIAutomation typing + per-session model/effort | fragile UIA; needs unlocked desktop |
| cc-auto-continue family (Claude) | Stop-hook block / probe loops | Claude-only mechanisms |

No tool combines: multi-thread tracking + goal awareness + weekly scheduling
+ verified recovery + `exec resume` with per-resume model/reasoning +
maintained cross-platform runner. Hence this project (per the "reuse first,
build if insufficient" mandate). Reused mechanisms (with credit): reset-time
parsing, app-server rateLimits gate, probe-verified resume, no-admin logon
task, budget/cap safety patterns.

## 4. Architecture

```
detect (read-only sqlite)  ──▶  planner (pure logic)  ──▶  daemon loop
   failed turns                   weekly policy               │  quota gate
   parked goals                   budgets/cooldowns           ▼ (app-server
   reset-time parse               busy guard            account/rateLimits)
                                                              │
                                                     resume (codex exec resume
                                                             / codex queue)
                                                              │
                                                     state.json + daemon.log
```

- **Pure-stdlib Python ≥3.11** (`sqlite3`, `tomllib`, `subprocess`,
  `concurrent.futures`): the target machine has Python via pixi and nothing
  else guaranteed; zero deps keeps `git clone && python -m ...` working.
- **Detection is polling, not hooks**: Codex's `notify` config currently
  fans out to the desktop app's computer-use helper; hooking it would couple
  us to app internals. Polling read-only sqlite every 30 s is cheap,
  survives app restarts, and sees both app and CLI threads.
- **Reset-time anchor**: a clock-only reset ("1:51 PM") is disambiguated
  against the *failure timestamp* — the true 5h-window reset lies within
  (failure, failure+6h]. Without the anchor (e.g. classifying a resume
  attempt's stderr) a passed clock time means "due now" and the quota gate
  arbitrates.
- **Queue vs exec modes**: `exec` is default (model overrides, headless);
  `queue` delivers into the running desktop app for users who want to watch
  it happen in the UI.
- **Capacity is transient, not a task blockage**: `serverOverloaded`
  ("Selected model is at capacity") parks goals and fails resume attempts,
  but says nothing about the task itself. Both paths keep retrying — goals
  via the official `thread/goal/set` continue, ordinary threads via the
  continue prompt — with exponential backoff capped at 3 minutes and seeded
  by `general.server_overloaded_cooldown_sec`, rotating
  `general.fallback_models` away from the model that just failed. These
  retries never consume the daily resume budgets nor the failure streak
  that parks a thread.
- **Quota-limit interruptions are first-hand evidence**: a turn that failed
  with `usageLimitExceeded` proves the window was empty at that moment, so
  its reset time overrides a trailing snapshot (which may still read 99%)
  until a clearly newer window is observed. The opposite also holds: the
  interruption only owns the thread while it is still the **newest** turn,
  and only while the window it happened in is still open. A reset boundary
  already in the past never asserts a block (a turn refused seconds before
  a rollover can be folded after it), so a fresh window always starts
  usable. A later completed or interrupted turn means the user moved on,
  and a stop from days ago is finished work — neither may receive an
  injected prompt. State records `last_turn_id` so this can be rechecked at
  send time, not just at scheduling time. An account or plan switch is an
  identity change: the old evidence and per-thread reset markers are
  dropped, and interruptions recorded before the switch are ignored, so
  the previous identity's windows cannot park threads under the new one.
- **Arming after the fact adopts real evidence**: enabling the guard for a
  conversation that was interrupted *before* the guard existed cannot rely
  on a detection event (cold start seeds that history as seen). Instead the
  armed thread adopts its newest failed turn — kind, reset time and original
  message — on the next heartbeat. Arming also clears `fail_streak` /
  `overload_streak` and any wake time, so a previously parked thread is
  eligible again; no interruption kind is ever fabricated.
- **Cold-start seeding is bounded by the persisted watermark**: failures at
  or below the watermark are history (already ingested by an earlier run),
  while anything newer — recorded while the daemon was down — still flows
  through normal detection.
- **Weekly policy is opt-in** because a multi-day parked watcher silently
  burning a fresh weekly window is a bigger decision than a 5-hour one;
  with `weekly_resume = "off"` a weekly-limit interruption disarms the
  thread instead of waiting days for a resume that will not happen, and
  `weekly_resume = "per-thread"` + `threads.<id>.weekly_resume = true`
  matches "根据用户需要在周额度用光并且重置到账时自动继续".
- **The Credits switch is not the guard switch**: eligibility is "switch
  on + weekly window at 100% + this conversation waits on the weekly
  window" (`usage_weekly`, `goal_limited`, or a weekly-classified
  `usage_primary`). `tracked` is deliberately not required, so pausing
  auto-resume does not silently disarm the spend opt-in. Toggling the
  switch wakes the daemon immediately and the panel reports the outcome
  (armed / no credits / not waiting / redeeming).

## 5. Deliberate non-features

- **No unrequested credit redemption** — spending an official reset credit
  is an account-level financial action. It happens only for a conversation
  whose **Credits** switch is on, only while the weekly window is at 100%,
  and at most once per 30 minutes. The switch stays effective while
  auto-resume is off (a paused conversation may still ask for the quota to
  be refilled). Each logical redemption reuses one idempotency key per
  weekly window, so a lost RPC response cannot burn a second card; the
  available count is re-read after the call and a non-decreasing count is
  logged as a warning.
- **No writes to Codex databases** — the app owns that state; a corrupted
  thread_history is catastrophic vs. a missed resume.
- **No auto `codex login`** — auth refresh stays with Codex itself.

## 6. Guard lifecycle (0.4.0)

The panel must answer "is this conversation finished, interrupted, or only
between stages?" without reading the model's prose. The phase is a
deterministic fold over machine facts, evaluated every heartbeat:

| Source | Signal | Phase |
|---|---|---|
| thread_goals | `status = complete` | ✓ Completed |
| thread_goals | `usage_limited` / `budget_limited` / `blocked` | Waiting (quota / budget / blocked) |
| thread_turns + state | newest `failed`/`interrupted` with persisted limit evidence | Waiting (quota / capacity) |
| thread_turns + goal | newest turn `completed` while the goal is still active | Stage done |
| resume floor | first completed final-answer turn after a guard resume on an ordinary thread | Resumed |
| none of the above | — | Watching |

Lifecycle overrides sit above the fold: guard off → Off (a persisted
`stopped` phase survives guard-off so the guard's own weekly decision stays
visible), paused → Paused, in-flight → Running.

Design rules:

- **Ordinary conversations are never marked complete.** A turn boundary only
  returns control to the user; declaring "done" would require guessing from
  prose, which is exactly the failure mode being removed. Only the goal
  database's own status is authoritative.
- **Completion is sticky** until a newer turn or re-arm. The app may clear
  the goal row after completion; without stickiness a stale "stage" would
  silently undo the flip the user just saw.
- **Delivery uses a captured floor turn.** Before every resume the daemon
  records the newest turn; the first completed turn with a final answer above
  it is the guard's delivery. `resume_floor_open` covers the Continue path,
  where the floor turn itself completes in place and still counts.
- **The flip is durable and observable.** `phase`, `phase_at`, and
  `phase_turn_id` persist in `state.json`; `goal_complete` / `delivered`
  history entries are appended; `goal_complete` fires `notify_command`.
- **Completion does not switch the guard off.** The user owns that decision;
  the pill's tooltip says the guard is still on and how to stop it.

## 7. Resume prompt (0.4.0)

Community-tested resume instructions converge on the same points: do not say
"continue" into a stale transcript — first read the current files, git state,
and last output; do not recap or redo finished work; keep working until
blocked; stop for destructive/external actions or a real human decision; and
do not trust a self-reported "done". The built-in prompt compresses this to
~90 words with three explicit exits (continue / already done / report the
failing check).

The prompt is not the verification mechanism. Goal completion comes from the
goal database, and ordinary threads can only ever report "delivered"; an
asynchronous harness must check artifacts, not rely on the model's claim.
Per-thread prompt overrides remain for users with special tasks.

## 8. Panel order (0.4.2)

- `ui_pin`, `ui_order` and `ui_order_at` live in `state.json` (they are UI
  state, not config); all survive daemon restarts.
- Sort: pinned first. Inside a pin group, a card the user placed by hand
  keeps its ordinal slot for one hour (`ORDER_HOLD_SECONDS`, stamped in
  `ui_order_at`); the other cards fill the remaining slots by recency. Once
  the hour expires, the card rejoins its group's recency order. Cards that
  were never placed (`ui_order is null`, e.g. a conversation created while
  the panel is open) stay at the top of their group.
- `/api/status` applies this rule server-side (`_ui_group_order`), and the
  panel mirrors it optimistically (`groupOrder`), so the order does not jump
  between a drop and the next 15s refresh.
- The client sends the complete visible order, the pinned set and the ids the
  user actually moved to `/api/threads/reorder`; the server writes rank,
  group and hold timestamp in one atomic state save, so a drop across the
  divider can pin/unpin and reorder together. Pinning a card also places it
  at the top of its new group and holds it.
- Affordances are hover-only: a grip and a pin in the card header, plus a
  single hairline between groups.
- Dragging moves the card itself: the real card is lifted out of the flow
  and follows the pointer (no HTML5 ghost), a quiet placeholder keeps its
  height, and FLIP transforms slide the other cards aside live as the target
  gap moves. The gap moves as soon as the card's leading edge (bottom when
  dragging down, top when dragging up) covers ~40% of the next card, so a
  tall card swaps after about 40% of its height instead of waiting for its
  centre to travel a full card. Dropping settles the card into the slot with
  a short animation and one reorder POST — never an innerHTML rebuild.
  Escape, or a cancelled pointer, returns the card to its original slot
  without a request.
- Pinning is optimistic: the icon pops, the pinned class flips immediately,
  the card slides to its new group with the same FLIP, and the reorder POST
  follows. Dropping exactly on the boundary keeps the previous pin state, so
  a near miss cannot flip a card between groups.

## 7. App-held threads (0.4.10)

The desktop app keeps an exclusive writer lock on every conversation it has
open, and its window may be hidden in the tray. When a goal is parked by a
quota window that has already reset, the only remaining resume path is the
app's own Continue button (`thread/goal/set` is refused with an active
writer). If that button is not on screen the guard cannot act, so the panel
says **Waiting for app** (`phase=waiting`, `reason=app`) instead of
"Waiting for quota": quota is available, the app owns the thread. Opening
the conversation (or clicking Continue) lets the next retry finish the job.
The busy branch also had a `datetime.timedelta` AttributeError that killed
the whole tick whenever a guarded thread was running; it now uses the
imported `timedelta`.

## 8. Guard event log (0.4.11)

The news box gains a **News / Log** switch. News keeps its 48-hour window;
the Log view is a 7-day, 400-entry ring of guard events: 5h/weekly window
exhaustion (first observation of 100%), observed window resets, reset
credits granted/spent/failed. Entries are stored in `state.json`
(`event_log`) with bilingual `zh`/`en` text so the bilingual panel picks a
string without duplicating templates in JS; the panel renders local
`MM-DD HH:MM` timestamps and colour-codes kinds (credit/reset = accent,
exhaustion = warn, failure = danger). Retention is enforced on append, so a
long-idle daemon cannot grow the file without bound.

## 9. UIA ambiguity and status latency (0.4.13)

The UIA fallback clicks the app's own Continue button, so it must not fire
when the visible button could belong to a different goal. Ambiguity is now
counted over **guarded** goals only: an unguarded conversation left in
`usage_limited` (auto-resume off) no longer blocks the guarded one forever.
Two guarded limited goals still refuse to click. The status API used to run
three sqlite scans per 5-second poll (~1s each here, spiking past the client
timeout on a slow disk); it now reads a view cached for one poll interval,
and card credit counts are patched in place when the list is frozen by an
open dropdown or active input.

## 10. Panel status never touches the database (0.4.14)

`/api/status` used to read threads/goals/busy on the request thread when its
10s cache expired. Those three sqlite scans took ~1s here and could block
for seconds while the Codex app held a database lock; concurrent polls then
piled up and hit the panel's 4s timeout (the 25-second black window after a
resume). Now a background thread refreshes the view every 5 seconds and the
HTTP handler serves only the last good snapshot — it never opens the Codex
databases. A failed refresh keeps the previous snapshot instead of blanking
the panel. Near a recorded quota deadline (last 3 minutes) the quota probe
cadence drops from the normal 60–83s to 15s so the reset is noticed and the
resume starts promptly.

## 11. Card clicks survive polling (0.4.15)

Every 5s status poll used to replace `#threads.innerHTML` unconditionally, so
a poll landing between pointerdown and click replaced the button node and
the click never fired — most visibly on the first click after focusing the
page (focus triggers an immediate refresh). The list now rebuilds only when
the rendered rows actually changed (`threadsSig`), and any press inside the
list blocks rebuilding until pointerup plus a 1.5s grace period, giving the
POST time to land before the next render. Verified in a headless browser:
a card node survives 12 seconds of polls unchanged, and an in-flight
pointerdown + forced refresh leaves the same node in place.

## 12. Account awareness (0.4.16)

`auth.json` is the only quota source, and the usage API answers for the
**access token's** workspace by default. The `chatgpt-account-id` header
selects among workspaces the token can access (2026-12-09: the same access
token returned personal plus without the header and Business team with
`chatgpt-account-id: 3f0e1b71`), so it must always be set from the same
identity the panel reports. Quota snapshots carry `chatgpt_account_id` /
`chatgpt_plan_type` decoded from the access token; the ID token is only a
fallback because it lags a workspace switch — on 2026-12-09 by about eight
hours (12:39 switch, id_token caught up at 20:54), during which the guard
sent the stale personal header and showed Business quota (100%/78%) while
the active personal workspace was at 24%/51%, and the Other-account badges
were inverted. Fixed in 0.4.18. The log line records the identity, and a
change of account logs `account_switch`. Either identity change
(account or plan) clears the old global limit evidence and the per-thread
reset markers, and ignores still-live interruptions recorded before it —
0.4.17 tightening after a 5h rollover at 11:58 was re-attributed to the
fresh window and pinned the panel at 100% until 16:58. The panel shows the quota source next to
"Usage" and marks threads whose `creator_account_id` differs from the
account the guard reads as **Other account**. Reset credits are never spent
on a thread created by another account.


## 13. Durable state and stale proxy environment (0.4.19)

On 2026-12-18 a power loss left `state.json` as 56,406 zero bytes: `save_state`
wrote a temp file and `os.replace`d it without `flush`/`os.fsync`, and there
was no backup. On the next logon the daemon called `load_state`, got a
`StateError`, and its `finally` block logged `final state save failed`
(`self.state` was still `None`) and then raised `UnboundLocalError` on
`if control:` because `control` was only assigned inside the `try` after
`load_state` — pythonw has no stderr, so the process simply vanished until
the state was rebuilt by hand. 0.4.19 makes saves durable and self-healing:
`save_state` flushes and fsyncs the temp file before replacing `state.json`,
keeps the last known-good file as `state.json.bak` (a corrupt primary is
never rotated over a good backup), and `load_state` falls back to `.bak`,
quarantining bad files as `state.json.corrupt-<timestamp>` and starting from
an empty state when both copies are unusable. `run()` initializes `control`
before the `try` and guards both `self.state` and `control` in `finally`.

The same release fixes stale proxy environments: a daemon started at logon
inherited `HTTP_PROXY`/`HTTPS_PROXY=http://127.0.0.1:7897`; when that local
proxy later stopped listening, every news fetch and update check built a
default opener from those environment variables and failed with WinError
10061, while quota HTTP (which already passed an explicit empty
`ProxyHandler`) kept working. `_http_get` now always builds an explicit
`ProxyHandler` — the WinINET setting when enabled, otherwise `{}` — ignoring
ambient proxy environment variables, and lets a failed direct retry surface
its own error instead of the stale proxy's error.

## 14. News source health, daily snapshots and the Windows watchdog (0.4.20)

The news feed now relies on a single reachable source in practice:
opentherank.com sits behind a Cloudflare JS challenge (403 `Cf-Mitigated:
challenge`) and willreset.com returned 502 on 2026-12-30, so only
codex-reset.com/api/feed works. The daemon therefore tracks per-source
health across syncs in `news_source_health` and writes bilingual 7-day
event-log rows when a source goes down or recovers and when the feed drops
to one reachable source (again when it recovers). `_track_news_sources`
seeds silently on first observation unless fewer than two sources work.

`save_state` now also keeps one durable snapshot per calendar day under
`<state_dir>/snapshots/state-YYYYMMDD.json` (temp file flushed and fsynced,
latest 14 kept); manually named `pre-upgrade-*.json` snapshots are never
pruned. Together with `state.json.bak` this gives both a last-known-good
copy and point-in-time history.

Windows Task Scheduler's RestartOnFailure did not relaunch a task whose
action exited with code 1 in a controlled probe (one run in 135 s), so the
installer registers a separate `codex-autoresume-watchdog` task alongside
the logon task: at logon and every 2 minutes it runs `codex-autoresume
watchdog`, which probes http://127.0.0.1:8765/api/status, skips when the
daemon lock still names a live PID, and otherwise starts the main task via
Start-ScheduledTask (logged to `watchdog.log`). Existing installs pick the
watchdog up through the daemon startup runner-repair thread.

## 15. Quota snapshot identity mismatch and resume storms (0.4.21)

On 2026-12-31 the Codex desktop `auth.json` switched accounts/workspaces
during the day (team `3f0e1b71` -> plus `ce08d2d4` at 15:47, back to team
at 18:54). While the guard quota snapshot read the plus account's idle 0%
primary window, the desktop app kept refusing goal `01a05ddb` with
`usage limit` (reset ~+5h) - that thread's `creator_account_id` is NULL,
so it could not be marked Other account. Two bugs turned that mismatch
into a resume storm:

1. `_on_identity_switch` cleared the first-hand limit evidence when the
   snapshot identity changed, and
2. `_reconcile_limit` cleared each new interruption block as soon as the
   idle window's `resets_at` slid ~2 minutes past the interruption reset +
   grace (an unused window reports `resets_at` approx now+5h on every poll).
   The guard resumed again every ~3 minutes, appending 8 failed
   usage-limit turns in 25 minutes until the per-thread daily cap stopped it.

0.4.21 adds `limit_reconcile_blocked`: when a usage interruption records a
limit and the current snapshot window shows <50% usage with a reset boundary
at or before the interruption reset + 15 min, the snapshot is treated as
contradicting first-hand evidence (event-logged as `quota_snapshot_mismatch`)
and `_reconcile_limit` will not clear the block until it expires or the
account identity switches. The last snapshot account/plan are persisted
(`quota_account` / `quota_plan`) so an account switch across a daemon restart
is still detected and logged. The watchdog now tracks consecutive failed
panel probes while the daemon lock is alive (`watchdog_state.json`) and
restarts the task after two such checks (a hung process used to look alive
forever). News degradation/recovery also fires a Windows tray balloon and
the `notify_command` hook (`news_source_degraded` / `news_source_recovered`,
`[announcements] notify` default true).

## 16. Event-driven account switching and mismatch visibility (0.4.22)

Account switches were noticed only on the next quota poll (60-83s; plus
the 30s tick and the 180s min-resume cooldown), so after switching in the
desktop app or CC Switch the waiting goal could sit idle until the user
clicked Continue. The Codex auth file is the single source of the quota
identity and is rewritten on both paths (`~/.codex/auth.json`). The daemon
now runs `AuthWatcher`: on Windows a `ReadDirectoryChangesW` thread on the
codex home filters `auth.json` writes (poll fallback elsewhere), and the
tick also compares the file signature as a backup. A change wakes the
event loop immediately, forces a quota snapshot, and `_on_identity_switch`
now also clears the per-thread resume cooldown, fail/overload streaks and
next wake so the first try under the new account is not delayed.

For legacy threads with `creator_account_id = NULL` the guard still cannot
prove ownership from Codex metadata (threads/rollout/turn metadata carry no
account). Instead `quota_snapshot_mismatch` now marks the interrupted
thread with `account_mismatch`, exposed in `/api/status` and shown as an
"Account mismatch / 账号不一致" badge in the panel until the block clears
or the identity changes; together with the event-driven switch detection
and `limit_reconcile_blocked` this closes the silent ownership blind spot.

## 17. Readable account labels in switch logs (0.4.23)

Account switches used to log 6-8 hex prefixes such as `3f0e1b` /
`ce08d2`, which told the user nothing. 0.4.23 resolves a local human
label from CC Switch metadata (`~/.cc-switch/codex_oauth_auth.json`
accounts: `chatgpt_account_id` -> workspace_name / email; token fields are
never read into logs or state), and falls back to the auth.json id_token
email only when its `chatgpt_account_id` matches the access-token account
(stale ID tokens are ignored). Labels format as `workspace · email（plan）`
and persist as `quota_account_label`; `quota account changed` daemon-log
lines and the panel `account_switch` event use them. On startup historical
`account_switch` event rows whose 6-hex prefixes match the catalog are
rewritten once to readable labels.

## 18. Wake the hidden app window before UIA Continue (0.4.24)

When the desktop app owns a usage-limited goal thread's writer, every
external RPC is rejected (`GoalBusyError`) and the only remaining resume
path is clicking the app's own Continue button via UI Automation. On
2027-01-01 the quota reset at 05:04:30 but the app window had been closed
to the tray: all ChatGPT processes had `MainWindowHandle = 0`, UIA found
no Continue button, and the guard retried every ~3 min for 90 minutes
until the user clicked Continue manually.

0.4.24 adds two read-only/wake helpers in `uia.py`: `visible_window()`
checks whether any ChatGPT/codex process owns a top-level window, and
`wake_app()` activates the app's registered Start-menu AppID via
`shell:AppsFolder\<AppID>` (discovered from `Get-StartApps`
`OpenAI.Codex*!App`, with a process-path fallback). When `click_continue`
reports no matching button and no app window is visible, the daemon logs,
wakes the app, and retries the click for up to 18 s once the window
appears. The behavior is controlled by `general.uia_wake_hidden`
(default true). The wake activates the existing app process (verified on
the installed package: same main PID, no duplicate process); it never
clicks when the window is already visible or when another guarded goal
is ambiguous.

## 19. Minimized app window counts as hidden (0.4.25)

0.4.24 woke a tray-hidden app when `visible_window()` reported no visible
window, but a **minimized** ChatGPT window keeps `MainWindowHandle != 0`
and `IsWindowVisible = true`, so `visible_window()` returned True and the
wake path was skipped. UI Automation exposes no buttons for a minimized
window (`find_continue_buttons()` returns empty), so the guard retried
`resuming <thread>` every ~3 min indefinitely (observed 09:08-11:52 on
2027-01-01) while the quota was available. `visible_window()` now also
requires `not IsIconic(hwnd)` via user32 P/Invoke; a minimized window is
treated as unusable, `wake_app()` restores it (live test: 4.06 s, same
PID/hwnd) and the click retry runs normally.

The same investigation found a second UIA collision: the maximized
window's title-bar Restore control is exposed as a button named `恢复`
(class `ChromeNodeCaptionButton`), which matched the generic candidate
list and was clicked instead of a goal button (the 05:04 "click did not
flip goal" case). `click_continue()` and the button probe now skip
caption/title-bar classes, and report "only window caption buttons
matched" instead of claiming a click.
