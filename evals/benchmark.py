import importlib.util
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
S15_DIR = ROOT / "s15_integrated_harness"
sys.path.insert(0, str(S15_DIR))
sys.path.insert(0, str(ROOT / "evals"))

from dataset import CASES, EvalCase, materialize_case
from telemetry import attach_telemetry, run_unittest


def load_isolated_harness(workspace: Path, enable_repo_map: bool = True):
    """在独立临时目录中加载 s15 运行时，支持动态开关特定模块做消融实验"""
    workspace = workspace.resolve()
    spec = importlib.util.spec_from_file_location(f"s15_bench_{time.time_ns()}", S15_DIR / "code.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    mod.WORKDIR = workspace
    mod.TASKS_DIR = workspace / ".tasks"
    mod.TASKS_ROOT = mod.TASKS_DIR.resolve()
    mod.TASK_LOCK_PATH = mod.TASKS_DIR / ".lock"
    mod.MAILBOX_DIR = workspace / ".mailboxes"
    mod.MAILBOX_ROOT = mod.MAILBOX_DIR.resolve()
    mod.TRANSCRIPT_DIR = workspace / ".transcripts"
    mod.TOOL_RESULTS_DIR = workspace / ".task_outputs" / "tool-results"
    mod.PROMPT_SECTIONS["workspace"] = f"Working directory: {workspace}"

    # 评测模式下自动放行工作区内的 bash 单元测试（路径越界与 DENY_LIST 依然严格拦截）
    mod.CONSOLE.reader = lambda _prompt="": "y"

    if not enable_repo_map:
        mod.BUILTIN_TOOLS = [t for t in mod.BUILTIN_TOOLS if t["name"] != "repo_map"]
        mod.BUILTIN_HANDLERS.pop("repo_map", None)
        mod.PROMPT_SECTIONS["tools"] = mod.PROMPT_SECTIONS["tools"].replace("repo_map", "")

    return mod


def evaluate_case(case: EvalCase, enable_repo_map: bool) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp)
        materialize_case(case, ws)

        # 1. 基线前置校验：确认未修复前测试确实不通过
        pre_passed, _ = run_unittest(ws, case.test_cmd)
        assert not pre_passed, f"Baseline tests already passed for {case.case_id}"

        # 2. 启动隔离 Agent 自主修复
        mod = load_isolated_harness(ws, enable_repo_map=enable_repo_map)
        metrics = attach_telemetry(mod)
        t0 = time.perf_counter()
        messages = [{"role": "user", "content": case.prompt}]
        mod.agent_loop(messages, mod.update_context({}, messages), case.prompt)
        metrics.elapsed_sec = time.perf_counter() - t0

        # 3. 执行隐藏单元测试验收
        passed, summary = run_unittest(ws, case.test_cmd)
        return {
            "passed": passed,
            "turns": metrics.turns,
            "tool_calls": metrics.tool_calls,
            "total_tokens": metrics.total_tokens,
            "elapsed_sec": round(metrics.elapsed_sec, 2),
            "tools_used": metrics.tools_used,
            "summary": summary,
        }


if __name__ == "__main__":
    case = CASES[0]
    print(f"Running A/B Ablation on: {case.title} ...\n")

    baseline = evaluate_case(case, enable_repo_map=False)
    treatment = evaluate_case(case, enable_repo_map=True)

    savings = (1 - treatment["total_tokens"] / max(baseline["total_tokens"], 1)) * 100
    print("| 实验组 | 验收结果 | 推理轮次 | 工具调用 | 总 Token | 耗时 | 工具轨迹 |")
    print("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
    print(f"| 无 repo_map (对照组) | {'PASS' if baseline['passed'] else 'FAIL'} | {baseline['turns']} | {baseline['tool_calls']} | {baseline['total_tokens']:,} | {baseline['elapsed_sec']}s | {', '.join(baseline['tools_used'])} |")
    print(f"| 有 repo_map (实验组) | {'PASS' if treatment['passed'] else 'FAIL'} | {treatment['turns']} | {treatment['tool_calls']} | {treatment['total_tokens']:,} | {treatment['elapsed_sec']}s | {', '.join(treatment['tools_used'])} |")
    print(f"\nToken 节省率: {savings:+.1f}%")