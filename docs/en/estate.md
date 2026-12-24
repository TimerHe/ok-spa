# City Estate Income

City Estate Income recognizes and handles one **ordinary income** payout. It does not handle other estate activities or daily features.

The task starts from the game's main screen, opens **City Trends → Estate → City Estate**, and reads the forecast, current balance, and cooldown of ordinary income. **It only previews by default and does not claim.**

## Before running

- The game is logged in and on its main screen, with Simplified Chinese UI and a visible 16:9 picture.
- If you plan to claim, first check that the forecast, balance, and cooldown read by the task match the game screen.
- If the last run reported an [unconfirmed claim](#claim-unconfirmed), verify the balance and rewards in the game before running again.

## Settings

| Option | Default | Description |
| --- | --- | --- |
| `Read Only (No Claim)` | On | Reads the forecast and balance and returns to the main screen without claiming. Turn it off to actually claim |
| `Accept One Extra Column` | Off | After a claim, allows the balance reading to have one more digit column than the forecast. Use only when this is caused by rounding in the game; keep it off when unsure |
| `OCR Threshold` | `0.75` | Minimum OCR confidence (0–1) for text and numbers |
| `Navigation Timeout (s)` | `30` | Time allowed to reach the estate page (3–120 s). Counted only while the expected page is recognized |
| `Step Timeout (s)` | `10` | Time allowed for each page transition or for the claim receipt (2–120 s). Counted only while the expected page is recognized |
| `Loading Timeout (s)` | `60` | Maximum wait for loading screens, cutscenes and page transitions (5–300 s). Waiting pauses the two clocks above |

## What happens

1. It enters the City Estate income screen from the main screen and reads the ordinary income status.
2. In read-only mode it does not click the claim button. It records the result and returns to the main screen.
3. In claim mode, it confirms across two consecutive frames that the forecast is claimable and that the claim state, rate, and digit completeness agree. Ordinary ticking of the amount and balance does not count as a screen change. Immediately before clicking, it rechecks a new frame and uses that frame's amount, balance, and button position.
4. It checks the balance change and cooldown state after claiming. Once the receipt is verified, if the top-right shows 协助完成，可领取奖励, it clicks the circular button to the right of that text to open the assist report; on the assist report it clicks 一键协助, then waits for the report to close and the City Estate page to return before pressing `Esc` to go back to the main screen. If either click does not take effect and stable readings still show the same button, the task retries it about every 1.5 seconds, with at most three attempts per button. When no assist prompt is recognized, or the run is read-only, skipped, or did not claim, no assist button is clicked and the original return flow is used.

If the screen is not the expected one, a required number cannot be read, the income is no longer claimable, the claim result cannot be confirmed, the game window becomes invalid, or the picture stops updating, the task stops instead of continuing to click. Brief recognition noise before the click triggers another fresh-frame check; once the reward is already shown cooling down, no claim click is sent. Always rely on what the game actually shows as the final state.

### Assist reward

The top-right assist reward is handled only after the ordinary-income receipt has been verified; it is never clicked in read-only mode, when the claim is skipped, or while the receipt is unconfirmed. The circular button point is derived from the unique 协助完成，可领取奖励 text box recognized on that frame (to its right, vertically centred). If the prompt is unreadable or not unique, or the derived point falls outside the top-right button area, no assist button is clicked. The assist report is identified by its 协助报告 title, and 一键协助 is clicked only when its button point is unique.

After clicking the assist prompt or 一键协助, if the page does not change and two consecutive stable readings still show the same button unchanged, the task retries that click about every 1.5 seconds, with at most three attempts per button (the initial click plus two retries). Every retry is rechecked on a fresh frame before input; if the page has already changed or the button has disappeared from the fresh frame, the late transition is not treated as a failure and the old point is not clicked again. After three attempts still showing the button unchanged, the task stops because the click did not take effect. If the button is gone or the page changed but no readable assist report appears, or clicking 一键协助 never returns to the City Estate page, the run stops on the loading timeout without blind retries on unreadable screens. Each run handles at most one assist round: once the prompt click and 一键协助 are confirmed, neither is clicked again, and the original return flow is used after the report closes.

### Loading and cutscenes

When the expected page cannot be recognized (for example a loading screen, a black cutscene, the reward animation or a page transition), the task does not treat it as stuck: it keeps taking frames, sends no clicks, and pauses the `Navigation Timeout (s)` and `Step Timeout (s)` clocks. Only when the expected page stays unreadable for longer than `Loading Timeout (s)` does the run end as timed out; as soon as the expected page is read again, the loading wait restarts. Note that `Step Timeout (s)` for the claim receipt, once the estate page itself is recognized, still applies: on timeout the run stops as unconfirmed, without clicking again, but the next run is not blocked.

If no recognizable page can be read for a long time while the task is still waiting on the main screen (for example a leftover popup or cutscene), it presses `Esc` about every 3 seconds to recover, until the main screen is read or the loading limit is exceeded.

## When a claim is unconfirmed {#claim-unconfirmed}

The task does not write any claim record that persists across runs, and a previous run's outcome never prevents it from running again. Each run is independent.

If a claim times out while waiting for the balance or cooldown to change, the balance changes differently from expected, the click fails, or the task is stopped during the claim phase, that step ends as unconfirmed in this run and is not clicked again automatically. On the Daily Tasks page the task first tries to return to the main screen and then continues with the later independent steps. Always rely on what the game actually shows as the final state.

In that case, manually open the matching page and check whether the balance, stamina, or rewards arrived before deciding whether to run again. The task report, logs, and screenshots in `screenshots/` can help. The task does not decide for you whether the claim went through, and it will not stop you from running again.

## Troubleshooting

### Why didn't it claim?

`Read Only (No Claim)` is on by default. Make sure you changed the settings of the task you actually ran: City Estate Income and the Daily Tasks page each use their own configuration. Standalone Auto Training has no `Read Only` setting: once a dungeon is selected and it is started, it runs real training.

### Why is there a balance mismatch?

Keep `Accept One Extra Column` off and compare the forecast with the received balance yourself. Enable it only if you have confirmed the difference comes from in-game rounding.

### The task stays on one screen.

Check that the game window is displayed normally, is not minimized or fully covered, and uses a 16:9 picture. Look in the task report and `screenshots/` for any diagnostic captures.

### It stopped recognizing the screen after a game update.

Updates can change layouts or fonts and may require recalibrating templates. Keep the screenshots and logs from that run when reporting the issue.

Before enabling actual claims for the first time, run in read-only mode to confirm the readings are reliable, and decide for yourself whether to accept the risk of claiming.
