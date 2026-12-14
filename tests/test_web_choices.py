"""用真实任务记忆、模板选项和模拟农场核对网页后续操作。"""

from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from agent.runners import care as care_runner
from agent.runners import watering
from tests.test_batch import reply as water
from tests.test_care_runner import MixedFarm
from tests.test_care_runner import reply as care
from tests.test_runner import SimFarm
from web.app import HOST, create_app


class WebChoiceTests(TestCase):
    def panel(self, farm):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.farm = farm
        for module, reply in ((watering, water), (care_runner, care)):
            ctx.enter_context(patch.object(module, "Bailian", return_value=Mock(complete=Mock(side_effect=reply))))
        ctx.enter_context(patch("time.sleep"))
        ctx.enter_context(patch("builtins.print"))
        ctx.enter_context(patch("builtins.input", side_effect=AssertionError("面板不能读取终端")))
        ctx.enter_context(patch("agent.llm.bailian.project_key", side_effect=AssertionError("不读取真实配置")))
        app = create_app(farm, Path(ctx.enter_context(TemporaryDirectory())))
        self.service = app.state.panel
        self.client = ctx.enter_context(TestClient(app, base_url="http://" + HOST))

    def submit(self, payload, status):
        response = self.client.post("/api/tasks", json=payload)
        self.assertEqual(response.status_code, 202, response.text)
        self.service.worker.join(timeout=5)
        task = self.client.get("/api/tasks/current").json()["task"]
        self.assertEqual(task["status"], status, task)
        return task

    def run_text(self, text, status="success"):
        response = self.client.post("/api/tasks/prepare", json={"text": text})
        self.assertEqual(response.status_code, 200, response.text)
        return self.submit({"token": response.json()["token"]}, status)

    def test_v3_does_not_expand_before_a_new_choice(self):
        self.panel(SimFarm())
        self.run_text("浇上排最右三株")
        before = self.farm.observe()
        offer = self.run_text("浇上排最右三株", "choice")
        self.assertEqual(self.farm.observe(), before)
        self.assertEqual(len(offer["choices"]), 3)
        token = {"token": offer["token"], "choice": 0}
        result = self.submit(token, "success")
        self.assertEqual(result["watered"], 3)
        self.assertEqual(self.client.post("/api/tasks", json=token).status_code, 409)
        self.assertEqual(self.farm.raw["WaterLeft"], 34)

    def test_v4_choice_only_waters_dry_seedlings(self):
        self.panel(MixedFarm())
        self.run_text("只收获上排的防风草")
        before = self.farm.observe()
        offer = self.run_text("继续", "choice")
        self.assertEqual(self.farm.observe(), before)
        self.assertEqual(offer["choices"][1], "只给缺水幼苗浇水")
        result = self.submit({"token":offer["token"], "choice":1}, "success")
        self.assertEqual((result["harvested"], result["watered"]), (0, 4))
        state = self.client.get("/api/state").json()
        self.assertEqual((state["harvest"], state["thirsty"]), (4, 0))

    def test_choice_cannot_be_applied_to_another_farm_state(self):
        self.panel(SimFarm())
        self.run_text("浇上排最右三株")
        offer = self.run_text("浇上排最右三株", "choice")
        self.farm.player["Stamina"] -= 2
        before = self.farm.observe()
        response = self.client.post("/api/tasks", json={"token":offer["token"], "choice":1})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.farm.observe(), before)
