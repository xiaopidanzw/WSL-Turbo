# 参与贡献 · Contributing

[中文使用说明](README.md) · [English guide](README.en.md) · [测试指南 / Tests](tests/README.md) · [行为准则 / Conduct](CODE_OF_CONDUCT.md)

## 先复现问题

普通问题请用 [Issue 表单](https://github.com/xiaopidanzw/WSL-Turbo/issues/new/choose)。提供版本、挂载类型、最小示例以及原版与插件的输出和退出码。请用虚构的路径和内容。涉及越界读写、误删或敏感信息泄露时，按[安全策略](SECURITY.md)私下报告。

只读命令可以像下面这样核对。在 WSL 2 的项目根目录执行，先按 README 完成构建或安装发布版程序。

```bash
source ./shell/du.bash
WSL_TURBO_TRACE=1 du -sh ./src
echo "$?"
command du -sh ./src
echo "$?"
```

`WSL_TURBO_TRACE=1` 仍会执行原命令。涉及复制、移动或删除时只用可丢弃的样本，不要在真实目录重复执行。

## 准备改动

1. 从公开仓库的 `main` 新建分支，一个 PR 聚焦一个问题。提交前检查差异，移除本机路径、令牌、日志和构建产物。
2. Python 保持 3.10+ 标准库兼容。修改 Windows 程序时用支持 C++20 的 MinGW-w64 在 PowerShell 运行 `.\build.ps1`。测试无需修改自己的 `~/.bashrc`。
3. 先运行 `python3 -IBS tests/run_checks.py`。按[测试指南](tests/README.md)补充对应回归测试，验证 Windows 挂载、Linux 路径及不支持参数的回退。文件操作还需覆盖目标冲突、失败和中断。
4. 在 PR 中列出实际执行的测试、结果和未验证的环境。行为变化请同步更新中英文说明。性能结论请按[基准方法](BENCHMARKS.md)说明样本规模、执行顺序、缓存和中位耗时。

在干净的 Git 检出目录中用 PowerShell 执行下列命令可复现 CI 打包。需要 Windows Python 3.10+。两个输出目录必须尚不存在。打包脚本从 Git 的 `HEAD` 读取已提交的源码，从独立构建目录读取五个程序和校验清单，把完整 ZIP 及其 SHA-256 文件写到 `work/release/`。不打包本地搜索工具。

```powershell
.\build.ps1 -PackageDirectory ./work/windows-x64
python -IBS tools/package_release.py
```

## Reproduce the issue

Use the [issue forms](https://github.com/xiaopidanzw/WSL-Turbo/issues/new/choose) for ordinary bugs. Include the version, mount type, a minimal example, output and exit status with and without the plugin. Replace real paths and data with synthetic examples. For unexpected access, data loss or exposure, follow the [security policy](SECURITY.md).

The example above compares a read-only operation from the project root in WSL 2. Install or build the helpers first. Tracing still executes the command. Reproduce writes, moves and removals only on disposable data.

## Prepare a change

1. Branch from the public `main` and keep each PR focused. Check the diff for private paths, credentials, logs and build output.
2. Use the Python 3.10+ standard library. For Windows changes, run `.\build.ps1` in PowerShell with a C++20 MinGW-w64 toolchain. Tests do not require editing your own `~/.bashrc`.
3. Run `python3 -IBS tests/run_checks.py` first. Use the [test guide](tests/README.md) to choose regression tests. Check Windows mounts, Linux paths and unsupported arguments. For file operations, cover collisions, failure and interruption.
4. Describe the tests you ran, the results and any untested environments. Update both READMEs when behavior changes. For performance claims, follow the [benchmark method](BENCHMARKS.md) and include sample size, run order, cache conditions and median times.

To reproduce CI packaging, run the PowerShell commands above in a clean Git checkout with Windows Python 3.10+. Both output directories must be new. The packager combines committed sources from `HEAD` with the five helpers and their manifest from the isolated build directory. It writes the complete ZIP and its SHA-256 file to `work/release/` and excludes local search tools.
