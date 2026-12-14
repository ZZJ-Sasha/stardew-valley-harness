"""业务预核算与面板对同一帧使用相同的预算，预核算不执行技能或写入进度。"""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agent.memory.production import Checkpoint, ProductionMemory
from agent.memory.session import SessionMemory
from agent.preflight.journey import analyze_journey
from agent.preflight.production import analyze_production
from agent.preflight.watering import analyze_watering
from agent.tasks.production import parse_production
from agent.tasks.watering import parse_task
from game.farm import Farm
from game.observation import inspect
from runtime.errors import StopRun
from tests.test_navigation import frame6
from tests.test_runner import SimFarm
from tests.v5_fixture import frame5
from web.preflight import prepare


class SharedPreflightTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"

    def test_raw_input_is_read_only_and_no_run_is_created(self):
        v3, v5, v6 = SimFarm().observe(), frame5(), frame6()
        v3["WaterLeft"] = 2
        v5["WaterLeft"] = 0
        initial = deepcopy((v3, v5, v6))
        water, grow = "浇上排最右三株", "种五格防风草"
        with patch("agent.llm.bailian.project_key", side_effect=AssertionError("不得读取密钥")), \
                patch("game.adapter.StarDojoAdapter._request", side_effect=AssertionError("不得连接游戏")):
            watering = analyze_watering(parse_task(water), v3, Farm(inspect(v3)), SessionMemory(self.root))
            production = analyze_production(grow, v5, self.root)
            journey = analyze_journey(grow, v6, self.root)
            self.assertEqual(watering.feasible, 2)
            self.assertEqual(production.feasible, 1)  # 仅 B6 已湿
            self.assertEqual((journey.payable, journey.stock_feasible), (60, 2))
            self.assertEqual(prepare(water, v3, self.root).public["feasible"], watering.feasible)
            self.assertEqual(prepare(grow, v5, self.root).public["feasible"], production.feasible)
            self.assertEqual(prepare(grow, v6, self.root).public["stockFeasible"], journey.stock_feasible)
        self.assertEqual((v3, v5, v6), initial)
        self.assertFalse(self.root.exists())

    def test_resume_binds_the_same_locked_plot_and_rejects_unrelated_steps(self):
        raw = frame5()
        text = "在B5种防风草"
        cp = Checkpoint(text, parse_production(text), {"B5": ["plant_seed", "water_crop"]},
                        {"B5": []}, "batch-1", 1)
        memory = ProductionMemory(self.root)
        memory.save(raw, cp)
        original = memory.path.read_bytes()
        for request in (text, "继续种植", "继续"):
            result = analyze_production(request, raw, self.root)
            self.assertEqual(result.kind, "resume")
            self.assertEqual(result.jobs, cp.steps)
            draft = prepare(request, raw, self.root)
            self.assertEqual(draft.public["kind"], result.kind)
            self.assertEqual(draft.public["feasible"], result.feasible)
        for analyze in (analyze_production, prepare):
            with self.assertRaisesRegex(StopRun, "不一致"):
                analyze("继续清理", raw, self.root)
        self.assertEqual(original, memory.path.read_bytes())
