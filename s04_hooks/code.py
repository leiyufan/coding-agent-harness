#!/usr/bin/env python3
"""
s04_hooks.py - Hooks

Hooks run callbacks at fixed points in the agent loop:

    User prompt
         |
         v
    UserPromptSubmit
         |
         v
    +----------+      +-------+      +------------+      +-------+
    | messages | ---> |  LLM  | ---> | PreToolUse | ---> | Tool  |
    +----------+      +---+---+      | permission |      +---+---+
         ^                | stop     | log        |          |
         |                v          +------------+          v
         |            Stop hook                         PostToolUse
         |                                               |
         +---------------- tool_result ------------------+
"""

import os
import re
import subprocess
from pathlib import Path

try:
    import readline
    readline.parse_and_bind('set bind-tty-special-chars off')
    readline.parse_and_bind('set input-meta on')
    readline.parse_and_bind('set output-meta on')
    readline.parse_and_bind('set convert-meta off')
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
SYSTEM = (
    f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
    "Use tools to solve tasks. Act, don't explain."
)


# -- From s02-s03: tool implementations --

def run_bash(command: str) -> str:
    try:
        r = subprocess.run(command, shell=True, cwd=WORKDIR,
                           capture_output=True, text=True, errors="replace", timeout=120)
        out = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"

def run_read(path: str, limit: int | None = None) -> str:
    try:
        file_path = (WORKDIR / path).resolve()
        lines = file_path.read_text(encoding="utf-8").splitlines()
        if limit and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)
    except Exception as e:
        return f"Error: {e}"

def run_write(path: str, content: str) -> str:
    try:
        file_path = (WORKDIR / path).resolve()
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"

def run_edit(path: str, old_text: str, new_text: str) -> str:
    try:
        file_path = (WORKDIR / path).resolve()
        text = file_path.read_text(encoding="utf-8")
        if old_text not in text:
            return f"Error: text not found in {path}"
        file_path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"

def run_glob(pattern: str) -> str:
    import glob as g
    try:
        matches = sorted({
            match for match in g.glob(
                pattern, root_dir=WORKDIR, recursive=True)
            if (WORKDIR / match).resolve().is_relative_to(WORKDIR)
        })
        shown = matches[:200]
        if len(matches) > 200:
            shown.append("... (more matches omitted; narrow the pattern)")
        return "\n".join(shown) if shown else "(no matches)"
    except Exception as e:
        return f"Error: {e}"

TOOLS = [
    {"name": "bash", "description": "Run a shell command.",
     "input_schema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}},
    {"name": "read_file", "description": "Read file contents.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "limit": {"type": "integer"}}, "required": ["path"]}},
    {"name": "write_file", "description": "Write content to a file.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}},
    {"name": "edit_file", "description": "Replace exact text in a file once.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, "required": ["path", "old_text", "new_text"]}},
    {"name": "glob", "description": "Find files matching a glob pattern; ** matches recursively.",
     "input_schema": {"type": "object", "properties": {"pattern": {"type": "string"}}, "required": ["pattern"]}},
]

TOOL_HANDLERS = {
    "bash": run_bash, "read_file": run_read, "write_file": run_write,
    "edit_file": run_edit, "glob": run_glob,
}


# -- New in s04: hook system (s03 permission logic now uses hooks) --
#HOOKS —— 钩子注册表UserPromptSubmit：用户提交任务时触发。PreToolUse：工具执行之前触发。PostToolUse：工具执行之后触发。和Stop：Agent 准备结束时触发。四个列表最开始都是空的，后面会往里面注册函数。
HOOKS = {"UserPromptSubmit": [], "PreToolUse": [], "PostToolUse": [], "Stop": []}
#register_hook —— 注册函数
def register_hook(event: str, callback):#event：指定在哪个事件触发。 callback：指定触发时执行哪个函数。它只是一个普通的函数参数，专门用来接收其他函数，把其它的函数加到里面来
#register_hook("PreToolUse", permission_hook)意思是：把 permission_hook 注册到工具执行前的事件中。注意：这里没有执行 permission_hook，只是保存函数。
    HOOKS[event].append(callback)#注意：这里没有执行 permission_hook，只是保存函数。
#trigger_hooks —— 触发函数，这里是这个地方最重要的内容啊
def trigger_hooks(event: str, *args):
    for callback in HOOKS[event]:#HOOKS[event]	找到对应事件的函数列表 for callback	逐个遍历注册的函数
        result = callback(*args)#callback(*args)	执行回调函数这就是回调：之前保存函数，现在到了指定事件发生的时候，再调用这些函数。result 不是固定的数据类型，它接收的是被调用函数的返回值。
        if result is not None:  # A hook result blocks this tool call.result is not None	判断是否返回了拦截结果
            return result#	有结果就立即停止后续 Hook立即返回这个结果，不再执行后面的 Hook。
    return None#全部执行完，没有拦截Hook 返回 None说明这个 Hook 没有拦截，继续检查下一个 Hook。


# s03 permission check logic, now wrapped as a hook
DENY_LIST = ["rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if="]
DESTRUCTIVE_COMMAND_WORD = re.compile(
    r"(?i)(?:^|[;&|()\n])\s*(?:rm|del)(?=\s|$|[;&|()])"
)
DESTRUCTIVE = ["rm ", "> /etc/", "chmod 777"]


def contains_destructive_command(command: str) -> bool:#在命令字符串中搜索符合正则表达式的内容。如果找到匹配结果，就返回匹配对象。如果没有找到，就返回 None。把结果转换为布尔值。
    return bool(DESTRUCTIVE_COMMAND_WORD.search(command))

#定义权限检查函数。
def permission_hook(block):#block 是模型返回的工具调用对象。
    """PreToolUse: s03 check_permission() logic moved here."""
    #模型调用工具时，返回的工具调用对象包含：block.name block.input这里的 block 就是模型返回的工具调用信息。
    if block.name == "bash":#判断模型是不是要调用 Bash 工具。
        command = block.input.get("command", "")#从工具参数中取出命令。如果没有 command 这个键，就返回空字符串。
        for pattern in DENY_LIST:#遍历硬拒绝列表。
            if pattern in command:#检查危险关键词是否出现在命令中。
                print(f"\n\033[31m[blocked] '{pattern}'\033[0m")#打印红色的拒绝提示。
                return "Permission denied by deny list"#返回拒绝信息，结束权限检查。
        if contains_destructive_command(command) or any(#检查是否包含危险命令，或者是否命中其他危险关键词。
            kw in command for kw in DESTRUCTIVE#遍历危险关键词，只要有一个匹配，any() 就返回 True。
        ):
            print(f"\n\033[33m[permission] Potentially destructive command\033[0m")#打印黄色的危险操作提醒。
            print(f"   Tool: {block.name}({block.input})")#把当前工具名称和参数打印出来，让用户知道 Agent 准备执行什么。
            choice = input("   Allow? [y/N] ").strip().lower()#等待用户输入。input()：获取输入。.strip()：删除首尾空格。.lower()：转换为小写。
            if choice not in ("y", "yes"):#如果输入的不是 y 或 yes。返回拒绝信息。如果用户输入 y 或 yes，就继续执行。
                return "Permission denied by user"
    if block.name in ("read_file", "write_file", "edit_file"):#检查是不是文件工具。
        path = block.input.get("path", "")#获取文件路径。
        if not (WORKDIR / path).resolve().is_relative_to(WORKDIR):#判断文件是否在工作目录之外。
            print(f"\n\033[33m[permission] Access outside workspace\033[0m")#打印工作区外访问警告。
            print(f"   Tool: {block.name}({block.input})")#打印工具和参数。
            choice = input("   Allow? [y/N] ").strip().lower()#再次询问用户。
            if choice not in ("y", "yes"):#如果用户没有明确输入 y 或 yes。
                return "Permission denied by user"#拒绝执行。
    return None#所有检查通过，没有拦截。
#记录工具调用
def log_hook(block):#定义工具调用日志函数，接收工具调用对象。
    """PreToolUse: log every tool call."""
    args_preview = str(list(block.input.values())[:2])[:60]#block.input.values()：取出字典里的所有参数值。list(... )[:2]：转换成列表，只取前两个。str(... )[:60]：转换成字符串，只保留前 60 个字符。
    print(f"\033[90m[HOOK] {block.name}({args_preview})\033[0m")#打印工具名称和参数预览。
    return None#日志记录完毕，不拦截工具执行。

def large_output_hook(block, output):#接收两个参数block：工具调用对象。output：工具执行结果。
    """PostToolUse: warn on large output."""
    if len(str(output)) > 100000:#判断输出字符串是否超过 100000 个字符。
        print(f"\033[33m[HOOK] Large output from {block.name}: {len(str(output))} chars\033[0m")#如果超过限制，就打印警告。
    return None#不拦截。注意：这段代码只是报警，不会真正限制输出长度。

# UserPromptSubmit hook: log user input before it reaches the LLM
def context_inject_hook(query: str):#接收用户提交的问题。
    print(f"\033[90m[HOOK] UserPromptSubmit: working in {WORKDIR}\033[0m")#打印当前工作目录。
    return None#不拦截。注意：这个示例实际上没有修改模型上下文，只打印了信息。

# Stop hook: print summary when loop is about to exit
def summary_hook(messages: list):#定义结束统计函数。接收整个对话历史 messages。
    tool_count = sum(1 for m in messages#创建变量 tool_count。使用 sum() 统计工具结果数量 for m in messages 表示遍历每一条对话消息。
                     for b in (m.get("content") if isinstance(m.get("content"), list) else [])#取出每条消息的 content。如果 content 是列表，就遍历这个列表。否则使用空列表。isinstance() 是判断数据类型的函数。
                     if isinstance(b, dict) and b.get("type") == "tool_result")#这里有两个条件：b 必须是字典。字典中的 type 必须等于 tool_result。符合条件就计数。
    print(f"\033[90m[HOOK] Stop: session used {tool_count} tool calls\033[0m")#打印本次任务的工具调用结果数量。
    return None#统计完成，不阻止 Agent 结束。
#注册所有 Hook
register_hook("UserPromptSubmit", context_inject_hook)#用户提交任务时，执行 context_inject_hook。
register_hook("PreToolUse", permission_hook)#工具执行前，先检查权限。
register_hook("PreToolUse", log_hook)#工具执行前，再记录日志。
register_hook("PostToolUse", large_output_hook)#工具执行后，检查输出大小。
register_hook("Stop", summary_hook)#Agent 准备结束时，统计工具调用次数。


# -- Agent loop: same structure as s03, but no hard-coded check --
# s03: if not check_permission(block): ...
# s04: if trigger_hooks("PreToolUse", block): ...

def agent_loop(messages: list):
    while True:
        response = client.messages.create(
            model=MODEL, system=SYSTEM, messages=messages,
            tools=TOOLS, max_tokens=8000,
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_calls = [
            block for block in response.content if block.type == "tool_use"
        ]
        if not tool_calls:#判断模型是否没有要求调用工具。
            force = trigger_hooks("Stop", messages)#触发 Stop 事件，把对话历史传进去。
            if force:#检查 Stop Hook 有没有返回真值。
                messages.append({"role": "user", "content": force})#如果有返回内容，就把它添加到对话历史。
                continue#不结束 Agent Loop，重新请求模型。
            return#如果没有强制继续，就正常退出。

        results = []
        for block in tool_calls:
            # s04 change: hook replaces hard-coded check_permission()
            blocked = trigger_hooks("PreToolUse", block)#在执行工具之前，触发所有 PreToolUse Hook。
            if blocked:
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": str(blocked)})
                continue
#执行工具
            handler = TOOL_HANDLERS.get(block.name)#根据工具名称，找到对应的 Python 函数。
            output = handler(**block.input) if handler else f"Unknown: {block.name}"#如果找到了函数，就执行它。

            trigger_hooks("PostToolUse", block, output)  # s04: post hook工具执行完成后，触发 PostToolUse。检查输出大小。

            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})#把真正的工具结果添加到结果列表。

        messages.append({"role": "user", "content": results})#把工具结果返回给模型，进入下一轮循环。


if __name__ == "__main__":
    print("s04: Hooks - extension logic on hooks, loop stays clean")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s04 >> \001\033[0m\002")
        except (EOFError, KeyboardInterrupt):
            break
        if not query.strip():
            continue
        if query.strip().lower() in ("q", "exit"):
            break
        trigger_hooks("UserPromptSubmit", query)#用户提交问题时，触发 UserPromptSubmit。
        history.append({"role": "user", "content": query})#将问题保存到对话历史。
        agent_loop(history)#进入 Agent Loop。
        for block in history[-1]["content"]:
            if getattr(block, "type", None) == "text":
                print(block.text)
        print()
