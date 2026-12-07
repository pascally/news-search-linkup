# 007 Simplification and handoff

Status: accepted

## Goal

Make the measured system easier to run and maintain. Explain what the project leaves out, why, and when its current design would need to change.

## Decisions for approval

Bring findings, two or three options and a recommendation for each decision. Wait for the user's choice before acting on it. Record the choice and its evidence in `docs/decisions.tsv`.

| Decision | Findings and options to bring |
|---|---|
| Each audit fix | Run `ponytail-audit`. Show the problem, the lines a fix could save and the rule that could have prevented it. Compare keeping the code with the smallest fix. Decide separately whether to share the URL check used by RSS and canonical URL selection. |
| Trace sampling | Use step 6's CPU, memory, export and disk figures. Compare keeping every trace with sampling, including what happens to links between job traces. |
| `bench_search_modes.py` | Check whether `news bench` can repeat the vector comparison. Compare keeping the script, folding its checks into the runner, or removing it if the runner covers them. |
| `bench_search_ramp.py` | Check whether `news bench` can repeat the cold ramp with ingestion running. Compare keeping the script, folding its checks into the runner, or removing it if the runner covers them. |
| Scaling notes | Use step 6 to review "Switch when" in `docs/components.md`. Compare the current setup, more indexing capacity and a replica for search reads. Say which measured limit would justify each change. |
| Search overload and timing | Use the ramp to weigh the current counter against queueing, adaptive limits or per-client limits. Bring a separate choice about running word search during embedding only if embedding dominates search time. |

Record the audit findings in `docs/retrospective.md`. Keep a way to repeat both benchmarks. Fix the causes of the intermittent checks for partial Grafana traces, replay deadlines and worker startup recovery. Repeat the checks with the same assertions and deadlines.

## Explain the system

- Trim the README, architecture, runbook, `docs/components.md` and `docs/benchmarks.md` to the current system. Keep the measurements and methods that explain today's results. Add this rule to `AGENTS.md`. Docs describe the current system. History lives in PRs and `docs/decisions.tsv`.
- Keep the README under 400 words and give each deferred item one line with its reason. Include recent-only retention, recrawling and smarter overload handling. Explain how the 256-token limit can miss later details, and note longer input windows and passage vectors as options.
- Extend `docs/process.md` with the user's draft. Add a short section linking directly to the PR review comments and decision rows where the user changed the plan or scope.
- Fix the Mermaid diagrams that fail to render on GitHub. Verify the repaired diagrams in GitHub's rendered view.

## PR size

Use one PR from current `main`, as approved after counting the cleanup. Put code, checks and runbook changes in the first commit and the final docs in the second. Most of the large diff removes obsolete prose, duplicate diagrams and the old ramp script.

## Out of scope

This step covers cleanup and documentation. New search features, scaling infrastructure and changes to the measured targets belong in future work.

## Checks

| Command or review | Expected result |
|---|---|
| `make check`, `make check-integration` and `make check-stack` | Offline tests, integration tests and Compose checks pass. The previously intermittent checks pass on repeat. |
| `news bench` and `news eval` | Verify changed benchmark paths against the saved corpus. The 100k known-item check still finds at least 17 of 20 articles. |
| Read the README and runbook from a fresh clone and preview the docs on GitHub | The commands and links work, including links to review comments and decision rows. The scaling notes cite measured results. Mermaid diagrams render. |
