# Working with Signetum

Install the Skill and start through [First use](../QUICKSTART.md). You describe
outcomes and acceptance; the Agent uses your existing project tools. Daily work
requires no upstream checkout or knowledge of the execution implementation.

## What to review

Before implementation, review desired behavior, included/excluded scope,
acceptance and autonomous execution. Ask for the important alternatives and
consequences when a choice matters. One approved change preserves that agreement.
The Agent keeps consequential reasoning in its journal and derives current
answers from it; routine logs do not become another document.

Before delivery, review the generated result: exact source, checks, changed tests,
resolved findings and remaining work. Passing checks does not grant delivery
permission or prove every requirement was understood. Existing authorization
remains usable within its scope; human acceptance is a separate state.

## Parallel development

Agree on member outcomes, shared interfaces, dependencies and an integration
owner. Each Agent develops in an isolated worktree. Named approved members are
integrated, with or without their own ready, and the frozen result is validated
before delivery: by final, or by `ready` in the batch where the repository
declares that its delivery target accepts it. Your
Agent host launches the Agents; Signetum does not provide a global scheduler.

## Setup and updates

Ask the Agent to inspect an existing repository or initialize a new one, preserving
its tools. Adoption proposes one project configuration for review. Agent entry
files, application metadata and dependencies stay project-owned.

Ask the Agent to update Signetum. `update` checks the newest published release
against the project and replaces every installed copy in place.
[The update procedure](../skills/signetum/references/adoption.md)
is the one explanation of checks, failure recovery and the project boundary.

## Optional configuration

[Runner bindings](guides/existing-runners.md) retain existing application checks.
[Repository bindings](guides/repository-bindings.md) describe configuration and
versioned capabilities. [Structured selection](guides/structured-selection.md)
and [validation optimization](../skills/signetum/references/validation-optimization.md)
are conditional optimizations; full member validation is the default and final
validation remains complete.
