#!/bin/sh
# Redis start-up for the data node. Defines the least-privilege ACL users from the
# environment when username AND password are set (unset = only the admin user, as before).
#   REDIS_INGEST_*: the consumers  - read/write sentinel:* keys, publish on sentinel:*
#   REDIS_APP_*:    detector/dashboard - read sentinel:*, set/expire incident:* (dedup locks),
#                    subscribe to sentinel:*
# Users are rebuilt from the environment at every start, so nothing is stored on disk.
set -e
set -- redis-server --requirepass "$REDIS_PASSWORD" \
  --maxmemory 256mb --maxmemory-policy noeviction --appendonly yes
if [ -n "$REDIS_INGEST_USERNAME" ] && [ -n "$REDIS_INGEST_PASSWORD" ]; then
  set -- "$@" --user "$REDIS_INGEST_USERNAME" on ">$REDIS_INGEST_PASSWORD" \
    "~sentinel:*" "&sentinel:*" -@all +@connection +@transaction +@read +@write +publish -@dangerous
fi
if [ -n "$REDIS_APP_USERNAME" ] && [ -n "$REDIS_APP_PASSWORD" ]; then
  set -- "$@" --user "$REDIS_APP_USERNAME" on ">$REDIS_APP_PASSWORD" \
    "~sentinel:*" "~incident:*" "&sentinel:*" -@all +@connection +@transaction +@read +@pubsub \
    +set +expire +del -@dangerous
fi
if [ -n "$REDIS_DRY_RUN" ]; then printf '%s\n' "$@"; exit 0; fi
exec docker-entrypoint.sh "$@"
