def apply_hermes_constraints(container_kwargs: dict, constraints: dict) -> dict:
    """Hermes Broker Extension: Apply per-request container constraints."""
    if not constraints:
        return container_kwargs

    if constraints.get("memory_limit"):
        container_kwargs["mem_limit"] = constraints["memory_limit"]
    if constraints.get("cpu_limit"):
        try:
            container_kwargs["cpu_quota"] = int(float(constraints["cpu_limit"]) * 100000)
        except (ValueError, TypeError):
            pass
    if "privileged" in constraints:
        container_kwargs["privileged"] = bool(constraints["privileged"])
    if constraints.get("network_mode"):
        container_kwargs["network_mode"] = constraints["network_mode"]
    if constraints.get("security_opt"):
        container_kwargs["security_opt"] = constraints["security_opt"]
    if "read_only" in constraints:
        container_kwargs["read_only"] = bool(constraints["read_only"])

    # v0.2
    if constraints.get("cap_drop"):
        container_kwargs["cap_drop"] = constraints["cap_drop"]
    if constraints.get("cap_add"):
        container_kwargs["cap_add"] = constraints["cap_add"]
    if constraints.get("user"):
        container_kwargs["user"] = constraints["user"]
    if constraints.get("shm_size"):
        container_kwargs["shm_size"] = constraints["shm_size"]

    # v0.3
    if "auto_remove" in constraints:
        container_kwargs["auto_remove"] = bool(constraints["auto_remove"])
    if constraints.get("environment"):
        container_kwargs["environment"] = constraints["environment"]
    if constraints.get("working_dir"):
        container_kwargs["working_dir"] = constraints["working_dir"]
    if constraints.get("labels"):
        container_kwargs["labels"] = constraints["labels"]
    if constraints.get("pids_limit"):
        container_kwargs["pids_limit"] = constraints["pids_limit"]

    return container_kwargs
