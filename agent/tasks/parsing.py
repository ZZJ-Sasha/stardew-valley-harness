"""各种指令共用的中文数量解析。"""

import re

from runtime.errors import StopRun


def parse_number(s: str) -> int:
    if s.isdecimal():
        return int(s)
    s = s.replace("两", "二")
    digits = "零一二三四五六七八九"
    if len(s) == 1 and s in digits:
        return digits.index(s)
    match = re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", s)
    if match:
        return 10 * digits.index(match[1] or "一") + digits.index(match[2] or "零")
    raise StopRun("请用阿拉伯数字明确数量和资源上限。")
