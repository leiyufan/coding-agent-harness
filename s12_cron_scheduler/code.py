#!/usr/bin/env python3
"""
s12_cron_scheduler.py - Cron Scheduler

    +--------------------------+   09:00   +-----------------------+
    | 0 9 * * *               | --------> | [Scheduled] run tests |
    | prompt: "run tests"      |           +-----------+-----------+
    +--------------------------+                       |
          scheduled_jobs                    cron_queue | agent idle
                                                        v
                                                +-------------+
                                                | Agent Loop  |
                                                +-------------+
"""

import glob
import json
import os
import re
import secrets
import subprocess
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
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
#持久化路径与 System Prompt
WORKDIR = Path.cwd()
DURABLE_PATH = WORKDIR / ".scheduled_tasks.json"#定义持久化定时任务的存储文件路径（项目根目录下的 .scheduled_tasks.json），所有设置 durable=True 的任务都会保存在这个 JSON 数组文件里。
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
    "Use tools to solve tasks. "
    "Use schedule_cron for work that should start at a future local time."
)
#Use schedule_cron for work that should start at a future local time.：告诉模型，遇到“每天几点”、“每隔几分钟”这类未来时间触发的需求，不要自己写 sleep 死等，而是调用 schedule_cron 工具。

# -- From s04: tool implementations --

def run_bash(command: str) -> str:
    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=WORKDIR,
            capture_output=True,
            text=True, errors="replace",
            timeout=120,
        )
        output = (result.stdout + result.stderr).strip()
        if result.returncode != 0:
            return f"Error: command exited with status {result.returncode}\n{output}"
        return output[:50000] if output else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"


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
                      "properties": {"command": {"type": "string"}},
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

#防止后台定时线程抢占终端输入
def request_permission(block, reason: str) -> str | None:#把 s04 里分散在 permission_hook 中的“终端确认逻辑”抽成独立函数。
    if threading.current_thread() is not threading.main_thread():#核心并发安全检查！ 判断当前执行工具的线程是不是主线程
        return "Permission denied: scheduled turns cannot request interactive approval"
#为什么要写这两行？ 因为定时任务是在后台线程 cron-queue-processor 里自动触发的，而主线程此时正卡在 s12 >> input() 等你输入新问题。如果后台线程也调 input("Allow? [y/N]")，两个线程会同时抢夺控制台键盘输入导致死锁或输入错乱。所以一旦发现不是主线程，直接返回拒绝字符串，拦截高危操作。
    print(f"\n\033[33m[permission] {reason}\033[0m")
    print(f"   Tool: {block.name}({block.input})")
    choice = input("   Allow? [y/N] ").strip().lower()
    if choice not in ("y", "yes"):
        return "Permission denied by user"
    return None
#如果是主线程（即你手动发指令触发的），正常在终端打印提示并等待你敲 y 确认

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
            return request_permission(block, "Potentially destructive command")

    if block.name in ("read_file", "write_file", "edit_file"):
        path = block.input.get("path", "")
        if not (WORKDIR / path).resolve().is_relative_to(WORKDIR):
            return request_permission(block, "Access outside workspace")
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


# -- New in s12: cron jobs --
#数据结构与线程共享状态
@dataclass
class CronJob:
    id: str#任务唯一编号，格式如 "cron_a1b2c3d4"
    cron: str#五段式时间表达式，如 "*/2 * * * *"（每 2 分钟）
    prompt: str#到点后要发给 Agent 执行的指令内容，如 "run date"
    recurring: bool#是否周期重复。True 表示周期任务（每次执行完继续保留），False 表示一次性任务（执行完就删除）
    durable: bool#是否持久化。True 表示写入 .scheduled_tasks.json（重启程序后还在），False 表示仅存内存（重启即消失）。
    pending_delivery: bool = False#投递状态标记。True 表示“时间已到、已放进待执行队列，但模型还没成功处理完”；重启加载时会把 pending_delivery=True 的任务重新放回队列补发。
    last_fired: str | None = None#防重入标记，记录上次触发的精确分钟字符串（如 "2026-12-07 09:00"）。因为调度线程每秒检查一次时间，同一个分钟内会扫描 60 次，靠这个字段保证同一分钟内只入队一次。


scheduled_jobs: dict[str, CronJob] = {}#内存中的总任务注册表，键是 job.id，值是 CronJob 对象
cron_queue: list[CronJob] = []#到期待执行队列。调度线程发现哪个任务到点了，就把它塞进这个列表，等着队列处理线程来取。
cron_lock = threading.RLock()#可重入互斥锁。因为主线程、每秒查时间的调度线程、每 0.2 秒取任务的队列线程都会同时读写 scheduled_jobs 和 cron_queue，所有修改操作都必须先拿到这把锁。

#五段式 Cron 表达式解析与校验
def _cron_field_matches(field: str, value: int) -> bool:#判断单个时间字段是否匹配
    if field == "*":#field 是 Cron 表达式里的某一段字符串（如 "*/5" 或 "1-5"），value 是当前真实时间的对应整数（如当前分钟 15）
        return True#通配符 * 表示“任意值都匹配”，直接返回 True。
    if field.startswith("*/"):#步长语法（如 "*/5"）。field[2:] 截取出 "5" 转成整数，用取模运算 % 判断当前时间能否被 5 整除（0、5、10、15... 返回 True）
        return value % int(field[2:]) == 0
    if "," in field:#if "," in field:：枚举语法（如 "1,15,30"）。按逗号切开，递归调用自身检查每一项，只要有任意一项匹配（any(...)），就返回 True
        return any(_cron_field_matches(part.strip(), value)
                   for part in field.split(","))
    if "-" in field:#范围语法（如 "1-5"）。按横杠切成起止值 start 和 end，判断 value 是否落在闭区间 [start, end] 内。
        start, end = field.split("-", 1)
        return int(start) <= value <= int(end)
    return value == int(field)#精确数字匹配（如 "9"），直接判断当前时间是否等于该数字。


def cron_matches(cron_expr: str, moment: datetime) -> bool:#判断整条 5 段表达式是否命中当前时刻
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        return False
#按空白字符切分表达式，如果不是 5 段，直接返回 False
    minute, hour, day, month, weekday = fields#解包出 5 个字段：分钟、小时、日、月、星期
    cron_weekday = (moment.weekday() + 1) % 7#星期编号换算。Python 标准库 datetime.weekday() 规定周一=0、周日=6；而标准 Cron 规定周日=0、周一=1……周六=6。加 1 再对 7 取余刚好完成映射（周日 (6+1)%7 = 0，周一 (0+1)%7 = 1）
    if not (
        _cron_field_matches(minute, moment.minute)
        and _cron_field_matches(hour, moment.hour)
        and _cron_field_matches(month, moment.month)
    ):#先检查 分钟、小时、月份 这三个条件，只要有一个不匹配，直接返回 False
        return False

    day_matches = _cron_field_matches(day, moment.day)
    weekday_matches = _cron_field_matches(weekday, cron_weekday)
    if day == "*" and weekday == "*":
        return True
    if day == "*":
        return weekday_matches
    if weekday == "*":
        return day_matches
    return day_matches or weekday_matches
#处理“几号（day）”和“星期几（weekday）”的组合规则（遵循标准 Unix Cron 惯例）：
#两个都是 * → 返回 True；只有一个限制了具体值 → 看那个限制条件是否匹配
#两个都限制了具体值（比如 "0 9 15 * 1" 每月 15 号或每周一）→ 只要满足其中任意一个（day_matches or weekday_matches）就触发

#_validate_cron_field() 与 validate_cron()：语法安检门 这两个函数专门用来拦截模型传错的表达式（比如小时写了 25、分钟写了 70 或 */0）。
def _validate_cron_field(field: str, minimum: int, maximum: int) -> str | None:#校验。返回 None 表示合法，返回错误字符串表示校验不通过。
    if field == "*":
        return None
    if field.startswith("*/"):
        step = field[2:]
        if not step.isdigit() or int(step) <= 0:
            return f"Invalid step: {field}"
        return None
    if "," in field:
        for part in field.split(","):
            error = _validate_cron_field(part.strip(), minimum, maximum)
            if error:
                return error
        return None
    if "-" in field:
        start, end = field.split("-", 1)
        if not start.isdigit() or not end.isdigit():
            return f"Invalid range: {field}"
        start_value, end_value = int(start), int(end)
        if start_value > end_value:
            return f"Range start is greater than end: {field}"
        if start_value < minimum or end_value > maximum:
            return f"Range {field} is outside [{minimum}-{maximum}]"
        return None
    if not field.isdigit():
        return f"Invalid field: {field}"
    value = int(field)
    if value < minimum or value > maximum:
        return f"Value {value} is outside [{minimum}-{maximum}]"
    return None


def validate_cron(cron_expr: str) -> str | None:#定义了 5 个字段的合法范围：minute [0-59]、hour [0-23]、day-of-month [1-31]、month [1-12]、day-of-week [0-6]
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        return f"Expected 5 fields, got {len(fields)}"

    field_rules = [
        ("minute", 0, 59),
        ("hour", 0, 23),
        ("day-of-month", 1, 31),
        ("month", 1, 12),
        ("day-of-week", 0, 6),
    ]
    for field, (name, minimum, maximum) in zip(fields, field_rules):
        error = _validate_cron_field(field, minimum, maximum)
        if error:
            return f"{name}: {error}"
    return None

#持久化存储：原子写盘与启动恢复
def save_durable_jobs():#临时文件 + 原子替换写盘
    with cron_lock:#加锁读取全局任务表，防止遍历字典时其他线程增删任务报错。
        payload = [
            asdict(job)
            for job in scheduled_jobs.values()
            if job.durable
        ]
        temporary = DURABLE_PATH.with_name(
            f"{DURABLE_PATH.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        try:
            temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            os.replace(temporary, DURABLE_PATH)
        finally:
            temporary.unlink(missing_ok=True)

#程序启动时加载持久化任务
def load_durable_jobs():#筛选出所有 job.durable == True 的任务，用 asdict(job) 转成字典列表 payload
    if not DURABLE_PATH.exists():
        return
    try:
        payload = json.loads(DURABLE_PATH.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError("expected a JSON list")
    except (OSError, json.JSONDecodeError, ValueError) as error:
        print(f"  [cron] could not load {DURABLE_PATH.name}: {error}")
        return
#如果 .scheduled_tasks.json 不存在直接返回；如果文件损坏或 JSON 格式不对，打印错误提示并安全跳过，不让程序启动崩溃。
    loaded = 0
    with cron_lock:
        for item in payload:
            try:
                job = CronJob(**item)
                error = validate_cron(job.cron)
                if error:
                    raise ValueError(error)
                if not job.id.startswith("cron_"):
                    raise ValueError("invalid job ID")
                if not job.prompt.strip():
                    raise ValueError("prompt cannot be empty")
            except (TypeError, ValueError) as error:
                print(f"  [cron] skipped invalid saved job: {error}")
                continue#加锁逐条把字典还原成 CronJob(**item)，并严格校验 cron 表达式、id 前缀和 prompt 非空；单条数据坏了就跳过该条（continue），不影响其他正常任务。
            scheduled_jobs[job.id] = job
            if job.pending_delivery:
                cron_queue.append(job)
            loaded += 1#把合法任务放回内存总表 scheduled_jobs；如果发现 job.pending_delivery 为 True（说明上次程序关闭前这个任务刚好到点还没来得及执行），立刻把它重新塞回 cron_queue 补发。
    if loaded:
        print(f"  [cron] loaded {loaded} durable job(s)")

#六、任务注册与取消
#new_cron_id() 与 schedule_job()：新建定时任务（带失败回滚）
def new_cron_id() -> str:
    for _ in range(100):
        job_id = f"cron_{secrets.token_hex(4)}"#用 secrets.token_hex(4) 生成 8 位随机十六进制字符拼成 cron_xxxxxxxx，并确保不与现有 ID 冲突。
        if job_id not in scheduled_jobs:
            return job_id
    raise RuntimeError("Could not allocate a cron job ID")


def schedule_job(cron: str, prompt: str, recurring: bool = True,
                 durable: bool = True) -> CronJob | str:
    error = validate_cron(cron)#
    if error:
        return error
    if not prompt.strip():
        return "Prompt cannot be empty"#先调用 validate_cron(cron) 校验表达式语法，再检查 prompt 非空；不合法直接返回错误字符串。

    with cron_lock:
        job = CronJob(
            id=new_cron_id(),
            cron=cron,
            prompt=prompt,
            recurring=recurring,
            durable=durable,
        )
        scheduled_jobs[job.id] = job#创建 CronJob 实例并放进内存字典 scheduled_jobs[job.id]
        try:
            if durable:
                save_durable_jobs()
        except Exception:
            scheduled_jobs.pop(job.id, None)
            raise
    print(f"  [cron] scheduled {job.id}: {cron} -> {prompt[:60]}")
    return job
#第 20～22 行 except Exception: scheduled_jobs.pop(job.id, None); raise：事务回滚保护——如果写入硬盘失败，立刻把刚放进内存的任务删掉，保证内存状态与磁盘状态永远一致。

def cancel_job(job_id: str) -> str:#取消定时任务（带队列清理与回滚）
    with cron_lock:
        job = scheduled_jobs.get(job_id)
        if job is None:
            return f"Job {job_id} not found"#加锁查找 job_id，不存在则返回提示

        previous_queue = list(cron_queue)#先备份一份当前待执行队列，万一后面写盘失败用来回滚。
        scheduled_jobs.pop(job_id)#总表里删掉该任务，同时用切片赋值 cron_queue[:] = [...] 把该任务从待执行队列里也剔除（防止刚取消的任务下一毫秒又被执行）。
        cron_queue[:] = [queued for queued in cron_queue if queued.id != job_id]#同步更新磁盘文件；若写盘异常，恢复 scheduled_jobs 和 cron_queue。
        try:
            if job.durable:
                save_durable_jobs()
        except Exception:
            scheduled_jobs[job_id] = job
            cron_queue[:] = previous_queue
            raise
    print(f"  [cron] cancelled {job_id}")
    return f"Cancelled {job_id}"

#到期轮询与“至少一次交付”状态机
def _enqueue_due_job(job: CronJob, minute_marker: str | None = None):
    #这是 s12 最核心的可靠性设计：确保定时任务到点不漏发、同一分钟不重发、模型调用报错时自动退回队列重试。
    old_pending = job.pending_delivery
    old_last_fired = job.last_fired
    job.pending_delivery = True
    if minute_marker is not None:
        job.last_fired = minute_marker#先记录旧状态（用于异常回滚），然后把 job.pending_delivery 设为 True，并把 job.last_fired 更新为当前分钟标记（如 "2026-12-07 09:00"）
    try:
        if job.durable:
            save_durable_jobs()#如果任务需要持久化，必须先落盘保存这两个标记，再放进内存队列 cron_queue（第 14 行）。如果写盘失败则回滚标记并抛异常，绝不把未持久化的触发状态暴露给消费线程。
    except Exception:
        job.pending_delivery = old_pending
        job.last_fired = old_last_fired
        raise
    cron_queue.append(job)


def poll_due_jobs(moment: datetime):
    minute_marker = moment.strftime("%Y-%m-%d %H:%M")#当前时间精确到分钟的字符串”。
    with cron_lock:
        for job in list(scheduled_jobs.values()):#先转成 list 快照再遍历，安全遍历所有注册任务。
            try:
                if job.pending_delivery or job.last_fired == minute_marker:#两道防重入过滤——如果任务还在排队等执行（pending_delivery），或者这一分钟已经触发过了（last_fired == minute_marker），直接跳过。
                    continue
                if cron_matches(job.cron, moment):
                    _enqueue_due_job(job, minute_marker)
                    print(f"  [cron] due {job.id}: {job.prompt[:60]}")#调用 cron_matches(job.cron, moment) 匹配时间，命中则入队并打印 [cron] due ...
            except Exception as error:
                print(f"  [cron] could not enqueue {job.id}: {error}")


def consume_cron_queue() -> list[CronJob]:#加锁一次性取走 cron_queue 里的所有到期任务并清空队列，返回给 agent_loop
    with cron_lock:
        jobs = list(cron_queue)
        cron_queue.clear()
    return jobs


def acknowledge_cron_jobs(jobs: list[CronJob]):#当 LLM 成功收到定时消息并返回响应后，调用此函数“核销”任务：
    changed: list[tuple[CronJob, bool]] = []
    removed: list[CronJob] = []
    with cron_lock:
        for delivered in jobs:
            current = scheduled_jobs.get(delivered.id)
            if current is None:
                continue
            changed.append((current, current.pending_delivery))
            if current.recurring:
                current.pending_delivery = False
            else:
                removed.append(current)
                scheduled_jobs.pop(current.id)
#如果是周期任务（current.recurring == True），只把 pending_delivery 重置为 False（保留在 scheduled_jobs 里，等下一个周期继续触发）；如果是一次性任务（recurring == False），直接从 scheduled_jobs 里删除。
        try:
            if any(job.durable for job, _ in changed):
                save_durable_jobs()
        except Exception:
            for job in removed:
                scheduled_jobs[job.id] = job
            for job, pending in changed:
                job.pending_delivery = pending
            queued_ids = {job.id for job in cron_queue}
            for job, _ in changed:
                if job.id not in queued_ids:
                    cron_queue.append(job)
            raise

#把核销后的最新状态写回 .scheduled_tasks.json；万一写盘报错，利用 removed 和 changed 列表把内存状态和队列全部回滚
def restore_cron_jobs(jobs: list[CronJob]):
    with cron_lock:
        queued_ids = {job.id for job in cron_queue}
        for delivered in jobs:
            current = scheduled_jobs.get(delivered.id)
            if current is None:
                continue
            current.pending_delivery = True
            if current.id not in queued_ids:
                cron_queue.append(current)
                queued_ids.add(current.id)
#异常退回机制：如果在 agent_loop 里把 [Scheduled] ... 塞进 messages 后调用大模型 API 报错（比如网络超时），就会调用 restore_cron_jobs() 把这批任务重新塞回 cron_queue，等下一次轮询重新投递，保证任务不会因为一次网络抖动而静默丢失

def has_cron_queue() -> bool:
    with cron_lock:
        return bool(cron_queue)

#3 个新增工具包装与注册
def run_schedule_cron(cron: str, prompt: str, recurring: bool = True,#调用 schedule_job；如果返回的是字符串，说明校验报错，加上 "Error: " 前缀；如果返回 CronJob 对象，拼出 "Scheduled cron_xxxxxxxx: ..." 返回给模型
                      durable: bool = True) -> str:
    result = schedule_job(cron, prompt, recurring, durable)
    if isinstance(result, str):
        return f"Error: {result}"
    return f"Scheduled {result.id}: {cron} -> {prompt}"


def run_list_crons() -> str:#加锁读取所有任务，格式化成可读列表，标明[recurring/one-shot, durable/session]
    with cron_lock:
        jobs = list(scheduled_jobs.values())
    if not jobs:
        return "No cron jobs."

    lines = []
    for job in jobs:
        frequency = "recurring" if job.recurring else "one-shot"
        storage = "durable" if job.durable else "session"
        lines.append(
            f"{job.id}: {job.cron} -> {job.prompt[:60]} "
            f"[{frequency}, {storage}]"
        )
    return "\n".join(lines)


def run_cancel_cron(job_id: str) -> str:#调用 cancel_job(job_id) 删除任务并返回结果。
    return cancel_job(job_id)


TOOLS.extend([#后面紧接着通过 TOOLS.extend([...]) 和 TOOL_HANDLERS.update({...}) 把这 3 个工具注册进全局工具表。
    {"name": "schedule_cron",
     "description": "Schedule a prompt with a 5-field cron expression.",
     "input_schema": {"type": "object",
                      "properties": {
                          "cron": {"type": "string"},
                          "prompt": {"type": "string"},
                          "recurring": {"type": "boolean"},
                          "durable": {"type": "boolean"}},
                      "required": ["cron", "prompt"]}},
    {"name": "list_crons", "description": "List scheduled cron jobs.",
     "input_schema": {"type": "object", "properties": {}, "required": []}},
    {"name": "cancel_cron", "description": "Cancel a cron job by ID.",
     "input_schema": {"type": "object",
                      "properties": {"job_id": {"type": "string"}},
                      "required": ["job_id"]}},
])

TOOL_HANDLERS.update({
    "schedule_cron": run_schedule_cron,
    "list_crons": run_list_crons,
    "cancel_cron": run_cancel_cron,
})


def execute_tool(block) -> str:
    blocked = trigger_hooks("PreToolUse", block)
    if blocked is not None:
        return str(blocked)

    handler = TOOL_HANDLERS.get(block.name)
    try:
        output = handler(**block.input) if handler else f"Unknown: {block.name}"
    except Exception as error:
        output = f"Error: {error}"
    trigger_hooks("PostToolUse", block, output)
    return str(output)

#双后台线程 + agent_lock 并发调度与主循环（第 581～688 行）
# -- Scheduler and agent loop --
#9.1 全局并发原语与每秒调度线程
RUNTIME_STOP = threading.Event()#线程停止信号灯。调用 .set() 时，所有后台线程都会优雅退出。
runtime_threads: list[threading.Thread] = []
runtime_started = False
runtime_lock = threading.Lock()
agent_lock = threading.Lock()#全局会话互斥锁（最关键的一把锁）。它保证“用户手动对话回合”和“后台定时任务回合”同一时间只能有一个在操作 session_history 和调用大模型，防止两条对话同时往 session_history 里写消息把上下文搞乱。
session_history: list = []


def cron_scheduler_loop(stop_event: threading.Event = RUNTIME_STOP):#线程 1（闹钟检查员）。stop_event.wait(1.0) 每隔 1 秒醒来一次（比 time.sleep(1.0) 更好，因为一旦收到停止信号能立刻唤醒退出不用等满 1 秒），调用 poll_due_jobs(datetime.now()) 检查有没有任务到期
    while not stop_event.wait(1.0):
        poll_due_jobs(datetime.now())


def agent_loop(messages: list, context: dict | None = None):#消费定时队列与确认/回滚闭环
    fired = consume_cron_queue()
    scheduled_start = len(messages)
    for job in fired:
        messages.append({"role": "user", "content": f"[Scheduled] {job.prompt}"})
        print(f"  [cron] delivered {job.id}: {job.prompt[:60]}")
#进入 agent_loop 时，先调 consume_cron_queue() 取出所有到期任务，记下当前历史消息长度 scheduled_start，然后把每个到期任务包装成 {"role": "user", "content": f"[Scheduled] {job.prompt}"} 追加进 messages，并打印 [cron] delivered ...
    waiting_for_ack = list(fired)#记下这批“刚塞进对话、正等待大模型成功接收”的任务名单。
    while True:
        try:
            response = client.messages.create(
                model=MODEL,
                system=SYSTEM,
                messages=messages,
                tools=TOOLS,
                max_tokens=8000,
            )
        except Exception as error:
            if waiting_for_ack:
                del messages[scheduled_start:]
                restore_cron_jobs(waiting_for_ack)
            print(f"  [error] {type(error).__name__}: {error}")
            return context
#如果调用 client.messages.create() 失败，立刻用 del messages[scheduled_start:] 把刚才塞进去的 [Scheduled] 消息从历史记录里删干净，再调用 restore_cron_jobs(waiting_for_ack) 把任务退回队列，等待下次重试。
        messages.append({"role": "assistant", "content": response.content})
        if waiting_for_ack:
            try:
                acknowledge_cron_jobs(waiting_for_ack)
            except Exception as error:
                print(f"  [cron] acknowledgement failed: {error}")
            waiting_for_ack = []
#一旦 client.messages.create() 成功返回，说明模型已经成功接收到定时指令了，立刻调用 acknowledge_cron_jobs(waiting_for_ack) 核销任务（一次性任务删除，周期任务清除 pending_delivery），并清空 waiting_for_ack
        tool_calls = [
            block for block in response.content if block.type == "tool_use"
        ]
        if not tool_calls:
            force = trigger_hooks("Stop", messages)
            if force:
                messages.append({"role": "user", "content": force})
                continue
            return context

        results = []
        for block in tool_calls:
            output = execute_tool(block)
            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output,
            })
        messages.append({"role": "user", "content": results})


def print_latest_assistant_text(messages: list):
    for message in reversed(messages):
        if message.get("role") != "assistant":
            continue
        content = message.get("content", "")
        if isinstance(content, str):
            print(content)
        else:
            for block in content:
                if getattr(block, "type", None) == "text":
                    print(block.text)
                elif isinstance(block, dict) and block.get("type") == "text":
                    print(block.get("text", ""))
        return


def run_agent_turn_locked(user_query: str | None = None):
    if user_query is not None:
        trigger_hooks("UserPromptSubmit", user_query)
        session_history.append({"role": "user", "content": user_query})
    agent_loop(session_history)
    print_latest_assistant_text(session_history)
    print()


def queue_processor_loop(stop_event: threading.Event = RUNTIME_STOP):
    while not stop_event.wait(0.2):#线程 2（队列消费者），每 0.2 秒检查一次队列。
        if not has_cron_queue() or not agent_lock.acquire(blocking=False):#如果队列是空的，跳过
            continue
        try:
            if has_cron_queue():
                run_agent_turn_locked()
        finally:
            agent_lock.release()
#agent_lock.acquire(blocking=False)（非阻塞尝试抢锁）：如果此时你正在终端里和 Agent 对话（主线程正拿着 agent_lock），这里会立刻返回 False 跳过，绝不打断你正在进行的对话；一旦你这轮对话结束释放了锁，0.2 秒内它就能抢到锁，自动调用 run_agent_turn_locked() 启动一轮定时任务执行并把结果打印到屏幕上。

def start_runtime_threads():
    global runtime_started
    with runtime_lock:
        if runtime_started:
            return
        load_durable_jobs()
        RUNTIME_STOP.clear()
        runtime_threads.extend([
            threading.Thread(
                target=cron_scheduler_loop,
                name="cron-scheduler",
                daemon=True,
            ),
            threading.Thread(
                target=queue_processor_loop,
                name="cron-queue-processor",
                daemon=True,
            ),
        ])
        for thread in runtime_threads:
            thread.start()
        runtime_started = True


def stop_runtime_threads():
    global runtime_started
    with runtime_lock:
        if not runtime_started:
            return
        RUNTIME_STOP.set()
        for thread in runtime_threads:
            thread.join(timeout=1)
        runtime_threads.clear()
        runtime_started = False


if __name__ == "__main__":
    print("s12: Cron Scheduler - run prompts on a local schedule")
    print("Enter a question, press Enter to send. Type q to quit.\n")
    start_runtime_threads()#只有直接运行脚本时才加载
    try:
        while True:
            try:
                # \001/\002 tell Readline the ANSI escapes have zero display width.
                query = input("\001\033[36m\002s12 >> \001\033[0m\002")
            except (EOFError, KeyboardInterrupt):
                break
            if not query.strip():
                continue
            if query.strip().lower() in ("q", "exit"):
                break
            with agent_lock:#run_agent_turn_locked(query)：你每次敲回车发问题时，主线程也会先获取 agent_lock，保证跟后台定时回合彻底互斥。
                run_agent_turn_locked(query)
    finally:
        stop_runtime_threads()#输入 q 退出时，触发 RUNTIME_STOP.set() 并 join(timeout=1) 等待后台线程安全收尾。
# 一、s12 到底是怎么实现的？（只看这 3 步）
# 1. 内存里的 3 个核心东西
# scheduled_jobs（闹钟登记本）：一个字典，存着你定下的所有闹钟（同时备份在硬盘 .scheduled_tasks.json 里，防止重启丢失）。

# cron_queue（已响铃待办箱）：一个列表。哪个闹钟到点了，就被丢进这个箱子排队等执行。

# agent_lock（房间门锁）：一把互斥锁。只要你正在和 Agent 聊天，主线程就锁着门；只有你聊完了把门打开，定时任务才能进去用大模型。（防止定时任务和你的提问同时往 session_history 里塞消息把对话搞乱。）

# 2. 后台偷偷跑着的 2 个死循环（在 start_runtime_threads() 里启动）
# 线程 1：cron_scheduler_loop（看表员）
# 每隔 1 秒看一次电脑时间，调 poll_due_jobs() 对比 scheduled_jobs 里的闹钟。发现哪个闹钟到点了，就把它塞进 cron_queue（待办箱），然后继续看表，它自己绝不调大模型。

# 线程 2：queue_processor_loop（执行员）
# 每隔 0.2 秒瞄一眼 cron_queue（待办箱）：

# 箱子空着？继续睡 0.2 秒。

# 箱子里有任务？尝试拧一下门锁 agent_lock.acquire(blocking=False)。

# 如果你正在聊天（锁被占着），它不硬闯，等下次再试；如果你没在聊天（抢到锁了），它就调用 agent_loop()。

# 3. 闹钟响了之后，agent_loop() 怎么唤醒大模型？
# 大模型本身没有“定时概念”，它只会回复用户消息。所以 agent_loop() 干了一个很聪明的转换：

# 从 cron_queue 取出到期的任务，伪装成一条普通用户消息塞进对话历史：
# messages.append({"role": "user", "content": "[Scheduled] run date"})

# 然后正常调 client.messages.create()。大模型一看：“哦，用户发消息让我 run date 了”，于是就自动调 bash 工具把活干了。

# 二、把那 3 句“面试黑话”翻译成大白话（对照代码）
# 刚才那段面试话术之所以看不懂，是因为把上面这些直白的逻辑包装成了术语。面试时你不用背黑话，直接用大白话把代码逻辑讲出来，面试官反而觉得你真写过：

# 1. 对应第一点（线程分工 + 门锁）
# 代码里实际写的：cron_scheduler_loop（每秒看时间） + queue_processor_loop（每 0.2 秒看队列） + agent_lock（锁）。

# 面试大白话怎么说：

# “我开了两个后台线程。一个线程专门每秒看时间，到点了就把任务丢进内存队列，不直接调大模型，避免卡住计时；另一个线程专门盯着队列，拿到任务后先用 agent_lock 判断主线程是不是空闲。如果用户正在终端里对话，定时任务就先等着，等用户聊完了再抢锁启动 agent_loop，把任务伪装成 [Scheduled] 用户消息发给模型执行，这样不会把上下文历史写乱。”

# 2. 对应第二点（防断电写坏文件 + 防漏发）
# 代码里实际写的：save_durable_jobs() 里的 .tmp + os.replace()；agent_loop() 里的 waiting_for_ack 和 restore_cron_jobs()。

# 面试大白话怎么说：

# “有两层防丢设计。第一，保存任务到 .scheduled_tasks.json 时，我不直接覆盖原文件，而是先写进一个带进程号的 .tmp 临时文件，写完再用 os.replace() 瞬间替换过去，这样哪怕写到一半程序崩溃，原文件也不会损坏。第二，任务到点交给大模型时，先标成 pending_delivery=True，等大模型 API 真正返回成功了，才调 acknowledge_cron_jobs() 核销掉；如果调 API 断网报错了，代码会把刚塞进对话的消息删掉，再调 restore_cron_jobs() 把任务退回队列，下一轮自动重试。”

# 3. 对应第三点（后台线程禁止弹窗问人）
# 代码里实际写的：request_permission() 里的 if threading.current_thread() is not threading.main_thread():。

# 面试大白话怎么说：

# “因为定时任务是在后台线程里自动跑的，而主线程此时正在终端里用 input() 等用户输入新问题。如果定时任务触发了危险命令（比如删文件），在权限钩子 request_permission 里我会先判断当前是不是主线程——如果不是主线程，直接拒绝执行，绝不让它在后台调 input() 和主终端抢键盘输入。”