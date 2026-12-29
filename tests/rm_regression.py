"""Exercise the rm Bash entry and the shared NTFS transfer backend in a review copy."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from rm_backups import identity, inventory, require
from transfer_support import make_flat

SHELL = str(ROOT / "shell/du.bash")


def check_shell(helperless):
    # The native target is echo. No real rm is reachable through this PATH.
    script = r'''
        hash -p /bin/echo rm
        [[ $(type -P rm) == /bin/echo ]]
        (
            alias rm='rm -i'
            source "$0"
            [[ ${BASH_ALIASES[rm]} == 'rm -i' && -z $(declare -F rm) ]]
        )
        (
            function rm { echo custom; }
            source "$0"
            [[ $(rm) == custom ]]
        )
        source "$0"
        source "$0"
        declare -F rm >/dev/null
        probe() {
            local output
            output=$(rm -rf -- "missing sample" 2>&1)
            [[ $output == "$1-rf -- missing sample" ]]
        }
        trace=$'wsl-turbo: system rm\n'
        probe "$trace"
        export WSL_TURBO_ENABLE_RM=1
        WSL_TURBO_DISABLE=1 probe ""
        WSL_TURBO_DISABLE_TRANSFERS=1 probe "$trace"
        [[ $(command rm -rf -- "missing sample" 2>&1) == "-rf -- missing sample" ]]
        _WSL_TURBO_ROOT=$PWD
        [[ -r src/remove.py && -r src/routing.py && ! -e bin/wsl-turbo-rm.exe ]]
        probe "$trace"
    '''
    proc = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-ec", script, SHELL],
                          cwd=helperless, input=b"", capture_output=True, timeout=20,
                          env=dict(PATH="/dev/null", HOME=str(helperless), WSL_TURBO_TRACE="1"))
    require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", b""), "Bash rm routing failed")
    print("PASS rm alias, function, reload, opt-in, disable switches, bypass and missing helper", flush=True)


def make_entries(path, count):
    """Create an internally named tree whose entries include its root."""
    path.mkdir()
    for index in range(count - 1):
        (path / f"item-{index:03d}").write_bytes(b"generated")
    return inventory(path)


def run_shell(base, script, *args, env=None, path="/usr/bin:/bin", timeout=30):
    environment = dict(PATH=path, HOME=str(base), LC_ALL="C.UTF-8",
                       WSL_TURBO_TRACE="1", WSL_INTEROP=os.environ["WSL_INTEROP"])
    if env:
        environment.update(env)
    return subprocess.run(["/bin/bash", "--noprofile", "--norc", "-ec", script, SHELL, *args],
                          cwd=base, env=environment, input=b"", capture_output=True, timeout=timeout)


def check_rm_dispatch(base):
    """The helper exists here: exercise both routing paths and program overrides."""
    require((ROOT / "bin/wsl-turbo-rm.exe").is_file(), "missing built rm helper")
    system = b"wsl-turbo: system rm\n"
    # A hashed replacement is what Bash itself would execute. It must win both
    # before and after loading, at the native threshold and above the NTFS one.
    for before in (True, False):
        for size in (5, 129):
            tree = base / f"replaced-{int(before)}-{size}"
            original = make_entries(tree, size)
            script = ""
            if before:
                script += "hash -p /bin/echo rm\n"
                script += '[[ $(type -P rm) == /bin/echo && $(hash -t rm) == /bin/echo ]]\n'
                script += 'source "$0"\n'
            else:
                script += 'source "$0"\nhash -p /bin/echo rm\n'
            script += '[[ $(type -P rm) == /bin/echo && $(hash -t rm) == /bin/echo ]]\n'
            script += 'rm -rf -- "$1"\n'
            proc = run_shell(base, script, tree.name, env={"WSL_TURBO_ENABLE_RM": "1"})
            require((proc.returncode, proc.stdout, proc.stderr) ==
                    (0, f"-rf -- {tree.name}\n".encode(), system),
                    f"hashed replacement was not preserved (before={before}, entries={size})")
            require(inventory(tree) == original, "hashed replacement tree changed")

    tree = base / "manual-bypass"
    original = make_entries(tree, 129)
    proc = run_shell(base, 'source "$0"\nhash -p /bin/echo rm\ncommand rm -rf -- "$1"\n',
                     tree.name, env={"WSL_TURBO_ENABLE_RM": "1"})
    require((proc.returncode, proc.stdout, proc.stderr) ==
            (0, f"-rf -- {tree.name}\n".encode(), b""), "manual command bypass changed")
    require(inventory(tree) == original, "manual command bypass tree changed")

    tree = base / "alias"
    original = make_entries(tree, 129)
    proc = run_shell(base, "shopt -s expand_aliases\nalias rm='/bin/echo ALIAS'\nsource \"$0\"\n"
                     '[[ -z $(declare -F rm) ]] && rm -rf -- "$1"\n',
                     tree.name, env={"WSL_TURBO_ENABLE_RM": "1"})
    require((proc.returncode, proc.stdout, proc.stderr) ==
            (0, f"ALIAS -rf -- {tree.name}\n".encode(), b""), "alias was not preserved")
    require(inventory(tree) == original, "aliased tree changed")

    tree = base / "function"
    original = make_entries(tree, 129)
    script = ('function rm { echo CUSTOM "$@"; }\nsource "$0"\n'
              '[[ $(rm -rf -- "$1") == "CUSTOM -rf -- $1" ]]\n')
    proc = run_shell(base, script, tree.name, env={"WSL_TURBO_ENABLE_RM": "1"})
    require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", b""),
            "user function was not preserved")
    require(inventory(tree) == original, "function tree changed")

    # With the helper present, a small tree must still use GNU rm and a large
    # tree must use the Windows backend. Both delete only generated samples.
    for size, trace in ((5, system),
                        (129, b"wsl-turbo: NTFS rm tree (entries=129)\n")):
        tree = base / f"native-{size}"
        make_entries(tree, size)
        proc = run_shell(base, 'source "$0" && rm -rf -- "$1"', tree.name,
                         env={"WSL_TURBO_ENABLE_RM": "1"})
        require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", trace),
                f"wrong helper-present route for {size} entries")
        require(not os.path.lexists(tree), "generated tree still present")

    # Bash can hash a supported program while PATH puts a different rm first.
    # Native fallback must execute the hashed program, not resolve PATH again.
    fake = base / "fakebin"
    fake.mkdir()
    (fake / "rm").symlink_to("/bin/echo")
    for size, trace in ((5, system),
                        (129, b"wsl-turbo: NTFS rm tree (entries=129)\n")):
        tree = base / f"selected-{size}"
        make_entries(tree, size)
        proc = run_shell(base, 'hash -p /usr/bin/rm rm\nsource "$0"\nrm -rf -- "$1"\n',
                         tree.name, env={"WSL_TURBO_ENABLE_RM": "1"},
                         path=f"{fake}:/usr/bin:/bin")
        require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", trace),
                f"hashed supported program was re-resolved through PATH ({size} entries)")
        require(not os.path.lexists(tree), "generated tree still present")
    print("PASS rm program selection before/after load, bypass, alias, function, "
          "fallback and acceleration with helper", flush=True)


def check_transfers(base, *, fallback=False):
    # The portable control explicitly disables the backend. The review CLI
    # always requires the exact NTFS trace for every operation.
    env = dict(PATH="/usr/bin:/bin", HOME=str(base), LC_ALL="C.UTF-8",
               WSL_TURBO_TRACE="1", WSL_TURBO_ENABLE_RM="1")
    if fallback:
        env["WSL_TURBO_DISABLE_TRANSFERS"] = "1"
    else:
        env["WSL_INTEROP"] = os.environ["WSL_INTEROP"]
    engine = "system" if fallback else "NTFS"

    def transfer(route, *args):
        proc = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-ec",
                               'source "$0" && "$@"', SHELL, *args],
                              cwd=base, input=b"", capture_output=True, timeout=120, umask=0o022,
                              env=env)
        expected = f"wsl-turbo: {engine} {args[0] if fallback else route}\n".encode()
        require((proc.returncode, proc.stdout, proc.stderr) == (0, b"", expected),
                f"{route}: expected {engine} execution, exit={proc.returncode}")

    src = base / "flat"
    names = list(make_flat(src, 64))
    data, source_ids = inventory(src)
    require(len(data) == 65, "unexpected source inventory")
    all_ids = set(source_ids.values())
    for mode, option in (("tree", "-r"), ("archive", "-a"), ("copy", None)):
        out = base / mode
        if option:
            transfer("cp " + mode, "cp", option, "flat", mode)
        else:
            out.mkdir()
            transfer("cp copy", "cp", "--", *("flat/" + name for name in names), mode)
        copied, ids = inventory(out)
        require(copied == data and all_ids.isdisjoint(ids.values()), f"cp {mode}: content or identity mismatch")
        all_ids.update(ids.values())
        print(f"PASS {engine} cp {mode}, 64 independent files", flush=True)

    batch, moved = base / "copy", base / "moved"
    file_ids = {name: identity(batch / name) for name in names}
    moved.mkdir()
    transfer("mv move", "mv", "--", *("copy/" + name for name in names), "moved")
    require(not any(batch.iterdir()) and inventory(moved)[0] == data and
            all(identity(moved / name) == file_ids[name] for name in names),
            "mv: content or identity mismatch")
    require(inventory(src) == (data, source_ids) and not list(base.glob(".wsl-turbo-*")),
            "original source changed or temporary copy remained")
    print(f"PASS {engine} mv move, 64 file IDs preserved", flush=True)


def main():
    from rm_native import check_workspace
    check_workspace()
    require(len(sys.argv) == 1, "no arguments accepted")
    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    require(work.resolve() == work and not work.is_mount(), "invalid work directory")
    base = Path(tempfile.mkdtemp(dir=work, prefix="rm-regression-"))
    print("Retaining sample in work/" + base.name, flush=True)
    helperless = base / "helperless"
    (helperless / "src").mkdir(parents=True)
    for name in ("remove.py", "routing.py"):
        shutil.copyfile(ROOT / "src" / name, helperless / "src" / name)
    check_shell(helperless)
    check_rm_dispatch(base)
    check_transfers(base)


if __name__ == "__main__":
    main()
