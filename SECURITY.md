# 安全报告 · Security policy

[通过 GitHub 私下报告 / Report privately on GitHub](https://github.com/xiaopidanzw/WSL-Turbo/security/advisories/new)

## 哪些问题需要私下报告

如果发现程序处理了指定范围以外的文件、意外覆盖或删除数据、错误处理链接，或泄露了文件内容，请使用上方入口。请勿在公开 Issue、PR 或日志中贴出敏感细节。如果入口不可用，可开一个仅请求私下联系方式的 Issue。

- 附上版本或提交号、Windows 与 WSL 版本、发行版、文件系统及挂载选项。
- 说明命令、预期行为、实际影响和是否启用了 `WSL_TURBO_ENABLE_RM`。只提供脱敏的复现步骤或一次性目录结构。请勿发送真实文件、账户信息或令牌。
- 若已经丢失数据，请停止操作并保留现状。无需为了提供日志再次执行命令。`WSL_TURBO_TRACE=1` 会实际执行。`rm` 加速默认关闭，系统 `rm` 仍会删除文件。
- 如需临时停用全部加速，请在当前 Bash 运行 `export WSL_TURBO_DISABLE=1`。若怀疑安装目录被修改，请停止加载其中的脚本。

修复优先针对 `main` 和最新公开版本。请说明受影响的旧版本，无需先在原始数据上重试。普通的性能或显示差异请使用 [Issue 表单](https://github.com/xiaopidanzw/WSL-Turbo/issues/new/choose)。

## When to report privately

Use the private link above for access outside the intended paths, unexpected overwrites or deletions, incorrect link handling, or exposure of file contents. Keep sensitive details out of public issues, pull requests and logs. If the link is unavailable, open an issue asking only for a private contact method.

- Include the version or commit, Windows and WSL versions, distribution, filesystem and mount options.
- Describe the command, expected behavior, impact and whether `WSL_TURBO_ENABLE_RM` was enabled. Use redacted steps or a disposable directory layout. Omit real files, account details and tokens.
- After data loss, stop and preserve the current state. There is no need to repeat the operation for logs. `WSL_TURBO_TRACE=1` executes the command. Removal acceleration is off by default and system `rm` still deletes files.
- To pause all acceleration in the current Bash session, run `export WSL_TURBO_DISABLE=1`. If you suspect the installation has been modified, stop loading its scripts.

Fixes focus on `main` and the latest public release. Include the affected version even if it is older. Report ordinary performance and display differences through the [issue forms](https://github.com/xiaopidanzw/WSL-Turbo/issues/new/choose).
