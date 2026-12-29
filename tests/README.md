# 测试指南 · Test guide

[中文使用说明](../README.md) · [English guide](../README.en.md) · [基准测试 / Benchmarks](../BENCHMARKS.md)

## 默认只读检查 · Read-only checks

在项目根目录启动 Linux 或 WSL 的 Bash。需要 Python 3.10+ 和 GNU grep。无需编译 Windows 程序，也无需修改 `~/.bashrc`。

Run from the repository root in Linux or WSL Bash with Python 3.10+ and GNU grep. This works without Windows helpers or changes to `~/.bashrc`.

```bash
python3 -IBS tests/run_checks.py
```

入口在内存中编译 Python 源码，用 `bash -n` 检查 Bash 入口，然后依次执行以下五个测试。任一失败都会返回非零退出码。它不会创建测试样本或调用真实的删除程序。

The runner compiles Python sources in memory, checks the shell scripts with `bash -n` and runs the five suites below. A failure returns a nonzero exit code. It creates no fixtures and runs no real deletion command.

| 测试 / Suite | 内容 / Coverage |
| --- | --- |
| [grep_readonly.py](grep_readonly.py) | 二进制命中、空字节及输出检查 / Binary matches, NUL handling and output checks |
| [rg_readonly.py](rg_readonly.py) | 搜索候选列表、输出缓冲及管道 / Candidate files, buffering and pipes |
| [git_monitor.py](git_monitor.py) | Git 文件监视协议和回退 / Git monitor protocol and fallback |
| [rm_safety.py](rm_safety.py) | 参数筛选、路径约束和模拟删除协议 / Argument selection, paths and simulated removal |
| [test_rm_scale.py](test_rm_scale.py) | 使用替身验证规模选择与路由 / Scale selection and routing with test doubles |

## WSL 实机验证 · WSL checks

按使用说明构建或安装对应版本的程序。使用普通用户，在默认 DrvFs 挂载的本地 NTFS 项目目录操作。下列命令只读取已有目录。`src` 较小，预检返回 1 属于预期。

Install the matching helpers first. Run as a regular user from the checkout on a local NTFS drive with the default DrvFs mount. These commands only read existing directories. The small `src` tree normally returns 1 from the eligibility check.

```bash
python3 -IBS tests/performance.py --directory ./src --only du --repeats 3
python3 -IBS tests/benchmark.py ./src
python3 -IBS src/remove.py --check ./src
```

[benchmark.py](benchmark.py) 对指定目录做三次 `du` 扫描。它要求 Windows 加速生效。[performance.py](performance.py) 使用 `--directory` 可对照已有目录，添加 `--pattern` 会读取文件内容。省略 `--directory` 时会创建临时文件。输出中的 `system` 表示原版，`NTFS` 表示 Windows 程序，`DIFF` 表示结果存在差异。

[benchmark.py](benchmark.py) runs three `du` scans of the given directory and requires Windows acceleration. With `--directory`, [performance.py](performance.py) compares an existing directory. Adding `--pattern` searches file contents. Omitting `--directory` generates fixtures. Look for `system` for the original tool, `NTFS` for Windows and `DIFF` for a mismatch.

## 会写入的测试 · Tests that write files

以下测试会创建文件，部分还会移动或删除样本。仅在可丢弃的项目副本中运行。请为项目 `work/`、`/tmp` 或 `/var/tmp` 预留空间。部分测试会保留日志和样本，失败后先检查提示的目录。

These tests create files. Some also move or delete fixtures. Use a disposable checkout and leave space in `work/`, `/tmp` or `/var/tmp`. Some suites retain logs and data. Inspect the reported directory after a failure.

| 测试 / Suite | 行为与条件 / Behavior and requirements |
| --- | --- |
| [test_install.py](test_install.py) | 运行 `python3 -IBS tests/test_install.py`，在临时 HOME 中用模拟程序验证 ZIP 安装、升级、校验失败和卸载。 / Tests ZIP installation, upgrades, verification failures and uninstall in a temporary HOME. The helper fixtures are never executed. |
| [test_rm_native.py](test_rm_native.py) | 用临时目录、真实 Linux 复制和移动测试工具，删除后端用替身。CI 单独运行。 / Temporary files, real Linux copies and moves, simulated removal worker. Runs separately in CI. |
| [check.py](check.py) · [compare.py](compare.py) | 创建 Windows 与 Linux 样本，比较目录命令的输出、错误和退出码。需要 `tree`。 / Generate Windows and Linux trees for directory comparisons. Install `tree` for the full set. |
| [integration.py](integration.py) | 临时 HOME、安装卸载、别名、实际 Bash 命令和终端。需要完整构建及搜索工具。 / Temporary HOME, install, uninstall, aliases and terminal behavior. Requires the full build and search tools. |
| [content.py](content.py) · [content_performance.py](content_performance.py) | 生成文本、二进制文件或大日志，需两端的搜索工具。 / Generate text, binary and log fixtures. Requires search tools on both sides. |
| [git_compare.py](git_compare.py) · [git_performance.py](git_performance.py) | 用 [git_support.py](git_support.py) 创建临时仓库和索引。 / Create disposable repositories and indexes. |
| [transfer_compare.py](transfer_compare.py) · [transfer_hybrid.py](transfer_hybrid.py) · [transfer_safety.py](transfer_safety.py) | 使用 [transfer_support.py](transfer_support.py) 做真实复制、移动、冲突和中断检查。 / Real copies, moves, conflicts and interrupted operations. |
| [transfer_performance.py](transfer_performance.py) · [transfer_tree_performance.py](transfer_tree_performance.py) | 做真实传输。混合目录测试另需 `--windows-python` 指向 Windows Python 3.11+ 的 WSL 路径。 / Real transfers. For mixed trees, pass the WSL path of Windows Python 3.11+ with `--windows-python`. |
| [transfer_drives.py](transfer_drives.py) | `--peer` 指向另一个本地 NTFS 盘上的专用目录，将在两盘创建样本。 / Use a dedicated `--peer` directory on a second local NTFS drive. Creates fixtures on both drives. |

## 删除测试 · Removal tests

**`WSL_TURBO_TRACE=1` 会实际执行命令，关闭加速也会执行系统 `rm`。请勿拿个人文件测试。**

**Tracing still executes the command. Disabling acceleration still permits system `rm` to delete files. Use disposable fixtures only.**

- [rm_tree.cpp](rm_tree.cpp) 在内存中模拟目录遍历。编译会写入可执行文件。 / Simulates traversal in memory. Compilation writes a test executable.
- [rm_review.py](rm_review.py) 是 Windows 实机测试入口。它需要 WSL 能在 PATH 中找到可信的 `g++.exe`，会在 `work/rm-review-*/` 保留独立副本和日志。 / The WSL review driver requires trusted Windows `g++.exe` on PATH. It retains a separate copy and logs under `work/rm-review-*/`.
- `--suite safety`、`regression` 和 `integration` 分别检查真实删除、回退和 Shell 集成。[rm_native.py](rm_native.py)、[rm_interrupt.py](rm_interrupt.py)、[rm_peer.cpp](rm_peer.cpp) 和 [rm_regression.py](rm_regression.py) 是内部组件。 / These suites exercise removal, fallback and shell integration respectively. Run the internal components through the review driver.
- [rm_backups.py](rm_backups.py) 及 [rm_scale.py](rm_scale.py) 的测试会实际删除生成的副本。规模测试通过 `rm_review.py --suite smoke` 等入口运行。`large` 与 `limit` 可能耗时数小时。 / Backup and scale tests delete generated copies. Run scale suites through the review driver. The largest suites may take hours.

性能复测另见[样本和计时方法](../BENCHMARKS.md)。CI 不运行真实目录删除或性能基准。

See [fixture and timing details](../BENCHMARKS.md). CI excludes real recursive removal tests and performance benchmarks.
