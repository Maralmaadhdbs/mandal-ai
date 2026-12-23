# No-code AI agent platform: system design

**Goal.** A business user, for example a claims manager, builds a useful and safe AI agent without writing code. IT keeps control over data, connections and cost.

**Assumptions.** One company with many departments, designed so that several companies (tenants) can share it. Hundreds of agents, thousands of users. Personal and financial data is present. Some systems are on premises.

**Main idea.** Users never build *code*; they fill in a versioned **agent definition**: instructions, knowledge, tools, permissions, limits. One shared runtime executes every definition. Security therefore sits in the runtime and cannot be switched off by the person building the agent.

## 1. Architecture

```mermaid
flowchart TB
    subgraph People
        B["Builder"]
        E["End user"]
        A["Admin / Security"]
    end
    subgraph Channels
        CH["Web chat, Teams, Slack,<br/>e-mail, API, schedule"]
    end
    subgraph Control["Control plane: build and govern"]
        ST["Studio<br/>templates, builder, test chat"]
        REG[("Agent registry<br/>versions")]
        EV["Evaluation"]
        AP["Approval and release"]
        POL["Policy rules<br/>RBAC + attributes"]
        ADM["Admin console<br/>connectors, budgets, audit"]
    end
    subgraph Data["Data plane: run"]
        GW["API gateway<br/>SSO, rate limits"]
        RT["Agent runtime<br/>stateless workers"]
        PD["Policy check<br/>local copy of the rules"]
        GR["Guardrails<br/>input, output, PII"]
        MG["Model gateway<br/>routing, quota, fallback"]
        KS["Knowledge service<br/>permission-aware search"]
        TG["Tool gateway"]
        HA["Human approval inbox"]
    end
    subgraph Connect["Connections"]
        CN["Connector workers<br/>isolated, egress allowlist"]
        V["Secrets vault"]
        OP["On-premises relay<br/>outbound only"]
    end
    EXT["CRM, core system, databases,<br/>Drive, SharePoint, e-mail, MCP servers"]
    LLM["Model providers<br/>or private models"]
    OBS[("Audit log, traces, cost")]

    B --> ST -->|"draft"| REG
    ST -->|"test chat,<br/>writes simulated"| RT
    ST --> EV --> AP -->|"published version"| REG
    A --> ADM --> POL
    E --> CH --> GW --> RT
    REG --> RT
    RT --> GR --> MG --> LLM
    RT --> KS
    RT --> TG
    POL -->|"signed rule updates"| PD
    RT -->|"may this user use it?"| PD
    TG -->|"every call"| PD
    KS -->|"every search"| PD
    TG --> HA
    TG --> CN
    V --> CN
    CN --> EXT
    CN --> OP --> EXT
    RT --> OBS
    TG --> OBS
    ADM --> OBS
```

The **control plane** (building, approving) and the **data plane** (running) are deployed and scaled separately. Rules are written in the control plane, but every check runs in the data plane against a signed local copy. So:

- **Control plane down:** published agents keep working with the last rules they received. If that copy is older than 15 minutes, actions that change data wait until it is fresh again.
- **Policy check down:** the call is refused. No agent ever runs unchecked.
- **Drafts and published versions** share one registry, but end users only ever get a published version, and only the approval step can publish.

| Component | Responsibility | Example technology |
|---|---|---|
| Studio | Builder screens, test chat | React |
| Agent registry | Definitions, immutable versions | PostgreSQL |
| Agent runtime | Conversation loop, tool calls, limits | Containers on Kubernetes |
| Durable workflow | Waiting for approvals, retries, schedules | Temporal |
| Knowledge service | Ingest, search, source permissions | PostgreSQL + pgvector or OpenSearch, object storage |
| Tool gateway + connectors | One checked path to outside systems | Containers, MCP |
| Policy rules and check | Rules managed centrally, allow or deny decided next to the runtime | OPA (signed bundles) or Cedar |
| Identity, secrets | SSO, credentials | Entra ID / Keycloak, Vault / KMS |
| Observability | Traces, audit, cost | OpenTelemetry, ClickHouse, write-once storage |

## 2. How a non-coder builds an agent

```mermaid
flowchart LR
    D["1 Describe<br/>the job in own words"] --> F["2 Review draft<br/>proposed setup"] --> K["3 Add knowledge<br/>files, folders, sites"] --> T["4 Switch on tools<br/>from approved list"] --> R["5 Set limits<br/>when to ask a person"] --> Q["6 Test<br/>chat + example questions"] --> P["7 Request publishing"]
    Q -->|"fix"| F
```

1. **Describe.** "Answer staff questions about leave policy and create a leave request." The platform proposes a draft, or the user starts from a template.
2. **Configure in plain language.** Tools are shown as actions ("Create a leave request"), not endpoints. Each shows what it can read or change.
3. **Set limits.** The builder chooses a monthly budget up to the workspace limit, and may add points where a person must confirm. Confirmations that policy requires cannot be removed.
4. **Test.** The test chat shows which source and tool each answer used, in readable steps. Tools that change data run in simulation.
5. **Example questions become the test suite.** The builder marks answers good or bad. Later versions must pass the same examples.
6. **Publish.** Low-risk agents go live after automatic checks. Others go to a publishing approver, who sees what changed since the last version.

For fixed processes there is a **visual flow** (trigger, condition, agent step, approval, action). Use a flow when the order is known, and an agent when it must be decided from the conversation. A flow can contain an agent step.

**Agent definition** (stored for the user, never shown as code):

```yaml
name: Leave assistant
version: 7
owner: hr-department
risk: medium              # calculated from data and tools, not chosen by the builder
instructions: "..."
knowledge: [hr-policies]
tools:
  - {action: hr.leave.read,   identity: end_user}
  - {action: hr.leave.create, identity: end_user, approval: line_manager}
limits: {max_steps: 12, max_cost_per_run_usd: 0.30, monthly_budget_usd: 200}
audience: [all-staff]
tests: leave-examples
```

## 3. What happens at run time

```mermaid
sequenceDiagram
    actor U as End user
    participant R as Runtime
    participant K as Knowledge
    participant M as Model gateway
    participant T as Tool gateway
    participant P as Policy
    participant H as Action approver (line manager)
    participant S as HR system
    U->>R: "Book Friday off for me"
    R->>P: May this user use this agent?
    P-->>R: Yes
    R->>K: Search as this user
    K-->>R: Only passages the user may read
    R->>M: Instructions + passages + allowed tools
    M-->>R: Proposes hr.leave.create(Friday)
    R->>T: Call with user identity
    T->>P: User, agent, action, data, amount?
    P-->>T: Allowed, approval needed
    T->>H: Shows the exact action
    H-->>T: Approve
    T->>P: Still allowed?
    P-->>T: Yes
    T->>S: Create request (idempotency key)
    S-->>T: Done
    T-->>R: Result, sensitive fields masked
    R-->>U: "Requested. Your manager approved it."
```

The model only **proposes** an action. Ordinary code decides whether it runs. Rights are checked at every call and again after an approval, so someone who loses access while a request waits cannot complete it. The runtime stops an agent that exceeds its step, time or cost limit.

## 4. Connectors

| Type | For | Who sets it up |
|---|---|---|
| Ready-made | Google Workspace, Microsoft 365, Slack, Jira, Salesforce, SQL databases | Admin enables, user signs in |
| MCP server | Any system that offers the open MCP standard | Admin registers and pins the tool list |
| OpenAPI import | Internal REST services | Admin imports, selects operations, writes plain names |
| Events and schedules | Webhook, new e-mail, "every morning" | Builder |
| On-premises relay | Core systems behind the firewall | IT installs; it only connects outward |

Every connector follows one contract: typed inputs and outputs, `read` / `write` / `irreversible` label, data class, sign-in method, rate limit, retry rule, health check. The rest of the platform therefore treats all systems alike.

- **Three identities.** *End-user identity* (OAuth on behalf of the user) is the default, so an agent cannot see more than the person asking. A *service account* is for scheduled jobs, is approved by an org admin after a security review, and has the narrowest scope. A *public visitor* is someone on a website who has not signed in: the agent then sees only knowledge classified Public, may use only read tools marked as public, and has strict rate limits. To see anything about their own contract, the visitor must sign in first.
- **Credentials** stay in the vault and are added by the connector worker. The model, the builder and the logs never see them.
- **Reliability.** Timeouts, retries with backoff for safe calls, idempotency keys for writes, a circuit breaker per system, a queue for slow systems.
- **Change control.** Connectors are versioned. A changed external tool description is disabled until reviewed, because the description itself can carry an attack.

## 5. RBAC

Roles are given **within a scope**: organisation, then workspace (department), then agent. Groups come from the company directory through SSO and SCIM, so leaving the company removes access.

| Permission | Org admin | Security / auditor | Workspace admin | Builder | Publishing approver | End user |
|---|:--:|:--:|:--:|:--:|:--:|:--:|
| Manage users, roles, workspaces | ✓ | – | own workspace | – | – | – |
| Register connectors | ✓ | review | – | – | – | – |
| Allow a connector in a workspace | ✓ | – | ✓ | – | – | – |
| Create, edit, test agents | – | – | ✓ | own or shared | – | – |
| Add knowledge | – | – | ✓ | data they can read | – | – |
| Approve publishing | – | high risk | – | – | ✓ not own work | – |
| Use a published agent | if in audience | if in audience | if in audience | if in audience | if in audience | if in audience |
| Read conversations | – | with reason, logged | – | test chats | – | own |
| Approve a service account | ✓ | review | – | – | – | – |
| Set budgets | ✓ | – | within organisation limit | own agents, within workspace limit | – | – |
| Read audit log | ✓ | ✓ | own workspace | – | – | – |
| Emergency stop | ✓ | ✓ | own workspace | own agents | – | – |

Three parties are deliberately not columns in this table:

- **Action approver.** Confirms one concrete action while an agent runs, for example a line manager for leave or a finance officer for a refund. The rule on the tool names this person from the company directory. It gives no right to see or change the agent, and nobody confirms their own request.
- **Public visitor.** Has no account and no role. Gets only agents published to the public, Public knowledge and read tools marked as public.
- **Platform operator.** Runs the service for all tenants: health, versions, capacity. Has no access to a tenant's content. Support access needs the tenant's consent, is limited in time and is written to that tenant's audit log.

RBAC alone cannot answer "may this agent, for this person, refund this amount?". Each call is therefore the **intersection** of four things, denied unless all agree:

```mermaid
flowchart LR
    U["What the user may do"] --> X{"All four<br/>allow it?"}
    A["What the agent was given"] --> X
    C["What the connector scope permits"] --> X
    P["Policy: data class, amount,<br/>time, place"] --> X
    X -->|"yes"| OK["Run, or ask for approval"]
    X -->|"no"| NO["Deny and log"]
```

**Separation of duties.** Nobody approves their own agent. Admins manage the platform but do not automatically see conversations. When one agent calls another, the original user's identity travels along, and rights can only shrink.

**Risk level is calculated** from data, tools and audience. If an agent calls other agents, it takes the risk of the whole chain, so a risky agent cannot be split into harmless-looking parts:

| Risk | Example | Release rule |
|---|---|---|
| Low | Public or internal data, read only | Automatic checks |
| Medium | Personal data, reversible writes, or an audience outside the company | One approver |
| High | Payments, irreversible actions, messages the agent sends to customers on its own initiative | Approver + security, and a person confirms each action |

Answering a website visitor from Public knowledge is medium risk: an approver releases the agent, and replies then go out without a person confirming each one.

## 6. Data security

| Threat | Control |
|---|---|
| **Prompt injection** in a document, e-mail or web page | External text is marked as data. Tools are limited to the agent's list and checked outside the model. After an agent reads untrusted content, sending data out or changing data needs confirmation |
| **Data leak through search** | Source permissions are copied with each document and applied *before* search, then rechecked. Permission changes sync within minutes, and the recheck asks the source itself for Confidential and Restricted documents, so a revoked right does not leak during the delay. Deleting a source deletes its index |
| **Data leak to a model provider** | Model gateway is the only exit. Policy by data class: mask personal data, use only providers with a no-training contract, or keep restricted data on a private model |
| **Data leak through a tool** | Connector workers reach only listed addresses. Outgoing content is scanned for sensitive data |
| **Another tenant's data** | Tenant ID from the signed token, row-level security, separate index and encryption key per tenant. Dedicated deployment as an option |
| **Stolen credentials** | Vault, short-lived tokens, rotation, no secrets in prompts or logs |
| **Insider misuse** | Separation of duties, reasoned access, write-once audit log |
| **Runaway agent** | Step, time and money limits, anomaly alerts, emergency stop per agent, connector or tenant |

- **Classification:** Public, Internal, Confidential, Restricted. An agent takes the highest class of anything it uses, which sets its models, channels and approval.
- **Encryption:** TLS in transit, mutual TLS between services, AES-256 at rest, customer-managed keys as an option.
- **Retention:** set per workspace. Deletion covers conversations, files, indexes and traces, and expires from backups on schedule. The audit log cannot be edited, so it holds no message text: it refers to people by an internal ID. Deleting a person destroys the key that links this ID to them. The log stays complete and no longer identifies anyone, except where the law requires the link to be kept for a set time.
- **Residency and law:** choose the storage region and allowed model regions per tenant. Review against Mongolia's Personal Data Protection Law and sector rules with legal counsel before launch.
- **Audit record:** who, on whose behalf, agent version, action, policy decision, approver, result, cost. Sensitive content is masked or referenced.

No filter reliably detects every prompt injection. The design assumes the model can be fooled and limits what a fooled model can do.

## 7. Data model

```mermaid
erDiagram
    TENANT ||--o{ WORKSPACE : has
    WORKSPACE ||--o{ AGENT : owns
    AGENT ||--o{ AGENT_VERSION : "has immutable"
    AGENT_VERSION }o--o{ KNOWLEDGE_SOURCE : uses
    AGENT_VERSION }o--o{ TOOL : "is granted"
    CONNECTOR ||--o{ TOOL : offers
    CONNECTOR ||--o{ CONNECTION : "is signed in through"
    PRINCIPAL ||--o{ ROLE_BINDING : receives
    ROLE_BINDING }o--|| WORKSPACE : "scoped to"
    AGENT_VERSION ||--o{ RUN : executes
    RUN ||--o{ RUN_STEP : records
    RUN_STEP ||--o| APPROVAL : "may need"
    AGENT ||--o{ TEST_SET : "checked by"
```

`CONNECTION` stores a reference to the vault, never the secret. A `ROLE_BINDING` can also point to the whole tenant or to a single agent; the diagram shows the usual case.

## 8. Quality, operations and cost

- **Before release:** the example questions run automatically, plus shared safety tests (injection, forbidden data). A worse result blocks publishing.
- **Release:** a new version goes to a small share of users first. Rollback means pointing back to the previous version.
- **After release:** success rate, thumbs down, hand-overs to people, response time, cost per solved task. Bad conversations can be added to the tests with one click, after masking.
- **Scaling:** workers hold no state, so they scale on queue length. Chat and scheduled work use separate queues so that a night job cannot slow a conversation.
- **Speed:** streaming, prompt caching, parallel reads, a smaller model for simple steps chosen by measured quality.
- **Availability:** several zones, a fallback model where policy permits, and clear messages when a connected system is down.
- **Cost:** budgets per tenant, workspace and agent, with a warning at 80% and a stop at 100%.

## 9. Main decisions

| Decision | Alternative | Trade-off |
|---|---|---|
| Definition + shared runtime | Generate code per agent | Less freedom, but every agent gets the same security and upgrades |
| Agent and visual flow together | Only one of them | More to build, but fixed processes stay predictable |
| End-user identity by default | Shared service account | Users must sign in once, but no agent becomes a back door |
| Policy outside the model | Rules in the prompt | An extra check per call, but it cannot be talked around |
| MCP and OpenAPI | Own plugin format | Depends on outside standards, but reuses existing connectors |
| Logical tenant isolation, dedicated as option | Always dedicated | Cheaper; strict customers pay for separation |

## 10. Delivery order

1. **Pilot, one department.** Studio with templates, knowledge search, read-only connectors, SSO, RBAC, audit, budgets.
2. **Actions.** Write tools, approval inbox, evaluation before release, on-premises relay.
3. **Scale.** Visual flows, more connectors, more tenants, private models, agent catalogue.

Security foundations (identity, policy, audit, vault) come first because adding them later means rebuilding every connector.

**How we know it works:** share of published agents built without IT help, time from idea to published agent, weekly active agents, solved-task rate, and zero unauthorised data access in tests.
