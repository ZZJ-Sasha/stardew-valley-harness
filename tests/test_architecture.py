"""从真实导入语句校验依赖方向。测试不启动 Web 服务、游戏或模型。"""

import ast
import importlib
import subprocess
import sys
from graphlib import TopologicalSorter
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from runtime.paths import ROOT

ALLOWED = {
    "runtime": {"runtime"},
    "game": {"runtime", "game"},
    "agent": {"runtime", "game", "agent"},
    "web": {"runtime", "game", "agent", "web"},
    "main": {"runtime", "game", "agent"},
}


def source_modules():
    yield "main", ROOT / "main.py"
    for package in ALLOWED.keys() - {"main"}:
        for path in (ROOT / package).rglob("*.py"):
            parts = path.relative_to(ROOT).with_suffix("").parts
            yield ".".join(parts[:-1] if parts[-1] == "__init__" else parts), path


def dependencies(path: Path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise AssertionError(f"{path}:{node.lineno} 应使用绝对导入")
            yield node.module
            for item in node.names:
                yield f"{node.module}.{item.name}"


def layer(module: str) -> str:
    # 例如 memory.task 和 memory.journey 属于同一个职责包。
    return ".".join(module.split(".")[:2]) if module.startswith("agent.") else module.split(".")[0]


class ArchitectureTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modules = dict(source_modules())
        cls.imports = {name: set(dependencies(path)) for name, path in cls.modules.items()}

    def test_game_runtime_and_entrypoints_are_independent(self):
        self.assertFalse((ROOT / "watering").exists())
        for name, imports in self.imports.items():
            for target in imports:
                root = target.split(".")[0]
                if root in ALLOWED or root == "watering":
                    self.assertIn(root, ALLOWED[name.split(".")[0]], f"{name} → {target}")
                if name.startswith("web."):
                    self.assertFalse(target.startswith("agent.runners"), f"{name} → {target}")
                if name.startswith(("agent.preflight.", "agent.memory.")):
                    self.assertFalse(
                        target.startswith(("agent.runners", "agent.skills", "agent.llm")),
                        f"{name} → {target}",
                    )

    def test_no_cycles_between_modules_or_responsibility_packages(self):
        modules, layers = TopologicalSorter(), TopologicalSorter()
        for name, imports in self.imports.items():
            for target in imports.intersection(self.modules):
                modules.add(name, target)
                if layer(name) != layer(target):
                    layers.add(layer(name), layer(target))
        modules.prepare()
        layers.prepare()

    def test_every_application_module_is_importable(self):
        for name in sorted(self.modules):
            with self.subTest(module=name):
                importlib.import_module(name)

    def test_external_cwd_and_web_startup_do_not_depend_on_main(self):
        # 新解释器能发现测试进程已缓存模块所掩盖的启动依赖，不读取 .env 文件。
        script = """
import sys
from pathlib import Path
root = Path(sys.argv[1])
sys.path.insert(0, str(root))
from web.app import create_app
assert "main" not in sys.modules
from agent.llm.bailian import ENV_FILE
from runtime import paths
assert paths.ROOT == root and paths.RUNS == root / "runs"
assert ENV_FILE == root / ".env"
"""
        with TemporaryDirectory() as other:
            subprocess.run([sys.executable, "-B", "-c", script, str(ROOT)], cwd=other, check=True)
