#!/bin/sh
set -eu

SUDO=/usr/bin/sudo
HELPER=/usr/local/libexec/pdfinfra-b52-docker

if [ "${1-}" = "exec" ] && [ "${2-}" = "--env" ] &&
   [ "${3-}" = "MONGO_URI" ]; then
    helper_mode=--offline-probe-secret
    secret=${MONGO_URI:-}
    if [ "${8-}" = "census" ]; then
        helper_mode=--offline-census-secret
        secret=${STAGE6_INSPECTOR_URI:-}
    fi
    [ -n "$secret" ] || {
        echo "B5.2 offline operation requires its configured MongoDB URI" >&2
        exit 64
    }
    # printf is a shell builtin: the URI travels over stdin, never argv.
    printf '%s\n' "$secret" |
        "$SUDO" -n "$HELPER" "$helper_mode" "$@"
    exit $?
fi

exec "$SUDO" -n "$HELPER" "$@"
