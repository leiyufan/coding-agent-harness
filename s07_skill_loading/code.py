#!/usr/bin/env python3
"""
s07_skill_loading.py - Skill Loading

The system prompt contains a catalog of skill names and descriptions.
The model loads the full SKILL.md only when it calls load_skill.

    skills/                    Startup
    +------------------+       +------------------+
    | code-review/     | ----> | SkillLoader      |
    |   SKILL.md       |       | name + summary   |
    | pdf/             |       +--------+---------+
    |   SKILL.md       |                |
    +------------------+                v
                                 system prompt catalog

    LLM -- load_skill(name) --> full SKILL.md
     ^                              |
     +--------- tool_result --------+
"""

import os
import re
import subprocess
from pathlib import Path

import yaml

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
SKILLS_DIR = WORKDIR / "skills"
client = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL"))
MODEL = os.environ["MODEL_ID"]
ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax, and prefer dedicated file tools for file operations"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)


# -- Skill catalog --

class SkillLoader:##定义一个类，名字叫 SkillLoader它的职责是管理技能：扫描技能,保存技能,信息展,技能目录。根据名字加载完整技能。可以把它理解成一个技能管理器。
    def __init__(self, skills_dir: Path):#初始化函数。skills_dir 是技能目录的位置。
        self.skills_dir = skills_dir#把技能目录保存到对象中。这样后面的 scan() 就知道去哪里寻找技能。
        self.skills: dict[str, dict[str, str]] = {}#创建一个空字典，用来保存所有技能。这里的类型标注：dict[str, dict[str, str]]表示：外层是字典，里面的每个值也是字典。以后大概会保存成这样：
        self.scan()#这是关键。创建 SkillLoader 对象时，自动执行扫描函数。也就是说，不需要你手动再调用一次 scan()。
#先看一个技能文件可能长什么样：
# ---
# name: code-review
# description: Review code for bugs and quality issues
# ---这里有两部分：告诉 Agent 这个技能叫什么、能做什么。

# # Code Review

# 你是一个代码审查专家。Body（正文）保存完整的技能规则和执行说明。

# 1. 检查代码逻辑。
# 2. 检查潜在 Bug。
# 3. 检查性能问题。
# 4. 给出修改建议。
    @staticmethod
    def parse_frontmatter(text: str) -> tuple[dict, str]:
        lines = text.splitlines(keepends=True)#把整个文件拆分成多行。keepends=True 表示保留每行末尾的换行符。keepends=True 表示保留每行末尾的换行符。
        if not lines or lines[0].rstrip("\r\n") != "---":#判断是否存在 Frontmatter这个是元数据 判断：文件是不是空的第一行是不是 ---。
            return {}, text#如果没有 Frontmatter，就返回：也就是没有元数据，正文就是整个文件。
#找到结束位置
        closing_index = next(
            (index for index, line in enumerate(lines[1:], start=1)#enumerate(lines[1:], start=1)从第二行开始遍历，并保留行号。next() 用来取第一个符合条件的结果。如果没有找到，就返回 None。
             if line.rstrip("\r\n") == "---"),
            None,
        )#这段比较重要。它的作用是找到第二个 --- 所在的行。
        if closing_index is None:
            return {}, text
#提取元数据和正文
        frontmatter = "".join(lines[1:closing_index])#frontmatter 得到：name: code-review和description: Review code
        body = "".join(lines[closing_index + 1:]).strip()#body 得到：# Code Review检查代码质量
        try:
            metadata = yaml.safe_load(frontmatter) or {}#使用 YAML 解析器 这里的 yaml.safe_load() 是 PyYAML 提供的函数。 它把 YAML 格式的文本转换成 Python 数据结构。
        except yaml.YAMLError:#如果解析失败：except yaml.YAMLError:metadata = {}就使用空字典，避免程序因为格式错误直接崩溃。
            metadata = {}#YAML 是一种数据序列化格式。safe_load() 用于安全地解析 YAML。这里没有让 LLM 解析 YAML，而是 Python 自己完成解析。
        if not isinstance(metadata, dict):
            metadata = {}
        return metadata, body#返回两个结果：metadata：技能名称和描述。body：技能正文。
#Frontmatter 是技能的简介，Body 是技能的完整说明。
    def scan(self):#这是整个 s07 最核心的函数之一。它负责扫描技能目录，建立技能注册表。
        self.skills.clear()#清空之前保存的技能。如果重新扫描，就不能让之前的旧数据继续留在注册表中。
        if not self.skills_dir.exists():#判断技能目录是否存在如果 skills/ 不存在，就直接返回。
            return

        skills_root = self.skills_dir.resolve()#获取技能目录的绝对路径
        for manifest in sorted(self.skills_dir.glob("*/SKILL.md")):#找到所有技能文件这是非常重要的新知识。glob() 用于按照模式寻找文件。
            if (not manifest.is_file()#检查文件是否安全,is_file()：确保它是文件。
                    or not manifest.resolve().is_relative_to(skills_root)):#is_relative_to(skills_root)：确保解析后的路径仍然在技能目录内
                continue#第二个判断主要用于防止通过符号链接指向技能目录外部。如果不符合条件：跳过当前文件，继续寻找下一个。
            content = manifest.read_text(encoding="utf-8")#读取技能文件读取完整的 SKILL.md。虽然完整内容已经被 Python 读取，但还没有发送给 LLM。
            metadata, body = self.parse_frontmatter(content)#解析技能元数据 调用刚才解释的函数。得到metadata = {"name": "code-review", "description": "Review code"}：以及完整正文 body。
            #获取技能名称
            raw_name = metadata.get("name")#先从 YAML 中读取 name。如果没有合法的名称，就使用文件所在的目录名。
            name = raw_name.strip() if isinstance(raw_name, str) else ""#如果没有写 name，就使用："code-review"
            name = name or manifest.parent.name#获取技能描述 先从 YAML 中获取 description。
            raw_description = metadata.get("description")#如果没有描述：
            description = (raw_description.strip()#就使用正文第一行作为默认描述。
                           if isinstance(raw_description, str) else "")
            description = description or body.split("\n", 1)[0]
            description = " ".join(str(description).lstrip("# ").split())#作用是清理描述中的多余空格和标题符号。
            self.skills[name] = {#保存到注册表
                "name": name,#这一步是整个 scan() 的最终目的。
                "description": description,#把技能名称、描述和完整内容放进字典。
                "content": content,
            }

    def catalog(self) -> str:#把所有技能的名称和描述整理成一段文本。因此 catalog() 返回的是技能目录，而不是完整的技能说明。
        if not self.skills:#self.skills.values()获取字典中的所有值。
            return "(no skills found)"
        return "\n".join(#skills.values() 得到两个内部字典。 "\n".join()把多个字符串用换行符连接起来。
            f"- {skill['name']}: {skill['description']}"
            for skill in self.skills.values()
        )

    def load(self, name: str) -> str:#它负责根据技能名称，返回完整的技能文件。
        skill = self.skills.get(name)#从之前建立的技能字典中，根据名称查找技能。name = "code-review"相当于skill = self.skills["code-review"]但 .get() 更安全，如果没有找到，不会直接抛出 KeyError。
        if skill:#如果找到了技能，就返回完整的 SKILL.md 内容。
            return skill["content"]
        available = ", ".join(self.skills) or "none"#如果没找到，就整理出当前所有可用技能名称。
        return f"Error: Unknown skill '{name}'. Available: {available}"#告诉模型：你要的技能不存在，目前有哪些可用技能。


SKILL_LOADER = SkillLoader(SKILLS_DIR)#重点六：怎么把技能放进 System Prompt 这一行非常关键。它做了什么？创建 SkillLoader 对象。把 SKILLS_DIR 传进去。执行 __init__()。自动调用 scan()。建立技能注册表。所以程序启动时，技能扫描就完成了。


def build_system_prompt() -> str:#这里有两个重要部分：
    return (
        f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
        "Use tools to solve tasks. "
        "Act, don't explain.\n\n"
        f"Skills available:\n{SKILL_LOADER.catalog()}\n\n"#SKILL_LOADER.catalog()把技能目录加入 System Prompt。以及：
        "Use load_skill to read the full instructions when a skill applies."#"Use load_skill to read the full instructions when a skill applies."明确告诉模型：当某个技能适用于当前任务时，调用 load_skill 获取完整说明。
    )


SYSTEM = build_system_prompt()#把组装好的系统提示词保存起来。最终传给 LLM 的内容类似：You are a coding agent...Skills available:- agent-builder: Build AI agents- code-review: Review code- pdf: Process PDF files
#Use load_skill to read the full instructions when a skill applies.注意：此时没有把三个技能的完整正文塞进去。


# -- Tools --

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
    {"name": "load_skill", "description": "Load the full SKILL.md content by skill name.",
     "input_schema": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}},
]

TOOL_HANDLERS = {
    "bash": run_bash,
    "read_file": run_read,
    "write_file": run_write,
    "edit_file": run_edit,
    "glob": run_glob,
    "load_skill": SKILL_LOADER.load,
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


def execute_tool(block) -> str:
    blocked = trigger_hooks("PreToolUse", block)
    if blocked:
        return str(blocked)

    handler = TOOL_HANDLERS.get(block.name)#找到 load_skill 对应的 Python 函数。
    try:
        output = handler(**block.input) if handler else f"Unknown: {block.name}"#执行技能加载。
    except Exception as e:
        output = f"Error: {e}"

    trigger_hooks("PostToolUse", block, output)
    return str(output)#返回完整的技能说明。


def agent_loop(messages: list):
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
            output = execute_tool(block)
            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output,
            })
        messages.append({"role": "user", "content": results})#它把工具返回的完整 SKILL.md 内容包装成 tool_result，加入 messages。


if __name__ == "__main__":
    print("s07: Skill Loading - catalog first, full content on demand")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s07 >> \001\033[0m\002")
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
