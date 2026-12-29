#!/usr/bin/env bash
set -eo pipefail
umask 077
project_dir=$(cd -- "$(dirname -- "$0")/.." && pwd)
default_config_dir=${XDG_CONFIG_HOME:-$HOME/.config}/fielddeck
legacy_config_dir=${XDG_CONFIG_HOME:-$HOME/.config}/robot-console
if [[ -v FIELDDECK_CONFIG_DIR ]]; then
    config_dir=$FIELDDECK_CONFIG_DIR
elif [[ -d $default_config_dir || ! -d $legacy_config_dir ]]; then
    config_dir=$default_config_dir
else
    config_dir=$legacy_config_dir
fi
default_runtime=$HOME/fielddeck-runtime
legacy_runtime=$HOME/robot-console-runtime
if [[ -v FIELDDECK_RUNTIME ]]; then
    runtime=$FIELDDECK_RUNTIME
elif [[ -d $default_runtime || ! -d $legacy_runtime ]]; then
    runtime=$default_runtime
else
    runtime=$legacy_runtime
fi
role=${1:?请选择 gateway 或 accounts}
shift
if [[ ! -v FIELDDECK_PLUGINS && -f $config_dir/plugins ]]; then
    FIELDDECK_PLUGINS=$(<"$config_dir/plugins")
fi
if [[ -v FIELDDECK_PLUGINS ]]; then
    export FIELDDECK_PLUGINS
fi
if [[ ! -v FIELDDECK_PLUGIN_DIRS && -f $config_dir/plugin-dirs ]]; then
    FIELDDECK_PLUGIN_DIRS=$(paste -sd: <(grep -v '^[[:space:]]*\(#\|$\)' "$config_dir/plugin-dirs" || true))
fi
if [[ -v FIELDDECK_PLUGIN_DIRS && -n $FIELDDECK_PLUGIN_DIRS ]]; then
    export FIELDDECK_PLUGIN_DIRS
fi
if [[ ! -v FIELDDECK_THEME_DIRS && -f $config_dir/theme-dirs ]]; then
    FIELDDECK_THEME_DIRS=$(paste -sd: <(grep -v '^[[:space:]]*\(#\|$\)' "$config_dir/theme-dirs" || true))
fi
if [[ -v FIELDDECK_THEME_DIRS && -n $FIELDDECK_THEME_DIRS ]]; then
    export FIELDDECK_THEME_DIRS
fi
export FIELDDECK_CONFIG_DIR="$config_dir"
if [[ ! -v FIELDDECK_MANAGED_UNITS && -f $config_dir/managed-units ]]; then
    export FIELDDECK_MANAGED_UNITS=$(<"$config_dir/managed-units")
fi
if [[ -f $config_dir/pre-start.sh ]]; then
    source "$config_dir/pre-start.sh"
fi
set -u
deps_dir=${FIELDDECK_DEPS:-${ROBOT_CONSOLE_DEPS:-$runtime/deps}}
export PYTHONPATH="$deps_dir${PYTHONPATH:+:$PYTHONPATH}"
state=${FIELDDECK_STATE:-$config_dir/identity}
cd "$project_dir"
case "$role" in
    gateway)
        hosts_args=()
        if [[ ! -v FIELDDECK_HOSTS && -f $config_dir/hosts.json ]]; then
            hosts_args=(--hosts "$config_dir/hosts.json")
        fi
        presets_args=()
        if [[ ! -v FIELDDECK_PRESETS && -f $config_dir/presets.json ]]; then
            presets_args=(--presets "$config_dir/presets.json")
        fi
        exec /usr/bin/python3 -B server/bridge.py \
            --host "${FIELDDECK_HOST:-${ROBOT_CONSOLE_HOST:-0.0.0.0}}" --port "${FIELDDECK_PORT:-${ROBOT_CONSOLE_PORT:-8765}}" \
            --root "${FIELDDECK_ROOT:-${ROBOT_CONSOLE_FILES:-$project_dir}}" --state "$state" \
            --cert "$config_dir/server.crt" --key "$config_dir/server.key" "${hosts_args[@]}" "${presets_args[@]}" "$@"
        ;;
    accounts)
        exec /usr/bin/python3 -B server/accounts.py --state "$state" "$@"
        ;;
    *) echo '请选择 gateway 或 accounts' >&2; exit 2 ;;
esac
