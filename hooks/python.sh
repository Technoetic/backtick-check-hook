# The declaration sources this file in Bash or runs it with /bin/bash from sh.
set +e
LC_ALL=C
python=()
launch=$1
case "$1" in
    --python) python=("$2"); shift 2 ;;
    --discover) shift ;;
    *) exit 1 ;;
esac
mode=$1
guard=$2

count_plain() {
    # One byte per allowed plain call. scripts/activity.py adds the size to its totals.
    local package="${guard%/*/*}" file
    file="${package%/*}/.backtick-check-hook.claude.plain"
    [ "$BACKTICK_CHECK_NO_STATS" = 1 ] || [ "$BACKTICK_CHECK_SYNTHETIC" = 1 ] && return
    [ -f "$package/state.json" ] || return
    # Never follow a link, and never block on a pipe or device.
    [ -L "$file" ] && return
    [ -e "$file" ] && [ ! -f "$file" ] && return
    umask 077
    printf . >> "$file"
}

if [ "$mode" = check ]; then
    # -N reads blocks, -d single bytes (2 ms and 1 s for 200 KB on Windows).
    # Bash 3.2 rejects -N with status 2 before it touches stdin.
    IFS= read -r -N 999999999 data 2>/dev/null
    [ $? -eq 2 ] && IFS= read -r -d '' data
    case "$data" in
        *'`'*|*u0060*) ;;
        *)
            # The plugin keeps no counters and has no session probe.
            [ "$launch" = --discover ] && exit 0
            case "$data" in
                *bth-probe-*) ;;
                *'"command"'*) count_plain 2>/dev/null; exit 0 ;;
            esac ;;
    esac
elif [ "$mode" != session ]; then
    exit 1
fi

in_workspace() {
    # -ef compares files, so C:\x, /c/x, letter case and links need no conversion.
    local dir=$1
    while [ -n "$dir" ]; do
        [ "$dir" -ef "$PWD" ] || [ "$dir" -ef "$CLAUDE_PROJECT_DIR" ] && return 0
        dir=${dir%/*}
    done
    return 1
}

find_python() {
    local name dir candidate missing=127
    local -a names directories
    case "$OSTYPE" in
        msys*|cygwin*|win32*) names=(python.exe py.exe) ;;
        *) names=(python3) ;;
    esac
    IFS=: read -r -a directories <<< "$PATH"
    for name in "${names[@]}"; do
        for dir in "${directories[@]}"; do
            case "$dir" in /*) ;; *) continue ;; esac
            case "$dir" in */[Ww]indows[Aa]pps*) continue ;; esac
            candidate="$dir/$name"
            [ -f "$candidate" ] && [ -x "$candidate" ] || continue
            in_workspace "$dir" && { missing=79; continue; }
            python=("$candidate")
            if [ "$name" = py.exe ]; then python+=(-3); fi
            return 0
        done
    done
    return "$missing"
}

run_guard() {
    if [ "${#python[@]}" -gt 0 ]; then
        # The installer already checked this interpreter.
        "${python[@]}" -I -X utf8 -B "$guard" "$@"
        return $?
    fi
    find_python || return
    "${python[@]}" -I -X utf8 -B -c '
import sys
if sys.version_info < (3, 11):
    sys.exit(78)
import runpy
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
' "$guard" "$@"
}

run_check() {
    if [ "$launch" = --python ]; then
        "${python[@]}" -I -X utf8 -B -S "${guard%/*}/hook_runtime.py" --claude "$guard"
    else
        run_guard --block-code=42
    fi
}

run_session() {
    local rc
    if [ "${#python[@]}" -gt 0 ]; then
        run_guard --self-test --installed
    else
        run_guard --self-test
    fi
    rc=$?
    # The declaration adds its general advice only to a status that explains nothing by itself.
    case "$rc" in
        78) echo '[backtick-check-hook] The backtick check is OFF (self-test code 78). It needs Python 3.11 or later. Tell the user to install one, then run install.py install --host claude in the folder where you unpacked the package.' ;;
        79) echo '[backtick-check-hook] The backtick check is OFF (self-test code 79). The only Python on PATH is inside the folder where this conversation was opened, and the plugin never runs a Python from there. Tell the user to open another folder, or to replace the plugin: run install.py install --host claude in the folder where you unpacked the package.' ;;
    esac
    return "$rc"
}

if [ "$mode" = check ]; then
    # A here-string saves a fork, which is slow on Windows. Its extra newline is valid JSON.
    run_check <<< "$data"
    rc=$?
    # Status 1 can mean that Bash found no room for its temporary file.
    if [ "$rc" -eq 1 ]; then
        printf '%s' "$data" | run_check
        rc=$?
    fi
    [ "$rc" -eq 42 ] && exit 2
    exit 0
else
    run_session
fi
