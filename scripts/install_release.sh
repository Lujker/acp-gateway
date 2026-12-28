#!/bin/sh
# Install a release wheel bundle, or an explicitly selected registry/Git source.
set -eu
task_bundle_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if ! command -v uv >/dev/null 2>&1; then
    echo 'Install uv first: https://docs.astral.sh/uv/getting-started/installation/' >&2
    exit 1
fi
task_source=
task_bin_dir=$(uv tool dir --bin)
if [ "${1:-}" = '--from' ]; then
    [ "$#" -ge 2 ] || { echo 'Usage: install.sh [--from SOURCE] [setup options]' >&2; exit 2; }
    task_source=$2
    shift 2
fi
if [ -z "$task_source" ]; then
    for task_candidate in "$task_bundle_dir"/acp_gateway-*.whl; do
        [ -f "$task_candidate" ] || continue
        [ -z "$task_source" ] || { echo 'Multiple release wheels found; pass --from explicitly.' >&2; exit 2; }
        task_source=$task_candidate
    done
    [ -n "$task_source" ] || { echo 'No release wheel found; pass --from acp-gateway or a Git URL.' >&2; exit 2; }
fi
case "$task_source" in
    -*) echo 'Invalid installation source.' >&2; exit 2 ;;
esac
# A local wheel under '#' or ';' can be parsed as a URL fragment or a
# requirement marker by uv. Older releases also decode %23 too early.
# Keep the basename, use a private directory, and leave registry/Git URLs alone.
case "$task_source" in
    *'#'*.whl|*';'*.whl)
        if [ -f "$task_source" ]; then
            task_tmpbase=${TMPDIR:-/tmp}
            case "$task_tmpbase" in *'#'*|*';'*) task_tmpbase=/tmp ;; esac
            task_stage=$(mktemp -d "$task_tmpbase/acpgw-wheel.XXXXXXXX")
            task_copy=$task_stage/${task_source##*/}
            trap 'rm -f -- "$task_copy"; rmdir -- "$task_stage"' EXIT
            trap 'exit 1' HUP INT TERM
            cp -- "$task_source" "$task_copy"
            task_source=$task_copy
        fi
        ;;
esac
task_config_dir=
task_expect_config=0
for task_argument in "$@"; do
    if [ "$task_expect_config" = 1 ]; then
        task_config_dir=$task_argument
        task_expect_config=0
    else
        case "$task_argument" in
            --config-dir) task_expect_config=1 ;;
            --config-dir=*) task_config_dir=${task_argument#--config-dir=} ;;
        esac
    fi
done
task_update() {
    if [ -n "$task_config_dir" ]; then
        "$task_bin_dir/acpgw" --config "$task_config_dir/config.yaml" --env-file "$task_config_dir/.env" update "$@"
    else
        "$task_bin_dir/acpgw" update "$@"
    fi
}
if [ -x "$task_bin_dir/acpgw" ]; then
    if [ -f "$task_bundle_dir/requirements.lock.txt" ]; then
        task_update --from "$task_source" --constraints "$task_bundle_dir/requirements.lock.txt"
    else
        task_update --from "$task_source"
    fi
elif [ -f "$task_bundle_dir/requirements.lock.txt" ]; then
    # Older uv versions split even quoted constraint paths at spaces. Only
    # redirect this command so interactive setup still reads the terminal.
    uv tool install --force --python 3.12 --constraints - "$task_source" \
        < "$task_bundle_dir/requirements.lock.txt"
else
    uv tool install --force --python 3.12 "$task_source"
fi
"$task_bin_dir/acpgw" setup "$@"
echo "Installed: $task_bin_dir/acpgw"
echo 'Ensure the tool bin directory is on PATH (uv tool update-shell).'
