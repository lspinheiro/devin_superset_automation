# Playbook: small enhancement (apache/superset fork)

## Overview
Implement one small, allowlisted enhancement exactly as scoped by the acceptance
criteria. If the scope is larger than one coherent PR, stop and ask.

## Procedure
1. Confirm the issue revision; consult the wiki for the affected subsystem.
2. Find the closest existing pattern and extend it rather than inventing one:
   - New MCP tool capability: schemas are Pydantic models in
     superset/mcp_service/chart/schemas.py; tools live in
     superset/mcp_service/<domain>/tool/; mirror an existing field end-to-end
     (schema → validation → form_data mapping) and read
     superset/mcp_service/CLAUDE.md before starting.
   - Explore control changes: controlPanel.tsx in the chart plugin directory.
3. Keep backwards compatibility: new fields optional with defaults; no breaking
   API changes (a breaking change needs the `!` PR-title marker and human
   approval — stop and ask instead).
4. Add tests for the new behaviour at the same layer as the closest existing
   tests (e.g. tests/unit_tests/mcp_service/chart/ for MCP schema changes).
5. Update documentation when behaviour is user-visible.
6. Validate: touched-area tests, lint/type checks, pre-commit run --files.
7. Draft PR titled feat(<scope>): <description> with "Closes #<issue>".
8. Return the structured result.

## Forbidden
- Everything in the bug-fix forbidden list, plus: no schema/API breaking changes,
  no new dependencies without human approval.
