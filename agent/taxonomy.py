"""Fixed vocabulary shared by the agent's diagnosis schema and the grader."""

CATEGORIES = (
    "database_down",
    "bad_deploy",
    "config_error",
    "memory_leak",
    "cpu_saturation",
    "slow_dependency",
    "probe_misconfig",
    "missing_secret",
    "image_not_found",
    "db_connection_exhaustion",
    "false_alarm",
)

# What a cause can point at: a workload, the DB secret, or the alerting rules.
COMPONENTS = ("gateway", "orders", "payments", "postgres", "db-credentials", "alerting")

ACTION_TOOLS = ("restart", "rollback", "scale")
ACTION_TARGETS = ("gateway", "orders", "payments", "postgres")
