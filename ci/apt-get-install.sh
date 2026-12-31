#!/bin/sh
# Refresh package lists and install packages with time limits and retries.
#
# Treat partial index updates as failures. Refresh the lists again if install
# fails: a mirror can drop a package version that was still in the index.
set -eu

attempts=3
attempt=1
while :; do
    if ! timeout --kill-after=10 300 apt-get update --error-on=any; then
        step=update
    elif ! timeout --kill-after=10 900 apt-get install -y "$@"; then
        step=install
    else
        exit 0
    fi

    if [ "$attempt" -ge "$attempts" ]; then
        echo "apt-get $step failed on the last of $attempts attempts" >&2
        exit 1
    fi
    echo "apt-get $step failed (attempt $attempt of $attempts); refreshing package lists in 30 s" >&2
    attempt=$((attempt + 1))
    sleep 30
done
