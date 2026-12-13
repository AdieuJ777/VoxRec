# VoxRec 重构契约（D11 入口）

> 用途：在拆分 `agent.py` 之前冻结对外行为，防止重构变成"顺手改产品"。
> 原则：只搬代码、不搬语义。SSE 事件名、字段、顺序、job 产物路径保持不变。

## 1. 不变量

1. `POST /research/stream` 的 SSE 事件序列语义不变；新增/删除事件必须先改本文档。
2. `JobService` 的公开方法签名与错误码不变。
3. `backend/output/jobs/{job_id}/` 下的产物文件名不变。
4. 取消、刷新恢复、单句编辑、单句重生成、重新合成、断点续作的行为不变。
5. 提示词、模型选择、检索策略、TTS 参数不属于本次重构范围。

## 2. 公共入口

| 入口 | 位置 | 说明 |
|---|---|---|
| `DeepResearchAgent.run_stream(topic)` | `backend/src/agent.py` | 唯一生成入口，产出 SSE 事件 |
| `DeepResearchAgent.cancel()` | 同上 | 置取消事件，唤醒大纲等待 |
| `DeepResearchAgent.submit_report_outline_action(action)` | 同上 | `approve` / `regenerate` |
| `JobService.*` | `backend/src/jobs/service.py` | 编辑、重生成、合成、续作 |
| `POST /research/stream` | `backend/src/main.py` | 新建 job 并转发事件 |

重构后 `agent.py` 只保留编排、取消/大纲状态和服务装配；阶段实现移入 `pipeline/`。

## 3. SSE 事件清单

以下为 `agent.py` 当前实际产出的事件（心跳与 `job_started` 由 `main.py` 注入，不在表内）。

| type | 关键字段 | 产出阶段 |
|---|---|---|
| `status` | `message`, 可选 `task_id`/`step` | 初始化、检索提示 |
| `log` | `message` | 全流程 |
| `todo_list` | `tasks`, `step`, 可选 `is_refine`/`round` | 规划、补充检索 |
| `task_status` | `task_id`, `status`, `title`, `intent`, `query`, 可选 `detail`/`summary`/`sources_summary`/`note_id`/`note_path`/`step` | 任务执行 |
| `search_query` | `task_id`, `query`, `title`, `step` | 任务执行 |
| `sources` | `task_id`, `latest_sources`, `raw_context`, `result_count`, `step`, `backend`, `note_id`, `note_path` | 任务执行 |
| `task_summary_chunk` | `task_id`, `content`, `note_id`, `step` | 任务总结 |
| `task_findings` | `task_id`, `title`, `findings`, `step` | 任务完成 |
| `stage_change` | `stage`, `message` | 报告 / 脚本 / 音频 / 合成 |
| `refine_round` | `round`, `max_rounds`, `message` | 深度搜索 |
| `refine_saturation` | `round`, `reason`, `message` | 深度搜索 |
| `report_outline_review` | `outline`, `attempt`, `max_attempts`, `message` | 报告大纲确认 |
| `report_refine` | `round`, `max_rounds`, `phase`, `message`, 可选 `score`/`verdict`/`issue_count` | 报告精炼 |
| `final_report` | `report`, `note_id`, `note_path` | 报告完成 |
| `report_note` | `note_id`, `title`, `content`, 可选 `note_path` | 笔记落盘 |
| `podcast_blueprint` | `blueprint`, `section_count` | 脚本阶段 |
| `podcast_script` | `script`, `turns` | 脚本阶段 |
| `audio_start` | `total`, `message` | 音频阶段 |
| `audio_progress` | `current`, `total`, `role`, `preview`, `message` | 音频阶段 |
| `audio_generated` | `files`, `count` | 音频阶段 |
| `podcast_ready` | `file`, `job_id`, `url` | 合成阶段 |
| `cancelled` | `message` | 任意阶段 |
| `error` | `detail` | 任意阶段 |
| `done` | 无 | 流程结束 |

`tool_call` 仍在前端事件联合类型中，但后端已无 `ToolCallTracker.record()` 调用，属于待删除的死事件。

## 4. Job 产物

```
output/jobs/{job_id}/
├── job.json          # JobRecord
├── plan.json         # 规划任务
├── research.json     # 任务摘要与来源
├── outline.json      # 可选报告大纲
├── report.md
├── blueprint.json    # 可选节目蓝图
├── script.json       # ScriptTurnState[]
├── audio/NNN_*.wav
└── podcast.mp3
```

## 5. 本次重构删除清单

| 目标 | 证据 | 处理 |
|---|---|---|
| `DeepResearchAgent.run()` | 仅被 `POST /research` 与 `scripts/test_agent_workflow.py` 使用 | 删除同步链路与脚本 |
| `_refine_research()` | 仅被 `run()` 使用 | 删除 |
| `_generate_report_via_agents()` | 仅被 `run()` 使用 | 删除 |
| `ToolCallTracker` / `_drain_tool_events()` | `record()` 无调用方，drain 恒为空 | 删除，保留笔记落盘逻辑 |
| `service/tool_events.py` | 同上 | 删除 |
| `tool_call` 前端分支 | 后端不再产出 | 删除 |

`_persist_final_report()` 与 `NoteManager` 保留；笔记 ID 解析改为本地正则，不再依赖 tracker。

## 6. 验证顺序

1. `uv run ruff check .`
2. `uv run python scripts/verify_job_store.py`
3. `uv run python scripts/verify_job_service.py`
4. `uv run python scripts/verify_production_modes.py`
5. `cd frontend && npm run build`
6. 真实 quick 跑一次，对比 `events.jsonl` 的事件类型与 job 产物。

## 7. D11 执行结果

| 模块 | 内容 |
|---|---|
| `agent.py` | 231 行：初始化、取消/大纲 API、`run_stream`、记忆检索 |
| `pipeline/research.py` | 规划、并行任务、迭代深度搜索、`_execute_task` |
| `pipeline/report.py` | 大纲确认、报告生成与精炼 |
| `pipeline/script.py` | 节目蓝图与脚本 |
| `pipeline/audio.py` | TTS 与合成 |
| `pipeline/notes.py` | 报告落盘笔记 |
| `pipeline/job_hooks.py` | job 元信息与产物持久化 |

已删除：同步 `run()`、`POST /research`、`_refine_research()`、`_generate_report_via_agents()`、`ToolCallTracker`、`services/tool_events.py`、前端 `tool_call` 分支。CI 已纳入 7 个离线守卫脚本。

回归：2026-12-05 A1 quick 完成，SSE 事件类型集合与重构前一致，job 产物不变，数据见 `docs/measured.md`。

### D12 研究阶段验收

- `pipeline/research.py` 负责：规划、并行任务、单任务搜索/总结、迭代深度搜索、关键发现提取。
- `scripts/verify_research_phase.py` 用 FakeDirector 离线锁定：
  - `todo_list / search_query / sources / task_summary_chunk / task_status / task_findings` 的数量与顺序语义；
  - `SummaryState` 的摘要、来源、循环计数写入；
  - `refine_round → refine_saturation` 终止路径；
  - `_extract_key_findings` 的 3 条上限。
- 该脚本已加入 CI；研究阶段的事件字段变更必须先改本文档并同步测试。

### D13 报告阶段验收

- `pipeline/report.py` 负责：大纲确认、初稿生成、Critic 评估、按意见修改、最终报告事件。
- `scripts/verify_report_phase.py` 覆盖三条路径：
  - 首轮 `needs_revision` → `revise` → 次轮 `pass`，最终报告取修改稿；
  - 首轮 `pass` 时不调用 `revise`；
  - 空报告直接抛 `ReportError`，不进入精炼。
- 断言包括 `stage_change/report_refine/final_report` 事件、`state.structured_report` 写入和 Director 调用顺序。

### D14 脚本与音频阶段验收

- `pipeline/script.py`：蓝图可选、脚本轮次数返回、空脚本/失败抛 `ScriptError`。
- `pipeline/audio.py`：逐句进度事件、`audio_generated` 计数、`podcast_ready`，以及合成失败时只产出 `error` 事件。
- `scripts/verify_script_audio_phase.py` 覆盖：有/无蓝图两条脚本路径、两种脚本失败、音频成功与合成失败。事件名与字段以本文档第 3 节为准。

### D15 同步链路与死代码收口

D15 的代码项已在 D11 重构提交 `e6e4f1b` 完成，本轮只做验收：

| 项 | 证据 |
|---|---|
| 同步 `run()` 与 `POST /research` 删除 | `main.py` 仅保留 `/research/stream` 与 job 路由 |
| `ToolCallTracker` / `_drain_tool_events` 删除 | 全仓库引用数为 0，`services/tool_events.py` 已删 |
| 前端只走 stream | `frontend/src/services/api.ts` 仅调用 `/research/stream` 与 job 接口 |
| quick 回归 | job `20261205_092021_ac0c`：TTFA 75.8s、总耗时 148.7s、4/4 任务、14 句 |
| 回归后运行时代码未变 | `git diff e6e4f1b..HEAD -- backend/src frontend/src` 为空 |

因此 D15 不再重复消耗真实 API 跑第二轮；D12–D14 只增加了测试和文档。

新增 `scripts/verify_refactor_cleanup.py` 固化上述结论：同步端点、`ToolCallTracker`、`tool_events.py`、前端裸 `/research` 任一回归都会让 CI 失败；同时守卫 `agent.py < 600` 行和 `pipeline/` 六个模块存在。

### D16 Agent/Service 边界

`ReportingService` 的审稿与修改能力改为公开接口，Agent 不再碰私有方法：

| 旧 | 新 |
|---|---|
| `ReportingService._critique_report` | `ReportingService.critique_report` |
| `ReportingService._refine_report` | `ReportingService.refine_report` |

`CriticAgent` / `WriterAgent` 只负责把 Director 上下文映射到这两个公开能力。`scripts/verify_agent_service_seam.py` 同时做三件事：断言旧私有方法已移除、扫描 Agent 源码不得再出现私有调用、用 Fake Service 跑通两个适配器。该脚本已加入 CI。

### D17 死代码与依赖清理

| 项 | 证据 | 处理 |
|---|---|---|
| `SearchAPI.DDG` | 无任何搜索实现，设置 `ddg` 会静默落到 hybrid | 删除枚举值；`dispatch_search` 改为显式 `hybrid` 分支，未知值抛 `SearchError` |
| `ddgs` 依赖 | 全仓库无 import | 从 `pyproject.toml`、`requirements.txt`、`uv.lock` 删除 |
| `huggingface-hub` 依赖 | 全仓库无 import | 同上 |
| `services/notes.py` | 只被 summarizer 拼进提示词，`[TOOL_CALL:note:...]` 已无执行方 | 删除模块，summarizer 不再要求模型同步笔记 |

任务笔记链路已无实际写入方；最终报告仍由 `NoteManager` 写入 `output/notes`（`pipeline/notes.py` 保留）。
`verify_refactor_cleanup.py` 新增上述静态断言，任一回归都会让 CI 失败。

### D18 边界测试

新增两个离线测试并纳入 CI：

| 脚本 | 覆盖 |
|---|---|
| `verify_job_errors.py` | `JOB_NOT_FOUND / JOB_BUSY / JOB_STATE_INVALID / TURN_INDEX_OUT_OF_RANGE / TURN_CONTENT_EMPTY / TTS_FAILED / SYNTHESIS_FAILED` 的异常类型、`code`、`http_status`；覆盖缺 job、缺脚本、空/超长内容、未知字段、TTS 失败、缺音频合成、运行中占用 |
| `verify_sse_sequence.py` | `status → research → refine → report → script → audio → done` 顺序；脚本 0 轮时跳过音频；研究后取消只发 `cancelled`；报告异常只发 `error` 并终止 |

job store / service 的既有用例仍由 `verify_job_store.py`、`verify_job_service.py` 覆盖，四个 job 相关脚本都在 CI 中。

### D19 重构回归

2026-12-11 用当前 HEAD 跑 A1 quick（job `20261211_100641_0810`），再用 `scripts/run_regression.py` 复制 job 做编辑与续作：

| 场景 | D19 | 重构前 |
|---|---|---|
| quick 总耗时 / TTFA | 178.4s / 76.4s | 185.1s / 85.4s |
| 单句编辑 + 重生成 | 10.3s | 10.3s |
| 音频续作 | 10.2s | 11.5s |
| 合成续作 | 2.5s | 2.9s |

编辑只改变目标 `005_Guest.wav`，成片变化 −1600ms 与新旧句时长差一致；续作事件与产物均正常。详细数据见 `docs/measured.md` 第 4 节。`scripts/run_regression.py` 保留为可复跑的回归工具，不进入 CI（需要真实 API）。

### D20 收尾审查

- 删除无调用方的 `LLMClient.chat()` 旧别名与 `SummaryStateOutput` 模型（同步 `run()` 删除后的残留）。
- README 增加“代码分层”，明确 `pipeline / agent / agents / services / jobs` 五层职责。
- `docs/v2.0-详细设计.md` §10 的模块签名与真实代码对齐：`create(topic, config_snapshot, source)`、`resolve_artifact`、`resume_stream`、pipeline mixins；删除未实现的 `jobs_output_dir`、`stream_audio_only`、`SummaryState.job_id` 等描述。
- 全量 17 个离线脚本在收尾后仍全部通过。

### D21 Docker 部署

新增 `backend/Dockerfile`、`frontend/Dockerfile`、`frontend/nginx.conf`、`docker-compose.yml` 与两个 `.dockerignore`。

设计：
- backend 镜像从 `johnvansickle.com` 下载 **静态 FFmpeg 7.0.2**（`ffmpeg` + `ffprobe`），不依赖 apt / Debian 源，宿主机无需安装 FFmpeg；
- frontend 用 node 构建、nginx 托管，`/research`、`/api`、`/output` 同源代理到 backend，关闭缓冲以支持 SSE；
- 密钥通过 `backend/.env` 注入；`FFMPEG_PATH` 在 compose 中固定为 `/usr/local/bin/ffmpeg`，覆盖 Windows 路径；
- 基础镜像可用 `PYTHON_IMAGE` / `NODE_IMAGE` / `NGINX_IMAGE` 覆盖，适配受限网络。

本机实际验证（2026-12-13）：

```text
docker compose build        通过
docker compose up -d        backend healthy, frontend healthy
GET :8000/healthz           {"status":"ok"}
GET :5174/healthz           {"status":"ok"}   # nginx 代理
GET :5174/                   前端 HTML 正常
GET :5174/api/health        200, blocking=false
ffmpeg -version             7.0.2-static
ffprobe -version            7.0.2-static
```

验证后已执行 `docker compose down`，镜像保留。

### D22 文档收口

- README：删除“生成管线本身不改”的过时表述，改为“行为与 SSE 事件不变，内部已拆入 `pipeline/`”；更新当前边界与文档索引。
- PRD：v2.0 状态改为“已完成并实测”，补充 Docker 能力。
- 决策记录：新增“为什么 Docker 镜像自带 FFmpeg”；更新当前状态，纳入重构、17 个守卫、Docker 实测与待补项。
- 详细设计：状态改为已验收；删除未实现的 `stream_audio_only`、`JOBS_OUTPUT_DIR`、`SummaryState.job_id` 描述；补充 D11–D20 拆分说明。
- 评测方法：标注已用于基线与回归；measured 修正“尚未重跑基线”的旧声明，待补项按现状重写。
- 四周计划：标记为历史计划，进度表更新到 2026-12-13。
- 本地 Markdown 链接检查：无坏链。

### D23 GitHub 包装

- 仓库描述：`AI 播客工作台：输入主题，完成深度研究、双人对谈脚本、可编辑配音与断点续作`。
- topics（15 个）：`ai-podcast`、`podcast-generation`、`deep-research`、`multi-agent`、`text-to-speech`、`ai-agents`、`fastapi`、`vue3`、`typescript`、`sse`、`ffmpeg`、`llm`、`deepseek`、`tts`、`python`。
- 新增 `CHANGELOG.md` 与 `docs/release-notes-v2.0.md`；已创建 **v2.0 draft release**（未发布，正式打 tag 留到 D29）。
- README 增加 CI / License 徽章与更新日志入口。
- LICENSE 检查：根目录 MIT、`backend/pyproject.toml` MIT、`frontend/package.json` 补 `MIT`，README 许可证章节一致，无冲突声明。
