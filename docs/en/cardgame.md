# Redvine Card Game

Set `Reward Claim Limit` to 0–99 per run. Fresh installs enable `Claim Rewards` with a limit of 99; zero, disabled `Claim Rewards`, an exhausted limit or a missing balance skips the claim. Existing saved configurations keep their claim switch and limit, with a one-time upgrade notice. Inconsistent readings stop the task. Each claim costs five travel passes and counts against the limit (a limit of two allows up to ten travel passes for claims). A [pending charge](daily.md#pending-charges) (category `red_vine`) is saved before each click. An unconfirmed receipt stops the task and, across restarts, keeps blocking later Redvine claims until reviewed in task settings; other categories (training, Coffee, Daily claims) are not blocked. Tested offline only.

Redvine Card Game recognizes the cards in your hand and the current board, then chooses plays, discards, and in-game shop trades. It also handles settlement and character changes.

Start the task from the open world or main menu and it navigates to the Redvine Card Game entrance; if you are already on the play screen, it starts directly and resumes existing match progress. It does not unlock the activity or buy extra attempts for you.

## Before starting

- The game uses Simplified Chinese UI, a resolution of at least 1280×720, and a 16:9 picture. Its window must be displayed normally, not minimized or fully covered.
- You have finished the tutorial; you can start from the open world or main menu, or already be on the Redvine Card Game hand screen with cards, target score, shop, and reward buttons displaying normally.
- Do not use the mouse or keyboard while the task runs, and do not run another one-time task at the same time.
- Check the reward setting: fresh installs enable `Claim Rewards` for up to 99 claims, and each actual claim costs 5 travel passes. Turn it off first if you do not want to spend passes; upgrades do not overwrite saved settings.

## Automatic navigation

- When started in the open world, the task opens the main menu, City Trends, and the activity hub as confirmed by the screen, selects Redvine Card Game, fast-travels, and walks up to the entrance. Walking holds `W` for tiered durations of 0.12, 0.22, and 0.36 seconds: it starts with two short steps, then lengthens by one tier after every two steps while the target stays visible. Every release is followed by fresh recognition, walking stops as soon as the interaction prompt is confirmed, and losing the target or taking another action resets to the shortest tier. It presses `F` to enter only after the interaction prompt is confirmed.
- If the task starts on the Redvine Card Game screen, it begins directly without sending navigation input or clearing existing progress; the existing `state.json` and `character.json` resume logic takes over.
- Every click or key press checks that the current page and next step match a known transition. Navigation stops and reports the reason if the page is unrecognized, the interaction prompt does not appear, templates are incomplete, the step or time limit is reached, or the activity screen still cannot be confirmed after arrival. It does not click blindly.
- Navigation never buys extra attempts and does not change the `Claim Rewards` setting.

## What it handles automatically

- **Plays and discards:** reads the rank, suit, and count of your cards (supporting 11/12-card hands and checking raised selections and the current selected state), then chooses a legal play or discard based on the current position. The strategy uses enhanced scoring and multi-step simulation synced with upstream v1.0.14: it samples unknown future draws and compares candidate routes in paired trials, preferring to save plays or grow "双射之冠" / "饱和集" when simulated win rates are close. With two plays left and no discard needed, it looks for a combination that reaches the target within those two plays instead of only maximizing the first play. If a key reading is uncertain, it stops rather than guessing. For a dim, washed-out, or low-contrast rank glyph, the recognizer first retries once against the original grayscale frame; if it still cannot confirm the card reliably, it does not play. Suits are first identified by the original high-saturation colour vote. When a low-saturation icon does not reach that threshold, a conservative fallback checks the leading colour-difference mask and its share among relaxed-hue pixels; without enough evidence the suit stays uncertain.

E_s is off by default, leaving the classic strategy above and its v1.0.14 enhanced scoring and rollouts in use. Enabling `Use E_s Strategy` switches play selection and shop valuation to upstream v1.0.21's E_s path instead of layering it over the classic result: deterministic paired rollouts over the full hand combine the remaining hand, Knowers, and combat outlook to choose a safer play, with upstream's safe fallback when no candidate is satisfactory. Shop purchases use E_s targets and valuation and may optionally sell Knowers. As upstream does, the E_s shop path accepts only complete rounds `1/14` through `13/14`; round `14/14` and later rounds fall back to the classic path, and an unreadable round never authorizes E_s. Experimental and classic settings remain independent and do not rewrite each other's configuration.

A single low-confidence read is treated as possible brief screen variation and rechecked within a window of about 6 seconds. Only when repeated reads still fail is one error recorded, together with the diagnostic screenshot and each card's readings at that moment. A later retry performs the whole confirmation window again instead of failing immediately because an earlier attempt was not recovered. Hands that truly remain unreadable still stop the task at the error limit instead of continuing with guessed readings.
- **Rounds and retries:** checks the target score, settlement state, and character progress after a play. It retries a lost round up to the configured limit and switches characters or difficulty as progress advances.
- **Campaign mode** rechecks the continue prompt, Challenge or Start button after a transition before acting. If a post-win screen still contains stale in-table labels such as the victory reward or remaining plays, reading either explicit end-of-run control (Settlement or Redvine's End) is enough to hand the screen to the campaign flow and click Settlement; the end summary is never mistaken for the in-table reward overlay and clicked repeatedly. At difficulty VII the in-table round-start header also shows the difficulty name Redvine's End; when "回合开始" and "对手得分" are both on screen, the pilot still treats it as a table round start and clicks it instead of handing it back to the campaign. A new difficulty announcement alone does not trigger a click. After a win, it waits about one second once the character page is back before clicking Challenge again so the button can finish becoming responsive; the first visit to the character page has no extra wait.
- **In-game shop:** trades for or refreshes cards using resources earned in the game, checking prices against resource changes. Valuation uses the classic strategy by default. E_s takes over purchase and reroll valuation only for complete rounds `1/14`–`13/14`; `14/14` and later rounds return to classic. Every card or lager must be confirmed by both its shop name and the description of the same offer (including near-shape character correction); unconfirmed offers are not bought, and a refresh must read the same plausible balance twice. In classic mode, upgrading a "拉格" (lager) prioritizes the two hand types you have played most recently; when there is not enough history, it defaults to "成对" and "双发". It never tops up paid currency or buys stamina. Only when both `Use E_s Strategy` and `Allow Selling Knowers` are enabled may E_s sell a Knower to fund a better shop offer: the target must be a verified, non-core, non-fated Knower, and a Knower critical to the current build is not sold. Every sale rechecks the popup name, description, refund, and Knower count; if any check is unconfirmed, the task stops instead of clicking again.
- **Avoids special choices:** it never selects "Redvine's End". If it encounters an option it cannot continue safely, a lack of resources, or a refill prompt, it cancels and stops.

The task polls more frequently and continues as soon as a change is confirmed: after selecting a card it checks the actual raised state, after a play or discard it checks the remaining-count change or an explicit page marker, and between rounds, at the shop's Next Round button, and after victory it proceeds once the page has changed. Recognizer results are reused within the same captured frame, and rank templates load only once, avoiding repeated work on an unchanged screen. Hands and balances still require two matching reads, and purchases or refreshes must still show the expected balance. After a play or discard, confirmation waits for the new count or a clearly different page; a button or marker that is briefly unreadable or a page that has not changed is never treated as success. The only exception is the final discard that exhausts the remaining count: if the discard number is unreadable but two consecutive reads still confirm the active table after the count reaches zero and an unchanged play count, the task accepts zero after the normal wait of about 3 seconds; a missing number is never treated as success while any discard remains. Polling runs normally for about the first 10 seconds after a play (about 3 seconds for a discard), then switches to low-frequency observation about once per second. If the screen is still identical to its pre-click state, the task logs a notice and clicks the same button once more. If the screen has changed but the result is still unconfirmed, it stops instead of clicking again, avoiding a duplicate play or discard. It also stops if the retry remains unconfirmed. Pausing or stopping the task still takes effect immediately.

The task interacts with the game only through ordinary mouse and keyboard input. It does not read or modify game memory or account data. It sends real foreground input by default, so keep the game in the foreground while the task runs. To keep using the PC while cards are played in the background, switch the capture method in the run bar's connection settings to **ChildSession**, which runs the game in a separate Windows child session; see "Background operation in a child session" in [Settings and Configuration](configuration.md).

## Settings

| Option | Default | Description |
| --- | --- | --- |
| `Claim Rewards` | On (fresh installs) | When on, claims up to `Reward Claim Limit` times (99 by default on fresh installs); each actual claim costs 5 travel passes, and the task stops if passes or stamina run out. When off, settlement is skipped and no passes are spent. Existing configurations keep their saved switch |
| `Use E_s Strategy` | Off | Replaces classic play selection with the E_s paired-rollout planner and uses E_s purchase/reroll valuation for shop rounds `1/14`–`13/14`, with optional Knower selling; other rounds and the disabled setting use classic. The strategies are alternatives, not layers |
| `Allow Selling Knowers` | Off | Effective only with `Use E_s Strategy`; allows selling a verified, non-core, non-fated Knower when that funds a better offer, rechecking popup, refund, and count each time |
| `Kurati Flush Strategy` | Off | Only for Kurati's moon/feather deck: prefer same-family flush planning; ignored for other characters |
| `Stop After One Character` | Off | Report success and stop when the current character reaches 3/3 instead of advancing to the next character |

Fresh installs claim automatically under the defaults and spend passes. For your first run, turn `Claim Rewards` off (or set the limit to zero) and watch whether the task reads your hand correctly and completes a round; enable it again only after you accept the travel-pass cost. Upgrades keep settings saved by earlier versions.

## When the task stops

The task will not continue acting when:

- the game is minimized, its window becomes invalid, the picture stops updating, or it is fully covered;
- you pause or stop the task, or a retry or step limit is reached;
- cards, target score, settlement, shop prices, or other key information cannot be confirmed reliably;
- actions keep having no effect, or the screen makes no progress for a long time;
- rewards, stamina, or travel passes are insufficient, or a refill prompt appears;
- an unrecognized character, difficulty, or unexpected dialog appears.

Diagnostic screenshots may be saved in `screenshots/` and can contain in-game nicknames or card images. Check for private content before sharing them in a bug report.

## Pausing and restarting {#pausing-and-restarting}

Progress is saved under `configs/cardgame/`, including the current match in `state.json` and character and difficulty progress in `character.json`. You can normally pause and resume, and the app continues from these files after a restart. When started from the open world or main menu, automatic navigation only reaches the activity entrance; if the Redvine Card Game screen is already open on arrival, navigation leaves the match untouched and the progress files continue to drive the resume.

To start completely over:

1. Stop the task and close ok-spa.
2. Delete `configs/cardgame/state.json` and `configs/cardgame/character.json`.
3. Open the app again and start from the initial Redvine Card Game screen.

Do not delete only one of the two files, or match state and character progress may become inconsistent.

## Data sources and verification {#data-sources}

Shop weights (`market.WEIGHTS`), lager names and growth values (`market.LAGER`), and reference description names are checked against the official configuration tables; the official values live in `src/cardgame/official_facts.json`. This data is for offline verification only: tasks do not read the resource pack or knowledge base at runtime, and card play and purchases still rely on screen recognition and the strategy code in `src/cardgame`. Official descriptions with parameters that cannot be rendered directly are kept verbatim and listed under `text_issues` in the export report instead of being guessed. See [Development and Release](development.md#game-data-kb) for offline rebuild and export commands.

## Usage notes

- Fresh installs claim automatically for up to 99 rewards at 5 travel passes each; you can turn claiming off or adjust the limit at any time. Existing configurations preserve their saved switch and limit.
- Automatic play chooses actions from the visible cards and a strategy score. Multi-step simulation relies only on visible information and sampled unknown draws, so it does not guarantee a win in every round or completion of every character.
- Game updates may require adapting card recognition, UI handling, or strategy. If the task stops, review where it stopped, along with any screenshot and log, before retrying.
