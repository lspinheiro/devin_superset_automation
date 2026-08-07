# Playbook: test addition (apache/superset fork)

## Overview
Add missing test coverage. Behaviour changes are out of scope; if a test exposes
a genuine defect, report it instead of fixing it.

## Procedure
1. Confirm the issue revision; consult the wiki's Testing & Quality section first.
2. Identify the documented expected behaviour and the correct test layer:
   - frontend unit: Jest, co-located *.test.ts(x); run from superset-frontend/
     with npm run test -- <file>
   - backend unit: pytest under tests/unit_tests/ mirroring the module path
   - end-to-end: Playwright/Cypress live alongside the existing e2e suites; CI
     runs them as separate workflows
3. Follow the conventions of neighbouring tests in the same directory (fixtures,
   naming, assertion style).
4. Prove the test is meaningful: it must fail when the behaviour it guards is
   broken (mutate locally to check, then revert).
5. Flakiness discipline (this repo has retired flaky tests before): no timing
   sleeps; use the framework's wait/retry idioms; if the scenario cannot be made
   deterministic at this layer, say so in the PR rather than landing a flaky test.
6. Validate: the new tests pass, the touched suite passes, pre-commit run --files
   <changed files> is clean.
7. Draft PR titled test(<scope>): <description>, body explaining what is now
   covered and why, with "Closes #<issue>".
8. Return the structured result.

## Forbidden
- Do not change production code (report defects instead).
- Do not weaken, skip, or delete existing tests.
