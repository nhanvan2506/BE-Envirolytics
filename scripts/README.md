# Local backend Docker scripts

Lightweight wrappers for common local Docker Compose workflows in this backend repository. Run them from `BE-Envirolytics`.

## Commands

```bash
./scripts/run [--build] [SERVICE...]
```

Starts the stack, or selected services, with `docker compose up -d`. It does not run `docker compose down`.

```bash
./scripts/restart [--build] [--migrate] [SERVICE...]
```

Restarts selected services, or all services when omitted, without tearing down the stack. Use `--build` after Dockerfile or requirements changes. Use `--migrate` when database migrations are needed.

```bash
./scripts/migrate [--build] [--restart] SERVICE...
```

Runs the matching one-shot Django migration service for `auth`, `campaign`, `forecast`, `feedback`, or `weather`. It starts the matching database service first and keeps existing volumes. `solutions-service` migrations are temporarily disabled because it currently runs without a database.

```bash
./scripts/rebuild [SERVICE...]
```

Builds images and recreates containers without `docker compose down`.

```bash
./scripts/delete [--volumes --yes] [--images local|all --yes]
```

Stops/removes local Compose containers and networks. By default it keeps images and volumes. Destructive image or volume cleanup requires explicit flags and `--yes`. These scripts do not run `docker prune`.

## Examples

```bash
./scripts/run
./scripts/restart auth-service
./scripts/migrate weather-service --restart
./scripts/restart --build --migrate weather-service
./scripts/delete
```

## Notes

- Normal Django source code changes are mounted into app containers, so `./scripts/restart SERVICE` is usually enough.
- Use `./scripts/rebuild SERVICE` or `./scripts/restart --build SERVICE` after dependency or Dockerfile changes.
- The scripts never print secrets and rely on Docker Compose environment loading.
