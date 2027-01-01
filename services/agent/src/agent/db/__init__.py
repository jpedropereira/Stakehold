"""agent's database: the schema (`schema.sql`, docs/schema.md), `db init`, and per-user
transactions (`session.py`)."""

# Every table schema.sql creates. `db init` counts them to tell a first run from a rerun, and
# /health checks that each one resolves.
TABLES = (
    "conversations",
    "messages",
    "runs",
    "model_calls",
    "consent_changes",
    "pedro_model_preferences",
    "pedro_preferences",
)
