#!/usr/bin/env python3
"""
s10_task_system.py - Task System

    .tasks/
      task_a1b2c3d4.json  {status: completed, blockedBy: []}
      task_e5f6a7b8.json  {status: pending, blockedBy: [task_a1b2c3d4]}
      task_11223344.json  {status: pending, blockedBy: [task_e5f6a7b8]}

    Dependency graph:

    +-----------+      +-----------+      +-----------+
    | schema    | ---> | API       | ---> | tests     |
    | completed |      | pending   |      | pending   |
    +-----------+      +-----------+      +-----------+

    can_start(API) is true because schema is completed.

    Task lifecycle:

    pending --claim_task--> in_progress --complete_task--> completed
"""

import glob
import json
import os
import re
import secrets
import subprocess
from dataclasses import asdict, dataclass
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
SYSTEM = (
    f"You are a coding agent at {WORKDIR}. Environment: {ENVIRONMENT_PROMPT}. "
    "Use task tools to track dependencies and progress. Create all task nodes "
    "first. After create_task returns runtime-generated IDs, use update_task "
    "with those exact IDs to add dependencies."
)


# -- New in s10: persistent task records --

TASKS_DIR = WORKDIR / ".tasks"
TASK_ID_PATTERN = re.compile(r"^task_[0-9a-f]{8}$")


@dataclass
class Task:
    id: str
    subject: str
    description: str
    status: str
    owner: str | None
    blockedBy: list[str]


class TaskStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def _root(self, create: bool = False) -> Path:
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        root = self.directory.resolve()
        if not root.is_relative_to(WORKDIR.resolve()):
            raise ValueError("Task store escapes the workspace")
        return root

    def _path(self, task_id: str, create_root: bool = False) -> Path:
        if not isinstance(task_id, str) or not TASK_ID_PATTERN.fullmatch(task_id):
            raise ValueError(f"Invalid task ID: {task_id!r}")
        root = self._root(create=create_root)
        path = (root / f"{task_id}.json").resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"Invalid task ID: {task_id!r}")
        return path

    def exists(self, task_id: str) -> bool:
        return self._path(task_id).is_file()

    def create(self, subject: str, description: str = "") -> Task:
        subject = subject.strip()
        if not subject:
            raise ValueError("Task subject cannot be empty")

        self._root(create=True)
        for _ in range(100):
            task = Task(
                id=f"task_{secrets.token_hex(4)}",
                subject=subject,
                description=description,
                status="pending",
                owner=None,
                blockedBy=[],
            )
            try:
                with self._path(task.id, create_root=True).open(
                    "x", encoding="utf-8"
                ) as handle:
                    json.dump(asdict(task), handle, indent=2)
                return task
            except FileExistsError:
                continue
        raise RuntimeError("Could not allocate a unique task ID")

    def _depends_on(self, task_id: str, target_id: str) -> bool:
        """Return whether task_id transitively depends on target_id."""
        pending = [task_id]
        visited = set()
        while pending:
            current = pending.pop()
            if current == target_id:
                return True
            if current in visited:
                continue
            visited.add(current)
            pending.extend(self.load(current).blockedBy)
        return False

    def update_dependencies(self, task_id: str,
                            add_blocked_by: list[str]) -> Task:
        if not isinstance(add_blocked_by, list):
            raise ValueError("addBlockedBy must be a list of task IDs")

        task = self.load(task_id)
        if task.status != "pending" or task.owner is not None:
            raise ValueError(
                f"Task {task_id} dependencies can only be updated while "
                "pending and unowned"
            )

        dependencies = list(dict.fromkeys(add_blocked_by))
        for dependency in dependencies:
            if dependency == task_id:
                raise ValueError("Task cannot depend on itself")
            if not self.exists(dependency):
                raise ValueError(f"Dependency not found: {dependency}")
            if dependency not in task.blockedBy and self._depends_on(
                dependency, task_id
            ):
                raise ValueError(
                    f"Dependency cycle detected: {task_id} -> {dependency}"
                )

        task.blockedBy.extend(
            dependency for dependency in dependencies
            if dependency not in task.blockedBy
        )
        self.save(task)
        return task
#TaskStore 的读写与列表方法
    def save(self, task: Task) -> None:#把任务对象覆盖写入硬盘第 1 行 def save(self, task: Task) -> None:：接收一个 Task 对象（比如刚修改了 status 或 blockedBy 的任务），无返回值（None）。
        self._path(task.id, create_root=True).write_text(#self._path(task.id, create_root=True)：根据 task.id 算出文件路径（如 .tasks/task_a1b2c3d4.json），create_root=True 确保 .tasks/ 目录存在。
            json.dumps(asdict(task), indent=2),#asdict(task)：把 Task 数据类转成普通字典{"id": ..., "subject": ..., ...}。
            encoding="utf-8",#json.dumps(..., indent=2)：把字典序列化成缩进 2 格的漂亮 JSON 字符串。
        )
#.write_text(..., encoding="utf-8")：覆盖写入该 .json 文件（与 create() 里的 "x" 模式不同，更新状态必须允许覆盖原文件）。

    def load(self, task_id: str) -> Task:#load()：从硬盘读取 JSON 还原成 Task 对象，接收任务 ID 字符串，返回一个 Task 对象。
        data = json.loads(self._path(task_id).read_text(encoding="utf-8"))#先用 _path(task_id) 校验 ID 格式并拿到路径，再用 .read_text() 读出文件内容，最后用 json.loads() 解析成 Python 字典 data
        task = Task(**data)#**data 是字典解包，把字典里的 6 个键值对（id=..., subject=..., status=... 等）自动对应填进 Task 类的 6 个属性里，生成一个 Task 实例。
        if task.id != task_id:#防止有人手动改坏了文件内容，导致文件内部的 "id" 字段和文件名不一致；不一致直接抛 ValueError
            raise ValueError(f"Task file ID does not match {task_id}")
        if task.status not in ("pending", "in_progress", "completed"):#if task.status not in ("pending", "in_progress", "completed"):：校验状态值合法性，防止出现非法状态字符串。
            raise ValueError(f"Invalid task status: {task.status}")
        return task#return task：返回校验通过的 Task 对象

    def list(self) -> list[Task]:#扫描并加载所有任务不接收外部参数，返回一个装满 Task 对象的列表。
        if not self.directory.exists():#如果一次任务都还没创建过
            return []#.tasks/ 文件夹还不存在，直接返回空列表 []，不报错
        root = self._root()#拿到 .tasks/ 的安全绝对路径
        return [self.load(path.stem)#self.load(path.stem)：逐个加载成 Task 对象，组成列表返回。
                for path in sorted(root.glob("task_*.json"))]#root.glob("task_*.json")：找出目录下所有以 task_ 开头、.json 结尾的文件。sorted(...)：按文件名字母顺序排好path.stem：去掉 .json 后缀的纯文件名（例如 task_a1b2c3d4.json 的 .stem 就是 "task_a1b2c3d4"）

#全局实例与转发函数
TASKS = TaskStore(TASKS_DIR)#TASKS = TaskStore(TASKS_DIR)：实例化一个全局唯一的任务仓库对象 TASKS，绑定到 .tasks 目录。


def create_task(subject: str, description: str = "") -> Task:#create_task(subject, description="")：接收任务标题和可选描述，转发调用 TASKS.create(...)，返回新建的 Task 对象。
    return TASKS.create(subject, description)


def update_task(task_id: str, addBlockedBy: list[str]) -> Task:#接收目标任务 ID 和前置依赖 ID 列表（注意这里参数名叫驼峰 addBlockedBy，是为了和后面 TOOLS Schema 里的参数名保持一致），转发调用 TASKS.update_dependencies(...)
    return TASKS.update_dependencies(task_id, addBlockedBy)


def load_task(task_id: str) -> Task:#转发调用 TASKS.load(task_id)，返回单个 Task 对象
    return TASKS.load(task_id)


def list_tasks() -> list[Task]:#转发调用 TASKS.list()，返回所有 Task 对象的列表。
    return TASKS.list()


def get_task(task_id: str) -> str:#先调 load_task(task_id) 拿到 Task 对象，再用 asdict(...) 转成字典，最后用 json.dumps(..., indent=2) 转成格式化的 JSON 字符串返回（因为工具返回给模型的必须是字符串 str）
    return json.dumps(asdict(load_task(task_id)), indent=2)

#依赖判断函数
def incomplete_dependencies(task: Task) -> list[str]:#接收一个 Task 对象，返回它里面还没完成的前置任务 ID 列表。
    incomplete = []#初始化一个空列表，用来收集卡住当前任务的依赖 ID
    for dependency in task.blockedBy:#遍历当前任务记录的所有前置依赖 ID
        try:
            if load_task(dependency).status != "completed":#去硬盘加载这个前置任务，检查它的状态是不是 "completed"
                incomplete.append(dependency)#只要不是已完成（比如还是 "pending" 或 "in_progress"），就执行下一行 incomplete.append(dependency) 把它记入未完成列表。
        except (FileNotFoundError, ValueError):
            incomplete.append(dependency)#万一这个前置任务的 .json 文件被误删了（FileNotFoundError）或者损坏了（ValueError），也当成“未完成”处理，防止任务在依赖缺失的情况下盲目启动。
    return incomplete#return incomplete：返回所有未完成的依赖 ID 列表


def can_start(task_id: str) -> bool:#接收任务 ID，返回布尔值表示现在能不能开始做。
    return not incomplete_dependencies(load_task(task_id))#先加载任务并查出未完成依赖列表；如果列表为空 []，not [] 结果为 True（可以开始）；只要列表里还有至少一个未完成 ID，not [...] 结果为 False（不能开始）。

#6 个新增工具的包装函数
#模型调用工具时，底层调度器 execute_tool 会直接调用下面这 6 个函数，它们的返回值都是发给模型看的 str 字符串。
#定义函数 complete_task
def claim_task(task_id: str, owner: str = "agent") -> str:#定义函数 claim_task，用来把任务从“待办”变成“进行中，task_id: str：要认领的任务 ID（如 "task_a1b2c3d4"），由外层和run_claim_task(task_id) 传入，源头是模型调用 claim_task 工具时传的参数。
#run_claim_task(task_id) 传入，源头是模型调用 claim_task 工具时传的参数。owner: str = "agent"：认领人的名字，默认值是 "agent"-> str：返回值类型注解，函数最终返回一个字符串，作为 tool_result 传回给模型。
    task = load_task(task_id)#执行内容：调用 load_task(task_id)（内部执行 TASKS.load(task_id)）数据变化：去硬盘读取 .tasks/task_a1b2c3d4.json，校验 ID 格式和状态合法后，还原成一个 Task 对象赋值给变量 task
    if task.status != "pending":#执行内容：判断当前任务的 status 属性是否不等于 "pending"（待办）。
        return f"Task {task_id} is {task.status}, cannot claim"#只有处于 "pending" 状态的任务才允许被认领。如果它已经是 "in_progress"（别人正在做）或 "completed"（已经做完了），必须拦住，防止重复干活。
#执行内容：如果第 3 行条件成立，直接结束函数，返回错误提示字符串（例如"Task task_a1b2c3d4 is completed, cannot claim"），不修改硬盘上的文件。
    dependencies = incomplete_dependencies(task)#执行内容：调用 incomplete_dependencies(task)，检查 task.blockedBy 列表里的所有前置任务。
#数据变化：dependencies 会得到一个列表，里面装着还没完成的前置任务 ID（例如 ["task_11111111"]；如果前置任务全完成了，就是空列表 []）
    if dependencies:#执行内容：判断 dependencies 列表是否非空（在 Python 中，非空列表为 True，空列表 [] 为 False
        return f"Blocked by: {dependencies}"#执行内容：如果第 6 行条件成立，立刻结束函数并返回"Blocked by: ['task_11111111']"，告诉模型“这个任务还被前面卡着，先去做依赖项”。
    task.owner = owner#执行内容：把内存里 task 对象的 owner 属性从 None 改成 "agent"为什么要这样写？ 记录是谁认领了这个任务，后面调用 complete_task 时要核对认领人是不是同一个人
    task.status = "in_progress"#执行内容：把内存里 task 对象的 status 属性从 "pending" 改成 "in_progress"（进行中）。
    TASKS.save(task)#执行内容：调用 TASKS.save(task)，把修改后的 task 转成 JSON 覆盖写回硬盘上的 .tasks/task_a1b2c3d4.json。
#为什么要这样写？ 把状态变更持久化到磁盘，即使程序退出或上下文压缩，这个任务的认领状态也不会丢失。
    print(f"  [claim] {task.subject} -> in_progress (owner: {owner})")#执行内容：在终端控制台打印一行状态日志（例如[claim] Build schema -> in_progress (owner: agent)），方便你在运行窗口里看到进度变化。
    return f"Claimed {task.id} ({task.subject})"#执行内容：返回确认字符串（例如 "Claimed task_a1b2c3d4 (Build schema)"）作为 tool_result 给模型，通知它认领成功，可以开始写代码或执行具体操作了。

#收尾与自动计算“新解锁任务
def complete_task(task_id: str, owner: str = "agent") -> str:
    task = load_task(task_id)
    if task.status != "in_progress":#两道状态与归属校验没经过 claim_task 认领的任务不能直接点完成。
        return f"Task {task_id} is {task.status}, cannot complete"
    if task.owner != owner:#谁认领的只能由谁完成，防止越权操作。
        return f"Task {task_id} is owned by {task.owner}, not {owner}"
    ready_before = {#在把当前任务改成 completed 之前，先扫描一遍所有任务，用集合 {...} 记下那些“本来就已经满足全部前置依赖、随时可启动的 pending 任务 ID”（排除 blockedBy 为空的自由任务）
        candidate.id
        for candidate in list_tasks()
        if candidate.status == "pending"
        and candidate.blockedBy
        and can_start(candidate.id)
    }
    task.status = "completed"#把当前任务设为 "completed" 并调用 TASKS.save(task) 写入硬盘（必须先落盘，下一步重新扫描才会生效）
    TASKS.save(task)
    unblocked = [candidate.subject for candidate in list_tasks()#再次扫描所有任务，筛选出 can_start(candidate.id) 为 True 且 candidate.id not in ready_before 的任务标题。
                 if candidate.status == "pending"
                 and candidate.blockedBy
                 and candidate.id not in ready_before
                 and can_start(candidate.id)]
    print(f"  [complete] {task.subject}")
    message = f"Completed {task.id} ({task.subject})"
    if unblocked:
        message += f"\nUnblocked: {', '.join(unblocked)}"
        print(f"  [unblocked] {', '.join(unblocked)}")
    return message
#为什么要做差集？ 排除掉“早就可以开始但一直没人领”的任务，精准找出纯粹因为当前任务刚完成才解除阻塞的后续任务
#返回提示引导模型继续推进如果 unblocked 非空，在返回字符串末尾追加 \nUnblocked: 任务名，直接提示模型下一步该去 claim_task 认领谁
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
        return output[:50000] if output else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"


def run_read(path: str, limit: int | None = None) -> str:
    try:
        lines = (WORKDIR / path).resolve().read_text(encoding="utf-8").splitlines()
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

#这一组函数负责对接 TOOL_HANDLERS，把内部的 Task 对象转换成模型能看懂的纯文本：
def run_create_task(subject: str, description: str = "") -> str:#调用 create_task 建文件后，故意返回 f"Created {task.id}: {task.subject}"——把运行时生成的 8 位随机 ID 放在最前面，方便模型下一步拿着这个 ID 调 update_task 连依赖
    task = create_task(subject, description)
    print(f"  [create] {task.subject}")
    return f"Created {task.id}: {task.subject}"


def run_update_task(task_id: str, addBlockedBy: list[str]) -> str:#调用 update_task 写入 blockedBy 并检测死循环，返回更新后的依赖列表。
    task = update_task(task_id, addBlockedBy)
    dependencies = ", ".join(task.blockedBy) or "(none)"
    print(f"  [update] {task.subject} blockedBy: {dependencies}")
    return f"Updated {task.id} blockedBy: {dependencies}"


def run_list_tasks() -> str:#遍历所有 .json 文件，把状态映射为 [ ]（pending）、[>]（in_progress）、[x]（completed），拼出带 [owner] 和 (blockedBy: ...) 的全局看板。
    tasks = list_tasks()
    if not tasks:
        return "No tasks. Use create_task to add some."
    lines = []
    for task in tasks:
        marker = {
            "pending": "[ ]",
            "in_progress": "[>]",
            "completed": "[x]",
        }.get(task.status, "[?]")
        dependencies = (
            f" (blockedBy: {', '.join(task.blockedBy)})"
            if task.blockedBy else ""
        )
        owner = f" [{task.owner}]" if task.owner else ""
        lines.append(
            f"{marker} {task.id}: {task.subject} "
            f"[{task.status}]{owner}{dependencies}"
        )
    return "\n".join(lines)

#薄包装层，默认将单 Agent 身份固定传入 owner="agent"。
def run_get_task(task_id: str) -> str:
    return get_task(task_id)


def run_claim_task(task_id: str) -> str:
    return claim_task(task_id, owner="agent")


def run_complete_task(task_id: str) -> str:
    return complete_task(task_id, owner="agent")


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
    {"name": "create_task", "description": "Create a task and return its runtime-generated ID.",
     "input_schema": {"type": "object", "properties": {"subject": {"type": "string"}, "description": {"type": "string"}}, "required": ["subject"], "additionalProperties": False}},
    {"name": "update_task", "description": "Add dependencies using IDs returned by create_task.",
     "input_schema": {"type": "object", "properties": {"task_id": {"type": "string", "pattern": "^task_[0-9a-f]{8}$"}, "addBlockedBy": {"type": "array", "items": {"type": "string", "pattern": "^task_[0-9a-f]{8}$"}, "minItems": 1}}, "required": ["task_id", "addBlockedBy"], "additionalProperties": False}},
    {"name": "list_tasks", "description": "List tasks with status, owner, and dependencies.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_task", "description": "Get a task by ID.",
     "input_schema": {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]}},
    {"name": "claim_task", "description": "Claim a pending task whose dependencies are complete.",
     "input_schema": {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]}},
    {"name": "complete_task", "description": "Complete the task claimed by this agent.",
     "input_schema": {"type": "object", "properties": {"task_id": {"type": "string"}}, "required": ["task_id"]}},
]

TOOL_HANDLERS = {
    "bash": run_bash,
    "read_file": run_read,
    "write_file": run_write,
    "edit_file": run_edit,
    "glob": run_glob,
    "create_task": run_create_task,
    "update_task": run_update_task,
    "list_tasks": run_list_tasks,
    "get_task": run_get_task,
    "claim_task": run_claim_task,
    "complete_task": run_complete_task,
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


def context_hook(query: str):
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


register_hook("UserPromptSubmit", context_hook)
register_hook("PreToolUse", permission_hook)
register_hook("PreToolUse", log_hook)
register_hook("PostToolUse", large_output_hook)
register_hook("Stop", summary_hook)


def execute_tool(block) -> str:
    blocked = trigger_hooks("PreToolUse", block)
    if blocked:
        return str(blocked)

    handler = TOOL_HANDLERS.get(block.name)
    try:
        output = handler(**block.input) if handler else f"Unknown: {block.name}"
    except Exception as error:
        output = f"Error: {error}"

    trigger_hooks("PostToolUse", block, output)
    return str(output)


# -- Agent loop --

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
        messages.append({"role": "user", "content": results})


if __name__ == "__main__":
    print("s10: Task System - dependencies and task state")
    print("Enter a question, press Enter to send. Type q to quit.\n")

    history = []
    while True:
        try:
            # \001/\002 tell Readline the ANSI escapes have zero display width.
            query = input("\001\033[36m\002s10 >> \001\033[0m\002")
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
