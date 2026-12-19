# AEGIS Ten-Phase Roadmap

Implementation proceeds one phase at a time. Status is not inferred solely
from the presence of code: required tests and acceptance criteria must pass
and be observed.

## Phase 1 — Repository Stabilisation and Specification Alignment

**Status:** DONE at `e90578d` + Phase 1 documentation commit.

- stabilize repository and CI baseline;
- preserve existing partial work;
- align architecture, security, roadmap, and README;
- create permanent project instructions.

**Dependencies:** repository access and approved specification.

## Phase 2 — Task Engine Correctness

**Status:** WIP — initial code exists on `wip/task-engine-phase2`;
not yet hardened.

- complete task and step state machines;
- transactional database operations;
- schema migrations;
- cross-instance SQLite concurrency;
- intent/idempotency enforcement;
- crash recovery and reconciliation contracts;
- cancellation;
- audit verification;
- persistence/restart/concurrency tests.

**Dependencies:** Phase 1.

## Phase 3 — Guardian v2 and Approval Infrastructure

**Status:** Planned.

- typed tools and Guardian v2;
- proposals and action-hash binding;
- separate approval endpoint;
- single-use/expiry/replay controls;
- workspace/path/data-class policy;
- GUI action 410 transition.

**Dependencies:** Phase 2.

## Phase 4 — Verification and Safe Command Interface

**Status:** Planned.

- deterministic verification framework;
- allowlisted read-only Git metadata commands;
- shell=False/timeouts/bounded output;
- no test runners or arbitrary shell.

**Dependencies:** Phases 2 and 3.

## Phase 5 — Project Health Report

**Status:** Implemented; hardening in progress for restart-safe staging,
atomic verified writes, and replay-safe proposal execution.

- fixed read-only deterministic Python workflow;
- structure, README, LICENSE, dependencies, CI, test detection;
- no test execution;
- bounded large-file and secret-pattern checks;
- Git metadata via allowlisted commands;
- offline/no-model operation.

**Dependencies:** Phases 2-4.

## Phase 6 — Provider-independent Model Gateway

**Status:** Implemented; Phase 7 hardening verification in progress.

- provider/model abstraction;
- capability/configuration routing;
- local and hosted provider policies;
- schema-independent application validation;
- usage and rate-limit controls.

**Dependencies:** Phases 2-5.

## Phase 7 — Privacy, Consent and Hybrid Intelligence
**Status:** Implemented/pending verification.

- data-class enforcement;
- consent and provider configuration;
- local/public/project/personal handling;
- paid-provider default;
- hosted/local limits;
- hybrid routing policy.

**Dependencies:** Phases 3 and 6.

## Phase 8 — GitHub Monitoring
**Status:** Hardening in progress; crash-safe reconciliation and mocked transport coverage.

- OS-scheduled monitoring;
- no custom scheduler;
- bounded repositories/events;
- approved external operations;
- audit and consent boundaries.

**Dependencies:** Phases 3-7.

## Phase 9 — Document Intelligence and Research
**Status:** Phase 9C completion; document/multi-source proposal-gated reports,
verified evidence, model-summary fallback and restart-safe staging.

- bounded document readers;
- evidence/research provenance;
- fixed workflows;
- workspace and export approval;
- provider-independent context.

**Dependencies:** Phases 3-7.

## Phase 10 — Bounded Coding Assistant
**Status:** 10B patch core implemented/pending full verification; model-assisted
explanation/evaluation remain later Phase 10 work.

- bounded code/workspace operations;
- proposals and verification;
- no unrestricted shell;
- project test execution remains disabled until an isolated, approved
  subsystem exists.

**Dependencies:** Phases 2-9.

## Out of scope

- advanced desktop automation;
- unrestricted shell execution;
- autonomous arbitrary planning;
- public unauthenticated deployment;
- immediate project test execution from the coding assistant.
