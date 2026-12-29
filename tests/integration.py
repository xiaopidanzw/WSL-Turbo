"""Exercises install/uninstall and real Bash functions in a disposable HOME."""
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def check_missing_copytree():
    """Simulate an incomplete update without touching the active installation."""
    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="install check ") as tmp:
        base = Path(tmp)
        app = base / "app"
        home = base / "home"
        home.mkdir()
        rc = home / ".bashrc"
        before = b"# preserve this configuration\n"
        rc.write_bytes(before)
        env = {k: v for k, v in os.environ.items()
               if not k.startswith("WSL_TURBO_") and k not in ("BASH_ENV", "POSIXLY_CORRECT")}
        env.update(HOME=str(home), WSL_TURBO_TRACE="1", LC_ALL="C.UTF-8")
        for folder, pattern in (("shell", "*.bash"), ("src", "*.py")):
            (app / folder).mkdir(parents=True)
            for f in (ROOT / folder).glob(pattern):
                if f.name != "copytree.py":
                    shutil.copyfile(f, app / folder / f.name)
        shutil.copyfile(ROOT / "setup.py", app / "setup.py")
        (app / "bin").mkdir()
        for name in ("du", "walk", "transfer"):
            exe = f"wsl-turbo-{name}.exe"
            shutil.copy2(ROOT / "bin" / exe, app / "bin" / exe)

        result = subprocess.run([sys.executable, "-IB", str(app / "setup.py"), "install"],
                                cwd=base, env=env, capture_output=True, timeout=15)
        # A previously installed shell can still call the launcher when a
        # source file is missing. Both forms must decline before any writes.
        src = base / "src"
        src.mkdir()
        expected = {f"file {i}": str(i).encode() for i in range(40)}
        for name, data in expected.items():
            (src / name).write_bytes(data)
        attempts = []
        for option in ("-r", "-a"):
            out = base / ("out" + option)
            attempts.append((out, subprocess.run(
                ["bash", "--norc", "-c", 'source "$0" && cp "$@"',
                 str(app / "shell/du.bash"), option, "src", out.name],
                cwd=base, env=env, capture_output=True, timeout=30)))
        print("Incomplete install and active-shell copy exit codes:",
              result.returncode, *(p.returncode for _, p in attempts), flush=True)
        assert result.returncode == 1 and result.stderr == b"Incomplete WSL Turbo source tree.\n"
        assert rc.read_bytes() == before and list(home.iterdir()) == [rc]
        for out, p in attempts:
            assert (p.returncode, p.stdout, p.stderr) == (0, b"", b"wsl-turbo: system cp\n"), p
            assert {f.name: f.read_bytes() for f in out.iterdir()} == expected
        assert {f.name: f.read_bytes() for f in src.iterdir()} == expected
        assert not list(base.glob(".wsl-turbo-*"))


def check_command_selection(work):
    """A hashed replacement must win before and after the wrappers load."""
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="hash-selection ") as tmp:
        base = Path(tmp)
        (base / "src/sub").mkdir(parents=True)
        (base / "src/sub/file.txt").write_bytes(b"data\n")
        many = base / "srcmany"
        many.mkdir()
        for i in range(1, 66):
            (many / f"f{i}.txt").write_bytes(b"x")
        dest = base / "mvdest"
        dest.mkdir()
        env = {"PATH": "/usr/bin:/bin", "HOME": str(base), "LC_ALL": "C.UTF-8",
               "WSL_TURBO_TRACE": "1"}
        cases = [
            ("cp", "cp -r -- src cp-dest", b"-r -- src cp-dest\n"),
            ("mv", "mv -- srcmany/f*.txt mvdest/", None),
            ("du", "du -sh src", b"-sh src\n"),
            ("find", "find src -maxdepth 1 -name file.txt",
             b"src -maxdepth 1 -name file.txt\n"),
            ("tree", "tree -L 1 src", b"-L 1 src\n"),
            ("ls", "ls -l src", b"-l src\n"),
            ("grep", "grep -rnF data src", b"-rnF data src\n"),
            ("rg", "rg -nF data src", b"-nF data src\n"),
            ("git", "git status", b"status\n"),
        ]
        for before in (True, False):
            for name, invocation, expected in cases:
                if before:
                    script = (f"hash -p /bin/echo {name}\n"
                              f"[[ $(type -P {name}) == /bin/echo ]]\n"
                              'source "$0"\n')
                else:
                    script = ('source "$0"\n'
                              f"hash -p /bin/echo {name}\n"
                              f"[[ $(type -P {name}) == /bin/echo ]]\n")
                script += invocation + "\n"
                proc = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-ec", script,
                                       str(ROOT / "shell/du.bash")],
                                      cwd=base, env=env, input=b"", capture_output=True, timeout=30)
                assert proc.returncode == 0, (name, before, proc.returncode, proc.stderr)
                assert proc.stderr == f"wsl-turbo: system {name}\n".encode(), (
                    name, before, proc.stderr)
                if expected is None:
                    assert (proc.stdout.startswith(b"-- srcmany/f") and
                            proc.stdout.endswith(b" mvdest/\n")), (name, before, proc.stdout[:120])
                else:
                    assert proc.stdout == expected, (name, before, proc.stdout)
                assert not (base / "cp-dest").exists()
                assert not list(dest.iterdir())
                assert (base / "src/sub/file.txt").read_bytes() == b"data\n"
                assert len(list(many.glob("f*.txt"))) == 65
        print("Bash hash selection preserved for all wrapped commands", flush=True)


def main(home_parent="/var/tmp"):
    check_missing_copytree()
    check_command_selection(ROOT / "work")
    with tempfile.TemporaryDirectory(dir=home_parent) as tmp:
        rc = Path(tmp) / ".bashrc"
        before = (b"# user configuration\nalias ls='ls --color=auto'\nalias ll='ls -alF'\n"
                  b"alias grep='grep --color=auto'\n")
        rc.write_bytes(before)
        env = dict(os.environ, HOME=tmp, LANG="C.UTF-8", LC_ALL="C.UTF-8", TERM="xterm-256color")
        for key in ("WSL_TURBO_TRACE", "WSL_TURBO_DISABLE", "WSL_TURBO_DISABLE_TRANSFERS",
                    "WSL_TURBO_ENABLE_RM", "BASH_ENV"):
            env.pop(key, None)

        def setup(action):
            subprocess.run([sys.executable, "-IB", str(ROOT / "setup.py"), action],
                           env=env, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)

        def bash(script):
            subprocess.run(["bash", "--norc", "-ec", script], cwd=ROOT, env=env, check=True, timeout=30)

        setup("install")
        installed = rc.read_bytes()
        setup("install")
        assert rc.read_bytes() == installed and installed.startswith(before)
        assert installed.count(b"# >>> WSL Turbo du >>>") == 1
        bash(r'''
            source ~/.bashrc
            source ~/.bashrc
            for c in du find tree ls grep rg git cp mv rm; do declare -F "$c" >/dev/null; done
            [[ $(alias ls) == "alias ls='ls --color=auto'" ]]
            [[ $(alias ll) == "alias ll='ls -alF'" ]]
            [[ $(alias grep) == "alias grep='grep --color=auto'" ]]
            export WSL_TURBO_DISABLE=1 WSL_TURBO_TRACE=1
            [[ $(git --version 2>&1) == "$(command git --version 2>&1)" ]]
            for c in cp mv rm; do
                [[ $("$c" --version 2>&1) == "$(command "$c" --version 2>&1)" ]]
            done
            for c in du find tree ls; do
                [[ $("$c" src 2>&1) == "$(command "$c" src 2>&1)" ]]
            done
            for c in grep rg; do
                [[ $("$c" -n WT03 src/walk.cpp 2>&1) == "$(command "$c" -n WT03 src/walk.cpp 2>&1)" ]]
            done
            unset WSL_TURBO_DISABLE
            cd "$HOME"
            [[ $(git --version 2>&1 >/dev/null) == "wsl-turbo: system git" ]]
            for c in cp mv rm; do
                [[ $("$c" --version 2>&1 >/dev/null) == "wsl-turbo: system $c" ]]
            done
            if [[ $HOME == /mnt/* ]]; then
                # The review HOME is on NTFS. Force a native-only option
                # instead of assuming an ext4 working directory.
                for c in du find tree ls grep rg; do
                    [[ $("$c" --version 2>&1 >/dev/null) == "wsl-turbo: system $c" ]]
                done
            else
                for c in du find tree ls; do
                    [[ $("$c" 2>&1 >/dev/null) == "wsl-turbo: system $c" ]]
                done
                for c in grep rg; do
                    [[ $("$c" -n alias .bashrc 2>&1 >/dev/null) == "wsl-turbo: system $c" ]]
                done
            fi
        ''')
        bash(r'''
            function du { echo custom; }
            function tree { echo custom; }
            alias find='echo existing'
            alias ls='echo existing'
            alias grep='echo existing'
            alias git='echo existing'
            alias cp='cp -i'
            alias mv='mv -i'
            alias rm='rm -i'
            function rg { echo custom; }
            source shell/du.bash
            [[ $(du) == custom && $(tree) == custom ]]
            [[ $(rg) == custom ]]
            ! declare -F find >/dev/null
            ! declare -F ls >/dev/null
            ! declare -F grep >/dev/null
            ! declare -F git >/dev/null
            ! declare -F cp >/dev/null
            ! declare -F mv >/dev/null
            ! declare -F rm >/dev/null
        ''')
        bash(r'''
            function grep { echo custom; }
            function git { echo custom; }
            function cp { echo custom-copy; }
            function mv { echo custom-move; }
            function rm { echo custom-remove; }
            alias rg='echo existing'
            source shell/du.bash
            [[ $(grep) == custom ]]
            [[ $(git) == custom ]]
            [[ $(cp) == custom-copy && $(mv) == custom-move ]]
            [[ $(rm) == custom-remove ]]
            ! declare -F rg >/dev/null
        ''')
        bash(r'''
            PATH="$HOME/no-commands"
            source shell/du.bash
            if declare -F rg >/dev/null || declare -F grep >/dev/null || declare -F git >/dev/null; then exit 1; fi
            if declare -F cp >/dev/null || declare -F mv >/dev/null || declare -F rm >/dev/null; then exit 1; fi
        ''')
        # Only inspect parsing. Never run any delete or exec operation.
        sys.path.insert(0, str(ROOT / "src"))
        from search import Search
        from routing import Unsupported
        for action in ("-delete", "-exec", "-execdir", "-ok", "-fprint", "-fprintf"):
            try:
                Search([str(ROOT), action])
            except Unsupported:
                continue
            raise AssertionError(action + " accepted")
        from textsearch import Ripgrep, Grep
        for handler, args in ((Ripgrep, ["--pre", "cat"]), (Ripgrep, ["--pre=cat"]),
                              (Ripgrep, ["-L"]), (Ripgrep, ["--follow"]),
                              (Ripgrep, ["--ignore-file", "/dev/null"]),
                              (Grep, ["-R"]), (Grep, ["-rf", "/dev/null"]),
                              (Grep, ["-r", "--exclude-from=/dev/null"])):
            try:
                handler([*args, "WT03", str(ROOT)])
            except Unsupported:
                continue
            raise AssertionError(str(args) + " accepted")

        def terminal(command, turbo):
            load = "source ~/.bashrc; " if turbo else ""
            cmd = "bash --norc -ic " + shlex.quote(
                "alias ls='ls --color=auto'; alias ll='ls -alF'; alias grep='grep --color=auto'; " +
                load + 'eval "$(dircolors -b)"; \n' + command)
            return subprocess.run(["script", "-qec", cmd, "/dev/null"], env=env, cwd=ROOT,
                                  capture_output=True, timeout=20, check=True).stdout

        for cmd in ("ls -lah src", "ll shell", "ls src", "tree -L 1 src", "find src -name '*.py'",
                    "grep -rnF WT03 src", "rg --sort path WT03 src",
                    "printf 'one\\ntwo\\n' | grep one", "printf 'one\\ntwo\\n' | rg two"):
            assert terminal(cmd, True) == terminal(cmd, False), cmd
        rc.write_bytes(installed + b"# new user setting\n")
        setup("uninstall")
        assert rc.read_bytes() == before + b"# new user setting\n"
        print("Bash activation, aliases, bypass, read-only parser, terminal and uninstall OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["--review"]:
        sys.path.insert(0, str(ROOT / "tests"))
        from rm_native import check_workspace
        check_workspace()
        main(ROOT / "work")
    elif len(sys.argv) == 1:
        main()
    else:
        sys.exit("Expected no arguments or --review")
