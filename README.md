# Claude Local Cleanup

在本机网页里管理 **Claude Code 和 Claude 桌面版**的缓存、登录信息与使用记录。可以直接运行，也可以作为 Codex Skill 使用。

**v2.0.0** · Python 3.9+ · 仅用标准库 · [下载 ZIP](https://github.com/javenhub/claude-local-cleanup/archive/refs/heads/main.zip) · [操作与恢复指南](references/helper.md)

![清理概览，左侧按类别查看占用，中间选择要清理登录信息的客户端，右侧核对项目保护状态](docs/images/overview.png)

*本文截图由新版面板使用模拟数据生成。首次打开只扫描，所有清理操作都需要在页面中确认。*

## 快速开始

### 直接打开面板

下载并解压 ZIP，进入包含 `SKILL.md` 的目录。也可以用 Git 获取源码。

```sh
git clone https://github.com/javenhub/claude-local-cleanup.git
cd claude-local-cleanup
```

**macOS** 可以双击 `打开清理面板.command`，或在终端运行：

```sh
python3 -B scripts/claude_cleanup.py panel
```

**Windows** 在 PowerShell 中运行：

```powershell
py -3 -B scripts/claude_cleanup.py panel
```

浏览器会自动打开本机面板。使用期间保持终端开启。服务只监听 `127.0.0.1`，空闲 30 分钟后自动退出，也可以在终端按 `Ctrl+C` 关闭。

### 安装到 Codex

把完整仓库目录放到 `~/.codex/skills/claude-local-cleanup`。如果你设置了 `CODEX_HOME`，请使用该目录下的 `skills`。首次安装也可直接对 Codex 说：

> 请把 https://github.com/javenhub/claude-local-cleanup 安装为 Codex Skill，安装后打开本机清理面板，由我在网页上选择操作。

安装后，在新对话中输入：

```text
使用 $claude-local-cleanup 打开本机清理面板，先检查项目保护范围。
```

## 按目的选择清理方式

| 你想做什么 | 在面板中选择 | 会发生什么 |
| --- | --- | --- |
| 只清理可再生缓存 | **仅选低风险缓存** | 勾选 Code 和桌面版缓存，保留登录、聊天和设置 |
| 清理本地登录信息 | **登录信息** | 按客户端移除已识别的登录字段，保留 Skills、Hooks、MCP 配置和项目资料 |
| 清掉旧对话或排障记录 | **本地历史** 或 **诊断日志** | 分别选择会话、编辑历史、调试日志和崩溃记录 |
| 重新配置 Claude Code | **重置与卸载 → 完整重置 Claude Code** | 清除用户配置、记忆、历史和插件状态，程序保留 |
| 移除安装残留 | **重置与卸载** | 按产品核对文件范围，原生卸载和系统凭据另按系统指南处理 |

### 清理登录信息，保留工作资产

1. 在「登录信息」中选择 **全部**、**Claude Code** 或 **桌面版**。展开原件列表，核对文件和待移除的字段。
2. 需要恢复机会时，选 **选择备份位置后清理**，在系统对话框中选择私有目录。工具会建立独立批次，复制并校验原件后再修改配置。选 **直接清理（不备份）** 会跳过原件备份。
3. 正常退出 Claude Code 和桌面版，停用相关扩展。在弹窗中核对范围和保存位置，确认后查看结果及工作资产复核记录。

**工具无法区分同一份配置里的新旧账号。** 如果已经换号，当前登录也可能受影响。系统钥匙串、外部认证和网页会话需要单独核实。本机文件清理无法删除服务端记录或改变账号状态。

### 勾选文件，选择备份、隔离或删除

左侧切换分类时，已勾选的项目会保留。点击每行的「详情」查看完整路径和影响。右侧显示已选项目的磁盘占用，并根据清理范围提供可用操作。

![勾选运行缓存后，右侧显示选中容量以及备份、隔离和永久删除三个操作](docs/images/cleanup.png)

| 操作 | 原件去向 | 恢复方式 |
| --- | --- | --- |
| 选择备份位置后清理 | 复制至指定目录，校验通过后再清理 | 可按编号恢复或导出到新目录 |
| 移入隔离区 | 同一文件系统内移动原件，保留原路径记录 | 可按编号恢复，隔离期间仍占用空间 |
| 永久删除（不备份） | 直接删除所选文件 | 无法通过本工具恢复 |

**已选占用不等于实际释放空间。** 同盘备份和隔离仍会占用磁盘。若扫描后文件发生变化，工具会停止处理。请核对已完成项，再重新扫描。

## 项目保护

清理前会检查已登记的项目根目录、Git 工作树和已识别的桌面工作区。发现项目与待清理目录重叠时，面板会阻止该项操作，并在「项目保护」中列出原因。

- 普通外部项目目录及项目内的 `.claude`、`.mcp.json`、`CLAUDE.md` 默认保留。
- 自建文件夹若放在 Claude 数据目录内，又没有登记或明显的项目特征，仍需手动核对。
- **完整重置**会影响 Claude Code 用户目录内的工作资产。只需要清理登录信息时，使用单独的「登录信息」入口。

## 查看报告与恢复

执行结果会显示在网页上，并写入 `result.html` 和 `cleanup-report.json`。完整备份与报告存放在所选文件夹下的独立批次中。直接清理和隔离默认使用以下位置。

| 系统 | 默认批次目录 |
| --- | --- |
| macOS | `~/Library/Application Support/Claude Local Cleanup/Batches` |
| Windows | `%LOCALAPPDATA%\Claude Local Cleanup\Batches` |

若需恢复，找到包含 `vault.json` 的目录。完整备份使用批次中的 `full-backup` 子目录，隔离使用批次目录本身。以下命令校验备份并**预览**第 1 项的恢复位置。

```sh
python3 -B scripts/claude_cleanup.py verify --batch "/path/to/batch/full-backup"
python3 -B scripts/claude_cleanup.py restore --batch "/path/to/batch/full-backup" --index 1
```

恢复时遇到同名文件会停止，可用 `--export` 导出到新目录比对。备份可能含有登录令牌、聊天或私人配置，请保存在本机私有位置。详见[按编号恢复](references/helper.md#按编号恢复)。

## 只读检查与测试

```sh
# 在终端查看扫描摘要
python3 -B scripts/claude_cleanup.py audit

# 在全新的目录生成静态只读报告
python3 -B scripts/claude_cleanup.py audit --out /path/to/private/scan

# 运行隔离测试
python3 -B -m unittest discover -s scripts -v
```

静态报告 `review.html` 用于查看扫描结果。需要直接操作时运行 `panel`。Chrome 站点检查需要单独启用，详见[浏览器说明](references/browser.md)。

macOS 已完成本机只读检查和模拟数据测试。测试使用临时目录，检测到 Chrome 或 Chromium 时会运行网页交互测试。Windows 的路径和进程识别已做模拟测试，原生卸载、文件锁、权限和文件夹选择器仍待实机验证。

[Skill 入口](SKILL.md) · [macOS 指南](references/macos.md) · [Windows 与 WSL](references/windows.md) · [实现来源](references/sources.md) · [MIT 许可证](LICENSE)
