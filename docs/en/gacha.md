# Gacha Analysis

**Gacha Analysis** is a standalone local statistics page in the sidebar, not an ok-script automation task. It never starts the game, sends input, or changes game state. It can read the in-game Break Records of a signed-in China mainland or Global client, or import existing JSON; all figures come from the records currently available.

!!! info "Scope"
    Syncing targets the **Windows China mainland and Global clients**. The client must be installed and have been signed in on this PC. For the Global client, the server cluster (`asia` / `na` / `eu` / `hmt`) is detected from game network logs or local browser history; when both CN and Global clients are installed, the most recently signed-in client is used first (and `SILVER_PALACE_GAME` / `SILVER_PALACE_GACHA_REGION` can override discovery). The game does not need to stay on a particular screen: the page does not read game frames. Syncing may fail when the official login state expires, the client or API changes, or the network is unavailable; sign in to the game again or retry later. Importing does not require the client.

## Display

The page uses original monochrome line icons and cards that follow the light or dark theme to distinguish the five pools, overview figures, and 5★ results. It shows no character portraits and neither uses nor downloads game artwork. Each pool card emphasizes current pity and progress; the 5★ history labels results as UP, Off-rate, or Standard and shows both the pool's 5★ interval and the limited pool's UP interval. Narrower windows rearrange the pool cards into two columns or one, while the 5★ history stays in its own scrollable area and loads 40 rows at a time so the full history can be revealed page by page.

The 5★ history can search character or motive names, pools, dates, and other displayed text. Separate terms with spaces and all terms must match; case and full-width/half-width differences are ignored. It can also be filtered by pool and result. Filters affect only the list, never the overview or pool statistics; no match shows a dedicated empty state that **Clear filters** can dismiss. Changing a filter returns the list to the top.

The icons, colors, and progress bars only make existing records easier to read. They do not change the definitions above and are not meant to reproduce in-game rarity colors, pity presentation, or drop probabilities.

## Getting records

- **Sync official records** runs only after you click the button. The page reads login information saved by the installed official client, asks the matching official login and gacha services (China mainland or Global) for Break Records from the five known pools, and merges them into local storage. Login tokens stay in memory only during the sync: they are not written to record files, shown in the UI, or logged. This page does not send records to NekoGame or another third party.
- **A sync can partly succeed**: if one pool fails, results from the other successful pools are kept and the failed pools are listed. The account's local file is not replaced until the sync result is ready. Cancelling on the page discards the in-progress result and leaves the previous records unchanged.
- **Import JSON** accepts files exported by this page, NekoGame-style packages, silverpalace UIGF-style packages, and a bare row list when the currently selected account can supply a fallback UID. The file must be UTF-8 JSON of at most 20 MiB. Invalid structure, conflicting fields, or a missing account identifier reject the whole import without changing existing records. Import merges by record ID.
- **Export JSON** saves the current account's records wherever you choose, with `silver_palace_gacha.json` as the default file name. Exported files contain personal play data such as the UID, pull times, pools, and results; check them before sharing.

Synced or imported records are stored per account in `reports/gacha/records_<uid>.json`. **Delete local records** asks for confirmation and then removes the current account's local file. It does not delete the game account or exported copies saved elsewhere.

## How figures are calculated

The page reports only what available records support. It does not estimate drop probabilities or predict pulls.

| Figure | Definition |
| --- | --- |
| Total pulls | All recorded pulls for the account, including the current pity after the last 5★ |
| 5★ / 4★ | Count of records at that rarity |
| Avg pulls / 5★ | Sum of each pool's in-pool position of its last 5★ divided by the total number of 5★; equivalently, sum over pools of `last 5★ position ÷ that pool's 5★ count`. Does not include pity after the last 5★. Shows — when there are no 5★ records |
| Avg pulls / UP 5★ | Limited-UP pools only: sum of each pool's in-pool position of its last UP 5★ divided by the number of limited UP 5★ records. Off-rate standard 5★ records and pity after the last UP are excluded. Shows — when there are no limited UP 5★ records |
| Limited UP rate | Only 5★ records from pools with a limited UP: `UP 5★ ÷ all 5★ in those pools`. 4★ records are excluded from both sides, and ongoing pity is not in the denominator. Shows — when there are no such 5★ records |
| Current pity | Resets on an UP 5★ in limited UP pools, and on any 5★ in the other pools; accumulated separately for each of the five pools |
| Pulls since last 5★ (5★ history) | The pull's cumulative in-pool position since the previous 5★; any 5★ resets it |
| Pulls since last UP (5★ history) | In a limited pool, pulls since the previous UP 5★; an off-rate standard 5★ does not reset it. Shows — for non-limited pools |

### Pools and validation thresholds

The current analysis distinguishes pools using NekoGame's definitions below. These thresholds check whether records are self-consistent; they are **not published official probabilities or a guarantee**. If rules or APIs change, the game's official wording takes precedence.

| Pool ID | Name | 5★ reset basis | Validation ceiling | Notes |
| --- | --- | --- | --- | --- |
| `2001` | Limited Feature (限时剧目) | UP 5★ | 100 | An off-rate standard 5★ does not reset UP pity |
| `1001` | Permanent Feature (固定剧目) | Any 5★ | 80 | Standard character pool |
| `3001` | Limited Monologue (限时独白) | UP 5★ | 80 | Limited motive pool |
| `1002` | Permanent Monologue (固定独白) | Any 5★ | 80 | Standard motive pool |
| `4001` | Debut Feature (首演剧目) | Any 5★ | 50 | After 50 cumulative pulls the page reports the debut limit reached and stops accumulating |

Avg pulls / 5★ and Avg pulls / UP 5★ are statistical means based on the available records and the definitions above. They are not the mathematical expectation of a complete cycle, the official combined 5★ rate, or the expected pulls per UP.

## Missing history and invalid records

- **Lower bound**: when the page shows "≥n (earlier history may be missing)", the available records contain no reset anchor for that pool. Real pity may be higher, so the number must not be treated as exact progress.
- **Invalid records**: if records exceed the validation ceiling or a pull reaches a reset boundary without a valid reset, the page shows "Invalid records" and does not produce a pity conclusion. Check the record source or sync result; do not treat it as usable pity.
- **Debut limit**: pool `4001` is checked against cumulative pulls. Even if pull 50 was a 5★, the page still reports the debut limit reached once 50 pulls have been recorded. An invalid boundary takes priority over the debut-limit display.
- **Read failure**: when the local record file cannot be read because of permissions or a lock, the page shows a dedicated error state and marks the overview figures with — rather than presenting a zero-pull empty account or overwriting the file. Check whether the file is in use, or back it up and fix its permissions; refreshing after the problem file is removed restores the normal view.

These conclusions apply only to the records currently available on this PC. Missing history is never treated as zero pity, and the page does not present unsupported official probabilities or a whole-account true average.

## Privacy and limitations

- Syncing starts only when you click; there is no scheduled background sync and local records are not uploaded to a third party.
- Local files and exports contain personal play data such as the UID, character/motive names, and pull times. Keep them private, back them up before deleting records, and do not commit or share unmasked files publicly.
- There is no automatic pulling, resource spending, probability prediction, or cloud sync between devices.
- Data comes from the official client's login state and official services. When those services change, the account login expires, or the client is absent, use export/import instead. Do not bypass login or security checks.
