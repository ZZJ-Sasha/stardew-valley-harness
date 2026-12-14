"""百炼 Chat Completions 客户端。请求体和响应可记录，凭证仅交给 SDK。"""

import re
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from time import monotonic

from dotenv import dotenv_values
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    DefaultHttpxClient,
    OpenAI,
    OpenAIError,
)

from runtime.errors import StopRun

ENV_FILE = Path(__file__).resolve().parents[1] / ".env"
MODEL = "qwen3.7-flash"
BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


def project_key() -> str:
    # 只解析项目自己的指定条目，不展开变量，也不把同文件的其他配置注入进程。
    try:
        with ENV_FILE.open(encoding="utf-8-sig") as source:
            for line in source:
                if re.match(r"^\s*(?:export\s+)?ALIYUN_API_KEY\s*=", line):
                    key = dotenv_values(stream=StringIO(line), interpolate=False).get("ALIYUN_API_KEY")
                    if key and key.strip():
                        return key.strip()
    except (OSError, UnicodeError):
        pass
    raise StopRun("请在项目根目录的 .env 文件中配置 ALIYUN_API_KEY。")


def estimated_cost(model: str, inputs: int, outputs: int) -> float | None:
    # 百炼北京地域每百万 Token 原价，未扣除赠送额度和缓存优惠。
    if model != MODEL:
        return None
    rate_in, rate_out = ((0.2, 0.8) if inputs <= 32000 else
                         (0.6, 2.4) if inputs <= 256000 else (1.2, 4.8))
    return round((inputs * rate_in + outputs * rate_out) / 1_000_000, 8)


@dataclass(frozen=True)
class Response:
    model: str
    content: str
    elapsed_ms: int
    input_tokens: int | None
    output_tokens: int | None
    cost_yuan: float | None
    finish_reason: str


class Bailian:
    def __init__(self):
        # 关闭 SDK 自动重试和跳转，避免超时后重复计费或转发请求。
        self.client = OpenAI(
            api_key=project_key(), base_url=BASE_URL, timeout=15.0, max_retries=0,
            http_client=DefaultHttpxClient(trust_env=False, follow_redirects=False),
        )

    def close(self) -> None:
        self.client.close()

    def complete(self, request: dict) -> Response:
        start = monotonic()
        try:
            reply = self.client.chat.completions.create(**request)
        except APITimeoutError:
            raise StopRun("百炼请求超时，未自动重发。") from None
        except APIStatusError as exc:
            # SDK 异常正文可能包含认证信息，只记录状态码。
            raise StopRun(f"百炼返回 HTTP {exc.status_code}，请核对北京地域密钥、模型权限和额度。") from None
        except APIConnectionError:
            raise StopRun("百炼连接失败，未自动重发。") from None
        except OpenAIError:
            raise StopRun("百炼 SDK 调用失败。") from None
        elapsed = round((monotonic() - start) * 1000)
        if not reply.choices:
            raise StopRun("百炼未返回候选答案。")
        choice = reply.choices[0]
        usage = reply.usage
        model = request["model"]
        inputs, outputs = (usage.prompt_tokens, usage.completion_tokens) if usage else (None, None)
        cost = estimated_cost(model, inputs, outputs) if inputs is not None and outputs is not None else None
        return Response(model, choice.message.content or "", elapsed, inputs, outputs, cost,
                        choice.finish_reason)
