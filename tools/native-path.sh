# Sourced by the Bash startup hook with the central checkout and launcher paths.
project_os_native_path() {
    local provider="$HOME/.local/share/project-os-v3/providers"
    local directory
    # The root-owned /usr/local/sbin/luchtar is a private administrative entry.
    # The user launcher must resolve before it without duplicating PATH entries.
    if [ -x "$2/luchtar" ]; then
        local rest=":${PATH:-}:"
        while [[ "$rest" == *":$2:"* ]]; do rest="${rest//":$2:"/:}"; done
        rest="${rest#:}"
        rest="${rest%:}"
        PATH="$2${rest:+:$rest}"
    fi
    for directory in "$provider/aws/bin" "$provider/oci/cli-bin" "$provider/gcloud/bin" "$provider/gradle/bin" "$provider/unity/bin" "$provider/android/platform-tools" "$provider/android/cmdline-tools/latest/bin" "$provider/jdk/bin" "$provider/flutter/bin" "$provider/supabase" "$provider/npm/bin" "$provider/node/bin"; do
        case ":${PATH:-}:" in *":$directory:"*) ;; *) PATH="$directory${PATH:+:$PATH}" ;; esac
    done
    for directory in "$2" "$HOME/.local/bin" "$1/local-bridge/.venv/bin"; do
        case ":${PATH:-}:" in *":$directory:"*) ;; *) PATH="${PATH:+$PATH:}$directory" ;; esac
    done
    export PATH
    if [ -x "$provider/jdk/bin/javac" ]; then
        export JAVA_HOME="$provider/jdk"
    elif [ "${JAVA_HOME:-}" = "$provider/jdk" ]; then
        unset JAVA_HOME
    fi
    if [ -x "$provider/android/cmdline-tools/latest/bin/sdkmanager" ]; then
        export ANDROID_HOME="$provider/android" ANDROID_SDK_ROOT="$provider/android"
    else
        [ "${ANDROID_HOME:-}" != "$provider/android" ] || unset ANDROID_HOME
        [ "${ANDROID_SDK_ROOT:-}" != "$provider/android" ] || unset ANDROID_SDK_ROOT
    fi
}
project_os_native_path "$@"
unset -f project_os_native_path
