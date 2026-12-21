# Rollback note

Tag the last known-good commit before deploying. If a release produces incorrect triage or approval behaviour, stop the API and MCP services, preserve `data/outbox/` and evaluation reports for audit, roll back to the previous tagged image/commit, and restart with the same DATA_DIR. Never delete or rewrite outbox records during rollback. Re-run the golden-set harness and approval-compliance tests before reopening the workflow.
