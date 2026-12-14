# Quarry / HMA-OSS upstream builder

这是独立的干净构建仓库，只保存 GitHub Actions、身份配置和构建脚本，不合并或存储上游应用源码。

## 构建

打开 **Actions → Build upstream Quarry → Run workflow**。

- 留空 `upstream_ref`：获取 `frknkrc44/HMA-OSS` 最新正式 Release。
- 填写上游 tag 或 commit：构建指定版本。
- 工作流重新拉取完整上游历史及递归子模块，保留上游版本计算方式。
- 应用定制包名 `io.moonlit.quarry`、名称 `Quarry` 和固定种子生成的图标。
- 使用固定签名构建 release/debug APK 和配套 Zygisk ZIP。
- 校验 APK 包名、名称、版本、签名及 ZIP 内嵌 APK 后发布 Release，同时生成校验和和模块更新索引。

## 签名 Secrets

仓库 Settings → Secrets and variables → Actions：

- `FORK_KEYSTORE_B64`
- `FORK_KEYSTORE_PASSWORD`
- `FORK_KEY_ALIAS`
- `FORK_KEY_PASSWORD`

四项必须使用同一套持久签名，尤其是已有安装需要覆盖更新时。密钥仅在 runner 临时目录使用，不进入源码或构建产物。

## 定制

编辑 `branding.properties`。包名、模块 ID、数据目录及签名保持稳定；图标由 `iconSeed` 决定。脚本会在临时检出的上游源码中同步修改 Kotlin/Java/AIDL/JNI/资源引用。

## 上游与许可

上游：https://github.com/frknkrc44/HMA-OSS 。应用及模块源码的许可见上游仓库。本仓库构建产物会记录确切上游 commit。

不配置定时任务；手动执行或修改构建配置时运行。
