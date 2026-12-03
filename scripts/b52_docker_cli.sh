#!/bin/sh
set -eu

SUDO=/usr/bin/sudo
HELPER=/usr/local/libexec/pdfinfra-b52-docker

if [ "${1-}" = "exec" ] && [ "${2-}" = "-T" ] &&
   [ "${3-}" = "--env" ] && [ "${4-}" = "MONGO_URI" ]; then
    [ -n "${MONGO_URI:-}" ] || {
        echo "B5.2 offline probe requires MONGO_URI" >&2
        exit 64
    }
    # printf is a shell builtin: the URI travels over stdin, never argv.
    printf '%s\n' "$MONGO_URI" |
        "$SUDO" -n "$HELPER" --offline-probe-secret "$@"
    exit $?
fi

exec "$SUDO" -n "$HELPER" "$@"
