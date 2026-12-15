#!/usr/bin/env python3
#文件开头和导入模块
"""
s02_tool_use.py - Tools

The agent loop from s01 does not change. This lesson adds four tools
and a dispatch map:

    +----------+      +-------+      +--------------------------+
    |   User   | ---> |  LLM  | ---> | Tool Dispatch            |
    |  prompt  |      |       |      | bash       -> run_bash   |
    +----------+      +---+---+      | read_file  -> run_read   |
                          ^          | write_file -> run_write  |
                          |          | edit_file  -> run_edit   |
                          +----------+ glob       -> run_glob   |
                          tool_result+--------------------------+

  + run_read / run_write / run_edit / run_glob
  + TOOL_HANDLERS instead of a hard-coded run_bash call
  + safe_path to keep file tools inside the workspace

Key insight: the loop stays the same; only tool registration and dispatch grow.
"""
#这是 Shebang 声明。表示在 Unix/Linux 系统中，如果直接执行这个 Python 文件，就使用 Python 3 解释器。
#放在模块开头时，它可以作为模块文档字符串，介绍这个文件的用途。这里作者告诉你：s01 的 Agent Loop 不变。 s02 增加四个工具。 增加一个工具分发字典。
import os#导入模块 操作系统相关功能 	获取环境变量、判断系统类型
import subprocess#启动外部进程 	执行 Bash 工具命令
from pathlib import Path#	文件路径处理 	处理文件路径、创建目录、读写文件
#readline，它主要用于改善终端交互体验。
try:
    import readline#导入终端输入编辑模块。
    readline.parse_and_bind('set bind-tty-special-chars off')#设置终端输入行为，例如特殊字符和字符编码处理。
    readline.parse_and_bind('set input-meta on')
    readline.parse_and_bind('set output-meta on')
    readline.parse_and_bind('set convert-meta off')
except ImportError:#如果系统没有安装或不支持 readline，就忽略这个问题，继续运行程序。
    pass#表示什么也不做。
#为什么要用 try/except？ 因为不同操作系统的 readline 支持情况不同。作者不希望这个辅助功能导致整个 Agent 无法启动。
#连接 DeepSeek
from anthropic import Anthropic#这里创建了一个路径对象。导入 Anthropic SDK 导入 Anthropic SDK 中的客户端类。
from dotenv import load_dotenv#dotenv 用于读取 .env 文件中的环境变量。
# ANTHROPIC_API_KEY=你的密钥
# ANTHROPIC_BASE_URL=https://api.deepseek.com/anthropic
# MODEL_ID=deepseek-flash
#加载环境变量
load_dotenv(override=True)#这里的 override=True 表示：如果系统已经存在同名环境变量，就使用 .env 文件中的值覆盖它。这样可以确保程序读取你当前配置的模型信息。
if os.getenv("ANTHROPIC_BASE_URL"):#先判断有没有设置 API 地址。
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)#就从环境变量中移除 ANTHROPIC_AUTH_TOKEN 这里的 None 表示变量不存在也不要报错。 这是为了避免其他 Anthropic 认证变量干扰当前使用 API Key 的方式。

WORKDIR = Path.cwd()#Path.cwd() 表示获取当前工作目录。保存的是这个目录的路径对象。后面文件工具都以它作为工作目录。
client = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL"))#创建模型客户端 创建 SDK 客户端。这里没有直接写 API Key，是因为 SDK 可以从环境变量 ANTHROPIC_API_KEY 中读取 base_url 则告诉 SDK 请求发送到 DeepSeek 的 Anthropic 兼容接口。
MODEL = os.environ["MODEL_ID"]#获取模型名称 从环境变量中获取模型名称。

#环境提示和 SYSTEM
ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax, and prefer dedicated file tools for file operations"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)

SYSTEM = (
    f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
    "Use tools to solve tasks. Act, don't explain."
)#这里是给模型的系统提示词。


# -- From s01 (unchanged) --

def run_bash(command: str) -> str:#第四部分：run_bash()——继承 s01 的工具，定义函数 command：输入参数，代表要执行的命令
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]#危险命令检查 建立一个列表，保存作者希望拦截的危险命令特征。
    if any(d in command for d in dangerous):#遍历危险命令列表。检查当前危险字符串是否出现在命令中。只要有一个条件成立，就返回 True。
        return "Error: Dangerous command blocked"#直接拒绝执行。这是非常简单的字符串黑名单，存在绕过可能，不是真正可靠的安全机制。
    try:
        r = subprocess.run(command, shell=True, cwd=WORKDIR,#	command 要执行的命令 shell=True	通过 Shell 执行 cwd=WORKDIR指定工作目录 capture_output=True	捕获输出 text=True	以字符串形式读取输出 errors="replace"无法解码的字符用替代字符处理 timeout=120最多执行 120 秒
                           capture_output=True, text=True, errors="replace",
                           timeout=120)
        #subprocess 执行
        out = (r.stdout + r.stderr).strip()#将正常输出和错误输出拼接起来，再去掉两端空白字符。
        return out[:50000] if out else "(no output)"#如果有输出，就最多返回前 50000 个字符。如果没有输出，就返回：(no output)
    except subprocess.TimeoutExpired:#异常处理
        return "Error: Timeout (120s)"#执行超过 120 秒，返回超时错误。
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"#如果命令执行时发生文件或操作系统相关异常，就返回错误信息。


# -- New in s02: four tools --
#safe_path()——s02 新增的安全基础
def safe_path(p: str) -> Path:#为什么需要它？因为模型可以调用：read_file ，write_file，edit_file
    path = (WORKDIR / p).resolve()#得到工作目录下的 hello.py。
    if not path.is_relative_to(WORKDIR):#检查是否越界
        raise ValueError(f"Path escapes workspace: {p}")#判断解析后的路径是否位于工作目录之内。如果越界：抛出异常。
    return path#返回检查通过的路径对象。注意：这个保护只用于后面的文件工具，不会自动限制 Bash。

#四个新增工具函数，读取文件
def run_read(path: str, limit: int | None = None) -> str:#path：文件路径，limit：读取行数限制
    try:
        lines = safe_path(path).read_text(encoding="utf-8").splitlines()#先检查文件路径是否越界。读取文件内容。把文件内容拆分成一个个字符串行。
        if limit and limit < len(lines):#判断是否设置了有效的行数限制，并且限制行数小于实际行数，如果limit = 2得到：["第一行", "第二行"]然后拼接提示：f"... ({len(lines) - limit} more lines)"表示还有多少行没有展示。
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)#把列表重新组合成字符串。总结：run_read 就是安全地读取文件，并且允许限制读取行数。
    except Exception as e:
        return f"Error: {e}"

#run_write()：写入文件
def run_write(path: str, content: str) -> str:#两个参数：path：写入哪个文件 content：写入什么内容
    try:
        file_path = safe_path(path)#检查路径是否越界。
        file_path.parent.mkdir(parents=True, exist_ok=True)#file_path.parent 表示当前文件的父目录。parents=True	如果父目录不存在，就连同父目录一起创建，exist_ok=True	目录已经存在也不报错
        file_path.write_text(content, encoding="utf-8")#真正写入文件。write_text 默认会覆盖已有文件内容。这也是为什么之前 s02_summary.txt 可以被重新写入。
        return f"Wrote {len(content)} bytes to {path}"#返回写入成功信息。不过严格来说，len(content) 计算的是 Unicode 字符数量，不一定等于 UTF-8 编码后的真实字节数。这里的成功信息不应当被当成精确的磁盘字节统计。
    except Exception as e:
        return f"Error: {e}"

#修改文件write_file 是直接写入整个文件。edit_file 是只替换文件中的指定文本。
def run_edit(path: str, old_text: str, new_text: str) -> str:#path	要修改的文件 old_text	原来的内容 new_text	替换后的内容
    try:
        file_path = safe_path(path)
        text = file_path.read_text(encoding="utf-8")
        if old_text not in text:#如果原文本不存在，就不修改文件。避免模型想修改某段内容，但找不到对应文本时，错误地报告修改成功。
            return f"Error: text not found in {path}"
        file_path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")#这里是替换函数把旧的替换成新的，1表示只修改第一次见到的内容，如果没有 1，默认会替换所有匹配内容。
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"

#搜索文件，这个函数是你刚刚实验三实际使用的工具。
def run_glob(pattern: str) -> str:
    import glob as g#导入 Python 的 glob 模块，并且给它起别名 g glob 是 Python 内置的文件名匹配模块
    try:
        matches = sorted({#集合 set：这里的结合是用于去重的sorted()对结果进行排序因此最终得到的是一个去重且排序的文件路径列表。
            match for match in g.glob(
                pattern, root_dir=WORKDIR, recursive=True)#pattern：匹配模式 root_dir：从哪个目录开始查找。recursive=True：允许递归搜索。
            if (WORKDIR / match).resolve().is_relative_to(WORKDIR)
        })
        shown = matches[:200]#最多展示前 200 个结果 防止搜索结果过多，把大量无关文件塞进模型上下文
        if len(matches) > 200:#如果结果超过 200 个，就添加提示
            shown.append("... (more matches omitted; narrow the pattern)")
        return "\n".join(shown) if shown else "(no matches)"#如果找到文件，就用换行符连接结果。
    except Exception as e:
        return f"Error: {e}"#如果一个都没找到，就返回：(no matches)


# -- New in s02: tool definitions (one tool in s01, five in s02) --
#TOOLS——告诉模型有哪些工具这是一个列表，里面放着五个工具的定义 name	工具名称
#description	工具用途描述 input_schema	工具需要什么参数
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

# -- New in s02: dispatch map (replaces s01's hard-coded run_bash call) --

TOOL_HANDLERS = {
    "bash": run_bash, "read_file": run_read, "write_file": run_write,#run_read这里表示的意思是拿到函数
    "edit_file": run_edit, "glob": run_glob,
}#TOOL_HANDLERS——真正的工具分发


# -- The agent loop keeps the same shape as s01; only dispatch changes --
# s01: output = run_bash(block.input["command"])
# s02: output = TOOL_HANDLERS[block.name](**block.input)
#定义一个函数，参数是消息列表。这个列表保存用户和模型之间的对话历史
def agent_loop(messages: list):#
    while True:#只要模型还需要调用工具，就继续运行
        #把以下内容发送给 DeepSeek
        response = client.messages.create(
            model=MODEL, system=SYSTEM, messages=messages,#模型名称。系统提示词。历史消息。工具定义。最大生成 token 数。
            tools=TOOLS, max_tokens=8000,
        )#模型返回一个响应对象。
        messages.append({"role": "assistant", "content": response.content})#保存模型响应把模型刚刚生成的内容追加到对话历史。因为下一轮模型需要知道自己之前做过什么。

        tool_calls = [
            block for block in response.content if block.type == "tool_use"
        ]#提取工具调用遍历模型响应中的所有内容块，只保留类型为 tool_use 的内容块。
        if not tool_calls:#判断模型是否结束
            return

        results = []#创建工具结果列表
        for block in tool_calls:#遍历所有工具调用这里就是你实验四 A 中出现两个 read_file 的关键如果模型一次返回两个工具调用，这个循环就执行两次。如果返回三个，就执行三次。
            print(f"\033[33m> {block.name}\033[0m")#打印工具名称
            handler = TOOL_HANDLERS.get(block.name)#查找执行函数
            output = handler(**block.input) if handler else f"Unknown: {block.name}"#真正执行工具会把模型传来的参数字典解包，传给对应函数。
            print(str(output)[:200])#打印工具结果
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})#组织 tool_result将执行结果放进列表。type：表示这是工具执行结果。tool_use_id：对应模型之前的工具调用。content：真实执行结果。
#因为模型可能一次调用多个工具，必须把每个结果与正确的工具调用关联起来。
        messages.append({"role": "user", "content": results})#把结果返回模型


if __name__ == "__main__":
    print("s02: Tool Use - four tools added to s01")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:#进入用户交互循环。
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s02 >> \001\033[0m\002")#等待用户输入任务。
        except (EOFError, KeyboardInterrupt):
            break
        if not query.strip():#如果用户输入空内容，就跳过本轮。
            continue
        if query.strip().lower() in ("q", "exit"):#如果输入 q 或 exit，就退出程序
            break
        history.append({"role": "user", "content": query})#将用户输入加入对话历史。
        agent_loop(history)#启动 Agent Loop。
        for block in history[-1]["content"]:
            if getattr(block, "type", None) == "text":
                print(block.text)
        print()
