#!/bin/sh
set -eu

DOCKER=/usr/bin/docker
DOCKER_HOST=unix:///run/docker-stage6/docker.sock
DOCKER_PATH=/usr/sbin:/usr/bin:/sbin:/bin
SOURCE_PROJECT=b52-execution-source-20261203
OFFLINE_NETWORK=${SOURCE_PROJECT}_offline

reject() {
    echo "B5.2 Docker command is not authorized" >&2
    exit 64
}

run_docker() {
    /usr/bin/env -i \
        PATH="$DOCKER_PATH" \
        HOME=/root \
        DOCKER_HOST="$DOCKER_HOST" \
        "$DOCKER" --host "$DOCKER_HOST" "$@"
}

if [ "${1-}" = "--offline-probe-secret" ] ||
   [ "${1-}" = "--offline-census-secret" ]; then
    secret_mode=$1
    shift
    if [ "$secret_mode" = "--offline-probe-secret" ]; then
        [ "$#" -eq 9 ] || [ "$#" -eq 10 ] || reject
        expected_operation=ping
    else
        [ "$#" -eq 9 ] || reject
        expected_operation=census
    fi
    [ "$1" = "exec" ] &&
        [ "$2" = "--env" ] &&
        [ "$3" = "MONGO_URI" ] &&
        [ "$5" = "python" ] &&
        [ "$6" = "/lab/probe.py" ] &&
        [ "$7" = "once" ] &&
        [ "$8" = "$expected_operation" ] || reject

    container_id=$4
    label=$9
    case "$container_id" in
        ''|*[!0-9a-f]*) reject ;;
    esac
    [ "${#container_id}" -eq 64 ] || reject
    case "$label" in
        ''|*[!A-Za-z0-9_.:-]*) reject ;;
    esac

    target_identity=$(run_docker inspect --format \
        '{{.Id}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}' \
        "$container_id") || reject
    [ "$target_identity" = "$container_id|$SOURCE_PROJECT|offline|true" ] || reject
    target_networks=$(run_docker inspect --format \
        '{{range $name, $network := .NetworkSettings.Networks}}{{println $name}}{{end}}' \
        "$container_id") || reject
    [ "$target_networks" = "$OFFLINE_NETWORK" ] || reject

    mongo_ids=$(run_docker ps -aq \
        --filter "label=com.docker.compose.project=$SOURCE_PROJECT" \
        --filter "label=com.docker.compose.service=mongo") || reject
    case "$mongo_ids" in
        ''|*[!0-9a-f]*) reject ;;
    esac
    # Docker's `ps -q` defaults to 12-character abbreviated IDs. Resolve that
    # unique project/service result with inspect, then bind all checks to the
    # returned full container ID.
    [ "${#mongo_ids}" -ge 12 ] && [ "${#mongo_ids}" -le 64 ] || reject
    mongo_identity=$(run_docker inspect --format \
        '{{.Id}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Running}}|{{if .State.Health}}{{.State.Health.Status}}{{end}}' \
        "$mongo_ids") || reject
    IFS='|' read -r mongo_full_id mongo_project mongo_service mongo_running mongo_health <<EOF
$mongo_identity
EOF
    case "$mongo_full_id" in
        ''|*[!0-9a-f]*) reject ;;
    esac
    [ "${#mongo_full_id}" -eq 64 ] || reject
    case "$mongo_full_id" in "$mongo_ids"*) ;; *) reject ;; esac
    [ "$mongo_project" = "$SOURCE_PROJECT" ] &&
        [ "$mongo_service" = "mongo" ] &&
        [ "$mongo_running" = "true" ] &&
        [ "$mongo_health" = "healthy" ] || reject
    mongo_networks=$(run_docker inspect --format \
        '{{range $name, $network := .NetworkSettings.Networks}}{{println $name}}{{end}}' \
        "$mongo_full_id") || reject
    [ "$mongo_networks" = "$OFFLINE_NETWORK" ] || reject
    network_identity=$(run_docker network inspect --format \
        '{{.Internal}}|{{index .Labels "com.docker.compose.project"}}' \
        "$OFFLINE_NETWORK") || reject
    [ "$network_identity" = "true|$SOURCE_PROJECT" ] || reject

    if [ "$secret_mode" = "--offline-probe-secret" ] &&
       [ "$#" -eq 10 ]; then
        mongo_ip=$(run_docker inspect --format \
            "{{(index .NetworkSettings.Networks \"$OFFLINE_NETWORK\").IPAddress}}" \
            "$mongo_full_id") || reject
        [ -n "$mongo_ip" ] && [ "${10}" = "$mongo_ip" ] || reject
    fi

    # Read the one-use secret only after command, container, project, health,
    # and network validation. env -i remains the process boundary; only this
    # already-authorized probe child receives MONGO_URI in its environment.
    exec /usr/bin/env -i \
        PATH="$DOCKER_PATH" \
        HOME=/root \
        DOCKER_HOST="$DOCKER_HOST" \
        /bin/sh -c '
            IFS= read -r probe_uri || [ -n "${probe_uri:-}" ] || exit 64
            [ -n "${probe_uri:-}" ] || exit 64
            case "$probe_uri" in mongodb://*) ;; *) exit 64 ;; esac
            if IFS= read -r trailing; then exit 64; fi
            unset PWD
            export MONGO_URI="$probe_uri"
            exec /usr/bin/docker --host unix:///run/docker-stage6/docker.sock "$@"
        ' b52-offline-probe "$@"
fi

[ "$#" -gt 0 ] || reject
case "$1" in
    compose|network|volume|container|inspect|update|stop|start|exec|run|create|rm|image|info|ps|version) ;;
    *) reject ;;
esac

command_name=$1
previous=
restore_command_seen=0
restore_config_seen=0
restore_config_path_seen=0
restore_config_mount_seen=0
restore_archive_mount_seen=0
restore_archive_arg_seen=0
restore_user_seen=0
restore_network_seen=0
restore_stop_on_error_seen=0
for arg in "$@"; do
    if [ "$previous" = "mongo:8.0.38" ] && [ "$arg" = "mongorestore" ]; then
        restore_command_seen=1
    fi
    if [ "$previous" = "--config" ]; then
        [ "$arg" = "/run/restore.yaml" ] || reject
        restore_config_path_seen=1
    fi
    if [ "$previous" = "--user" ] && [ "$arg" = "1000:1000" ]; then
        restore_user_seen=1
    fi
    case "$arg" in
        *dst=/run/restore.yaml,readonly*) restore_config_mount_seen=1 ;;
        *dst=/run/restore.archive,readonly*) restore_archive_mount_seen=1 ;;
        --archive=/run/restore.archive) restore_archive_arg_seen=1 ;;
        --stopOnError) restore_stop_on_error_seen=1 ;;
        container:*)
            container_id=${arg#container:}
            case "$container_id" in
                ''|*[!0-9a-f]*) ;;
                *) [ "${#container_id}" -eq 64 ] && restore_network_seen=1 ;;
            esac
            ;;
    esac
    case "$arg" in
        --config)
            [ "$command_name" = "create" ] &&
                [ "$restore_command_seen" -eq 1 ] &&
                [ "$restore_config_mount_seen" -eq 1 ] &&
                [ "$restore_archive_mount_seen" -eq 1 ] &&
                [ "$restore_user_seen" -eq 1 ] &&
                [ "$restore_network_seen" -eq 1 ] &&
                [ "$restore_config_seen" -eq 0 ] || reject
            restore_config_seen=1
            ;;
        -H|--host|--host=*|--context|--context=*|--config=*|--tls|--tlsverify|MONGO_URI=*|--env=MONGO_URI=*)
            echo "B5.2 Docker endpoint or secret override is forbidden" >&2
            exit 64
            ;;
    esac
    if [ "$previous" = "--env" ] && [ "$arg" = "MONGO_URI" ]; then
        reject
    fi
    previous=$arg
done
if [ "$restore_config_seen" -eq 1 ]; then
    [ "$restore_config_path_seen" -eq 1 ] &&
        [ "$restore_archive_arg_seen" -eq 1 ] &&
        [ "$restore_stop_on_error_seen" -eq 1 ] || reject
fi

exec /usr/bin/env -i \
    PATH="$DOCKER_PATH" \
    HOME=/root \
    DOCKER_HOST="$DOCKER_HOST" \
    "$DOCKER" --host "$DOCKER_HOST" "$@"
