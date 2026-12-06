# RELAY — AI Agent-Powered Financial Operations Platform

**RELAY is an AI agent-powered financial operations platform that helps businesses and accounting professionals automate, organize, and review accounting workflows.**

Instead of treating AI as a simple chatbot, RELAY uses an agent orchestration architecture to coordinate multi-step financial tasks, interact with tools, process documents, and manage task execution.

The platform connects AI-assisted accounting operations with human review, organization-level workspaces, permission-controlled financial workflows, and reliable background processing.

**Hackathon Track: AI Agents**

---

## Table of Contents

- [What is RELAY?](#what-is-relay)
- [Why RELAY?](#why-relay)
- [AI Agent Architecture](#ai-agent-architecture)
- [How the Agent Workflow Works](#how-the-agent-workflow-works)
- [Agent Capabilities](#agent-capabilities)
- [Agent Reliability and Orchestration](#agent-reliability-and-orchestration)
- [Human-in-the-Loop Workflow](#human-in-the-loop-workflow)
- [Platform Features](#platform-features)
- [User Roles](#user-roles)
- [Security and Permissions](#security-and-permissions)
- [Technology Stack](#technology-stack)
- [System Architecture](#system-architecture)
- [Project Structure](#project-structure)
- [Getting Started](#getting-started)
- [Testing and Reliability](#testing-and-reliability)
- [Deployment](#deployment)
- [Current Project Status](#current-project-status)

---

# What is RELAY?

Financial operations involve repetitive document processing, data extraction, accounting preparation, validation, and coordination between businesses and accounting professionals.

These activities are often spread across multiple tools and require considerable manual effort.

RELAY brings these operations into one platform powered by AI agents.

The platform is designed to:

- Automate multi-step accounting-related workflows using AI agents.
- Extract and organize information from financial documents.
- Coordinate agent execution through a supervisor/planner architecture.
- Use tools to perform specific operations during task execution.
- Support GST return preparation workflows.
- Maintain task state and execution history.
- Allow human reviewers to correct, validate, and approve work.
- Provide secure workspaces for businesses and accounting professionals.

RELAY's central idea is simple:

**AI agents handle structured operational work, while humans retain control over important financial decisions.**

# Why RELAY?

Traditional accounting workflows require people to repeatedly collect documents, extract information, prepare financial data, identify inconsistencies, and coordinate reviews.

RELAY aims to reduce this operational burden through coordinated AI agents.

Rather than relying on a single prompt-response interaction, RELAY is designed around tasks that involve multiple execution steps, tools, state transitions, and validation stages.

This makes the system more suitable for structured financial workflows where reliability, traceability, and human oversight matter.

---

# AI Agent Architecture

<badge color="success">Core Hackathon Focus</badge>

AI agents are at the heart of RELAY.

RELAY uses a supervisor/planner-oriented orchestration architecture to coordinate AI-assisted financial operations.

The architecture is designed to move beyond basic conversational AI and support structured, multi-step task execution.

## 1. Supervisor and Planner

The supervisor/planner is responsible for coordinating the execution of an AI task.

Its responsibilities include:

- Understanding the task objective.
- Planning the steps required to complete the task.
- Coordinating agent execution.
- Managing tool interactions.
- Tracking execution progress.
- Handling intermediate results.
- Determining the next execution step.
- Coordinating task completion or failure handling.

The supervisor provides an orchestration layer between the user's requested financial operation and the underlying execution components.

## 2. Tool-Assisted Agents

RELAY's agent architecture supports interaction with application tools and backend services.

Instead of relying only on information already present in a language model prompt, agents can use tools to perform operations and retrieve relevant information.

The tool-assisted architecture supports workflows involving:

- Financial document processing.
- Data extraction.
- Structured information preparation.
- Accounting-related operations.
- Backend service interactions.
- Task-specific execution steps.

Tool interactions are part of the task lifecycle and are managed through the orchestration architecture.

## 3. Multi-Step Agent Execution

A financial operation may require multiple steps rather than one model response.

For example, a document-processing workflow can involve:

1. Receiving a financial document.
2. Extracting relevant information.
3. Structuring the extracted data.
4. Passing results through the relevant processing steps.
5. Preparing information for accounting workflows.
6. Making the output available for subsequent review.

RELAY's orchestration architecture is designed to coordinate these steps as part of a managed task.

## 4. State Management and Result Reduction

Agent execution needs more than generating responses. Intermediate results must be handled consistently.

RELAY includes task-state and result-handling mechanisms to manage execution progress and consolidate outputs.

The orchestration and reducer-related work focuses on:

- Managing intermediate execution results.
- Handling state transitions.
- Maintaining consistency between execution steps.
- Supporting controlled task completion.
- Preventing incorrect task-state updates during competing or interrupted execution.

## 5. Financial Workflow Agents

RELAY's AI capabilities are designed around practical financial operations rather than general-purpose conversation alone.

Current workflow areas include:

- Document extraction.
- Accounting data preparation.
- GST return preparation.
- Multi-step financial task execution.
- Tool-assisted processing.

The objective is to make agents useful within real business workflows, where outputs need structure, validation, and appropriate authorization.

---

# How the Agent Workflow Works

The following diagram represents the high-level architecture of an AI-assisted task.

```mermaid
flowchart TD
    A[Financial Task Created] --> B[Task Worker Claims Task]
    B --> C[Supervisor / Planner]
    C --> D[Understand Task and Plan Steps]
    D --> E[Coordinate Agent Execution]
    E --> F[Tool Interaction]
    F --> G[Process Tool Results]
    G --> H{More Steps Required?}
    H -->|Yes| E
    H -->|No| I[Consolidate Results]
    I --> J[Persist Task Result]
    J --> K[Human Review]
    K --> L[Correction / Validation / Approval]
```

At a high level:

1. A financial operation is represented as a task.
2. A worker claims the task.
3. The supervisor/planner coordinates execution.
4. Agents perform the required processing and tool interactions.
5. Intermediate results are handled by the orchestration layer.
6. The final task result is persisted.
7. The output can enter a human review workflow.

The actual execution path depends on the task type.

---

# Agent Capabilities

| Capability | Description |
|---|---|
| Task planning | Organizes a task into execution steps |
| Agent orchestration | Coordinates multi-step AI execution |
| Tool interaction | Allows agents to interact with application tools |
| Document extraction | Processes financial document information |
| Structured outputs | Prepares extracted and processed information |
| GST workflows | Supports GST return preparation |
| State management | Handles intermediate task results |
| Task persistence | Maintains task execution state |
| Failure handling | Supports controlled failure and recovery |
| Human review | Makes outputs available for review and validation |

These capabilities are part of an evolving financial agent platform.

---

# Agent Reliability and Orchestration

AI agents operating on real financial workflows must be reliable, not just intelligent.

RELAY includes backend mechanisms designed to protect task execution from interruptions, duplicate processing, and stale workers.

### Task Lifecycle Management

- Database-backed task claiming.
- Worker leases.
- Worker ownership validation.
- Task heartbeats.
- Expired lease reconciliation.
- Controlled task requeueing.
- Cancellation handling.

### Atomic Retry Allocation

Task retry allocation and execution-state transitions are designed to avoid conflicting updates.

The implementation includes database-backed safeguards for task claiming, interruption accounting, and lease ownership.

### Interruption Handling

When a worker shuts down unexpectedly or is interrupted, RELAY can:

- Detect expired leases.
- Reconcile task execution state.
- Check worker ownership and fencing tokens.
- Requeue eligible interrupted tasks.
- Respect cancellation requests.
- Track interruption counts.
- Enforce maximum interruption limits.

### Fencing Tokens

Fencing tokens help prevent an older worker from modifying task state after a newer worker has taken ownership.

This is important when multiple worker executions overlap or a previous worker becomes stale.

### Idempotency

Idempotency mechanisms are used in relevant processing paths to reduce duplicate side effects when operations are retried.

**Known limitation:** Agent execution is not yet checkpointed in the middle of every model turn. An interruption during an agent turn may require that turn to be replayed. This is an area for further reliability improvements.

---

# Human-in-the-Loop Workflow

RELAY does not treat AI-generated financial information as automatically approved accounting data.

Human review remains an important part of the platform.

The workflow separates:

- AI-assisted preparation.
- Human correction.
- Revalidation.
- Approval.
- Accounting posting.

Different actions require different permissions.

This approach allows AI to reduce repetitive work while preserving human control over important financial operations.

---

# Platform Features

Although AI agents are the core focus, RELAY provides the surrounding infrastructure needed to use them in practical financial workflows.

## 1. Multi-Organization Workspaces

- Organization-based workspaces.
- Client-owned business organizations.
- Reviewer access to multiple organizations.
- Organization switching.
- Organization-specific financial context.
- Tenant-level data isolation.

## 2. Client and Reviewer Roles

**Client**
- Owns the business workspace.
- Accesses bookkeeping operations.
- Manages authorized organization settings.
- Manages team access where permitted.

**Reviewer**
- Works with assigned organizations.
- Reviews financial information.
- Corrects and revalidates work where authorized.
- Approves work where permitted.

## 3. Document Management

- Financial document workflows.
- Document processing through AI-assisted tasks.
- Structured extraction workflows.
- Secure object storage integration.
- Association of documents with accounting operations.

## 4. Bookkeeping Workspace

- Centralized financial operations.
- Accounting task workflows.
- Period-based financial work.
- Review and validation operations.

## 5. Dynamic Accounting Periods

- Current calendar month recognition.
- Organization-specific accounting periods.
- Open-period selection.
- Historical and future period handling.
- URL-based period selection.
- Synchronized workspace and bookkeeping period context.

## 6. Team and Access Management

- Organization memberships.
- Invitation infrastructure.
- Client and Reviewer relationships.
- Controlled invitation acceptance.
- Backend-enforced membership checks.

## 7. Email Notifications

- Email outbox architecture.
- Resend integration.
- Template-based notifications.
- Delivery tracking.
- Provider idempotency.
- Controlled email worker execution.

---

# User Roles

RELAY uses two primary business membership roles.

| Role | Responsibility |
|---|---|
| Client | Owns and manages the business workspace |
| Reviewer | Performs authorized financial review operations |

Access is further controlled through organization membership and granular permissions.

Platform-level operational administration is separate from business membership roles.

---

# Security and Permissions

RELAY uses backend-enforced security.

Key mechanisms include:

- Supabase authentication.
- JWT/JWKS verification.
- Organization membership validation.
- Role-based access control.
- Permission-based access control.
- Tenant isolation.
- Protected API operations.
- Secure invitation acceptance.
- Environment-based secret management.

### Granular Financial Permissions

| Permission | Purpose |
|---|---|
| `review.correct` | Correct financial or review information |
| `review.revalidate` | Revalidate corrected work |
| `review.approve` | Approve reviewed work |
| `accounting.post` | Perform authorized accounting posting |

These permissions are separate so that access to an organization does not automatically grant every financial operation.

---

# Technology Stack

| Layer | Technology |
|---|---|
| Frontend | React, TypeScript, Vite |
| Backend | Python, FastAPI |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Authentication | Supabase Auth |
| Object Storage | Supabase Storage |
| AI Model Integration | Google Gemini |
| Agent Orchestration | RELAY Supervisor / Planner Architecture |
| Email Provider | Resend |
| Background Processing | Python Workers |
| CI/CD | GitHub Actions |
| Frontend and Backend Hosting | Render |
| Version Control | Git and GitHub |

---

# System Architecture

```text
                      RELAY PLATFORM
                            |
             +--------------+--------------+
             |                             |
         FRONTEND                       BACKEND
       React / Vite                    FastAPI
             |                             |
             |                    Authentication
             |                             |
             |                    Authorization
             |                             |
             |                    Business Logic
             |                             |
             +-----------------------------+
                                           |
                               +-----------+-----------+
                               |           |           |
                            Database    Storage     AI Layer
                          PostgreSQL   Supabase    Gemini
                               |                       |
                               |                 Supervisor
                               |                  / Planner
                               |                       |
                               |                 Agent Execution
                               |                       |
                               |                 Tool Interaction
                               |                       |
                               |                 Result Handling
                               |                       |
                               +-----------+-----------+
                                           |
                                    Worker System
                                           |
                               +-----------+-----------+
                               |                       |
                          Email Worker            Task Worker
                               |                       |
                             Resend              AI Workflows
```

---

# Project Structure

```text
relay-platform/
|
|-- backend/
|   |-- agents/
|   |   `-- supervisor/
|   |
|   |-- api/
|   |   |-- routes/
|   |   `-- stubs/
|   |
|   |-- auth/
|   |
|   |-- db/
|   |   `-- runtime/
|   |
|   |-- integrations/
|   |
|   |-- workers/
|   |
|   `-- ...
|
|-- frontend/
|   |-- src/
|   `-- ...
|
|-- scripts/
|   |-- backup_storage.py
|   |-- restore_storage.py
|   `-- seed_dev.py
|
|-- supabase/
|   `-- migrations/
|
|-- .github/
|   `-- workflows/
|
|-- tests/
|
|-- .env.example
`-- README.md
```

---

# Getting Started

## Prerequisites

- Git
- Python
- Node.js and npm
- PostgreSQL or an accessible PostgreSQL database
- Supabase project
- Google Gemini API key
- Resend account for email functionality

## Clone the Repository

```bash
git clone https://github.com/sanjeeth-malve/relay-platform.git

cd relay-platform
```

## Backend Setup

Create a virtual environment:

```powershell
python -m venv .venv

.\.venv\Scripts\Activate.ps1
```

Install dependencies using the repository's dependency configuration:

```powershell
pip install -r requirements.txt
```

Configure the backend environment using `.env.example`.

Start the backend using the project's configured application entry point.

## Frontend Setup

```bash
cd frontend

npm install

npm run dev
```

Configure frontend variables using `frontend/.env.example`.

---

# Testing and Reliability

RELAY includes automated tests covering:

- Backend logic.
- API functionality.
- Authentication.
- Organization isolation.
- Role and permission enforcement.
- Invitation security.
- Database integration.
- Task claiming and lifecycle management.
- Worker interruption handling.
- Retry and lease behavior.
- Email outbox processing.
- Frontend functionality.
- Frontend builds and type checking.

GitHub Actions runs backend, PostgreSQL integration, and frontend validation workflows.

---

# Deployment

The current infrastructure uses:

- Render for frontend and backend hosting.
- Supabase for database, authentication, and storage.
- GitHub Actions for controlled background worker execution.
- Resend for email delivery.
- Google Gemini for AI-assisted task processing.

The worker architecture is designed around on-demand GitHub Actions execution instead of requiring a continuously running paid worker service.

The AI task worker remains manual-only pending further controlled validation.

---

# Current Project Status

RELAY is actively being developed.

### Implemented Areas

- Supervisor/planner-oriented agent orchestration.
- AI-assisted document and accounting workflows.
- Tool-assisted agent execution infrastructure.
- GST return preparation workflow support.
- Task lifecycle and worker reliability mechanisms.
- Multi-organization workspaces.
- Client and Reviewer roles.
- Granular financial permissions.
- Dynamic accounting-period selection.
- Team and access management infrastructure.
- Secure invitation acceptance infrastructure.
- Email outbox and Resend integration.
- Database and Storage backup/recovery tooling.
- Automated backend, frontend, and PostgreSQL integration tests.

### Recently Verified

- Main-branch CI validation.
- PostgreSQL integration tests.
- Frontend checks and build.
- Production database migrations through Migration 21.
- Controlled production email delivery through GitHub Actions and Resend.

### Further Validation Required

- Complete real-user invitation and acceptance workflow.
- End-to-end Client-to-Reviewer financial workflow.
- Controlled production AI task-worker execution.
- Live Storage backup and recovery verification.
- Additional agent checkpointing and recovery improvements.

---

# Future Development

Planned areas of continued development include:

- More specialized financial agents.
- Improved agent checkpointing.
- Better recovery from interrupted model turns.
- Expanded document-processing capabilities.
- More advanced accounting workflows.
- Stronger end-to-end validation.
- Improved agent observability and execution tracing.
- Expanded human review and approval capabilities.

---

# Core Principles

1. **Agent-first automation** — use AI agents to coordinate real multi-step financial operations.
2. **Tool-assisted execution** — agents interact with application capabilities rather than relying only on conversational responses.
3. **Reliable orchestration** — manage task state, leases, retries, and interruptions.
4. **Human oversight** — preserve human review and authorization for financial decisions.
5. **Secure workspaces** — enforce organization isolation and backend permissions.
6. **Traceable operations** — maintain structured task and workflow state.
7. **Cost-conscious infrastructure** — use controlled background execution without requiring a continuously running paid worker.

---

## RELAY

**From documents to decisions — AI agents coordinating financial work, with humans in control.**
