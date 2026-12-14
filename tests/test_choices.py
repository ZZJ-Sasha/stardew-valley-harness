from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from unittest import TestCase
from unittest.mock import Mock, patch

from agent.runners.choices import offer
from agent.tasks.watering import Task, parse_task, targets
from game.farm import Farm
from game.models import Observation
from main import terminal_choice
from runtime.recorder import Recorder


def farm(wet):
    crops = {(58 + i, y): ("472", f"{row}{i}" in wet)
             for row, y, count in (("A", 18, 9), ("B", 19, 7)) for i in range(1, count + 1)}
    return Farm(Observation((65, 17), 2, ("Watering Can",), 0, "Watering Can",
                            270 - 2 * len(wet), False, crops, 40 - len(wet), True))


class ChoiceTests(TestCase):
    def setUp(self):
        self.task = parse_task("浇上排最右边三株")
        self.farm = farm({"A7", "A8", "A9"})

    def choose(self, answer, *, tty=True, preview=False):
        self.log = Mock(spec=Recorder)
        with patch("main.sys.stdin") as stdin, patch("builtins.input") as prompt, \
                redirect_stdout(StringIO()) as output:
            stdin.isatty.return_value = tty
            prompt.return_value = answer
            if answer is EOFError:
                prompt.side_effect = EOFError
            result = offer(self.task, self.farm, self.log, preview=preview, choose=terminal_choice)
        self.prompt = prompt
        self.output = output.getvalue()
        return result

    def test_offers_exact_live_choices_and_waits_for_selection(self):
        selected = self.choose("1")
        self.assertEqual(selected, Task("next", "A", "right_to_left", 3))
        self.assertEqual(targets(selected, self.farm).dry, ("A6", "A5", "A4"))
        self.assertIn("水壶剩余 37 份，体力 264 点", self.output)
        self.assertIn("已浇 3 株（A7、A8、A9）", self.output)
        labels = ["继续往左浇三株（A6、A5、A4）", "浇完上排剩余六株", "浇完全部剩余十三株", "结束任务"]
        for i, label in enumerate(labels, 1):
            self.assertIn(f"{i}. {label}", self.output)
        self.log.record.assert_called_once_with("options", choices=labels, selected=1)

    def test_preserves_constraints_for_all_selections(self):
        self.task = replace(self.task, minimum_water=7, minimum_stamina=234, maximum_water=12)
        self.assertEqual(self.choose("1"), replace(self.task, mode="next"))
        self.assertEqual(self.choose("2"), replace(self.task, mode="fill", quantity=None))
        self.assertEqual(self.choose("3"), replace(self.task, mode="fill", scope="all", quantity=None))

    def test_noninteractive_and_preview_only_print_choices(self):
        for params in (dict(tty=False), dict(preview=True)):
            self.assertIsNone(self.choose("1", **params))
            self.assertIn("1. 继续往左", self.output)
            self.assertIn("4. 结束任务", self.output)
            self.prompt.assert_not_called()
            self.assertIsNone(self.log.record.call_args.kwargs["selected"])

    def test_exit_eof_empty_or_invalid_never_expand_scope(self):
        for answer in ("4", EOFError, "", "0", "-1", "1.0", "5", "继续"):
            with self.subTest(answer=answer):
                self.assertIsNone(self.choose(answer))
                self.assertEqual(self.log.record.call_args.kwargs["selected"],
                                 4 if answer == "4" else None)

    def test_next_in_finished_row_offers_only_other_row_or_exit(self):
        self.task = Task("next", "A", "right_to_left", 3)
        self.farm = farm({f"A{i}" for i in range(1, 10)})
        self.assertIsNone(self.choose("2"))
        self.assertEqual(self.log.record.call_args.kwargs["choices"],
                         ["浇完下排剩余七株", "结束任务"])
        self.assertEqual(self.choose("1"), Task("fill", "B", "right_to_left"))

    def test_symmetric_left_and_small_remaining_scope(self):
        self.task = parse_task("浇下排最左边两株")
        self.farm = farm({"B1", "B2", "B4"})
        self.assertEqual(self.choose("1"), Task("next", "B", "left_to_right", 2))
        self.assertIn("继续往右浇两株（B3、B5）", self.output)
        self.farm = farm({"B1", "B2", "B3", "B4", "B5", "B6"})
        self.assertEqual(self.choose("1"), Task("fill", "B", "left_to_right"))
        self.assertNotIn("继续往", self.output)

    def test_ids_middle_alternate_cannot_imply_a_next_batch(self):
        for text in ("浇 A3 和 A5", "浇上排中间三株", "从上排左边隔一株浇一株"):
            self.task = parse_task(text)
            self.farm = farm(targets(self.task, farm(set())).dry)
            self.assertEqual(self.choose("1"), Task("fill", "A", self.task.strategy))
            self.assertNotIn("继续往", self.output)

    def test_no_valid_options_when_fully_watered(self):
        self.farm = farm(farm(set()).dry)
        self.assertIsNone(self.choose("1"))
        self.prompt.assert_not_called()
        self.assertEqual(self.log.record.call_args.kwargs["choices"], ["结束任务"])

    def test_partial_completion_does_not_change_original_scope(self):
        self.farm = farm({"A9"})
        self.assertIsNone(self.choose("1"))
        self.prompt.assert_not_called()
        self.log.record.assert_not_called()
