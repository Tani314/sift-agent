# sift-agent design

## Problem

During an incident, the first half hour goes on reading logs: guess a query,
read the output, refine, repeat. The questions are usually in plain language
("why did checkout latency spike around 14:05?"), while the tools want exact
queries. sift-agent puts an LLM in that loop. It turns the question into
[Sift](https://github.com/Tani314/sift) queries, reads the results, decides
what to look at next, and returns a structured answer. Every claim in that
answer has to point at real log lines.

## Goals

1. **Answer with evidence.** The output is a likely root cause, the exact log
   lines that support it (file and line number), a confidence, and next steps.
2. **Evidence is checked, not trusted.** Every cited line is checked against
   the actual log files before the answer is returned. A citation that does
   not exist is reported as hallucinated evidence.
3. **Safe by construction.** Read-only. Logs can only be read from an
   allowlist of directories. Sift runs as a subprocess with an argument list,
   never through a shell.
4. **Bounded.** Every run has a maximum step count and a token/cost budget.
   When a run hits a limit, it ends with an explicit, structured result
   instead of silently stopping.
5. **Measured.** Accuracy is measured on synthetic incidents with known
   ground truth, over repeated trials, because the same question can get
   different answers from one run to the next.
6. **Reusable tools.** The same Sift tools are exposed over MCP, so Claude
   Code or Claude Desktop can use them directly.

## Non-goals

- **Remediation.** The agent never restarts, rolls back or changes anything.
  It suggests next steps for a human to take.
- **Live tailing.** Sift's `--follow` is not exposed. The agent investigates
  files that already exist, which keeps every tool call finite.
- **Log ingestion or storage.** No database or index. Sift streams the files
  where they are.
- **Formats Sift does not read.** JSON and logfmt only, as in Sift itself.
- **Production observability stacks.** No Loki/Elasticsearch/Datadog
  connectors. The design leaves room for them, but they are out of scope.

## Architecture

```mermaid
flowchart LR
    U[User question] --> A[Agent loop]
    A <-->|messages, tool calls| M[Claude API]
    A -->|tool call| G[Guardrails<br/>schema, allowlist, limits]
    G --> T[Tool layer<br/>Python wrappers]
    T -->|argv, no shell| S[(sift binary)]
    S --> L[(log files)]
    A --> V[Evidence verifier]
    V --> L
    V --> R[Structured answer]
    A -.-> O[Step logs + cost report]

    C[Claude Code / Desktop] -->|MCP| MS[MCP server]
    MS --> G

    E[Eval harness] --> A
    D[Synthetic generator] -->|logs + ground truth| E
```

| Component | Responsibility | Day |
|---|---|---|
| Synthetic generator | Seeded logs with planted incidents and ground truth | 1 |
| Tool layer | Typed wrappers around `sift`: validation, timeouts, truncation, error types | 2 |
| Agent loop | Anthropic SDK tool-use loop, step and cost budgets, structured final answer | 3 |
| Guardrails | Read-only, directory allowlist, no shell, evidence verification | 3 |
| MCP server | The same tools over the Model Context Protocol | 4 |
| Eval harness | Scenarios x N trials: pass rate, evidence validity, steps, latency, cost | 5 |
| Observability | Run IDs, structured step logs, retries with backoff, cost report | 6 |

## What Sift gives us (verified by running it, Day 1)

These facts come from Sift's README and from running `sift --help` and test
queries against sample files. They shape the tool layer.

- **Exit codes follow grep:** `0` matched, `1` nothing matched, `2` bad query
  or unreadable input. The tool layer can tell "no matches" from "failure"
  without parsing stderr.
- **`--json --meta`** prints one JSON object per match with `_source` (the
  file) and `_line` (the line number where the record starts). That is what
  makes exact `file:line` citations possible.
- **Stack traces** (lines no parser understood) attach to the record above
  them and come back in `_continuation`. The next record's `_line` still
  counts those lines.
- **Summaries:** `--count FIELD[,FIELD]` with `--top N`, and `--stats FIELD`
  (min/p50/p90/p95/p99/max/mean). These are cheap ways to get an overview
  without pulling thousands of lines into the model's context.
- **Time filters:** `--since` / `--until` take absolute times or durations.
  Timestamps compare as times, not text.
- **Things to handle in the tool layer:**
  - In JSON output, numeric field values come back as strings (`"status":"500"`).
  - `--fields` is ignored when combined with `--json`.
  - There is no `--version` flag; the tool layer cannot ask Sift its version.
  - `-f/--follow` never terminates on its own and must not be exposed.

## Synthetic data (Day 1)

`uv run sift-agent-gen` writes one directory per scenario under
`data/generated/`. Each one has four service logs and a `ground_truth.json`.

**The simulated system:** `gateway -> checkout -> inventory (Postgres pool)`
and `checkout -> payments -> bankapi (external)`. Each service writes its own
format. `gateway` and `payments` write JSON (gateway uses nested `http.*`
fields); `checkout` and `inventory` write logfmt. Durations mix `ms` and `s`
units on purpose, so a correct query has to compare them by value, as Sift
does.

**How incidents are planted:** an incident changes the conditions the
simulation runs under (latency, error rates, pool saturation, retry policy).
It also adds the handful of events a real incident leaves behind, such as a
deploy line or a batch job starting. The symptoms then come out of normal
request handling. There is no single "the answer is here" line, and every
scenario includes background noise (404s, declined cards, slow queries) plus
at least one deliberate red herring.

| Incident | What happens | Red herring |
|---|---|---|
| `slow_dependency` | bankapi latency rises to 1.5–4.5s with some timeouts | TLS cert expiry warning |
| `bad_deploy` | checkout 2.14.0 throws `KeyError` on ~30% of orders until rollback | harmless payments deploy earlier |
| `pool_exhaustion` | a batch job holds the inventory DB pool; requests wait and time out | feature-flag refresh failure |
| `retry_storm` | 20s bankapi blip; checkout retries 5x with no backoff; payments queue overflows for 10 min | slow queries just before |

**Ground truth** per scenario:

- `root_cause`: category, service, a one-sentence summary, and keywords a
  correct answer should mention.
- `key_evidence`: for each signal of the incident, the first line that shows
  it, with file, line, timestamp and exact text.
- `evidence_lines`: every planted line by signal, so a citation of the 40th
  slow charge counts as valid evidence too.
- `red_herrings`: where the decoys are, to check whether the agent was fooled.
- `incident_window`, `seed`, generator version, and per-file line counts.

**Reproducibility:** generation is fully determined by the seed. Tests check
that the same seed gives byte-identical output. A separate test runs the real
`sift` binary and checks that every key-evidence line number matches Sift's
`_line`.

## Decisions log

| Decision | Choice | Why | Alternative considered |
|---|---|---|---|
| Python tooling | uv | Lockfile for reproducible installs; one tool for venv, deps and running | pip + venv: no new tool, but no lockfile |
| Synthetic log format | Mixed per service | Realistic; exercises Sift's per-file format detection and cross-format search | All JSON or all logfmt: simpler, but tests only one parser path |
| Ground-truth detail | Cause + exact key lines | Lets evals score "right cause" and "cited the real evidence" separately | Cause label only: simpler, but evidence relevance cannot be scored |
| Generated data in git | No, regenerated from seeds | Output is deterministic; avoids ~2 MB per scenario in the repo | Commit fixtures: stable even if the generator changes |

## Open decisions (to be made on the day they come up)

- **Tool granularity (Day 2):** one general `sift_query` tool vs several
  narrow tools (`search`, `count`, `stats`) vs both.
- **Output truncation (Day 2):** how much to return to the model, and how to
  signal what was cut.
- **Model and budgets (Day 3):** default model, step limit, token/cost limits.
- **Hallucinated-evidence check (Day 3):** exact line match vs normalized
  match vs line-number-only.
- **Eval scoring (Day 5):** keyword match vs LLM judge vs structured
  category field; what counts as a pass.
