# Hermes Broker API Extension

**Status**: v0.1
**Branch**: feature/broker-api-extension

Extends the OpenAI-compatible API with a `hermes` object for per-request Docker container constraints.

## Supported Constraints

| Field            | Type   | Example     | Description                     |
|------------------|--------|-------------|---------------------------------|
| memory_limit     | str    | "1g"        | Container memory limit          |
| cpu_limit        | str    | "2.0"       | CPU cores (as float)            |
| privileged       | bool   | false       | Run container in privileged mode|
| network_mode     | str    | "bridge"    | Network mode                    |
| security_opt     | list   | ["no-new-privileges"] | Security options       |
| read_only        | bool   | true        | Mount root filesystem read-only |

## Request Example

```json
{
  "model": "...",
  "messages": [...],
  "hermes": {
    "constraints": {
      "memory_limit": "1g",
      "cpu_limit": "2.0",
      "privileged": false
    }
  }
}


## Files Modified
- `tools/environments/docker.py`
- `gateway/platforms/api_server.py`
- `tests/broker/test_container_constraints.py`

## Next (v0.2 ideas)
- Volume mounts
- Capability drops
- User/UID mapping
