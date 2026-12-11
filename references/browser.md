# Chrome 站点数据

## 查看报告

在技能目录运行 `python3 scripts/claude_cleanup.py browser`，Windows 可用 `py -3 scripts/claude_cleanup.py browser`。此命令只读。浏览器数据不进入清理清单、备份或恢复流程。

助手按 Chrome 稳定版默认位置下的 `Default` 和 `Profile 数字` 分别报告。自定义用户数据目录、其他浏览器与其他用户需单独检查。

- macOS 位于 `~/Library/Application Support/Google/Chrome`。
- Windows 位于 `%LOCALAPPDATA%\Google\Chrome\User Data`。
- Cookie 统计按主机名匹配 `claude.ai`、`claude.com`、`anthropic.com` 及其子域，按 `Network/Cookies` 和 `Cookies` 两个位置分别计数。不会读取或列出 Cookie 值。数量按主机汇总，包含匹配主机在不同顶层站点下的分区记录。
- IndexedDB 仅统计能从目录名判断来源的 HTTP 和 HTTPS 数据库目录。目录数无法说明库内还有多少数据。
- 若数据库锁定、采用 WAL 日志模式、存在日志附属文件、结构异常，或检查遇到权限、链接等问题，报告会标注未核查。按需正常退出 Chrome 后重查。保留锁文件和日志文件。
- 数量为零只覆盖成功检查的项目。Local Storage、Session Storage、Service Worker、第三方分区归属、扩展存储及其他存储格式需在浏览器核对。

## 按资料手动清理

1. 先核对用户指定的 Chrome 资料和站点。删除站点数据可能导致退出网页登录、丢失站点偏好，也可能影响同域下的其他产品。只读审计时到此为止。
2. 保存未提交的页面内容并正常关闭目标标签。切换到指定资料，在 Chrome 设置的“隐私与安全”中找到“第三方 Cookie”，打开“查看所有网站数据和权限”。[Chrome 帮助](https://support.google.com/chrome/answer/95647?co=GENIE.Platform%3DDesktop&hl=zh-Hans)
3. 逐个搜索目标域，展开结果，核对完整域名、子域和分区。按授权范围删除对应项目。若界面只允许连同其他站点一起删除，保留该项并记录原因。验证服务、验证码和 CDN 常由多个站点共享。
4. 再次搜索并逐资料复查。记录已处理站点、仍有记录或无法检查的范围。页面和扩展运行时可能重新写入数据。

保留共享数据库、书签、历史、标签恢复和其他站点资料。若用户另行要求处理扩展，先在扩展管理页面核对已安装扩展名称和 ID，再按授权操作。
