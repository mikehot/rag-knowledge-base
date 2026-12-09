# 企业知识库架构说明

> 文档日期：2026-12-09
> 范围：当前仓库及配套仓库（`rag-agent-python`、`rag-mcp-server`）已经实现并有验证证据的能力。规划中的能力不会画成已上线组件。

## 1. 系统上下文

```mermaid
flowchart LR
    Employee[员工 / 管理员 / 审计员]
    Flutter[Flutter 客户端\n直连 / SSE 流式]
    AdminWeb[Vue 3 运营复核台\nadmin-web]
    Agent[rag-agent-python\n可选编排层 / 多轮记忆]
    MCPServer[rag-mcp-server\n标准 MCP stdio / HTTP]
    API[Spring Boot API]
    Auth[JWT + Tenant/User Context]
    ACL[ACL / Membership / Role Checks]
    Tools[Read-only Tool Registry]
    MCP[Stateless MCP Adapter]
    Docs[Document Pipeline\nParse -> Chunk -> Embed]
    Tasks[Persistent Index Tasks]
    PG[(PostgreSQL + pgvector)]
    AI[OpenAI-compatible Provider\nLM Studio or Cloud]
    Ops[Audit / Ask Logs / Metrics / Feedback]

    Employee --> Flutter
    Employee --> AdminWeb
    Flutter --> API
    Flutter -.SSE /ask/stream.-> Agent
    AdminWeb --> API
    Agent -.JWT passthrough.-> MCP
    MCPServer -.JWT passthrough.-> Tools
    API --> Auth
    Auth --> ACL
    API --> Docs
    Docs --> Tasks
    Tasks --> AI
    Tasks --> PG
    API --> PG
    API --> AI
    API --> Ops
    API --> Tools
    MCP --> Tools
    Tools --> ACL
    Tools --> Ops
```

## 2. 两条核心数据流

### 文档入库与索引

```mermaid
sequenceDiagram
    participant U as Admin
    participant A as Document API
    participant D as DocumentService
    participant Q as index_task
    participant W as IndexTaskWorker
    participant P as Parser/Chunker
    participant E as Embedding Provider
    participant DB as PostgreSQL/pgvector

    U->>A: upload / replace / reindex
    A->>D: authenticate + MANAGE check
    D->>DB: persist document version and task
    D-->>A: task/document state
    W->>Q: claim with SKIP LOCKED
    W->>P: parse and chunk
    P->>E: embed chunks
    E-->>W: vectors or typed failure
    W->>DB: atomically publish chunks and status
    W->>Q: SUCCEEDED or retry/FAILED
```

任务以 `documentId:contentVersion` 作为幂等边界，支持有限自动重试、人工重试和进程重启恢复。替换或重建索引只有在新版本全部 Embedding 成功后，才在同一事务中切换 Chunk；在此之前（处理中或失败），文档继续用上一版已提交的 Chunk 回答，检索不依赖文档状态，只排除停用和删除的文档。Chunk 记录生成它的 Embedding 模型和向量维度（V15），检索只比较当前配置模型生成的向量；更换模型后，尚未重建的文档在重建完成前不可检索（转人工，不用旧向量回答），重建进度见 `GET /api/admin/embeddings`。已知限制：切换窗口内这些文档不可用；只有 768/1024 维建了 HNSW 索引。

### 问答与引用

```mermaid
sequenceDiagram
    participant U as Employee
    participant A as Ask API
    participant S as AskService
    participant V as Vector Retrieval
    participant M as Chat Provider
    participant C as Contract Validator
    participant DB as PostgreSQL/pgvector
    participant O as Ask Log/Metrics/Audit

    U->>A: question + JWT
    A->>S: trusted user/tenant context
    S->>V: embed question
    V->>DB: ACL-filter before Top-K
    DB-->>V: visible chunks only
    V-->>S: ranked context + metadata
    S->>M: strict JSON Schema prompt
    M-->>C: answer/found/grounded/sourceIndexes
    C->>C: validate JSON, grounding and source indexes
    C-->>A: answer + backend-owned citations or fail-closed reason
    S->>O: requestId, timings, tokens, outcome, feedback link
```

默认路径是 `VECTOR`、Top-K=5、相似度阈值 0.35、Structured Output 重试 1 次。Hybrid Search、vector-diversity、复杂问题预算路由都保持实验开关关闭。

## 3. 权限与信任边界

| 边界 | 规则 |
|---|---|
| 客户端 -> API | 客户端只提供登录凭证、问题和展示参数；客户端过滤不作为安全边界 |
| JWT -> 服务端 | `userId` 和 `tenantId` 从认证主体取得，不接受模型或工具参数覆盖 |
| 检索 -> 数据库 | tenant、用户、部门、角色、知识库 membership 和 document ACL 在查询阶段过滤 |
| 模型 -> 引用 | 模型只返回 `sourceIndexes`；最终 filename、locator、snippet 由后端检索结果映射 |
| Tool/MCP -> Registry | 只暴露三个只读工具，闭合参数 Schema，单批最多三次调用，继续复用 ACL 和审计 |
| 运营观测 | 普通用户不读取指标和检索诊断；管理员/审计员读取受保护的低敏元数据 |
| Provider 日志 | 应用不记录 Prompt/正文，但 Provider 自身可能记录请求；上线前必须单独审查其日志策略 |

本仓库内置的 `POST /mcp` 是无状态、受限的最小适配层，仅支持 `server/discover`、`tools/list` 和 `tools/call`。面向外部 MCP 客户端（如 Claude Desktop / Claude Code）的标准 MCP 协议实现（官方 Python SDK v2，stdio 与 streamable-HTTP，调用方 JWT 透传）以及多步受限 Agent 编排层（工具调用循环、跨文档拆解、可选 SQLite WAL 多轮会话记忆）已分别拆分为独立仓库 [rag-mcp-server](https://github.com/mikehot/rag-mcp-server) 与 [rag-agent-python](https://github.com/mikehot/rag-agent-python)，两者均复用后端身份、ACL 与审计，不提供写工具。

## 4. 数据职责

| 数据域 | 主要职责 | 当前底座 |
|---|---|---|
| Identity | tenant、用户、部门、角色 | PostgreSQL + JWT |
| Knowledge | 知识库、membership、文档、ACL、版本 | PostgreSQL |
| Retrieval | Chunk、Embedding、Top-K 结果 | PostgreSQL + pgvector |
| Operations | index task、ask log、audit event、feedback | PostgreSQL |
| Files | 原始上传文件 | 配置的本地存储目录；生产需持久化卷/对象存储策略 |
| AI | Chat 与 Embedding | OpenAI-compatible Provider |

## 5. 关键设计决定

1. Java/Spring Boot 保留企业 API、事务、权限、审计和部署主线；Python 承担离线评测脚本，并在独立配套仓库承担薄编排层（`rag-agent-python`）与标准 MCP 协议代理（`rag-mcp-server`），不重写分块、向量化或检索。
2. PostgreSQL 同时承载业务、权限、审计和向量，先用一个可解释的企业数据边界完成 V0.1。
3. 先让检索结果可解释、引用可校验，再考虑 Hybrid Search 或 Reranker。
4. 失败必须可分类、可观测、可重试；不能用宽松 JSON 解析掩盖 Provider 失败。
5. 任何 Agent 写操作都需要审批、幂等、审计、回滚和最小权限设计，当前明确关闭。

## 6. 不属于当前架构的内容

Fine-tuning、GraphRAG/Neo4j、复杂 Multi-Agent、Kubernetes、多地域高可用、本地 GPU 和全量 Python 重写均不属于当前 V0.1 验收条件。
