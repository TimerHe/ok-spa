<p align="center">
  <img src="icons/icon.png" width="148" height="148" alt="ok-spa icon">
</p>
<h1 align="center">ok-spa</h1>

<p align="center"><strong>A Windows desktop automation assistant for <em>Silver Palace</em></strong></p>

<p align="center">
  <a href="https://github.com/yiboTvT/ok-spa/releases/latest"><img src="https://img.shields.io/github/v/release/yiboTvT/ok-spa" alt="GitHub release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0--or--later-blue" alt="License: AGPL-3.0-or-later"></a>
  <a href="https://yibotvt.github.io/en/docs/getting-started/"><img src="https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows&logoColor=white" alt="Windows 10 / 11"></a>
</p>

<p align="center">QQ group <a href="https://qm.qq.com/q/gkZUCKG3x6"><strong>230128311</strong></a></p>

<p align="center"><strong>English</strong> · <a href="README.md">简体中文</a></p>
<p align="center">
  <a href="https://yibotvt.github.io/en/">Official website</a> ·
  <a href="https://yibotvt.github.io/en/docs/getting-started/">Quick Start</a> ·
  <a href="https://github.com/yiboTvT/ok-spa/releases/latest">Latest release</a>
</p>

ok-spa turns repetitive in-game actions into tasks you can pause and stop at any time. It runs locally, recognizes what is on the screen, and operates the game with mouse and keyboard input. The full user guide, task reference, and FAQ are on the [official website](https://yibotvt.github.io/en/).

**We're looking for co-maintainers:** ok-spa depends on community participation to keep going. If you can contribute some time, we would love to have you help adapt to game updates, fix bugs, improve the interface and documentation, or assist with testing and answering user questions. Reach out through [GitHub Issues](https://github.com/yiboTvT/ok-spa/issues) or the [QQ developer group 1140933253](https://qm.qq.com/q/y2ywxNbINq) and tell us a little about your experience and where you would like to help.

> **Before you start:** Automation tools may violate the game's terms of service and lead to account penalties. Some tasks claim rewards or spend in-game resources, so review their settings first. The project is still in active development and has not been tested over long live sessions for every feature. Start with a read-only preview or a feature that is off by default.

## Download and get started

1. Download the latest Windows release from [Releases](https://github.com/yiboTvT/ok-spa/releases/latest), choosing the package that suits you:
    - **Recommended installer** (filename includes `-http-update`): fetches runtime dependencies and future updates over HTTP; no Git or local Python setup is required.
    - **Original installer**: uses a Git source and requires Git and pip on your machine.
    - **Portable package** (full archive): extract it completely to a writable folder before launching.
2. The two installers have separate shortcuts and uninstall entries: install them in separate folders and do not overwrite one with the other. Every release package provides the Python runtime and dependencies appropriate to its install method.
3. Launch and log in to the game, then open ok-spa. Opening the app neither starts the game nor takes over the foreground.
4. Follow [Quick Start](https://yibotvt.github.io/en/docs/getting-started/) on the official website to check your settings and run your first task.

[Already have a MirrorChyan CDK? Download from MirrorChyan](https://mirrorchyan.com/zh/projects?rid=yiboTvT_ok-spa&source=ok-spa-release)

> **Automatic updates:** Standalone release packages check for updates under About → App update. A saved, valid MirrorChyan CD-KEY prefers MirrorChyan and falls back to GitHub on failure; without one, updates use GitHub, optionally through a custom GitHub mirror and otherwise directly. A source checkout does not apply packaged self-updates. See [Settings and Configuration](https://yibotvt.github.io/en/docs/configuration/) for update options and notes.

## Features

The main capabilities are listed below. See [Tasks at a Glance](https://yibotvt.github.io/en/docs/tasks/) for full behavior, defaults, and limitations.

### Daily activities and resources

- **Daily Tasks**: run eight independently switchable steps in your chosen order from a dedicated page: ordinary City Estate income; free rewards from 城中漫游, 侦探行令, and 阶段计划; Auto Training; plus off-by-default opening sign-in, mail claim-all, and Partner gifts. The page previews read-only by default, and training, sign-in, mail, and Partner gifts are off by default. To include training, enable that step, choose a dungeon (or choose 跟随培养目标刷取 together with a material category), and turn Read Only off. One failed step does not end the run: later independent steps still run. A compact marker beside each step row keeps whether it succeeded, failed, or was skipped, and the final message still starts with a "Step results" line; hover over a marker or its row to read why a step failed, was blocked, or only partly completed. Before a failed reward, optional section, or Auto Training run leaves its page, it tries to save the screen at 1280×720 with the bottom-left UID masked to `reports/daily/diagnostics/`, plus a same-name JSON with the step, failure code, and error. For Auto Training that JSON also records the last recognized page and the recent page sequence. Raw unmasked frames are never saved, manual stops save nothing, and a write failure does not replace the original task result. An optional off-by-default shutdown is also available: with Close Game After Daily Tasks on, only after the whole daily run completes and the world HUD is confirmed does it send a normal close request to the game process started by this ok-spa run (a separate top-level exit dialog is confirmed through the validated foreground click, at most twice); with Force Close Game Process After Graceful Timeout also on, only when the wait ends with the process alive and no dialog present does it terminate that single leased PID. A game that was already running, was recovered without a lease, or was started by a child session is never touched. The close result goes only to the report's `close_game` field and never changes the daily status. This feature has offline tests only; the dialog shape and timing are not verified on the live game.
- **Auto Training**: after you choose a dungeon, it navigates there automatically, takes the highest unlocked difficulty, and can run until stamina runs out, for a fixed number of completed battles, or according to the configured claim multiplier. The standalone entry has no read-only mode: it actually spends stamina and claims rewards. It does not choose a party, buy stamina, or offer the weekly party flow. The dungeon category list also offers 跟随培养目标刷取 (follow the training goal): the specific-dungeon choice then becomes the training goal's material category (通用材料, 阅历材料 or 手法钻研材料). At run time the task reads the training-goal overview, farms every stamina-consuming dungeon under the chosen material (rotating through them in the order shown on the page) and excludes tasks that cost no stamina; if the category is missing, only free tasks exist, a stamina-consuming task is not supported, or the list cannot be read completely after scrolling, the run ends as skipped with a reason and sends no entry click. You may reserve 0–240 stamina (default 0): when above 0, each verified reward exits the result screen and re-reads the actual balance from the training list, continuing only with stamina above the reserve. Before each round's claim click it first writes the planned charge to disk as a pending record; if a receipt is unknown, the run stops or the file is damaged, later training is blocked with a notice so you can check the game and archive each record manually in the task settings. You can also enable a training queue to run up to eight category · dungeon · rounds entries in order under the same stamina budget and reserve. The editor and the Daily Tasks page show each entry's planned runs and an estimated stamina range (30 per run, or 60 when doubled); this assumes every earlier entry completes as planned and is neither a cap nor a guarantee. At the start of a run the claim multiplier, stamina reserve, combat timeout, and skip policy are frozen as one queue-wide snapshot and saved in the report. If a queued dungeon has no direct-travel button in the list and no entry input has been sent yet, only the Back key is used to close the detail page and confirm the world HUD before that entry is skipped and the next one is tried. Once entry input has been sent, or an entry does not finish as requested or leaves a pending charge record, the whole queue stops.
- **City Estate Income**: reads the forecast, balance, and cooldown of ordinary income; it previews only and does not claim by default.
- Coffee has a default `Reward Claim Limit` of zero. Redvine enables `Claim Rewards` by default with a limit of 99 claims and spends 5 travel passes per claim. Existing settings keep their saved claim switch and limit on upgrade, with a one-time notice; review pending claims in either task’s settings. Roam rewards, Pass rewards, Stage Plan rewards, Opening sign-in, Mail and Partner gifts on the Daily page also write to the same per-category pending ledger before each claim, and a step is skipped with a pending-record notice until the record is verified and archived.
- **Task Profiles** offers two sequences with manual resume, off by default. You can set a repeat count, cycle and step delays, and run weekdays; steps that may spend resources first write a pending ledger record, and an unfinished step cannot be skipped. Profiles can be exported to and imported from JSON without paths or secrets. Check resource settings before running.
- **Daily Assistance** is experimental and off by default. Open the monthly card or estate dispatch page manually, or start the activity check from the world.
- **Coffee Workshop**: navigates to the entrance and handles drink preparation, minigames, settlement, and reward claiming in Daily, Fast, and Peak modes. It never buys or refills stamina.
- **Redvine Card Game** navigates to the entrance and handles plays, discards, shop trades, and settlement. Campaign mode recognizes the continue prompt and the next challenge after a win. Reward claiming is enabled by default for up to 99 claims, spending 5 travel passes per claim; it never selects "Redvine's End". Task settings can optionally enable upstream v1.0.21's experimental E_s strategy, Kurati flush planning, stopping after one cleared character, and an `Allow Selling Knowers` switch that works only with E_s (each sale rechecks popup, refund, and count); all advanced options are off by default.
- **Hilbert Hotel (experimental)**: completes one hotel run — entering the activity from the open world or main menu (pressing `Esc` first when starting in the open world), choosing the configured difficulty, registering, searching each room for a battle door, finishing simplified combat and post-battle card selection, then claiming, declining, or taking the configured final lodging reward (Double x120 by default, Single x60, or Decline), closing reward popups, and exiting from the settlement summary. It always selects the fixed middle card with the number key `2` (never clicking the card face), never buys items or stamina, and never retries a failed battle; it stops and saves a screenshot on untrusted pages or unclear screens. Supports only the Simplified Chinese UI and 16:9 screens; it currently has offline tests and recording annotations only and has not been verified end to end in an interactive live run. See [Hilbert Hotel](https://yibotvt.github.io/en/docs/hotel/).
- **Auto Redeem Codes**: after a manual start, clicks Settings > Account and then 前往 (Go) on the Redemption Code row, then enters and submits active online codes, four built-in codes, and an optional custom list. It verifies the field text before confirming and reports success only when the game explicitly shows a recognized success message. Rewards arrive through in-game mail. Requires the Simplified Chinese UI and a 16:9 foreground window.
- **Gacha Analysis (sidebar page)**: a standalone local statistics page that starts no task and does not control the game. Clicking Sync official records reads the saved login state of the signed-in PC China mainland Silver Palace client and asks official services for the Break Records of the five known pools. You can also import this page's JSON export or NekoGame / silverpalace UIGF-style records. The page shows total pulls, 5★ count, average pulls per 5★, average pulls per UP 5★, limited UP rate, current pity per pool, and 5★ history. Missing history is shown as a ≥n lower bound or Invalid records; a boundary pull that reaches the validation ceiling without the required reset is also invalid. Missing history is never zero pity, and probabilities are not estimated. Login tokens stay in memory only during the sync; records are stored per account under `reports/gacha/` and can be exported or deleted locally. See [Gacha Analysis](https://yibotvt.github.io/en/docs/gacha/).

> **Experimental feature note:** Auto Training and Hilbert Hotel currently have offline test coverage only and have not been verified in the live game. Hilbert Hotel now follows the recording through combat, post-battle card selection, and lodging-reward settlement exit, but its interactions still need live confirmation. OCR sign-in and mail claim-all are off by default and have not yet been calibrated on the current live client.

### Background assistance

- **Combat Assistance**: includes Auto Battle, Auto Resolve, and Auto Dodge. Enable Simplified Combat and Offensive Assist in the game first. By default, Auto Battle locks a target with a middle click and holds left click for combos; the lock button and automatic locking can be changed in task settings. If the combo is interrupted by a manual left click, right-click or `Shift`, Auto Battle presses and holds left again. Auto Resolve and Auto Dodge react to prompts automatically. It does not move your character, find paths, or cast active skills.
- **Auto Login**: clicks `CLICK TO START` on the login title screen; the game launch and manual task start also handle the login screen before the task begins, without depending on this trigger task being enabled.
- **Auto Advance Story**: clicks advance prompts or sends Space when none is clickable; Skip Story is a separate setting and is off by default.
- **Auto Collect Clues**: clicks the currently visible clues, briefly moves the camera when searching is still active but no clue is visible, and clicks "End Observation" once everything has been collected; before clicking, it verifies the button itself contains the "End Observation" text so similar gold buttons on other screens, such as a monthly card shop, are not mistaken for it. On 16:9 it recognizes the screen title only in the upper-right corner to reduce background scanning load, falling back to the lower-right search prompt when the title is not recognized.

## How it runs

- All tasks target the Simplified Chinese game UI and a normally displayed 16:9 game window. Keep the game in the foreground while running and do not operate the game mouse or keyboard at the same time. Background trigger tasks are enabled by default; turn off any you do not need on the Tasks page.
- The Windows title bar shows whether ok-spa is currently running as administrator. With ordinary rights, click **Restart as administrator** beside the status and confirm the Windows User Account Control prompt; cancelling the prompt leaves the app running.
- In the default foreground mode, losing game focus automatically pauses automation and releases held keyboard keys and mouse buttons; returning to the game resumes it. A pause or stop triggered by `F9` or the UI (including the Stop button on the Daily Tasks page) immediately stops further clicks and retries from the running task and stays stopped until you resume it manually; returning focus does not restart it. A stopped daily run never sends a success notification. Minimizing or fully covering the game may stop frame updates, so it is not a substitute for Stop or pause. Pressing `F9` to start, pause, resume, or cancel a launch shows a system notification stating whether ok-spa is **On** or **Off**; clicking the run button in the window does not send this notification.
- The **Key Bindings** page in the sidebar changes the keys sent by built-in automation: Interact, Open training, Back, Walk, the training-combat Dodge/Ultimate/Skill keys, and Advance story. A saved change applies to the next key press without restarting. Duplicate bindings are rejected, `F9` is reserved for ok-script, and the Auto Dodge task's Dodge Key, Auto Battle's Lock Button, and redemption-code typing keep their own settings.
- The **Accounts** page in the sidebar is an experimental feature that is off by default: it switches accounts only through the game's own saved-login list, recognising an entry by the first three and last four digits of its phone number and verifying the masked UID in the open world before loading that account's own task profile, training goals and material inventory. It never stores or types a password or verification code, never bypasses the login flow, stops without sending input when a captcha appears or a screen cannot be identified (the rotation rides on the Auto Login task and advances one step per frame, drops the login-title gate while it runs, and stops clicking CLICK TO START once it has stopped so you handle the login screen yourself; edited account files reload without a restart), and refuses to switch while a charge record is still unreconciled. Multi-account automation may conflict with the game's terms or risk controls, so confirm that it is acceptable before enabling it; see [Accounts](https://yibotvt.github.io/en/docs/accounts/).
- **ChildSession** runs the game in a separate Windows session and sends input only there. Use **Expand preview** for manual control. The desktop defaults to 1080p, with an optional 720p switch for the next start. First setup requires administrator rights and a Windows account sign-in. See "Background operation in a child session" in [Settings and Configuration](https://yibotvt.github.io/en/docs/configuration/). Before each input sent by built-in automation, the agent inside the child session also checks that the game window is visible, not minimized, belongs to that session, and is in the foreground, and that no mouse button or key you are pressing is being held. If any check fails, that input is refused and later actions stop; key and button releases are always allowed. This is a best-effort guard, not a replacement for keeping the game in the foreground and not operating it yourself. You can cancel during single-task startup. Login can retry once if a different frame still shows the title screen.
- **Experimental background clicks (CursorSyncBackground)**: ported from Els00Qan/ok-sp's approach, it posts mouse messages and briefly moves the system cursor during a click, restoring it afterwards, so Auto Battle, Auto Resolve, Auto Dodge, and Auto Training can be tried while the game is not in the foreground. Menu clicks and combat keys never switch the real foreground window, but navigation steps that turn the camera or hold a movement key to walk (Auto Training reward pathing, hotel exploration) follow Els's approach: the game window is first brought back to the real foreground and the step is done with the real mouse/keyboard, which occupies your mouse and keyboard while it runs; if the window cannot be activated the task stops with an error; while the game window is already in the foreground (for example after a navigation step), mouse clicks, holds, and wheel automatically fall back to real mouse input instead of posted window messages. A click is abandoned if you operate the mouse. Auto Training's category tabs, dungeon cards, difficulty choice, combat, and reward clicks also use this backend; before each click it still checks that the task has not been stopped, that you are not using the mouse or keyboard, and that the game window is visible and not minimised, and an abandoned click raises an error and stops the task. The game has not been verified to accept every background input; `Pynput`/`PyDirect` remain the default, and if Auto Training proves unstable switch back to the default foreground mouse/keyboard. See [Settings and Configuration](https://yibotvt.github.io/en/docs/configuration/) for details.
- Most claiming tasks leave no claim record behind between runs and never refuse to run again because an earlier claim was unconfirmed; if a report says a [claim is unconfirmed](https://yibotvt.github.io/en/docs/estate/#claim-unconfirmed), check the balance and rewards in the game before deciding to run again. Auto Training is the exception: it saves a pending charge record before the claim click, and an unconfirmed receipt or a damaged record stops later training until you verify and archive each record in the task settings. See [Pending charge records](https://yibotvt.github.io/en/docs/daily/#pending-charges).
- The **Scheduled** page in the sidebar uses Windows Task Scheduler to launch ok-spa and run City Estate Income, Daily Automation, Auto Training, Redvine Card Game, or Coffee Workshop at a chosen time. Scheduled runs claim or spend resources for real according to task settings; finish configuring the task first. See [Scheduled runs](https://yibotvt.github.io/en/docs/configuration/#scheduled-runs).
- The **Run Stats** page in the sidebar only reads the local log `reports/run_stats/runs.json`; it never starts a task, claims a reward or spends a resource. Each finished one-time run appends a summary (task, scope, start and end time, result, settled claims, known consumption and income), which the page totals by task and scope and can **Export CSV**. A value the run could not observe shows as — rather than being estimated, and a failed write never affects the task. See [Run stats](https://yibotvt.github.io/en/docs/tasks/#run-stats).
- The interface follows the selected language. With Simplified Chinese selected, task names, setting descriptions and options, validation messages, task results, and run notifications are shown in Chinese; internal config values, logs, and saved reports remain in English.
- Saved automatic, click, manual, and MCP screenshots, as well as images sent by notifications, have the bottom-left UID covered with solid black by default. Game recognition still uses the original frame. You can turn this off in Settings, but template captures are not masked and logs and reports are not redacted; check them before sharing.

See [Settings and Configuration](https://yibotvt.github.io/en/docs/configuration/) for details on input and capture compatibility, template management, and privacy settings.

## Official website and documentation

The [official website](https://yibotvt.github.io/en/) hosts the complete documentation in Chinese and English. Common entry points:

- Task and tool guides: [Tasks at a Glance](https://yibotvt.github.io/en/docs/tasks/) · [Daily Tasks and Auto Training](https://yibotvt.github.io/en/docs/daily/) · [City Estate Income](https://yibotvt.github.io/en/docs/estate/) · [Coffee Workshop](https://yibotvt.github.io/en/docs/coffee/) · [Redvine Card Game](https://yibotvt.github.io/en/docs/cardgame/) · [Hilbert Hotel](https://yibotvt.github.io/en/docs/hotel/) · [Auto Redeem Codes](https://yibotvt.github.io/en/docs/redeem/) · [Gacha Analysis](https://yibotvt.github.io/en/docs/gacha/)
- [Settings and Configuration](https://yibotvt.github.io/en/docs/configuration/): game path, display and input, templates, privacy mask, and updates
- [FAQ](https://yibotvt.github.io/en/docs/faq/): common questions, risk notes, and how to report feedback
- [Development and Release](https://yibotvt.github.io/en/docs/development/): running from source, testing, architecture boundaries, template adaptation, MCP debugging, and releases

Chinese documentation is available on the official website at [简体中文](https://yibotvt.github.io/). Sources live under [`docs/`](docs/).

## Feedback

Found a problem or have a feature suggestion? Reach us through [GitHub Issues](https://github.com/yiboTvT/ok-spa/issues) or the [QQ group 230128311](https://qm.qq.com/q/gkZUCKG3x6). When reporting a problem, include the ok-spa version, Windows version, game resolution, task name, and steps to reproduce, along with the relevant logs from `logs/`, or export the log archive directly on the Logs page: when a task stops on an exception, partially completes, or is blocked, ok-spa automatically saves the frame to `screenshots/error/` with an error banner, numbered boxes for recent clicks or template matches, and a same-name JSON sidecar. The annotated diagnostics are packed into the exported archive together with the runtime environment, capture-health statistics and a redacted copy of the settings (redaction is best-effort, so review the archive before sharing). Mask UIDs, character names, and personal paths in screenshots.

Before contributing code, documentation, or tests, please read the [Contributing Guide](CONTRIBUTING_en.md).

## Run from source

Python 3.12 is required.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt --no-deps
.\.venv\Scripts\python.exe main_debug.py
```

Run tests, check localization files, and build the documentation strictly:

```powershell
.\.venv\Scripts\python.exe run_tests.py
.\.venv\Scripts\python.exe .agents\skills\ok-script-i18n\scripts\task_i18n_helper.py check --i18n i18n
.\.venv\Scripts\python.exe -m mkdocs build --strict
```

`tools/check.py` runs these checks together. See [Development and Release](https://yibotvt.github.io/en/docs/development/) and [`AGENTS.md`](AGENTS.md) for details.

The card game's shop weights and lager growth values can be checked against the official tables: `tools/game_kb` unpacks the game resource pack offline, exports card knowledge, and organizes text, script summaries, UI blueprints, protocols, and an image catalogue into a searchable local conversation knowledge base (`knowledge build/search`), while `src/cardgame/official_facts.json` stores the official values used by tests. See [Development and Release](https://yibotvt.github.io/en/docs/development/#game-data-kb) and the [full conversation knowledge base](https://yibotvt.github.io/en/docs/development/#conversation-knowledge).

## License and credits

ok-spa is licensed under the **GNU Affero General Public License v3.0 or later**. See [`LICENSE`](LICENSE).

Thanks to the projects and contributors that made this possible:

- [ok-script](https://github.com/ok-oldking/ok-script): automation framework and task runtime.
- [ok-script-app](https://github.com/ok-oldking/ok-script-app): project template and desktop app foundation.
- [OnnxOCR](https://github.com/ok-oldking/OnnxOCR): text recognition support.
- [PyQt-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets): interface controls and themes.
- [silverpalace-auto](https://github.com/Gloaming02/silverpalace-auto): reference logic, strategies, and assets for Coffee Workshop and Redvine Card Game, MIT licensed.

Third-party sources, original licenses, and rights information for game artwork are under [`third_party/`](third_party/) and [`icons/README.md`](icons/README.md). App icons and game artwork are not covered by this project's AGPL license.
