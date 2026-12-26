# Whisper Notes for macOS 下载镜像

在 [Releases](https://github.com/LOVECHEN/whispernotes-release/releases) 浏览自官方 `dl.whispernotes.app` 镜像的 **未经修改** 的 Whisper Notes macOS 安装包（DMG）。本仓库由社区维护，不隶属于 Whisper Notes 官方。

| 内容 | 说明 |
| --- | --- |
| `WhisperNotes-<版本>.dmg` | 官方原版磁盘镜像，逐字节镜像，未作任何改动 |
| `SHA256SUMS.txt` | 对应 DMG 的 SHA-256 校验值 |

- 运行环境：Apple Silicon（arm64）、macOS 14.0 及以上。
- 每个 Release 以官方 `sparkle:version` 构建号排序，GitHub 的 [Latest release](https://github.com/LOVECHEN/whispernotes-release/releases/latest) 指向最新版本。
- Release 说明中记录官方 Sparkle `edSignature` 与文件大小，便于独立核验。

## 校验下载

将某个 Release 的 `SHA256SUMS.txt` 与 DMG 放在同一目录：

```sh
shasum -a 256 -c --ignore-missing SHA256SUMS.txt
```

## 来源与完整性

数据来源是官方 Sparkle appcast：<https://dl.whispernotes.app/appcast.xml>；已从 appcast 撤下、但官方仍按明确文件名提供的旧版本（如 1.6.3–1.6.9），以 `scripts/mirror.py` 中 `ARCHIVE_BUILDS` 固定的 SHA-256 归档镜像，每个固定值都先与本机 notarized 官方包逐字节核对过。

[镜像工作流](https://github.com/LOVECHEN/whispernotes-release/actions/workflows/mirror.yml) 每 6 小时检查一次（随机延迟 0–30 分钟），仅发布尚未镜像的版本（appcast 现有版本加归档旧版本）：

1. 仅允许 `https://dl.whispernotes.app/WhisperNotes-<版本>.dmg` 的下载地址；
2. appcast 版本的下载字节数须与公布的 `length` 一致；归档版本无 `length`，以固定 SHA-256 为准；
3. 校验 DMG 的 UDIF（`koly`）尾部结构，并记录 SHA-256；
4. 若配置了 `WN_ED_PUBLIC_KEY`（仓库 Secret，官方 Sparkle `SUPublicEDKey`，base64），则用 `openssl` 校验 appcast 的 Ed25519 `edSignature`，不通过即拒绝；归档版本没有 `edSignature`，以 SHA-256 固定值代替。

获取官方公钥以启用签名校验（在已安装的官方应用上执行）：

```sh
defaults read /Applications/WhisperNotes.app/Contents/Info.plist SUPublicEDKey
```

每次检查结束后自动清理同一工作流的旧运行记录，只保留最新一条，不影响 Release 附件。

## 官方来源

- 更新源 appcast：<https://dl.whispernotes.app/appcast.xml>
- 版本记录：<https://whispernotes.app/changelog>

官方包按明确版本号归档，不使用会漂移的 `latest` 文件名。
