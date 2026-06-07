"""Tests for the Hermes Broker API extension.

Covers the policy/translation core in ``gateway/broker.py`` and the per-task
container-override consumption it depends on
(``tools.terminal_tool._merge_container_overrides``).

The broker's contract is *clamp, not pass-through*: a client may only ever make
its own sandbox more restrictive, never escalate it.
"""

import pytest

from gateway.broker import (
    BrokerOutcome,
    BrokerPolicy,
    BrokerValidationError,
    HermesContainerConstraints,
    build_overrides_for_request,
    clamp_constraints,
    constraints_to_env_overrides,
    evaluate_request,
    parse_size_mb,
)
from tools.terminal_tool import _merge_container_overrides


def _policy(**kw):
    base = dict(
        enabled=True,
        max_memory_mb=4096,
        max_cpu=4.0,
        max_pids=1024,
        max_shm_mb=512,
        max_disk_mb=10240,
    )
    base.update(kw)
    return BrokerPolicy(**base)


# --------------------------------------------------------------------------
# parse_size_mb
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "value,expected",
    [
        ("1g", 1024),
        ("1gb", 1024),
        ("512m", 512),
        ("512mb", 512),
        ("2048", 2048),
        (2048, 2048),
        ("0.5g", 512),
        ("bogus", None),
        (None, None),
    ],
)
def test_parse_size_mb(value, expected):
    assert parse_size_mb(value) == expected


# --------------------------------------------------------------------------
# clamp: escalation is denied by default
# --------------------------------------------------------------------------

def test_clamp_denies_privileged_by_default():
    clamped, notes = clamp_constraints(
        HermesContainerConstraints(privileged=True), _policy()
    )
    assert clamped.privileged is False
    assert any("privileged" in n for n in notes)


def test_clamp_allows_privileged_when_policy_opts_in():
    clamped, _ = clamp_constraints(
        HermesContainerConstraints(privileged=True), _policy(allow_privileged=True)
    )
    assert clamped.privileged is True


def test_clamp_denies_host_network_by_default():
    clamped, notes = clamp_constraints(
        HermesContainerConstraints(network_mode="host"), _policy()
    )
    assert clamped.network_mode is None
    assert any("host" in n for n in notes)


def test_clamp_cap_add_allowlist():
    clamped, notes = clamp_constraints(
        HermesContainerConstraints(cap_add=["NET_ADMIN", "NET_BIND_SERVICE"]),
        _policy(allowed_cap_add=["NET_BIND_SERVICE"]),
    )
    assert clamped.cap_add == ["NET_BIND_SERVICE"]
    assert any("NET_ADMIN" in n for n in notes)


def test_clamp_strips_weakening_security_opt():
    clamped, notes = clamp_constraints(
        HermesContainerConstraints(
            security_opt=["seccomp=unconfined", "no-new-privileges"]
        ),
        _policy(),
    )
    assert clamped.security_opt == ["no-new-privileges"]
    assert any("security_opt" in n for n in notes)


def test_clamp_caps_resources():
    clamped, notes = clamp_constraints(
        HermesContainerConstraints(
            memory_limit="16g", cpu_limit="99", pids_limit=99999, shm_size="4g"
        ),
        _policy(),
    )
    assert clamped.memory_limit == "4096m"
    assert clamped.cpu_limit == "4.0"
    assert clamped.pids_limit == 1024
    assert clamped.shm_size == "512m"


def test_clamp_passes_through_tightening_unchanged():
    clamped, notes = clamp_constraints(
        HermesContainerConstraints(
            cap_drop=["ALL"],
            read_only=True,
            user="1000:1000",
            memory_limit="256m",  # under the ceiling
            cpu_limit="1",
        ),
        _policy(),
    )
    assert clamped.cap_drop == ["ALL"]
    assert clamped.read_only is True
    assert clamped.user == "1000:1000"
    assert clamped.memory_limit == "256m"
    assert notes == []  # nothing needed adjusting


# --------------------------------------------------------------------------
# translate: constraints -> per-task override dict
# --------------------------------------------------------------------------

def test_translate_resource_keys():
    ov = constraints_to_env_overrides(
        HermesContainerConstraints(memory_limit="1g", cpu_limit="2.0", disk_limit="5g")
    )
    assert ov["container_memory"] == 1024
    assert ov["container_cpu"] == 2.0
    assert ov["container_disk"] == 5120


def test_translate_security_flags_are_separate_tokens():
    ov = constraints_to_env_overrides(
        HermesContainerConstraints(
            cap_drop=["ALL"],
            cap_add=["NET_BIND_SERVICE"],
            read_only=True,
            user="1000:1000",
            security_opt=["no-new-privileges"],
            pids_limit=100,
            shm_size="64m",
        )
    )
    extra = ov["docker_extra_args"]
    assert ["--cap-drop", "ALL"] == extra[extra.index("--cap-drop"):extra.index("--cap-drop") + 2]
    assert "--cap-add" in extra and "NET_BIND_SERVICE" in extra
    assert "--read-only" in extra
    assert "--user" in extra and "1000:1000" in extra
    assert "--security-opt" in extra and "no-new-privileges" in extra
    assert "--pids-limit" in extra and "100" in extra
    assert "--shm-size" in extra and "64m" in extra
    # Each entry must be a single argv token (no embedded spaces) — the
    # consumer appends each list element as one docker-run argument.
    assert all(" " not in tok for tok in extra)


def test_translate_environment_and_working_dir():
    ov = constraints_to_env_overrides(
        HermesContainerConstraints(environment={"API_KEY": "x"}, working_dir="/app")
    )
    assert ov["docker_env"] == {"API_KEY": "x"}
    assert ov["cwd"] == "/app"  # working_dir rides the existing cwd channel


def test_translate_skips_hermes_labels():
    ov = constraints_to_env_overrides(
        HermesContainerConstraints(labels={"app": "x", "hermes-task-id": "evil"})
    )
    extra = ov.get("docker_extra_args", [])
    assert "app=x" in extra
    assert not any("hermes-task-id" in t for t in extra)


# --------------------------------------------------------------------------
# build_overrides_for_request: end to end
# --------------------------------------------------------------------------

def test_request_disabled_by_default():
    ov, notes = build_overrides_for_request(
        {"hermes": {"constraints": {"memory_limit": "1g"}}},
        policy=BrokerPolicy(enabled=False),
    )
    assert ov is None
    assert any("disabled" in n for n in notes)


def test_request_no_constraints_is_noop():
    assert build_overrides_for_request({"messages": []}, policy=_policy()) == (None, [])


def test_request_bad_constraints_type_raises():
    with pytest.raises(BrokerValidationError):
        build_overrides_for_request(
            {"hermes": {"constraints": "nope"}}, policy=_policy()
        )


def test_request_unknown_field_rejected():
    with pytest.raises(BrokerValidationError):
        build_overrides_for_request(
            {"hermes": {"constraints": {"bogus_field": 1}}}, policy=_policy()
        )


def test_request_full_clamp_and_translate():
    body = {
        "hermes": {
            "constraints": {
                "memory_limit": "16g",
                "cpu_limit": "99",
                "privileged": True,
                "cap_add": ["ALL"],
                "cap_drop": ["ALL"],
                "read_only": True,
                "security_opt": ["seccomp=unconfined", "no-new-privileges"],
            }
        }
    }
    ov, notes = build_overrides_for_request(body, policy=_policy())
    assert ov["container_memory"] == 4096   # capped
    assert ov["container_cpu"] == 4.0       # capped
    extra = ov["docker_extra_args"]
    assert "--privileged" not in extra              # denied
    assert "--cap-add" not in extra                 # ALL not allowlisted
    assert "--cap-drop" in extra and "ALL" in extra # tightening kept
    assert "--read-only" in extra
    assert "--security-opt" in extra and "no-new-privileges" in extra
    assert "unconfined" not in " ".join(extra)      # stripped
    assert notes  # adjustments were reported


# --------------------------------------------------------------------------
# consumption: _merge_container_overrides
# --------------------------------------------------------------------------

def test_merge_scalar_overrides_win():
    cc = {"container_cpu": 1, "container_memory": 5120, "docker_extra_args": ["--init"]}
    out = _merge_container_overrides(cc, {"container_cpu": 2.0, "container_memory": 1024})
    assert out["container_cpu"] == 2.0
    assert out["container_memory"] == 1024


def test_merge_extra_args_are_appended():
    out = _merge_container_overrides(
        {"docker_extra_args": ["--init"]},
        {"docker_extra_args": ["--read-only", "--cap-drop", "ALL"]},
    )
    assert out["docker_extra_args"] == ["--init", "--read-only", "--cap-drop", "ALL"]


def test_merge_env_is_merged():
    out = _merge_container_overrides({"docker_env": {"A": "1"}}, {"docker_env": {"B": "2"}})
    assert out["docker_env"] == {"A": "1", "B": "2"}


def test_merge_noop_when_no_overrides():
    assert _merge_container_overrides({"container_cpu": 1}, {}) == {"container_cpu": 1}


def test_end_to_end_request_to_container_config():
    """A clamped request should land as concrete container_config the sandbox
    creator hands to DockerEnvironment."""
    body = {"hermes": {"constraints": {
        "memory_limit": "2g", "cpu_limit": "2", "cap_drop": ["ALL"], "read_only": True,
    }}}
    overrides, _ = build_overrides_for_request(body, policy=_policy())
    # Mimic the container_config the tools build from global config:
    cc = {"container_cpu": 1, "container_memory": 5120, "docker_extra_args": []}
    merged = _merge_container_overrides(cc, overrides)
    assert merged["container_memory"] == 2048
    assert merged["container_cpu"] == 2.0
    assert "--read-only" in merged["docker_extra_args"]
    assert "--cap-drop" in merged["docker_extra_args"]


# --------------------------------------------------------------------------
# evaluate_request: disposition reporting (no blind fails)
# --------------------------------------------------------------------------

def test_evaluate_status_none_when_no_constraints():
    out = evaluate_request({"messages": []}, policy=_policy())
    assert isinstance(out, BrokerOutcome)
    assert out.status == "none"
    assert out.overrides is None
    assert out.adjustments == []


def test_evaluate_applied_reports_requested_and_clamped_applied():
    body = {"hermes": {"constraints": {"memory_limit": "16g", "cap_drop": ["ALL"]}}}
    out = evaluate_request(body, policy=_policy())
    assert out.status == "applied"
    assert out.requested["memory_limit"] == "16g"      # what the caller asked
    assert out.applied["memory_limit"] == "4096m"      # what actually applied
    assert any("memory" in a for a in out.adjustments)  # and why it changed
    assert out.overrides["container_memory"] == 4096


def test_evaluate_disabled_is_surfaced_not_silent():
    body = {"hermes": {"constraints": {"memory_limit": "1g"}}}
    out = evaluate_request(body, policy=BrokerPolicy(enabled=False))
    assert out.status == "disabled"
    assert out.overrides is None
    assert out.requested == {"memory_limit": "1g"}     # caller sees what was ignored
    assert any("disabled" in a for a in out.adjustments)


def test_evaluate_strict_rejects_unhonorable_request():
    body = {"hermes": {"constraints": {"memory_limit": "16g"}}}  # exceeds ceiling
    out = evaluate_request(body, policy=_policy(strict=True))
    assert out.status == "rejected"
    assert out.overrides is None
    assert any("memory" in a for a in out.adjustments)


def test_evaluate_strict_allows_honorable_request():
    body = {"hermes": {"constraints": {"memory_limit": "256m"}}}  # under ceiling
    out = evaluate_request(body, policy=_policy(strict=True))
    assert out.status == "applied"
    assert out.overrides["container_memory"] == 256


def test_evaluate_strict_rejects_when_disabled():
    out = evaluate_request(
        {"hermes": {"constraints": {"memory_limit": "1g"}}},
        policy=BrokerPolicy(enabled=False, strict=True),
    )
    assert out.status == "rejected"


def test_outcome_to_dict_shape():
    out = evaluate_request({"hermes": {"constraints": {"cpu_limit": "2"}}}, policy=_policy())
    d = out.to_dict()
    assert set(d) == {"status", "requested", "applied", "adjustments"}
    assert d["status"] == "applied"
