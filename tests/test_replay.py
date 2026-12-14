import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from agent.replay import format_work, replay
from watering.evaluator import StopRun


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        self.run = self.root / "run-one"
        self.run.mkdir(parents=True)
        self.log = self.run / "events.jsonl"
        self.start = dict(event="task_start", mode="model", task="浇 2 株")
        self.skill = dict(event="success", tile=[64, 18], before=False, after=True)
        self.usage = dict(elapsed_ms=403, input_tokens=721, output_tokens=60, cost_yuan=0.0002)
        self.snapshot = dict(event="snapshot", phase="after_use", screenshot="0001.png", observation={
            "Player": {"Position": {"X": 64, "Y": 17}, "Location": "Farm", "Stamina": 268,
                       "CurrentInventory": {"CurrentItem": "Watering Can"}},
        })

    def write(self, *entries):
        self.log.write_text("".join(json.dumps(e) + "\n" for e in entries), encoding="utf-8")

    def output(self):
        with redirect_stdout(StringIO()) as stream:
            replay(self.root, self.run.name)
        return stream.getvalue()

    def test_shows_unabridged_request_response_and_final_outcome(self):
        request = dict(model="test", messages=[dict(role="user", content="按距离排序")])
        reply = '{"action":"water","target":"A6"}'
        self.write(
            self.start,
            dict(event="model_request", round=1, request=request),
            dict(event="model_response", round=1, model="test", content=reply, **self.usage),
            dict(event="decision", round=1, target="A6", reason="离我最近", quantity=2, action="water"),
            self.skill,
            dict(event="progress", completed=["A6"], quantity=2),
            dict(event="task_end", status="stopped", reason="耗尽预算", completed=["A6"],
                 calls=1, **self.usage),
        )
        before = self.log.read_bytes()
        output = self.output()
        for item in ("浇 2 株", json.dumps(request, ensure_ascii=False, indent=2), reply,
                     "离我最近", "721 Token", "60 Token", "403 ms", "0.0002 元", "耗尽预算"):
            self.assertIn(item, output)
        self.assertNotIn("成功", output)
        self.assertEqual(self.log.read_bytes(), before)
        self.assertEqual(list(self.run.iterdir()), [self.log])

    def test_missing_task_end_cannot_be_replaced_by_skill_success(self):
        self.write(self.start, self.skill)
        output = self.output()
        self.assertIn("未完成", output)
        self.assertNotIn("成功", output)

    def test_batch_menu_and_route_are_readable(self):
        self.write(
            dict(event="task_start", mode="agent", version=3, task="继续"),
            dict(event="resume", source="old-run", strategy={"strategy": "right_to_left"}),
            dict(event="options", choices=["浇上排剩余三株", "结束任务"], selected=1),
            dict(event="strategy", round=1, strategy="right_to_left", reason="沿用方向"),
            dict(event="route", targets=["A3", "A2", "A1"]),
            dict(event="progress", completed=["A3"], quantity=3, stamina=222, water_left=26),
            dict(event="survey", wet=["A3"], dry=["A2", "A1"], stamina=222, water_left=26),
            dict(event="task_end", status="stopped", reason="中断", completed=["A3"],
                 calls=1, **self.usage),
        )
        output = self.output()
        for item in ("old-run", "用户选择", "沿用方向", "A3 → A2 → A1", "水 26", "体力 222", "中断"):
            self.assertIn(item, output)

    def test_v1_actions_and_screenshot(self):
        image = self.run / "0001.png"
        image.touch()
        self.write(
            dict(event="start", goal={"tile": [64, 18]}),
            dict(event="action", step=1, name="move", args=[64, 17]),
            dict(event="ack", step=1, result=True),
            self.snapshot, self.skill,
        )
        output = self.output()
        for item in ("move(64, 17)", "Watering Can", str(image.resolve()), "单株浇水成功"):
            self.assertIn(item, output)

    def test_v4_mixed_plan_shows_verified_yield_separately_from_crop_count(self):
        steps = [
            dict(skill="harvest_crop", target="A2"), dict(skill="harvest_with_scythe", target="A1"),
            dict(skill="water_crop", target="A4"), dict(skill="harvest_crop", target="A3"),
            dict(skill="water_crop", target="B4"),
        ]
        completed = [dict(step, result="success", inventory_delta=delta)
                     for step, delta in zip(steps[:3], ({"24": 2}, {"250": 1}, {}))]
        skipped = [dict(steps[3], reason="背包已满")]
        pending = [steps[4]]
        self.write(
            dict(event="task_start", version=4, mode="agent", task="先收获再浇水"),
            dict(event="farm_survey", groups={"harvest_crop": ["A2", "A3"],
                 "harvest_with_scythe": ["A1"], "water_crop": ["A4", "B4"], "healthy": ["A6"],
                 "empty": ["A7"], "dead": ["B1"]}, free_slots=2, stamina=226, water_left=28,
                 scythe=True, products={"24": 8, "250": 0}),
            dict(event="care_plan", strategy="harvest_first", route="snake",
                 reason="预计收获后仍可浇水", steps=steps),
            dict(event="action", name="harvest_crop", args=[60, 18, "472"], step=1),
            dict(event="skill_result", **completed[0], reason="已入袋"),
            dict(event="action", name="harvest_with_scythe", args=[59, 18, "477"], step=2),
            dict(event="skill_result", **completed[1], reason="已入袋"),
            dict(event="skill_result", **completed[2], reason="土壤已湿"),
            dict(event="skill_result", **skipped[0], result="skipped", inventory_delta={}),
            dict(event="task_end", status="stopped", reason="用户中断", completed=completed,
                 skipped=skipped, pending=pending, calls=1, **self.usage),
        )
        output = self.output()
        for item in ("背包空位 2", "有镰刀", "防风草 8", "健康 1（A6）", "空地 1（A7）", "枯死 1（B1）",
                     "先收获 · 蛇形", "预计收获后仍可浇水", "采摘 A2 → 镰刀收割 A1 → 浇水 A4",
                     "采摘 harvest_crop(", "镰刀收割 harvest_with_scythe(", "土壤已湿",
                     "收获 2 株（防风草 +2，羽衣甘蓝 +1） · 浇水 1 株",
                     "跳过] 1 项 · 采摘 A3（背包已满）", "待处理] 1 项 · 浇水 B4", "403 ms"):
            self.assertIn(item, output)
        self.assertIn(format_work(completed, skipped, pending), output)

    def test_v4_zero_or_legacy_work_and_unknown_event(self):
        start = dict(event="task_start", mode="agent", version=4, task="检查农场")
        end = dict(event="task_end", status="success", reason="已检查", calls=0,
                   elapsed_ms=11, cost_yuan=0, input_tokens=0, output_tokens=0)
        self.write(start, dict(event="future\x1b[31m", payload="DO_NOT_DUMP"),
                   dict(end, completed=[]))
        output = self.output()
        self.assertIn("收获 0 株", output)
        self.assertIn("浇水 0 株", output)
        self.assertIn("future", output)
        self.assertNotIn("DO_NOT_DUMP", output)
        self.assertNotIn("\x1b", output)
        self.write(start, dict(end, completed=["A4"]))
        self.assertIn("[完成目标] A4", self.output())

    def test_v4_skill_result_alone_is_not_a_final_outcome(self):
        self.write(dict(event="skill_result", skill="harvest_crop", target="A2",
                        result="success", inventory_delta={"24": 1}, reason="已验证"))
        output = self.output()
        self.assertIn("[单株验证] 采摘 A2 · 防风草 +1", output)
        self.assertIn("未完成", output)
        self.assertNotIn("[已完成]", output)

    def test_v4_unverified_work_in_completed_list_is_rejected(self):
        self.write(dict(event="task_end", status="success", reason="异常记录", calls=1,
                        completed=[dict(skill="water_crop", target="A1", result="skipped")],
                        **self.usage))
        with self.assertRaises(StopRun):
            self.output()

    def test_missing_corrupt_and_empty_log(self):
        with self.assertRaises(StopRun):
            self.output()
        for data in (b"", b"{bad", b"{}", b"[]", b'{"event":"action"}', b"\xff"):
            self.log.write_bytes(data)
            with self.subTest(data=data), self.assertRaises(StopRun):
                self.output()

    def test_disallows_traversal_absolute_names_and_links(self):
        self.write(self.start)
        (self.root / "linked").symlink_to(self.run, target_is_directory=True)
        for name in ("", ".", "..", "../run-one", "any/run-one", str(self.run), "linked"):
            with self.subTest(name=name), self.assertRaises(StopRun):
                replay(self.root, name)
        self.log.rename(self.run / "original")
        self.log.symlink_to(self.run / "original")
        with self.assertRaises(StopRun):
            self.output()

    def test_does_not_publish_unsafe_screenshot_paths(self):
        (self.run / "0001.png").symlink_to(self.log)
        for name in ("../0001.png", "0001.png", str(self.run / "0001.png")):
            self.write({**self.snapshot, "screenshot": name})
            with self.subTest(name=name), self.assertRaises(StopRun):
                self.output()

    def test_untrusted_model_output_and_absent_usage(self):
        usage = dict(self.usage, input_tokens=None, output_tokens=None, cost_yuan=None)
        self.write(self.start, dict(event="model_response", round=1, model="test",
                                    content="\x1b[31m", **usage))
        output = self.output()
        self.assertNotIn("\x1b", output)
        self.assertIn("估算费用 未知", output)
