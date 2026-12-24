"""Two-level training dungeon picker shared by Daily and Auto Training.

ok-script natively supports a parent drop-down whose selected value reveals
child rows through ``config_type[parent]['sub_configs']``.  The parent picks
the game's training category, follows the current training goal, or stays at
``NOT_SELECTED``; only the matching child row is shown.  For a normal
category the child value is the dungeon the runner selects in the game's own
training list.  For ``FOLLOW_GOAL`` the child row optionally narrows the run
to one of the material categories shown on the training-goal overview page,
and the runner reads that page to find which stamina-consuming dungeons
currently supply it.  When no material is specified, or the specified one
cannot be recognized on the page, the runner farms every stamina-consuming
dungeon it can read there.
``NOT_SELECTED`` is the default and refuses to run so the user always makes
an explicit choice.

The child config keys are the Simplified Chinese category names because they
are also the labels shown above each dungeon drop-down.  Dungeon values stay
Chinese for the same reason: they are OCR targets on the Simplified Chinese
game UI.  Weekly ``重案回顾`` dungeons use a separate party flow: they always
claim the single 60-stamina reward with the current team and stop when this
week's reward count is used up.
"""
from src.training_reader import TRAINING_DUNGEON_OPTIONS, TRAINING_GROUPS

TRAINING_DUNGEON_CATEGORY = "Training Dungeon Category"
CHOOSE = "请选择副本"
NOT_SELECTED = "暂未选择"
FOLLOW_GOAL = "跟随培养目标刷取"
GOAL_CHOOSE = "请选择培养目标分类"
# Material categories listed on the training-goal overview page (templates
# 38/39), in the order the game shows them.
GOAL_MATERIALS = ("通用材料", "阅历材料", "手法钻研材料")


# Short zh/en popup annotations for the category, dungeon and goal-material
# choices.  Values stay the game's own Simplified Chinese names; the note says
# what the player gets in familiar terms (EXP, coins, gear, skills...).
TRAINING_OPTION_NOTES = {
    NOT_SELECTED: ("不运行", "Does not run"),
    "日常筹备": ("经验、武器素材、钱币", "EXP, weapon & coin materials"),
    "潜质探索": ("角色潜质突破材料", "Character breakthrough materials"),
    "行装整顿": ("行装（装备）", "Gear (equipment)"),
    "手法积累": ("技能升级材料", "Skill upgrade materials"),
    FOLLOW_GOAL: ("按培养目标页自动刷取", "Auto-farm from training goals"),
    "重案回顾": ("手法钻研核心材料（周本）", "Core technique materials (weekly)"),
    "永恒与瞬息": ("瓶中小人胚胎（核心技能材料）", "Homunculus Embryo (core skill material)"),
    "告别与焚毁": ("不灭的淬火链剑（核心技能材料）", "Ever-Tempered Chain Sword (core skill material)"),
    "实战锻炼": ("角色经验书", "Character EXP books"),
    "动机分析": ("动机（武器）升级素材", "Motive (weapon) upgrade materials"),
    "资金筹集": ("钱币（盎司）", "Coins (ounces)"),
    "燃烧实验": ("燃烧属性突破原液", "Burn breakthrough serum"),
    "凝结实验": ("凝结属性突破原液", "Condense breakthrough serum"),
    "电激实验": ("电激属性突破原液", "Electric breakthrough serum"),
    "重力实验": ("重力属性突破原液", "Gravity breakthrough serum"),
    "辐射实验": ("辐射属性突破原液", "Radiation breakthrough serum"),
    "纯化实验": ("纯化属性突破原液", "Purify breakthrough serum"),
    "腐化实验": ("腐化属性突破原液", "Decay breakthrough serum"),
    "狼王的狩猎": ("城市的螺丝、火与烬", "Cogs of the City, Embers and Flame"),
    "督察的管制": ("嗨，方块杰克、狩猎与被猎", "Hey Jack, Hunter and the Hunted"),
    "乱党的骚动": ("服务与保护、精英主义", "To Serve and Protect, Elitism"),
    "滚石的炮火": ("天授君权、生命伪像", "Queen's Divine Right, Illusion of Life"),
    "英雄的道路": ("英雄手法素材（技能升级）", "Hero technique materials"),
    "护卫的刚韧": ("护卫手法素材（技能升级）", "Guard technique materials"),
    "凶手的执意": ("凶手手法素材（技能升级）", "Killer technique materials"),
    "亡者的谕示": ("亡者手法素材（技能升级）", "Oracle technique materials"),
    "救星的援手": ("救星手法素材（技能升级）", "Savior technique materials"),
    "证人的裁决": ("证人手法素材（技能升级）", "Witness technique materials"),
    "通用材料": ("通用养成材料（钱币等）", "General materials (coins, etc.)"),
    "阅历材料": ("角色经验材料", "Character EXP materials"),
    "手法钻研材料": ("技能升级材料", "Skill upgrade materials"),
}


def option_note(value):
    """Localized (zh, en) popup annotation for one training option, or None."""
    return TRAINING_OPTION_NOTES.get(value)

TRAINING_MODE_UNTIL_EMPTY = "Until Stamina Runs Out"
TRAINING_MODE_FIXED = "Fixed Number of Runs"
TRAINING_MODES = (TRAINING_MODE_UNTIL_EMPTY, TRAINING_MODE_FIXED)
TRAINING_CLAIM_MULTIPLIERS = ("Auto", "1x", "2x")
TRAINING_RUNS_DEFAULT = 3
TRAINING_RUNS_MIN = 1
TRAINING_RUNS_MAX = 99
TRAINING_COMBAT_TIMEOUT_DEFAULT = 300.0
TRAINING_COMBAT_TIMEOUT_MIN = 30
TRAINING_COMBAT_TIMEOUT_MAX = 900
TRAINING_RESERVED_STAMINA = "Training Reserved Stamina"
TRAINING_RESERVED_STAMINA_DEFAULT = 0
TRAINING_RESERVED_STAMINA_MIN = 0
TRAINING_RESERVED_STAMINA_MAX = 240
TRAINING_DEFAULTS = {
    "Training Mode": TRAINING_MODE_UNTIL_EMPTY,
    "Training Runs": TRAINING_RUNS_DEFAULT,
    "Training Claim Multiplier": "Auto",
    TRAINING_RESERVED_STAMINA: TRAINING_RESERVED_STAMINA_DEFAULT,
    "Training Combat Timeout (s)": TRAINING_COMBAT_TIMEOUT_DEFAULT,
}

# Every category is selectable; ``重案回顾`` goes through its own party page and
# single-option claim dialog inside the same runner.
SUPPORTED_CATEGORIES = tuple(
    group for group, names in TRAINING_GROUPS.items()
    if names and all(name in TRAINING_DUNGEON_OPTIONS for name in names)
)
# Older settings pages and the daily overview import this name for every
# selectable category; every listed category is runnable now.
PICKER_CATEGORIES = SUPPORTED_CATEGORIES
TRAINING_DUNGEON_CATEGORIES = (NOT_SELECTED,) + SUPPORTED_CATEGORIES + (FOLLOW_GOAL,)
# The parent row first, then every child row that can appear beneath it.
SELECTION_KEYS = (TRAINING_DUNGEON_CATEGORY, FOLLOW_GOAL) + SUPPORTED_CATEGORIES

CATEGORY_HELP = (
    "暂未选择 does not run. Pick a category to show that category's dungeon list below, "
    "then pick the dungeon to clear automatically. The task opens the training list from "
    "the main menu and selects the matching category tab and dungeon card itself. Weekly "
    "重案回顾 dungeons are entered through the party page with the current setup and always "
    "claim the single 60-stamina reward; it never buys stamina or changes your team."
)
DUNGEON_HELP = (
    "Choose the dungeon to clear automatically in this category. The task selects this "
    "card in the game's training list and takes the highest unlocked difficulty. Use "
    "Training Mode below to run until stamina is insufficient or for a fixed number of "
    "completed runs, and Training Claim Multiplier to choose single or doubled rewards. "
    "Weekly 重案回顾 dungeons always claim the single 60-stamina reward, ignore the "
    "multiplier setting, fight with the current team, and stop when this week's reward "
    "count is used up. It never buys stamina or changes your team."
)
GOAL_HELP = (
    "跟随培养目标刷取 reads the training-goal overview page from the top and runs "
    "every stamina-consuming dungeon it finds there, rotating through them in page "
    "order. Choose a material category (通用材料, 阅历材料 or 手法钻研材料) to farm "
    "only that category; if its header cannot be recognized, the other material "
    "categories found on the page are farmed instead. Keep 请选择培养目标分类 to "
    "use every stamina-consuming task on the page. Cards without a stamina cost "
    "are skipped, and the task stops without spending stamina when the page "
    "cannot be read, no paid task exists, or a stamina-consuming task is not "
    "supported."
)


def dungeons_in(group):
    """Return the supported dungeons of one training category, in game order."""
    return tuple(name for name in TRAINING_GROUPS[group]
                 if name in TRAINING_DUNGEON_OPTIONS)


def configure(task):
    """Install the category -> dungeon rows on an ok-script task instance."""
    task.default_config[TRAINING_DUNGEON_CATEGORY] = NOT_SELECTED
    task.config_type[TRAINING_DUNGEON_CATEGORY] = {
        "type": "drop_down",
        "options": list(TRAINING_DUNGEON_CATEGORIES),
        "sub_configs": {
            FOLLOW_GOAL: [FOLLOW_GOAL],
            **{group: [group] for group in SUPPORTED_CATEGORIES},
        },
    }
    task.config_description[TRAINING_DUNGEON_CATEGORY] = CATEGORY_HELP
    task.default_config[FOLLOW_GOAL] = GOAL_CHOOSE
    task.config_type[FOLLOW_GOAL] = {
        "type": "drop_down",
        "options": [GOAL_CHOOSE, *GOAL_MATERIALS],
    }
    task.config_description[FOLLOW_GOAL] = GOAL_HELP
    for group in SUPPORTED_CATEGORIES:
        task.default_config[group] = CHOOSE
        task.config_type[group] = {
            "type": "drop_down",
            "options": [CHOOSE, *dungeons_in(group)],
        }
        task.config_description[group] = DUNGEON_HELP


def goal_material(config):
    """Return the chosen training-goal material category, or None.

    None also covers follow-goal mode with no material specified (the default
    「请选择培养目标分类」): every stamina-consuming task on the page is used.
    """
    if config.get(TRAINING_DUNGEON_CATEGORY, NOT_SELECTED) != FOLLOW_GOAL:
        return None
    value = config.get(FOLLOW_GOAL)
    if isinstance(value, str) and value in GOAL_MATERIALS:
        return value
    return None


def selection(config):
    """Return ``("dungeon", name)``, ``("goal", material)`` or None.

    ``None`` means nothing runnable is selected yet.  Follow-goal mode always
    yields a selection; ``material`` is None when the user did not narrow the
    run to one material category (请选择培养目标分类).
    """
    category = config.get(TRAINING_DUNGEON_CATEGORY, NOT_SELECTED)
    if category == FOLLOW_GOAL:
        return ("goal", goal_material(config))
    dungeon = selected(config)
    return ("dungeon", dungeon) if dungeon else None


def selected(config):
    """Return the chosen dungeon, or None when nothing is selected yet.

    Only the active category row is read.  A missing or unrecognised value is
    never replaced with a different dungeon, so callers must refuse to run
    instead of silently falling back to a game-side selection.
    """
    category = config.get(TRAINING_DUNGEON_CATEGORY, NOT_SELECTED)
    if category == NOT_SELECTED or category == FOLLOW_GOAL:
        return None
    if not isinstance(category, str) or category not in SUPPORTED_CATEGORIES:
        return None
    value = config.get(category)
    if isinstance(value, str) and value in dungeons_in(category):
        return value
    return None


def validation_error(key, value):
    """Return an error message for an invalid picker value, else None."""
    if key == TRAINING_DUNGEON_CATEGORY:
        if value not in TRAINING_DUNGEON_CATEGORIES:
            return ("Training Dungeon Category must be 暂未选择, 跟随培养目标刷取 or a "
                    "supported dungeon category.")
        return None
    if key == FOLLOW_GOAL:
        if value not in (GOAL_CHOOSE, *GOAL_MATERIALS):
            return ("Training goal material must be 请选择培养目标分类 or one of the "
                    "training goal's material categories.")
        return None
    if key in SUPPORTED_CATEGORIES:
        if value not in (CHOOSE, *dungeons_in(key)):
            return "Training dungeon must be 请选择副本 or a dungeon from its category."
        return None
    return None
