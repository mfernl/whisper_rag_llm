# 0005 — Every change reaches `main` through a pull request

- Status: Accepted
- Date: 2026-12-14
- Constitution: v3.4.0 → v4.0.0 (MAJOR: section 4 drops direct commits to `main`; section 3 leaves benchmarks out of the Definition of Done; section 1 records `httpx2`, ADR 0006)
- Changes: spec 004 Q7, R2 (AC-2.1, AC-2.2, AC-2.3), R6; ADR 0001 (its last open exception)

## Context
- ADR 0001 introduced one issue, branch and pull request per spec, gated by CI. Constitution v3.2.0 section 4 kept one exception: *"Trivial changes that belong to no spec (typos, docs wording) may be committed directly to `main`; CI still runs on the push."*
- Spec 004 adds a ruleset on `main` (T12). Q7 chose its options: require the CI status check, block force pushes and deletion, no required reviews, **no bypass list**.
- A required status check also rejects a direct push to `main`: the pushed commit must already have passed the check on another branch ([GitHub Docs: Available rules for rulesets, "Require status checks to pass before merging"](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets#require-status-checks-to-pass-before-merging)). With no bypass list, this holds for the owner too. So the exception in section 4 can no longer be followed: the rule and the repository would disagree.
- Spec 004 R6 also marks the load tests and benchmarks (`@pytest.mark.benchmark`) and leaves them out of the default run (`pytest.ini`). Constitution section 3 says a task is done when "the whole suite" is green, which could be read as including them.

## Decision
1. **Every change reaches `main` through a pull request**, trivial ones included. A change that belongs to no spec gets its own short branch (e.g. `docs-fix-typo`) and a pull request; it needs no issue or spec. The section 4 exception is removed.
2. **The ruleset enforces it** for every user, the owner included (no bypass list, spec 004 Q7): CI must be green, force pushes and deleting `main` are blocked.
3. **Benchmarks are outside the Definition of Done.** "The whole suite" in section 3 means the default run (`python -m pytest`, which excludes the `benchmark` marker). Benchmarks are run by hand with `-m benchmark` when a change may affect speed or memory (e.g. a new model), and their results are recorded where they are used, not as a gate.

Reasons:
- **One rule with no judgment call.** "Trivial" is decided by whoever is pushing, usually in a hurry; a typo fix can still break a YAML file or a link that CI checks (Claude's judgment).
- **A bypass also skips the check by accident.** Rulesets allow a bypass list, but a bypass applies to every push by that user, not only to the ones meant to be trivial.
- **GitHub flow sends everything through a pull request** ([GitHub flow](https://docs.github.com/en/get-started/using-github/github-flow)): the branch is where a change is tested before `main` sees it.
- **Benchmarks don't make a good gate.** Their timings depend on the machine and the runner's load, and they take about 14 minutes on CPU (spec 004 T9); a gate that fails without a bug teaches people to ignore it (spec 004 R6).

## Consequences
- Even a one-word fix needs a branch, a push, a green CI run and a merge (a few minutes of CI). Accepted for a solo project in exchange for one rule with no exceptions.
- If the ruleset ever blocks an urgent fix (e.g. CI itself is broken by an outside change), the fix goes through a pull request like any other; the ruleset is not disabled to get around it. If that turns out to be impossible, this ADR is revisited first.
- The spec 004 pull request is the first one the ruleset gates (AC-2.2).
- A slower or more memory-hungry change can pass the gate; catching it depends on running the benchmarks by hand. Spec 004 T13 measures the memory once; later specs that change models say in their plan whether to rerun the benchmarks.
- If collaborators join, required reviews can be added to the same ruleset (ADR 0001 already notes this).
