# 更新记录 · Changelog

## v0.1.1 · 2026-12-29

- 提供 [Windows x64 完整 ZIP](https://github.com/xiaopidanzw/WSL-Turbo/releases/download/v0.1.1/WSL-Turbo-v0.1.1-windows-x64.zip)。解压后，在 WSL 的 Bash 里进入包含 `setup.py` 的目录，运行 `python3 setup.py install` 并重开 Bash。
- 安装器会先校验五个 Windows 程序，再更新 `~/.bashrc`。校验失败时保留现有配置，仍可卸载。发布页另附 ZIP 的 SHA-256 文件。
- 新增安装、升级和损坏文件测试。搜索工具仍需单独配置，命令路由和 `rm` 默认关闭的设置保持不变。

### English

- Download the [complete Windows x64 ZIP](https://github.com/xiaopidanzw/WSL-Turbo/releases/download/v0.1.1/WSL-Turbo-v0.1.1-windows-x64.zip). Extract it, open WSL Bash in the folder containing `setup.py`, run `python3 setup.py install` and reopen Bash.
- The installer checks all five Windows helpers before updating `~/.bashrc`. Failed checks leave your configuration intact and uninstall still works. The release includes a separate SHA-256 file for the ZIP.
- Added tests for installation, upgrades and damaged files. Search tools remain optional, command routing is unchanged and `rm` acceleration stays off by default.

## v0.1.0 · 2026-12-29

首个公开版本，适用于 Windows 11、本地 NTFS 和 WSL 2 Ubuntu 的 Bash 环境。

- `du`、`find`、`tree`、`ls` 支持常用目录查询。`grep` 和 `rg` 可使用本机 Windows 搜索工具。
- Git 工作区查询仍由 Linux Git 执行。符合条件时使用 Windows 文件扫描结果。
- 支持部分大文件、目录与批量 `cp` 及同盘批量 `mv`。Linux 路径继续使用系统命令。
- 实验性 `rm` 加速默认关闭。打开后，超出 32,768 项的目录整次回退。删除不可回滚。
- 提供 Windows x64 的五个辅助程序、SHA-256 清单和双语[安装说明](README.md)。第三方搜索工具需自行安装。

### English

First public release for Bash on WSL 2 Ubuntu with Windows 11 and local NTFS drives.

- Common `du`, `find`, `tree` and `ls` queries can use Windows directory scans. `grep` and `rg` can use locally installed Windows search tools.
- Linux Git handles working tree queries and can use file metadata collected on Windows.
- Selected large-file, recursive and batch copies and same-drive batch moves can use Windows helpers. Linux paths continue to use system commands.
- Experimental `rm` acceleration is off by default. When enabled, trees above 32,768 entries fall back as a whole. Deletion cannot be rolled back.
- Five Windows x64 helpers, SHA-256 checksums and an [installation guide](README.en.md) are available. Install optional third-party search tools separately.
