import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from agent.replay import replay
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
