#!/usr/bin/env python3
"""
s03_permission.py - Permission System

Three gates inserted before tool execution:

    Gate 1: Hard deny list (rm -rf /, sudo, ...)
    Gate 2: Rule matching (write outside workspace? destructive cmd?)
    Gate 3: User approval (pause and wait for confirmation)

    +----------+      +-------+      +--------------+      +---------------+
    |   User   | ---> |  LLM  | ---> | Permission   | ---> | Tool Dispatch |
    |  prompt  |      |       |      | 1. deny list |      | execute       |
    +----------+      +---+---+      | 2. rules     |      +-------+-------+
                          ^          | 3. approval  |              |
                          |          +------+-------+              |
                          |                 | deny                 |
                          |                 v                      v
                          |          +-------------------------------+
                          +----------+ tool_result: denied or output |
                                     +-------------------------------+

Only one line added to the agent loop:

    if not check_permission(block):
        continue

Builds on s02 (multi-tool). Usage:

    python s03_permission/code.py
    Needs: pip install anthropic python-dotenv + ANTHROPIC_API_KEY in .env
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
    "Use tools to solve tasks. Do not ask for approval yourself. "
    "For destructive operations, still request the tool call; "
    "the harness will approve or deny before execution."
)


# -- From s02: tool implementations --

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


# -- From s02 (unchanged): tool definitions and dispatch --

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


# -- New in s03: three-gate permission pipeline --

# Gate 1: Hard deny list - always forbidden
DENY_LIST = ["rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if=", "> /dev/sda"]#保存禁止执行的命令特征。

def check_deny_list(command: str) -> str | None:
    for pattern in DENY_LIST:
        if pattern in command:#判断命令是否包含某个特征。
            return f"Blocked: '{pattern}' is on the deny list"
    return None#没有命中拒绝规则。一个值得注意的设计： 硬拒绝只在 block.name == "bash" 时检查，不是对所有工具统一检查。而且它使用简单字符串匹配，并非完整安全机制。
#直接拦截永远不允许执行的命令。

# Gate 2: Rule matching - context-dependent checks
DESTRUCTIVE_COMMAND_WORD = re.compile(#正则表达式：识别删除命令 把正则表达式编译成一个可重复使用的匹配对象。
    r"(?i)(?:^|[;&|()\n])\s*(?:rm|del)(?=\s|$|[;&|()])"
)
#| (?i) | 忽略大小写 | ^ | 字符串开头 [;&|()\n] | 命令分隔符之一 \s* | 零个或多个空白字符 (?:rm\|del) | 匹配 rm 或 del (?=\s\|$\|[;&|()]) | 后面必须是空白、结尾或分隔符

def contains_destructive_command(command: str) -> bool:
    return bool(DESTRUCTIVE_COMMAND_WORD.search(command))#表示在命令字符串中搜索符合正则的内容。把匹配结果转换成布尔值：找到：True 没找到：False

#PERMISSION_RULES：权限规则这是一个列表，里面有两条规则。每条规则都有三个字段：
PERMISSION_RULES = [
    {"tools": ["read_file", "write_file", "edit_file"],#tools	这条规则适用于哪些工具 第一条规则：工作区外的文件访问 表示这条规则适用于三个文件工具。
     "check": lambda args: not (WORKDIR / args.get("path", "")).resolve().is_relative_to(WORKDIR),#check	什么条件下触发规则这里出现一个新知识：字典的 get()把用户提供的路径与工作目录拼接，然后解析为绝对路径。判断路径是否位于工作目录内。在工作目录内：False，不触发规则。在工作目录外：True，触发规则。
     "message": "Writing outside workspace"},#message	触发后显示什么原因
    {"tools": ["bash"],#危险 Bash 命令只针对 Bash 工具。
     "check": lambda args: contains_destructive_command(args.get("command", "")) or#检查是否包含删除命令
     any(kw in args.get("command", "") for kw in ["rm ", "> /etc/", "chmod 777"]),#这里的 any() 表示只要有一个条件成立，就返回 True。这一部分的核心：不同工具可以配置不同的权限判断规则，不需要给每个工具单独写一套完整权限流程
     "message": "Potentially destructive command"},
]

def check_rules(tool_name: str, args: dict) -> str | None:#check_rules()：检查是否命中规则
    for rule in PERMISSION_RULES:
        if tool_name in rule["tools"] and rule["check"](args):
            return rule["message"]
    return None

#ask_user()：用户审批
# Gate 3: User approval - wait for confirmation after rule match
def ask_user(tool_name: str, args: dict, reason: str) -> str:#这个函数负责让用户做最终决定。
    print(f"\n\033[33m[permission] {reason}\033[0m")
    print(f"   Tool: {tool_name}({args})")
    choice = input("   Allow? [y/N] ").strip().lower()#input()：等待输入。strip()：去除首尾空格。lower()：转换为小写。
    return "allow" if choice in ("y", "yes") else "deny"#这是条件表达式：   输入 y 或 yes：允许。其他输入：拒绝。


# Pipeline: all three gates chained因此，check_permission(block) 就是拿到模型的工具调用请求，检查它是否符合权限要求。
def check_permission(block) -> bool:#三道闸门的总控制器 它把前面三个部分串起来。先认识一个重要对象：block假设模型返回了一个工具调用：block.name：模型想调用什么工具。 block.input：模型传给工具的参数。
#     执行顺序：
# 1. 检查硬拒绝
   
#    只对 Bash 命令检查 DENY_LIST。
   
#    命中直接返回 False。
# 2. 检查权限规则
   
#    调用 check_rules()。
   
#    没有命中规则，直接进入最后的放行。
# 3. 询问用户
   
#    如果命中规则，调用 ask_user()。
   
#    用户拒绝则返回 False。
# 4. 最终放行
   
#    返回 True，允许进入工具执行阶段。
    if block.name == "bash":#判断是不是 Bash 工具 只有当模型请求调用的工具是 bash 时，才进入下面的硬拒绝检查。
        reason = check_deny_list(block.input.get("command", ""))#提取 Bash 命令并检查这句可以拆成两部分。block.input.get("command", "")获取命令如果找不到 command，就返回空字符串 ""，而不是直接报 KeyError。
        #前面学过这个函数，它会遍历 DENY_LIST，检查命令是否包含禁止执行的字符串。
        if reason:#命中硬拒绝就直接阻止，这里的 if reason 是 Python 的真假判断。
            print(f"\n\033[31m[blocked] {reason}\033[0m")
            return False#
    reason = check_rules(block.name, block.input)#检查普通权限规则
    if reason:#命中规则后询问用户
        decision = ask_user(block.name, block.input, reason)#如果 check_rules() 返回了原因，就说明操作需要用户审批。
        if decision == "deny":#户拒绝就返回 False
            return False
    return True#返回 True


# -- Agent loop: same as s02, with check_permission() inserted --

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
        if not tool_calls:
            return

        results = []
        for block in tool_calls:
            print(f"\033[36m> {block.name}\033[0m")

            # s03 change: run through permission pipeline before executing
            if not check_permission(block):#如果权限检查返回 False：
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": "Permission denied."})
                continue#向模型返回拒绝结果。过本次循环，不执行工具。 如果权限检查返回 True，就继续执行原来的：

            handler = TOOL_HANDLERS.get(block.name)
            output = handler(**block.input) if handler else f"Unknown: {block.name}"
            print(str(output)[:200])
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})

        messages.append({"role": "user", "content": results})


if __name__ == "__main__":
    print("s03: Permission")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s03 >> \001\033[0m\002")
        except (EOFError, KeyboardInterrupt):
            break
        if not query.strip():
            continue
        if query.strip().lower() in ("q", "exit"):
            break
        history.append({"role": "user", "content": query})
        agent_loop(history)
        for block in history[-1]["content"]:
            if getattr(block, "type", None) == "text":
                print(block.text)
        print()
