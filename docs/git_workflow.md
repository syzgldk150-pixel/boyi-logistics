---
module: project
type: operations
tags: [git, github, version-control, network]
status: active
updated: 2026-12-29
---

# GitHub 项目管理与国内网络说明

## 工具分工

- WSL 内的 Git 负责 `status`、分支、差异检查、暂存和提交，避免 Windows/WSL 文件权限语义混乱。
- Windows GitHub CLI 负责 GitHub 登录、仓库管理和 Draft PR。登录凭据保存在 Windows keyring，关机重启后继续有效。
- Git 远程协议使用 HTTPS。只有 HTTPS Git 在当前网络长期不稳定时，才按 GitHub 官方方案切换到 `ssh.github.com:443`。

## 每项改动

日常开发、提交和正式发布统一使用 `main`，上游为 `origin/main`。在 WSL Ubuntu 中运行 `git worktree list`，进入标有 `[main]` 的工作树。目录名可以与分支名不同。若当前目录处于分离 HEAD 或其他分支，请先定位正确的工作树。

保留现有工作区改动，不自动创建分支、Draft PR 或恢复引用；如用户另行要求独立分支，再按该次要求执行。常规修改禁止强推覆盖远端历史；只有用户明确授权的敏感内容历史清理才可使用下方专项流程。

```bash
git status -sb
git fetch origin
git branch -vv
# 核对当前工作树、分支和上游后，仅快进更新
git pull --ff-only origin main

# 修改和验证后，只加入本任务文件
git add -- path/to/file path/to/test
python3 agent/scripts/check_documentation.py
git diff --cached --check
git diff --cached
git commit -m "<concise task summary>"
git push origin main
git rev-parse HEAD
git ls-remote --heads origin refs/heads/main
```

推送前若远端已有新提交，先复核并整合，再执行受影响的验证。推送后，最后两条命令输出的提交号应一致。

仅在明确要求同步 ECS 时按[发布手册](../agent/deploy/publish_to_ecs.md)执行。生产回滚根据[双槽记录](../agent/deploy/slots/README.md)核对上一次完整的服务和依赖组合，保留 Git 提交历史。

## 公开仓库与历史清理

仓库保持公开。账号密码、私钥、会话和访问令牌、真实客户/联系人资料及业务原始记录不能提交；示例使用明确虚构值。平台资源标识、公共服务地址、代码名称和测试值须按用途复核，不能把扫描器命中直接当作真实凭据泄露。

用户明确授权清理历史时，先补全历史并核查分支、标签和旧 PR 引用；保留本机受限且不推送的恢复材料，在隔离副本中改写，检查当前代码、迁移和其他任务改动。更新远端使用绑定核验过的旧提交号的 `--force-with-lease`，远端变化时重新整合，不覆盖新工作。

强推只能更新可写引用，不能删除 GitHub 管理的旧 PR 引用或缓存。按 [GitHub 敏感数据清理说明](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository)记录首次变化提交、受影响 PR 和 LFS 状态；必要时申请 GitHub 支持清除旧引用、缓存及不可达对象。主分支已清理与 GitHub 全部公开旧副本已移除必须分别报告。

改写后旧工作副本不得直接合并或重新推送旧历史。先保留未提交改动，再基于新历史重新应用自己的变更；其他任务仍在修改的工作区不得强制重置。线上已发布源码不随 Git 历史改写自动更新，之后发布应核对旧线上 SHA 与新的提交映射。

## 网络预检

不要永久保存局域网 IP 形式的代理地址。网络异常时，先在新的 PowerShell 窗口执行：

```powershell
curl.exe -sS -o NUL -w "direct=%{http_code}`n" `
  --connect-timeout 10 --max-time 30 https://api.github.com

Test-NetConnection 127.0.0.1 -Port 7890
```

直连可用时无需代理。需要本地代理时，只为当前 PowerShell 进程设置：

```powershell
'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY' |
ForEach-Object { Remove-Item "Env:$_" -ErrorAction SilentlyContinue }

$env:HTTP_PROXY = 'http://127.0.0.1:7890'
$env:HTTPS_PROXY = 'http://127.0.0.1:7890'
```

该设置会随窗口关闭而消失，不会把过期代理带到下次开机。GitHub 登录本身仍保存在 keyring，不需要重新授权。禁止把代理账号、密码、Token 或 GitHub 认证信息写进脚本和仓库。

## 故障顺序

1. 执行 `gh auth status`，区分认证问题与网络问题。
2. 测试 `https://api.github.com` 直连。
3. 若直连失败，测试本地 `127.0.0.1:7890` 并仅在当前进程启用代理。
4. 清除任何指向旧局域网地址的 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`。
5. 只有 HTTPS Git 仍不可用时，评估 SSH over 443；不得关闭 SSH 主机密钥检查。
