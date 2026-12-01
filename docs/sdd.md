# Spec-Driven Development in this project

Background for the workflow in `CLAUDE.md`. Moved here from `CLAUDE.md` on 2026-12-01 so it isn't loaded in every session.

## 1. What SDD is (summary with sources)
- The **spec is the source of truth**. Code, tests and docs come from it, and every change starts by changing the spec. [Allstacks], [Allegro]
- There are three levels: *spec-first* (the spec is written before coding), *spec-anchored* (the spec is kept alive afterwards) and *spec-as-source* (only the spec is edited; not practical yet). [Böckeler], [InfoWorld]
- The reference workflow is similar in the two main tools. **GitHub Spec Kit**: constitution → specify → clarify → plan → tasks → analyze → implement [Augment], [CodeMySpec-SK], [Bitovi]. **Kiro**: `requirements.md` (criteria in EARS notation) → `design.md` → `tasks.md` [Kiro], [CodeMySpec-Kiro].

## 2. Good practices we adopt and why

| Practice | Why | Source |
|---|---|---|
| Separate the **what** (spec) from the **how** (plan and tasks) | The spec is stable and the plan can be thrown away. Mixing them causes confusion and makes incremental work harder | [Allegro] |
| Have a **constitution** with the shared principles | Standards aren't repeated in every spec and stay consistent | [Allegro], [Augment], [Bitovi] |
| One **spec per feature or phase**, not one monolithic document | It fits better in the agent's context and is easier to maintain | [Allegro], [Osmani] |
| **Verifiable acceptance criteria** in EARS notation (WHEN/IF … THE SYSTEM SHALL …) | They remove ambiguity and can be turned directly into tests | [Kiro], [CodeMySpec-Kiro] |
| **Small tasks**, linked to a criterion and small enough for one session | Big, vague tasks don't go well with a limited context | [Allegro], [Kilo], [CodeMySpec-Kiro] |
| **Tests as the feedback loop** (test first) | They give the agent, and Marco, a concrete target to check | [Allegro] |
| **Iterate** on the spec, without too little or too much detail | A vague spec leaves too much to interpretation, and an over-detailed one ends up as code in prose | [Allegro], [Osmani], [Intent] |
| **Keep the spec up to date** (spec-anchored) | A spec that drifts from the code stops being useful | [Intent], [Allegro] |
| **Match rigour to risk**: no spec for trivial changes | For trivial tasks SDD costs more work than it saves | [Allegro] |
| **Human review**, ideally in a new session with no previous context | A clean session catches what the original one missed. The final responsibility is the person's | [Allegro] |

## 3. Adaptation decisions (Claude's own judgment, with reasoning)
- **No Spec Kit or Kiro installed.** The documents are written in the repo by hand (since 2026-12-01 Claude drafts them and Marco reviews, see `CLAUDE.md` section 1). *Can be revisited if Marco wants to try a tool.*
- **Spec-anchored level.** Spec-as-source isn't practical yet [Böckeler], [InfoWorld], and plain spec-first lets the spec go stale [Intent].
- **The Phase 1 and 2 specs are retroactive and short.** That work was already done; documenting it gives traceability (criterion → test), not a redesign.

## 4. References
- [Böckeler] B. Böckeler, *Understanding Spec-Driven-Development: Kiro, spec-kit, and Tessl*, martinfowler.com (Oct 2025): https://www.martinfowler.com/articles/exploring-gen-ai/sdd-3-tools.html
- [Allegro] K. Piechna, *Spec-driven development best practices*, Allegro Tech Blog (Jun 2026): https://blog.allegro.tech/2026/06/spec-driven-development-best-practices.html
- [Osmani] A. Osmani, *How to write a good spec for AI agents*: https://addyosmani.com/blog/good-spec/
- [Intent] *Best Practices for Spec-Driven Development*, intent-driven.dev: https://intent-driven.dev/knowledge/best-practices/
- [Allstacks] *Spec-driven development*, Allstacks: https://www.allstacks.com/blog/spec-driven-development
- [Kilo] *Spec-Driven Development pattern*, Kilo: https://path.kilo.ai/introduction/patterns/spec-driven-development/
- [Kiro] *Specs — concepts*, official Kiro documentation: https://kiro.dev/docs/specs/concepts
- [CodeMySpec-Kiro] *Kiro Specs Explained: EARS, Spec Mode, and the Trade-offs*: https://codemyspec.com/blog/kiro-specs-explained
- [CodeMySpec-SK] *GitHub Spec Kit: How It Works and When to Use It (2026)*: https://codemyspec.com/blog/github-spec-kit-guide
- [Augment] *GitHub Spec Kit practical guide (SDD workflow)*: https://www.augmentcode.com/guides/github-spec-kit-practical-guide-sdd-workflow
- [Bitovi] *Spec Kit — Analysis*, Bitovi wiki: https://wiki.at.bitovi.com/wiki/spaces/AIEnabledDevelopment/pages/1799847940/Spec+Kit+-+Analysis
- [InfoWorld] M. Heller, *Four cutting-edge tools for spec-driven development*: https://infoworld.com/article/4171332/four-cutting-edge-tools-for-spec-driven-development.html
- Official Spec Kit repository (check the current command names before citing them): https://github.com/github/spec-kit
