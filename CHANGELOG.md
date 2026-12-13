# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 的结构，版本号按 `vMAJOR.MINOR` 标记。

## [v2.0] - 2026-12-13

### Added

- job 身份与阶段产物落盘：`output/jobs/{job_id}/`，支持刷新后恢复。
- 单句编辑、单句重生成、整期重新合成、音频/合成阶段续作。
- `EditorView`：逐句查看、编辑、重生成、试听与制作信息。
- `pipeline/` 阶段模块：research / report / script / audio / notes / job_hooks。
- Docker 部署：backend + frontend + nginx，镜像自带静态 FFmpeg。
- 17 个离线守卫脚本，覆盖 job 边界、错误码、SSE 顺序与各阶段行为。

### Changed

- `agent.py` 收敛为编排层（1594 → 231 行），阶段行为与 SSE 事件语义保持不变。
- `ReportingService` 的审稿/修改改为公开接口；Agent 只做角色适配。
- 移除 `SearchAPI.DDG`、`ddgs`、`huggingface-hub` 与笔记工具指引等不可达/无用代码。

### Removed

- 同步 `POST /research` 与 `ResearchResponse`，统一使用 `POST /research/stream`。
- `ToolCallTracker` / `tool_call` 事件（无实际调用方）。

### Fixed

- Windows 下 pydub 找不到 `ffprobe`：合成前把 FFmpeg 目录加入 PATH。
- Deep 报告因 `finish_reason=length` 返回空响应：报告生成 `max_tokens` 提高到 12000。
- 脚本返回 `audio_tag: null` 导致 schema 校验失败：增加 null 规范化。
- 搜索 SSL 错误未重试：错误分类增加 `ssl`。

### Known limits

- 单用户本地版本，不做账号、队列与多用户隔离。
- 编辑只支持修改现有句子，不支持增删、排序和音频历史版本。
- 听感评分、成本估算、deep 重构后复测和 3–5 人听测仍待补。
- `POST /research` 已删除；旧调用方需迁移到 `/research/stream`。

## [v1.0] - 2026-11

- 主题到播客的完整链路：规划、搜索、报告、脚本、TTS、MP3。
- 多 Agent 编排、深度搜索、报告 Self-Refine、SSE 进度。
- 早期以 DeepCast 为名合并至 DataWhale hello-agents（PR #374），后独立迭代为 VoxRec。
