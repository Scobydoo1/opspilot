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

# What a cause can point at and what an action can target depends on the system: system.yaml.
ACTION_TOOLS = ("restart", "rollback", "scale")
