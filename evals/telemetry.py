# 2. evals/telemetry.py —— 监考老师 + 阅卷机（负责记数据、客观打分）
# 这个文件干两件事，设计得非常巧妙：

# 监考老师 attach_telemetry()（不改主程序也能统计 Token）：

# 遇到的问题：我们想知道 AI 思考了几轮、花了多少 Token，但又不想去改 s15/code.py 的源码（改乱了容易出 Bug）。

# 用的技巧（函数套壳 / Monkey-Patch）：在考试开始前，偷偷把 mod.client.messages.create（发请求给大模型的函数）包了一层外衣。每次 AI 调用大模型，都会先经过这层外衣——外衣顺手把 turns + 1、input_tokens 记在 RunMetrics 小本本上，再把大模型的回答原封不动递给 AI。AI 全程根本不知道自己在被监控。

# 阅卷机 run_unittest()（真刀真枪验收）：

# AI 经常会嘴硬说“我已经修好了”，其实代码还是错的。所以阅卷机不听 AI 怎么说，直接在后台运行 Python 自带的 unittest 测试脚本——只有测试进程返回退出码 0（全部通过），才判为 PASS。
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RunMetrics:
    turns: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    elapsed_sec: float = 0.0
    tools_used: list[str] = field(default_factory=list)
    error_reason: str = ""

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def attach_telemetry(mod) -> RunMetrics:
    """无侵入包装 Anthropic client，采集每轮推理耗时、Token 与工具调用轨迹"""
    metrics = RunMetrics()
    original_create = mod.client.messages.create

    def tracked_create(*args, **kwargs):
        resp = original_create(*args, **kwargs)
        metrics.turns += 1
        usage = getattr(resp, "usage", None)
        if usage:
            metrics.input_tokens += getattr(usage, "input_tokens", 0)
            metrics.output_tokens += getattr(usage, "output_tokens", 0)
        for block in getattr(resp, "content", []):
            if getattr(block, "type", None) == "tool_use":
                metrics.tool_calls += 1
                metrics.tools_used.append(block.name)
        return resp

    mod.client.messages.create = tracked_create
    return metrics


def run_unittest(workspace: Path, test_cmd: list[str]) -> tuple[bool, str]:
    """在隔离工作区执行单元测试，以进程退出码 0 作为客观通过标准"""
    res = subprocess.run(
        [sys.executable, *test_cmd],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = (res.stdout + res.stderr).strip()
    summary = output.splitlines()[-1] if output else "(no output)"
    return res.returncode == 0, summary