#!/usr/bin/env python3
"""
s06_subagent.py - Subagents

The task tool runs a second agent loop with a fresh message list. Both
loops share the working directory, but only the final text returns to
the parent conversation.

    Parent agent                    Subagent
    +------------------+            +------------------+
    | messages=[...]   |            | messages=[prompt]|
    |                  |   task     |                  |
    | tool: task       | ---------> | own agent loop   |
    |                  |            | base tools only  |
    | tool_result      | <--------- | final text       |
    +------------------+            +------------------+

The subagent has no task tool, so it cannot delegate again.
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
    "Use task for focused exploration or a self-contained subtask."
)
SUB_SYSTEM = (
    f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
    "Complete the given task, then return a concise final answer."
)


# -- Base tools --

def run_bash(command: str) -> str:
    try:
        result = subprocess.run(
            command, shell=True, cwd=WORKDIR,
            capture_output=True, text=True, errors="replace", timeout=120,
        )
        output = (result.stdout + result.stderr).strip()
        return output[:50000] if output else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"


def run_read(path: str, limit: int | None = None) -> str:
    try:
        lines = (WORKDIR / path).resolve().read_text(encoding="utf-8").splitlines()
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
    import glob
    try:
        matches = sorted({
            match for match in glob.glob(
                pattern, root_dir=WORKDIR, recursive=True)
            if (WORKDIR / match).resolve().is_relative_to(WORKDIR)
        })
        shown = matches[:200]
        if len(matches) > 200:
            shown.append("... (more matches omitted; narrow the pattern)")
        return "\n".join(shown) if shown else "(no matches)"
    except Exception as e:
        return f"Error: {e}"


BASE_TOOLS = [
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

BASE_HANDLERS = {
    "bash": run_bash,
    "read_file": run_read,
    "write_file": run_write,
    "edit_file": run_edit,
    "glob": run_glob,
}


# -- Hooks --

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
    """PreToolUse: block denied operations and ask about risky ones."""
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
    """PreToolUse: log every tool call."""
    args_preview = str(list(block.input.values())[:2])[:60]
    print(f"\033[90m[HOOK] {block.name}({args_preview})\033[0m")
    return None


def large_output_hook(block, output):
    """PostToolUse: warn on large output."""
    if len(str(output)) > 100000:
        print(f"\033[33m[HOOK] Large output from {block.name}: {len(str(output))} chars\033[0m")
    return None


def context_inject_hook(query: str):
    """UserPromptSubmit: log the working directory."""
    print(f"\033[90m[HOOK] UserPromptSubmit: working in {WORKDIR}\033[0m")
    return None


def summary_hook(messages: list):
    """Stop: print the number of tool results in this message list."""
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


def execute_tool(block, handlers: dict) -> str:
    blocked = trigger_hooks("PreToolUse", block)
    if blocked:
        return str(blocked)

    handler = handlers.get(block.name)
    try:
        output = handler(**block.input) if handler else f"Unknown: {block.name}"
    except Exception as e:
        output = f"Error: {e}"

    trigger_hooks("PostToolUse", block, output)
    return str(output)


# -- New in s06: a nested agent loop with fresh messages --

SUB_TOOLS = list(BASE_TOOLS)#BASE_TOOLS它保存的是五个基础工具的定义。,这里是将其再复制一份出来它把基础工具列表复制一份，交给子 Agent 使用。这里是浅拷贝，内部的工具定义字典仍然是共享引用，但本程序没有修改这些字典。因为父 Agent 还有一个额外的工具：task但是子 Agent 不应该拥有 task。
#父agent有task，但是子agent就只有工具，否则就会有无限嵌套。- 父 Agent：5 个基础工具 + task。子 Agent：只有 5 个基础工具。
SUB_HANDLERS = dict(BASE_HANDLERS)#这里复制的是工具名称与 Python 函数之间的映射关系。
#记忆：TOOLS 告诉模型有哪些工具，HANDLERS 告诉 Python 如何执行这些工具。

def extract_text(content) -> str:#content是字符串形式因为 DeepSeek API 返回的内容可能包含不同类型的内容块。而父 Agent 最终只需要子 Agent 的文字回答，不需要它的中间思考和工具调用记录。
    if not isinstance(content, list):#isinstance() 用于判断变量属于什么类型。这里判断：content 是不是列表。如果不是，就直接转换成字符串返回
        return str(content)
    return "\n".join(#join() 是字符串拼接方法。这里使用换行符，把多个文本块拼接起来。
        getattr(block, "text", "")#getattr() 用来获取对象的属性。相当于：block.text但如果没有 text 属性，就返回空字符串。
        for block in content#只保留类型为 text 的内容块。因为子 Agent 可能返回：thinking tool_usetext父 Agent 只需要最终文本。
        if getattr(block, "type", None) == "text"#记忆：extract_text() = 从 API 返回的多个内容块中提取文字
    )


def run_subagent(prompt: str) -> str:#最重要的 run_subagent()它的任务就是：接收一个子任务，创建新的对话历史，运行第二个 Agent Loop，最后返回子 Agent 的最终回答。prompt：父 Agent 交给子 Agent 的任务。-> str：最后返回字符串。
    #例如父 Agent 委派：帮我检查项目使用了什么测试框架。这个内容就会成为子 Agent 的 prompt。
    print("\n\033[35m[Subagent started]\033[0m")#打印启动信息[Subagent started]这只是方便观察子 Agent 是否启动。
    messages = [{"role": "user", "content": prompt}]#最重要的一行这一行一定要记住。它创建了一个全新的 messages 列表。例如父 Agent 原本有：
#     parent_messages = [
#     {"role": "user", "content": "检查整个项目"},
#     {"role": "assistant", "content": "我先检查目录"},
#     {"role": "user", "content": "工具返回了文件列表"},
# ]父 Agent 把一个子任务交出去。子 Agent 创建：sub_messages = [
#     {"role": "user", "content": "检查项目使用了什么测试框架"}
# ]父 Agent 的历史没有复制给子 Agent。子 Agent 从自己的任务开始。Fresh Context（全新上下文）。

    for _ in range(30):#这里限制子 Agent 最多进行 30 轮模型请求。防止子 Agent 一直循环，永远不结束。_ 是一个占位变量，表示这里不关心循环次数。
        response = client.messages.create(#子 Agent 调用 LLM
            model=MODEL,
            system=SUB_SYSTEM,
            messages=messages,
            tools=SUB_TOOLS,
            max_tokens=8000,
        )#它们调用的是同一个 DeepSeek 模型，但使用不同的上下文和工具集合。注意：独立上下文不代表独立模型，也不代表独立操作系统进程。
#         参数	父 Agent	子 Agent
#       system	SYSTEM	SUB_SYSTEM
#       messages	父对话历史	全新子对话历史
#       tools	TOOLS	SUB_TOOLS
        messages.append({"role": "assistant", "content": response.content})#保存模型回答把模型的回答保存到子 Agent 自己的消息列表。注意，是子 Agent 的 messages，不是父 Agent 的。

        tool_calls = [#判断是否调用工具
            block for block in response.content if block.type == "tool_use"
        ]
        if not tool_calls:#如果没有工具调用，就触发 Stop Hook。
            force = trigger_hooks("Stop", messages)#如果没有工具调用，就触发 Stop Hook。
            if force:#如果 Hook 返回了额外内容，就把它放进子 Agent 的消息历史，让它继续执行。本项目的 summary_hook 正常情况下返回 None，所以不会强制继续。
                messages.append({"role": "user", "content": force})
                continue
            print("\033[35m[Subagent done]\033[0m")
            return extract_text(response.content) or "(no summary)"#这里非常重要。子 Agent：打印完成信息。提取最终文字。将最终文字返回给调用者。这就是父 Agent 能拿到子 Agent 工作结果的地方。

        results = []#如果模型要求调用工具呢？
        for block in tool_calls:
            output = execute_tool(block, SUB_HANDLERS)#这里使用的是：SUB_HANDLERS，它只包含基础工具。子 Agent 没有 task 工具，所以不会无限嵌套。而不是父 Agent 的：TOOL_HANDLERS
            print(f"  \033[90m[sub] {block.name}: {output[:100]}\033[0m")
            results.append({#将工具执行结果收集起来。
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output,
            })
        messages.append({"role": "user", "content": results})#把结果放回子 Agent 的消息列表。这样子 Agent 就能继续下一轮推理。

    print("\033[35m[Subagent stopped]\033[0m")#如果 30 轮全部用完：返回超时式的停止说明，而不是无限执行。
    return "Subagent stopped after 30 turns without a final answer."


TASK_TOOL = {#task 工具是怎么注册的，告诉模型这里有个task的工具，然后将其进行处理啊
    "name": "task",
    "description": "Run a subagent with fresh conversation context and return its final text.",
    "input_schema": {
        "type": "object",
        "properties": {"prompt": {"type": "string", "minLength": 1}},#告诉模型，调用这个工具时需要提供一个字符串参数。
        "required": ["prompt"],
    },
}

TOOLS = [*BASE_TOOLS, TASK_TOOL]#这里的 * 是列表解包。
TOOL_HANDLERS = {**BASE_HANDLERS, "task": run_subagent}#这里的 ** 是字典解包。它把原来的工具映射和新增加的 task 映射合并。
#最终：这意味着：模型调用 task，Python 就会执行 run_subagent。
# TOOL_HANDLERS = {
#     "bash": run_bash,
#     "read_file": run_read,
#     "write_file": run_write,
#     "edit_file": run_edit,
#     "glob": run_glob,
#     "task": run_subagent,
# }

# -- Parent agent loop --

def agent_loop(messages: list):#父 Agent 是怎么收到结果的父 Agent 仍然使用原来的循环。当模型决定调用 task 时：
    while True:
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
            output = execute_tool(block, TOOL_HANDLERS)#这里使用父 Agent 的工具映射表。Python 找到："task": run_subagent于是执行：run_subagent(prompt)这时候会发生什么？父 Agent 暂停当前工具执行流程。调用 run_subagent()。子 Agent 开始自己的循环。子 Agent 调用工具、获取结果。子 Agent 完成任务，返回最终文本。run_subagent() 返回给父 Agent。然后父 Agent 执行：results.append({
#     "type": "tool_result",
#     "tool_use_id": block.id,
#     "content": output,
# })#这里的 output 就是子 Agent 返回的最终文字。
            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output,
            })
        messages.append({"role": "user", "content": results})#父 Agent 把子 Agent 的最终答案加入自己的对话历史。特别注意：子 Agent 的中间工具调用记录没有被复制到父 Agent 的 messages 中。父 Agent 只看到 task 工具的返回结果。


if __name__ == "__main__":
    print("s06: Subagent - fresh messages, final text returns")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s06 >> \001\033[0m\002")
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
