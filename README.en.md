# RAG Knowledge Base

[![CI](https://github.com/mikehot/rag-knowledge-base/actions/workflows/ci.yml/badge.svg)](https://github.com/mikehot/rag-knowledge-base/actions/workflows/ci.yml) [![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[中文](README.md) | English

An enterprise knowledge-base Q&A system where employees only retrieve documents they are allowed to see, every answer cites its sources, and uncovered questions are handed off instead of invented. It is built with Spring Boot, PostgreSQL + pgvector, a Vue 3 admin console, and Flutter, and ships with evaluation, audit, and deployment runbooks.

![RAG Knowledge Base terminal overview](docs/demo/rag-demo-preview.svg)

- **Start here:** [PORTFOLIO.md](PORTFOLIO.md) (design decisions, evaluation results, and known limitations) and the [English case study](docs/CASE_STUDY_EN.md).
- **Run it in five minutes:** [Quick Start](#quick-start) below. It was verified verbatim on a fresh clone.
- **Terminal demo video:** [docs/demo/rag-agent-demo.mp4](docs/demo/rag-agent-demo.mp4) (3 min 47 s with bilingual on-screen captions; details and scope in [docs/demo/README.md](docs/demo/README.md)).
- **Status:** V0.2 (evaluation and retrieval quality); see [ROADMAP.md](ROADMAP.md). Verified evidence is in [PROGRESS.md](PROGRESS.md) and [evaluation/reports](evaluation/reports/README.md).

## Highlights

- **Permissions are a retrieval constraint.** Tenant, department, role, knowledge-base, and document ACLs are enforced inside the vector-search SQL, so unauthorized content never reaches the model. Every permission change is audited in the same transaction.
- **Backend-owned citations, fail-closed.** The model returns only an answer, flags, and source indexes. The backend validates the contract and builds the citations. Invalid or truncated output, provider errors, and timeouts hand off to a human with a stable failure reason.
- **Recoverable indexing.** A persistent task queue provides idempotency, retries, and restart recovery. A failed reindex keeps serving the previous version.
- **Evaluation-driven decisions, with the spread attached.** Versioned datasets, a frozen quality gate, and a repeat-run tool that reports run-to-run variation decide changes. On a 28-document, 57-question Chinese corpus the recommended configuration (bge-m3 embeddings, `AI_TEMPERATURE=0`) answers 44 of 45 answerable questions and refuses all 12 out-of-scope or unauthorized ones; the same configuration varies by up to 3 cases between runs, so single-run differences are not claimed. The quality gate passes for that configuration and did **not** pass for the previous default (nomic, replaced by bge-m3 on 2026-10-21; the gate was re-run on the new default the same day and passes, see evaluation/reports/quality-gate-shipped-defaults-local-2026-10-21.md). **These are measurements of one day on one machine, not constants:** a re-run on a fresh stack the next day scored 38 of 45 with identical retrieval (median top-1 similarity 0.703, all expected documents in the Top-5); after a reboot and a model reload it scored 39 of 45; reading the answers, three of the four stable failures are mostly different wording meeting literal substring scoring and one is a real omission, while why the wording differs between the two days was not isolated (see the addenda in `evaluation/reports/corpus-v2-paraphrase-local-2026-10-13.md`). Quote a number together with its date and configuration.
- **Defence in depth around the model.** Retrieved text is treated as untrusted data inside a keyed boundary; answers that echo it or carry links absent from the evidence are handed off, and the backend checks that the cited chunks actually support the answer and repairs the citation when they do not.
- **Switchable embeddings.** Every chunk records the model that produced its vector; a model switch is a rebuild with a progress endpoint, never a silent mix of vector spaces.
- **Bounded agent surface.** Three read-only tools and a stateless MCP adapter share the same identity, ACL, budget, and audit. A separate Python service, [rag-agent-python](https://github.com/mikehot/rag-agent-python), consumes them through MCP with the caller's own JWT as an orchestration layer; it does not reimplement retrieval, and its tool-calling evaluation (safety rows pass in every configuration; answer rows vary with tool-output length) is reported there.
- **Operations & Human-in-the-Loop console (`admin-web/`).** A Vue 3 + TypeScript admin UI (included in `docker-compose.yml` on port `5173`) surfaces `NOT_FOUND` / `FAILED` / `NOT_HELPFUL` ask logs (`GET /api/admin/ask-logs`), Top-K retrieval diagnostics, document uploads (rejecting textless scanned PDFs early), index task retries, and audit logs; the Flutter `app/` also supports SSE streaming via `rag-agent-python` (`AGENT_BASE_URL`).

Most of the implementation was written with AI coding agents (OpenAI Codex, Claude Code). Scope, architecture, evaluation design, review, and acceptance are owned by the author.

## Quick Start

### Prerequisites

- Docker (daemon running), JDK 21 (aligned across `.java-version` and `backend/pom.xml`), `curl`, `jq`.
- An OpenAI-compatible model server. The default is local LM Studio at `http://localhost:1234/v1` with:
  - Chat: `google/gemma-4-26b-a4b-qat` (override with `AI_MODEL_ID`). Turn **Enable Thinking** off for Gemma in LM Studio; see the [runbook](docs/DEPLOYMENT_RUNBOOK.md).
  - Embedding: `text-embedding-bge-m3` (1024 dimensions, the default since 2026-10-21). An existing database built with `text-embedding-nomic-embed-text-v1.5` (768) keeps working only if you pin `AI_EMBEDDING_MODEL_ID` to it; otherwise rebuild, see [backend/README.md](backend/README.md#embedding-model-and-dimension).
  - Both IDs must match `curl -s http://localhost:1234/v1/models`.
- A cloud chat model works too. Verified setups include DeepSeek `deepseek-flash` and SCNet `GLM-5.3-Flash-Event` (`44.67/45` mean across 3 runs on `corpus-v2`, see `evaluation/reports/glm-5.3-flash-corpus-v2-cloud-2026-11-07.md`) with local embeddings and `AI_RESPONSE_FORMAT=json_object` (plus `AI_REASONING_EFFORT=none` where supported); see [backend/README.md](backend/README.md#cloud-provider-examples).
- Use LM Studio only with synthetic or public data.
- `docker-compose.yml` fixes the container name `rag-knowledge-base-db` and port 5432; a second checkout on the same machine will conflict.

### 1. Start

Run all commands from the repository root.

```bash
docker compose up -d db
(cd backend && ./mvnw spring-boot:run)
```

In another terminal, wait until `curl -s http://localhost:8080/readyz` returns `{"status":"UP"}`. The default admin is `demo` / `demo123456` (local demos only).

### 2. Upload and ask

```bash
BASE_URL=http://localhost:8080
TOKEN=$(curl -s "$BASE_URL/api/auth/login" -H 'Content-Type: application/json' \
  -d '{"username":"demo","password":"demo123456"}' | jq -r .data.token)

DOC_ID=$(curl -s "$BASE_URL/api/documents/upload" -H "Authorization: Bearer $TOKEN" \
  -F 'file=@sample_faq.md' | jq -r .data.documentId)

# Wait for indexing to finish (usually a few seconds)
until curl -s "$BASE_URL/api/documents/$DOC_ID" -H "Authorization: Bearer $TOKEN" \
  | jq -e '.data.status == "ready"' >/dev/null; do sleep 2; done

# In-scope: found=true, sources from backend retrieval
curl -s "$BASE_URL/api/ask" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"设备保修期是多久？"}' | jq '.data | {found, answer, sources: [.sources[].filename], latencyMs}'

# Out-of-scope: found=false, no hallucination
curl -s "$BASE_URL/api/ask" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"question":"公司明年的股权计划是什么？"}' | jq '.data | {found, sources, failureReason}'
```

The Chinese questions ask "How long is the device warranty?" (covered by `sample_faq.md`) and "What is next year's equity plan?" (not covered).

### 3. Permissions: employees only retrieve what they are granted

```bash
EMP_ID=$(curl -s "$BASE_URL/api/admin/users" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"username":"demo-employee","password":"employee123456","roleCodes":["EMPLOYEE"]}' | jq -r .data.id)
EMP_TOKEN=$(curl -s "$BASE_URL/api/auth/login" -H 'Content-Type: application/json' \
  -d '{"username":"demo-employee","password":"employee123456"}' | jq -r .data.token)
ask_as_employee() {
  curl -s "$BASE_URL/api/ask" -H "Authorization: Bearer $EMP_TOKEN" -H 'Content-Type: application/json' \
    -d '{"question":"设备保修期是多久？"}' | jq -c '.data | {found, sources: [.sources[].filename]}'
}

ask_as_employee    # Unauthorized: found=false, no sources; GET /api/documents returns empty

ACL_ID=$(curl -s "$BASE_URL/api/documents/$DOC_ID/acl" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d "{\"principalType\":\"USER\",\"principalId\":\"$EMP_ID\",\"permission\":\"READ\"}" | jq -r .data.id)
ask_as_employee    # Authorized: found=true, cites sample_faq.md

curl -s -X DELETE "$BASE_URL/api/documents/$DOC_ID/acl/$ACL_ID" -H "Authorization: Bearer $TOKEN" >/dev/null
ask_as_employee    # After revocation: refuses again
```

Grants can also target a `DEPARTMENT` or `ROLE`. The filter runs in SQL at retrieval time, so unauthorized content never enters the model context.

For the full demo (feedback, read-only tools/MCP, failure recovery, Flutter client), see [docs/DEMO.md](docs/DEMO.md).

**Demo video:** [docs/demo/rag-agent-demo.mp4](docs/demo/rag-agent-demo.mp4) (3 min 47 s, silent, terminal only; the on-screen captions are the narration; what it shows and does not show is in [docs/demo/README.md](docs/demo/README.md)). It does **not** include the Flutter app or a device spot check.

## Documentation

| Document | Contents |
|---|---|
| [PORTFOLIO.md](PORTFOLIO.md) | Problem, architecture, design decisions, evaluation, limitations (Chinese, with an English summary) |
| [docs/CASE_STUDY_EN.md](docs/CASE_STUDY_EN.md) | English case study and a five-minute talk track |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Context, data flows, trust boundaries |
| [docs/DEPLOYMENT_RUNBOOK.md](docs/DEPLOYMENT_RUNBOOK.md) | Start, migrate, back up and restore, troubleshoot, provider data boundary |
| [evaluation/README.md](evaluation/README.md) | Datasets, the frozen quality gate, evaluation tools |

## License

[MIT](LICENSE)
