"""柜台样框配对：可比性、均衡、报价冻结与幂等回话。"""
from collections import Counter

from domain import briefs, frames, frame_room, print_runs, protect_zones, stock, sample_pairs
from runtime.errors import BusinessError
from runtime.storage import transaction
from tests.support import BusinessCase

FINISHES = ("black", "oak")
PRICES = (8000, 12000)


class SamplePairTests(BusinessCase):
    kind = "briefs"

    def setUp(self):
        super().setUp()
        # 示例库存里还有一只原木框；本组用例只留题目里的四款同尺寸在售框。
        for reference in ("stock-timber", "profile-timber"):
            if reference.startswith("stock"):
                stock.withdraw(self.conn, {"ref": reference, "expected_revision": 1, "reason": "demo"}, "admin")
            else:
                frames.withdraw(self.conn, {"ref": reference, "expected_revision": 1, "reason": "demo"}, "admin")
        self.desk = self._four_frames(self.conn)
        self._print_set(self.conn)

    def _print_set(self, conn):
        print_runs.apply(conn, {
            "ref": "print-desk", "order_ref": "CST-100", "actual_width_mm": 200,
            "actual_height_mm": 300, "coated_surface": "lustre", "measure_station": "尾台尺规",
        }, "operator")
        protect_zones.apply(conn, {
            "ref": "zone-desk", "left_bp": 1500, "top_bp": 2000, "right_bp": 8500,
            "bottom_bp": 8500, "subject": "两人和右下日期", "print_runs": "print-desk",
        }, "operator")
        briefs.apply(conn, {
            "ref": "fitting-desk", "margin_mm": 5, "mat_limit_mm": 20, "crop_limit_bp": 1300,
            "copies": 1, "allow_rotation": True, "protect_zones": "zone-desk",
        }, "operator")

    def _four_frames(self, conn):
        made = []
        for finish in FINISHES:
            for price in PRICES:
                sku = f"{finish.upper()}-{price // 100}"
                reference = f"pair-{finish}-{price // 100}"
                frames.apply(conn, {
                    "ref": reference, "sku": sku, "visible_width_mm": 192,
                    "visible_height_mm": 282, "bed_width_mm": 198, "bed_height_mm": 292,
                    "finish": finish, "allow_turn": True, "price_cents": price,
                }, "operator")
                stock.apply(conn, {
                    "ref": f"lot-{reference}", "lot_sku": sku, "bin_code": "B-02",
                    "counted": 40, "damaged": 0, "on_sale": True, "frames": reference,
                }, "operator")
                made.append(reference)
        return made

    def _pair(self, order_ref):
        return sample_pairs.recommend(
            self.conn, {"order_ref": order_ref, "fitting": "fitting-desk"}, "operator"
        )

    def _frame_body(self, reference):
        row = self.conn.execute(
            "SELECT * FROM frames_current WHERE ref=?", (reference,)
        ).fetchone()
        return {key: row[key] for key in (
            "ref", "sku", "visible_width_mm", "visible_height_mm",
            "bed_width_mm", "bed_height_mm", "finish", "price_cents",
        )} | {"allow_turn": bool(row["allow_turn"])}

    def test_pair_always_compares_exactly_one_variable(self):
        for index in range(20):
            result = self._pair(f"order-{index:03d}")
            first, second = result["pair"]
            if result["question"] == sample_pairs.COLOR:
                self.assertEqual(first["price_cents"], second["price_cents"])
                self.assertNotEqual(first["finish"], second["finish"])
            else:
                self.assertEqual(result["question"], sample_pairs.PRICE)
                self.assertEqual(first["finish"], second["finish"])
                self.assertNotEqual(first["price_cents"], second["price_cents"])
            self.assertEqual(len({first["profile"], second["profile"]}), 2)

    def test_hundred_orders_show_every_frame_between_45_and_55_times(self):
        for index in range(100):
            self._pair(f"order-{index:03d}")
        counts = Counter()
        problems = Counter()
        for row in self.conn.execute("SELECT left_ref, right_ref, question FROM sample_pairings"):
            counts[row["left_ref"]] += 1
            counts[row["right_ref"]] += 1
            problems[row["question"]] += 1
        self.assertEqual(set(counts), set(self.desk))
        for reference in self.desk:
            self.assertGreaterEqual(counts[reference], 45)
            self.assertLessEqual(counts[reference], 55)
        self.assertEqual(problems[sample_pairs.COLOR], 50)
        self.assertEqual(problems[sample_pairs.PRICE], 50)

    def test_batch_recommendation_matches_per_order_balance(self):
        entries = sample_pairs.recommend(
            self.conn,
            {"order_refs": [f"batch-{index:03d}" for index in range(100)], "fitting": "fitting-desk"},
            "operator",
        )["entries"]
        self.assertEqual(len(entries), 100)
        counts = Counter(item["profile"] for entry in entries for item in entry["pair"])
        self.assertTrue(all(45 <= counts[reference] <= 55 for reference in self.desk), counts)

    def test_late_price_change_keeps_the_quoted_price(self):
        shown = self._pair("price-late")
        quoted = {item["profile"]: item["price_cents"] for item in shown["pair"]}
        expensive = max(shown["pair"], key=lambda item: item["price_cents"])
        frames.apply(self.conn, {
            **self._frame_body(expensive["profile"]),
            "expected_revision": 1, "price_cents": 20000,
        }, "operator")
        recalled = sample_pairs.inspect(self.conn, {"order_ref": "price-late"}, "viewer")
        self.assertEqual(
            {item["profile"]: item["price_cents"] for item in recalled["pair"]}, quoted
        )
        chosen = sample_pairs.choose(
            self.conn, {"order_ref": "price-late", "frame_ref": expensive["profile"]}, "operator"
        )
        self.assertEqual(chosen["choice"]["price_cents"], quoted[expensive["profile"]])

    def test_choice_is_idempotent_and_only_counts_listed_frames(self):
        shown = self._pair("retry-order")
        selected = shown["pair"][1]
        first = sample_pairs.choose(
            self.conn, {"order_ref": "retry-order", "frame_ref": selected["profile"]}, "operator"
        )
        again = sample_pairs.choose(
            self.conn, {"order_ref": "retry-order", "sku": selected["sku"]}, "operator"
        )
        self.assertEqual(first["choice"], again["choice"])
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM sample_choices").fetchone()[0], 1
        )
        other = next(item for item in self.desk if item not in
                     {entry["profile"] for entry in shown["pair"]})
        with self.assertRaises(BusinessError) as failure:
            sample_pairs.choose(
                self.conn, {"order_ref": "retry-order", "frame_ref": other}, "operator"
            )
        self.assertEqual(failure.exception.code, "not_shown")
        with self.assertRaises(BusinessError) as missing:
            sample_pairs.choose(
                self.conn, {"order_ref": "never-paired", "frame_ref": self.desk[0]}, "operator"
            )
        self.assertEqual(missing.exception.status, 404)

    def test_recommend_is_stable_when_the_same_order_returns(self):
        first = self._pair("same-order")
        again = self._pair("same-order")
        self.assertEqual(first, again)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM sample_pairings").fetchone()[0], 1)

    def test_relabelled_order_does_not_reuse_a_different_fitting(self):
        self._pair("moving-order")
        with self.assertRaises(BusinessError) as failure:
            sample_pairs.recommend(
                self.conn, {"order_ref": "moving-order", "fitting": "fit-coast"}, "operator"
            )
        self.assertEqual(failure.exception.code, "order_conflict")

    def test_unavailable_fitting_reports_without_pairing(self):
        result = sample_pairs.recommend(
            self.conn, {"order_ref": "no-print", "fitting": "missing-fitting"}, "operator"
        )
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["pair"], [])
        self.assertIsNone(sample_pairs.inspect(self.conn, {"order_ref": "no-print"}, "viewer")["choice"])

    def test_lone_fifth_frame_does_not_dilute_the_four_frame_design(self):
        from domain.seed import samples
        sample = samples()["frames"]
        frames.apply(self.conn, {**sample, "ref": "spare-oak", "sku": "SPARE-OAK"}, "operator")
        stock.apply(self.conn, {
            "ref": "lot-spare-oak", "lot_sku": "SPARE-OAK", "bin_code": "B-03",
            "counted": 10, "damaged": 0, "on_sale": True, "frames": "spare-oak",
        }, "operator")
        entries = sample_pairs.recommend(
            self.conn, {"order_refs": [f"spare-{index:03d}" for index in range(100)],
                        "fitting": "fitting-desk"}, "operator",
        )["entries"]
        counts = Counter(item["profile"] for entry in entries for item in entry["pair"])
        for reference in self.desk:
            self.assertTrue(45 <= counts[reference] <= 55, counts)
        self.assertNotIn("spare-oak", counts)

    def test_legacy_finish_query_still_returns_the_full_fit_list(self):
        result = frame_room.list_fits(self.conn, {"fitting": "fitting-desk", "finish": "oak"}, "viewer")
        self.assertEqual(result["status"], "available")
        self.assertTrue(result["fits"])
        advanced = sample_pairs.frame_fit(
            self.conn, {"fitting": "fitting-desk", "finish": "oak"}, "viewer"
        )
        self.assertEqual(advanced["fits"], result["fits"])

    def test_order_reference_alone_resolves_its_own_fitting(self):
        result = sample_pairs.frame_fit(self.conn, {"order_ref": "CST-100"}, "operator")
        self.assertEqual(result["status"], "paired")
        self.assertEqual(result["fitting"], "fitting-desk")

    def test_batch_accepts_order_objects_and_strings(self):
        result = sample_pairs.recommend(
            self.conn,
            {"orders": [{"order_ref": "mix-a", "fitting": "fitting-desk"}, "mix-b"],
             "fitting": "fitting-desk"},
            "operator",
        )
        self.assertEqual(result["count"], 2)
        self.assertEqual({entry["order_ref"] for entry in result["entries"]}, {"mix-a", "mix-b"})
        counts = Counter(item["profile"] for entry in result["entries"] for item in entry["pair"])
        self.assertTrue(all(counts[reference] >= 1 for reference in self.desk))
