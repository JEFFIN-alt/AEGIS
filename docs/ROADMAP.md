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

**Status:** Implemented and hardened through Phase 10D.3/10D.4.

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

**Status:** Implemented as Guardian v2 and proposal/approval infrastructure.

- typed tools and Guardian v2;
- proposals and action-hash binding;
- separate approval endpoint;
- single-use/expiry/replay controls;
- workspace/path/data-class policy;
- GUI action 410 transition.

**Dependencies:** Phase 2.

## Phase 4 — Verification and Safe Command Interface

**Status:** Implemented as the bounded verification and read-only command
interface.

- deterministic verification framework;
- allowlisted read-only Git metadata commands;
- shell=False/timeouts/bounded output;
- no test runners or arbitrary shell.

**Dependencies:** Phases 2 and 3.

## Phase 5 — Project Health Report

**Status:** Implemented and hardened with restart-safe staging, atomic verified
writes, and replay-safe proposal execution.

- fixed read-only deterministic Python workflow;
- structure, README, LICENSE, dependencies, CI, test detection;
- no test execution;
- bounded large-file and secret-pattern checks;
- Git metadata via allowlisted commands;
- offline/no-model operation.

**Dependencies:** Phases 2-4.

## Phase 6 — Provider-independent Model Gateway

**Status:** Implemented and routed through the configured gateway.

- provider/model abstraction;
- capability/configuration routing;
- local and hosted provider policies;
- schema-independent application validation;
- usage and rate-limit controls.

**Dependencies:** Phases 2-5.

## Phase 7 — Privacy, Consent and Hybrid Intelligence
**Status:** Implemented, including privacy, consent, limits and fallback policy.

- data-class enforcement;
- consent and provider configuration;
- local/public/project/personal handling;
- paid-provider default;
- hosted/local limits;
- hybrid routing policy.

**Dependencies:** Phases 3 and 6.

## Phase 8 — GitHub Monitoring
**Status:** Implemented with crash-safe reconciliation and mocked transport
coverage.

- OS-scheduled monitoring;
- no custom scheduler;
- bounded repositories/events;
- approved external operations;
- audit and consent boundaries.

**Dependencies:** Phases 3-7.

## Phase 9 — Document Intelligence and Research
**Status:** Implemented through Phase 10D.6; document/multi-source
proposal-gated reports, verified evidence, model-summary fallback and
restart-safe staging are covered.

- bounded document readers;
- evidence/research provenance;
- fixed workflows;
- workspace and export approval;
- provider-independent context.

**Dependencies:** Phases 3-7.

## Phase 10 — Bounded Coding Assistant
**Status:** Implemented through Phase 10D.8; bounded coding analysis and
proposal-gated patch execution are integrated and regression-tested. Model-
assisted explanation remains optional and unverified.

- bounded code/workspace operations;
- proposals and verification;
- no unrestricted shell;
- project test execution remains disabled until an isolated, approved
  subsystem exists.

**Dependencies:** Phases 2-9.

## Phase 10D — Trustworthy Execution and Integration Hardening

**Status:** Implemented through 10D.8 on the current hardening line.

- **10D.1:** legacy inline side-effect routes disabled with HTTP 410 and
  strict request models reject inline approval fields.
- **10D.2:** task, research-source and document-index canonical app-data stores
  are shared across API paths and legacy research rows migrate idempotently.
- **10D.3:** proposal-linked durable intents, atomic authorization and
  conservative crash recovery protect external/write execution.
- **10D.4:** task/step state transitions, workspace serialization, cancellation
  and replay/expiry enforcement are explicit and tested.
- **10D.5:** configured model-gateway modes, provider privacy classes, consent,
  usage limits and retry accounting are enforced without key exposure.
- **10D.6:** document evidence is re-read and hash-checked; coding analysis and
  patches are bounded, proposal-gated, hash-bound and atomically verified.
- **10D.7:** Project Health uses one bounded traversal with depth/file/read/text
  caps, link/escape rejection and recorded resource warnings.
- **10D.8:** API-level E2E regression tests cover proposal creation, approval,
  execution, replay, canonical research verification, stale evidence, patch
  hashes, task conflicts, consent metadata and legacy route boundaries; README,
  architecture and security claims are aligned with the implementation.

Project test execution, GUI execution, autonomous planning and public
unauthenticated deployment remain intentionally out of scope. The loopback API
still lacks shared-secret caller authentication, so it must remain on a trusted
machine and must not be exposed through a proxy or tunnel.

## Out of scope

- advanced desktop automation;
- unrestricted shell execution;
- autonomous arbitrary planning;
- public unauthenticated deployment;
- immediate project test execution from the coding assistant.
