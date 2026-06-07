# Hermes Broker — per-request container constraints

**Status:** working (recovered + rebuilt 2026-06-06)
**Branch:** `feature/broker-api-extension`
**Code:** `gateway/broker.py`, `gateway/platforms/api_server.py`, `tools/terminal_tool.py`, `tools/code_execution_tool.py`
**Tests:** `tests/broker/test_container_constraints.py`

## What it does

Lets an API client harden the **ephemeral Docker sandbox** Hermes spawns for the
agent's executive actions (shell / code execution) on a **per-request** basis, by
adding a `hermes.constraints` object to an OpenAI-compatible request:

```json
{
  "model": "...",
  "messages": [...],
  "hermes": {
    "constraints": {
      "memory_limit": "1g",
      "cpu_limit": "2.0",
      "cap_drop": ["ALL"],
      "read_only": true,
      "user": "1000:1000"
    }
  }
}
```

Applies only when the execution backend is Docker (`TERMINAL_ENV=docker`); it's a
no-op for the `local` backend (no container to constrain).

## Security posture: clamp, not pass-through

The broker is a **policy boundary**, not a relay. A client may only ever make its
sandbox *more* restrictive; it can never escalate privilege. The server **denies
by default**:

- `privileged: true`
- host networking (`network_mode: "host"`)
- added capabilities (`cap_add`) outside the server allowlist
- weakening `security_opt` entries (`*=unconfined`, `*=disable`)

…and **caps** `memory_limit`, `cpu_limit`, `pids_limit`, `shm_size`, `disk_limit`
to server-configured ceilings. Tightening fields (`cap_drop`, `read_only`,
`user`, lower limits) pass through. Every adjustment is logged.

The broker is **off by default** — set `BROKER_ENABLED=true` to honor
`hermes.constraints`. When disabled, constraints are ignored (a note is logged)
and the request otherwise runs normally.

## How it works

```
POST /v1/chat/completions   (body.hermes.constraints)
        │   gateway/broker.py:  validate → clamp to policy → translate
        ▼
register_task_env_overrides(session_id, {container_memory, container_cpu,
                                         docker_extra_args: ["--cap-drop","ALL", ...]})
        │   session_id == the agent's task_id == the container's reuse key
        ▼
terminal_tool / code_execution_tool:  merge overrides into container_config
        ▼
docker run --memory 1024m --cpus 2.0 --cap-drop ALL --read-only --user 1000:1000 ...
```

It reuses Hermes' existing per-task override registry (the one RL rollouts use to
select a per-task image) rather than introducing a new mechanism. The gateway
already runs the agent with `task_id = session_id`, and the sandbox tools already
key their container on that `task_id` — so an override registered under
`session_id` lands on exactly the right container. The override is registered
just before the agent runs and cleared when it finishes.

## Constraint fields

| Field         | Type      | Example                | Clamp behavior |
|---------------|-----------|------------------------|----------------|
| memory_limit  | str       | "1g" / "512m"          | capped to `BROKER_MAX_MEMORY_MB` |
| cpu_limit     | str       | "2.0"                  | capped to `BROKER_MAX_CPU` |
| disk_limit    | str       | "10g"                  | capped to `BROKER_MAX_DISK_MB` |
| pids_limit    | int       | 256                    | capped to `BROKER_MAX_PIDS` |
| shm_size      | str       | "64m"                  | capped to `BROKER_MAX_SHM_MB` |
| network_mode  | str       | "none" / "bridge"      | `host` denied unless allowed |
| privileged    | bool      | false                  | denied unless allowed |
| read_only     | bool      | true                   | passthrough |
| cap_drop      | list[str] | ["ALL"]                | passthrough (tightening) |
| cap_add       | list[str] | ["NET_BIND_SERVICE"]   | allowlist only |
| security_opt  | list[str] | ["no-new-privileges"]  | weakening entries stripped |
| user          | str       | "1000:1000"            | passthrough |
| auto_remove   | bool      | true                   | passthrough (`--rm`) |
| environment   | object    | {"KEY": "val"}         | merged into sandbox env |
| working_dir   | str       | "/app"                 | sets sandbox cwd |
| labels        | object    | {"app": "x"}           | `hermes-*` keys ignored |

Unknown fields are rejected with HTTP 400.

## Server policy (environment variables)

| Env var                    | Default | Meaning |
|----------------------------|---------|---------|
| `BROKER_ENABLED`           | false   | master switch |
| `BROKER_STRICT`            | false   | fail-closed: reject (HTTP 409) a request whose constraints can't be honored exactly, instead of clamping and proceeding |
| `BROKER_ALLOW_PRIVILEGED`  | false   | permit `privileged: true` |
| `BROKER_ALLOW_HOST_NETWORK`| false   | permit `network_mode: host` |
| `BROKER_ALLOW_UNCONFINED`  | false   | permit `*=unconfined` security_opt |
| `BROKER_ALLOWED_CAP_ADD`   | (empty) | CSV of capabilities a client may add |
| `BROKER_MAX_MEMORY_MB`     | 8192    | memory ceiling |
| `BROKER_MAX_CPU`           | 4.0     | cpu ceiling |
| `BROKER_MAX_PIDS`          | 4096    | pids ceiling |
| `BROKER_MAX_SHM_MB`        | 2048    | /dev/shm ceiling |
| `BROKER_MAX_DISK_MB`       | 102400  | disk ceiling |

## Response feedback (no blind fails)

The broker never silently drops or weakens a request — the chat-completions
response always reports what happened.

**Headers** (streaming + non-streaming):

| Header | Meaning |
|--------|---------|
| `X-Hermes-Broker` | disposition: `none` / `disabled` / `applied` / `rejected` |
| `X-Hermes-Broker-Adjustments` | pipe-joined list of every clamp / denial / note |
| `X-Hermes-Broker-Applied` | compact JSON of the effective (post-clamp) constraints |

**Body** (non-streaming) — a `hermes.broker` object:

```json
{
  "choices": [ ... ],
  "hermes": {
    "broker": {
      "status": "applied",
      "requested":   {"memory_limit": "16g", "privileged": true},
      "applied":     {"memory_limit": "4096m"},
      "adjustments": ["memory_limit capped to 4096m", "privileged denied by policy"]
    }
  }
}
```

- `status: disabled` — broker is off; constraints were **not** applied (the call
  still ran). The caller sees this rather than assuming a hardened sandbox.
- `status: rejected` — only under `BROKER_STRICT`: the call fails with **HTTP 409**
  and the reasons, instead of running under a weaker-than-requested spec.
- Malformed constraints (unknown field, wrong type) → **HTTP 400**.

## Container-reuse caveat

Constraints bind at **container creation**. Hermes reuses one container per
`(session, profile)` and deliberately does not compare resources on reuse, so:

- **Stateless requests** (no `X-Hermes-Session-Id`) — each request derives its
  own session id and gets a fresh, constrained ephemeral container. This is the
  primary, fully-supported path.
- **Continued sessions** (`X-Hermes-Session-Id`) — the container is created with
  the constraints of the request that first created it; later requests reuse it.
  Send the constraints on every request if you want them honored on a future
  fresh container.

## Scope

Wired into `/v1/chat/completions` (streaming + non-streaming). `/v1/responses`
shares the same `_run_agent` path and can be wired with the identical hook — not
done yet.

## Trying it live

1. `export BROKER_ENABLED=true TERMINAL_ENV=docker` (Docker daemon running).
2. Start the gateway / API server.
3. POST a chat completion whose prompt triggers a shell/code tool call, with a
   `hermes.constraints` object.
4. `docker ps` + `docker inspect <id>` to confirm the flags (`--memory`,
   `--cap-drop`, `--read-only`, …) are present on the spawned container.

## Testing

```
uv run --extra dev pytest tests/broker -q
```

## History

Originally drafted by an agent (Grok-4.3 via Hermes) against the docker-py SDK
kwarg interface, which the backend doesn't use (it shells out to `docker run`),
and appended as non-importable scaffolding. Recovered 2026-06-06: discarded the
SDK approach, rebuilt on the real `docker run` flag path + the existing per-task
override registry, added the server-policy clamp, and replaced the tests.
