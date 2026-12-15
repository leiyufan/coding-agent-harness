#!/usr/bin/env python3
"""
s05_todo_write.py - TodoWrite

The model tracks its progress through a TodoManager. After three rounds
without an update, the harness adds a reminder alongside the tool results.

    +----------+      +-------+      +--------------+
    |   User   | ---> |  LLM  | ---> | Tools        |
    |  prompt  |      |       |      | + todo_write |
    +----------+      +---^---+      +------+-------+
                          |                 | update
                          |          +------v----------+
                          |          | TodoManager     |
                          |          | [ ] pending     |
                          |          | [>] in progress |
                          |          | [x] completed   |
                          |          +------+----------+
                          | tool_result     |
                          +-----------------+

              rounds_since_todo >= 3 -> add <reminder>
"""

import ast
import json
import os
import re
import subprocess
from pathlib import Path

try:
    import readline
    readline.parse_and_bind('set bind-tty-special-chars off')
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

# s05 change: SYSTEM prompt adds planning guidance
ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax, and prefer dedicated file tools for file operations"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)
SYSTEM = (
    f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
    "Before starting any multi-step task, use todo_write to plan your steps. "
    "Update status as you go."
)


# -- Tool implementations from s02-s04 --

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


# -- New in s05: structured state the model updates --

class TodoManager:#你可以把它理解成一个专门负责管理任务的工具箱。为什么要单独创建一个类？因为任务管理需要完成多件事：保存任务。更新任务状态。检查任务是否合法。展示任务进度。把这些功能放在一起，比散落在 Agent Loop 中更容易维护。
    def __init__(self):#创建 TodoManager 对象时自动执行。
        self.items: list[dict] = []#这是非常重要的一行。self.items 是用来保存任务的列表。
# 例如        self.items = [
#     {"content": "读取文件", "status": "completed"},
#     {"content": "修改代码", "status": "in_progress"},
#     {"content": "运行测试", "status": "pending"}
# ]
#更新任务列表
    def update(self, todos: list | str) -> str:#todos：模型传进来的任务列表。list | str：允许传入列表或者字符串。
        if isinstance(todos, str):#判断传入的是什么类型isinstance() 用来判断对象属于什么类型。如果模型传进来的是字符串，就需要解析。
            try:#这里新增了两个值得记忆的函数。
                todos = json.loads(todos)#	把 JSON 字符串转换成 Python 对象
            except json.JSONDecodeError:
                try:
                    todos = ast.literal_eval(todos)#	安全地解析 Python 字面量表达式就会变成真正的 Python 列表：
                except (SyntaxError, ValueError) as e:
                    raise ValueError("todos must be a list or JSON array string") from e

        if not isinstance(todos, list):#检查是不是列表，如果传进来的不是列表，就报错。
            raise ValueError("todos must be a list")
        if len(todos) > 20:#限制最多 20 个任务
            raise ValueError("Max 20 todos allowed")#防止模型一次生成过多任务。
#创建临时列表
        validated = []#保存已经检查通过的任务。
        in_progress_count = 0#统计当前有多少个正在执行的任务。
        for index, todo in enumerate(todos):#遍历每个任务 enumerate() 同时返回：index：当前任务的下标。todo：当前任务的字典。
            if not isinstance(todo, dict):#确保每个任务都是字典。
                raise ValueError(f"todos[{index}] must be an object")

            content = str(todo.get("content", "")).strip()#这里的 get() 是字典的方法。意思是：取出任务的 content，如果没有就使用空字符串。strip() 用来去掉首尾空格。
            status = str(todo.get("status", "pending")).lower()#获取任务状态。如果没有提供状态，默认是 pending。lower() 将字符串转换成小写。
            if not content:#检查任务是否合法
                raise ValueError(f"todos[{index}] requires content")#任务内容不能为空。
            if status not in ("pending", "in_progress", "completed"):#状态只能是三种：pending待执行in_progress	正在执行completed	已完成
                raise ValueError(f"todos[{index}] has invalid status '{status}'")
            if status == "in_progress":#如果任务正在执行，计数器加一。
                in_progress_count += 1
            validated.append({"content": content, "status": status})

        if in_progress_count > 1:#保证同一时间只能有一个任务处于执行状态。这是为了让任务进度更加明确。
            raise ValueError("Only one todo can be in_progress at a time")

        self.items = validated#最后真正更新任务这两行是整个 update() 的核心。第一行：把检查通过的新任务列表替换旧列表。第二行：调用 render()，把任务列表转换成方便阅读的字符串并返回。
        return self.render()

    def render(self) -> str:#如果没有任务，就返回 No todos.
        if not self.items:
            return "No todos."

        lines = []#如果没有任务，就返回 No todos.
        for todo in self.items:#这里使用字典映射状态与显示符号。
            marker = {#这里使用字典映射状态与显示符号。
                "pending": "[ ]",
                "in_progress": "[>]",
                "completed": "[x]",
            }[todo["status"]]
            lines.append(f"{marker} {todo['content']}")#把任务内容添加到显示列表。

        done = sum(todo["status"] == "completed" for todo in self.items)#sum() 可以对布尔值求和：所以它实际上是在统计完成了多少个任务。
        lines.append(f"\n({done}/{len(self.items)} completed)")#将完成情况添加到末尾，并用 "\n".join() 把列表中的字符串拼接成多行文本。
        return "\n".join(lines)


TODO = TodoManager()#这里是真正创建对象。

def run_todo_write(todos: list | str) -> str:#这段代码完成三件事：调用 TODO.update() 更新任务。如果出错，返回错误信息。打印任务列表，同时把任务列表返回给模型。
    try:
        output = TODO.update(todos)
    except ValueError as e:
        return f"Error: {e}"
    print(f"\n\033[33m## Current Tasks\033[0m\n{output}")
    return output

TOOLS = [#注册新工具：模型如何使用 todo_write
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
    # s05: new tool
    {"name": "todo_write", "description": "Create and manage a task list for your current coding session.",
     "input_schema": {"type": "object", "properties": {"todos": {"type": "array", "maxItems": 20, "items": {"type": "object", "properties": {"content": {"type": "string", "minLength": 1}, "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]}}, "required": ["content", "status"]}}}, "required": ["todos"]}},
]#这里的 enum 表示只允许这三个值。

TOOL_HANDLERS = {#这一步将模型的工具名称和 Python 函数对应起来。
    "bash": run_bash, "read_file": run_read, "write_file": run_write,
    "edit_file": run_edit, "glob": run_glob, "todo_write": run_todo_write,
}


# -- Hook system from s04 --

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
    """PreToolUse: s03 permission logic, registered as an s04 hook."""
    if block.name == "bash":
        command = block.input.get("command", "")
        for pattern in DENY_LIST:
            if pattern in command:
                print(f"\n\033[31m[blocked] '{pattern}'\033[0m")
                return "Permission denied by deny list"
        if contains_destructive_command(command) or any(
            keyword in command for keyword in DESTRUCTIVE
        ):
            print(f"\n\033[33m[permission] Potentially destructive command\033[0m")
            print(f"   Tool: {block.name}({block.input})")
            choice = input("   Allow? [y/N] ").strip().lower()
            if choice not in ("y", "yes"):
                return "Permission denied by user"
    if block.name in ("read_file", "write_file", "edit_file"):
        path = block.input.get("path", "")
        if not (WORKDIR / path).resolve().is_relative_to(WORKDIR):
            print(f"\n\033[33m[permission] Access outside workspace\033[0m")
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
    """UserPromptSubmit: log working directory."""
    print(f"\033[90m[HOOK] UserPromptSubmit: working in {WORKDIR}\033[0m")
    return None

def summary_hook(messages: list):
    """Stop: print tool call count."""
    tool_count = sum(1 for m in messages
                     for b in (m.get("content") if isinstance(m.get("content"), list) else [])
                     if isinstance(b, dict) and b.get("type") == "tool_result")
    print(f"\033[90m[HOOK] Stop: session used {tool_count} tool calls\033[0m")
    return None

register_hook("UserPromptSubmit", context_inject_hook)
register_hook("PreToolUse", permission_hook)
register_hook("PreToolUse", log_hook)
register_hook("PostToolUse", large_output_hook)
register_hook("Stop", summary_hook)


# -- Agent loop with the reminder counter --

def agent_loop(messages: list):#每次进入 Agent Loop，计数器从 0 开始。
    rounds_since_todo = 0#这一章第二个最重要的新增机制前面我们讲的是任务列表如何保存。现在要解决另一个问题：如果模型列完计划后，执行了很久，却忘记更新任务状态怎么办？
    while True:
        response = client.messages.create(
            model=MODEL, system=SYSTEM, messages=messages,
            tools=TOOLS, max_tokens=8000,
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

        results = []#保存本轮工具执行结果。
        used_todo = False#记录本轮是否使用过 todo_write
        for block in tool_calls:#遍历模型本轮要求调用的所有工具。
            blocked = trigger_hooks("PreToolUse", block)
            if blocked:#如果本轮调用了 todo_write，就将标志设为 True。
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": str(blocked)})
                continue

            handler = TOOL_HANDLERS.get(block.name)
            try:
                output = handler(**block.input) if handler else f"Unknown: {block.name}"
            except Exception as e:
                output = f"Error: {e}"

            trigger_hooks("PostToolUse", block, output)

            if block.name == "todo_write":
                used_todo = True

            results.append({"type": "tool_result", "tool_use_id": block.id,
                            "content": str(output)})

        rounds_since_todo = 0 if used_todo else rounds_since_todo + 1#使用了 todo_write：计数器清零。没有使用 todo_write：计数器加一。
        if rounds_since_todo >= 3:#如果连续三个工具调用轮次没有更新 TODO，就向模型发送提醒。
            results.append({"type": "text",
                            "text": "<reminder>Update your todos.</reminder>"})
            rounds_since_todo = 0
#注意：这里统计的是模型返回的工具调用轮次，不是单个工具的数量。
        messages.append({"role": "user", "content": results})


if __name__ == "__main__":
    print("s05: TodoWrite - plan before execution")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s05 >> \001\033[0m\002")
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
# 模型决定调用 todo_write


# TOOL_HANDLERS

# 根据工具名称找到 run_todo_write


# run_todo_write(todos)

# 接收模型提供的任务列表


# TODO.update(todos)

# 解析、校验、保存


# TODO.render()

# 生成任务状态字符串


# return output

# 返回给 Agent Loop


# messages.append()

# 把结果交还模型