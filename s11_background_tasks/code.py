#!/usr/bin/env python3
"""
s11_background_tasks.py - Background Tasks

    Main thread                              Background thread
    +------------------------------+         +----------------------+
    | bash(run_in_background=True) | ------> | run command          |
    | return bg_id                 |         | queue result         |
    | continue agent loop          | <------ +----------------------+
    | next turn: collect           |
    +------------------------------+
"""
#新增标准库导入
import atexit#Python 退出清理模块，用来注册程序正常退出时自动执行的函数（防止主程序关了，后台还在跑孤儿进程）
import glob
import os
import re
import signal#系统信号模块，用来捕获外部发来的终止信号（如 SIGTERM），确保异常被杀掉前也能清理后台进程。
import subprocess
import threading#多线程模块，用来创建后台工作线程（Thread）和线程互斥锁（Lock / RLock）
import time#时间模块，在杀死 POSIX 进程组时用于短暂休眠等待（time.sleep(0.05)）
from pathlib import Path

try:
    import readline

    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
except ImportError:
    pass

from anthropic import Anthropic
from dotenv import load_dotenv

load_dotenv(override=True)
if os.getenv("ANTHROPIC_BASE_URL"):
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)

WORKDIR = Path.cwd()
client = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL"))
MODEL = os.environ["MODEL_ID"]

ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax, and prefer dedicated file tools for file operations"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)
#System Prompt 新增指令
SYSTEM = (
    f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
    "Use tools to solve tasks. "
    "Set run_in_background to true only for independent Bash commands."#明确告诉大模型——只有当一条 Bash 命令不依赖当前马上要用的结果（即独立慢操作）时，才把 run_in_background 设为 true；如果下一步立刻要用到这条命令的输出，就老老实实同步执行
)


# -- From s04: tool implementations --
#跨平台进程组管理与防孤儿进程清理
#因为后台命令是在子线程里通过 subprocess.Popen 启动外部程序的，如果命令超时或者用户按 Ctrl+C / q 退出，必须把启动的 shell 及其派生出来的子进程连根拔起
#全局进程登记表与可重入锁
_shell_processes: set[subprocess.Popen] = set()#_shell_processes: set[subprocess.Popen] = set()：创建一个全局集合，专门登记当前所有正在运行的子进程对象
_shell_process_lock = threading.RLock()#创建一个可重入锁（Reentrant Lock）。因为主线程和多个后台线程会同时往 _shell_processes 里添加或删除进程，必须加锁防止多线程同时改集合报错；用 RLock 而不是普通 Lock，是为了防止同一个线程在清理过程中嵌套调用加锁函数时把自己锁死

#跨平台停止进程及其子进程
def _stop_process_group(process: subprocess.Popen):#接收一个正在运行的 subprocess.Popen 进程对象
    """Stop a shell process and its children (cross-platform).

    POSIX uses process-group signals (SIGTERM then SIGKILL). Windows has
    neither ``os.killpg`` nor ``signal.SIGKILL``, so it falls back to
    ``Popen.terminate()`` / ``Popen.kill()``.
    """
    if os.name == "nt":#if os.name == "nt":：判断当前操作系统是不是 Windows（"nt" 代表 Windows）
        for stop in (process.terminate, process.kill):#Windows 没有 Linux 的进程组信号，所以先尝试温和终止（terminate），如果没死再强制强杀（kill）
            if process.poll() is not None:#process.poll() 检查进程是否已经结束；如果不为 None，说明已经退出，直接 return 结束清理
                return
            try:
                stop()#调用 stop() 停止进程；如果进程刚好在此瞬间自己退出了会触发 OSError，捕获后直接返回
            except OSError:
                return
            try:
                process.wait(timeout=0.05)#待 0.05 秒确认它彻底退出；如果超时还没退出（TimeoutExpired），continue 进入下一轮循环升级用 process.kill 强杀。
            except subprocess.TimeoutExpired:
                continue
        return#Windows 分支处理完毕返回

    # SIGKILL is POSIX-only; fall back to SIGTERM on platforms without it.
    for sig in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):#下面是 Linux / macOS（POSIX）分支，先发 SIGTERM（15号礼貌终止信号），再发 SIGKILL（9号强制必杀信号）
        try:
            os.killpg(process.pid, sig)#向整个进程组（Process Group）发送信号，这样不仅杀掉外层的 /bin/sh，连它在里面启动的 npm、pytest 等孙子进程也会一并杀掉；如果进程组已经不存在（ProcessLookupError），捕获异常直接返回
        except (ProcessLookupError, OSError):
            return
        time.sleep(0.05)#给操作系统 50 毫秒时间回收进程，如果 SIGTERM 没杀掉，下一轮循环发 SIGKILL。

#程序退出兜底注册
def _stop_all_shell_processes():#加锁把 _shell_processes 拷贝成列表 processes（避免遍历集合时集合大小变化报错），然后逐个调用 _stop_process_group 全部停掉。
    with _shell_process_lock:
        processes = list(_shell_processes)
    for process in processes:
        _stop_process_group(process)


def _handle_termination_signal(signum, _frame):#当收到系统终止信号时，先清理所有子进程，再按 Linux 惯例抛出 SystemExit(128 + signum) 退出码
    _stop_all_shell_processes()
    raise SystemExit(128 + signum)


atexit.register(_stop_all_shell_processes)#把清理函数注册到 Python 解释器退出钩子上——无论你是输入 q 正常退出还是报错崩溃，退出前都会自动清场。
signal.signal(signal.SIGTERM, _handle_termination_signal)#绑定 SIGTERM 信号处理器。


def _run_bash_process(command: str) -> tuple[str, int | None]:#接收命令字符串 command，返回一个元组 (输出文本, 退出状态码)。同步执行和后台线程执行共用这同一个底层函数。
    process = None
    try:
        # start_new_session (setsid) exists only on POSIX; skip it on Windows.
        popen_kwargs = {} if os.name == "nt" else {"start_new_session": True}#在 Linux / macOS 上传入 start_new_session=True，让新启动的 shell 独立成为一个新进程组的组长（这样前面 os.killpg 才能精准整组杀掉，不会误伤 Python 主进程自己）
        process = subprocess.Popen(
            command,
            shell=True,
            cwd=WORKDIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True, errors="replace",
            **popen_kwargs,
        )#异步启动子进程，把标准输出 stdout 和错误输出 stderr 重定向到管道，errors="replace" 防止 Windows 控制台输出 GBK 乱码字符时解码崩溃。
        with _shell_process_lock:
            _shell_processes.add(process)#加锁把新进程对象加入全局集合 _shell_processes 登记
        stdout, stderr = process.communicate(timeout=120)#阻塞当前线程等待命令跑完并读取全部输出，最多等 120 秒。
        output = (stdout + stderr).strip()
        return (output[:50000] if output else "(no output)"), process.returncode
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)", None#把标准输出和错误输出拼起来去掉首尾空格，截取前 50000 字符，和退出码 process.returncode 一起返回。如果超过 120 秒或系统启动命令报错，返回对应的错误文本，状态码为 None。
    except OSError as error:
        return f"Error: {type(error).__name__}: {error}", None
    finally:
        if process is not None:
            _stop_process_group(process)
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            with _shell_process_lock:
                _shell_processes.discard(process)
#无论命令是正常跑完、超时还是报错，最后必执行清理：停掉残留进程组、等 0.2 秒回收资源，并加锁把它从 _shell_processes 集合中移除（discard）。

def _format_bash_result(output: str, exit_code: int | None) -> str:#如果退出码是 0（成功）或 None（已带 Error: 前缀），直接返回 output
    if exit_code in (0, None):
        return output
    return f"Error: command exited with status {exit_code}\n{output}"#如果是非零错误码（如 1 或 127），在前面加上Error: command exited with status ... 告诉模型命令执行失败了


def run_bash(command: str, run_in_background: bool = False) -> str:#同步调用入口（保留 run_in_background 参数是为了与 TOOLS Schema 参数列表对齐，防止 handler(**block.input) 报参数多余错误）
    return _format_bash_result(*_run_bash_process(command))


def run_read(path: str, limit: int | None = None) -> str:
    try:
        file_path = (WORKDIR / path).resolve()
        lines = file_path.read_text(encoding="utf-8").splitlines()
        if limit and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)
    except Exception as error:
        return f"Error: {error}"


def run_write(path: str, content: str) -> str:
    try:
        file_path = (WORKDIR / path).resolve()
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as error:
        return f"Error: {error}"


def run_edit(path: str, old_text: str, new_text: str) -> str:
    try:
        file_path = (WORKDIR / path).resolve()
        text = file_path.read_text(encoding="utf-8")
        if old_text not in text:
            return f"Error: text not found in {path}"
        file_path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"Edited {path}"
    except Exception as error:
        return f"Error: {error}"


def run_glob(pattern: str) -> str:
    try:
        matches = sorted({
            match
            for match in glob.glob(pattern, root_dir=WORKDIR, recursive=True)
            if (WORKDIR / match).resolve().is_relative_to(WORKDIR)
        })
        shown = matches[:200]
        if len(matches) > 200:
            shown.append("... (more matches omitted; narrow the pattern)")
        return "\n".join(shown) if shown else "(no matches)"
    except Exception as error:
        return f"Error: {error}"


TOOLS = [
    {"name": "bash", "description": "Run a shell command.",
     "input_schema": {"type": "object",
                      "properties": {
                          "command": {"type": "string"},
                          "run_in_background": {"type": "boolean"}},#"run_in_background": {"type": "boolean"}，注意它没有放进 required 列表里——默认不传就是同步执行，只有模型显式传 true 时才走后台分支
                      "required": ["command"]}},
    {"name": "read_file", "description": "Read file contents.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "limit": {"type": "integer"}},
                      "required": ["path"]}},
    {"name": "write_file", "description": "Write content to a file.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "content": {"type": "string"}},
                      "required": ["path", "content"]}},
    {"name": "edit_file", "description": "Replace exact text in a file once.",
     "input_schema": {"type": "object",
                      "properties": {"path": {"type": "string"},
                                     "old_text": {"type": "string"},
                                     "new_text": {"type": "string"}},
                      "required": ["path", "old_text", "new_text"]}},
    {"name": "glob", "description": "Find files matching a glob pattern; ** matches recursively.",
     "input_schema": {"type": "object",
                      "properties": {"pattern": {"type": "string"}},
                      "required": ["pattern"]}},
]

TOOL_HANDLERS = {
    "bash": run_bash,
    "read_file": run_read,
    "write_file": run_write,
    "edit_file": run_edit,
    "glob": run_glob,
}


# -- From s04: hooks and permission checks --

HOOKS = {"UserPromptSubmit": [], "PreToolUse": [], "PostToolUse": [], "Stop": []}


def register_hook(event: str, callback):
    HOOKS[event].append(callback)


def trigger_hooks(event: str, *args):
    for callback in HOOKS[event]:
        result = callback(*args)
        if result is not None:
            return result
    return None


DENY_LIST = ["rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if="]
DESTRUCTIVE_COMMAND_WORD = re.compile(
    r"(?i)(?:^|[;&|()\n])\s*(?:rm|del)(?=\s|$|[;&|()])"
)
DESTRUCTIVE = ["rm ", "> /etc/", "chmod 777"]


def contains_destructive_command(command: str) -> bool:
    return bool(DESTRUCTIVE_COMMAND_WORD.search(command))


def permission_hook(block):
    if block.name == "bash":
        command = block.input.get("command", "")
        for pattern in DENY_LIST:
            if pattern in command:
                print(f"\n\033[31m[blocked] '{pattern}'\033[0m")
                return "Permission denied by deny list"
        if contains_destructive_command(command) or any(
            keyword in command for keyword in DESTRUCTIVE
        ):
            print("\n\033[33m[permission] Potentially destructive command\033[0m")
            print(f"   Tool: {block.name}({block.input})")
            choice = input("   Allow? [y/N] ").strip().lower()
            if choice not in ("y", "yes"):
                return "Permission denied by user"

    if block.name in ("read_file", "write_file", "edit_file"):
        path = block.input.get("path", "")
        if not (WORKDIR / path).resolve().is_relative_to(WORKDIR):
            print("\n\033[33m[permission] Access outside workspace\033[0m")
            print(f"   Tool: {block.name}({block.input})")
            choice = input("   Allow? [y/N] ").strip().lower()
            if choice not in ("y", "yes"):
                return "Permission denied by user"
    return None


def log_hook(block):
    preview = str(list(block.input.values())[:2])[:60]
    print(f"\033[90m[HOOK] {block.name}({preview})\033[0m")
    return None


def large_output_hook(block, output):
    if len(str(output)) > 100000:
        print(
            f"\033[33m[HOOK] Large output from {block.name}: "
            f"{len(str(output))} chars\033[0m"
        )
    return None


def context_inject_hook(query: str):
    print(f"\033[90m[HOOK] UserPromptSubmit: working in {WORKDIR}\033[0m")
    return None


def summary_hook(messages: list):
    tool_count = sum(
        1
        for message in messages
        for block in (
            message.get("content")
            if isinstance(message.get("content"), list)
            else []
        )
        if isinstance(block, dict) and block.get("type") == "tool_result"
    )
    print(f"\033[90m[HOOK] Stop: session used {tool_count} tool calls\033[0m")
    return None


register_hook("UserPromptSubmit", context_inject_hook)
register_hook("PreToolUse", permission_hook)
register_hook("PreToolUse", log_hook)
register_hook("PostToolUse", large_output_hook)
register_hook("Stop", summary_hook)


def call_tool(block) -> str:#把原本写在 execute_tool 里的“查字典调用同步工具函数”单独抽成 call_tool(block)，让 execute_tool 能够清晰地分流“走后台线程”还是“走同步 call_too
    handler = TOOL_HANDLERS.get(block.name)
    try:
        output = handler(**block.input) if handler else f"Unknown: {block.name}"
    except Exception as error:
        output = f"Error: {error}"
    return str(output)


# -- New in s11: background execution --

class BackgroundManager:#这是 s11 最核心的后台任务管理器，负责在多线程环境下安全地启动任务、存放结果和生成通知。
    def __init__(self):#初始化状态仓库与线程锁
        self.tasks: dict[str, dict] = {}#存放正在运行或刚跑完的任务信息字典，键是任务 ID（如 "bg_0001"），值是{"tool_use_id": ..., "command": ..., "status": ...}
        self.results: dict[str, str] = {}#存放后台命令跑完后的输出文本结果，键是任务 ID，值是输出字符串。
        self._ready: list[str] = []#完成队列——只要哪个后台线程把命令跑完了，就把它的 task_id 追加进这个列表，等着主线程下一轮来领走
        self._counter = 0#自增计数器，用来生成 bg_0001、bg_0002 这样递增的编号。
        self._lock = threading.Lock()#互斥锁，保护上面 4 个共享变量不被主线程和后台线程同时读写搞乱。

    def start(self, block) -> str:#登记任务并拉起后台守护线程
        if block.name != "bash":
            raise ValueError("Only Bash commands can run in the background")
        command = block.input.get("command")
        if not isinstance(command, str) or not command.strip():#校验两件事：必须是 bash 工具，且 command 必须是非空字符串
            raise ValueError("Bash command cannot be empty")

        with self._lock:#加锁生成唯一任务 ID：
            self._counter += 1#计数器加 1。
            task_id = f"bg_{self._counter:04d}"#格式化成 4 位补零编号，例如 "bg_0001"。
            self.tasks[task_id] = {
                "tool_use_id": block.id,
                "command": command,
                "status": "running",
            }#把任务信息登记进 self.tasks[task_id]，初始状态设为 "running"。注意：必须在启动线程之前先登记好，否则万一线程跑得太快，瞬间执行完去更新 self.tasks[task_id] 时会找不到这个键

        thread = threading.Thread(
            target=self._run,#指定新线程启动后要执行 _run 方法
            args=(task_id, command),#传给 _run 的参数
            daemon=True,#设为守护线程（Daemon Thread）。意思是如果主程序退出了，不要等这些后台线程，直接随主进程一起销毁
        )
        try:
            thread.start()#真正启动线程（不等待它跑完，立刻往下走！）；万一操作系统线程数耗尽启动失败，加锁把刚才登记的 task_id 删掉并抛出异常。
        except Exception:
            with self._lock:
                self.tasks.pop(task_id, None)
            raise
        print(f"  [background] started {task_id}: {command[:60]}")
        return task_id#在终端打印   [background] started bg_0001: ...，然后立刻把 task_id 返回给主线程

    def _run(self, task_id: str, command: str):#后台工作线程的实际执行逻辑
        try:
            output, exit_code = _run_bash_process(command)
            result = _format_bash_result(output, exit_code)
            status = "completed" if exit_code == 0 else "failed"#调用 _run_bash_process(command) 真正执行命令并等待它结束（最多 120 秒）；然后格式化输出，根据 exit_code == 0 判定状态是 "completed" 还是 "failed"
        except Exception as error:
            result = f"Error: {type(error).__name__}: {error}"
            status = "failed"#捕获任何意外异常，将状态记为 "failed" 并把报错信息存入 result

        with self._lock:#命令跑完后，加锁把结果放进共享信箱
            task = self.tasks.get(task_id)
            if task is None:
                return
            task["status"] = status#更新 task["status"]
            self.results[task_id] = result#把完整输出存入 self.results[task_id]
            self._ready.append(task_id)#把 task_id 追加进完成队列 self._ready，通知主线程“我跑完了，下次循环记得来取”

    def collect(self) -> list[str]:#主线程收集已完成任务并拼装 XML 通知
        with self._lock:#加锁做一次“原子取出并清空”
            ready = []
            for task_id in self._ready:
                task = self.tasks.pop(task_id, None)
                result = self.results.pop(task_id, "")
                if task is not None:
                    ready.append((task_id, task, result))
            self._ready.clear()
#遍历 self._ready 里的所有已完成 ID，用 .pop(task_id, ...) 把它们从 self.tasks 和 self.results 里取出来（取走即删除，防止重复通知），放进局部变量 ready，然后执行 self._ready.clear() 清空完成队列。
        notifications = []#把字符串拼接放到锁外面（第 11 行开始），尽量缩短持锁时间
        for task_id, task, result in ready:
            notifications.append(
                f"<task_notification>\n"
                f"  <task_id>{task_id}</task_id>\n"
                f"  <status>{task['status']}</status>\n"
                f"  <command>{task['command']}</command>\n"
                f"  <summary>{result[:500]}</summary>\n"
                f"</task_notification>"
            )
            print(f"  [background] collected {task_id}: {task['status']}")
        return notifications
#遍历取出的每个已完成任务，把结果包装成结构化的 XML 通知块 `<task_notification>`（输出截取前 500 字符放进 `<summary>`），并在终端打印   [background] collected bg_0001: completed，最后返回所有通知字符串列表 notifications。

#结果注入与工具分流函数
#全局实例与判断函数
BACKGROUND = BackgroundManager()#创建全局唯一的后台管理器实例
background_tasks = BACKGROUND.tasks
background_results = BACKGROUND.results


def should_run_background(tool_name: str, tool_input: dict) -> bool:#只有当工具名是 "bash" 并且参数 run_in_background 严格等于布尔值 True（is True，防止字符串 "true" 或其他真值误触发）时才返回 True。
    return (
        tool_name == "bash"
        and tool_input.get("run_in_background") is True
    )


def start_background_task(block) -> str:
    return BACKGROUND.start(block)


def collect_background_results() -> list[str]:
    return BACKGROUND.collect()


def inject_background_results(messages: list) -> int:#inject_background_results把后台通知无损注入对话历史（重点！）
    notifications = collect_background_results()
    if not notifications:
        return 0

    blocks = [{"type": "text", "text": item} for item in notifications]
    if messages and messages[-1].get("role") == "user":
        content = messages[-1].get("content", "")
        if isinstance(content, list):
            content.extend(blocks)
        else:
            messages[-1]["content"] = [
                {"type": "text", "text": str(content)},
                *blocks,
            ]
    else:
        # Currently unreachable: agent_loop always leaves messages[-1] as a
        # user message, so this branch is never hit in the teaching code.
        # Kept for independent reuse or future wake-up from background tasks.
        messages.append({"role": "user", "content": blocks})
    return len(notifications)
#这一段蕴含着 Anthropic / OpenAI 对话协议的底层规则，面试必考：
# 1.为什么不能把后台结果包装成 tool_result 返回？
# 因为模型当初发起那个后台 bash 调用时，主线程已经立刻给它回了一个带 tool_use_id 的占位 tool_result（否则模型根本没法进入下一轮推理）。API 协议死规定：1 个 tool_use 只能对应 1 个 tool_result，如果再发一个相同 ID 的 tool_result 会直接报 HTTP 400 错误。所以这里只能包装成普通文本块 {"type": "text", "text": item}。
# 2.第 7～15 行 if messages and messages[-1].get("role") == "user": 为什么要把通知合并进最后一条 user 消息里？
# 因为 inject_background_results 是在每轮循环调 LLM 之前执行的：
# 如果是用户刚输入新问题进来，messages[-1] 是用户的文本消息（role == "user"）；
# 如果是刚跑完上一轮工具调用，messages[-1] 是装有 tool_result 的列表消息（role 也是 "user"）。
# API 协议要求对话必须严格按 user 和 assistant 交替排列，不能出现连续两条 role == "user" 的消息！所以代码检查如果末尾已经是 user 消息，就把通知块直接 extend 追加到那条消息的 content 列表里（如果原来的 content 是纯字符串，就先转成列表再合并）。
#

def execute_tool(block) -> str:#主线程分流器
    blocked = trigger_hooks("PreToolUse", block)
    if blocked is not None:
        return str(blocked)
#先在主线程触发 PreToolUse Hook。这一点非常关键——因为 permission_hook 遇到危险命令（如 rm）时会在终端调用 input("Allow? [y/N]") 等你敲键盘确认，这种交互必须在主线程完成，不能丢进后台线程。
    if should_run_background(block.name, block.input):
        try:
            task_id = start_background_task(block)
            output = (
                f"[Background task {task_id} started] "
                "The result will be collected on a later turn."
            )
        except Exception as error:
            output = f"Error: {error}"
    else:
        output = call_tool(block)#第 15～16 行：否则走同步分支 call_tool(block)，原地等命令跑完再返回

    trigger_hooks("PostToolUse", block, output)
    return output#第 18～19 行：触发 PostToolUse Hook 并返回结果。
#如果 should_run_background 为 True，就调用 start_background_task(block) 拉起后台线程并拿到 bg_0001，然后不等待命令跑完，直接返回占位提示字符串
#"[Background task bg_0001 started] The result will be collected on a later turn."
# -- Agent loop --

def agent_loop(messages: list):
    while True:
        inject_background_results(messages)#第 1 轮：模型收到指令，同时发出两个工具调用——bash(command="...", run_in_background=True) 和 glob(pattern="*.py")。execute_tool 瞬间启动后台线程返回 bg_0001 占位符，紧接着同步执行完 glob。
        response = client.messages.create(
            model=MODEL,
            system=SYSTEM,
            messages=messages,
            tools=TOOLS,
            max_tokens=8000,
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_calls = [
            block for block in response.content if block.type == "tool_use"
        ]
        if not tool_calls:
            force = trigger_hooks("Stop", messages)
            if force:
                messages.append({"role": "user", "content": force})
                continue
            return

        results = []
        for block in tool_calls:
            output = execute_tool(block)
            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output,
            })
        messages.append({"role": "user", "content": results})
#第 2 轮：循环回到顶部，调 inject_background_results(messages) 检票。如果后台命令还没跑完，返回 0，模型先处理 glob 的结果；等后台线程跑完把 bg_0001 放进 _ready 后，下一次循环经过 inject_background_results(messages) 就会把 `<task_notification>` 塞进对话，模型立刻看到后台命令的执行结果并做总结。

if __name__ == "__main__":
    print("s11: Background Tasks - explicit background Bash execution")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s11 >> \001\033[0m\002")
        except (EOFError, KeyboardInterrupt):
            break
        if not query.strip():
            continue
        if query.strip().lower() in ("q", "exit"):
            break
        trigger_hooks("UserPromptSubmit", query)
        history.append({"role": "user", "content": query})
        agent_loop(history)
        for block in history[-1]["content"]:
            if getattr(block, "type", None) == "text":
                print(block.text)
        print()
# 如果面试官问你“Agent 执行耗时命令时怎么做到不阻塞主循环？”，直接用下面这三点回答：

# 异步分离与协议对齐（1 tool_use = 1 tool_result）： 耗时的 Shell 命令通过参数显式标记放入后台守护线程执行，主线程立即返回一个带任务 ID 的占位 tool_result 释放控制流，使主循环可以继续并发处理文件读写等轻量工具；后台结果不复用原 tool_use_id，而是在后续推理轮次开始前通过队列收集，包装为独立的文本通知注入最新 user 消息中，严格遵守大模型的消息交替协议。

# 线程安全与权限前置隔离： 后台工作线程与主循环之间通过互斥锁（threading.Lock）保护共享任务状态表与完成队列；同时 PreToolUse 权限校验（如高危命令人工确认 input()）严格留在主线程前置执行，避免后台子线程与标准输入流产生竞争。

# 进程组生命周期管理： 后台命令在独立进程组（POSIX start_new_session）中启动，并配合全局进程登记表、atexit 与 SIGTERM 信号处理器，确保任务超时或主程序退出时能级联终止整个子进程树，避免遗留僵尸进程。