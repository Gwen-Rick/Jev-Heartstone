<p align="center">
  <img src="docs/readme-cover.webp" width="896" alt="手持卡牌的蓝色水手服桌宠">
</p>

<h1 align="center">Deepseek-Jev-Heartstone</h1>

<p align="center">由 DeepSeek 决定下一手的 Windows 炉石桌宠。</p>

<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a> &nbsp;·&nbsp;
  <a href="docs/demo.mp4">观看对战实录</a> &nbsp;·&nbsp;
  <a href="docs/CLI.md">命令行手册</a>
</p>

程序读取炉石的 `Power.log`，把当前可执行的动作交给 DeepSeek 选择。换牌、出牌、攻击和选牌都会在桌宠旁以气泡显示，程序核对当前局面后执行。

## 快速开始

### 1. 安装并启动

需要 **64 位 Windows 10 或 11**、已安装的炉石传说，以及自己的 DeepSeek API 密钥。Python 3.12 和项目依赖由 uv 管理。

首次使用，在 PowerShell 中安装 uv。安装后重新打开终端。 [uv 官方安装说明](https://docs.astral.sh/uv/getting-started/installation/)

```powershell
winget install --id astral-sh.uv -e
```

解压项目后，以管理员身份打开 PowerShell，进入包含 `main.py` 的目录。

```powershell
uv python install 3.12
uv sync --locked --python 3.12
uv run --locked python main.py
```

桌宠出现在桌面左下角后，即可进入设置。下次启动执行最后一条命令即可。

### 2. 配置密钥

在 [DeepSeek 开放平台](https://platform.deepseek.com/api_keys) 创建密钥。右键桌宠，进入 **设置**，将密钥粘贴到 **DeepSeek API 密钥**，点击 **保存密钥**。

密钥会保存在当前 Windows 用户的凭据管理器。默认模型是 `deepseek-flash`。

### 3. 开始对战

1. 在桌宠 **设置** 里填入完整 **BattleTag**（含 `#编号`），选择炉石安装目录下的 **`Logs` 文件夹**，点击 **保存设置**。
2. 打开炉石传说，从桌宠菜单点击 **准备对战**。
3. 在炉石里选好套牌，回到桌宠菜单点击 **开始对战**。

## 对战演示

31 秒实录展示了桌宠提示出牌、随从攻击以及回合结束。 [打开 MP4](docs/demo.mp4)

<details>
<summary>展开画面预览</summary>

[![桌宠气泡与炉石对战画面](docs/demo-preview.webp)](docs/demo.mp4)

</details>

## 操作与排查

| 快捷键 | 操作 |
| --- | --- |
| `Ctrl+Alt+D` | 打开桌宠菜单，可选「本局结束后停止」 |
| `Ctrl+Q` | 立即停止自动操作 |
| `Ctrl+Alt+Q` | 停止自动操作并退出桌宠 |

- **找不到 `Power.log`**。检查选择的 `Logs` 目录。首次使用可先手动打一局生成日志。
- **按钮出现了，桌宠却读不到**。让炉石保持前台，使用 16:9 窗口。仍读不到时，打开 **校准炉石窗口**，对齐对应的框并按 `S`。
- **需要查看诊断**。运行 `uv run --locked python hsctl.py --json doctor`，或用 `uv run --locked python main.py --web` 打开本地诊断页。

## 数据与配置

DeepSeek 请求只包含可见场面、卡牌信息和候选动作。窗口截图用于本机按钮识别，本机设置和对局日志已加入 Git 忽略规则。

如需通过终端配置，`DEEPSEEK_API_KEY` 优先于桌宠保存的密钥，可用 `DEEPSEEK_MODEL` 指定模型。

[功能目录](docs/FEATURES.md) · [命令行手册](docs/CLI.md) · [GPL-3.0 许可证](LICENSE)

## 使用声明与免责

本项目面向个人学习、研究和技术交流。维护者倡议避免将本项目用于商业代打、付费服务或其他营利活动。代码按 [GPL-3.0 许可证](LICENSE) 提供，使用者享有该许可证授予的权利。

本项目按现状提供。使用时请遵守适用法律及相关平台规则。在法律允许的范围内，维护者不对因使用本项目产生的账号处罚、服务费用或其他损失承担责任。
