# WSL Turbo

**简体中文** · [English](README.en.md) · [性能实测](BENCHMARKS.md) · [MIT 许可证](LICENSE)

[![CI](https://github.com/xiaopidanzw/WSL-Turbo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/xiaopidanzw/WSL-Turbo/actions/workflows/ci.yml) · **[下载 Windows x64 完整包](https://github.com/xiaopidanzw/WSL-Turbo/releases/download/v0.1.1/WSL-Turbo-v0.1.1-windows-x64.zip)** · [v0.1.1 发布说明](https://github.com/xiaopidanzw/WSL-Turbo/releases/tag/v0.1.1) · [更新记录](CHANGELOG.md)

在 WSL 2 的 Bash 里用熟悉的 Linux 命令，更快地处理 Windows 盘上的文件。

已在 Windows 11、WSL 2 Ubuntu 和本地 NTFS 上验证。**实验性 `rm` 加速默认关闭。**

想知道 D 盘哪些目录最占空间？安装后直接运行原来的命令。

```bash
cd /mnt/d
du -had1 | sort -hr
```

WSL Turbo 让 Windows 程序在本机 NTFS 上遍历目录，减少 WSL 逐个查询文件属性的开销。上面的 `du` 可以加速，管道右侧的 `sort` 仍在 Linux 里运行。换到 `~/projects` 等 Linux 目录时，继续使用系统命令。

在一组含 12,000 个文件的 Windows 目录测试中，这条管道的三轮中位耗时从 **3.55 秒降至 0.12 秒**。只有 16 个小文件时，耗时从 0.01 秒增加到 0.07 秒。[查看测试方法、Linux 对照和其他命令的结果](BENCHMARKS.md)。

[快速开始](#快速开始) · [命令支持](#命令支持) · [复制与移动](#复制与移动) · [可选的删除加速](#可选的删除加速) · [暂停与卸载](#暂停与卸载) · [常见问题](#常见问题)

## 快速开始

### 下载和安装

1. 下载 [WSL-Turbo-v0.1.1-windows-x64.zip](https://github.com/xiaopidanzw/WSL-Turbo/releases/download/v0.1.1/WSL-Turbo-v0.1.1-windows-x64.zip)。这一个文件已包含源码、五个 Windows 程序和校验清单。GitHub 自动生成的 **Source code** 压缩包仅供自行编译。
2. 把完整 ZIP 解压到只有可信账户可写的本地 NTFS 新目录。假设解压后 `setup.py` 位于 `D:\Tools\WSL-Turbo`，请按实际路径调整下面的 `cd`。
3. 在 WSL 的 Bash 里进入该目录，用普通用户执行安装命令。

```bash
cd "/mnt/d/Tools/WSL-Turbo"
python3 setup.py install
```

**重新打开 Bash 即可使用。请保留解压目录。** 无需 `sudo`、编译器或额外的 Python 包。安装器先校验五个程序的 SHA-256，再备份并更新 `~/.bashrc`。重复安装只维护一段加载配置。校验失败时，安装器会保留原配置，请重新下载并解压到新目录。

发布程序未签名。请从本仓库下载。需要在解压前核对整个 ZIP 时，可将文件的 SHA-256 与[发布页](https://github.com/xiaopidanzw/WSL-Turbo/releases/tag/v0.1.1)上的 `.sha256` 文件比较。包内校验用于发现损坏或版本混用。

### 检查是否生效

在新开的 Bash 中运行以下两条命令。第一条路径请替换成实际的安装目录。

```bash
WSL_TURBO_TRACE=1 du -sh "/mnt/d/Tools/WSL-Turbo/src"
WSL_TURBO_TRACE=1 du -sh /usr/bin
```

在受支持的挂载上，第一条应显示 `wsl-turbo: NTFS`，第二条应显示 `wsl-turbo: system du`。跟踪信息写到标准错误，不影响管道。只想试用当前窗口时，可以在项目根目录运行 `source ./shell/du.bash`，关闭窗口即可结束试用。直接加载脚本会跳过安装器的校验。

### 环境和可选功能

- 完整包适用于 Windows x64 和 WSL 2。需要 Bash、`/usr/bin/python3` 3.10+、WSL 互操作、默认的 `/mnt/<盘符>` 挂载和相应的 Linux 命令。`~/.bashrc` 应已存在，且是没有其他硬链接的普通文件，不接受符号链接。
- `tree` 和 `rg` 需要在 WSL 中装有相应工具。默认使用 Linux 的 `grep` 和 `rg`。如需搜索加速，先在 Windows 上准备 GNU grep（如 Git for Windows 自带的版本）或独立的 `rg.exe`，再在项目根目录用 Windows PowerShell 运行 `.\build.ps1 -SearchOnly`。两项可以单独启用。
- 安装不会替换系统程序，也不安装服务或驱动。

### 自行编译（可选）

使用 Git 克隆或解压 **Source code** 到单独的 Windows 目录。需要支持 C++20 和 Windows 文件 API 的 MinGW-w64 `g++.exe`，已验证 MSYS2 UCRT64。在 Windows PowerShell 中运行以下命令。

```powershell
Set-Location -LiteralPath 'D:\Tools\WSL-Turbo'
Get-Command g++.exe
.\build.ps1
```

脚本将五个程序写入 `bin/`，并尝试配置本机搜索工具。回到 WSL，在该目录执行 `python3 setup.py install` 并重开 Bash。自行编译的程序没有发布包的校验清单。

## 命令支持

只有下表中的部分用法会尝试加速。Bash 先检查参数和当前选中的程序，再由 Python 核对目标的实际路径、挂载编号和 DrvFs 信息。**判断依据是命令操作的路径。** 在 `~` 运行 `du -sh /mnt/d` 可以加速，在 `/mnt/d` 运行 `du -sh /home` 则使用 Linux 原版。

| 命令 | 适合加速的例子 | 常见的原版执行场景 |
| --- | --- | --- |
| `du` | `du -had1`、`du -sh src tests`、`du -B1 -d2` | `--apparent-size`、`--exclude`、`-L` |
| `find` | `find . -type f -iname '*.pdf'`、`find . -size +100M -print0` | 多起点、逻辑或、`-exec`、`-delete` |
| `tree` | `tree -L 3 -I node_modules`、`tree -an` | 通配符排除、跟随链接、`--du` |
| `ls` | `ls -lah`、`ls -lSh` | 普通多栏、只列名称、`-t`、`-R` |
| `grep` | `grep -rnI 'main' .`、`grep -rnF 'foo.bar' .` | 标准输入、正则表达式、多模式、`-R` |
| `rg` | `rg -n 'TODO' .`、`rg -i -g '*.py' 'timeout' .` | 标准输入、`--files`、`--json`、设置了 `RIPGREP_CONFIG_PATH` |
| `git` | `git status -sb`、`git diff --stat` | `diff --cached`、指定提交或文件、`add`、`commit`、`push` |
| `cp` | 大文件、`cp -r`、`cp -a`、批量复制 | 覆盖、合并、附加交互选项、涉及 Linux 盘 |
| `mv` | 同一 Windows 盘内将一批普通文件移入已有目录 | 改名、移动目录、跨盘 |
| `rm` | **默认关闭**，手动启用后仅考虑单个目录的强制递归删除 | 单文件、多目标、仅 `-r`、超限或含特殊文件 |

Linux 与 Windows 混合路径、含 `..` 的路径、通过符号链接指定的目标和嵌套挂载通常会使用原版。不支持的选项会交给原命令执行，**包括会修改文件的选项**。需要精确复现系统工具的行为时，在命令前加 `command`。

### 目录统计与文本搜索

- `du` 统计已分配的磁盘空间，默认对硬链接去重。`find -size` 按文件逻辑大小筛选。某些 NTFS 小文件显示占用 0 字节是可能的。扫描受限目录仍可能报错。
- `grep` 和 `rg` 优先把小任务留给 Linux。直接搜索单个文件时，从 16 MiB 开始尝试 Windows 搜索。`grep` 搜索带正则特殊字符的字面量时可用 `-F`。
- `rg` 先核对两端的候选文件列表。并行搜索的文件顺序可能变化，要求稳定顺序时用 `rg --sort path 'TODO' .`。
- Windows 搜索结果会先缓冲再输出。结果超过 16 MiB 或候选文件列表不一致时，可能付出两次扫描的代价。想尽快看到第一行时可用 `command grep` 或 `command rg`。

### Git 工作区查询

Git 始终由 WSL 里的 Git 执行。符合条件时，插件为本次查询接入 Git 的 fsmonitor 接口，由 Windows 读取文件属性。Git 自己决定哪些文件有改动，并可能更新 `.git/index` 中的缓存。插件不写入全局配置、仓库配置或钩子目录。

需要 Git 2.35+、普通的 `.git` 目录和至少 64 KiB 的索引。已有文件监视配置、稀疏检出、子模块或关联工作树等情况会使用原版。首次 `git status -s` 可能较慢，之后重复查询或只修改少量文件时更容易受益。开启跟踪后，`hit` 表示缓存命中，`recheck` 表示 Git 复查部分路径，`full` 表示全面检查。

## 复制与移动

| 操作 | 尝试加速的条件 |
| --- | --- |
| 单文件 `cp` 或 `cp -a` | 普通文件至少 16 MiB |
| 目录 `cp -r` 或 `cp -a` | 单个源目录，Windows 处理的部分至少 32 项或合计至少 16 MiB。也支持 `-R`、`--recursive` 和 `--archive` |
| 批量 `cp` | 同一目录中的普通文件，至少 64 个或合计至少 16 MiB |
| 批量 `mv` | 同一目录中的至少 64 个普通文件，目标在同一个 Windows 盘 |

批量操作最多 8,192 个源文件，目标目录必须已存在。`cp` 支持两个本机 NTFS 盘。所有加速操作都要求最终目标名可用。**遇到已存在的目标时，原版命令仍可能覆盖文件。** 需要询问时请使用 `cp -i` 或 `mv -i`。

目录复制先做只读预检。若 `project/cache` 含只读文件，插件可以把这个子树交给 GNU `cp`，同时让 Windows 复制旁边的普通目录。跟踪中出现 `+ GNU` 表示发生了这种分工。目录加速需要系统 `cp` 支持 `--parents` 和 `--update=none-fail`。目录联接、云占位文件或超限的目录可能导致整次回退。

- 目录先复制到目标旁的 `.wsl-turbo-*.partial`，校验完成后改名。获准写入后遇错不会从头重跑。若中断，请先检查提示的临时目录和最终目标，再决定如何重试。
- 批量操作逐项完成。中断时，已完成的项目会保留，强制终止可能留下 `.wsl-turbo-*.tmp`。
- `cp -a` 按默认 DrvFs 挂载下的 Linux 行为处理归档，不能保证保留 Windows ACL 或额外数据流。复制期间请勿改动源目录及临时目录。

## 可选的删除加速

**实验功能，默认关闭。** 开关只控制是否尝试加速。普通 `rm`、回退后的 `rm` 和开启跟踪时的 `rm` 都会实际删除文件，不会自动备份，也不会放入回收站。

只想检查目录是否符合条件时，在项目根目录运行下面的**只读预检**。它无需启用加速，也不会调用原版 `rm`。

```bash
python3 -IBS src/remove.py --check ./src
```

退出码 0 表示符合条件，1 表示不适用或预检失败。示例中的 `src` 通常低于门槛，返回 1 属于预期。真正删除时仍会重新预检。

```bash
export WSL_TURBO_ENABLE_RM=1   # 在当前窗口开启
unset WSL_TURBO_ENABLE_RM      # 恢复默认关闭
```

- 仅考虑单个普通目录的强制递归删除，如 `rm -rf`。含起点共 128 至 32,768 项，最多 128 层。超限时整条命令使用原版，不拆分目录。符号链接、多重硬链接、只读属性等也会导致回退。
- 盘根、当前目录、安装目录及后两者的祖先不走加速。**回退不提供防误删保护。**
- 删除开始后，出错或中断可能已删除部分文件，无法回滚。插件不会改用原版重试。请先核对剩余内容。

## 暂停与卸载

```bash
command du -had1 | sort -hr             # 仅本次绕过插件
export WSL_TURBO_DISABLE_TRANSFERS=1    # 暂停 cp、mv 和 rm 加速
unset WSL_TURBO_DISABLE_TRANSFERS       # 取消文件操作暂停
export WSL_TURBO_DISABLE=1              # 暂停所有加速
unset WSL_TURBO_DISABLE                 # 取消全局暂停
```

两个暂停开关都优先于 `WSL_TURBO_ENABLE_RM`。要移除自动加载，请先在 WSL 的项目根目录运行以下命令，再重开 Bash。之后可以删除项目文件夹。

```bash
python3 setup.py uninstall
```

## 常见问题

**为什么一直显示 `system du`？**

在项目根目录运行 `type -a du` 和 `type -P du`。前者可检查函数是否加载，后者可查看 Bash 实际选择的程序。插件保留已有的自定义别名、函数和替代程序。加速通常要求选中 `/usr/bin/<命令>`，`cp`、`mv`、`rm` 也接受相应的 `/usr/bin/gnu<命令>`。再检查 `bin/`、WSL 互操作和默认的 9P/DrvFs 挂载。自定义权限挂载可能禁用文件操作加速。

**如何升级或移动安装目录？**

将新版本完整包解压到新目录，在 WSL 进入该目录，重新执行 `python3 setup.py install` 并打开新 Bash。安装器会把加载路径改到新目录，无需先卸载旧版。确认新版本生效后即可移除旧目录。若此前配置过搜索加速，请在新目录重新运行 `.\build.ps1 -SearchOnly`。移动安装目录后也要重新运行安装命令。

自行编译时，在源码目录更新后重新运行 `.\build.ps1` 并重开 Bash。可用 `-SearchOnly`、`-GitOnly`、`-TransferOnly` 或 `-RmOnly` 单独更新一个模块。搜索程序不在 Windows PATH 中时，用 `-GrepExe` 或 `-RgExe` 指定可信的本地绝对路径。

**如何验证改动或反馈问题？**

参考[性能与复测指南](BENCHMARKS.md)核对原版和加速版的输出、退出码和耗时。反馈时请附上命令、跟踪结果、WSL 版本和文件系统类型，隐去私人路径与文件内容。源码按 [Bash 入口](shell/commands.bash)、[路径检查](src/routing.py)、[命令实现](src/) 和 [测试](tests/) 组织。

[测试指南](tests/README.md) · [参与贡献](CONTRIBUTING.md) · [行为准则](CODE_OF_CONDUCT.md) · [私下报告安全问题](SECURITY.md) · [提交普通问题](https://github.com/xiaopidanzw/WSL-Turbo/issues/new/choose)
