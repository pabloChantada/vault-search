# Agent orchestration

> How agents split the work on vaultsearch. Milestone status is in `progress.md`. If anything here conflicts with `CLAUDE.md`, `CLAUDE.md` wins.

## Roles

| Role | What it does | Edits code |
|---|---|---|
| **Main session** | Talks to the owner, launches the senior and the independent reviewers, and passes findings between them | No |
| **Senior** | Delivers a milestone: splits it into tasks, does or assigns them, checks each result and reports | Yes |
| **Analyst** | Investigates, compares options and proposes a design | No |
| **Implementer** | Writes the failing test first, then the code | Yes |
| **Reviewer** | Looks for bugs in a change it did not write | No |
| **Verifier** | Runs tests and benchmarks and reports the results as they are | No |

Agents launched by the main session can't launch others here. The senior therefore also implements and verifies, and **the main session launches the reviewer**, which works in its own clone and hasn't written any of the change. The senior's own review doesn't replace it: in B1, the independent one found two ranking regressions that the senior had missed.

## Milestone flow

1. The senior reads `CLAUDE.md`, `architecture.md` and `progress.md`.
2. The analyst proposes a plan. **The owner approves it before any implementation.**
3. The implementer works on a branch, never on `main`.
4. The main session launches the reviewer, and the verifier if there is one, and sends the findings to the senior. If something fails, go back to step 3.
5. The senior updates `progress.md` and sends the owner the table of changes.
6. The owner tries it on the real vault before it is merged.

## Rules

- One implementer at a time on the same files. B1, B2, B3 and B4 all touch `core/store.py` or `core/search.py`, so they run in order.
- Every task states its goal, files, acceptance criteria and what not to touch.
- Tests use `embedder="hash"`. It proves the mechanics, not the quality of the ranking.
- Search must stay close to ~6 ms: run `scripts/bench_search.py` before and after.
- Private notes and labelled queries never go in the repo.

## Skills by role

Already available in the session, nothing to install. If one is missing in another session, follow the flow without it.

| Role | Skills |
|---|---|
| Senior | `superpowers:writing-plans`, `superpowers:subagent-driven-development` |
| Analyst | `superpowers:brainstorming`, `superpowers:systematic-debugging` |
| Implementer | `superpowers:test-driven-development`, `superpowers:using-git-worktrees` |
| Reviewer | `superpowers:requesting-code-review`, `code-review` |
| Verifier | `superpowers:verification-before-completion` |

## Current assignment

| Milestone | Analyst | Implementer | Reviewer | Verifier | Owner |
|---|---|---|---|---|---|
| B1 Japanese | Indexing options for short CJK words | Index, query and highlighting | Spanish/English regressions, schema bump | Tests, search and index benchmarks | Searches in Japanese |
| B2 Renames | — | `indexer.py`, `store.py` | No needless re-embedding | Tests | Renames a note |
| B3 Dates | Done | Core first, then CLI, TUI and MCP | Filters applied before ranking | Tests, filtered search time | Filters by date |
| B4 Links | Evaluation design | Evaluation, link graph, boost | Overfitting to the labelled queries | Ranking metrics | Labels queries |
