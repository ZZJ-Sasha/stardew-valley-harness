"""各入口共享的可预期中止原因。"""


class StopRun(Exception):
    """本轮必须停止，不得继续发动作。"""


class Unreachable(StopRun):
    """四个站位均明确失败时，外层才可以改选其他作物。"""
