from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from openai import APITimeoutError

from agent.llm.bailian import MODEL, Bailian, estimated_cost, project_key
from runtime.errors import StopRun


class ModelTests(TestCase):
    def test_only_project_key(self):
        with TemporaryDirectory() as root:
            env = Path(root) / ".env"
            with patch("agent.llm.bailian.ENV_FILE", env):
                with self.assertRaises(StopRun):
                    project_key()
                env.write_text('OTHER=unused\nALIYUN_API_KEY="example"  # test\n')
                self.assertEqual(project_key(), "example")
                env.write_text("ALIYUN_API_KEY=\n")
                with self.assertRaises(StopRun):
                    project_key()

    def test_request_no_retry_and_usage(self):
        with patch("agent.llm.bailian.project_key", return_value="example"), patch("agent.llm.bailian.OpenAI") as sdk:
            model = Bailian()
            self.assertEqual(sdk.call_args.kwargs["max_retries"], 0)
            self.assertEqual(sdk.call_args.kwargs["timeout"], 15)
            sdk.call_args.kwargs["http_client"].close()
            send = model.client.chat.completions.create
            choice = SimpleNamespace(message=SimpleNamespace(content="{}"), finish_reason="stop")
            send.return_value = SimpleNamespace(choices=[choice], usage=SimpleNamespace(
                prompt_tokens=1500, completion_tokens=100))
            self.assertEqual(model.complete({"model": MODEL}).cost_yuan, 0.00038)
            send.side_effect = APITimeoutError(request=None)
            with self.assertRaisesRegex(StopRun, "超时"):
                model.complete({"model": MODEL})
            self.assertEqual(send.call_count, 2)

    def test_rate_thresholds(self):
        self.assertEqual(estimated_cost(MODEL, 32000, 0), 0.0064)
        self.assertEqual(estimated_cost(MODEL, 32001, 0), 0.0192006)
        self.assertIsNone(estimated_cost("unknown", 1, 2))
