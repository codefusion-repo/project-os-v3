# Sourced by the Bash startup hook with the central checkout and launcher paths.
project_os_native_path() {
    local provider="$HOME/.local/share/project-os-v3/providers"
    local directory
    for directory in "$provider/supabase" "$provider/npm/bin" "$provider/node/bin"; do
        case ":${PATH:-}:" in *":$directory:"*) ;; *) PATH="$directory${PATH:+:$PATH}" ;; esac
    done
    for directory in "$2" "$HOME/.local/bin" "$1/local-bridge/.venv/bin"; do
        case ":${PATH:-}:" in *":$directory:"*) ;; *) PATH="${PATH:+$PATH:}$directory" ;; esac
    done
    export PATH
}
project_os_native_path "$@"
unset -f project_os_native_path
