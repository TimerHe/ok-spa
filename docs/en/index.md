# ok-spa Documentation

**A desktop automation assistant for *Silver Palace* on Windows**

ok-spa turns repetitive in-game actions into tasks you can start, pause, and stop at any time. It runs locally, recognizes what is on the game screen, and operates the game with mouse and keyboard input. The project is still in active development; the guides below explain both what it can do and what to keep in mind.

## Getting started

| Guide | What it covers |
| --- | --- |
| [Quick Start](getting-started.md) | Installation, your first run, and how to pause or stop a task |
| [Settings and Configuration](configuration.md) | Game path, display requirements, shortcuts, template groups, and updates |
| [Tasks at a Glance](tasks.md) | Every task, where to start it, its default behavior, and important notes |

## Task guides

- [Daily Tasks and Auto Training](daily.md): run nine independently switchable steps in your chosen order from the **Daily Tasks** sidebar page: ordinary City Estate income; free rewards from 城中漫游, 侦探行令, and 阶段计划; Auto Training; plus off-by-default activity claims, mail claim-all, Partner gifts, and coffee idle cleanup. The page previews read-only by default, and training, activity claims, mail, Partner gifts, and coffee idle cleanup are off by default. To include training, enable that step, choose a dungeon, and turn read-only off. The standalone **Auto Training** entry is retained for running a selected dungeon on its own; it is experimental, has no read-only mode, and spends stamina and claims rewards.
- [City Estate Income](estate.md): reads the forecast, balance, and cooldown of ordinary income. Preview is the default; claiming is optional.
- [Coffee Workshop](coffee.md): automates service, drink preparation, and minigames in Daily, Fast, or Peak mode.
- [Redvine Card Game](cardgame.md): reads your hand and handles plays, discards, in-game shop trades, and settlement. Fresh installs enable automatic claiming for up to 99 rewards at 5 travel passes per actual claim; claiming can be disabled or capped, and existing configurations keep their saved switch and limit.
- [Hilbert Hotel](hotel.md) (experimental): completes one hotel run — from the open world, opens 待办事项 with `F2`, switches to the 希尔伯特旅馆 tab, clicks the hotel card, and presses `F` at the entrance; chooses the configured difficulty, registers, finds battle doors room by room, finishes simplified combat and post-battle card selection, then claims, declines, or takes the configured final lodging reward (Double x120 by default, Single x60, or Decline), closes reward popups, and exits from the settlement summary. It always selects the fixed middle card with the number key `2` (never clicking the card face), never buys items or stamina; on a failed battle it clicks 「终止并结算」 (Terminate and settle) and automatically retries (up to 3 times), and when sweeping for a target makes no progress for about 30 seconds it presses Esc, chooses 「保留进度」 (Keep progress), then clicks 「续订客房」 (Renew room) on the difficulty page to re-enter and search again (up to 3 times). It stops and saves a screenshot on untrusted pages or unclear screens. Offline tests and recording annotations only; not yet verified end to end in an interactive live run.
- [Combat assistance, auto login, story skip, and clue collection](tasks.md#combat-assistance): resident helpers that can be enabled separately on the Tasks page.

## Development

[Development and Release](development.md) is for contributors. It covers running from source, modifying tasks, managing template assets, testing, and debugging through MCP.

## Requirements

| Item | Details |
| --- | --- |
| Operating system | Windows 10 / 11 |
| Game language | Simplified Chinese |
| Aspect ratio | Primarily 16:9, with a client resolution of at least 1280×720 |
| Operation | Uses real foreground mouse and keyboard input by default; keep the game in the foreground while tasks run. The optional ChildSession mode runs the game in a child session without using your mouse and keyboard. The game window must be displayed normally. Recognition is calibrated mainly for 16:9 |
| Data | Settings, task progress, and diagnostic screenshots stay in local folders under the app directory |

## Before you start

!!! warning "Account and in-game resources"
    Automation tools may violate the game's terms of service and lead to account penalties. Decide for yourself whether to use ok-spa. Some tasks claim rewards or spend in-game resources, so review each task's switches and defaults first.

- Background trigger tasks are enabled by default. Turn off anything you do not need on the Tasks page.
- Tasks use the mouse and keyboard while running. Do not operate the game manually at the same time.
- The project is still being adapted and has not been tested over long live sessions for every feature. Start with a read-only preview or a feature that is off by default, and check that the values recognized by the task match your game screen.
