"""Hermes Broker API extension — per-request container constraints.

An OpenAI-compatible request to the API server may carry a ``hermes`` object
with a ``constraints`` sub-object asking for a hardened execution sandbox::

    {
      "model": "...",
      "messages": [...],
      "hermes": {"constraints": {"memory_limit": "1g", "cap_drop": ["ALL"]}}
    }

This module is the policy boundary between the (untrusted) API client and the
ephemeral Docker sandbox Hermes spawns for the agent's "executive actions".
It does three things, in order:

1. **Validate** the constraints against a strict schema (unknown fields are
   rejected, not silently dropped).
2. **Clamp** them against a server-side policy. The broker *enforces a ceiling*
   — a client may only ever make its own sandbox *more* restrictive (drop
   capabilities, lower limits, read-only rootfs). Privilege escalation
   (``privileged``, host networking, added capabilities, ``*=unconfined``
   security options) is denied unless the operator has explicitly opted in.
3. **Translate** the clamped constraints into the per-task environment
   override dict consumed by ``tools.terminal_tool`` /
   ``tools.code_execution_tool`` when they create the sandbox container.

The handler then calls ``register_task_env_overrides(session_id, overrides)``
(the registry that already exists for RL rollouts); ``session_id`` is the same
value the agent uses as the container ``task_id``, so the override lands on the
right container.

Constraints bind at *container creation*. A session that reuses an existing
container keeps the constraints it was created with — see BROKER.md.

Everything here is pure (no imports from the tool layer) so it unit-tests
standalone. Tunable via ``BROKER_*`` environment variables; see
``load_broker_policy``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator


class BrokerValidationError(ValueError):
    """Raised when ``hermes.constraints`` is malformed. The gateway maps this
    to an HTTP 400 with the message as the OpenAI-style error string."""


class HermesContainerConstraints(BaseModel):
    """Schema for ``hermes.constraints``. Unknown keys are rejected.

    All fields are optional; an omitted field means "don't touch it" (the
    sandbox keeps Hermes' hardened default), as opposed to a falsey value
    which is an explicit request.
    """

    model_config = ConfigDict(extra="forbid")

    # --- resource limits ---------------------------------------------------
    memory_limit: Optional[str] = None   # e.g. "1g", "512m"
    cpu_limit: Optional[str] = None      # CPU cores as a number-string, e.g. "2.0"
    disk_limit: Optional[str] = None     # e.g. "10g"
    pids_limit: Optional[int] = None
    shm_size: Optional[str] = None       # size of /dev/shm, e.g. "64m"

    # --- network -----------------------------------------------------------
    network_mode: Optional[str] = None   # "none" | "bridge" | "host" | ...

    # --- security ----------------------------------------------------------
    privileged: Optional[bool] = None
    read_only: Optional[bool] = None
    cap_drop: Optional[List[str]] = None
    cap_add: Optional[List[str]] = None
    security_opt: Optional[List[str]] = None
    user: Optional[str] = None           # e.g. "1000:1000"

    # --- lifecycle / misc --------------------------------------------------
    auto_remove: Optional[bool] = None
    environment: Optional[Dict[str, str]] = None
    working_dir: Optional[str] = None
    labels: Optional[Dict[str, str]] = None

    @field_validator(
        "memory_limit", "cpu_limit", "disk_limit", "shm_size", mode="before"
    )
    @classmethod
    def _coerce_numeric_to_str(cls, v: Any) -> Any:
        # Accept a bare number for size/cpu fields (e.g. cpu_limit: 2) and
        # normalize to the string form the rest of the module expects.
        if isinstance(v, (int, float)):
            return str(v)
        return v


class BrokerPolicy(BaseModel):
    """Server-side ceiling. Clients clamp *down* to this; never up."""

    enabled: bool = False
    strict: bool = False
    allow_privileged: bool = False
    allow_host_network: bool = False
    allow_security_opt_unconfined: bool = False
    allowed_cap_add: List[str] = []
    max_memory_mb: int = 8192
    max_cpu: float = 4.0
    max_pids: int = 4096
    max_shm_mb: int = 2048
    max_disk_mb: int = 102400


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_csv(name: str, default: Optional[List[str]] = None) -> List[str]:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return list(default or [])
    return [part.strip() for part in raw.split(",") if part.strip()]


def load_broker_policy() -> BrokerPolicy:
    """Build the policy from ``BROKER_*`` env vars (secure defaults)."""
    return BrokerPolicy(
        enabled=_env_bool("BROKER_ENABLED", False),
        strict=_env_bool("BROKER_STRICT", False),
        allow_privileged=_env_bool("BROKER_ALLOW_PRIVILEGED", False),
        allow_host_network=_env_bool("BROKER_ALLOW_HOST_NETWORK", False),
        allow_security_opt_unconfined=_env_bool("BROKER_ALLOW_UNCONFINED", False),
        allowed_cap_add=_env_csv("BROKER_ALLOWED_CAP_ADD"),
        max_memory_mb=_env_int("BROKER_MAX_MEMORY_MB", 8192),
        max_cpu=_env_float("BROKER_MAX_CPU", 4.0),
        max_pids=_env_int("BROKER_MAX_PIDS", 4096),
        max_shm_mb=_env_int("BROKER_MAX_SHM_MB", 2048),
        max_disk_mb=_env_int("BROKER_MAX_DISK_MB", 102400),
    )


def parse_size_mb(value: Any) -> Optional[int]:
    """Parse a docker-style size string to megabytes. Bare numbers are MB.

    "1g"/"1gb" -> 1024, "512m"/"512mb" -> 512, "2048" -> 2048. Returns None
    if the value can't be parsed.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().lower()
    if not s:
        return None
    try:
        if s.endswith("gb") or s.endswith("g"):
            return int(float(s.rstrip("gb")) * 1024)
        if s.endswith("mb") or s.endswith("m"):
            return int(float(s.rstrip("mb")))
        if s.endswith("kb") or s.endswith("k"):
            return max(1, int(float(s.rstrip("kb")) / 1024))
        return int(float(s))
    except ValueError:
        return None


def clamp_constraints(
    constraints: HermesContainerConstraints, policy: BrokerPolicy
) -> Tuple[HermesContainerConstraints, List[str]]:
    """Return a policy-clamped copy of ``constraints`` plus human-readable
    notes describing every adjustment made (for logging / response headers).
    """
    d: Dict[str, Any] = constraints.model_dump(exclude_none=True)
    notes: List[str] = []

    # --- privilege escalation: deny unless explicitly allowed --------------
    if d.get("privileged") and not policy.allow_privileged:
        d["privileged"] = False
        notes.append("privileged denied by policy")

    if d.get("network_mode") == "host" and not policy.allow_host_network:
        d.pop("network_mode", None)
        notes.append("network_mode=host denied by policy")

    if d.get("cap_add"):
        allowed = {c.upper() for c in policy.allowed_cap_add}
        kept = [c for c in d["cap_add"] if c.upper() in allowed]
        dropped = [c for c in d["cap_add"] if c.upper() not in allowed]
        if dropped:
            notes.append(f"cap_add not permitted by policy: {dropped}")
        if kept:
            d["cap_add"] = kept
        else:
            d.pop("cap_add", None)

    if d.get("security_opt") and not policy.allow_security_opt_unconfined:
        safe = [
            s for s in d["security_opt"]
            if "unconfined" not in s.lower() and "disable" not in s.lower()
        ]
        if safe != d["security_opt"]:
            notes.append("stripped weakening security_opt entries (*=unconfined / disable)")
        if safe:
            d["security_opt"] = safe
        else:
            d.pop("security_opt", None)

    # --- resource ceilings: clamp down, never up ---------------------------
    mb = parse_size_mb(d.get("memory_limit"))
    if "memory_limit" in d:
        if mb is None:
            d.pop("memory_limit", None)
            notes.append("memory_limit unparseable; ignored")
        elif mb > policy.max_memory_mb:
            d["memory_limit"] = f"{policy.max_memory_mb}m"
            notes.append(f"memory_limit capped to {policy.max_memory_mb}m")

    if "cpu_limit" in d:
        try:
            cpu = float(d["cpu_limit"])
            if cpu > policy.max_cpu:
                d["cpu_limit"] = str(policy.max_cpu)
                notes.append(f"cpu_limit capped to {policy.max_cpu}")
        except (ValueError, TypeError):
            d.pop("cpu_limit", None)
            notes.append("cpu_limit unparseable; ignored")

    if "disk_limit" in d:
        dmb = parse_size_mb(d.get("disk_limit"))
        if dmb is None:
            d.pop("disk_limit", None)
            notes.append("disk_limit unparseable; ignored")
        elif dmb > policy.max_disk_mb:
            d["disk_limit"] = f"{policy.max_disk_mb}m"
            notes.append(f"disk_limit capped to {policy.max_disk_mb}m")

    if "shm_size" in d:
        smb = parse_size_mb(d.get("shm_size"))
        if smb is None:
            d.pop("shm_size", None)
            notes.append("shm_size unparseable; ignored")
        elif smb > policy.max_shm_mb:
            d["shm_size"] = f"{policy.max_shm_mb}m"
            notes.append(f"shm_size capped to {policy.max_shm_mb}m")

    if isinstance(d.get("pids_limit"), int) and d["pids_limit"] > policy.max_pids:
        d["pids_limit"] = policy.max_pids
        notes.append(f"pids_limit capped to {policy.max_pids}")

    return HermesContainerConstraints(**d), notes


def constraints_to_env_overrides(
    constraints: HermesContainerConstraints,
) -> Dict[str, Any]:
    """Translate clamped constraints into the per-task override dict consumed
    by the terminal / code-execution tools.

    Resource fields map to the tools' ``container_*`` config keys; everything
    that's expressed as a raw ``docker run`` flag is emitted as a flat token
    list under ``docker_extra_args`` (each flag and its value are *separate*
    tokens, because the consumer appends each list entry as one argv element).
    """
    d: Dict[str, Any] = constraints.model_dump(exclude_none=True)
    overrides: Dict[str, Any] = {}
    extra: List[str] = []

    # Resource limits -> first-class container config keys.
    mb = parse_size_mb(d.get("memory_limit"))
    if mb is not None:
        overrides["container_memory"] = mb
    if "cpu_limit" in d:
        try:
            overrides["container_cpu"] = float(d["cpu_limit"])
        except (ValueError, TypeError):
            pass
    dmb = parse_size_mb(d.get("disk_limit"))
    if dmb is not None:
        overrides["container_disk"] = dmb

    # Per-container env vars merge into the existing docker_env channel.
    if d.get("environment"):
        overrides["docker_env"] = dict(d["environment"])

    # working_dir rides the registry's existing cwd channel.
    if d.get("working_dir"):
        overrides["cwd"] = d["working_dir"]

    # Everything else -> docker run flag tokens.
    if d.get("network_mode"):
        extra += ["--network", str(d["network_mode"])]
    if d.get("privileged"):
        extra.append("--privileged")
    if d.get("read_only"):
        extra.append("--read-only")
    for cap in d.get("cap_drop", []) or []:
        extra += ["--cap-drop", str(cap)]
    for cap in d.get("cap_add", []) or []:
        extra += ["--cap-add", str(cap)]
    for opt in d.get("security_opt", []) or []:
        extra += ["--security-opt", str(opt)]
    if d.get("user"):
        extra += ["--user", str(d["user"])]
    if d.get("shm_size"):
        extra += ["--shm-size", str(d["shm_size"])]
    if isinstance(d.get("pids_limit"), int):
        extra += ["--pids-limit", str(d["pids_limit"])]
    if d.get("auto_remove"):
        extra.append("--rm")
    for k, v in (d.get("labels") or {}).items():
        # Never let a client clobber hermes-* reuse/reaper labels.
        if not str(k).startswith("hermes-"):
            extra += ["--label", f"{k}={v}"]

    if extra:
        overrides["docker_extra_args"] = extra
    return overrides


@dataclass
class BrokerOutcome:
    """Disposition of a request's ``hermes.constraints`` — the basis for the
    feedback echoed back to the caller so nothing fails or changes blindly.

    status:
        ``none``     — no constraints in the request
        ``disabled`` — constraints present but the broker is off (ignored)
        ``applied``  — constraints accepted (possibly clamped; see adjustments)
        ``rejected`` — strict mode: could not be honored as requested
    """

    status: str
    overrides: Optional[Dict[str, Any]] = None
    adjustments: List[str] = field(default_factory=list)
    requested: Dict[str, Any] = field(default_factory=dict)
    applied: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Client-facing summary embedded in the API response body."""
        return {
            "status": self.status,
            "requested": self.requested,
            "applied": self.applied,
            "adjustments": self.adjustments,
        }


def evaluate_request(
    body: Dict[str, Any], policy: Optional[BrokerPolicy] = None
) -> BrokerOutcome:
    """Validate, clamp, and translate ``body.hermes.constraints`` into a
    :class:`BrokerOutcome` describing exactly what will be applied and why.

    Never silently drops a requested constraint: clamps and denials land in
    ``adjustments``, a disabled broker yields ``status="disabled"``, and (when
    ``BROKER_STRICT``) an un-honorable request yields ``status="rejected"`` so
    the caller fails loud instead of running under a weaker spec. Raises
    :class:`BrokerValidationError` on malformed input (-> HTTP 400).
    """
    hermes = body.get("hermes")
    if not isinstance(hermes, dict):
        return BrokerOutcome(status="none")
    raw = hermes.get("constraints")
    if raw is None:
        return BrokerOutcome(status="none")
    if not isinstance(raw, dict):
        raise BrokerValidationError("hermes.constraints must be an object")

    if policy is None:
        policy = load_broker_policy()

    try:
        constraints = HermesContainerConstraints(**raw)
    except ValidationError as exc:
        # Surface the first error concisely; the full body is too noisy for a
        # client-facing 400.
        first = exc.errors()[0] if exc.errors() else {}
        loc = ".".join(str(p) for p in first.get("loc", []))
        msg = first.get("msg", "invalid constraints")
        raise BrokerValidationError(
            "invalid hermes.constraints"
            + (f" at '{loc}'" if loc else "")
            + f": {msg}"
        ) from exc

    requested = constraints.model_dump(exclude_none=True)

    if not policy.enabled:
        note = (
            "broker disabled: hermes.constraints not applied "
            "(set BROKER_ENABLED=true to honor them)"
        )
        status = "rejected" if (policy.strict and requested) else "disabled"
        return BrokerOutcome(status=status, requested=requested, adjustments=[note])

    clamped, notes = clamp_constraints(constraints, policy)
    applied = clamped.model_dump(exclude_none=True)
    overrides = constraints_to_env_overrides(clamped) or None

    if policy.strict and requested and notes:
        # Strict/fail-closed: the request could not be honored exactly.
        return BrokerOutcome(
            status="rejected",
            requested=requested,
            applied=applied,
            adjustments=notes,
        )

    return BrokerOutcome(
        status="applied",
        overrides=overrides,
        requested=requested,
        applied=applied,
        adjustments=notes,
    )


def build_overrides_for_request(
    body: Dict[str, Any], policy: Optional[BrokerPolicy] = None
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """Back-compat thin wrapper around :func:`evaluate_request` returning just
    ``(overrides_or_None, adjustments)``."""
    outcome = evaluate_request(body, policy)
    return outcome.overrides, outcome.adjustments
