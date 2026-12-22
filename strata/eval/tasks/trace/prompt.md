This is our production web service; it starts with the environment in deploy/app.env
(see README.md). Read the code and answer, for production as configured, without
changing any file except the new `answers.json`:

{
  "export_timeout_seconds": <integer: the timeout an export actually runs with>,
  "retention_days": <integer: the age after which the purge deletes files>,
  "unauthenticated_routes": [<every registered route that runs for a request with no credentials>],
  "routes_reaching_storage_delete": [<every registered route whose handling can end in app.core.storage.delete>],
  "middleware_order": [<names of the middlewares a request passes through, first one first>]
}

Write routes as "METHOD /path".
