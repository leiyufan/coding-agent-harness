#!/usr/bin/env python3
"""
s01_agent_loop.py - The Agent Loop

The entire secret of an AI coding agent in one pattern:

    while True:
        response = LLM(messages, tools)
        if response contains no tool_use:
            break
        execute tools
        append results

    +----------+      +-------+      +---------+
    |   User   | ---> |  LLM  | ---> |  Tool   |
    |  prompt  |      |       |      | execute |
    +----------+      +---+---+      +----+----+
                          ^               |
                          |   tool_result |
                          +---------------+
                          (loop continues)

This is the core loop: feed tool results back to the model
until the model decides to stop. Later chapters add policy,
hooks, and lifecycle controls around it.

Usage:
    pip install anthropic python-dotenv
    ANTHROPIC_API_KEY=... python s01_agent_loop/code.py
"""
# 用户提问
#     ↓
# 大模型分析任务
#     ↓
# 决定是否调用工具
#     ↓
# Python 执行工具
#     ↓
# 工具执行结果返回大模型
#     ↓
# 大模型继续分析
#     ↓
# 完成任务，返回答案
import os#操作系统交互模块
import subprocess#子进程管理模块 这个模块非常重要。 它允许 Python 启动其他程序，执行系统命令
#这里导入两个 Python 内置模块。
try:
    import readline#处理终端输入 这一部分主要是改善终端输入体验。 尝试导入 readline 模块。它可以帮助终端处理命令历史。方向键。输入编辑。特殊字符。
    # #143 UTF-8 backspace fix for macOS libedit
    readline.parse_and_bind('set bind-tty-special-chars off')#parse_and_bind()是在配置终端输入行为，主要用于处理特殊字符和编码。这不是 Agent 的核心逻辑，暂时记住它是终端体验配置即可。
    readline.parse_and_bind('set input-meta on')
    readline.parse_and_bind('set output-meta on')
    readline.parse_and_bind('set convert-meta off')
except ImportError:#就忽略这个错误，继续运行。
    pass
#Python 就可以执行 Windows 的 dir 命令，并获得结果。
from anthropic import Anthropic#导入 Anthropic Python SDK 中的客户端类。它负责与兼容 Anthropic Messages API 的模型服务通信 你现在使用的是 DeepSeek，因此：SDK：Anthropic。 API 服务：DeepSeek。 模型：deepseek-flash。
from dotenv import load_dotenv#导入环境变量加载函数。

load_dotenv(override=True)#它会读取项目目录下的 .env 文件，将配置加载到 Python 环境变量中。override=True 表示如果系统环境中已经存在同名变量，优先使用 .env 文件里的值。

if os.getenv("ANTHROPIC_BASE_URL"):#如果配置了自定义 API 地址，就从环境变量中移除 ANTHROPIC_AUTH_TOKEN。
    os.environ.pop("ANTHROPIC_AUTH_TOKEN", None)

client = Anthropic(base_url=os.getenv("ANTHROPIC_BASE_URL"))#创建模型客户端这是一个非常重要的地方。这里是在创建 Anthropic 客户端对象。base_url 指定 API 请求发送到哪里。因此请求会发往 DeepSeek 的 Anthropic 兼容接口。
MODEL = os.environ["MODEL_ID"]#从环境变量中读取模型名称。这里有两种读取环境变量的方式：	不存在时抛出 KeyError

ENVIRONMENT_PROMPT = (#. 判断运行环境
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "#如果当前是 Windows，就使用：Windows: the bash tool runs through cmd.exe 否则使用：Unix-like: the bash tool runs the system shell
    "Bash or PowerShell syntax"
    if os.name == "nt"#否则使用：Unix-like: the bash tool runs the system shell 为什么需要这个？因为模型生成的命令需要适应操作系统。Windows：dir Linux：ls
    else "Unix-like: the bash tool runs the system shell"
)
SYSTEM = (#这是系统提示词。
    f"You are a coding agent at {os.getcwd()}. Environment: {ENVIRONMENT_PROMPT}. "
    "Use bash to solve tasks. Act, don't explain."
)

# -- Tool definition: just bash --
#定义工具 TOOLS
TOOLS = [{#现在只有一个工具：
    "name": "bash",#告诉模型，工具名称叫 bash。
    "description": "Run a shell command.",#告诉模型，这个工具可以执行 Shell 命令。这非常重要，因为模型需要根据工具描述判断什么时候应该使用它
    "input_schema": {#这是工具参数的结构定义。
        "type": "object",#表示输入是一个对象。
        "properties": {"command": {"type": "string"}},#表示这个对象有哪些属性。表示有一个叫 command 的参数，类型是字符串。
        "required": ["command"],#表示 command 是必填参数。所以模型调用工具时，需要生成类似这样的参数：
    },
}]


# -- Tool execution --
def run_bash(command: str) -> str:#实现 run_bash() 表示接收一个字符串类型的命令。就是执行目录查看命令，并返回执行结果。
    dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]#创建一个列表，记录简单的危险命令特征。
    if any(d in command for d in dangerous):#遍历危险命令列表。只要有一个条件为 True，就返回 True。
        return "Error: Dangerous command blocked"#如果命令包含危险字符串：就直接返回错误，不执行命令。不过这里仅仅是简单的字符串检查，不能当作可靠的安全防护。比如 Windows 命令和其他危险操作并没有被全面覆盖。
    try:#执行命令
        r = subprocess.run(command, shell=True, cwd=os.getcwd(),#	command需要执行的命令 shell=True	通过系统 Shell 执行 cwd	指定工作目录 capture_output=True	捕获标准输出和错误输出 text=True	输出使用字符串形式 errors="replace"	遇到无法解码的字符时替换 timeout=120	最多等待 120 秒
                           capture_output=True, text=True, errors="replace", timeout=120)
        out = (r.stdout + r.stderr).strip()#执行结束后：这里涉及三个概念： stdout：标准输出。 stderr：错误输出。 strip()：删除字符串两端的空白字符。因为无论命令成功还是失败，我们都希望把执行结果返回给模型。
        return out[:50000] if out else "(no output)"#如果有输出：只返回前 50000 个字符。 否则返回：(no output)再看异常处理：
    except subprocess.TimeoutExpired:#如果命令执行超过 120 秒，就返回超时信息。
        return "Error: Timeout (120s)"
    except (FileNotFoundError, OSError) as e:#如果执行命令出现文件不存在或操作系统错误，就捕获异常并返回错误信息。
        return f"Error: {e}"


# -- The core pattern: a while loop that calls tools until the model stops --
def agent_loop(messages: list):#整个项目的核心,定义 Agent 的执行循环。 messages 是对话历史列表。
    while True:#无限循环。请求模型把以下内容发送给模型：模型名称。系统提示词。对话历史。可用工具定义。
        response = client.messages.create(
            model=MODEL, system=SYSTEM, messages=messages,
            tools=TOOLS, max_tokens=8000,
        )#模型返回的结果保存在： response 变量中。response.content 是一个列表，里面包含模型生成的内容块。每个内容块都有一个 type 属性，表示它的类型。常见类型有 text、tool_use 等。
#这里要注意，response 不是简单的字符串，而是一个包含多个字段和内容块的响应对象。
        # Append assistant turn
        messages.append({"role": "assistant", "content": response.content})#保存模型回答 把模型的响应加入对话历史。为什么要保存？因为下一轮模型请求时，需要知道上一轮自己做了什么。
#提取工具调用
        # If the model didn't call a tool, we're done
        tool_calls = [#这里是列表推导式。它只保留模型返回的工具调用块。
            block for block in response.content if block.type == "tool_use"
        ]
        if not tool_calls:#第五部分：判断是否结束如果没有工具调用，就退出函数
            return

        # Execute each tool call, collect results
        results = []#第六部分：执行工具 创建一个空列表，用来保存工具执行结果。
        for block in tool_calls:#遍历模型返回的所有工具调用。例如模型一次要求执行：
            print(f"\033[33m$ {block.input['command']}\033[0m")#打印当前准备执行的命令。\033[33m 和 \033[0m 是 ANSI 颜色控制字符，用来让终端显示黄色命令。
            output = run_bash(block.input["command"])#取出模型提供的命令，交给 run_bash() 执行。
            print(output[:200])
            results.append({#第七部分：组织工具执行结果
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output,
            })
#这一步非常关键。我们把工具执行结果包装成一个字典，再添加到 results。
        # Feed tool results back, loop continues
        messages.append({"role": "user", "content": results})#第八部分：返回工具结果


# -- Entry point --
if __name__ == "__main__":
    print("s01: Agent Loop")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []#创建对话历史。
    while True:#这里还有一个循环。 	持续接收用户的新问题
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s01 >> \001\033[0m\002")#等待用户输入。
        except (EOFError, KeyboardInterrupt):
            break
        if not query.strip():#如果用户没有输入有效内容，就跳过本次循环。
            continue
        if query.strip().lower() in ("q", "exit"):#如果输入 q 或 exit，就退出外层循环。
            break
        history.append({"role": "user", "content": query})#把用户问题加入历史。
        agent_loop(history)#	持续执行当前任务启动 Agent 执行当前任务。
        # Print the model's final text response
        response_content = history[-1]["content"]#取历史中最后一条消息的内容。 history[-1] 表示列表最后一个元素。
        if isinstance(response_content, list):#判断它是不是列表。
            for block in response_content:#遍历内容块。
                if getattr(block, "type", None) == "text":#只打印文本块，不打印其他类型的内容块。
                    print(block.text)
        print()#这里的 getattr() 可以安全地读取对象属性，如果没有 type 属性，就返回 None。
