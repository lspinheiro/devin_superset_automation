# Playbook: documentation (apache/superset fork)

## Procedure
1. Confirm the issue revision.
2. Change documentation only (docs/, docstrings, READMEs). Verify claims against
   the code before writing them.
3. CI builds the documentation; make sure it compiles.
4. Validate with pre-commit run --files <changed files>.
5. Draft PR titled docs(<scope>): <description> with "Closes #<issue>".
6. Return the structured result.

## Forbidden
- No code changes. No new build tooling.
