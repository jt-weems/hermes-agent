from tools.environments.docker import apply_hermes_constraints

def test_basic_constraints():
    kwargs = {}
    constraints = {
        "memory_limit": "512m",
        "cpu_limit": "1.5",
        "privileged": False,
        "security_opt": ["no-new-privileges"]
    }
    result = apply_hermes_constraints(kwargs, constraints)

    assert result["mem_limit"] == "512m"
    assert "cpu_quota" in result
    assert result["privileged"] is False

def test_v02_constraints():
    kwargs = {}
    constraints = {
        "cap_drop": ["ALL"],
        "cap_add": ["NET_BIND_SERVICE"],
        "user": "1000:1000",
        "shm_size": "64m"
    }
    result = apply_hermes_constraints(kwargs, constraints)

    assert result["cap_drop"] == ["ALL"]
    assert result["cap_add"] == ["NET_BIND_SERVICE"]
    assert result["user"] == "1000:1000"
    assert result["shm_size"] == "64m"

def test_v03_constraints():
    kwargs = {}
    constraints = {
        "auto_remove": True,
        "environment": {"API_KEY": "secret"},
        "working_dir": "/app",
        "labels": {"app": "hermes"},
        "pids_limit": 100
    }
    result = apply_hermes_constraints(kwargs, constraints)

    assert result["auto_remove"] is True
    assert result["environment"] == {"API_KEY": "secret"}
    assert result["working_dir"] == "/app"
    assert result["labels"] == {"app": "hermes"}
    assert result["pids_limit"] == 100

def test_no_constraints():
    result = apply_hermes_constraints({}, None)
    assert result == {}
