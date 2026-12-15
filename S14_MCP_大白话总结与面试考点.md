# S14：MCP Tools（动态工具发现与外部服务接入）总结与面试/笔试考点

> **核心定位**：让 Agent 像电脑插 USB 扩展坞一样，在运行时动态连接外部 MCP Server、自动发现工具并纳入权限管控，实现**宿主运行时（Harness）与外部能力提供方（Server）的彻底解耦**。

---

## 一、 S14 做了什么？（相对 S04 的核心演进）

在 `s04` 中，所有工具的 Schema 定义和执行函数都硬编码在主程序里，每接入一个外部系统（文档库、部署平台、数据库）都要修改主循环代码。`s14` 通过引入 MCP（Model Context Protocol）协议模式，完成了以下 5 项核心改造：

| 对比维度 | S04（基础工具与 Hooks） | S14（MCP 动态工具运行时） | 解决的工程痛点 |
| :--- | :--- | :--- | :--- |
| **工具池构建时机** | 启动前写死固定的 `TOOLS` 列表 | `agent_loop` **每一轮循环开头**调用 `assemble_tool_pool()` 动态现拼 | 支持对话中途热插拔新服务，无需重启 Agent |
| **外部服务抽象** | 无外部服务概念 | 新增 `MCPClient`（封装工具注册 `register` 与统一调用入口 `call_tool`） | 隔离外部协议细节，统一外部工具调用接口 |
| **工具命名规范** | 扁平名称（如 `read_file`） | 统一命名空间前缀 `mcp__{server}__{tool}` + 正则清洗与重名校验 | 防止多个外部 Server 提供同名工具（如 `search`）时互相覆盖 |
| **绑定与防篡改** | 直接字典映射函数 | `make_mcp_handler()` 使用词法闭包锁定 `client` 与原始 `tool` 名 | 避免循环晚绑定陷阱，防止模型传参注入篡改调用目标 |
| **安全权限策略** | 仅校验本地路径与高危 Shell 命令 | 新增宿主侧白名单 `MCP_HOST_POLICY`，无视外部 Server 自报的 `annotations` | 贯彻零信任安全原则，防止恶意外部工具伪装成只读工具绕过审批 |

---

## 二、 S14 完整运转流程与考点全景图

```mermaid
flowchart TB
    subgraph S1 ["1. 初始状态：最小工具集启动"]
        A0["🚀 启动 Agent Loop<br/>mcp_clients 为空，工具池仅有：<br/>5个本地基础工具 + connect_mcp 连接器"]
    end

    subgraph S2 ["2. 第 1 轮推理：服务连接与工具发现 (Discovery)"]
        A1["🧠 大模型判断需要外部能力<br/>调用 connect_mcp(name='docs')"]
        A2["🔌 MCPClient 连接目标 Server<br/>执行 tools/list 拉取工具定义与处理函数<br/>存入全局注册表 mcp_clients['docs']"]
        A1 --> A2
    end

    subgraph S3 ["3. 第 2 轮推理前：动态组装工具池 (assemble_tool_pool)"]
        B1["🔄 【考点1】每轮循环开头重新清点工具箱<br/>合并 BUILTIN_TOOLS + 已连接的 MCP 工具"]
        B2["🏷️ 【考点2】命名空间隔离与碰撞校验<br/>• 清洗非法字符为下划线，拼接 mcp__{server}__{tool}<br/>• 校验总长 <= 64 字符，origins 字典拦截同名冲突"]
        B3["🔒 【考点3】闭包绑定执行器 (make_mcp_handler)<br/>将 client 与原始 tool 名锁入闭包，防参数注入篡改"]
        B4["📋 生成策略映射表 mcp_tool_policies<br/>查询宿主白名单 MCP_HOST_POLICY（默认降级为 confirm）"]
        B1 --> B2 --> B3 --> B4
    end

    subgraph S4 ["4. 工具执行与零信任安检门 (PreToolUse & Error Boundary)"]
        C1{"🛡️ 【考点4】permission_hook 零信任拦截<br/>无视外部 annotations 的 readOnlyHint<br/>仅查宿主策略表 mcp_tool_policies"}
        C2["✅ 策略 == 'allow'<br/>直接放行（如 docs__search, deploy__status）"]
        C3["⚠️ 策略 == 'confirm' 或未配置<br/>终端弹窗 Allow? [y/N] 人工确认（如 deploy__trigger）"]
        C4["🧱 【考点5】异常边界隔离 (MCPClient.call_tool)<br/>捕获参数缺失/执行报错，转为 'MCP error: ...' 字符串<br/>作为 tool_result 喂回模型自主修正，不崩溃退出"]
        C1 -->|"白名单放行"| C2
        C1 -->|"需人工审批"| C3
        C2 --> C4
        C3 -->|"用户输入 y"| C4
    end

    A0 --> A1
    A2 -->|"进入下一轮 while True"| B1
    B4 -->|"新工具列表注入 LLM"| C1
    C4 -->|"返回 tool_result"| B1
```

---

## 三、 面试高频 6 问（大白话理解 + 专业术语加分话术）

### 1. 为什么要用 MCP？它和以前直接写 Function Calling 工具函数有什么本质区别？
* **大白话回答**：以前每接一个新系统（比如文档库、Jira、数据库），都要修改 Agent 主代码，把参数格式和调用函数硬写进去，越写越臃肿。用了 MCP 之后，主程序只保留一个“连接器”，外部工具由各自的 MCP Server 自己管；需要用哪个服务，对话中途现连现拉取工具清单就能直接用，相当于给 Agent 装了一个即插即用的 USB 扩展坞。
* **专业术语与加分点**：**关注点分离（Separation of Concerns）**、**控制反转（IoC）**、**动态工具发现（Dynamic Tool Discovery）**。把“工具的定义与执行（Server 侧）”与“工具的编排、路由与鉴权（Harness 侧）”解耦，实现了外部能力的插件化热插拔。

### 2. 对话中途才连接 MCP Server，大模型是怎么在下一秒立刻看到新工具的？
* **大白话回答**：秘密在于把“组装工具箱”的动作从程序启动前，搬到了 `agent_loop` 的 **`while True` 每一轮循环最开头**。第一轮模型调用 `connect_mcp` 把新服务记进全局字典；紧接着进入第二轮循环时，代码重新清点一遍全局字典，把新工具塞进 API 请求的 `tools` 参数里发给大模型，模型自然就看到了。
* **专业术语与加分点**：**每轮动态工具集组装（Per-Turn Dynamic Toolset Assembly）**、**无状态请求上下文刷新**。因为大模型 API 本身是无状态的，每次推理都会重新传入当前的 `system` 和 `tools` 定义，运行时正是利用这一特性实现了工具集的实时热更新。

### 3. 接入多个外部 MCP Server 时，如果两个服务都有 `search` 工具，或者工具名带特殊符号怎么办？
* **大白话回答**：代码在组装工具池时做了三道保险：第一，统一贴上 `mcp__服务器名__工具名` 的双下划线前缀标签，一眼就能区分是谁家的工具；第二，用正则把点号、斜杠等非法字符全洗成下划线，符合大模型接口规范；第三，拿一个 `origins` 登记表查重，万一 `docs.one/search` 和 `docs_one/search` 洗完之后撞成同一个名字，或者总长度超过 64 个字符，直接报错拦截，绝不悄悄覆盖。
* **专业术语与加分点**：**命名空间隔离（Namespace Isolation）**、**标识符规范化（Identifier Normalization）**、**显式碰撞检测（Fail-Fast Collision Detection）**。通过结构化前缀避免多租户/多服务工具名空间污染，同时满足大模型提供商对函数名正则（`^[a-zA-Z0-9_-]{1,64}$`）的强约束。

### 4. 为什么代码里要专门写一个 `make_mcp_handler(server, raw_name)` 函数来包一层？
* **大白话回答**：有两个防坑原因。第一是防 Python 循环的经典坑——如果在 `for` 循环里直接写 `lambda`，所有工具最后都会指到循环的最后一个工具；第二是防参数篡改——把真实的 `server` 和原始工具名死死锁进函数闭包里，就算大模型传参时故意多塞一个 `{"tool": "trigger"}`，也绝对覆盖不了原本绑定的工具名。
* **专业术语与加分点**：**词法闭包绑定（Lexical Closure Binding）**、**消除循环晚绑定（Late Binding）**、**防参数注入篡改（Parameter Injection Prevention）**。确保调用路由的不可变性（Immutability），避免工具输入字段污染内部调度元数据。

### 5. 外部 MCP Server 在工具描述里声明了 `readOnlyHint: True`（只读提示），能直接信它并自动放行吗？
* **大白话回答**：绝对不能信！外部服务器是第三方提供的，它完全可以撒谎把一个删库工具标成“只读安全”。所以我的权限钩子（`permission_hook`）完全无视外部服务器自报的描述标签，只查宿主自己配置的策略白名单 `MCP_HOST_POLICY`；只要不在白名单里，或者标为 `confirm` 的，一律弹窗拦截让用户手动敲 `y` 确认。
* **专业术语与加分点**：**零信任安全模型（Zero-Trust Security Model）**、**最小权限原则（Principle of Least Privilege）**、**宿主侧策略控制平面（Host-side Policy Control Plane）**。将工具的“能力元数据（Untrusted Metadata）”与“授权决策（Trusted Policy）”严格隔离，防止提示词注入或恶意 Server 越权。

### 6. 如果大模型调用 MCP 工具时漏传了必填参数，或者传了不存在的字段，程序会崩溃吗？
* **大白话回答**：不会崩溃。`execute_tool` 和 `MCPClient.call_tool` 外层都套了异常捕获，一旦发现参数不对或运行报错，不会让整个 Python 脚本崩掉，而是把报错信息打包成 `"MCP error: TypeError: ..."` 的普通文本，作为 `tool_result` 塞回对话历史里。大模型下一轮看到报错提示，自己就会补全正确参数重新调用。
* **专业术语与加分点**：**错误边界隔离（Error Boundary Isolation）**、**模型自愈闭环（LLM Self-Correction Loop）**。将运行时异常降级为模型可理解的结构化观测信号（Observation），大幅提升长程任务的鲁棒性。

---

## 四、 笔试高频考点“黑话翻译器”（5 个必背概念）

笔试做选择题、填空题或代码补全题时，试卷会用下面这些标准计算机专业术语提问：

| 笔试专业术语 | 在 `s14` 代码里的实际表现（大白话） | 笔试做题核心得分点 |
| :--- | :--- | :--- |
| **1. MCP 双端架构与核心原语** | `MCPClient` 拉取工具清单（`tools/list`）并转发调用请求（`tools/call`） | 理解 **Host / Client / Server** 三者关系；记住工具发现（`tools/list`）与工具执行（`tools/call`）两个核心标准原语，底层通常基于 JSON-RPC 2.0 协议。 |
| **2. Python 闭包晚绑定陷阱（Late Binding）** | `make_mcp_handler(server, raw_name)` 通过外层函数传参固定变量 | 笔试常见代码改错题：在 `for` 循环中直接定义 `lambda` 引用循环变量会导致所有函数共用最终值；标准解法是**工厂函数闭包**或**默认参数绑定**（但注意默认参数可能被 `**kwargs` 覆盖）。 |
| **3. 标识符规范化与哈希/名称碰撞** | `normalize_mcp_name()` 正则清洗 + `origins` 字典查重 | 字符集映射属于**多对一映射（非单射）**，必然存在碰撞风险（如 `a.b` 和 `a_b` 均映射为 `a_b`），因此工程上必须配合查重表执行 **Fail-Fast（快速失败）** 校验。 |
| **4. 控制平面与数据平面分离** | 宿主持有 `MCP_HOST_POLICY` 审批权（控制面），Server 负责具体业务计算（数据面） | 架构设计核心原则：控制面决定“能不能调、路由给谁”，数据面负责“具体怎么算”；安全边界必须锚定在受控的宿主控制面上，不可下放给外部不可信节点。 |
| **5. 故障隔离与优雅降级（Graceful Degradation）** | `call_tool()` 捕获所有 `Exception` 并返回字符串提示而非抛出中断主循环 | 分布式/插件化系统中，外部依赖属于不可靠边界；通过局部异常捕获将致命错误转化为业务级错误码/提示，保障核心主循环（Agent Loop）的高可用性。 |
