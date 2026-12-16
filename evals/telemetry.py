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

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


def attach_telemetry(mod) -> RunMetrics:
    """无侵入包装 Anthropic client，自动采集每次推理的 Token 与工具轨迹"""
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
    """在隔离工作区执行单元测试，以退出码 0 作为客观通过依据"""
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