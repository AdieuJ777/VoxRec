# VoxRec

[![CI](https://github.com/AdieuJ777/VoxRec/actions/workflows/ci.yml/badge.svg)](https://github.com/AdieuJ777/VoxRec/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

> 把深度研究，做成一期你可以改到满意的播客。

VoxRec 是一个本地运行的 AI 播客工作台。输入一个主题，它会自动完成深度研究、撰写报告、策划节目、生成双人对谈脚本、逐句配音并合成 MP3。生成结束后，你不必接受"一次成型"的结果——可以逐句改台词，只重生成那一句；任务中断或刷新页面，也能从最近一次 job 继续。

它不是一个"主题进、音频出"的一次性生成器，也不是一个套壳 TTS。VoxRec 真正想解决的是：**当 AI 已经能生成内容之后，人如何把它改成自己愿意发布的样子。**

> **当前状态：** v2.0 已完成 quick / deep 真实链路、单句重生成和两种续作的首轮实测（见 `docs/measured.md`）；3–5 人听测、成本估算与配置对比尚未开始。下文描述的是当前代码能力与首轮实测结果。

---

## 为什么是 VoxRec

AI 播客的 Demo 很容易做：搜索几段资料，让模型写成对话，接一个 TTS，拼成音频。但真正拿去听，问题马上出现：

- 某一句语气不对、事实含糊或太像念稿，整期就要重跑；
- 生成到一半网络抖动或主动取消，前面的搜索和报告全部作废；
- 内容有了，但人没有控制权——只能"再生成一次"，不能"改这一句"。

VoxRec 的三个产品判断：

1. **研究要先行。** 不是把搜索摘要念出来，而是先规划问题、并行检索、迭代补缺、写报告、再自我审稿。
2. **节目要像节目。** 报告不能直接朗读；先生成节目蓝图，再写 Host / Guest 双人对谈，最后用导演模式配音。
3. **内容要可控。** AI 的一次成功率不足以支撑消费级体验，所以生成之后必须能编辑、能重生成、能续作。

---

## 一眼看懂 v2.0

v2.0 的核心不是"更多按钮"，而是把一次性生成拆成一条 **job 生产线**：

```text
输入主题
  → 研究 / 报告 / 节目蓝图 / 脚本 / 逐句音频 / 成片
  → 进入编辑页：改第 5 句 → 只重生成第 5 句 → 整期重新合成
  → 中途取消或刷新页面 → 首页"上次制作" → 从音频/合成阶段继续
```

- **单句编辑**：改台词、情绪或音频标签，其他句子不动；
- **单句重生成**：只调一次 TTS，替换该句 wav，再重拼整期；
- **断点续作**：取消、失败或刷新后，复用已有报告、脚本和音频；
- **job 落盘**：每次生成的规划、研究、报告、脚本、wav、成片都在 `backend/output/jobs/{job_id}/`，原子写入，不依赖数据库；
- **制作信息**：每个 job 记录阶段耗时、TTS 次数和调用计数。

这条链路解决的是"改得动、断得住"，不是完整的音频编辑器——增删句子、调整顺序、音频历史版本不在 v2.0 范围内。

---

## 它是什么 / 不是什么

| 它是 | 它不是 |
|---|---|
| 一个本地 AI 播客工作台 | 一个在线多用户内容平台 |
| 研究 → 报告 → 节目 → 配音的完整链路 | 一个只做 TTS 的套壳 |
| 可逐句编辑、可续作的生成工具 | 一键生成后只能整期重跑的 Demo |
| 单用户、可本地运行的版本 | 带账号、队列、计费的产品 |

## 和原始 DeepCast 的区别

VoxRec 的早期版本以 **DeepCast** 为名，曾作为毕业设计项目合并至 DataWhale hello-agents 开源社区（[PR #374](https://github.com/datawhalechina/hello-agents/pull/374)）。当前仓库是在该版本基础上的独立迭代版：

| 维度 | 原始 DeepCast | 现在的 VoxRec |
|---|---|---|
| 生成方式 | 一次性跑完整条链路 | job 化，阶段产物落盘 |
| 修改内容 | 只能整期重跑 | 单句编辑 + 单句重生成 |
| 中断处理 | 前功尽弃 | 断点续作，刷新可恢复 |
| 产品定位 | 深度研究播客 Demo | 可控的 AI 播客工作台 |

研究能力、报告双输出、节目蓝图和导演模式 TTS 被保留下来；变化的是"生成之后还能做什么"。

---

## 首轮实测（小样本）

| 场景 | 结果 |
|---|---|
| A1 quick | TTFA 85.4s / 总耗时 185.1s；5/5 任务、17 句、成片 395s |
| A2 deep | TTFA 496.7s / 总耗时 596.5s；8 任务、23 句、成片 331s；报告阶段 320s |
| 单句编辑 + 重生成 | 10.3s；只有目标 wav 变化，成片时长差 -640ms 与预期一致 |
| 音频续作 | 11.5s；补齐 1 句并重新合成 |
| 合成续作 | 2.9s；不调用 TTS，直接重拼 |

> 单次运行，不构成稳定性结论；环境、原始数据和已知问题见 [`docs/measured.md`](docs/measured.md)。

---

## 三个支柱

### 1. 研究：先回答，再表达

- Planner 拆解 3–5 个研究子任务，而不是直接写稿；
- Tavily + SerpApi 混合搜索，LLM 过滤低价值结果，按域名权威性排序；
- 迭代反思覆盖情况、识别信息缺口、补充搜索，直到信息饱和或预算用尽；
- 报告先生成大纲，再写初稿，再由 Critic 评估、Writer 修改（Self-Refine）。

### 2. 节目：报告不是台词

- 先生成节目蓝图：Hook、分段、听众问题、转场、收尾 CTA；
- 再生成 Host「苏打」与 Guest「茉莉」的双人对谈，带情绪和音频标签；
- MiMo-V2.5-TTS 导演模式：按"角色 / 场景 / 指导"描述语气，而不是一句干巴巴的"请自然一点"；
- 逐句配音后由 FFmpeg 拼接，支持片头 BGM 和静音间隔。

### 3. 可控：生成之后还能改

- 每次生成有独立 `job_id`，产物可寻址、可恢复；
- 编辑页支持逐句改稿、单句重生成、整期重新合成；
- 取消/失败/刷新后，从音频或合成阶段继续，不重复搜索和写作；
- 旧接口保留一版兼容，新接口统一挂在 `/research/jobs/{job_id}/...` 下。

---

## 快速开始

### 推荐：Docker

使用者只需要 Docker Desktop 和自己的 API Key，不需要安装 Python、Node 或 FFmpeg。

```bash
git clone https://github.com/AdieuJ777/VoxRec.git
cd VoxRec
cp backend/env.example backend/.env    # 填 LLM / TTS / Search Key
docker compose up --build -d
docker compose ps                     # backend / frontend 均为 healthy
```

打开 http://localhost:5174。前端通过 nginx 同源代理 `/research`、`/api`、`/output`，SSE 不缓冲；生成的 job 与音频在宿主机 `backend/output/`。

镜像自带静态 FFmpeg / ffprobe，构建期会下载约 40MB。受限网络可把基础镜像指向镜像站：

```bash
PYTHON_IMAGE=docker.m.daocloud.io/library/python:3.11-slim \
NODE_IMAGE=docker.m.daocloud.io/library/node:20-alpine \
NGINX_IMAGE=docker.m.daocloud.io/library/nginx:1.27-alpine \
docker compose up --build -d
```

`backend/.env` 含私密 Key，不要提交，也不要直接转发给别人。

### 源码运行

环境要求：Python 3.10+、Node.js 18+、FFmpeg（Windows 需在 `.env` 配置 `FFMPEG_PATH` 绝对路径）。

```bash
# 后端
cd backend
uv sync
cp env.example .env        # 填入 LLM / TTS / Search Key 和 FFMPEG_PATH
uv run src/main.py         # http://localhost:8000

# 前端
cd frontend
npm install
npm run dev                # http://localhost:5174
```

启动后可访问 `GET /api/health` 查看前置检查：LLM/TTS/Search Key、FFmpeg、音频输出目录。前端会据此阻止明显缺配置的任务启动。

### 第一次使用

1. 输入一个具体主题，先选 `quick`，约 3 分钟跑通全链路；
2. 完成后先听 30 秒，再打开 Markdown 报告对照来源；
3. 进入“编辑台词”，改一句，点“重生成这一句”，试听整期；
4. 刷新页面，从首页“上次制作”继续，验证 job 落盘；
5. 再试 `deep` 看质量；它约 8–10 分钟，现场演示建议用 `quick`。

介绍给别人时，按“输入主题 → 单句编辑 → 刷新恢复 → 打开报告”的顺序演示，比先讲架构更直观。

### 出问题先看这里

| 现象 | 先检查 |
|---|---|
| 页面打不开 | `docker compose ps` 是否两个容器都 healthy |
| 能打开但生成失败 | `docker compose logs backend`，多半是 Key 未配置或填错 |
| 构建拉不到镜像 | 使用上面的镜像站参数 |
| 5174 / 8000 端口冲突 | 修改 `docker-compose.yml` 的 `ports` |
| 音频合成失败 | `docker compose exec backend ffmpeg -version` |

### 关键环境变量

- `LLM_API_KEY` / `LLM_BASE_URL`：大语言模型 API
- `TTS_API_KEY` / `TTS_BASE_URL`：MiMo 语音合成 API
- `TAVILY_API_KEY` / `SERPAPI_API_KEY`：搜索 API（至少一项，hybrid 建议都配）
- `FFMPEG_PATH`：FFmpeg 可执行文件路径（Docker 下由 compose 覆盖）

---

## 验证

外部服务连通性：

```bash
cd backend
uv run python scripts/verify_llm.py
uv run python scripts/verify_mimo_tts.py
uv run python scripts/verify_ffmpeg.py
uv run python scripts/verify_search.py
```

离线稳定性与 job 层验证：

```bash
uv run python scripts/verify_llm_empty_retry.py
uv run python scripts/verify_intro_bgm.py
uv run python scripts/verify_script_json_schema.py
uv run python scripts/verify_report_failure_guard.py
uv run python scripts/verify_job_store.py
uv run python scripts/verify_job_service.py    # 编辑 / 重生成 / 合成 / 续作，假 TTS/FFmpeg
```

前端构建：

```bash
cd frontend && npm run build
```

基线（需要真实密钥与 FFmpeg）：

```bash
cd backend
uv run python scripts/run_baseline.py --topic-id A1 --mode quick
uv run python scripts/run_baseline.py --topic-id A2 --mode deep
```

结果写入 `backend/output/eval/baseline/`，并冻结每个查询的搜索快照，供后续配置对比。

---

## 技术架构

```text
用户主题
  → PlannerAgent：拆解研究任务
  → ResearcherAgent：混合搜索 + 过滤 + 权威性排序 + 摘要（并行）
  → PlannerAgent：迭代反思，补充缺口任务
  → WriterAgent：报告大纲 → 初稿
  → CriticAgent：质量评估
  → WriterAgent：修改报告
  → WriterAgent：节目蓝图 → 双人对谈脚本
  → AudioGenerationService：MiMo 导演模式逐句 TTS
  → PodcastSynthesisService：FFmpeg 拼接 → podcast.mp3
```

v2.0 在管线外增加 job 层：`job_id` + `output/jobs/{job_id}/` 落盘，负责编辑、单句重生成、重新合成和续作。生成行为与 SSE 事件保持不变；内部已拆分为 `pipeline/` 阶段模块，`agent.py` 只保留编排。

**代码分层**

- `backend/src/pipeline/`：阶段实现，按 research / report / script / audio / notes / job_hooks 拆分
- `backend/src/agent.py`：编排层，只负责服务装配、取消/大纲状态和 `run_stream` 阶段调度
- `backend/src/agents/`：Director + 角色适配（Planner / Researcher / Writer / Critic）
- `backend/src/services/`：可复用能力（检索、报告、脚本、TTS、合成、LLM）
- `backend/src/jobs/`：job 身份、产物持久化、编辑、单句重生成、重新合成与续作

**技术栈**

- 后端：Python 3.10+、FastAPI、Pydantic、OpenAI SDK
- 编排：自研轻量多 Agent（Director + Planner / Researcher / Writer / Critic）
- 模型：DeepSeek（quick：`deepseek-v4-flash`，deep：`deepseek-v4-pro`）
- 语音：MiMo-V2.5-TTS（导演模式 + 可选 VoiceDesign）；V2.6 系列为文本模型，不提供 TTS
- 搜索：Tavily + SerpApi 混合搜索
- 前端：Vue 3、Vite、TypeScript、Tailwind CSS 4 + DaisyUI 5
- 任务状态：文件系统 job 层，原子 JSON，无数据库
- 音频：FFmpeg

---

## 当前边界

- 单用户本地版本，不包含账号、队列、计费和任务隔离；
- 编辑只支持修改现有句子，不支持增删、排序和音频历史版本；
- 章节化回听、报告与音频互链尚未实现（v2.1）；
- 文档输入（URL/PDF）尚未实现，是否启动取决于评测数据（v2.2）；
- 真实链路已跑通 quick / deep、单句重生成、两种续作和 Docker 部署；听感评分、成本估算、稳定性复测和 3–5 人听测仍待补。

已完成基线与单句重生成验证；下一阶段做什么由固定评测集的数据决定，判断记录见 [`docs/决策记录.md`](docs/决策记录.md)。四周计划保留为历史文档。

---

## 文档

- [v2.0 详细设计：可控生产](docs/v2.0-详细设计.md)
- [首轮实测记录](docs/measured.md)
- [v2.0 四周计划与评测方案](docs/planning/v2-四周计划.md)（历史计划）
- [重构契约与回归记录](docs/planning/refactor-contract.md)
- [更新日志](CHANGELOG.md) / [v2.0 发布说明](docs/release-notes-v2.0.md)
- [评测集 v1](docs/eval-set-v1.md)
- [评测与成本方法](docs/eval-method.md)
- [产品需求文档 PRD](docs/VoxRec_PRD.md)
- [AI 语音播客竞品分析](docs/豆包播客竞品分析.md)
- [决策记录](docs/决策记录.md)

## 开源记录

项目的早期版本以 **DeepCast** 为名，曾作为毕业设计项目合并至 DataWhale hello-agents 开源社区：
[PR #374: DeepCast - 深度调研 AI 播客生成 Agent](https://github.com/datawhalechina/hello-agents/pull/374)。

当前仓库是在该早期版本基础上的独立迭代版，现已统一更名为 **VoxRec**（Voice + Record）。改名不只是换皮：VoxRec 更强调把深度研究的结果变成可收听、可复用的语音内容——先把研究做深，再把内容做成节目。

## 许可证

MIT License
