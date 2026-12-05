**Why:** <one sentence: the problem, and what is possible after this PR>

<one or two Mermaid diagrams, chosen by what changed, with new elements highlighted:
 types or contracts: class diagram; database tables: ER diagram;
 a flow across components or outside systems: sequence diagram; stage order: flowchart;
 small internal logic: a few lines of pseudocode instead.
 If the PR changes a lasting diagram in docs/architecture.md, link to it>

### In and out
<code PRs only: one row per entry point the PR adds or changes, at most five>

| Component | In | Out | Side effects | When it fails |
|---|---|---|---|---|
| <function or class> | <what it takes> | <what it returns or stores> | <database writes, network calls, none> | <error raised, retry, or rollback> |

### Risk
- **Impact:** <small, medium or large>: <why>
- **Rollback:** <easy or hard>: <why>
- **Detection:** <which test or check catches a regression, or "manual only">
- **Cost:** <lines added, new tables, new dependencies, new settings>
- **Review focus:** <1–3 places worth a human look, with file and function>

### Verified
- <command>: <result>

### Review
<pre-PR review verdict, then one line per finding and what was done>

### Decisions and left out
- <decision rows added, and what is deliberately not in this PR>

<details>
<summary>Agent notes</summary>

<full evidence: tables, reproduction steps, details>

</details>
