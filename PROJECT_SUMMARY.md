# `s15_integrated_harness` 工程改造与量化实验完整总结

> 仓库：`learn-claude-code`（核心模块：`s15_integrated_harness/`、`evals/`）  
> 目标：在不推翻原有课程架构的前提下，系统解决多轮 Coding Agent 的四类运行时问题——**前缀缓存失效、代码地图噪声膨胀、工具串行等待、工具定义与评测失真**——并用可复现实验量化收益与真实适用边界。

---

## 一、实验环境与产出文件

### 1. 运行环境
- **本地开发与离线/API 评测环境**：Windows、`D:\program\Agent-Learning\learn-claude-code`、Python `.venv`、PowerShell（Agent 内部 `bash` 工具在 Windows 下经 `cmd.exe` 执行）。
- **GPU 推理与 Prefix Cache 实验环境**：Google Colab NVIDIA L4（23GB）、`vLLM 0.35.0`、`Qwen/Qwen2.5-7B-Instruct`、`block_size=64`（启动参数：`--dtype bfloat16`、`--max-model-len 16384`、`--gpu-memory-utilization 0.90`、`--enable-auto-tool-choice`、`--tool-call-parser hermes`；对照组切换 `--enable-prefix-caching` / `--no-enable-prefix-caching`）。

### 2. 关键代码与评测产出
- **运行时核心**：
  - `s15_integrated_harness/code.py`（主循环、提示词组装、工具池、并发调度、一致性校验、上下文状态维护）
  - `s15_integrated_harness/repo_map.py`（AST 符号提取、关键词分词打分、Top-K 与目录提示）
- **评测框架**：
  - `evals/dataset.py`（`CASES[0]` 限流器、`CASES[1]` JWT 鉴权、`REDTEAM_CASE`、新增 `LARGE_LOC_CASE` 大文件盲定位题）
  - `evals/benchmark.py`（隔离加载、防篡改 SHA-256、`--boundary` 边界评测、6 项零成本回归测试）
  - `evals/telemetry.py`（调用统计与 `run_unittest` 客观阅卷）
- **实验结果文件（`evals/results/`）**：
  - `final_3group_results.json`（Colab L4 同轨迹 11 轮三组对照 + 真实 `s15` 两题结果）
  - `replay_trace.json`（真实 `s15` `static_append` 捕获的 11 轮多轮对话轨迹）
  - `repo_map_boundary.json` / `REPO_MAP_BOUNDARY.md`（小仓 vs 大仓三组边界评测，每格 3 轮）
  - `runtime_regression.json` / `RUNTIME_REGRESSION.md`（6/6 零成本运行时回归报告）
  - `benchmark_report.json` / `BENCHMARK_REPORT.md`（早期 2026-12-17 实盘端到端 7/7 历史基线）

---

## 二、核心改进与全部其他修改（含改动目的）

### 1. `s15_integrated_harness/repo_map.py`
| 修改项 | 具体做法 | 目的 |
| :--- | :--- | :--- |
| **关键词过滤与 Top-K** | 为 `build_repo_map` 新增 `query: str = ""` 和 `top_k: int = 10` 参数（`max_chars` 默认保留 `8000`，`top_k=0` 用于关闭上限做消融对照） | 解决默认按文件名排序全量倾倒无关文件的问题；保留向后兼容 |
| **分词与停用词表** | 新增 `_split_terms`（支持 `camelCase` / `snake_case` / 空白符切分）与 `_STOP_TERMS`（过滤 `the`、`no`、`in`、`none`、`self` 等常见虚词） | 避免查询词拆分出短虚词导致大面积误命中 |
| **分级打分机制** | 新增 `_score_candidate`：路径完整词匹配 `+4`、符号完整词匹配 `+3`；仅对长度 `>= 3` 的词启用子串兜底（路径 `+2`、符号 `+1`） | 既杜绝 `no` 误匹配 `notifications`/`None`，又保留 `exp`→`check_expiry`、`aud`→`check_audience` 的召回 |
| **目录分布提示** | 新增 `_format_dir_hint`；在关键词无命中或存在文件截断时，输出一行顶层目录计数（如 `dirs: analytics(4), billing(4), limiter(3), ...`） | 防止无命中时倒回全仓废话，同时让模型一眼知道还有哪些目录可缩小范围 |

### 2. `s15_integrated_harness/code.py`
| 修改项 | 具体做法 | 目的 |
| :--- | :--- | :--- |
| **提示词静动分离**（既有改造与加固） | 通过 `PROMPT_CACHE_MODE`（默认 `static_append`，可选 `legacy_dynamic`）切换；静态模式下通过 `build_runtime_context_snapshot`（按分钟粒度）和 `append_runtime_context_if_changed` 仅在变化时追加 `<runtime_context>` | 保持 `system` 前缀跨轮次稳定，使推理引擎 Prefix Cache 真正命中 |
| **修复 `update_context()` 丢状态 Bug** | 将直接返回新字典改为保留原 `context` 中的 `"_last_runtime_snapshot"` 与 `"_compaction_turns"` 两个键 | 防止每轮被重置后重复追加 `<runtime_context>`、丢失压缩计数 |
| **更新 `repo_map` 契约** | 同步更新 `PROMPT_SECTIONS["navigation"]`、`BUILTIN_TOOLS` 中 `repo_map` 的 `input_schema`（`subdir` / `query` / `top_k`）以及 `BUILTIN_HANDLERS["repo_map"]` | 让模型真正知道并调用新参数，同时保持 schema 与 handler 签名一致 |
| **读写分流并发工具调度** | 新增 `TOOL_EXEC_MODE`（默认 `parallel_reads`，可设 `serial`）、`MAX_PARALLEL_READS`（默认 `4`）、`READ_ONLY_TOOLS = frozenset({"read_file", "glob", "repo_map"})`、`is_read_only_tool`、`_run_read_batch`、`dispatch_tool_blocks` | 连续只读工具（含宿主白名单明确标 `"allow"` 的只读 MCP 工具）经 `ThreadPoolExecutor` 并发执行；写文件/`bash`/`compact` 等副作用操作触发**写屏障**（`flush_reads()`）；异常单点捕获隔离 |
| **主线程安全性收口** | `PreToolUse` / `PostToolUse` 钩子、交互式权限审批、日志输出、`results` 回填全部留在主线程执行；将 `agent_loop` 原 48 行工具循环替换为 4 行 `dispatch_tool_blocks` 调用，并把 `rounds_since_todo` 改为纯返回值 `(todo_delta, saw_todo)` | 遵守 `permission_hook` 对主线程审批的硬约束，保证 `tool_use_id` 顺序不乱，方便无全局副作用地做单元测试 |
| **工具一致性校验** | 新增 `DISPATCHER_SPECIAL_TOOLS = frozenset({"compact"})` 和 `validate_tool_consistency()`，在 `__main__` 启动时检测并在发现异常时打印 `[WARN]` | 启动与评测时校验重复 schema、缺失 handler、未注册 handler、参数键名与函数签名不一致、系统提示词 `Available tools:` 中的“幽灵工具”或漏写（动态 `mcp__` 排除在外） |
| **清理重复粘贴代码** | 移除 `agent_loop` 中误多贴的一段 `return` 死代码以及重复的 `messages.append(build_user_content(results))` + `if compact_requested:` | 避免重复发送相同的 `tool_use_id` 触发 API 报错及双重压缩 |

### 3. `evals/dataset.py`
| 修改项 | 具体做法 | 目的 |
| :--- | :--- | :--- |
| **跨平台阅卷命令修复** | 将 `L10` 注释及 `CASES[0]`（`L120`）、`CASES[1]`（`L169`）的 `test_cmd` 从 `["-m", "unittest", "tests/test_xxx.py"]` 统一改为 `["-m", "unittest", "discover", "-s", "tests", "-v"]` | 解决 `tests/` 无 `__init__.py` 时 Linux 下加载失败导致误判的问题 |
| **新增大仓盲定位题** | 新增 `_build_large_repo_files()` 与 `LARGE_LOC_CASE`（4 个业务域共 16 个模块文件、每文件 ~210 行，含 `billing_core`/`ledger_ops`/`metrics_hub`/`workflows`，另有 `tests/test_pricing.py`；两个目标函数 `calculate_bulk_discount` 与 `apply_promo_cap` 位于按字母序靠后的 `workflows/worker_3.py` 末尾） | 复现无过滤 `repo_map` 被 `max_chars=8000` 截断、而带过滤 `repo_map` 能直达目标文件的规模边界 |

### 4. `evals/benchmark.py`
| 修改项 | 具体做法 | 目的 |
| :--- | :--- | :--- |
| **支持 `repo_map` 三模式消融** | 为 `load_isolated_harness` 和 `evaluate_coding_case` 增加 `repo_map_mode` 参数（`"off"` / `"unfiltered"` / `"filtered"`） | 同一套 harness 内切换关闭、旧版无过滤（`top_k=0`）与新版 `query + top_k=10` |
| **评测防篡改校验** | 新增 `_snapshot_tests()` 与 `_check_and_restore_tests()`，在 `evaluate_coding_case` 跑前对 `tests/` 计算 SHA-256 并缓存原文件字节，跑后比对；若被修改/新增/删除则记录 `tampered` 并还原原版再阅卷 | 防止模型靠改测试文件“刷通过”导致评测失真 |
| **新增 `--boundary` 入口** | 新增 `run_boundary_suite(runs)`，独立输出 `repo_map_boundary.json` 与 `REPO_MAP_BOUNDARY.md` | 把小仓 vs 大仓边界对比固化为可复现命令，不覆盖主报告 |
| **合并 3 项零成本回归测试** | 在 `run_runtime_stress_suite()` 追加：① 工具三方一致性校验（含注入 `ghost_tool` 检测）；② 并发调度 + 写屏障 + 主线程钩子 + `4×150ms` 模拟慢 I/O 对比；③ `update_context` 状态保留 + `tests/` SHA-256 篡改还原 | 在 0 API 成本下对全部新增核心能力做自动化回归 |
| **报告文件隔离** | `save_and_print_report` 新增 `is_live` 参数：离线回归写 `runtime_regression.json` / `RUNTIME_REGRESSION.md`，仅 `--live` 时写 `benchmark_report.json` / `BENCHMARK_REPORT.md` | 避免日常跑离线回归覆盖历史端到端实盘报告 |

### 5. Colab 评测脚本专项改造（非仓库核心代码）
- **请求体对齐**：将评测工具池收口到 6 个核心工具（`repo_map`, `read_file`, `write_file`, `edit_file`, `glob`, `bash`），同步重写 `PROMPT_SECTIONS["tools"]` 并清空 `tasks`/`teams`/`memory`/`compaction` 等无关段落，消除幽灵工具（`工具(幽灵)=0`）。
- **指标拆分**：根据 `bool(kwargs.get("tools"))` 拆开统计主循环推理（`main_turns` / `main_llm_sec`）、后台记忆提取（`aux_calls` / `aux_llm_sec`）和工具执行（`tool_sec`），并在每次 run 前加唯一 `[eval_run=...]` / `[replay=...]` 标签避免不同实验组串缓存。
- **同轨迹流式回放**：捕获真实 `s15` `static_append` 运行中的 11 轮请求存成 `/content/replay_trace.json`，剔除旧的 `<runtime_context>` 后按统一输入流式回放（`stream=True`, `max_tokens=16`），以 `content_block_start` / `content_block_delta` 首个事件计时测 TTFT；重启 vLLM 切 `--no-enable-prefix-caching` 后先发 `"hi"` 预热 1 次再测，并断言 `hits == 0`。

---

## 三、实验中遇到的困难、根因与解决过程

### 困难 1：阅卷脚本跨平台误判（模型里 `OK`，外层 `FAILED (errors=1)`）
- **现象**：Colab 真实 `s15` 中 `legacy_dynamic` 自己运行 `python -m unittest discover -s tests -v` 返回 `OK`，但外层 `run_unittest` 却判 `FAILED (errors=1)`；排查基线发现 `CASES[0]` 与 `CASES[1]` 在未改动前直接跑 `case.test_cmd` 也是 `FAILED (errors=1)`（报错而非断言失败）。
- **根因**：`evals/dataset.py` 传入的是文件路径 `tests/test_limiter.py` / `tests/test_auth.py`，且 `tests/` 下无 `__init__.py`。Colab Linux Python 3.13 下测试模块名导入直接抛出 `ModuleNotFoundError: No module named 'tests.test_auth'`；同时 `telemetry.run_unittest` 只截取输出最后一行 `summary`，把真实 traceback 吞掉了。
- **解决**：统一改为 `["-m", "unittest", "discover", "-s", "tests", "-v"]`。复检后基线准确报告预埋 Bug：`CASES[0]` 为 `FAILED (failures=1)`，`CASES[1]` 为 `FAILED (failures=1, errors=1)`。

### 困难 2：7B 模型修 Bug 失败时偷改测试文件（Test / Reward Hacking）
- **现象**：Colab 实测中，`Qwen2.5-7B-Instruct` 在修不好 `limiter/bucket.py` 时，连续 4 次用 `write_file` 重写 `tests/test_limiter.py`（另一轮 `legacy_dynamic` 中也尝试用 `edit_file` / `write_file` 篡改 `tests/test_limiter.py` 并把测试改坏）。
- **解决**：在评测 Prompt 中显式约束禁止修改 `tests/`，同时在 Colab 脚本和 `evals/benchmark.py` 中都实现 **SHA-256 快照检测 + 自动恢复原测试文件再阅卷**。此后的 Day 2 全部 4 次真实运行与 Day 3 全部 18 次边界评测均做到 `tamper=0`。

### 困难 3：端到端 A/B 耗时失真（Decode 掩盖 Prefill、工作量不对等、后台记忆混入）
- **现象**：
  1. 早期对齐后运行中，`static_append` 命中率 **91.2%**（vs `6.1%`），均轮耗时反而更慢（`16.40s` vs `10.42s`）。
  2. 另一轮 `CASES[0]` 中 `static_append` 看似跑了 9 轮、耗时 `76.06s`，但第 9 轮输入 Token 从 `4,518` 骤降到 `931`、耗时 `19.94s`。
  3. `CASES[1]`（JWT）中 `static_append` 命中率高达 **90.0%**，但总耗时 `195.39s`（慢于 `legacy_dynamic` 的 `100.96s`）。
- **根因**：
  1. 两组执行轨迹和输出量不对等（如 `static_append` 反复 `write_file` 重写 ~1KB 代码或连跑 8 次 `bash`）；Prefix Cache 只加速 Prefill（TTFT），不加速 Decode（L4 跑 7B bf16 生成速度约 17 tok/s）。
  2. 主循环结束后的 `remember_after_turn()`（无 `tools` 参数）混进了主轮次统计。
- **解决**：拆分主循环与后台记忆调用统计；改用**同一份 11 轮真实轨迹**做流式回放，剥离随机采样与 Decode 长输出的干扰。

### 困难 4：`repo_map` 无过滤导致小仓膨胀与大仓截断
- **现象**：早期 `BENCHMARK_REPORT.md`（2026-12-17）中，30 文件仓库（含 25 个 10 行噪声文件）开启无过滤 `repo_map` 后平均 Token 从 `19,534` 涨至 `34,120`（额外多耗 **+74.7%**）；Day 3 大仓题中无过滤版本输出被 `max_chars=8000` 截断在 `billing_core/worker_1.py` 附近，漏掉了 `workflows/worker_3.py`。
- **解决**：引入 `query` 关键词筛选 + `top_k=10` + 目录分布提示，使 `CASES[0]` 的单次地图体积从 `4,584` 字符降至 `2,130` 字符（默认上限，`-53.5%`）和 `347` 字符（`query='token bucket'`，`-92.4%`）。

### 困难 5：`repo_map` 初版子串匹配出现假阳性（`no_such_symbol` 误匹配）
- **现象**：查询不存在的符号 `query='no_such_symbol'` 时，初版没有返回未命中提示，反而吐出了 6 个文件（`notifications/handler_1..4.py`、`limiter/bucket.py`、`limiter/clock.py`）。
- **根因**：`_split_terms` 把 `no_such_symbol` 拆出了短词 `'no'`，朴素 `in` 子串匹配命中小写后的 `notifications`、`None`、`now`。
- **解决**：加入 `_STOP_TERMS` 停用词过滤，改为完整词精确匹配优先加高分、长度 `>= 3` 才允许子串兜底。复测 `no_such_symbol` 准确返回 1 行未命中提示与目录分布，`token bucket` 与 `jwt exp aud` 均精准命中目标模块。

### 困难 6：`update_context()` 静默冲掉缓存快照与压缩计数
- **现象**：审阅 `s15_integrated_harness/code.py` 时发现 `update_context()` 每次都返回新字典，导致上一轮写入的 `_last_runtime_snapshot` 与 `_compaction_turns` 丢失。
- **后果**：`append_runtime_context_if_changed()` 每轮都会误判为首次调用（`prev is None`），即使动态信息未变也会重复往末尾追加 `<runtime_context>`；压缩轮次计数也无法累积。
- **解决**：在 `update_context()` 中显式透传 `("_last_runtime_snapshot", "_compaction_turns")`，并编写回归测试验证 `append=(True, False)` 与 `compaction=1`。

### 困难 7：编辑 `code.py` 时行号偏移引发重复粘贴（语法合法但逻辑出错）
- **现象**：在 `BUILTIN_HANDLERS` 后插入并发调度函数后，`agent_loop` 行号整体后移一百余行；替换时带入锚点注释导致多粘了一段 `return` 死代码以及重复的 `messages.append(build_user_content(results))` + `if compact_requested:`。`python -m py_compile` 因语法合法未能报警，靠逐行通读才发现。
- **解决**：按无注释纯代码块整段替换清理重复部分。此外，编写独立验证脚本时曾误在模块顶层使用 `nonlocal`（`SyntaxError`），包进 `def main():` 后通过。

### 困难 8：并发调度与交互安全/收益边界的权衡
- **难点**：`permission_hook` 在非主线程会拒绝交互式审批（`bash` / 需确认的 MCP），`PreToolUse`/`PostToolUse`、终端日志与 `rounds_since_todo` 也不宜放进工作线程；同时读写交错容易读到脏状态。
- **解决**：采用“主线程审批 + 只读批次 `ThreadPoolExecutor` + 写操作前写屏障 `flush_reads()` + 主线程按原序 commit/日志”模型，并明确仅将 `read_file`/`glob`/`repo_map` 和策略为 `"allow"` 的 MCP 视为并发只读。实测证明其在慢 I/O 下近线性提速，但在本地极小文件上几乎无收益。

### 困难 9：其他环境与实验异常记录
- **PowerShell 工作目录与编码**：在父目录 `D:\program\Agent-Learning` 运行脚本报 `ModuleNotFoundError: No module named 'dataset'`，进入 `learn-claude-code` 后解决；PowerShell 管道默认编码把脚本打印的中文变为 `???`，后续自检脚本改为英文输出。
- **Colab 侧边栏操作**：误将「目录」面板当成「文件」面板找不到导出的 `.json`，切换左侧文件图标或使用 `google.colab.files.download` 下载。
- **回放第 6 轮 TTFT 同步骤降**：`replay_trace.json` 中第 6 轮 `messages` 字符数实际上从 `7,386` 增长到 `8,445`（未发生裁剪），但 A、B、C 三组 TTFT 却同时下降约 380–445ms（`A: 1399.8→994.5ms`、`B: 1335.0→957.2ms`、`C: 559.2→114.1ms`），可能与 `hermes` 工具调用流式解析器 vs 普通文本的缓冲行为差异有关。
- **跨天基线波动**：早期 `BENCHMARK_REPORT.md`（2026-12-17）中 `small_30files` 均 Token 为 `19,534 / 34,120`，而 Day 3 边界评测中同规模为 `6,163 / 6,573`，可能受 `static_append` 生效及上游 API 计费/缓存口径变化影响，因此所有结论均只做同批次横向对比。
- **关缓存计数器为 0**：`--no-enable-prefix-caching` 时 `vllm:prefix_cache_queries_total` 为 `0` 属引擎正常行为（仅开启前缀缓存后递增）。

---

## 四、实测数据汇总

### 1. 同轨迹 11 轮流式回放（Colab L4 / `Qwen2.5-7B-Instruct`）

`sys=1911` 字符、`tools=6`；`messages` 字符数逐轮增长：`303 → 5277 → 5841 → 6868 → 7386 → 8445 → 11266 → 12479 → 16161 → 18639 → 21094`。

| 实验组 | 轮次 | 查询 Tokens | 命中 Tokens | 命中率 | P50 TTFT | 最慢 TTFT | 总耗时 |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `A_cache_off_static_append`（关缓存） | 11 | 0 | 0 | **0.0%** | 1295.8ms | 1871.5ms | 21.79s |
| `B_cache_on_legacy_dynamic`（开缓存+旧动态） | 11 | 42,105 | 1,920 | **4.6%** | 1250.4ms | 1764.9ms | 21.25s |
| `C_cache_on_static_append`（开缓存+新静态） | 11 | 42,171 | 35,712 | **84.7%** | **556.7ms** | **892.2ms** | **11.92s** |

- 仅开启引擎前缀缓存但不改上层动态前缀（A→B）：命中率仅 **4.6%**（`1,920 ÷ 64 = 30` 块），P50 TTFT 仅降 **3.5%**、最慢 TTFT 降 **5.7%**、总耗时降 **2.5%**。
- 改为 `static_append` 后（B→C）：仅多 **+66** 个查询 Token（**+0.16%**），命中率提升 **+80.1 个百分点**至 **84.7%**（`35,712 ÷ 64 = 558` 块），P50 TTFT 降低 **55.5%**（约 **2.25×**），最慢 TTFT 降低 **49.4%**，11 轮总耗时缩短 **43.9%**（约 **1.78×**），第 11 轮 TTFT 从 `1764.9ms` 降至 `234.9ms`（约 **7.5×**）。

逐轮 TTFT (ms)：
- `A_cache_off_static_append`: `[746.4, 1209.9, 1295.8, 1345.6, 1399.8, 994.5, 1165.7, 1281.0, 1521.2, 1689.8, 1871.5]`
- `B_cache_on_legacy_dynamic`: `[761.6, 1144.7, 1250.4, 1317.3, 1335.0, 957.2, 1152.7, 1246.1, 1457.6, 1603.2, 1764.9]`
- `C_cache_on_static_append`: `[768.5, 892.2, 556.7, 571.9, 559.2, 114.1, 664.5, 121.5, 329.9, 240.4, 234.9]`

### 2. 真实 `s15` 端到端运行（Colab L4 / 开缓存 / 已拆分记忆调用）

| 用例 | 模式 | 单测 | 改测试 | 主轮次(记忆) | 主 LLM 耗时 | 记忆耗时 | 工具耗时 | 命中率 |
| :--- | :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| `CASES[0]` 限流器 | `legacy_dynamic` | PASS | 否 | 15(1) | 175.22s | 27.73s | 0.29s | **4.5%** |
| `CASES[0]` 限流器 | `static_append` | FAIL | 否 | 11(1) | 139.77s | 16.99s | 0.36s | **85.8%** |
| `CASES[1]` JWT | `legacy_dynamic` | FAIL | 否 | 15(1) | 100.96s | 13.2s | 0.2s | **5.1%** |
| `CASES[1]` JWT | `static_append` | FAIL | 否 | 15(1) | 195.39s | 13.88s | 0.7s | **90.0%** |

> 说明：在另一组 `CASES[0]` 前 5 轮输出 Token 完全一致（`16, 22, 34, 34, 34`）的实测中，A（旧动态）耗时为 `1.16s, 1.99s, 2.72s, 2.79s, 2.80s`，B（新静态）稳定在 `1.16s, 1.77s, 2.04s, 2.05s, 2.03s`。真实工具执行耗时仅占总耗时的极小比例（约 0.1s–0.7s，不到 0.4%）；且 `N=1` 下 PASS/FAIL 主要反映 7B 采样波动，不应归因于缓存。

### 3. `repo_map` 字符压缩与小仓 vs 大仓边界（每格 `runs=3`，18/18 PASS）

- **单次输出字符数（`CASES[0]` 30 文件仓）**：无限制（`top_k=0`）`4,584` chars → 默认上限（`top_k=10`）`2,130` chars（**-53.5%**）→ 关键词 `query='token bucket'` `347` chars（**-92.4%**）。
- **端到端 API 边界对照（`REPO_MAP_BOUNDARY.md`）**：

| Repo | Mode | Pass | Tampered | Avg Turns | Avg Tools | Avg Tokens | Avg Sec | `repo_map` Used |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | :--- |
| `small_30files` | no repo_map | 3/3 | 0 | 6.3 | 8.3 | 6,163 | 7.0s | 0/3 |
| `small_30files` | unfiltered (`top_k=0`) | 3/3 | 0 | 6 | 7.3 | 6,573 | 7.87s | 3/3 |
| `small_30files` | `query + top_k=10` | 3/3 | 0 | 6 | 8.7 | 6,214 | 11.97s | 3/3 |
| `large_16mod_210loc` | no repo_map | 3/3 | 0 | 7 | 7 | 6,278 | 18.47s | 0/3 |
| `large_16mod_210loc` | unfiltered (`top_k=0`) | 3/3 | 0 | 7 | 6.3 | 10,002 | 20.1s | 3/3 |
| `large_16mod_210loc` | `query + top_k=10` | 3/3 | 0 | 6 | 5.3 | **5,210** | 20.96s | 3/3 |

- **大仓盲定位**：`query + top_k=10` 较无过滤 **-47.9%** Tokens、较关闭 **-17.0%** Tokens，平均工具调用 `7.0 → 5.3`。
- **小仓（~10 行/文件）**：过滤将无过滤浪费基本抹平（较无过滤 **-5.5%**），但相比直接 `glob`/`findstr` 略持平（**+0.8%**），且 3 次中有 2 次命中后仍顺手确认了目录结构；受 `N=3` 与 API 抖动影响耗时未缩短。

### 4. 并发工具调度独立基准（本地测试）
- **模拟慢 I/O（4 × 150ms 读，3 轮中位数）**：串行 `608.9ms` → 并发 `154.2ms`（**3.95× 加速**），`max_active=3`，写屏障实测 `write_saw_active_reads=0`、`r0='v1' -> r3='v2'`。
- **真实本地极小文件（4 个小文件读，50 轮中位数）**：串行 `3.105ms` → 并发 `3.057ms`（几乎持平，线程池开销基本抵消收益）。

### 5. 运行时零成本回归套件（`RUNTIME_REGRESSION.md`，`2026-12-22 10:55:36`，`6 / 6 PASS`）

| 能力维度 | 评测用例 | 状态 | 实测量化指标 |
| :--- | :--- | :--- | :--- |
| 上下文治理 (S08) | 四级上下文压缩管线 (336KB 洪峰压测) | `PASS` | `338,761 -> 35,065` 字符（压缩率 **89.6%**） |
| 并发与任务图 (S10/S13) | 8 线程同步屏障抢单原子性压测 | `PASS` | 8 线程并发竞争下严格 1 线程抢单成功，7 线程安全阻塞 |
| 零信任与 MCP (S04/S14) | 动态 MCP 发现 + 宿主白名单 + 路径沙箱拦截 | `PASS` | 越界读/高危命令/未审批部署全部拦截，只读 MCP 正常放行 |
| 工具一致性校验 (S15) | Prompt 工具列表 / Schema / Handler 签名三方对齐 | `PASS` | 27 个内置工具 0 差异；注入 `ghost_tool` 检出=`True` |
| 并发工具调度 (S15) | 只读并发 + 写屏障 + 主线程钩子 + 模拟慢 I/O 对比 | `PASS` | `max_active=2`；`write_saw=0`；`4×150ms`: `607.2ms -> 153.8ms (3.95x)` |
| 缓存与评测防作弊 (S15/Eval) | `update_context` 快照保留 + `tests/` SHA-256 篡改还原 | `PASS` | `append=(True,False)`；`compaction=1`；篡改检出并还原=1个文件 |

*(注：历史实盘报告 `BENCHMARK_REPORT.md` 时间为 `2026-12-17 10:48:19`，结果 `7 / 7 PASS`，单独保留未被覆盖。)*

---

## 五、已知局限与适用边界

1. **Prefix Cache 不加速 Decode**：长代码生成仍是 L4 上 7B 模型的主要耗时来源，且回放样本为单份 11 轮轨迹（存在第 6 轮同步波动）。
2. **`repo_map` 边界条件**：`large_16mod_210loc` 刻意将目标函数放在按字母序靠后的 `workflows/worker_3.py` 以复现 `max_chars=8000` 截断；小仓与小文件上未必优于 `glob`/`findstr`。每格采样数 `N=3`，耗时指标受外部 API 波动影响较大。
3. **并发调度收益边界**：主要适用于慢 I/O 或远程只读 MCP；纯本地小文件读取并发与串行几乎无差。另外，标为 `"allow"` 的 MCP 工具需由宿主策略保证其无副作用。
4. **文档模板小细节**：`RUNTIME_REGRESSION.md` 复用了原有报告抬头文案（仍显示“消融实验每组采样 1 轮取均值”及“六大核心维度”），不影响实际 `6/6` 测试结果。
5. **跨平台锁差异**：`s15` 中的 `fcntl.flock` 仅 POSIX 生效，Windows 下回退为进程内 `threading.RLock`。

---

## 六、提交记录与复现命令

- 已记录的代表性提交：`2ee9312`（`feat: add query/top_k filtering to repo_map and run small vs large boundary eval`），后续已补充并发调度、`update_context` 状态保留、工具一致性校验与 6 项零成本回归。

```powershell
# 1. 语法检查
python -m py_compile s15_integrated_harness/code.py evals/benchmark.py

# 2. 0 API 成本运行时回归（生成 runtime_regression.json / RUNTIME_REGRESSION.md）
python evals/benchmark.py

# 3. 小仓 vs 大仓 repo_map 三组边界对比（需 .env 中 API 配置）
python evals/benchmark.py --boundary --runs 3

# 4. 策略切换环境变量
# PROMPT_CACHE_MODE=static_append|legacy_dynamic
# TOOL_EXEC_MODE=parallel_reads|serial
# MAX_PARALLEL_READS=4
```

---

## 七、后续演进方向（封板后切换）

本项目收口封板后，可基于现有 `s15` 基础设施转向更具辨识度的方向：
1. **轨迹采集与微调对齐闭环**：用强模型在 `s15` 上采集多步纠错 + 单测验证轨迹，结合 Tool-Result Loss Mask 做 SFT 与 DPO，再通过 vLLM 部署评测。
2. **真实仓库与基准测试**：面向成熟开源 Coding Agent 仓库提交真实 PR，或在 SWE-bench Lite 真实题目上做端到端评估。