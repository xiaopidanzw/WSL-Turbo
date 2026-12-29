# Shared Bash router. The WSL process verifies every path against the mount ID.
_WSL_TURBO_ROOT="$(CDPATH= cd -- "${BASH_SOURCE[0]%/*}/.." && pwd -P)"

# Only an explicit force + recursive combination can skip rm's prompts.
function _wsl_turbo_rm_candidate {
    [[ ${WSL_TURBO_ENABLE_RM:-0} == 1 && ${WSL_TURBO_DISABLE_TRANSFERS:-0} != 1 &&
       $# -ge 2 && $# -le 4 ]] || return 1
    case $1 in
        -rf|-fr|-Rf|-fR) shift ;;
        -f|--force) [[ $2 == -r || $2 == -R || $2 == --recursive ]] || return 1; shift 2 ;;
        -r|-R|--recursive) [[ $2 == -f || $2 == --force ]] || return 1; shift 2 ;;
        *) return 1 ;;
    esac
    [[ ( $# == 1 && -n $1 && $1 != -* ) || ( $# == 2 && $1 == -- && -n $2 ) ]]
}

function _wsl_turbo_dispatch {
    local name=$1 arg candidate=0
    shift
    if [[ ${WSL_TURBO_DISABLE:-0} == 1 ]]; then
        command "$name" "$@"
        return
    fi
    if [[ $name == rm ]] && ! _wsl_turbo_rm_candidate "$@"; then
        if [[ ${WSL_TURBO_TRACE:-0} == 1 ]]; then printf 'wsl-turbo: system rm\n' >&2; fi
        command "$name" "$@"
        return
    fi
    if [[ "$PWD/" == /mnt/[a-z]/* ]]; then candidate=1; fi
    for arg in "$@"; do
        if [[ "$arg" == /* ]]; then
            if [[ "$arg/" != /mnt/[a-z]/* ]]; then
                candidate=0
                break
            fi
            candidate=1
        fi
    done
    if (( candidate )) && [[ $name == cp || $name == mv ]]; then
        # A same-volume rename of one file or directory is already cheap.
        # Preserve the utility's prompts and all non-default copy policies.
        if [[ ${WSL_TURBO_DISABLE_TRANSFERS:-0} == 1 ||
              ( $name == mv && $# -le 64 ) || $# -lt 2 ||
              ( $name == cp && $1 == -* && $1 != -- && $1 != -r && $1 != -R &&
                $1 != --recursive && $1 != -a && $1 != --archive ) ||
              ( $name == mv && $1 == -* && $1 != -- ) ]]; then
            candidate=0
        fi
    fi
    # Only worktree queries can benefit. Never route actions such as add,
    # commit, switch or config, and keep cheap index-only operations native.
    if (( candidate )) && [[ $name == git ]]; then
        local pos=1
        if [[ ${!pos-} == --no-pager ]]; then (( ++pos )); fi
        if [[ ${!pos-} == -C ]]; then (( pos+=2 )); fi
        case ${!pos-} in
            status) ;;
            diff)
                for arg in "$@"; do
                    case $arg in --cached|--staged|--no-index) candidate=0; break ;; esac
                done
                ;;
            *) candidate=0 ;;
        esac
    fi
    # Plain pipeline filters should not start a launcher. A second operand
    # also allows a direct search of a large Windows log without -r.
    if (( candidate )) && [[ $name == grep ]]; then
        local words=0
        candidate=0
        for arg in "$@"; do
            case $arg in
                --recursive|-r*|-[!-]*r*) candidate=1; break ;;
                --) candidate=1; break ;;
                -*) ;;
                *) (( ++words )); if (( words >= 2 )); then candidate=1; break; fi ;;
            esac
        done
    fi
    if (( candidate )) && [[ $name == rg ]]; then
        if [[ -n ${RIPGREP_CONFIG_PATH:-} || ( $# == 1 && ! -t 0 && ! /dev/stdin -ef /dev/null ) ]]; then
            candidate=0
        fi
        for arg in "$@"; do
            case $arg in
                --) break ;;
                --files|--help|--version|-V|-h) candidate=0; break ;;
            esac
        done
    fi
    # Names alone are already cheap on 9P. Keep native terminal columns and
    # avoid paying Python/Win32 startup costs for a plain ls or ls -1 | ... .
    if (( candidate )) && [[ $name == ls ]]; then
        local flags= color=0
        for arg in "$@"; do
            case $arg in
                --) break ;;
                --color=auto) color=1 ;;
                --color=never) color=0 ;;
                -[!-]*) flags+=${arg:1} ;;
            esac
        done
        if [[ $flags == *t* ]] || [[ $flags != *l* && (
            ( -t 1 && $flags != *1* ) ||
            ( $flags != *[SF]* && ( ! -t 1 || $color == 0 ) )
        ) ]]; then
            candidate=0
        fi
    fi
    # The function may have hidden a Bash hash-table or PATH override. Check
    # what this shell would actually execute before handing work to Python or
    # the Windows helpers. Unsupported/overridden programs stay in Bash.
    local selected=
    if (( candidate )); then
        if selected=$(type -P "$name") && [[ $selected == /* ]]; then
            case $name:$selected in
                rm:/usr/bin/rm|rm:/usr/bin/gnurm|\
                cp:/usr/bin/cp|cp:/usr/bin/gnucp|\
                mv:/usr/bin/mv|mv:/usr/bin/gnumv|\
                du:/usr/bin/du|find:/usr/bin/find|tree:/usr/bin/tree|\
                ls:/usr/bin/ls|grep:/usr/bin/grep|rg:/usr/bin/rg|git:/usr/bin/git) ;;
                *) selected= ;;
            esac
        else
            selected=
        fi
        if [[ -z $selected ]]; then candidate=0; fi
    fi
    if (( candidate )) && [[ -x /usr/bin/python3 && -r "$_WSL_TURBO_ROOT/src/routing.py" ]]; then
        if [[ $name == rm ]]; then
            if [[ -r "$_WSL_TURBO_ROOT/src/remove.py" &&
                  -x "$_WSL_TURBO_ROOT/bin/wsl-turbo-rm.exe" ]]; then
                WSL_TURBO_PROGRAM=$selected WSL_TURBO_RM_PROGRAM=$selected /usr/bin/python3 -IBS \
                    "$_WSL_TURBO_ROOT/src/remove.py" rm "$@"
                return
            fi
        elif [[ $name == cp || $name == mv ]]; then
            if [[ -r "$_WSL_TURBO_ROOT/src/transfer.py" &&
                  -x "$_WSL_TURBO_ROOT/bin/wsl-turbo-transfer.exe" ]]; then
                WSL_TURBO_PROGRAM=$selected /usr/bin/python3 -IBS \
                    "$_WSL_TURBO_ROOT/src/transfer.py" "$name" "$@"
                return
            fi
        elif [[ $name == du && -r "$_WSL_TURBO_ROOT/src/du.py" ]]; then
            WSL_TURBO_PROGRAM=$selected /usr/bin/python3 -IB \
                "$_WSL_TURBO_ROOT/src/du.py" "$@"
            return
        elif [[ $name != du && -r "$_WSL_TURBO_ROOT/src/commands.py" ]]; then
            WSL_TURBO_PROGRAM=$selected /usr/bin/python3 -IBS \
                "$_WSL_TURBO_ROOT/src/commands.py" "$name" "$@"
            return
        fi
    fi
    if [[ ${WSL_TURBO_TRACE:-0} == 1 ]]; then
        printf 'wsl-turbo: system %s\n' "$name" >&2
    fi
    command "$name" "$@"
}

if ! alias du &>/dev/null && ! declare -F du >/dev/null; then
    function du { _wsl_turbo_dispatch du "$@"; }
fi
if ! alias find &>/dev/null && ! declare -F find >/dev/null && type -P find >/dev/null; then
    function find { _wsl_turbo_dispatch find "$@"; }
fi
if ! alias tree &>/dev/null && ! declare -F tree >/dev/null && type -P tree >/dev/null; then
    function tree { _wsl_turbo_dispatch tree "$@"; }
fi
# Ubuntu aliases ls to 'ls --color=auto'. Keep the alias, including ll/la.
if ! declare -F ls >/dev/null && [[ -z ${BASH_ALIASES[ls]:-} || ${BASH_ALIASES[ls]:-} == 'ls --color=auto' ]]; then
    function ls { _wsl_turbo_dispatch ls "$@"; }
fi
if ! declare -F grep >/dev/null && type -P grep >/dev/null &&
        [[ -z ${BASH_ALIASES[grep]:-} || ${BASH_ALIASES[grep]:-} == 'grep --color=auto' ]]; then
    function grep { _wsl_turbo_dispatch grep "$@"; }
fi
if ! alias rg &>/dev/null && ! declare -F rg >/dev/null && type -P rg >/dev/null; then
    function rg { _wsl_turbo_dispatch rg "$@"; }
fi
if ! alias git &>/dev/null && ! declare -F git >/dev/null && type -P git >/dev/null; then
    function git { _wsl_turbo_dispatch git "$@"; }
fi
if ! alias cp &>/dev/null && ! declare -F cp >/dev/null && type -P cp >/dev/null; then
    function cp { _wsl_turbo_dispatch cp "$@"; }
fi
if ! alias mv &>/dev/null && ! declare -F mv >/dev/null && type -P mv >/dev/null; then
    function mv { _wsl_turbo_dispatch mv "$@"; }
fi
if ! alias rm &>/dev/null && ! declare -F rm >/dev/null && type -P rm >/dev/null; then
    function rm { _wsl_turbo_dispatch rm "$@"; }
fi
