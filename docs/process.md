# How this project is built

A coding agent writes most of the code. I specify, decide, review and merge; the agent implements, verifies and reports. The rules and the project's memory live in this repository, so every new agent session starts from the same context.

## From spec to merge

```mermaid
flowchart TD
    spec["Draft the spec<br/>a few lines in docs/specs"]:::agent
    accept["Accept the spec<br/>in chat"]:::me
    build["Build<br/>checks first, then code, make check"]:::agent
    review["Pre-PR review<br/>fresh subagent, ponytail-review"]:::check
    ci["Pull request and CI<br/>same Make targets as local"]:::check
    walk["Walkthrough comment<br/>teach, code PRs only"]:::agent
    merge["Review and squash merge"]:::me
    ask["Stop and ask me<br/>anything outside the spec"]:::me

    spec --> accept --> build --> review --> ci --> walk --> merge
    build -.-> ask
    merge -. next spec .-> spec

    classDef me fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef agent fill:#E1F5EE,stroke:#0F6E56,color:#04342C
    classDef check fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
```

Purple: I decide. Green: the agent works. Grey: automatic checks and the pre-PR review.

## Feedback loops

```mermaid
flowchart TB
    subgraph code["Code loop: seconds"]
        direction LR
        edit["Edit"]:::agent --> check["make check<br/>format, lint, types, tests"]:::check --> fix["Fix first"]:::agent
    end
    subgraph pr["PR loop: minutes"]
        direction LR
        open["Open a PR<br/>one concern"]:::agent --> ci["CI<br/>same Make targets"]:::check --> merge["Merge<br/>only when green"]:::me
    end
    subgraph measure["Measure loop: when a question needs a number"]
        direction LR
        bench["Benchmark<br/>committed script"]:::agent --> vet["Benchmark check<br/>runs, spread, limiter"]:::check --> decide["I decide<br/>and log it"]:::me
    end
    subgraph lesson["Lesson loop: per mistake"]
        direction LR
        found["Mistake found<br/>me, CI or review"]:::check --> pattern["Pattern or one-off?"]:::agent --> guard["Add a guard<br/>type, lint or test"]:::agent
    end
    code ~~~ pr ~~~ measure ~~~ lesson

    classDef me fill:#EEEDFE,stroke:#534AB7,color:#26215C
    classDef agent fill:#E1F5EE,stroke:#0F6E56,color:#04342C
    classDef check fill:#F1EFE8,stroke:#5F5E5A,color:#2C2C2A
```

## What persists between sessions

| File | Answers |
|---|---|
| [`AGENTS.md`](../AGENTS.md) | What are the rules and targets? |
| [`docs/specs/`](specs) | What did I accept, before the code? |
| [`docs/roadmap.md`](roadmap.md) | What does each step deliver? |
| [`docs/decisions.tsv`](decisions.tsv) | What did I decide, and why? |
| [`docs/components.md`](components.md) | Which component per stage, and when to switch? |
| [`docs/architecture.md`](architecture.md) | How do the parts fit? |
| [`docs/benchmarks.md`](benchmarks.md) | What was measured, and how? |
| [`docs/operations.md`](operations.md) | How do I run, configure and inspect it? |
| `retrospective.md` (written at step 7) | What would I simplify, and which rule would have prevented it? |
