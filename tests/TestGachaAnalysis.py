import unittest
from datetime import datetime

from src import gacha_analysis as ga


def row(pool="2001", level=0, at="2026-12-01 10:00:00", name=None, **extra):
    return {"pool_id": pool, "level": level, "time": at, "name": name or f"物品{level}", **extra}


class GachaAnalysisTest(unittest.TestCase):
    def test_time_parsing_normalises_to_beijing_time(self):
        self.assertEqual(ga.normalise_time("2026-12-01T02:00:00Z"), "2026-12-01 10:00:00")
        self.assertEqual(ga.normalise_time("2026/12/01 10:00"), "2026-12-01 10:00:00")
        stamp = datetime(2026, 12, 1, 10, 0, tzinfo=ga.CST).timestamp()
        self.assertEqual(ga.normalise_time(int(stamp * 1000)), "2026-12-01 10:00:00")
        for bad in ("", "昨天", None, [], True):
            with self.subTest(bad=bad), self.assertRaises(ga.GachaFormatError):
                ga.parse_time(bad)

    def test_official_levels_and_order_round_trip(self):
        rows = [
            row(level=4, at="2026-12-01 10:00:02", name="UP五星"),
            row(level=3, at="2026-12-01 10:00:01", name="常驻五星"),
            row(level=2, at="2026-12-01 10:00:01", name="UP四星"),
            row(level=1, at="2026-12-01 10:00:00", name="四星"),
            row(level=0, at="2026-12-01 10:00:00", name="三星"),
        ]
        records = ga.normalise_records("10001", rows)
        # Same-second rows keep their source order; timestamps alone order the
        # two groups here, while the official feed normally arrives newest-first.
        self.assertEqual([item["name"] for item in records], ["四星", "三星", "常驻五星", "UP四星", "UP五星"])
        self.assertEqual([item["rarity"] for item in records], [4, 3, 5, 4, 5])
        self.assertEqual([item["is_up"] for item in records], [False, False, False, True, True])
        self.assertEqual(len({item["id"] for item in records}), 5)
        self.assertEqual([item["seen_order"] for item in records], list(range(5)))
        self.assertTrue(all(len(item["id"]) == 20 for item in records))

    def test_duplicate_pulls_keep_ids_when_later_records_arrive(self):
        same = row(level=0, at="2026-12-01 10:00:00", name="同秒三星")
        later = row(level=0, at="2026-12-01 10:00:01", name="后一条")
        before = ga.normalise_records("10001", [same, later])
        after = ga.normalise_records("10001", [same, dict(same), later])
        self.assertEqual(before[0]["id"], after[0]["id"])
        self.assertEqual(before[1]["id"], after[2]["id"])
        self.assertNotEqual(after[0]["id"], after[1]["id"])
        merged, inserted = ga.merge_records(before, after)
        self.assertEqual(inserted, 1)
        self.assertEqual(len(merged), 3)
        self.assertEqual(ga.merge_records(merged, after), (merged, 0))

    def test_up_pity_only_resets_on_up_five_star(self):
        rows = [
            row(level=2, name="UP四星"),
            row(level=1, name="四星"),
            row(level=3, name="常驻五星"),
            row(level=1, name="四星"),
            row(level=4, name="UP五星"),
            row(level=0, name="三星"),
        ]
        for index, item in enumerate(rows):
            item["time"] = f"2026-12-01 10:00:{index:02d}"
        records = ga.normalise_records("10001", rows)
        summary = ga.summarise(records)
        pool = summary["pools"][0]
        self.assertEqual((pool["pulls"], pool["five_stars"], pool["up_five_stars"], pool["off_five_stars"]), (6, 2, 1, 1))
        self.assertEqual((pool["four_stars"], pool["current_pity"], pool["status"]), (3, 1, "ok"))
        self.assertEqual(pool["average_five_stars"], 2.5)
        events = summary["five_star_events"]
        self.assertEqual([item["name"] for item in events], ["UP五星", "常驻五星"])
        self.assertEqual((events[0]["five_pity"], events[0]["up_pity"], events[0]["is_up"]), (2, 5, True))
        self.assertEqual((events[1]["five_pity"], events[1]["up_pity"], events[1]["is_up"]), (3, 3, False))
        self.assertEqual((summary["limited_up"], summary["limited_off"], summary["limited_up_rate"]), (1, 1, 0.5))
        self.assertEqual((summary["average_five_stars"], summary["all_pulls_per_five"]), (2.5, 3.0))
        self.assertEqual(summary["average_up_five_stars"], 5.0)

    def test_missing_up_anchor_is_a_lower_bound(self):
        records = ga.normalise_records("10001", [row(pool="2001", level=3, name="常驻五星")])
        pool = ga.summarise(records)["pools"][0]
        self.assertEqual(pool["five_stars"], 1)
        self.assertEqual(pool["up_five_stars"], 0)
        self.assertEqual(pool["current_pity"], 1)
        self.assertEqual(pool["status"], "lower_bound")
        self.assertFalse(pool["pity_anchor"])
        self.assertIsNotNone(pool["average_five_stars"])

    def test_fixed_pool_rejects_up_records(self):
        for item in (
            row(pool="1001", level=2, name="不应出现"),
            row(pool="1001", rarity=4, is_up=True, name="不应出现"),
        ):
            with self.subTest(item=item), self.assertRaises(ga.GachaFormatError):
                ga.normalise_records("10001", [item])
        # A standard five star is valid in a fixed pool but is never called limited.
        summary = ga.summarise(ga.normalise_records("10001", [row(pool="1001", level=3)]))
        self.assertEqual((summary["limited_up"], summary["limited_off"]), (0, 0))
        self.assertFalse(summary["pools"][0]["has_up"])

    def test_debut_pool_limit_and_contradictory_history(self):
        rows = [row(pool="4001", at=f"2026-12-01 10:{index // 60:02d}:{index % 60:02d}") for index in range(50)]
        pool = ga.summarise(ga.normalise_records("10001", rows))["pools"][0]
        self.assertEqual(pool["pulls"], 50)
        self.assertEqual(pool["current_pity"], 50)
        self.assertEqual(pool["status"], "invalid")
        self.assertIsNone(pool["average_five_stars"])
        # Reaching 50 total pulls keeps the banner milestone even when the
        # current five-star pity is small, as long as history is consistent.
        rows = [row(pool="4001", at=f"2026-12-01 10:{index // 60:02d}:{index % 60:02d}") for index in range(49)]
        rows.append(row(pool="4001", level=3, at="2026-12-01 10:00:49", name="第五十抽五星"))
        summary = ga.summarise(ga.normalise_records("10001", rows))
        self.assertEqual((summary["pools"][0]["status"], summary["pools"][0]["current_pity"]), ("debut_limit", 0))
        self.assertFalse(summary["five_star_events"][0]["limited"])
        rows = [row(pool="4001", at=f"2026-12-01 10:{index // 60:02d}:{index % 60:02d}") for index in range(50)]
        rows[40] = row(pool="4001", level=3, at=rows[40]["time"], name="中途五星")
        pool = ga.summarise(ga.normalise_records("10001", rows))["pools"][0]
        self.assertEqual((pool["status"], pool["current_pity"], pool["five_stars"]), ("debut_limit", 9, 1))

    def test_hard_pity_contradiction_is_flagged_not_displayed_as_fact(self):
        rows = [row(pool="1001", name=f"三星{index}", at=f"2026-12-01 10:{index // 60:02d}:{index % 60:02d}") for index in range(81)]
        pool = ga.summarise(ga.normalise_records("10001", rows))["pools"][0]
        self.assertEqual(pool["current_pity"], 81)
        self.assertEqual(pool["status"], "invalid")
        self.assertEqual(pool["five_stars"], 0)

    def test_hard_pity_boundary_requires_the_right_kind_of_reset(self):
        def timed(rows):
            for index, item in enumerate(rows):
                item["time"] = f"2026-12-01 10:{index // 60:02d}:{index % 60:02d}"
            return ga.summarise(ga.normalise_records("10001", rows))["pools"][0]

        # Fixed pool: a five star on pull 80 legally resets the any-pity.
        pool = timed([row(pool="1001", name=f"三星{index}") for index in range(79)]
                     + [row(pool="1001", level=3, name="第八十抽五星")])
        self.assertEqual((pool["status"], pool["current_pity"], pool["five_stars"]), ("ok", 0, 1))
        self.assertEqual(pool["average_five_stars"], 80.0)
        pool = timed([row(pool="1001", name=f"三星{index}") for index in range(80)])
        self.assertEqual((pool["status"], pool["current_pity"]), ("invalid", 80))

        # Limited character pool: only an UP five star resets, so an off-banner
        # five star on the UP boundary is still contradictory history.
        lead = [row(pool="2001", name=f"三星{index}") for index in range(99)]
        pool = timed(lead + [row(pool="2001", level=4, name="第一百抽UP")])
        self.assertEqual((pool["status"], pool["current_pity"]), ("ok", 0))
        self.assertEqual(pool["average_five_stars"], 100.0)
        pool = timed(lead + [row(pool="2001", level=3, name="第一百抽常驻")])
        self.assertEqual((pool["status"], pool["current_pity"]), ("invalid", 100))
        self.assertEqual(pool["average_five_stars"], 100.0)
        pool = timed([row(pool="2001", name=f"三星{index}") for index in range(100)])
        self.assertEqual((pool["status"], pool["current_pity"]), ("invalid", 100))

    def test_unknown_pool_is_kept_but_excluded_from_limited_rate(self):
        records = ga.normalise_records("10001", [row(pool="9001", level=4, name="未知池五星")])
        summary = ga.summarise(records)
        pool = summary["pools"][0]
        self.assertEqual((pool["pool_id"], pool["kind"], pool["has_up"], pool["hard_pity"]), ("9001", "unknown", False, None))
        self.assertEqual((summary["limited_up"], summary["limited_off"]), (0, 0))
        self.assertIsNone(summary["limited_up_rate"])
        self.assertFalse(summary["five_star_events"][0]["limited"])

    def test_summary_aggregates_only_known_limited_pools(self):
        rows = [
            row(pool="2001", level=3, at="2026-12-01 10:00:01", name="剧目常驻"),
            row(pool="2001", level=4, at="2026-12-01 10:00:02", name="剧目UP"),
            row(pool="3001", level=3, at="2026-12-01 10:00:03", name="独白常驻"),
            row(pool="1001", level=3, at="2026-12-01 10:00:04", name="固定常驻"),
            row(pool="4001", level=0, at="2026-12-01 10:00:05", name="首演三星"),
        ]
        summary = ga.summarise(ga.normalise_records("10001", rows))
        self.assertEqual((summary["total_pulls"], summary["five_stars"]), (5, 4))
        self.assertEqual((summary["limited_up"], summary["limited_off"], summary["limited_up_rate"]), (1, 2, 1 / 3))
        self.assertEqual(summary["average_five_stars"], 1.0)
        self.assertEqual(summary["average_up_five_stars"], 2.0)
        self.assertEqual(summary["all_pulls_per_five"], 1.25)
        self.assertEqual([pool["pool_id"] for pool in summary["pools"]], ["2001", "1001", "3001", "4001"])
        self.assertEqual(summary["pools"][-1]["status"], "lower_bound")
        self.assertEqual([event["name"] for event in summary["five_star_events"]],
                         ["固定常驻", "独白常驻", "剧目UP", "剧目常驻"])

    def test_average_up_counts_only_completed_windows_in_up_pools(self):
        rows = []
        # 剧目：第 10 抽出了 UP，之后又垫了 5 抽，未结算的垫抽不进入平均。
        rows.extend(row(pool="2001", name=f"剧目垫抽{index}") for index in range(9))
        rows.append(row(pool="2001", level=4, name="剧目UP"))
        rows.extend(row(pool="2001", name=f"剧目新垫抽{index}") for index in range(5))
        # 常驻池的五星再多，也不影响限定池的平均 UP。
        rows.append(row(pool="1001", level=3, name="常驻五星"))
        rows.extend(row(pool="1001", name=f"常驻垫抽{index}") for index in range(20))
        # 独白：第 1 抽歪了，第 20 抽 UP；随后又歪在第 21 抽，第 40 抽 UP。
        rows.append(row(pool="3001", level=3, name="独白常驻一"))
        rows.extend(row(pool="3001", name=f"独白垫抽A{index}") for index in range(18))
        rows.append(row(pool="3001", level=4, name="独白UP一"))
        rows.append(row(pool="3001", level=3, name="独白常驻二"))
        rows.extend(row(pool="3001", name=f"独白垫抽B{index}") for index in range(18))
        rows.append(row(pool="3001", level=4, name="独白UP二"))
        rows.extend(row(pool="3001", name=f"独白新垫抽{index}") for index in range(5))
        for index, item in enumerate(rows):
            item["time"] = f"2026-12-01 10:{index // 60:02d}:{index % 60:02d}"
        records = ga.normalise_records("10001", rows)
        summary = ga.summarise(records)
        pools = {pool["pool_id"]: pool for pool in summary["pools"]}
        self.assertEqual((pools["2001"]["average_up_five_stars"], pools["2001"]["up_five_stars"]), (10.0, 1))
        self.assertEqual((pools["3001"]["average_up_five_stars"], pools["3001"]["up_five_stars"]), (20.0, 2))
        self.assertIsNone(pools["1001"]["average_up_five_stars"])
        # 仅三个限定 UP：10 + 40 抽，平均 50 / 3；未完成垫抽、常驻池与首演池均不混入。
        self.assertAlmostEqual(summary["average_up_five_stars"], 50 / 3)
        self.assertEqual(summary["limited_up"], 3)

    def test_import_rejects_explicit_empty_record_lists(self):
        good = {"name": "物品", "rank_type": 5, "is_up": False,
                "time": "2026-12-01 10:00:00", "gacha_type": "1001"}
        bad_payloads = [
            {"list": []},
            {"records": []},
            {"list": [], "records": [good]},
            {"records": [], "list": [good]},
            {"silverpalace": [{"uid": "10001", "list": []}], "list": [good]},
            {"silverpalace": [{"uid": None, "records": []}]},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload), self.assertRaises(ga.GachaFormatError):
                ga.parse_import(payload, "10001")
        # 缺少记录容器、格式完全不对的载荷也不能被当作“成功导入零条”。
        for payload in ({}, {"info": {"uid": "10001"}}, {"list": "bad"}):
            with self.subTest(payload=payload), self.assertRaises(ga.GachaFormatError):
                ga.parse_import(payload, "10001")

    def test_record_count_and_field_limits(self):
        max_uid = "x" * ga.MAX_UID_LENGTH
        self.assertEqual(len(ga.normalise_records(max_uid, [row()])), 1)
        with self.assertRaises(ga.GachaFormatError):
            ga.normalise_records("x" * (ga.MAX_UID_LENGTH + 1), [row()])
        cases = [
            [row(name="名" * (ga.MAX_NAME_LENGTH + 1))],
            [row(item_type="类" * (ga.MAX_ITEM_TYPE_LENGTH + 1))],
            [row(pool="9" * (ga.MAX_POOL_ID_LENGTH + 1))],
            [row(pool="9001", pool_name="池" * (ga.MAX_POOL_NAME_LENGTH + 1))],
            [row()] * (ga.MAX_RECORDS + 1),
        ]
        for rows in cases:
            with self.subTest(length=len(rows)), self.assertRaises(ga.GachaFormatError):
                ga.normalise_records("10001", rows)

    def test_empty_summary_is_safe(self):
        summary = ga.summarise([])
        self.assertEqual((summary["total_pulls"], summary["five_stars"], summary["pools"]), (0, 0, []))
        self.assertIsNone(summary["average_five_stars"])
        self.assertIsNone(summary["average_up_five_stars"])
        self.assertIsNone(summary["limited_up_rate"])
        self.assertEqual(summary["five_star_events"], [])

    def test_export_has_uigf_style_shape_and_round_trips(self):
        records = ga.normalise_records("10001", [
            row(level=4, at="2026-12-01 10:00:02", name="UP五星", item_type="角色"),
            row(level=0, at="2026-12-01 10:00:01", name="三星", item_type="动机"),
        ])
        payload = ga.build_export_payload("10001", list(reversed(records)))
        self.assertEqual(payload["info"]["version"], "v4.0")
        self.assertEqual(payload["info"]["export_app"], "ok-spa")
        exported = payload["silverpalace"][0]
        self.assertEqual(exported["uid"], "10001")
        self.assertEqual([item["name"] for item in exported["list"]], ["三星", "UP五星"])
        self.assertEqual(exported["list"][1]["rank_type"], "5")
        self.assertIs(exported["list"][1]["is_up"], True)
        uid, imported = ga.parse_import(payload)
        self.assertEqual(uid, "10001")
        self.assertEqual(imported, records)

    def test_import_accepts_silverpalace_aliases_and_fallback_uid(self):
        payload = {"silverpalace": [{"uid": "10001", "list": [
            {"item_name": "UP角色", "item_type_name": "角色", "rank_type": "5", "is_up": "true",
             "date": "2026-12-01 10:00:00", "card_pool_type": "限时剧目"},
            {"item_name": "四星动机", "item_type_name": "动机", "rank_type": "4", "is_up": False,
             "pulled_at": "2026/12/01 10:01", "gacha_type": "3001"},
        ]}]}
        uid, records = ga.parse_import(payload)
        self.assertEqual(uid, "10001")
        self.assertEqual([(item["pool_id"], item["rarity"], item["is_up"]) for item in records],
                         [("2001", 5, True), ("3001", 4, False)])
        uid, records = ga.parse_import([{"name": "固定五星", "rank_type": 5, "is_up": False,
                                        "time": "2026-12-01 10:00:01", "gacha_type": "1001"}], "fallback")
        self.assertEqual((uid, records[0]["pool_id"], records[0]["is_up"]), ("fallback", "1001", False))

    def test_import_accepts_global_english_pool_aliases(self):
        payload = {"silverpalace": [{"uid": "20001", "list": [
            {"item_name": "Hero A", "item_type_name": "Character", "rank_type": "5", "is_up": True,
             "date": "2026-12-25 10:00:00", "card_pool_type": "Limited-Time Repertoire"},
            {"item_name": "Motive B", "item_type_name": "Motive", "rank_type": "4", "is_up": False,
             "date": "2026-12-25 10:00:01", "card_pool_type": "standard repertoire"},
            {"item_name": "Motive C", "item_type_name": "Motive", "rank_type": "5", "is_up": True,
             "date": "2026-12-25 10:00:02", "card_pool_type": "Limited-Time Monologue"},
            {"item_name": "Motive D", "item_type_name": "Motive", "rank_type": "4", "is_up": False,
             "date": "2026-12-25 10:00:03", "card_pool_type": "Standard Monologue"},
            {"item_name": "Hero E", "item_type_name": "Character", "rank_type": "5", "is_up": False,
             "date": "2026-12-25 10:00:04", "card_pool_type": "Debut Performance"},
        ]}]}
        uid, records = ga.parse_import(payload)
        self.assertEqual(uid, "20001")
        self.assertEqual([item["pool_id"] for item in records], ["2001", "1001", "3001", "1002", "4001"])

    def test_import_rejects_bad_data_with_readable_errors(self):
        good = {"name": "物品", "rank_type": 5, "is_up": False, "time": "2026-12-01 10:00:00", "gacha_type": "1001"}
        bad_payloads = [
            [],
            [dict(good, uid="另一个账号")],
            [dict(good, time="")],
            [dict(good, rank_type=6)],
            [dict(good, rank_type=True)],
            [dict(good, level=True)],
            [dict(good, rarity=5.5)],
            [dict(good, gacha_type="1001", is_up=True)],
            [dict(good, name="")],
            [dict(good, is_up="可能")],
            {"silverpalace": "bad"},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload), self.assertRaises(ga.GachaFormatError):
                ga.parse_import(payload, None if payload == [] else "10001")

    def test_uid_is_validated(self):
        for uid in ("", "../x", "a b", "x" * 81):
            with self.subTest(uid=uid), self.assertRaises(ga.GachaFormatError):
                ga.normalise_records(uid, [row()])


if __name__ == "__main__":
    unittest.main()
