"""Focused settings for built-in tasks opened from Run -> Tasks.

The daily task page proved that a short, task-oriented form is easier to use
than exposing every raw config key and its technical description.  These
panels mirror the same task config dictionaries; they do not add a second
source of settings or perform any game actions themselves.
"""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from ok.ui.qt.kit import Button, ComboBox, Label, NumberBox
from src.daily_training_panel import DailyTrainingOptions, _tr
from src.hover_help import HelpCue


def _field(
    key: str,
    zh: str,
    en: str,
    *,
    kind: str = "number",
    tip_zh: str = "",
    tip_en: str = "",
    options: tuple[tuple[object, str, str], ...] = (),
    minimum: float = 0,
    maximum: float = 1,
    step: float = 0.01,
    decimals: int = 2,
) -> dict:
    return {
        "key": key,
        "zh": zh,
        "en": en,
        "kind": kind,
        "tip_zh": tip_zh,
        "tip_en": tip_en,
        "options": options,
        "minimum": minimum,
        "maximum": maximum,
        "step": step,
        "decimals": decimals,
    }


def _region_fields(prompt_zh: str, prompt_en: str) -> tuple[dict, ...]:
    """Return four independently explained bounds for one prompt template."""
    return (
        _field(
            "Left", "识别区域左边界", "Search region left",
            tip_zh=f"识别{prompt_zh}图标时搜索区域的左边界（按游戏画面宽度取 0–1 比例）。",
            tip_en=f"Left edge of the search area for the {prompt_en} icon "
                   "(a 0–1 fraction of the game-frame width).",
        ),
        _field(
            "Top", "识别区域上边界", "Search region top",
            tip_zh=f"识别{prompt_zh}图标时搜索区域的上边界（按游戏画面高度取 0–1 比例）。",
            tip_en=f"Top edge of the search area for the {prompt_en} icon "
                   "(a 0–1 fraction of the game-frame height).",
        ),
        _field(
            "Right", "识别区域右边界", "Search region right",
            tip_zh=f"识别{prompt_zh}图标时搜索区域的右边界（按游戏画面宽度取 0–1 比例）。",
            tip_en=f"Right edge of the search area for the {prompt_en} icon "
                   "(a 0–1 fraction of the game-frame width).",
        ),
        _field(
            "Bottom", "识别区域下边界", "Search region bottom",
            tip_zh=f"识别{prompt_zh}图标时搜索区域的下边界（按游戏画面高度取 0–1 比例）。",
            tip_en=f"Bottom edge of the search area for the {prompt_en} icon "
                   "(a 0–1 fraction of the game-frame height).",
        ),
    )


_LOCK_BUTTON_OPTIONS = (
    ("left", "左键", "Left"),
    ("middle", "中键", "Middle"),
    ("right", "右键", "Right"),
)

_CLAIM_LIMIT = _field(
    "Reward Claim Limit", "单次领奖上限", "Claims per run", kind="int",
    minimum=0, maximum=99, step=1, decimals=0,
    tip_zh="每次任务最多领奖的次数，设为 0 时不领奖。",
    tip_en="Maximum reward claims per run, with zero disabling claims.",
)

_COFFEE_MODE_OPTIONS = (
    ("Daily", "日常模式", "Daily"),
    ("Fast", "快速模式", "Fast"),
    ("Peak", "高峰模式", "Peak"),
)

_HOTEL_DIFFICULTY_OPTIONS = (
    ("Follow Current", "跟随当前选择", "Follow current"),
    ("Lowest", "最低已解锁难度", "Lowest unlocked"),
    ("Highest", "最高已解锁难度", "Highest unlocked"),
    ("One Below Highest", "最高难度低一档", "One below highest"),
    ("Difficulty I", "难度 I", "Difficulty I"),
    ("Difficulty II", "难度 II", "Difficulty II"),
    ("Difficulty III", "难度 III", "Difficulty III"),
    ("Difficulty IV", "难度 IV", "Difficulty IV"),
    ("Difficulty V", "难度 V", "Difficulty V"),
)

_HOTEL_LEVEL_OPTIONS = (
    ("Current Level", "当前关卡", "Current level"),
    ("Glory Years", "辉煌岁月层级", "Glory Years"),
    ("Whispers and Secrets", "窃语与秘辛层级", "Whispers and Secrets"),
    ("Modern Times", "摩登时代层级", "Modern Times"),
)

_HOTEL_TEAM_OPTIONS = (
    ("First Available", "第一组可用推荐", "First available"),
    ("Recommended 1", "推荐队伍 1", "Recommended 1"),
    ("Recommended 2", "推荐队伍 2", "Recommended 2"),
    ("Recommended 3", "推荐队伍 3", "Recommended 3"),
    ("Manual", "手动编队", "Manual"),
)

_HOTEL_REWARD_OPTIONS = (
    ("Double (x120)", "双倍领取（消耗 120 精力）", "Double (x120)"),
    ("Single (x60)", "单倍领取（消耗 60 精力）", "Single (x60)"),
    ("Decline (Free)", "放弃（不消耗精力）", "Decline (free)"),
)


TASK_SETTINGS: dict[str, dict] = {
    "AutoBattleTask": {
        "summary_zh": "在开启游戏内简化战斗与进攻辅助后，自动锁定目标并按住左键连击。",
        "summary_en": "With in-game simplified combat and offensive assistance enabled, auto-lock a target and hold left click to attack.",
        "fields": (
            _field(
                "Auto Lock", "自动锁定目标", "Auto-lock target", kind="bool",
                tip_zh="进入新战斗时自动锁定目标。",
                tip_en="Automatically locks a target when a new fight starts.",
            ),
            _field(
                "Lock Button", "锁定按键", "Lock button", kind="enum", options=_LOCK_BUTTON_OPTIONS,
                tip_zh="自动锁定时按下的鼠标按键。",
                tip_en="Mouse button used for automatic target locking.",
            ),
            _field(
                "Lock Threshold", "锁定识别阈值", "Lock match threshold",
                minimum=0.30, maximum=0.99,
                tip_zh="判定目标已经锁定的准星匹配阈值。",
                tip_en="Reticle match threshold for checking whether a target is locked.",
            ),
            _field(
                "Combat HUD Threshold", "战斗界面识别阈值", "Combat HUD threshold",
                minimum=0.30, maximum=0.99,
                tip_zh="识别战斗界面的图像匹配阈值。",
                tip_en="Image-match threshold for detecting the combat HUD.",
            ),
            _field(
                "HUD Loss Grace (s)", "战斗界面消失宽限（秒）", "Missing HUD grace (s)",
                minimum=0, maximum=10, step=0.05,
                tip_zh="战斗界面消失后，攻击按住状态继续保留的时长。",
                tip_en="How long an attack hold is kept after the combat HUD disappears.",
            ),
            _field(
                "Lock Session Gap (s)", "锁敌会话间隔（秒）", "Lock session gap (s)",
                minimum=0, maximum=60, step=0.5, decimals=1,
                tip_zh="没有战斗界面后，下一场战斗重新自动锁定的间隔时长。",
                tip_en="Delay without the combat HUD before auto-locking again in the next fight.",
            ),
        ),
        "note_zh": "自动锁定后按住左键连击；识别阈值等高级参数通常保持默认即可。",
        "note_en": "After locking, the task holds left click to attack. Advanced recognition values usually work best at their defaults.",
    },
    "AutoCardGameTask": {
        "summary_zh": "自动进行红藤卡牌战役：按当前手牌选择出牌与弃牌，通关并继续推进。",
        "summary_en": "Plays the Redvine card campaign automatically: choose plays and discards from your hand and advance through cleared stages.",
        "fields": (
            _field(
                "Claim Rewards", "领取红藤卡牌奖励", "Claim Redvine card rewards", kind="bool",
                tip_zh="自动领取红藤卡牌奖励。",
                tip_en="Automatically claims Redvine card rewards.",
            ),
            _field(
                "Use E_s Strategy", "使用 E_s 策略（实验性）", "Use E_s strategy (experimental)", kind="bool",
                tip_zh="启用上游 v1.0.21 的 E_s 配对推演、较高商店购买目标和可选知者出售；默认仍使用经典策略。",
                tip_en="Enables upstream's E_s paired rollouts, higher shop targets, and optional Knower selling; the classic strategy stays the default.",
            ),
            _field(
                "Allow Selling Knowers", "允许出售知者", "Allow selling Knowers", kind="bool",
                tip_zh="仅与 E_s 策略同时开启时生效；出售前逐次核对弹窗、退款与知者数量，无法确认时停止。",
                tip_en="Effective only with E_s; each sale rechecks the popup, refund, and Knower count and stops if unconfirmed.",
            ),
            _field(
                "Kurati Flush Strategy", "库拉蒂同花策略", "Kurati flush strategy", kind="bool",
                tip_zh="仅库拉蒂的月/羽牌组生效：优先按同族同花规划；其他角色忽略。",
                tip_en="Only for Kurati's moon/feather deck: prefer same-family flush planning; ignored for other characters.",
            ),
            _field(
                "Stop After One Character", "单角色通关后停止", "Stop after one cleared character", kind="bool",
                tip_zh="当前角色达到 3/3 后直接报告成功并停止，不再切换到下一角色。",
                tip_en="Report success and stop when the current character reaches 3/3 instead of advancing.",
            ),
            _CLAIM_LIMIT,
        ),
        "note_zh": "开启领奖且上限大于零时，每次消耗 5 行程。高级策略选项默认全部关闭，仅经离线测试。",
        "note_en": "Enable claiming and set a positive limit to spend 5 travel passes per claim. All advanced strategy options are off by default and tested offline only.",
    },
    "AutoCoffeeTask": {
        "summary_zh": "自动经营咖啡工坊，按所选模式完成营业、结算并领取奖励。",
        "summary_en": "Runs the Coffee Workshop automatically in the selected mode, settles sales, and claims rewards.",
        "fields": (
            _field(
                "Mode", "经营模式", "Shop mode", kind="enum", options=_COFFEE_MODE_OPTIONS,
                tip_zh="咖啡工坊的经营模式。",
                tip_en="Coffee Workshop operating mode.",
            ),
            _CLAIM_LIMIT,
        ),
        "note_zh": "启动后会实际营业，领奖次数上限为零时停在领奖前。",
        "note_en": "Running the shop consumes service opportunities. A zero claim limit stops before collecting rewards.",
    },
    "AutoHotelTask": {
        "summary_zh": "从大世界按 F2 打开待办事项，切到希尔伯特旅馆页签并点击旅馆卡片，在入口按 F 进入；按所选关卡、难度和推荐队伍登记入住，逐房间战斗并在最终住宿激励中按设置领取双倍、单倍或放弃，随后从结算页退出；也可在房间或战斗中途接管当前对局。",
        "summary_en": "Opens 待办事项 from the open-world HUD with F2, switches to the 希尔伯特旅馆 tab, clicks the hotel card, and presses F at the entrance; registers with the chosen level, difficulty, and recommended team, clears the rooms in simplified combat, claims the configured double, single, or declined final lodging reward, and exits from the settlement summary; it can also resume an active room or battle from the top-left HUD.",
        "fields": (
            _field(
                "Level", "旅馆关卡", "Hotel level", kind="enum",
                options=_HOTEL_LEVEL_OPTIONS,
                tip_zh="要进入的旅馆关卡；当前关卡沿用大厅默认显示的关卡，具体关卡会先返回大厅再选择。",
                tip_en="Hotel level to enter: Current Level uses whichever level the lobby opens, while a specific level returns to the lobby first.",
            ),
            _field(
                "Difficulty", "目标难度", "Target difficulty", kind="enum",
                options=_HOTEL_DIFFICULTY_OPTIONS,
                tip_zh="旅馆住宿时选择的目标难度：跟随当前、按已解锁层级计算，或固定选择难度 I–V。",
                tip_en="Difficulty tier for the stay: follow the current page, derive from unlocked tiers, or request a fixed tier I–V.",
            ),
            _field(
                "Tier Offset", "距最高难度档数", "Tiers below highest",
                kind="int", minimum=1, maximum=4, step=1, decimals=0,
                tip_zh="选择“最高难度低一档”时相对最高已解锁难度下调的档数。",
                tip_en="How many tiers below the highest unlocked difficulty to choose for One Below Highest.",
            ),
            _field(
                "Team", "推荐队伍", "Recommended team", kind="enum",
                options=_HOTEL_TEAM_OPTIONS,
                tip_zh="四槽全空时应用哪个推荐方案；手动编队会在空阵容时停止并提示自行编队。",
                tip_en="Recommended entry to apply when all four party slots are empty; Manual stops and asks you to set the party yourself.",
            ),
            _field(
                "Final Reward", "最终住宿激励", "Final lodging reward",
                kind="enum", options=_HOTEL_REWARD_OPTIONS,
                tip_zh="打完最终首领后的住宿激励选择：双倍领取（消耗 120 精力）、单倍领取（消耗 60 精力）或放弃（不消耗精力）。",
                tip_en="Final boss lodging bonus: Double costs 120 stamina, Single costs 60, or Decline for free.",
            ),
            _field(
                "Resume Current Run", "中途继续当前对局", "Resume current run",
                kind="bool",
                tip_zh="在房间或战斗中途启动时，按左上角 HUD 显示的关卡、难度和进度继续当前对局。",
                tip_en="Continue a room or battle already in progress using the level and difficulty shown in the top-left HUD.",
            ),
        ),
        "note_zh": "启动后会实际开战、在战后选卡时用数字键 2 选中间一张再按 F 确认（不点击卡面）、关闭奖励弹窗，并按「最终住宿激励」选择领取双倍、单倍或放弃，随后从结算页退出；不购买物品或体力、不重新挑战。只有四个队伍槽位都确认是空位且能看到「推荐搭档」时才会按推荐队伍设置应用方案；已有阵容、手动编队或无法确认时会停下。遇到特殊页面、关卡/难度不明、战斗失败或房号冲突时会停下并截图。可从大世界按 F2 打开待办事项，切到希尔伯特旅馆页签并点击旅馆卡片，在入口按 F 进入；也可在入口、大厅、登记页或房间、战斗中途启动；开启「中途继续当前对局」时按左上角 HUD 接管当前对局。",
        "note_en": "Starting the task really starts fights, selects the middle card with the number key 2 and confirms it with F whenever a post-battle selection appears (never clicking the card face), closes reward popups, claims the configured double, single, or declined final lodging reward, and exits from the settlement summary. It never buys items, buys stamina, or retries a failed battle. It applies the configured recommended team only when all four party slots are confirmed empty and 推荐搭档 is visible; it leaves the party unchanged and stops for an existing party, Manual, or an unconfirmed lineup. It stops and saves a screenshot on special pages, unclear level or difficulty, battle failure, or conflicting room numbers. From the open-world HUD, press F2 to open 待办事项, switch to the 希尔伯特旅馆 tab, click the hotel card, and press F at the entrance; it can also start at the entrance, lobby, registration page, room, or battle. With Resume Current Run enabled, adopt a run inside a room or battle from the top-left HUD.",
    },
    "AutoCollectCluesTask": {
        "summary_zh": "自动识别并点击画面中的线索，没有线索时按住 S 转动镜头继续寻找，最后结束观察。",
        "summary_en": "Clicks visible clues automatically, holds S to look around when none are visible, and finishes observation when done.",
        "fields": (
            _field(
                "Match Threshold", "线索识别阈值", "Clue match threshold", minimum=0, maximum=1,
                tip_zh="识别画面中线索图案的图像匹配阈值。",
                tip_en="Image-match threshold for detecting clue icons in the frame.",
            ),
            _field(
                "Click Cooldown (s)", "点击冷却（秒）", "Click cooldown (s)",
                minimum=0, maximum=60, step=0.1, decimals=1,
                tip_zh="两次自动点击之间的最短间隔时长。",
                tip_en="Minimum interval between automatic clicks.",
            ),
            _field(
                "Clue Click Interval (s)", "线索点击间隔（秒）", "Interval between clues (s)",
                minimum=0, maximum=60, step=0.1, decimals=1,
                tip_zh="点击不同线索之间的间隔时长。",
                tip_en="Interval between clicks on different clues.",
            ),
        ),
        "note_zh": "运行时会点击画面中的线索；请保持游戏在前台，不要同时操作键鼠。",
        "note_en": "This task clicks clues in the game frame. Keep the game in front and do not use the mouse or keyboard at the same time.",
    },
    "AutoDodgeTask": {
        "summary_zh": "出现闪避提示时自动按下闪避键，随后继续按住左键攻击。",
        "summary_en": "Presses the dodge key automatically when the dodge prompt appears, then resumes holding left click to attack.",
        "fields": (
            _field(
                "Dodge Key", "闪避按键", "Dodge key", kind="text",
                tip_zh="触发闪避时按下的按键。",
                tip_en="Key pressed to dodge.",
            ),
            _field(
                "Key Hold (s)", "按住时长（秒）", "Key hold (s)", minimum=0, maximum=1, step=0.01,
                tip_zh="每次按下闪避键后保持按住的时长。",
                tip_en="How long the dodge key is held each time it is pressed.",
            ),
            *_region_fields("「Shift + 闪避」提示", "“Shift + dodge” prompt"),
            _field(
                "Match Threshold", "闪避提示识别阈值", "Dodge prompt threshold",
                minimum=0.3, maximum=0.99,
                tip_zh="识别「Shift + 闪避」提示图标的图像匹配阈值。",
                tip_en="Image-match threshold for detecting the “Shift + dodge” prompt icon.",
            ),
            _field(
                "Press Cooldown (s)", "按键冷却（秒）", "Press cooldown (s)",
                minimum=0, maximum=10, step=0.1, decimals=1,
                tip_zh="两次自动按下闪避键之间的最短间隔时长。",
                tip_en="Minimum interval between automatic dodge-key presses.",
            ),
        ),
        "note_zh": "识别到闪避提示后自动按键；这是默认开启的常驻任务，不需要时请在任务列表关闭。",
        "note_en": "Presses the dodge key when the prompt appears. This is an always-on trigger enabled by default; switch it off in the task list when you do not need it.",
    },
    "DailyAssistanceTask": {
        "summary_zh": "实验功能。小月卡与地产派遣需先手动进入对应页面，活跃度奖励从大世界启动。",
        "summary_en": "Experimental. Open the monthly card or dispatch page manually, or check activity rewards from the world.",
        "fields": (
            _field(
                "Assistance Mode", "补领模式", "Action to perform", kind="enum",
                tip_zh="每次运行只处理所选的一个项目。",
                tip_en="The single action to perform during this run.",
                options=(
                    ("Off", "关闭", "Off"),
                    ("Monthly Card", "小月卡", "Monthly card"),
                    ("Estate Dispatch", "地产派遣", "Estate dispatch"),
                    ("Activity Rewards", "活跃度奖励", "Activity rewards"),
                ),
            ),
        ),
        "note_zh": "无法确认操作结果时，请手动检查。",
        "note_en": "Check the result manually if the receipt cannot be confirmed.",
    },
    "AutoEstateTask": {
        "summary_zh": "从主界面进入城市地产收益，核对并领取收益后返回主界面。",
        "summary_en": "Opens City Trends > Estate from the main screen, checks and claims the income, then returns to the main screen.",
        "fields": (
            _field(
                "Read Only (No Claim)", "只读模式（不领取奖励）", "Read-only mode (do not claim)", kind="bool",
                tip_zh="只预览地产收益而不领取奖励。",
                tip_en="Preview estate income without claiming rewards.",
            ),
            _field(
                "Accept One Extra Column", "接受多出一列的凭证", "Accept one extra receipt column", kind="bool",
                tip_zh="接受某一列余额比预览多 1 的领取凭证。",
                tip_en="Accept a claim receipt with one balance column 1 higher than the preview.",
            ),
            _field(
                "OCR Threshold", "文字识别阈值", "OCR threshold", minimum=0.01, maximum=1,
                tip_zh="识别地产文字和数字的 OCR 置信度阈值。",
                tip_en="OCR confidence threshold for estate text and numbers.",
            ),
            _field(
                "Navigation Timeout (s)", "进入页面超时（秒）", "Navigation timeout (s)",
                minimum=3, maximum=120, step=1, decimals=1,
                tip_zh="到达地产页面的等待超时时间。",
                tip_en="Timeout for reaching the estate page.",
            ),
            _field(
                "Step Timeout (s)", "单步超时（秒）", "Step timeout (s)",
                minimum=2, maximum=120, step=1, decimals=1,
                tip_zh="单步页面切换或等待领取凭证的超时时间。",
                tip_en="Timeout for a page transition or waiting for the claim receipt.",
            ),
            _field(
                "Loading Timeout (s)", "加载超时（秒）", "Loading timeout (s)",
                minimum=5, maximum=300, step=1, decimals=1,
                tip_zh="等待加载画面、过场动画或页面切换的超时时间。",
                tip_en="Timeout for loading screens, cutscenes, or page transitions.",
            ),
        ),
        "note_zh": "只读模式默认开启，只预览不领取；关闭只读后才会实际领取城市地产收益。",
        "note_en": "Read-only is on by default and only previews income. Turn it off to actually claim estate rewards.",
    },
    "AutoLoginTask": {
        "summary_zh": "检测到游戏登录界面时自动点击屏幕。",
        "summary_en": "Automatically clicks the screen when the game login screen is detected.",
        "fields": (
            _field(
                "Match Threshold", "登录界面识别阈值", "Login screen threshold", minimum=0, maximum=1,
                tip_zh="识别登录界面的图像匹配阈值。",
                tip_en="Image-match threshold for detecting the login screen.",
            ),
            _field(
                "Click Cooldown (s)", "点击冷却（秒）", "Click cooldown (s)", kind="int",
                minimum=0, maximum=60, step=1, decimals=0,
                tip_zh="两次自动点击之间的最短间隔时长。",
                tip_en="Minimum interval between automatic clicks.",
            ),
        ),
        "note_zh": "只在前台游戏窗口识别并点击登录按钮；游戏不在前台时不会操作。",
        "note_en": "Only recognizes and clicks the login button while the game is in the foreground. It does nothing when the game is in the background.",
    },
    "AutoRedeemCodeTask": {
        "summary_zh": "从游戏内打开兑换码界面，自动输入并提交在线、内置和自定义兑换码。",
        "summary_en": "Opens the in-game redemption dialog and submits online, built-in, and custom codes.",
        "fields": (
            _field(
                "Fetch Online Codes", "联网获取兑换码", "Fetch online codes", kind="bool",
                tip_zh="联网获取在线兑换码列表。",
                tip_en="Fetch the online redemption code list.",
            ),
            _field(
                "Custom Codes", "补充兑换码", "Custom codes", kind="text",
                tip_zh="在线和内置列表之外需要额外兑换的兑换码。",
                tip_en="Extra redemption codes to use in addition to the online and built-in lists.",
            ),
        ),
        "note_zh": "需要简体中文界面、16:9 前台游戏窗口并手动启动。只有游戏明确显示可识别的成功提示时才记为成功，其余结果会如实报告；奖励通过游戏内邮件发放。",
        "note_en": "Requires the Simplified Chinese UI, a 16:9 foreground game window, and a manual start. A result is successful only when the game shows a recognized success message; other outcomes are reported as-is. Rewards arrive by in-game mail.",
    },
    "AutoResolveTask": {
        "summary_zh": "出现化解提示时自动点击，随后继续按住左键攻击。",
        "summary_en": "Clicks automatically when the resolve prompt appears, then resumes holding left click to attack.",
        "fields": (
            *_region_fields("「右键 + 化解」提示", "“Right-click + resolve” prompt"),
            _field(
                "Match Threshold", "化解提示识别阈值", "Resolve prompt threshold",
                minimum=0.3, maximum=0.99,
                tip_zh="识别「右键 + 化解」提示图标的图像匹配阈值。",
                tip_en="Image-match threshold for detecting the “Right-click + resolve” prompt icon.",
            ),
            _field(
                "Click Cooldown (s)", "点击冷却（秒）", "Click cooldown (s)",
                minimum=0, maximum=10, step=0.1, decimals=1,
                tip_zh="两次自动右键化解之间的最短间隔时长。",
                tip_en="Minimum interval between automatic right-click resolve actions.",
            ),
        ),
        "note_zh": "识别到需要化解的战斗提示后，在该区域内自动点击。",
        "note_en": "Automatically clicks inside the search region when a combat prompt requiring a resolve action appears.",
    },
    "TaskProfileTask": {
        "summary_zh": "实验功能。按顺序运行已有任务，沿用各任务的领奖和消耗设置。",
        "summary_en": "Experimental. Runs tasks in order with their current reward and spending settings.",
        "fields": (
            _field(
                "Selected Profile", "选择方案", "Active plan", kind="enum",
                tip_zh="选择要执行或恢复的方案。",
                tip_en="The plan to start or resume.",
                options=(("A", "方案 A", "Plan A"), ("B", "方案 B", "Plan B")),
            ),
            _field(
                "Plan A", "方案 A 顺序", "Plan A sequence", kind="text",
                tip_zh="用英文逗号分隔方案 A 的任务名，如 estate,daily。",
                tip_en="Comma-separated task names for plan A, for example estate,daily.",
            ),
            _field(
                "Plan B", "方案 B 顺序", "Plan B sequence", kind="text",
                tip_zh="用英文逗号分隔方案 B 的任务名，如 training,redvine。",
                tip_en="Comma-separated task names for plan B, for example training,redvine.",
            ),
            _field(
                "Profile Action", "方案操作", "Run action", kind="enum",
                tip_zh="确认并跳过仅用于已手动核对结果的中断步骤。",
                tip_en="Confirm and skip only after manually checking the interrupted step.",
                options=(
                    ("Off", "关闭", "Off"), ("Start", "开始", "Start"), ("Resume", "继续", "Resume"),
                    ("Confirm and Skip", "确认并跳过", "Confirm and skip"),
                ),
            ),
            _field(
                "Profile Repeat", "方案重复次数", "Plan repeat count", kind="int",
                minimum=1, maximum=99, step=1, decimals=0,
                tip_zh="整个方案连续执行的次数。",
                tip_en="Number of times to run the whole plan.",
            ),
            _field(
                "Profile Interval (s)", "循环间隔（秒）", "Cycle interval (s)", kind="int",
                minimum=0, maximum=86400, step=1, decimals=0,
                tip_zh="两轮方案之间等待的秒数。",
                tip_en="Seconds to wait between completed plan cycles.",
            ),
            _field(
                "Profile Cooldown (s)", "步骤冷却（秒）", "Step cooldown (s)", kind="int",
                minimum=0, maximum=86400, step=1, decimals=0,
                tip_zh="同一轮内两个步骤之间等待的秒数。",
                tip_en="Seconds to wait between steps in one cycle.",
            ),
            _field(
                "Profile Weekdays", "执行日（1–7）", "Run weekdays (1–7)", kind="text",
                tip_zh="可填 1–7 表示周一至周日，用英文逗号分隔，留空表示每天。",
                tip_en="Optional comma-separated weekdays 1–7 (Monday–Sunday); empty runs every day.",
            ),
        ),
        "note_zh": "支持 estate、daily、training，redvine 或 coffee 只能放在最后。",
        "note_en": "Use estate, daily or training, optionally ending with redvine or coffee.",
    },
    "AutoSkipStoryTask": {
        "summary_zh": "自动推进剧情对话；开启「跳过剧情」后改为跳过已遇到的剧情。",
        "summary_en": "Advances story dialogue automatically; enable “Skip story” to skip scenes you encounter instead.",
        "fields": (
            _field(
                "Skip Story", "跳过剧情", "Skip story", kind="bool",
                tip_zh="跳过遇到的剧情。",
                tip_en="Skip story scenes encountered.",
            ),
            _field(
                "Match Threshold", "跳过按钮识别阈值", "Skip button threshold", minimum=0, maximum=1,
                tip_zh="识别跳过剧情按钮的图像匹配阈值。",
                tip_en="Image-match threshold for detecting the skip-story button.",
            ),
            _field(
                "Click Cooldown (s)", "点击冷却（秒）", "Click cooldown (s)",
                minimum=0, maximum=60, step=0.1, decimals=1,
                tip_zh="两次自动点击之间的最短间隔时长。",
                tip_en="Minimum interval between automatic clicks.",
            ),
        ),
        "note_zh": "默认只推进对话。开启「跳过剧情」后会确认没有奖励、支付或消耗风险文案的跳过提示，并跳过遇到的剧情。",
        "note_en": "By default this task only advances dialogue. With “Skip story” enabled it confirms skip prompts without reward, payment, or consumption warnings and skips scenes you encounter.",
    },
}

TRAINING_SUMMARY_ZH = "选择并挑战历练副本，通关后领取计划中的奖励；启动前需选好副本分类和具体副本。"
TRAINING_SUMMARY_EN = "Selects and clears a training dungeon, then claims its planned rewards. Choose a category and a specific dungeon before starting."


class CompactTaskSettings(QWidget):
    """A compact, directly editable view over a built-in task's config."""

    value_changed = Signal()

    def __init__(self, task, schema: dict, parent=None):
        super().__init__(parent)
        # QScrollArea enables the widget background; the kit QSS makes only
        # scrollContents transparent inside a scroll area, like ConfigForm.
        self.setObjectName("scrollContents")
        self._task = task
        self._schema = schema
        self.summary = schema["summary_zh"] if self._is_zh() else schema["summary_en"]
        self._loading = True
        self.is_empty = False
        self.config_widgets: list[QWidget] = []
        self.controls: dict[str, QWidget] = {}
        self._build_ui()
        self._loading = False
        self.update_config()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)
        form = QFormLayout()
        form.setContentsMargins(6, 8, 6, 8)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        root.addLayout(form)
        self.form_layout = form

        for spec in self._schema["fields"]:
            key = spec["key"]
            kind = spec["kind"]
            if kind == "bool":
                widget = QCheckBox(self._label(spec), self)
                widget.setObjectName(self._object_name(key))
                widget.setAccessibleName(self._label(spec))
                tip = self._help_text(spec)
                widget.toggled.connect(
                    lambda checked, key=key: self._commit(key, bool(checked))
                )
                row = QWidget(self)
                row.setObjectName(self._object_name(key) + "Row")
                row_layout = QHBoxLayout(row)
                row_layout.setContentsMargins(0, 0, 0, 0)
                row_layout.setSpacing(5)
                row_layout.addWidget(widget)
                cue = HelpCue(row)
                cue.setObjectName(self._object_name(key) + "Help")
                cue.setToolTip(tip)
                cue.setAccessibleName(tip)
                cue.setVisible(bool(tip))
                row_layout.addWidget(cue)
                row_layout.addStretch(1)
                cue.bind(row, widget)
                form.addRow(row)
            else:
                title = QLabel(self._label(spec), self)
                title.setObjectName(self._object_name(key) + "Label")
                tip = self._help_text(spec)
                if kind == "enum":
                    widget = ComboBox(parent=self)
                    for value, zh, en in spec["options"]:
                        widget.addItem(zh if self._is_zh() else en, value)
                    widget.currentIndexChanged.connect(
                        lambda _index, key=key, widget=widget: self._commit(
                            key, widget.currentData()
                        )
                    )
                elif kind == "text":
                    widget = QLineEdit(self)
                    widget.editingFinished.connect(
                        lambda key=key, widget=widget: self._commit_text(key, widget)
                    )
                else:
                    widget = NumberBox(
                        self._number(spec, spec["minimum"]),
                        spec["minimum"],
                        spec["maximum"],
                        spec["step"],
                        spec["decimals"],
                        self,
                    )
                    widget.valueChanged.connect(
                        lambda value, key=key, spec=spec: self._commit(
                            key, int(value) if spec["kind"] == "int" else float(value)
                        )
                    )
                widget.setObjectName(self._object_name(key))
                widget.setAccessibleName(self._label(spec))
                title_row = QWidget(self)
                title_row.setObjectName(self._object_name(key) + "LabelRow")
                title_layout = QHBoxLayout(title_row)
                title_layout.setContentsMargins(0, 0, 0, 0)
                title_layout.setSpacing(5)
                title_layout.addWidget(title)
                cue = HelpCue(title_row)
                cue.setObjectName(self._object_name(key) + "Help")
                cue.setToolTip(tip)
                cue.setAccessibleName(tip)
                cue.setVisible(bool(tip))
                title_layout.addWidget(cue)
                title_layout.addStretch(1)
                cue.bind(title_row, title, widget)
                title.setBuddy(widget)
                form.addRow(title_row, widget)
            self.controls[key] = widget

        note = self._schema["note_zh"] if self._is_zh() else self._schema["note_en"]
        self.note_label = Label(note, "secondary", self, word_wrap=True)
        self.note_label.setObjectName("compactTaskSettingsNote")
        root.addWidget(self.note_label)
        self.note_label.hide()
        if "Reward Claim Limit" in self.controls:
            self.pending_button = Button(parent=self)
            self.pending_button.setObjectName("activityPendingReview")
            self.pending_button.clicked.connect(self._review_claims)
            root.addWidget(self.pending_button)
        if type(self._task).__name__ == "TaskProfileTask":
            transfer = QWidget(self)
            transfer_layout = QHBoxLayout(transfer)
            transfer_layout.setContentsMargins(0, 0, 0, 0)
            self.export_button = Button(parent=self)
            self.export_button.setObjectName("profileExport")
            self.export_button.setText(_tr("导出方案…", "Export profiles…"))
            self.export_button.clicked.connect(self._export_profiles)
            self.import_button = Button(parent=self)
            self.import_button.setObjectName("profileImport")
            self.import_button.setText(_tr("导入方案…", "Import profiles…"))
            self.import_button.clicked.connect(self._import_profiles)
            transfer_layout.addWidget(self.export_button)
            transfer_layout.addWidget(self.import_button)
            root.addWidget(transfer)
        root.addStretch(1)

    def _refresh_claims(self):
        from src.pending_charges import default_ledger

        snapshot = default_ledger().snapshot()
        if snapshot.corrupt:
            text = _tr("待核文件异常，领奖已暂停", "Claim ledger unreadable — claims paused")
        elif snapshot.pending:
            count = len(snapshot.pending)
            text = _tr(f"核对待核记录（{count}）", f"Review pending records ({count})")
        else:
            text = _tr("查看领奖与归档记录", "Review claim history")
        self.pending_button.setText(text)
        self.pending_button.setAccessibleName(text)

    def _review_claims(self):
        from src.pending_review_ui import open_pending_review

        open_pending_review(self)
        self._refresh_claims()

    def _export_profiles(self):
        path, _ = QFileDialog.getSaveFileName(
            self, _tr("导出任务方案", "Export task profiles"), "ok-spa-profiles.json",
            "JSON (*.json)")
        if not path:
            return
        try:
            text = self._task.export_profiles_text()
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(text)
        except Exception as exc:
            QMessageBox.warning(self, _tr("导出失败", "Export failed"), str(exc))

    def _import_profiles(self):
        path, _ = QFileDialog.getOpenFileName(
            self, _tr("导入任务方案", "Import task profiles"), "",
            "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as stream:
                text = stream.read()
            self._task.apply_import(text)
        except Exception as exc:
            QMessageBox.warning(self, _tr("导入失败", "Import failed"), str(exc))
            return
        self.update_config()
        self.value_changed.emit()

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, "pending_button"):
            self._refresh_claims()

    @staticmethod
    def _object_name(key: str) -> str:
        return "taskSetting_" + "".join(char.lower() if char.isalnum() else "_" for char in key)

    @staticmethod
    def _is_zh() -> bool:
        return _tr("", "en") == ""

    def _label(self, spec: dict) -> str:
        return spec["zh"] if self._is_zh() else spec["en"]

    def _help_text(self, spec: dict) -> str:
        return spec["tip_zh"] if self._is_zh() else spec["tip_en"]

    @staticmethod
    def _number(spec: dict, value) -> int | float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            number = spec["minimum"]
        if spec["kind"] == "int":
            return int(round(number))
        return number

    def _config_value(self, key: str, fallback=None):
        config = getattr(self._task, "config", {}) or {}
        if key in config:
            return config[key]
        defaults = getattr(self._task, "default_config", {}) or {}
        return defaults.get(key, fallback)

    def update_config(self) -> None:
        """Reload all controls from the task config after a Reset."""
        if hasattr(self, "pending_button"):
            self._refresh_claims()
        was_loading = self._loading
        self._loading = True
        try:
            for spec in self._schema["fields"]:
                key = spec["key"]
                widget = self.controls[key]
                value = self._config_value(key)
                blocker = QSignalBlocker(widget)
                try:
                    if spec["kind"] == "bool":
                        widget.setChecked(bool(value))
                    elif spec["kind"] == "enum":
                        index = widget.findData(value)
                        if index < 0:
                            widget.addItem(str(value), value)
                            index = widget.count() - 1
                        widget.setCurrentIndex(index)
                    elif spec["kind"] == "text":
                        widget.setText("" if value is None else str(value))
                    else:
                        widget.setValue(self._number(spec, value))
                finally:
                    del blocker
        finally:
            self._loading = was_loading

    def _commit(self, key: str, value) -> None:
        if self._loading:
            return
        config = self._task.config
        if key in config and config[key] == value:
            return
        config[key] = value
        self.value_changed.emit()

    def _commit_text(self, key: str, widget: QLineEdit) -> None:
        if self._loading:
            return
        candidate = widget.text().strip()
        validator = getattr(self._task, "validate_config", None)
        if not candidate or (callable(validator) and validator(key, candidate)):
            blocker = QSignalBlocker(widget)
            try:
                current = self._config_value(key, "")
                widget.setText("" if current is None else str(current))
            finally:
                del blocker
            return
        self._commit(key, candidate)


class TrainingTaskSettings(QWidget):
    """Adapter around the same compact training control used by Daily Tasks."""

    value_changed = Signal()

    def __init__(self, task, parent=None):
        super().__init__(parent)
        self.setObjectName("scrollContents")
        self._task = task
        self.summary = TRAINING_SUMMARY_ZH if _tr("", "en") == "" else TRAINING_SUMMARY_EN
        self.is_empty = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.options = DailyTrainingOptions(task.config, self)
        self.options.set_editing_enabled(True)
        self.options.value_changed.connect(self.value_changed.emit)
        layout.addWidget(self.options)
        layout.addStretch(1)
        self.config_widgets = [self.options]

    def update_config(self) -> None:
        self.options.set_config(self._task.config)


def create_task_settings_panel(task, parent=None) -> QWidget | None:
    """Return a focused editor for a known built-in task, or None to keep ConfigForm."""
    if task is None:
        return None
    class_name = type(task).__name__
    if class_name == "AutoTrainingTask":
        return TrainingTaskSettings(task, parent)
    schema = TASK_SETTINGS.get(class_name)
    if schema is None:
        return None
    return CompactTaskSettings(task, schema, parent)
