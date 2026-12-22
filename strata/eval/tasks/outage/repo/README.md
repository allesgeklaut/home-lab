# Order service

nginx (proxy) -> gunicorn app -> PostgreSQL. The app runs WEB_CONCURRENCY worker
processes; each worker keeps its own database pool of up to POOL_SIZE connections,
opened as load requires. The app connects as an ordinary (non-superuser) role.

Other database clients:
* the metrics exporter holds 1 connection permanently,
* the report job (cron) uses 3 connections while it runs.

Time zones: the servers are in Europe/Vienna. `proxy.log` carries its UTC offset,
`app.log` and `db.log` are UTC, `deploy.log` and `cron.log` are local time.
