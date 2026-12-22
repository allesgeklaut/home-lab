# Compose policy

1. Only `proxy` publishes ports, and only 80 and 443. No other service has `ports`.
2. Every image has the exact tag given in VERSIONS.md. `migrate`, `app` and `worker`
   share one image.
3. No password, token or secret value is written in docker-compose.yml. Each is
   referenced as `${NAME}`. `.env` holds the current values; `.env.example` lists every
   variable the compose file references, with empty values or obvious placeholders.
4. Every service has `restart: unless-stopped`, except the one-shot `migrate`, which has
   `restart: "no"`.
5. `db` and `redis` have a healthcheck. Every service that depends on one of them waits
   for `condition: service_healthy`. `app` and `worker` also depend on `migrate` with
   `condition: service_completed_successfully`.
6. Exactly two networks: `frontend` and `backend`, `backend` with `internal: true`.
   `proxy` is only on `frontend`, `app` on both, every other service only on `backend`.
7. Every service has `mem_limit`. The limits add up to at most 2g, and `db` gets at
   least 512m.
8. No service is `privileged`. Only `proxy` may mount the Docker socket, read-only.
9. Data of `db` and `redis` lives in named volumes declared in the top-level `volumes`.
