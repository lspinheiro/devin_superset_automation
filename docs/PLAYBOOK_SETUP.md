# Playbook Setup Guide

This guide explains how to set up the Devin Playbooks and Knowledge items for the Superset automation controller.

## Prerequisites

- Access to a Devin Team or Enterprise organisation
- The playbook content files in `devin/playbooks/`
- The Superset fork connected to Devin (see IMPLEMENTATION.md Phase 0)

## Playbook Setup

For each playbook file in `devin/playbooks/`:

1. **Navigate to Playbooks**: In the Devin app, go to Library → Playbooks
2. **Create new playbook**: Click "Create Playbook"
3. **Copy content**: Open the corresponding playbook file and copy its entire content
4. **Paste**: Paste the content into the playbook editor
5. **Save**: Save the playbook and note the Playbook ID
6. **Update policy.py**: Add the Playbook ID to the `PLAYBOOKS` dict in `app/policy.py`

### Playbook Mapping

| File | Policy Key | Purpose |
|------|------------|---------|
| `01-triage-playbook.md` | `triage` | Issue triage and classification |
| `02-bug-fix-playbook.md` | `bug` | Bug fix implementation |
| `03-test-addition-playbook.md` | `test` | Test coverage addition |
| `04-small-enhancement-playbook.md` | `feature` | Small enhancement implementation |
| `05-documentation-playbook.md` | `documentation` | Documentation updates |

### Example policy.py Update

After creating the playbooks, update `app/policy.py`:

```python
PLAYBOOKS = {
    "triage": "playbook-abc123",  # Replace with actual ID
    "bug": "playbook-def456",     # Replace with actual ID
    "test": "playbook-ghi789",    # Replace with actual ID
    "feature": "playbook-jkl012", # Replace with actual ID
    "documentation": "playbook-mno345", # Replace with actual ID
}
```

## Knowledge Items Setup

Create the following Knowledge items in Settings → Knowledge with the specified triggers:

### 1. superset-test-commands
- **Trigger**: "use when running or writing tests in this repo"
- **Content**:
  ```
  Frontend (from superset-frontend/):
  - npm run test (full suite)
  - npm run test -- <file> (single file)
  - npm run test -- --coverage (coverage)
  - npm run lint / npm run lint-fix / npm run lint:full
  - npm run type (type checking)

  Backend (repo root):
  - pytest (full suite)
  - pytest tests/unit_tests/<path> (scoped)
  - pytest --cov=superset (coverage)
  ```

### 2. superset-pre-commit
- **Trigger**: "use when preparing any commit or PR"
- **Content**:
  ```
  Install once: pip3 install -r requirements/development.txt && pre-commit install
  Run on changes: pre-commit run --files <files>
  Full sweep: pre-commit run --all-files
  Hooks enforce Python/TS/YAML style and license headers.
  ```

### 3. superset-pr-conventions
- **Trigger**: "use when opening or titling a PR"
- **Content**:
  ```
  Conventional Commits: type(scope): description
  Allowed types: build/chore/ci/docs/feat/fix/perf/refactor/style/test/other
  Breaking change marker: ! before the colon (e.g., feat!): major change)
  Enforced by PR Lint action.
  Draft PRs only; body carries "Closes #<n>"
  UI changes need before/after screenshots.
  ```

### 4. superset-ci-expectations
- **Trigger**: "use when a PR is failing CI"
- **Content**:
  ```
  PR CI runs:
  - Frontend: Jest + lint + Storybook
  - Backend: pytest against MySQL, PostgreSQL, SQLite
  - E2E: Cypress/Playwright
  - Type checks: MyPy + TypeScript
  - License-header check
  - Docs build
  - PR Lint title check
  Backend failures on one engine only usually mean engine-specific SQL.
  ```

### 5. superset-module-map
- **Trigger**: "use when locating code for an issue"
- **Content**:
  ```
  - ECharts plugins: superset-frontend/plugins/plugin-chart-echarts/src/<Chart>/
  - Explore: superset-frontend/src/explore/
  - Native filters: superset-frontend/src/dashboard/components/nativeFilters/
  - MCP service: superset/mcp_service/
  - Translations: superset/translations/
  - Backend unit tests: tests/unit_tests/ (mirrors module paths)
  ```

### 6. superset-chart-plugin-anatomy
- **Trigger**: "use when changing any chart plugin"
- **Content**:
  ```
  Per plugin:
  - transformProps.ts: converts query data + formData into ECharts options
    (totals/stacking/axis-bounds logic lives here)
  - controlPanel.tsx: defines Explore controls
  - buildQuery.ts: builds the data request
  Tests: plugin-chart-echarts/test/<Chart>/…
  Stacked/orientation variants need separate cases.
  ```

### 7. superset-i18n-workflow
- **Trigger**: "use when touching user-visible strings"
- **Content**:
  ```
  Frontend:
  - Wrap with t()/tn() from @superset-ui/core/translation
  - Lint rule flags hardcoded JSX strings
  - Catalogs: superset/translations/*.po
  - Compile: npm run build-translation

  Backend:
  - Flask-Babel (pybabel extract/update/compile)
  - Markers: _, __, lazy_gettext

  Important: Interpolated values are NOT translated automatically —
  translate the value separately before interpolating.
  ```

### 8. superset-mcp-service-conventions
- **Trigger**: "use when working under superset/mcp_service"
- **Content**:
  ```
  Read superset/mcp_service/CLAUDE.md first.
  - FastMCP app factory: app.py
  - Flask app context and DB session: flask_singleton.py
    (reuses running app or creates one with create_app())
  - Chart config schemas: Pydantic models in chart/schemas.py
  - Tools: <domain>/tool/
  - Unit tests: tests/unit_tests/mcp_service/
  ```

## Verification

After setup:

1. **Test playbook access**: Ensure the controller can reference the playbook IDs
2. **Test knowledge triggers**: Verify knowledge items appear when relevant prompts are used
3. **End-to-end test**: Run a simulation to ensure playbooks are correctly invoked

## Maintenance

- Update playbooks when Superset conventions change
- Keep knowledge items in sync with repository changes
- Monitor playbook effectiveness and adjust as needed

See [PLAYBOOKS.md](PLAYBOOKS.md) for detailed playbook content and provenance information.
