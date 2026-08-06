# Devin Superset Automation

A containerised controller that remediates issues in a Superset fork through Devin Cloud, with SQLite state and built-in observability.

## Setup

1. Copy `.env.example` to `.env` and fill in the required values
2. Run `docker compose up` to start the controller
3. Configure GitHub webhook to point to `http://localhost:8000/webhook`

## Simulation

Use `scripts/simulate.py` to test the workflow without live webhooks:

```bash
uv run python scripts/simulate.py --issue <issue_number> --event opened
```

## Implementation

See [devin/IMPLEMENTATION.md](devin/IMPLEMENTATION.md) for detailed implementation guide.
