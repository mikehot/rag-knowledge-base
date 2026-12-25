# Enterprise RAG Knowledge Base — 作品集说明

> **English summary.** An enterprise knowledge-base Q&A system (Spring Boot, PostgreSQL + pgvector, Flutter). Employees retrieve only documents they are allowed to see, every answer cites its sources, and uncovered questions are handed off instead of invented. The project includes evaluation, audit, and deployment runbooks. It was built with AI coding agents (Codex, Claude Code), with scope, architecture, evaluation, review, and acceptance owned by me. Full write-up: [docs/CASE_STUDY_EN.md](docs/CASE_STUDY_EN.md).
>
> 本文件只写有证据的内容，证据以 [PROGRESS.md](PROGRESS.md) 与 [evaluation/reports/](evaluation/reports/README.md) 为准。最后更新：2026-12-25。

## 快速入口

| 你想… | 去这里 |
|---|---|
| 5 分钟在本机跑起来 | [README Quick Start](README.md#quick-start)（已在全新 clone 上逐字验证） |
| 看演示 | [3 分 47 秒无声终端演示视频](docs/demo/rag-agent-demo.mp4)（不含 App 画面）；**尚无公开 Demo**（ROADMAP B4）；可执行讲稿见 [docs/DEMO.md](docs/DEMO.md) |
| 看架构和权限边界 | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 看评测方法和结果 | 下文「评测结果与已知局限」、[evaluation/README.md](evaluation/README.md) |
| 看项目复盘 | [中文 Case Study](docs/CASE_STUDY.md) / [English](docs/CASE_STUDY_EN.md) |
| 作为客户：一页说明、验收手册、数据处理 | [docs/delivery/](docs/delivery/ONE_PAGER_ZH.md)（[English](docs/delivery/ONE_PAGER_EN.md)） |

## 解决的问题

企业把制度、产品手册、售后 FAQ 放进 AI 问答之后，会马上遇到这些问题：

- 员工 A 不该看到财务制度，怎么保证 AI 不会“说漏嘴”？
- 答案来自哪份文件的哪一段？模型会不会编造引用？
- 资料里没有的问题，AI 会不会凭常识乱答？
- 文档更新失败、模型服务宕机时，系统会怎样？
- 答得好不好、快不快、贵不贵，拿什么衡量？

这个项目针对这些问题给出了一条完整、可运行的实现。

## 架构

```mermaid
flowchart LR
    User[员工 / 管理员] --> App[Flutter 客户端]
    App --> API[Spring Boot API<br/>JWT: tenant + user]
    API --> Ingest[解析 → 切块 → Embedding<br/>持久化索引任务]
    API --> Ask[问答]
    Ask --> Retrieve[向量检索<br/>SQL 内先做 ACL 过滤]
    Retrieve --> PG[(PostgreSQL + pgvector)]
    Ingest --> PG
    Ask --> LLM[OpenAI-compatible 模型<br/>本地 LM Studio 或云端]
    Ask --> Cite[后端校验结构化输出<br/>生成引用 / 拒答]
    API --> Ops[审计 · 指标 · 反馈]
    MCP[只读 Tool / MCP] --> Retrieve
```

## 三个关键设计决策

**1. 权限是检索条件，不是界面过滤。**
租户、部门、角色、知识库成员和文档 ACL 都在 SQL 的向量检索语句里过滤。未授权的内容不会进入模型上下文，所以模型没有机会“说漏嘴”。授权→可答、撤权→拒答，这两条都有 PostgreSQL 集成测试（撤权后模型根本不会被调用），也在全新 clone 上用 curl 实测过。

**2. 引用由后端生成，出错一律转人工（fail-closed）。**
模型只能返回 `answer`、`found`、`grounded` 和片段编号（JSON Schema 约束）。文件名、定位和原文片段由后端根据检索结果映射。遇到以下情况，统一返回稳定的失败原因并转人工，不会给出一个“看起来像”的答案：非法 JSON、引用编号越界、模型自称资料不足却标 `found=true`、输出被截断、模型服务超时。

**3. 用评测决定改不改，而不是凭感觉加组件。**
每个检索方案都在同一套版本化数据集和固定配置下对比：Keyword-RRF、多样性重排、相邻块、多种切块大小、按标题切块。结果都没有稳定胜过默认方案，所以默认值一个也没改，结论和反例都保留在报告里。这比“上了 Hybrid Search 和 Reranker”更能说明问题，详见下文。

## 已实现能力

- **文档**：PDF / DOCX / TXT / Markdown 上传（纯扫描件 PDF 上传时返回 422 拦截并提示先 OCR）；checksum 幂等；版本化替换；停用、启用、软删除、重建索引。
- **索引**：持久化任务队列，支持幂等入队、自动重试 3 次、管理员人工重试、进程重启后恢复。重建或替换失败时，旧版本继续提供服务。
- **身份与权限**：JWT 携带 tenant 和 user；用户、部门、角色、知识库成员、文档 ACL 均可按 USER / DEPARTMENT / ROLE 授权；越权访问统一返回 404 并记录拒绝审计；权限变更（文档 ACL、知识库成员、用户角色的授予与撤销）记录谁在何时改了什么，且与变更本身在同一事务提交。
- **问答**：pgvector Top-K 检索，相似度过低时直接拒答；返回结构化答案、后端引用、requestId、分段耗时、Token 用量和失败分类。
- **运营与复核台**：审计查询、受保护的检索诊断、问答复核列表（`GET /api/admin/ask-logs`）、Vue 3 运营与拒答复核台（`admin-web/`，已入 Docker Compose）、Prometheus 指标（含估算成本）、健康和就绪探针、用户反馈。
- **模型输出的防护**：资料片段与问题按不可信数据处理，放在由服务端密钥派生的边界内；回显边界或带出资料中没有的链接/图片的回答转人工；后端检查被引用的分块是否真的支撑答案，不支撑时改引真正支撑的分块。
- **可切换的 Embedding**：每个分块记录生成它的模型和维度，检索只比较当前配置模型的向量；切换模型是一次带进度端点的重建。
- **Agent 边界**：3 个只读 Tool 和一个无状态 MCP 适配层，复用同一套身份、ACL、调用预算和审计。
- **客户端**：Flutter 问答（支持直连 `/api/ask` 与对接 `rag-agent-python` 的 SSE 流式多轮模式，含工具步骤、答案卡、引用弹窗、反馈）、知识库管理、文档 ACL 管理、索引任务面板。
- **交付**：Docker Compose、部署与故障 Runbook、备份恢复演练、Discovery Brief、演示讲稿。

## 评测结果与已知局限

下表是 2026-09-24 在 7 份合成文档上、本地 nomic 配置下的结果（V0.1 的质量声明）；2026-10-13 的真实语料与 bge-m3 结果在表后。**请先读表后的两段更新，再引用任何数字。**

配置：本地 LM Studio（Gemma 4 26B，关闭 Thinking）+ nomic-embed-text-v1.5，VECTOR 检索，Top-K=5，切块 700/100。语料是 7 份合成文档。数据来自 2026-09-24 同一配置下的两次会话。

| 数据集 | 结果 | 说明 |
|---|---|---|
| answer-quality-v1（12 题，rubric-v2） | 每轮 8–10/12，**未通过质量门**（门槛：连续 3 轮都 ≥10/12） | 稳定失败的是 Q002、Q006：FAQ 的一个 chunk 混合了 4 个章节，导致这两题召回不到 |
| golden-v1（20 题） | 17/20、15/20 | 两次会话之间有 ±2 的波动 |
| retrieval-stress-v1（8 题） | 8/8、8/8 | 覆盖多文档、长文档和拒答题 |
| ACL 泄漏 | 0 | 所有运行均为 0 |
| 结构化输出 | 1 次后端 fail-closed，其余全部通过 | 失败按设计转人工 |
| 本地性能 | 单次问答约 1.5–3.5 秒，约 1,600 tokens | 本地单机测量，不是 SLA |
| **云端对照：DeepSeek flash + 本地 Embedding**（2026-09-26） | answer-quality 10/10/10，**通过质量门**；golden 17/20；stress 8/8；中位延迟 1.0–1.6 秒；约 1,650 tokens/题 | 剩下的失败全部是检索导致的（Q002/Q006 等）；本地 Gemma 偶尔漏答的 Q001 在这里全部通过。按官方价格估算，每千次问答约 $0.25–2，实际接近下限。见 [云端对照报告](evaluation/reports/cloud-provider-deepseek-local-2026-09-26.md) |

**质量门（2026-10-13）**：对 bge-m3 + `temperature=0` 的配置通过（answer-quality 连续 8 轮每轮 11/12，ACL 泄漏 0，golden 19/20，stress 8/8，token +12.7%），旧默认配置（nomic）不通过；2026-10-21 起默认已改为 bge-m3 + `temperature=0`（门槛已在这一版上重跑且通过：11/12 共 8 轮，golden 19/20，stress 8/8，见 [质量门复测报告](evaluation/reports/quality-gate-shipped-defaults-local-2026-10-21.md)，同一进程内的重复，未含重启波动）。过程中发现每次请求的随机边界标记会在 `temperature=0` 下翻转边缘样例的答案，已改为确定性的 HMAC 边界。详见 [质量门与 Q006 报告](evaluation/reports/quality-006-and-gate-local-2026-10-13.md)。

**真实规模语料 corpus-v1（2026-10-13）**：28 份中文文档（24 份 Kubernetes 中文文档 + 4 部法律，约 24.5 万字符）、57 题、3 个权限组。同一配置可答题 24–25/45（nomic；相同配置在不同后端重启间曾相差最多 3 题），资料外与越权拒答 12/12，ACL 泄漏 0。把失败拆开看：答案所在分块进入 Top-5 时 86% 答对（24/28），没进入时 0/17，所以瓶颈是分块级检索，不是生成。现有的 Hybrid Search（Keyword-RRF）在这份语料上更差（18/45），Reranking（候选多样性重排）同样更差（23/45）；两者都没打赢默认 Vector 检索的 25/45。Top-K=8 或 1000/150 分块表面多答 3–4 题、token 增加 30–44%，但落在同配置重启的波动（最多 3 题）内，结论不成立，均未采用。详见 [基线与检索对照报告](evaluation/reports/corpus-v1-baseline-and-retrieval-ab-local-2026-10-13.md)。换成多语言 Embedding（bge-m3，MIT，约 635 MB）后可答题从 25/45 升到 44/45，token 仅增加 8%，拒答和 ACL 泄漏指标不变；在原合成夹具上 golden 从 15 升到 19/20。切换所需的迁移、重建流程和进度端点已实现并在本机演练过（28 份文档重建约 12 秒）；当时默认仍是 nomic，2026-10-21 起 `bge-m3` + `AI_TEMPERATURE=0` 已成为发布默认。详见 [Embedding 对照报告](evaluation/reports/embedding-bge-m3-vs-nomic-local-2026-10-13.md)。题目由我基于文档编写、用规则判分，不是真实用户流量，也不是 LLM 评审。把同样 57 题改成日常说法（corpus-v2）后，可答题 43/45，落在跨重启波动（43–45）之内，检索证据仍然 45/45 完整；剩下的失败是问法歧义（“留几份”被读成副本数）和跨文档答案只覆盖一篇，见 [改写题集报告](evaluation/reports/corpus-v2-paraphrase-local-2026-10-13.md)。

**复现差距（2026-10-14）**：上面 2026-10-13 的数字在第二天的全新环境里没有复现。同一份代码（`f376f4a`）、同一组模型和 `AI_TEMPERATURE=0`、Thinking 关闭，corpus-v2 可答题 38/45（4 次独立运行完全一致，其中一次在界面完整重载模型之后），前一天是 43/45。检索指标完全相同（top-1 相似度中位数 0.703，期望文档 45/45 在 Top-5 内），所以差异在生成侧；LM Studio 应用、运行时和模型文件均未变化。当天下午 Mac 重启并从界面重新加载模型后再测是 39/45（3 次一致）：稳定落差的 4 题（003、009、016、022）逐题读答案，3 题主要是回答措辞撞上字面子串评分，1 题（022）是真实遗漏。**两天之间措辞变化的原因没有隔离出来**。因此本文件中的 Gemma 分数应读作「2026-10-13 的测量」，不是可复现的承诺。详见 [补记](evaluation/reports/corpus-v2-paraphrase-local-2026-10-13.md)。

**跨模型对照（本地 Qwen 3.8 27B 与云端 `GLM-5.3-Flash-Event`，2026-10-15 / 2026-11-07）**：在完全相同的 `bge-m3` 检索配置与 `corpus-v2`（57 题 × 3 轮重启运行）下，进一步对比了第二个本地 4-bit MLX 模型 `qwen/qwen3.8-27b`（可答题均值 `42.67/45`，范围 `42–44`，与同批 Gemma 的 `41.33/45` 落在 `WITHIN VARIATION`，但单轮耗时慢约 3 倍：`591.0s` vs `198.6s`，见 [Qwen vs Gemma 报告](evaluation/reports/qwen3.8-27b-vs-gemma-corpus-v2-local-2026-10-15.md)）与第三个云端模型 `GLM-5.3-Flash-Event`（SCNet，`AI_REASONING_EFFORT=none`、`AI_RESPONSE_FORMAT=json_object`）。`GLM-5.3-Flash-Event` 三轮可答题为 **`45/45`、`44/45`、`45/45`（均值 `44.67/45`）**，拒答 `12/12`、ACL 泄漏 `0`、结构化输出失败 `0`，按非重叠区间规则相对 Gemma **显著可区分（DISTINGUISHABLE）**，且单轮耗时（`209.9s`）与本地 Gemma 相当、比 Qwen 快 2.8 倍。结合 PostgreSQL `ask_retrieval_hit` 向量排序与独立 LLM-as-Judge 语义审计证实：Top-5 内证据完整的 44 道可答题 `GLM-5.3-Flash-Event` 全部 `3/3` 通过；唯一未满分的 `CORP2-045` 是因为《数据安全法》第 29 条（向有关主管部门报告）所在分块排在第 11 名（`sim=0.6301`），属于**分块级检索边界（Chunk-Level Recall@5 缺失）**而非此前归因的生成遗漏。详见 [GLM-5.3-Flash-Event 对照与审计报告](evaluation/reports/glm-5.3-flash-corpus-v2-cloud-2026-11-07.md)。

从评测里学到的：

- 把切块改成 300/60 可以修好 Q002/Q006，并通过 answer-quality 门槛；但 golden 掉到 14/20、stress 掉到 7/8，综合持平，所以没有采用。按标题切块在离线复放阶段就被否决了。详见 [切块 A/B](evaluation/reports/chunking-ab-local-2026-09-24.md) 与 [离线复放](evaluation/reports/heading-chunking-offline-replay-local-2026-09-24.md)。
- 在 7 份文档的语料上，Top-5 已经覆盖一半以上的 chunk，继续调检索低于噪声水平。下一步（ROADMAP 阶段 B）换成真实规模的公开语料和约 50 道题，再比较多语言 Embedding 和云端模型的质量、延迟和成本。

其他已知局限：

- 没有生产部署、公开 Demo 或真实客户运营数据；所有数字都来自本地合成数据。
- “兼容 OpenAI 接口”并不代表结构化输出也兼容：DeepSeek 不支持 `json_schema`，已增加 `AI_RESPONSE_FORMAT=json_object` 选项，后端校验不变。
- 本地 LM Studio 会把部分模型输入输出写入本机日志，只能用于合成或公开数据。真实数据必须换用通过 [Provider 验收清单](docs/DEPLOYMENT_RUNBOOK.md) 的服务。
- ACL 只支持 allow 规则，没有显式 deny 和权限缓存失效策略。切换 Embedding 模型需要一次全量重建：重建完成前未重建的文档不可检索（会转人工，不会用旧向量作答），没有影子重建或双写。
- 本仓库内置的 `POST /mcp` 只做无状态只读最小适配，不含写操作；完整的标准 MCP Server（官方 Python SDK v2、stdio/streamable-HTTP、per-caller 身份透传）与受限 Agent 循环（工具调用评测、跨文档拆解、对话记忆强制重检、隐私白名单 OTLP + `gen_ai.*` 链路追踪）已分别拆分为独立仓库 [rag-mcp-server](https://github.com/mikehot/rag-mcp-server) 与 [rag-agent-python](https://github.com/mikehot/rag-agent-python)。

## 工程证据

- 后端 195 个测试方法（含 Testcontainers 上的 PostgreSQL/pgvector 集成测试，如 V14→V15 带数据升级、跨维度共存、索引计划）、Flutter 16 个测试、`admin-web` TypeScript 检查与构建、评测 Python 单元测试 42 个（含可选 `--judge` Faithfulness/语义复核通道，均纳入 GitHub Actions CI）全绿。配套仓库 `rag-agent-python`（150 个单元测试，含 OTLP + `gen_ai.*` 零泄漏白名单验证）与 `rag-mcp-server`（64 个单元测试）均通过 `ruff` / `mypy` / `pytest` CI。
- 2026-09-28 对后端做了一次聚焦安全、事务和并发的代码审查，10 项发现全部修复，每项都有对应测试：索引期间的并发停用或删除会被覆盖、同一文档被重复处理、停用的知识库仍可检索、默认密钥和密码、停用用户的 token 仍然有效、问答全程占用数据库连接、每日限额可被并发绕过等。
- 从全新 clone 按 README 跑通：启动、上传、问答、拒答、授权与撤权、故障重试。演练中发现 8 处文档缺口和 1 个真实缺陷（重建失败会让文档下线），当天全部修复。见 [演练报告](evaluation/reports/clean-clone-rehearsal-local-2026-09-24.md)。
- 本地备份恢复演练，MCP 只读冒烟检查 16/16，Android 16 真机完成管理员 ACL 和索引任务的验收。

## 如果你是客户

可交付的形态：**团队或企业内部知识库问答 MVP**。

- **包含**：文档接入（PDF/Word/Markdown）；按部门或角色的查看权限；带出处的回答；资料外问题转人工；管理端（上传、权限、索引状态）；部署文档与交接。
- **可选**：本地模型（数据不出内网），或云端模型。已实测 DeepSeek flash（7 份合成文档，中位延迟约 1–1.6 秒，按官方价格估算每千次问答不到 $1）与 SCNet `GLM-5.3-Flash-Event`（28 份真实规模语料 `corpus-v2` 三轮均值 `44.67/45`，显著优于本地模型），Embedding 仍在本地。
- **不承诺**：AI 百分之百正确。系统设计为资料不足时拒答并转人工，准确率需要用客户自己的文档和问题来评测。

## 开发方式

实现代码主要由 AI 编码代理（OpenAI Codex、Claude Code）编写。本人负责需求与范围、架构取舍、评测设计、代码评审、验收与发布决策。

## 边界

这是一个在本地合成数据上可复现的企业 RAG 项目，不是生产部署，也不包含 ROI 结论。技术栈：Java 21 / Spring Boot 3.5、PostgreSQL 16 + pgvector、Vue 3（`admin-web`）、Flutter（Riverpod），评测与独立 Agent/MCP 配套仓库用 Python。
