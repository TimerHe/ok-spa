# Quick Start

This page shows you how to install ok-spa on Windows and run your first task safely.

## Download and install

1. Download the latest Windows release from [GitHub Releases](https://github.com/yiboTvT/ok-spa/releases/latest), choosing the package that suits you:
    - **Recommended installer** (filename includes `-http-update`): fetches runtime dependencies and future updates over HTTP; no Git or local Python setup is required.
    - **Original installer**: uses a Git source and requires Git and pip on your machine.
    - **Portable package** (full archive): extract it completely to a writable folder before launching, and do not run it directly from the archive preview.
2. The two installers have separate shortcuts and uninstall entries: install them in separate folders and do not overwrite one with the other. Every release package provides the Python runtime and dependencies appropriate to its install method.
3. [Already have a MirrorChyan CDK? Download from MirrorChyan](https://mirrorchyan.com/zh/projects?rid=yiboTvT_ok-spa&source=ok-spa-release).

Standalone release packages check for updates under About → App update. A saved, valid MirrorChyan CD-KEY prefers MirrorChyan and falls back to GitHub on failure; without one, updates use GitHub, optionally through a custom GitHub mirror and otherwise directly. A source checkout does not apply packaged self-updates. See [Settings and Configuration](configuration.md) for update details.

## First run

1. **Launch the game and log in.** Enter the main screen first so you can watch whether ok-spa recognizes it and operates correctly.
2. **Open ok-spa.** The app only opens its own window. It does not start the game or bring it to the foreground automatically.
3. **Check the basic settings.** If the game is not in its default location, set `Game Path` under [Game Launch settings](configuration.md#game-launch-and-path). Keep the game UI in Simplified Chinese, at a client resolution of at least 1280×720, with a 16:9 aspect ratio.
4. **Choose the tasks you need.** Background trigger tasks are on by default. For your first run, turn off anything you do not need on the Tasks page and keep only what you are watching.
5. **Start a task.** For background assistance, enable the appropriate trigger task and keep the game window displayed normally (default input requires the game in the foreground). To run daily steps, open the **Daily Tasks** page in the sidebar and use **Start** there. The page is read-only by default and skips Auto Training; to include training in the routine, enable that row, choose its dungeon category and specific dungeon, and turn read-only off. The standalone **Auto Training** entry is also retained: choose its dungeon in that entry's own settings, then start it from the one-time task list. City Estate Income, Coffee Workshop, Redvine Card Game, and Hilbert Hotel still start from that list.

## Pause, resume, and stop

| Action | Shortcut or location | Effect |
| --- | --- | --- |
| Start, pause, or resume | `F9` | Toggles whether the executor is running and shows a system notification saying **On** or **Off** |
| Stop and clear the queue | `Ctrl+Alt+F8` | Stops the current task and clears any one-time tasks waiting to run |
| Stop the current task | Stop button on the Tasks page | Stops only the task that is currently running |

When a task is paused or stopped, it immediately releases any keyboard keys or mouse buttons it was holding. An in-progress Card Game or Coffee Workshop run will not keep selecting cards, clicking, retrying, or starting another round. In the default foreground mode, switching to another window or minimizing the game pauses the task automatically and returning to the game resumes it; the pause does not count against task waits or recognition timeouts. A manual pause stays paused when you return and requires `F9` or the resume control. A manual pause or stop takes priority over automatic focus pausing: returning focus never switches it back to running. Use Stop to end a run; switching away from or minimizing the game is not a substitute. After each `F9` press, a system tray notification reports whether ok-spa is **On** or **Off**; clicking the run button in the window does not send this notification.

## Keeping runs stable

- **Keep the game window displayed normally and in the foreground.** Tasks use real foreground mouse and keyboard input by default. Switching away pauses them and returning resumes them, but minimizing or fully covering the game may still stop frame updates so the task cannot recover. If you want to keep using the PC while tasks run, choose the **ChildSession** child-session mode in the run bar's connection settings; see "Background operation in a child session" in [Settings and Configuration](configuration.md).
- **Do not use the mouse or keyboard at the same time.** The task sends input while it runs, so manual input will interfere with it. Run only one one-time task at a time.
- **Use a normal Windows desktop session.** Running the app or game in a low-privilege process, sandbox, or session without an interactive desktop can prevent screen capture or input.
- **Start with low-risk features.** Use read-only preview first, or temporarily turn automatic claiming off and set its limit to zero. Once the readings are correct and you accept the travel-pass cost, enable claiming. Fresh Redvine Card Game installs claim automatically under their defaults; upgrades keep the prior switch and limit.

Once you know what each task does, choose one from [Tasks at a Glance](tasks.md). To run from source or contribute, see [Development and Release](development.md).
