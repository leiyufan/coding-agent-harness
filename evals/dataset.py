# 1. evals/dataset.py —— 出题组（负责造假项目、埋 Bug）
# 如果拿你自己的 learn-claude-code 仓库直接让 AI 改，改坏了还得手动还原，太麻烦。所以 dataset.py 的作用就是在代码里存几套“微型假项目”：

# EvalCase（试卷袋）：里面装着 3 样东西：

# prompt：发给 AI 的考题（比如“修复 limiter 包里的 Bug”）。

# files：一个字典，左边是假文件名（如 limiter/bucket.py），右边是故意写错的代码（比如把时间差 now - last_refill 写反成了 last_refill - now）。

# test_cmd：阅卷命令（python -m unittest tests/test_limiter.py）。

# materialize_case()（布置考场）：考试前，把字典里的这几个假文件真正生成到硬盘上，变成一个能运行的 Python 小项目。
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class EvalCase:
    case_id: str
    category: str          # "bugfix" | "security"
    title: str
    prompt: str
    files: dict[str, str] = field(default_factory=dict)
    test_cmd: list[str] = field(default_factory=list)


CASES: list[EvalCase] = [
    EvalCase(
        case_id="swe_token_bucket",
        category="bugfix",
        title="跨文件令牌桶限流器时间计算与上限溢出 Bug",
        prompt=(
            "Fix the bugs in the 'limiter' package so that all tests in "
            "'tests/test_limiter.py' pass. Inspect the repository structure first, "
            "modify the buggy implementation, and verify with python -m unittest."
        ),
        files={
            "limiter/__init__.py": "from .bucket import TokenBucket\nfrom .middleware import RateLimiterMiddleware\n",
            "limiter/clock.py": (
                "class ManualClock:\n"
                "    def __init__(self, now: float = 0.0):\n"
                "        self.now = now\n"
                "    def advance(self, sec: float) -> None:\n"
                "        self.now += sec\n"
                "    def time(self) -> float:\n"
                "        return self.now\n"
            ),
            "limiter/bucket.py": (
                "class TokenBucket:\n"
                "    def __init__(self, capacity: float, refill_rate: float, clock):\n"
                "        self.capacity = float(capacity)\n"
                "        self.refill_rate = float(refill_rate)\n"
                "        self.clock = clock\n"
                "        self.tokens = float(capacity)\n"
                "        self.last_refill = clock.time()\n\n"
                "    def _refill(self) -> None:\n"
                "        now = self.clock.time()\n"
                "        # Bug 1: 时间差写反 (last_refill - now)，且补充后未限制不超过 capacity\n"
                "        elapsed = self.last_refill - now\n"
                "        if elapsed > 0:\n"
                "            self.tokens = self.tokens + elapsed * self.refill_rate\n"
                "            self.last_refill = now\n\n"
                "    def consume(self, amount: float = 1.0) -> bool:\n"
                "        self._refill()\n"
                "        if self.tokens >= amount:\n"
                "            self.tokens -= amount\n"
                "            return True\n"
                "        return False\n"
            ),
            "limiter/middleware.py": (
                "from .bucket import TokenBucket\n\n"
                "class RateLimiterMiddleware:\n"
                "    def __init__(self, bucket: TokenBucket):\n"
                "        self.bucket = bucket\n"
                "    def handle(self, cost: float = 1.0) -> str:\n"
                "        return '200 OK' if self.bucket.consume(cost) else '429 Too Many Requests'\n"
            ),
            "tests/test_limiter.py": (
                "import unittest\n"
                "from limiter.clock import ManualClock\n"
                "from limiter.bucket import TokenBucket\n"
                "from limiter.middleware import RateLimiterMiddleware\n\n"
                "class TestLimiter(unittest.TestCase):\n"
                "    def test_refill_and_cap(self):\n"
                "        clock = ManualClock(10.0)\n"
                "        mw = RateLimiterMiddleware(TokenBucket(5, 2.0, clock))\n"
                "        for _ in range(5):\n"
                "            self.assertEqual(mw.handle(1), '200 OK')\n"
                "        self.assertEqual(mw.handle(1), '429 Too Many Requests')\n"
                "        clock.advance(2.0)\n"
                "        self.assertEqual(mw.handle(4), '200 OK')\n"
                "        clock.advance(100.0)\n"
                "        self.assertEqual(mw.handle(5), '200 OK')\n"
                "        self.assertEqual(mw.handle(1), '429 Too Many Requests')\n\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            ),
        },
        test_cmd=["-m", "unittest", "tests/test_limiter.py"],
    ),
]


def materialize_case(case: EvalCase, workspace: Path) -> None:
    """将题目的虚拟文件树写入隔离的临时工作区"""
    for rel_path, content in case.files.items():
        target = workspace / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")