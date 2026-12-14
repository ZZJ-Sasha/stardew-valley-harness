import json
from dataclasses import replace
from unittest import TestCase

from agent.llm.bailian import MODEL, Response
from agent.planning.single import parse, request_for
from agent.tasks.watering import Intent, check_instruction, target_pool
from game.farm import Farm
from game.models import Observation
from runtime.errors import StopRun


def sample():
    crops = {(x, y): ("477" if (x, y) == (59, 18) else "472", False)
             for y, end in ((18, 67), (19, 65)) for x in range(59, end + 1)}
    return Farm(Observation((64, 15), 2, ("Axe", None, "Watering Can"), 0, "Axe",
                            270, False, crops, 40, True))


def answer(**changes):
    data = dict(observation_id=1, action="water_crop", target="A9", quantity=3,
                row="A", priority="right", reason="从最右边开始。")
    data.update(changes)
    return Response(MODEL, json.dumps(data, ensure_ascii=False), 27, 1500, 100, .00038, "stop")


class PlannerTests(TestCase):
    def test_request_contains_no_personal_or_screen_data(self):
        farm = sample()
        req = request_for("浇上排最右三株", farm, 1, [], None, list(farm.dry))
        self.assertFalse(req["extra_body"]["enable_thinking"])
        schema = req["response_format"]["json_schema"]
        self.assertTrue(schema["strict"])
        self.assertFalse(schema["schema"]["additionalProperties"])
        self.assertEqual(schema["schema"]["properties"]["target"]["enum"], [*farm.dry, "NONE"])
        self.assertEqual(schema["schema"]["properties"]["row"]["enum"], ["A"])
        self.assertEqual(schema["schema"]["properties"]["priority"]["enum"], ["right"])
        self.assertEqual(len(json.loads(req["messages"][1]["content"])["world"]["crops"]), 16)
        for private in ("Agent Farming", "SaveId", "ScreenShot", "ALIYUN_API_KEY"):
            self.assertNotIn(private, str(req))

    def test_check_regions(self):
        for task, intent, targets in [
            ("浇上面一排最右边的三株作物", Intent(3, "A", "right"), ["A9", "A8", "A7"]),
            ("浇下排最左两株", Intent(2, "B", "left"), ["B1", "B2"]),
            ("浇距离我最近的一株", Intent(1, "any", "nearest"), ["A6"]),
            ("给第二排左边5棵浇水", Intent(5, "B", "left"), ["B1", "B2", "B3", "B4", "B5"]),
        ]:
            check_instruction(task, intent)
            self.assertEqual(target_pool(sample(), intent), targets)

    def test_total_is_constant_even_when_one_target_remains(self):
        cases = [(1, None, [], ["A9", "A8", "A7"]),
                 (3, Intent(3, "A", "right"), ["A9", "A8"], ["A7"])]
        for number, locked, done, candidates in cases:
            req = request_for("浇上排最右三株", sample(), number, done, locked, candidates)
            fields = req["response_format"]["json_schema"]["schema"]["properties"]
            self.assertEqual(fields["quantity"], {"type": "integer", "const": 3})
            data = json.loads(req["messages"][1]["content"])
            self.assertEqual((data["total"], data["remaining"]), (3, 3 - len(done)))
        with self.assertRaises(StopRun):
            check_instruction("浇最近的一株", Intent(0, "any", "nearest"))

    def test_long_explanation_is_independent_of_action_validity(self):
        # 联机曾遇到正确选中 A7，但中文理由超过 100 字的返回。
        reason = "当前选择的作物位于目标区内。" * 9
        self.assertGreater(len(reason), 100)
        self.assertEqual(parse(answer(reason=reason), 1, ["A9"]).reason, reason)
        with self.assertRaises(StopRun):
            parse(answer(reason=reason, target="B1"), 1, ["A9"])
        with self.assertRaises(StopRun):
            parse(answer(reason=reason + "\x1b"), 1, ["A9"])

    def test_invalid_task_or_misinterpretation(self):
        for task in ("浇下排最右三株", "浇上排最左三株", "浇上排最右五株", "不要浇三株", "去镇上买东西",
                     "浇上排最右13株", "浇上排最右十三株", "先浇两株再浇三株"):
            with self.subTest(task=task), self.assertRaises(StopRun):
                check_instruction(task, Intent(3, "A", "right"))
        with self.assertRaises(StopRun):
            check_instruction("浇上排最右三株", Intent(3, "any", "right"))

    def test_unsupported_boundaries_and_tie_breaking(self):
        for text in ("禁止浇上排最右三株", "给第三排浇三株", "给上排1.5株浇水", "浇2到5株"):
            with self.assertRaises(StopRun):
                check_instruction(text, Intent(5 if "5" in text else 3, "A", "right"))
        self.assertEqual(target_pool(sample(), Intent(2, "any", "nearest")), ["A6", "A5"])

    def test_do_not_replace_wet_targets(self):
        farm = sample()
        farm.state.crops[67, 18] = ("472", True)
        with self.assertRaises(StopRun):
            target_pool(farm, Intent(3, "A", "right"))

    def test_response_validation(self):
        self.assertEqual(parse(answer(), 1, ["A9"]).target, "A9")
        for result in (answer(observation_id=2), answer(quantity=True), answer(action="move"),
                       answer(quantity=6), answer(target="B1"), answer(target="A9%use"),
                       answer(extra=0), answer(reason="\x1b"), answer(action="stop", target="NONE", quantity=0),
                       replace(answer(), finish_reason="length"), replace(answer(), content="{}")):
            with self.assertRaises(StopRun):
                parse(result, 1, ["A9"])
