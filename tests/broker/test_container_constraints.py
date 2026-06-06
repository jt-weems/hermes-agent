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
    assert "no-new-privileges" in result.get("security_opt", [])

def test_no_constraints():
    result = apply_hermes_constraints({}, None)
    assert result == {}

if __name__ == "__main__":
    test_basic_constraints()
    test_no_constraints()
    print("All tests passed!")
