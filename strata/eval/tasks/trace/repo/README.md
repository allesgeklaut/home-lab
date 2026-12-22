# fileservice

Production start:

    env $(grep -v '^#' deploy/app.env) APP_CONFIG=settings/production.toml python -m app.main
