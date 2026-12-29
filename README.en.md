# WSL Turbo

[简体中文](README.md) · **English** · [Benchmarks](BENCHMARKS.md) · [MIT License](LICENSE)

[![CI](https://github.com/xiaopidanzw/WSL-Turbo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/xiaopidanzw/WSL-Turbo/actions/workflows/ci.yml) · [Download v0.1.0](https://github.com/xiaopidanzw/WSL-Turbo/releases/tag/v0.1.0) · [Changelog](CHANGELOG.md)

Use familiar Linux commands in WSL 2 Bash to work faster with files on Windows drives.

This first public release was tested on Windows 11, WSL 2 Ubuntu and local NTFS. **Experimental `rm` acceleration is off by default.**

Want to see what's taking up space on drive D? Run the same pipeline you already use.

```bash
cd /mnt/d
du -had1 | sort -hr
```

WSL Turbo lets a Windows helper walk local NTFS directories, reducing the number of file attribute queries that cross the WSL boundary. In this pipeline, `du` can use the helper while `sort` runs in Linux. Commands targeting Linux files, such as those in `~/projects`, use the system tools.

On a Windows directory tree with 12,000 files, the median time for this pipeline over three runs fell from **3.55 s to 0.12 s**. With just 16 small files, the time increased from 0.01 s to 0.07 s. [See the test method, Linux comparisons and results for other commands](BENCHMARKS.md).

[Quick start](#quick-start) · [Supported commands](#supported-commands) · [Copying and moving files](#copying-and-moving-files) · [Optional deletion acceleration](#optional-deletion-acceleration) · [Pausing and uninstalling](#pausing-and-uninstalling) · [Troubleshooting](#troubleshooting)

## Quick start

### 1. Check your environment

| Where | What you need |
| --- | --- |
| Windows | Windows 11 with local NTFS and PowerShell. Prebuilt helpers target Windows x64. Building from source also requires MinGW-w64 `g++.exe` with C++20 and Windows file API support. The tested toolchain is MSYS2 UCRT64. |
| WSL 2 | Tested on Ubuntu. Use Bash, Python 3.10+ at `/usr/bin/python3`, WSL interop, the default `/mnt/<drive>` mounts and the corresponding Linux utilities. Python uses only the standard library. |
| Optional tools | Install `tree` and `rg` in WSL if you use them. Accelerating `grep` also requires Windows GNU grep, such as the one bundled with Git for Windows. Accelerating `rg` also requires a standalone Windows `rg.exe`. The two search tools work independently. |

Clone or extract the project into a Windows folder writable only by accounts you trust. Replace `D:\Tools\WSL-Turbo` in the examples with your own path. Bash loads code from this folder at startup, so keep the complete checkout after installation.

### 2. Install the Windows helpers

Choose either option below. Both require the complete source tree, including `shell/`, `src/` and `setup.py`.

**Option A · Use prebuilt helpers**

1. Download and extract **Source code (zip)** from the [v0.1.0 release](https://github.com/xiaopidanzw/WSL-Turbo/releases/tag/v0.1.0). Download all five `wsl-turbo-*.exe` files and `SHA256SUMS.txt` from the same release.
2. Create `bin/` next to `setup.py` and put all six files there. Run the check below in WSL from the project root. All five entries should say `OK`. The executables are unsigned. Stop if verification fails.

```bash
(cd bin && sha256sum --check --strict SHA256SUMS.txt)
```

For optional search acceleration, run `.\build.ps1 -SearchOnly` from the project root in Windows PowerShell. This uses your local search tools without a compiler. Continue to step 3.

**Option B · Build from source in Windows PowerShell**

```powershell
Set-Location -LiteralPath 'D:\Tools\WSL-Turbo'
Get-Command g++.exe
.\build.ps1
```

The script builds five native helpers in `bin/`. It also tries to record the path to `grep.exe` and copy `rg.exe`. If either optional tool is missing, the corresponding Linux search command remains available. Building the `rm` helper leaves deletion acceleration disabled.

### 3. Try it in WSL Bash

```bash
cd /mnt/d/Tools/WSL-Turbo
source ./shell/du.bash
WSL_TURBO_TRACE=1 du -sh ./src
WSL_TURBO_TRACE=1 du -sh /usr/bin
```

On a supported mount, the first `du` should report `wsl-turbo: NTFS` and the second should report `wsl-turbo: system du`. Trace messages go to standard error, so you can still pipe the command's output.

For a one-session trial, stop here. Closing the shell ends the trial.

### 4. Load automatically in new Bash sessions

Run this in the same WSL project directory as your regular user, then open a new shell.

```bash
python3 setup.py install
```

Before making a change, the installer backs up `~/.bashrc` and then writes a marked block. Reinstalling updates the same block. The file must already exist and be a regular file with no other hard links. Symlinks are rejected. Installation needs no `sudo` and leaves system binaries intact. There are no services or drivers to install.

## Supported commands

Only a subset of each command can use a helper. Bash checks the arguments and the executable selected by the shell. Python verifies the resolved path, mount ID and DrvFs mapping. **The target path determines the route.** From `~`, `du -sh /mnt/d` can use the Windows helper. From `/mnt/d`, `du -sh /home` still uses Linux `du`.

| Command | Examples eligible for acceleration | Common cases handled by the system tool |
| --- | --- | --- |
| `du` | `du -had1`, `du -sh src tests`, `du -B1 -d2` | `--apparent-size`, `--exclude`, `-L` |
| `find` | `find . -type f -iname '*.pdf'`, `find . -size +100M -print0` | Multiple roots, logical OR, `-exec`, `-delete` |
| `tree` | `tree -L 3 -I node_modules`, `tree -an` | Wildcard exclusions, following links, `--du` |
| `ls` | `ls -lah`, `ls -lSh` | Plain columns, names only, `-t`, `-R` |
| `grep` | `grep -rnI 'main' .`, `grep -rnF 'foo.bar' .` | Standard input, regular expressions, multiple patterns, `-R` |
| `rg` | `rg -n 'TODO' .`, `rg -i -g '*.py' 'timeout' .` | Standard input, `--files`, `--json`, a configured `RIPGREP_CONFIG_PATH` |
| `git` | `git status -sb`, `git diff --stat` | `diff --cached`, file or revision arguments, `add`, `commit`, `push` |
| `cp` | Large files, `cp -r`, `cp -a`, batch copies | Overwrites, merges, interactive options, Linux paths |
| `mv` | A batch of regular files into an existing directory on the same Windows drive | Renames, moving directories, moving between drives |
| `rm` | **Off by default.** When enabled, only forced recursive removal of one directory is eligible | Single files, multiple targets, `-r` alone, oversized trees or special files |

Mixed Linux and Windows paths, paths containing `..`, symlink operands and nested mounts generally use the system tool. Unsupported options are passed through to the original command, **including options that modify files**. Prefix the command with `command` whenever you need the exact behavior of the system utility.

### Disk usage and text search

- `du` reports allocated disk space and counts hard links once by default. `find -size` uses logical file size. Some small NTFS files may show zero allocated bytes. Inaccessible directories can still produce errors.
- `grep` and `rg` favor Linux for small searches. A directly specified file must be at least 16 MiB to qualify. Use `grep -F` to search for literal text containing regex metacharacters.
- `rg` compares the candidate file lists on both sides first. Parallel results can arrive in a different order. For predictable file order, use `rg --sort path 'TODO' .`.
- The Windows search path buffers matches before printing. A result larger than 16 MiB or disagreement over file lists may lead to a second scan. For the earliest possible first line, use `command grep` or `command rg`.

### Git working tree queries

Git always runs in WSL. For eligible queries, the plugin uses Git's fsmonitor interface for that invocation to collect file attributes on Windows. Git decides which files have changed and may update its cache in `.git/index`. The plugin leaves the global config, repository config and hooks directory untouched.

This requires Git 2.35+, a regular `.git` directory and an index of at least 64 KiB. Existing file monitors, sparse checkouts, submodules and linked worktrees can cause a fallback. The first `git status -s` can take longer. Repeated queries and small edits tend to benefit most. In a trace, `hit` means the cached summary matched, `recheck` asks Git to check a subset of paths and `full` requests a full check.

## Copying and moving files

| Operation | Conditions for trying the Windows helper |
| --- | --- |
| Single-file `cp` or `cp -a` | A regular file of at least 16 MiB |
| Directory `cp -r` or `cp -a` | One source directory, with at least 32 entries or 16 MiB handled by Windows. Also accepts `-R`, `--recursive` and `--archive` |
| Batch `cp` | Regular files from one directory, at least 64 files or 16 MiB in total |
| Batch `mv` | At least 64 regular files from one directory, on the same Windows drive as the destination |

Batches are limited to 8,192 source files and require an existing destination directory. `cp` can span two local NTFS drives. Acceleration requires unused final names. **The original command may overwrite existing files on fallback.** Use `cp -i` or `mv -i` if you need a prompt.

Directory copies start with a read-only scan. If `project/cache` contains a read-only file, GNU `cp` can handle that subtree while Windows copies ordinary sibling directories. Look for `+ GNU` in the trace. Directory acceleration requires system `cp` support for `--parents` and `--update=none-fail`. Junctions, cloud placeholders or a tree exceeding the limits may cause the entire operation to fall back.

- Directory copies use a sibling `.wsl-turbo-*.partial` directory and rename it after validation. Once writes are authorized, an error will stop the operation without starting over. After an interruption, inspect the reported temporary directory and final destination before retrying.
- Batches finish one item at a time. Completed items remain in place after interruption. Forced termination can leave `.wsl-turbo-*.tmp` files.
- `cp -a` follows Linux archive behavior on a default DrvFs mount. Preservation of Windows ACLs or alternate data streams is not guaranteed. Avoid modifying the source or staging directory during a copy.

## Optional deletion acceleration

**Experimental and off by default.** The switch only controls acceleration. Regular `rm`, a fallback to the system `rm` and a traced `rm` all delete files. There is no automatic backup or Recycle Bin.

To inspect eligibility, run this **read-only check** from the project root. It works with acceleration disabled and never invokes the system `rm`.

```bash
python3 -IBS src/remove.py --check ./src
```

Exit status 0 means the directory qualifies. Status 1 means it is ineligible or the check failed. The example `src` directory is usually below the threshold, so 1 is expected. An actual removal always checks again.

```bash
export WSL_TURBO_ENABLE_RM=1   # Enable for this shell
unset WSL_TURBO_ENABLE_RM      # Return to the default
```

- Only forced recursive removal of a single ordinary directory, such as `rm -rf`, qualifies. The tree must contain 128 to 32,768 entries including its root, with at most 128 levels. Larger trees go to the original command in one piece. Symlinks, multiple hard links or read-only attributes can also cause a fallback.
- Drive roots, the current directory, the installation directory and their ancestors are excluded from acceleration. **Fallback does not prevent accidental deletion.**
- Once deletion begins, a failure or interruption can leave a partially deleted tree. There is no rollback or retry with the system command. Check what remains before taking further action.

## Pausing and uninstalling

```bash
command du -had1 | sort -hr             # Bypass once
export WSL_TURBO_DISABLE_TRANSFERS=1    # Pause cp, mv and rm acceleration
unset WSL_TURBO_DISABLE_TRANSFERS       # Lift the file operation pause
export WSL_TURBO_DISABLE=1              # Pause all acceleration
unset WSL_TURBO_DISABLE                 # Lift the global pause
```

Both pause switches take precedence over `WSL_TURBO_ENABLE_RM`. To remove automatic loading, run this from the project root in WSL and reopen Bash. You can then remove the project folder.

```bash
python3 setup.py uninstall
```

## Troubleshooting

**Why do I always see `system du`?**

Run `type -a du` and `type -P du` in the project root. The first shows whether the function loaded. The second shows the executable Bash selected. The plugin respects existing custom aliases, functions and alternate executables. It normally requires `/usr/bin/<command>`. For `cp`, `mv` and `rm` it also accepts the corresponding `/usr/bin/gnu<command>`. Check `bin/`, WSL interop and the default 9P/DrvFs mount. Custom permission options can disable acceleration for file operations.

**How do I rebuild after an update?**

For prebuilt helpers, update the sources, binaries and checksums to the same release, verify them and reopen Bash. For a source build, update in place, rerun `.\build.ps1` and reopen Bash. To update one module, choose one of `-SearchOnly`, `-GitOnly`, `-TransferOnly` or `-RmOnly`. If search tools are missing from the Windows PATH, supply trusted local absolute paths with `-GrepExe` or `-RgExe`. After moving the project, rerun `python3 setup.py install` from its new location.

**How can I verify a change or report a problem?**

Use the [benchmark and verification guide](BENCHMARKS.md) to compare output, exit status and elapsed time with the original command. Include the command, trace, WSL version and filesystem type in a report. Redact private paths and file contents. To explore the code, start with the [Bash entry point](shell/commands.bash), [path checks](src/routing.py), [command implementations](src/) and [tests](tests/).

[Test guide](tests/README.md) · [Contributing](CONTRIBUTING.md) · [Code of conduct](CODE_OF_CONDUCT.md) · [Report a security issue privately](SECURITY.md) · [Open an issue](https://github.com/xiaopidanzw/WSL-Turbo/issues/new/choose)
