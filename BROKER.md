# Hermes Broker API Extension

**Status**: v0.3
**Branch**: feature/broker-api-extension

Extends the OpenAI-compatible API with a `hermes` object for per-request Docker container constraints.

## Supported Constraints (v0.3)

| Field            | Type    | Example                     | Description                              |
|------------------|---------|-----------------------------|------------------------------------------|
| memory_limit     | str     | "1g"                        | Container memory limit                   |
| cpu_limit        | str     | "2.0"                       | CPU cores (as float)                     |
| privileged       | bool    | false                       | Run container in privileged mode         |
| network_mode     | str     | "bridge"                    | Docker network mode                      |
| security_opt     | list    | ["no-new-privileges"]       | Security options                         |
| read_only        | bool    | true                        | Mount root filesystem read-only          |
| cap_drop         | list    | ["ALL"]                     | Capabilities to drop                     |
| cap_add          | list    | ["NET_BIND_SERVICE"]        | Capabilities to add                      |
| user             | str     | "1000:1000"                 | User to run container as                 |
| shm_size         | str     | "64m"                       | Size of /dev/shm                         |
| auto_remove      | bool    | true                        | Automatically remove container after exit|
| environment      | object  | {"API_KEY": "secret"}       | Environment variables                    |
| working_dir      | str     | "/app"                      | Working directory inside container       |
| labels           | object  | {"app": "hermes"}           | Container labels                         |
| pids_limit       | int     | 100                         | Maximum number of processes              |

## Request Example

```json
{
  "model": "...",
  "messages": [...],
  "hermes": {
    "constraints": {
      "memory_limit": "1g",
      "cpu_limit": "2.0",
      "cap_drop": ["ALL"],
      "auto_remove": true,
      "environment": {"API_KEY": "secret"}
    }
  }
}


## Files Modified
- `tools/environments/docker.py`
- `gateway/platforms/api_server.py`
- `tests/broker/test_container_constraints.py`
- `BROKER.md`
