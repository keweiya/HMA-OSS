# Quarry / HMA-OSS minimal builder

仅保留 **minimal**，仅一个工作流 **Build Quarry**。构建时拉取上游原始源码，不合并上游历史到本仓库。

## 使用

Actions → **Build Quarry** → Run workflow：

- `upstream_ref`：留空使用上游最新正式 Release；也可填 tag/commit。
- `include_debug`：默认关闭，需要排错时额外生成 debug APK/ZIP。
- `publish`：默认开启；构建验证成功后发布。关闭只保存 Artifacts。
- `upstream_sha`：内部用于固定解析结果，正常留空。

同一个 workflow 先用轻量 resolve 运行解析版本，再启动自身的版本化构建运行，如 **Quarry oss-179 · minimal**。只有一个 workflow 文件/入口，但每次自动解析会看到解析运行与实际构建运行两条记录。GitHub 在启动时计算 run-name，因此这样兼顾“版本留空”和准确显示版本号。

不创建定时任务；不因普通 push 自动发布。PR 仅进行无密钥单元测试与补丁预检。

## 单版本单 Release/tag

- 规范标签直接采用上游构建出的 versionName，例如 `oss-179`。
- 同版本重建更新原有规范 Release/tag 与附件，不再创建 `-quarry-运行号` 标签。
- 新版通过签名与包名校验后晋升 Latest；同版本的更新构建也可替换为 Latest。
- 较旧版本禁止晋升 Latest，避免手动选择旧版覆盖最新更新通道。
- 更新现有发布前，备份旧附件并将 Release 暂转 draft，所有新附件上传并核验完整后再公开；失败会保留草稿和备份供排查。
- `previous-release-backup` Artifact 保存旧发布备份 30 天。

仓库保留每个上游版本至多一个规范发布；不会为一次构建额外增加 revision。现有重复发布由本次清理移除，后续通过规范命名避免产生重复项。

## 最小补丁

保留上游 Java/Kotlin 包名、namespace、AIDL、入口类、源码目录、依赖和 Gradle Wrapper。仅调整：

1. Android 管理器安装包名与运行时包名常量。
2. 应用名称、固定图标和必要的 launcher 兼容别名。
3. 沿用现有模块 ID、持久化目录、启动脚本名称。
4. 管理器与模块更新通道。

在 oss-179 上修改约 16 个已跟踪文件，具体见每次 patch-report。没有 compat 分支和内部包名批量重写。

安装身份固定：`io.moonlit.quarry` / Quarry，模块 ID `quarry`，签名指纹固定于 branding.properties。

**管理器 APK 与模块 ZIP 必须配套更新并重启。** 从旧 compat 安装迁移到 minimal 的真机运行、配置读取和桌面入口仍需设备确认；CI 已验证编译与静态产物，但没有真机执行环境。

## 构建与发布验证

- 固定 Ubuntu 24.04 / JDK 21，使用上游 Wrapper、递归子模块和上游版本计算。
- prepare：单元测试、不可变上游 SHA、JDK 与补丁接口预检、修改范围报告。
- build：编译前核对签名证书；先保存原始 APK/ZIP。
- publish：独立校验包名/名称/版本/签名、模块元数据/四种架构、内嵌 APK、一致性与校验和；草稿完整上传后公开。
- 失败 job 可单独重跑；更改脚本的新 commit 需新运行。

Artifacts：`build-plan`、`raw-packages`、`Quarry-packages`、`build-diagnostics`、`previous-release-backup`。

## 图标

原图在 assets/icon-source.jpg，来源和 SHA256 见 assets/icon-source.json；固定 Android 资源在 assets/icon。CI 直接复制资源，无外链依赖、不随机生成。前景缩放至 adaptive icon 中央 64%，为桌面遮罩预留裁切空间。

## Secrets

`FORK_KEYSTORE_B64`、`FORK_KEYSTORE_PASSWORD`、`FORK_KEY_ALIAS`、`FORK_KEY_PASSWORD`。用于持久签名，不进入源码和构建产物。

## 本地测试

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile scripts/*.py
```

上游：https://github.com/frknkrc44/HMA-OSS 。应用和模块许可遵循上游；产物记录上游精确 commit、构建仓库 commit 和运行 ID。
