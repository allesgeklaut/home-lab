Users reported errors on 2026-11-12. Find out what happened, using README.md, logs/
and config/. Then write `answer.json` in the current directory with exactly these keys:

- "root_cause_setting": the name of the configuration setting whose change caused the outage.
- "bad_value_deployed_at_utc": when that change was deployed, as "YYYY-MM-DDTHH:MM:SSZ".
- "first_db_refusal_at_utc": when the database first refused a connection, same format.
- "failed_user_requests": integer, the number of requests that ended in an error
  response because the database refused a connection. Health checks are not user requests.
- "max_safe_web_concurrency": integer, the highest WEB_CONCURRENCY at which the
  database can never run out of connections, with everything else unchanged and even
  while the report job is running.
