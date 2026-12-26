# osu-rep-convert

osu! Stable（`ScoreV1` / `ScoreV2`）与 osu!lazer 之间的本地 `.osr` 回放双向转换与元数据编辑工具，提供单窗口桌面界面（Tkinter）与命令行入口。

## 用途与边界

本工具面向本地回放转换、回放展示与个人归档，**不是为作弊或回放分析设计的**。因此工具明确**不提供**以下功能：

- 不提供时间戳修改（正向重算时保留原始游玩 UTC 时间戳）。
- 不修改操作帧数据。
- 采用原子写入，永不覆盖原始 `.osr` 文件。

## 主要功能

- **转为 Stable（仅 `osu!standard`）**：内置零外部依赖的 C11 离线判分模拟器（`src/stable_engine/stable_rescore.c`），支持 `ScoreV1` / `ScoreV2` 重算、可选开启或移除 `HD` / `NF`（No Fail），并自动拦截 `ScoreV1` 32 位整数溢出。
- **转为 Lazer**：调用本机已安装的 `osu!lazer` 引擎与 `.NET 10` 运行时离线重算，保留原始游玩 UTC 时间戳，支持可选 `CL`（Classic）与 `HD` / `NF` 开关。
- **仅修改元数据（不重算）**：修改玩家名（支持按原哈希自动推断 Lazer 回放时区）、切换 `HD` / `NF` / Lazer `CL`、`DT` ↔ `NC`，或仅将 Stable 容器头转为 Lazer 格式；增删 `HD` / `NF` / `CL` 时自动按对应客户端与计分规则的模组倍率换算分数，无需手动填写倍率（详见下方 [自动分数倍率说明](#自动分数倍率说明)）。
- **快速谱面定位**：自动通过 Windows 注册表、`osu!.<user>.cfg`、`storage.ini` 及环境变量发现本机谱面库，优先使用 `osu!.db` 与 Lazer `client.realm` 索引按 MD5 精确匹配，也支持手动选择 `.osu` 或 `.osz`。

## 自动分数倍率说明

“仅修改元数据”模式下，工具使用 `Decimal` 分数比（分子/分母）直接按原回放对应的客户端、玩法与版本换算表头分数，避免中间舍入误差。`osu!standard` 下各计分规则的倍率如下：

| 计分体系 | `HD` | `NF` | `CL` |
|---|---|---|---|
| **Stable `ScoreV1`** | `1.06` | `0.5` | 不适用 |
| **Stable `ScoreV2`** | `1.06` | `1.0` | 不适用 |
| **Lazer `< 30000017`**（V1 倍率） | `1.06` | `0.5` | `0.96` |
| **Lazer `>= 30000017`**（V2 倍率） | `1.04`¹ | `0.5` | `0.96`² |

- ¹ Lazer `>= 30000017`（standard）中，`HD` 开启 `only_fade_approach_circles` 或与 `WG` / `GR` / `DF` / `RP` / `DP` 组合时各减 `0.02`；与 `BL` 组合时为 `1.0`。
- ² Lazer `>= 30000017`（standard）中，`CL` 开启 `classic_note_lock` 时为 `0.985`。
- **其他玩法**：
  - `HD`：Taiko 在 Stable `ScoreV1` / `ScoreV2` 与 Lazer `< 30000017`（默认设置）下为 `1.06`；Catch 在 Stable `ScoreV1` 与 Lazer `< 30000017` 下为 `1.06`，Stable `ScoreV2` 下为 `1.0`；Mania 在各版本下均为 `1.0`。
  - `CL`：Taiko / Catch / Mania 在 Lazer `< 30000017` 下为 `0.96`，`>= 30000017` 下为 `1.0`。
  - `NF`：Stable `ScoreV2` 为 `1.0`，Stable `ScoreV1` 与 Lazer 均为 `0.5`。
- **注意事项**：
  - `NF` 与 `SD` / `PF` 互斥，同时启用会被拒绝。
  - Stable `ScoreV1` 游戏中仅对连击加分部分乘倍率；元数据模式直接缩放总分属近似换算（界面预览会标注 `Stable V1 近似`），如需精确值请在 `osu!standard` 下使用“转为 Stable”离线重算。

## 环境要求

- **源码运行与 Stable 重算**：Python 3.11+（含 Tkinter）、GCC（用于编译 `stable-engine`）。
- **Lazer 重算与 `client.realm` 索引查询（可选）**：本机已安装 `osu!lazer` 与 `.NET 10` 运行时。

## 快速使用

### 1. 编译辅助引擎

```bash
python build.py stable-engine   # 仅编译 C11 Stable 判分引擎
python build.py lazer-engine    # 仅编译 LazerRescore.dll（需本机 osu!lazer + .NET 10）
python build.py engines         # 同时编译两个引擎
```

### 2. 启动图形界面

```bash
python -m osu_rep_convert
# 或在 Windows 下无控制台启动：
pythonw osu_replay_editor.pyw
```

### 3. 命令行模式

```bash
# 查看回放摘要（JSON）
python -m osu_rep_convert path/to/replay.osr --info

# Lazer / Stable -> Stable（默认 ScoreV2，可改 --target V1 并加 --nf / --no-nf、--hd / --no-hd）
python -m osu_rep_convert path/to/replay.osr --to-stable --target V2 -o out_dir

# Stable / Lazer -> Lazer（可选 --cl / --no-cl、--hd / --no-hd、--nf / --no-nf）
python -m osu_rep_convert path/to/replay.osr --to-lazer -o out_dir

# 仅修改元数据并另存（增删 HD/NF/CL 时自动按游戏倍率换算分数）
python -m osu_rep_convert path/to/replay.osr --edit --username NewName --hd --nf -o edited.osr
```

- `--hd` / `--no-hd`、`--nf` / `--no-nf`（兼容别名 `--append-nf`）、`--cl` / `--no-cl` 均为三态选项：未指定时继承原回放状态（编辑 Lazer 回放时会保留原 `CL` 及其自定义 `settings`；Stable 回放 `--edit --convert-header` 与 `--to-lazer` 默认 `CL` 关闭）。
- `--edit` 未指定 `-o` 时会自动避开已有文件（依次写入 `_edited.osr`、`_edited_2.osr`…），不会静默覆盖之前的输出。
- 完整参数可通过 `python -m osu_rep_convert --help` 查看。

### 4. 打包 Windows 单文件 EXE

```bash
python build.py package --python-runtime <嵌入式Python/Tk目录或旧EXE> --output dist/osu_rep_convert.exe
```

### 环境变量覆盖

当自动发现未命中时，可通过以下环境变量指定路径：

- `OSU_STABLE_DIR`：osu!stable 安装目录（含 `osu!.db` / `osu!.<user>.cfg`）
- `OSU_SONGS_DIR`：osu!stable `Songs` 目录
- `OSU_LAZER_DIR`：osu!lazer 程序目录（含 `osu!.dll`）
- `OSU_LAZER_DATA`：osu!lazer 数据目录（含 `client.realm` 与 `files/`）

## 局限说明

- Stable 与 Lazer 底层判定规则存在固有差异，相同输入帧在两端可能产生不同的判定或通过状态。
- 不支持将自定义模组参数（如非默认倍速、`DA`）或自动控制器模组（`RX` / `AP` / `AT` / `CN`）无损映射到 Stable。

## 测试

```bash
python build.py stable-engine
python -m unittest discover -s tests -v
```

## 许可证

本项目采用 **GNU General Public License v3.0 (`GPL-3.0-only`)** 许可，详见 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)。仓库不包含任何 `osu!lazer` 二进制文件或游戏资源。
