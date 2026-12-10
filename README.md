<p align="center">
  <img src="docs/readme-cover.webp" width="896" alt="手持卡牌的蓝色水手服桌宠">
</p>

<h1 align="center">Deepseek-Jev-Heartstone</h1>

<p align="center">由 DeepSeek 或本地 Qwen 决定下一手的 Windows 炉石桌宠。</p>

<p align="center">
  <a href="#快速开始"><strong>快速开始</strong></a> &nbsp;·&nbsp;
  <a href="#本地-2b-模式">本地 2B 模式</a> &nbsp;·&nbsp;
  <a href="#对战演示">对战演示</a> &nbsp;·&nbsp;
  <a href="docs/CLI.md">命令行手册</a>
</p>

程序读取炉石的 `Power.log`，把当前可执行的动作交给云端 DeepSeek 或本地 Qwen3.5-2B 选择。换牌、出牌、攻击和选牌都会在桌宠旁以气泡显示，程序核对当前局面后执行。

## 快速开始

### 1. 安装依赖

需要 **64 位 Windows 10 或 11**、炉石传说和 **Python 3.12**。以下命令用 uv 准备项目环境。 [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/)

首次使用时，在 PowerShell 中安装 uv，然后重新打开终端。

```powershell
winget install --id astral-sh.uv -e
```

进入包含 `main.py` 的项目目录，安装 Python 和依赖。

```powershell
uv python install 3.12
uv sync --locked --python 3.12
```

<details>
<summary>用 Python 和 pip 安装</summary>

已安装 64 位 Python 3.12 时，可以用下面两条命令准备同一个 `.venv` 目录。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

</details>

### 2. 选择启动方式

- [本地 2B 模式](#本地-2b-模式) 在本机运行 Qwen3.5-2B，无需 API 密钥。
- [云端 DeepSeek 模式](#云端-deepseek-模式) 通过 DeepSeek API 决策。

### 3. 开始对战

1. 在桌宠 **设置** 里填入完整 **BattleTag**（含 `#编号`），选择炉石安装目录下的 **`Logs` 文件夹**，点击 **保存设置**。
2. 打开炉石传说，从桌宠菜单点击 **准备对战**。
3. 在炉石里选好套牌，回到桌宠菜单点击 **开始对战**。

## 本地 2B 模式

本地模式用 Qwen3.5-2B 为换牌、回合操作和发现选牌的候选打分。它累加每个完整候选编号的 token 对数概率，再选取得分最高的一项。 [LLM-as-Jev §3.3](https://arxiv.org/html/2610.02076#S3.SS3)

### 下载运行时和模型

1. 下载 [llama.cpp b13099 Windows x64 Vulkan 版](https://github.com/ggml-org/llama.cpp/releases/download/b13099/llama-b13099-bin-win-vulkan-x64.zip)，将 exe 和同包 DLL 一起解压到 `log/local-jev/llama-b13099-vulkan/`。
2. 下载 [Qwen3.5-2B-Q4_K_M.gguf](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF/blob/main/Qwen3.5-2B-Q4_K_M.gguf)（约 1.28 GB），保存到 `log/local-jev/`。

下载后的文件结构如下。`log/` 已加入 Git 忽略规则。

```text
log/local-jev/
├── Qwen3.5-2B-Q4_K_M.gguf
└── llama-b13099-vulkan/
    ├── llama-server.exe
    └── 同一个 ZIP 中的 DLL 文件
```

### 启动桌宠

退出已打开的桌宠，在管理员 PowerShell 中进入项目目录并运行以下命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\run-local-jev.ps1
```

脚本会在 `127.0.0.1:8766` 加载并预热模型，等服务就绪后打开桌宠。接着按[开始对战](#3-开始对战)配置 BattleTag 和日志目录即可。

需要用 CPU 时，在命令末尾加 `-GpuLayers 0`。使用自己的 Python 环境时，加 `-PythonExe` 并填入该环境的 `python.exe` 路径。启动失败时可查看 `log/local-jev/launcher-server.err.log`。

## 云端 DeepSeek 模式

在项目目录用管理员 PowerShell 启动桌宠。

```powershell
.\.venv\Scripts\python.exe main.py
```

在 [DeepSeek 开放平台](https://platform.deepseek.com/api_keys) 创建密钥。右键桌宠进入 **设置**，将密钥粘贴到 **云端 DeepSeek API 密钥**，点击 **保存密钥**。密钥保存在当前用户的 Windows 凭据管理器，默认模型是 `deepseek-flash`。

## 对战演示

[![DeepSeek 桌宠通过气泡提示出牌和随从攻击，随后结束回合](docs/demo-preview.webp)](docs/demo.mp4)

[观看完整 31 秒实录（MP4）](docs/demo.mp4)

## 操作与排查

| 快捷键 | 操作 |
| --- | --- |
| `Ctrl+Alt+D` | 打开桌宠菜单，可选「本局结束后停止」 |
| `Ctrl+Q` | 立即停止自动操作 |
| `Ctrl+Alt+Q` | 停止自动操作并退出桌宠 |

- **找不到 `Power.log`**。检查选择的 `Logs` 目录。首次使用可先手动打一局生成日志。
- **按钮出现了，桌宠却读不到**。让炉石保持前台，使用 16:9 窗口。仍读不到时，打开 **校准炉石窗口**，对齐对应的框并按 `S`。
- **需要查看诊断**。运行 `.\.venv\Scripts\python.exe hsctl.py --json doctor`。本地 2B 模式的启动命令加 `-Web` 可打开诊断页，云端启动命令则加 `--web`。

## 数据与配置

模型请求只包含可见场面、卡牌信息和候选动作。本地模式的请求留在电脑上。窗口截图用于本机按钮识别，本机设置、对局日志和本地模型目录已加入 Git 忽略规则。

如需通过终端配置，`DEEPSEEK_API_KEY` 优先于桌宠保存的密钥，可用 `DEEPSEEK_MODEL` 指定模型。

[功能目录](docs/FEATURES.md) · [命令行手册](docs/CLI.md) · [GPL-3.0 许可证](LICENSE)

## 使用声明与免责

本项目面向个人学习、研究和技术交流。维护者倡议避免将本项目用于商业代打、付费服务或其他营利活动。代码按 [GPL-3.0 许可证](LICENSE) 提供，使用者享有该许可证授予的权利。

本项目按现状提供。使用时请遵守适用法律及相关平台规则。在法律允许的范围内，维护者不对因使用本项目产生的账号处罚、服务费用或其他损失承担责任。
