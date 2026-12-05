"""端到端接口测试：搬页成功、搬页失败回滚、重试及后续写入。"""

import unittest

from app import app, engine


class WearLevelFlowTest(unittest.TestCase):
    def setUp(self):
        engine.reset()
        self.client = app.test_client()

    # ---------------------------------------------------------------- helpers
    def state(self):
        return self.client.get("/api/state").get_json()

    def block(self, state, bid):
        return next(b for b in state["blocks"] if b["id"] == bid)

    def migrate(self, threshold=20, fault=None):
        body = {"threshold": threshold}
        if fault is not None:
            body["fault"] = fault
        res = self.client.post("/api/migrate", json=body)
        return res.status_code, res.get_json()

    def read(self, lpn):
        return self.client.get(f"/api/read?lpn={lpn}").get_json()

    def write(self, lpn, content, cold=False):
        return self.client.post(
            "/api/write", json={"lpn": lpn, "content": content, "cold": cold}
        ).get_json()

    # ---------------------------------------------------------------- 场景
    def test_seed_has_cold_blocks_with_distinct_wear(self):
        state = self.state()
        cold = [b for b in state["blocks"] if b["pool"] == "cold"]
        self.assertEqual(len(cold), 4)
        self.assertNotEqual(
            {b["erase"] for b in cold}, {1}, "冷数据块擦除次数应各不相同"
        )
        self.assertEqual(state["stats"]["cold_count"], 16)
        self.assertEqual(state["stats"]["logical_count"], 16 + 9)

    def test_threshold_selects_low_wear_source_and_empty_high_wear_target(self):
        state = self.state()
        pair = state["pairs"][0]
        self.assertEqual(pair["source_id"], "B00")
        self.assertEqual(pair["target_id"], "B06")
        self.assertEqual(pair["target_erase"] - pair["source_erase"], 54)
        self.assertEqual(pair["pages"], 6)
        # 阈值提高到 63 后不应再有合格组合
        res = self.client.post("/api/migrate", json={"threshold": 63})
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.get_json()["status"], "none")

    def test_successful_migration_switches_mapping_and_erases_source(self):
        before = self.state()
        source = self.block(before, "B00")
        pages = [(p["lpn"], p["content"]) for p in source["pages"] if p["state"] == "valid"]

        code, result = self.migrate(20)
        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["pages_moved"], 6)

        after = self.state()
        b00 = self.block(after, "B00")
        b06 = self.block(after, "B06")
        # 源块：擦除次数 +1，全空，转入普通池
        self.assertEqual(b00["erase"], source["erase"] + 1)
        self.assertEqual(b00["pool"], "normal")
        self.assertEqual(b00["valid"], 0)
        # 目标块：承载全部冷数据页，余页留给冷数据
        self.assertEqual(b06["pool"], "cold")
        self.assertEqual(b06["valid"], 6)
        self.assertEqual(b06["free"], 2)
        # 每个逻辑页映射到目标块，内容不变
        for lpn, content in pages:
            page = self.read(lpn)
            self.assertEqual(page["block"], "B06")
            self.assertEqual(page["content"], content)
            self.assertEqual(page["cold"], True)
        # 本次搬页数展示
        self.assertEqual(after["stats"]["last_moved"], 6)
        self.assertEqual(after["stats"]["total_moved"], 6)

    def test_migration_leaves_other_blocks_untouched(self):
        before = self.state()
        self.migrate(20)
        after = self.state()
        for bid in ("B01", "B02", "B03", "B04", "B05", "B07", "B08", "B09"):
            self.assertEqual(
                self.block(before, bid)["erase"], self.block(after, bid)["erase"]
            )

    def test_failure_rolls_back_and_retry_succeeds_then_normal_write(self):
        before = self.state()
        source_before = self.block(before, "B00")
        target_before = self.block(before, "B06")
        self.client.post("/api/fault", json={"enabled": True, "at_page": 3})

        code, failed = self.migrate(20)
        self.assertEqual(code, 409)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["pages_moved"], 0)
        self.assertEqual(failed["attempted"], 2)
        self.assertEqual(failed["source"], "B00")
        self.assertEqual(failed["target"], "B06")
        self.assertEqual(failed["target_spare"], 8)

        mid = self.state()
        b00 = self.block(mid, "B00")
        b04 = self.block(mid, "B06")
        # 原块映射、数据、擦除次数不变；目标块仍为空
        self.assertEqual(b00["erase"], source_before["erase"])
        self.assertEqual(b00["valid"], 6)
        self.assertEqual(b00["pool"], "cold")
        self.assertEqual(b04["erase"], target_before["erase"])
        self.assertEqual(b04["valid"], 0)
        self.assertEqual(b04["free"], 8)
        self.assertEqual(sum(1 for p in b04["pages"] if p["state"] == "staged"), 0)
        for lpn in (1, 2, 3, 4, 5, 6):
            page = self.read(lpn)
            self.assertEqual(page["block"], "B00")

        # 解除故障后重试
        self.client.post("/api/fault", json={"enabled": False, "at_page": 3})
        code, ok = self.migrate(20)
        self.assertEqual(code, 200)
        self.assertEqual(ok["status"], "success")
        self.assertEqual(ok["source"], "B00")
        self.assertEqual(ok["target"], "B06")

        after = self.state()
        self.assertEqual(self.block(after, "B00")["erase"], source_before["erase"] + 1)
        self.assertEqual(self.block(after, "B00")["pool"], "normal")
        self.assertEqual(self.block(after, "B06")["valid"], 6)
        self.assertEqual(self.block(after, "B06")["free"], 2)

        # 后续普通写入应落到刚擦空的低磨损源块 B00（静态均衡的目的）
        written = self.write(301, "迁移后的普通业务数据", cold=False)
        self.assertTrue(written["ok"])
        self.assertEqual(written["block"], "B00")
        page = self.read(301)
        self.assertEqual(page["block"], "B00")
        self.assertEqual(page["content"], "迁移后的普通业务数据")

        # 新冷数据应优先写入高磨损目标块的余页
        cold_write = self.write(302, "新增冷数据", cold=True)
        self.assertEqual(cold_write["block"], "B06")
        self.assertEqual(cold_write["page"], 6)

        # 重试成功后目标块擦除次数不变（未擦除），仅源块 +1
        final = self.state()
        self.assertEqual(self.block(final, "B06")["erase"], target_before["erase"])

    def test_retry_without_failure_is_plain_migration(self):
        self.client.post("/api/fault", json={"enabled": False, "at_page": 2})
        code, result = self.migrate(20)
        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "success")

    def test_overwrite_marks_old_page_obsolete_and_appends(self):
        state = self.state()
        old = self.read(1)
        result = self.write(1, "覆盖后的冷数据", cold=True)
        self.assertTrue(result["ok"])
        new = self.read(1)
        self.assertNotEqual((old["block"], old["page"]), (new["block"], new["page"]))
        state_after = self.state()
        block = self.block(state_after, new["block"])
        self.assertEqual(block["pages"][new["page"]]["state"], "valid")
        old_block = self.block(state_after, old["block"])
        self.assertEqual(old_block["pages"][old["page"]]["state"], "obsolete")

    def test_read_missing_and_bad_inputs(self):
        res = self.client.get("/api/read?lpn=999")
        self.assertEqual(res.status_code, 404)
        self.assertFalse(res.get_json()["found"])
        res = self.client.post("/api/write", json={"lpn": "x", "content": "a"})
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/write", json={"lpn": 5, "content": "   "})
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/migrate", json={"threshold": "abc"})
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/fault", json={"enabled": True, "at_page": 0})
        self.assertEqual(res.status_code, 400)

    def test_failed_allocation_keeps_old_mapping(self):
        # 填满普通池的空闲页，直到不存在可擦除（零有效页）的块。
        fills = 0
        lpn = 500
        while True:
            result = self.write(lpn, f"fill-{lpn}")
            if not result["ok"]:
                break
            fills += 1
            lpn += 1
        self.assertGreater(fills, 0)
        before = self.read(lpn - 1)
        blocked = self.write(lpn - 1, "无法分配时应保留旧页", cold=False)
        self.assertFalse(blocked["ok"])
        after = self.read(lpn - 1)
        self.assertEqual((before["block"], before["page"]), (after["block"], after["page"]))
        self.assertEqual(after["content"], before["content"])
        # 池中所有块都还有有效页，确实没有可擦除的车道
        state = self.state()
        self.assertTrue(
            all(b["valid"] > 0 for b in state["blocks"] if b["pool"] == "normal")
        )

    def test_reset_restores_seed(self):
        self.write(1, "x", cold=True)
        self.migrate(20)
        self.client.post("/api/reset")
        state = self.state()
        self.assertEqual(self.block(state, "B00")["erase"], 8)
        self.assertEqual(self.block(state, "B00")["valid"], 6)
        self.assertEqual(state["stats"]["total_moved"], 0)
        self.assertIsNone(state["last_migration"])

    def test_healthz_and_index(self):
        self.assertEqual(self.client.get("/healthz").get_json()["ok"], True)
        html = self.client.get("/").get_data(as_text=True)
        for expected in ("静态磨损均衡演练", "最小擦除次数差", "解除故障并重试"):
            self.assertIn(expected, html)

    # ------------------------------------------------ 设置随搬移原子提交 / 快照
    def test_fault_snapshot_wins_over_late_fault_setting(self):
        # 页面点击时故障为开（快照随 /api/migrate 提交）；设置请求在回包之后才
        # 到达，此时事务已结束，晚到的值不能改写成“未启用 + 搬移成功”。
        self.client.post("/api/fault", json={"enabled": False, "at_page": 2})
        source_before = self.block(self.state(), "B00")
        code, result = self.migrate(20, {"enabled": True, "at_page": 3})
        self.assertEqual(code, 409)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["fail_page"], 3)
        # 晚到的设置请求照常生效于“下一次”搬移，但本次源块必须保持原状。
        late = self.client.post(
            "/api/fault", json={"enabled": False, "at_page": 3}
        ).get_json()
        self.assertTrue(late["ok"])
        mid = self.state()
        self.assertEqual(self.block(mid, "B00")["erase"], source_before["erase"])
        self.assertEqual(self.block(mid, "B00")["valid"], 6)
        self.assertEqual(
            sum(1 for p in self.block(mid, "B06")["pages"] if p["state"] == "staged"), 0
        )
        self.assertEqual(mid["fault"], {"enabled": False, "at_page": 3})

    def test_migrate_applies_supplied_fault_settings_atomically(self):
        # 只发搬移请求（带故障快照），不先调用 /api/fault：故障必须照样生效。
        source_before = self.block(self.state(), "B00")
        code, failed = self.migrate(20, {"enabled": True, "at_page": 1})
        self.assertEqual(code, 409)
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempted"], 0)
        self.assertEqual(failed["fail_page"], 1)
        state = self.state()
        self.assertTrue(state["fault"]["enabled"])
        self.assertEqual(state["fault"]["at_page"], 1)
        self.assertEqual(self.block(state, "B00")["erase"], source_before["erase"])
        self.assertEqual(self.block(state, "B00")["valid"], 6)
        self.assertEqual(self.block(state, "B06")["free"], 8)

    def test_fault_page_beyond_valid_count_does_not_trigger(self):
        # 先搬走 B00，让 B01（3 个有效页、擦除 13）成为擦除次数最低的源块。
        self.assertEqual(self.migrate(20)[0], 200)
        source_before = self.block(self.state(), "B01")
        self.assertEqual(source_before["valid"], 3)
        # 故障设在第 8 页，但 B01 只搬 3 页：故障页不会被搬到，应照常成功。
        code, result = self.migrate(20, {"enabled": True, "at_page": 8})
        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["source"], "B01")
        self.assertEqual(result["pages_moved"], 3)
        state = self.state()
        b01 = self.block(state, "B01")
        self.assertEqual(b01["erase"], source_before["erase"] + 1)
        self.assertEqual(b01["valid"], 0)
        self.assertEqual(b01["pool"], "normal")
        target = result["target"]
        self.assertEqual(self.block(state, target)["valid"], 3)
        for page in source_before["pages"]:
            if page["state"] == "valid":
                self.assertEqual(self.read(page["lpn"])["block"], target)
        self.assertTrue(state["fault"]["enabled"])
        self.assertEqual(state["fault"]["at_page"], 8)

    def test_invalid_settings_rejected_before_any_mutation(self):
        before = self.state()
        cases = [
            ({"threshold": 300}, "threshold"),
            ({"threshold": "abc"}, "threshold"),
            ({"threshold": 20, "fault": {"enabled": True, "at_page": 0}}, "at_page"),
            ({"threshold": 20, "fault": {"enabled": True, "at_page": 9}}, "at_page"),
            ({"threshold": 20, "fault": {"enabled": "yes", "at_page": 2}}, "enabled"),
            ({"threshold": 20, "fault": {"enabled": True, "at_page": "x"}}, "at_page"),
        ]
        for body, field in cases:
            res = self.client.post("/api/migrate", json=body)
            self.assertEqual(res.status_code, 400, body)
            payload = res.get_json()
            self.assertEqual(payload["status"], "invalid_settings")
            self.assertIn("error", payload)
        after = self.state()
        for bid in (b["id"] for b in before["blocks"]):
            self.assertEqual(self.block(before, bid)["erase"], self.block(after, bid)["erase"])
            self.assertEqual(self.block(before, bid)["valid"], self.block(after, bid)["valid"])
            self.assertEqual(self.block(before, bid)["pool"], self.block(after, bid)["pool"])
        self.assertEqual(before["stats"]["total_erase"], after["stats"]["total_erase"])
        self.assertEqual(before["stats"]["total_moved"], after["stats"]["total_moved"])
        self.assertEqual(after["fault"], before["fault"])
        self.assertEqual(after["threshold"], before["threshold"])

    def test_rejected_settings_can_be_retried_with_same_values(self):
        # 设置被拒后，修正页序/阈值即可用同一路径重试，源块完好。
        self.client.post("/api/migrate", json={"threshold": 20, "fault": {"enabled": True, "at_page": 99}})
        code, result = self.migrate(20, {"enabled": False, "at_page": 2})
        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["source"], "B00")

    def test_concurrent_late_fault_request_cannot_interleave_with_migration(self):
        # 模拟“搬移已被受理、设置请求晚到”：设置请求在搬移事务（持锁）期间到达，
        # 只能排在事务之后生效，不能改本次已经按快照执行的故障页序。
        import threading

        import wearlevel

        inside = threading.Event()
        original_pairs = wearlevel.WearLevelEngine.eligible_pairs

        def observed_pairs(engine_self, threshold):
            inside.set()
            return original_pairs(engine_self, threshold)

        wearlevel.WearLevelEngine.eligible_pairs = observed_pairs
        results = {}

        def migrate_job():
            with app.test_client() as client:
                res = client.post(
                    "/api/migrate",
                    json={"threshold": 20, "fault": {"enabled": True, "at_page": 3}},
                )
                results["migrate"] = res.get_json()

        def late_fault_job():
            inside.wait()
            with app.test_client() as client:
                res = client.post("/api/fault", json={"enabled": False, "at_page": 2})
                results["fault"] = res.get_json()

        try:
            t_migrate = threading.Thread(target=migrate_job)
            t_fault = threading.Thread(target=late_fault_job)
            t_migrate.start()
            t_fault.start()
            t_migrate.join()
            t_fault.join()
        finally:
            wearlevel.WearLevelEngine.eligible_pairs = original_pairs

        self.assertEqual(results["migrate"]["status"], "failed")
        self.assertEqual(results["migrate"]["fail_page"], 3)
        self.assertEqual(results["fault"]["ok"], True)
        state = self.state()
        # 本次搬移按快照在第 3 页失败并回滚：源块擦除次数/有效页/池角色不变
        self.assertEqual(self.block(state, "B00")["erase"], 8)
        self.assertEqual(self.block(state, "B00")["valid"], 6)
        self.assertEqual(self.block(state, "B00")["pool"], "cold")
        self.assertEqual(self.block(state, "B06")["free"], 8)
        # 晚到的设置只为下一次生效
        self.assertEqual(state["fault"], {"enabled": False, "at_page": 2})


if __name__ == "__main__":
    unittest.main()
