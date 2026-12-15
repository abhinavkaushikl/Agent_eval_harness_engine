<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
    <img alt="EvalLoop: watch, classify, plan, grade, statistics, report" src="assets/banner-dark.svg">
  </picture>
</p>

<p align="center">
  <img src="assets/badges/techniques.svg" alt="73 techniques in the registry">
  <img src="assets/badges/python.svg" alt="Python 3.10 plus">
  <img src="assets/badges/deps.svg" alt="standard library only">
  <img src="assets/badges/mypy.svg" alt="mypy strict">
  <img src="assets/badges/tests.svg" alt="1700 plus tests">
</p>

<p align="center"><b>
  <a href="#what-it-does">What it does</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-decides">How it decides</a> ·
  <a href="#what-a-report-looks-like">A report</a> ·
  <a href="#where-the-project-is">Status</a> ·
  <a href="#repository-map">Map</a>
</b></p>

# EvalLoop

An autonomous evaluation harness. It watches what you build, works out the situation,
and picks evaluation techniques from a codified methodology (`knowledge rules/`).

You start a session and work however you normally work, in any editor and with any AI
assistant. EvalLoop observes, picks the evaluations that fit, runs the ones it has enough
evidence for, and says plainly which ones it could not run yet and why.

## What it does

<table>
<tr>
<td width="50%" valign="top">

**📚 A methodology, not a guess**

73 techniques across ten sections (A to J) live as typed records in the registry.
Every threshold is copied verbatim from the source corpus or left `null`. Nothing is
invented. (`evalloop/registry/`)

</td>
<td width="50%" valign="top">

**🚦 Four honest plan states**

Each technique lands as ready, pending (needs more evidence), unavailable (a tool is
missing) or prohibited (a constraint forbids it). Pending always says what is missing.
(`evalloop/plan/`)

</td>
</tr>
<tr>
<td width="50%" valign="top">

**🪜 A grading ladder**

Execution, end-state, deterministic, judge, then human. It prefers the cheapest rung that
can answer the question, and judges are calibrated before they are trusted.
(`evalloop/grade/`, `evalloop/judge/`)

</td>
<td width="50%" valign="top">

**🔒 Zero egress by default**

`check` grades on harvested tests with no outbound model call. One component, the
capability broker, holds credentials, and database connectors are read-only.
(`evalloop/capability/`)

</td>
</tr>
</table>

## Quick start

Requires Python **3.10+** (decision `EL-012`); 3.12 is what the dev venv below uses.

```bash
uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/python -m mypy --strict evalloop/
```

`EVALLOOP_CORPUS` overrides the corpus directory; it defaults to the in-repo `knowledge rules/`.

Then point it at a repository:

```bash
# one shot: evaluate a path and write summary.md
python -m evalloop check path/to/repo --store .evalloop

# watch a repo, re-evaluate on every change, serve a live dashboard on port 7420
python -m evalloop start path/to/repo

# see which databases and vector stores a repo talks to (nothing is opened)
python -m evalloop connect path/to/repo
```

`check` exits **0** when clean, **1** when it found a problem, and **2** when nothing could be
decided. The third outcome is deliberate: "could not tell" is never reported as "fine".
`start --bot` also opens an optional on-screen helper (`pip install -e ".[pet]"`, needs Qt).

## How it decides

```
capture ──► coherence ──► classify ──► plan ──► oracles
                                                   │
report ◄── memory ◄── statistics ◄── grade ◄───────┘
```

- **capture:** a stat-and-hash poller, git state and AI-assistant transcripts.
- **coherence:** is this change complete enough to judge, or still mid-edit?
- **classify:** heuristics first; a model is called only when they are unclear.
- **oracles:** harvest the repo's existing tests first; author new ones only as low confidence.
- **statistics and memory:** Wilson, noise floor and McNemar; results land in JSONL and SQLite.

The planner is a pure function that runs nothing. Given the situations the classifier found,
it resolves a plan in a fixed order:

1. Match records whose trigger situations intersect the input.
2. Apply constraint records; anything they forbid moves to `prohibited` with the reason.
3. Check capability; a missing tool moves a technique to `unavailable`.
4. Check readiness; unmet evidence moves it to `pending` ("needs 25, have 8").
5. Apply conflicts, so a higher rung suppresses a lower one that judges the same property.
6. Resolve companion checks, so a ready technique always travels with the checks it needs.
7. Order deterministically: graders by rung, then everything else by type, then by id.

<details>
<summary><b>The registry, by the numbers</b></summary>

| Section | Techniques | Covers |
|---|---|---|
| A | 7 | choosing how to grade |
| B | 7 | comparing two things |
| C | 6 | deciding whether a result is real |
| D | 6 | rare events |
| E | 8 | when a number looks wrong |
| F | 9 | trusting your grader |
| G | 8 | RAG systems |
| H | 8 | agents |
| I | 9 | production |
| J | 5 | choosing a model |

By type: 23 procedures, 16 metrics, 14 statistics, 10 diagnostics, 7 graders and
3 constraints. Counts come from loading `evalloop/registry/records/`.

</details>

## What a report looks like

Reports are plain markdown. This is a real one, trimmed, from
[`examples/testcases-running/test1`](examples/testcases-running/test1/.evalloop/summary.md):

```
## 2. What was evaluated and how

READY        A1_execution_based · C1_wilson_ci
PENDING      (none)
UNAVAILABLE  (none)
PROHIBITED   (none)

## 3. Findings

A1_execution_based
- 83.3% [43.6, 97.0]  n=6 · failed 1: wrong_result 1 · inconclusive 0 · [HIGH oracle]
```

Five of six passed, and the interval is wide because six runs cannot support more. Every
proportion carries a Wilson interval, and each check fires only when there is enough data to
be honest.

## Where the project is

The original status line in this README read:

> **Current phase:** Milestone 0, "The Brain" (technique registry + planner only).

The tree has moved well past that. The registry and planner are the core, and the repository
also contains graders, a sandbox, a stats module, a judge with calibration, connectors, an MCP
client, a metric and episodic memory layer, and a session tool with a dashboard. Be aware of
two things the project's own gate packets say about it:

- **Gate 0 has not been signed off**, and much of the later work was built ahead of it
  ([`GATE1-REVIEW-PACKET.md`](docs/gates/GATE1-REVIEW-PACKET.md)).
- **Gate 1 ran as a re-run of an existing test**, not as a test authored from a bare function
  signature. The packet states this in its first paragraph.

Progress and the task list live in [`docs/planning/`](docs/planning/).

## Repository map

```
evalloop/
  vocab/        the Situation and Tool enums (the matching vocabulary)
  registry/     TechniqueRecord schema, loader, integrity checks, records/ A to J
  plan/         readiness, capability, conflict and companion rules, the planner
  classify/     heuristics that label what is being built
  grade/        execution, end-state, deterministic, SQL, RAG, trajectory graders; sandbox; oracles
  judge/        LLM judge, calibration, position-swap check, summarization
  stats/        Wilson, bootstrap, McNemar, noise floor, power, diagnostics
  capability/   the capability broker, consent store, LLM router
  connect/      discovery and read-only connectors (SQLite, SQL CLI, Qdrant, files, MCP)
  mcp/          MCP client and facade
  memory/       metric store, episodic store, cases, journey ledger, canary
  session/      poller, git state, coherence, event bus, dashboard, orchestrator
  report/       summary.md rendering
knowledge rules/   the read-only methodology corpus (master lookup + ten deep dives)
decisions/         EL-001 to EL-018 decision records
docs/              architecture, planning, tickets, gate packets, per-ticket reports
tests/             72 test files, plus 20 hand-written planner fixtures
examples/          sample repos and real run output
```

Start with [`docs/architecture/AGENT.md`](docs/architecture/AGENT.md) for how the agent behaves,
[`docs/architecture/ARCHITECTURE.md`](docs/architecture/ARCHITECTURE.md) for the system design, and
[`docs/architecture/USER_EXPERIENCE.md`](docs/architecture/USER_EXPERIENCE.md) for what a developer sees.
[`CLAUDE.md`](CLAUDE.md) holds the project's hard constraints: standard library only in shipped code,
type hints everywhere with `mypy --strict` clean, and no invented numbers.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/footer-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/footer-light.svg">
    <img alt="" src="assets/footer-dark.svg">
  </picture>
</p>
