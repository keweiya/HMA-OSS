# Quarry / HMA-OSS upstream builder

独立构建仓库：只保存 Actions、补丁工具、固定图标和测试；不合并上游应用源码。

## 手动构建

进入 **Actions → Build upstream Quarry → Run workflow**：

| 输入 | 默认 | 用途 |
| --- | --- | --- |
| `upstream_ref` | 留空 | 最新正式 Release；也可指定上游 tag/commit |
| `include_debug` | false | 额外编译 debug APK 与模块 |
| `identity_mode` | compat | `compat` 保持已发布内部身份；`minimal` 保留上游内部 namespace，仅测试 |
| `publish` | false | 勾选才发布；minimal 始终只保存 artifact |
| `promote` | false | 明确请求设为 Latest，且必须高于当前正式版并身份一致 |
| `allow_replace` | false | 同版本已发布时创建独立 revision，不覆盖旧附件 |

入口先解析版本，再触发实际构建 **Build resolved Quarry**，任务列表显示 `Quarry oss-179 · compat` 或 `Quarry oss-179 · minimal · debug`。GitHub 的 run-name 在启动时确定，所以通过轻量解析入口获得准确版本，而不是把 `latest` 当作版本显示。解析后的 SHA 会再次核对，防止 tag 移动后名称与源码不一致。

push 也通过入口解析最新 Release 后运行兼容模式构建与产物验证，不自动发布。PR 只执行无密钥的测试和补丁预检查。不配置定时任务。

## 三阶段设计

1. **prepare**：跑单元测试，解析不可变上游 SHA，在干净源码上预应用补丁、检查 JDK 和关键接口，生成变更报告。
2. **build**：拉取相同 SHA 和递归子模块；固定 Ubuntu 24.04/JDK 21；使用上游 Gradle Wrapper 和依赖；核对固定签名后编译；先保存原始产物。
3. **publish**：下载原始产物，独立验证/整理，保存可下载 APK/ZIP；显式请求时先创建草稿，上传全部附件并检查后再公开。

发布/收集失败时，可在 Actions 选择 **Re-run failed jobs**，成功的编译 job 原始产物保留 30 天，可避免重新编译。修复脚本需要新 commit 时也需要新的执行上下文；重跑历史 run 使用历史版本脚本。

### Artifacts

- `build-plan`：上游精确版本、构建仓库 SHA、补丁预检报告。
- `raw-packages`：未重命名的上游 APK/模块 ZIP、版本元数据、补丁报告。
- `Quarry-packages`：校验后 APK/ZIP、更新索引、SHA256SUMS、构建信息。
- `build-diagnostics`：日志、mapping 和报告，保留 7 天。

## 最小补丁与兼容模式

### minimal（测试模式）

上游 Java/Kotlin 包名、namespace、AIDL、入口类、生成类保持原样。不移动源码目录。仅设置管理器 applicationId、公共运行时包名、launcher 兼容别名、名称/固定图标、模块 ID、原有持久化目录与启动脚本、更新通道。

在 oss-179 的预检中只改动 **16 个已跟踪文件**（含图标入口和改名旧脚本），相比兼容模式的约 193 个文件明显收敛。具体以每次 patch-report 为准。

minimal 并不自动代表可无缝升级：已安装版本使用了重写后的内部类和 AIDL。虽然新 manager/module 配套构建，且保留旧入口 activity alias，仍需在设备上检查：

1. 更新模块和管理器后重启，通信正常。
2. 旧模板、配置和数据目录成功读取。
3. 默认及备用图标切换、桌面入口正常。
4. 模块 action 启动、签名校验、Provider 和日志正常。
5. 旧版回滚策略及备份有效。

完成设备测试前，minimal 被 workflow 和发布脚本双重限制为 artifact-only。当前环境没有 Android 真机，CI 仅证明补丁/编译/产物结构，不证明运行迁移。

### compat（默认）

保持已发布 Java/AIDL 命名空间，继续覆盖更新身份。兼容适配器只处理 git 已跟踪、指定扩展名的项目文件，跳过第三方子模块；不再生成随机图标，不改上游压缩包命名、Gradle Wrapper、依赖版本或版本计算。

## 补丁设计

- XML 名称通过资源名定位，允许属性顺序变化；保留其余内容。
- 必需 Gradle 配置按属性定位，匹配次数异常在编译前报出定位原因。
- 所有补丁仅用于临时检出的源码；生成 patch-report，保护依赖和 wrapper 路径。
- 图标通过 assets/icon 覆盖，不在 CI 重新绘制。原图保存为 assets/icon-source.jpg，来源与 SHA-256 记录在 assets/icon-source.json；原图为 1024×1024 JPEG，缩放至 adaptive icon 中央 64%，为圆形/圆角方形遮罩保留裁切空间。
- 无法自动兼容任意上游结构变更；遇到真正结构变化会尽早报错，不会静默生成错包。

## 签名与发布保护

Secrets：`FORK_KEYSTORE_B64`、`FORK_KEYSTORE_PASSWORD`、`FORK_KEY_ALIAS`、`FORK_KEY_PASSWORD`。

应用身份固定为 `io.moonlit.quarry` / Quarry，模块 ID 为 `quarry`，数据目录和脚本名称沿用既有版本。签名在编译前、APK 产物阶段均与 branding.properties 内固定证书指纹比较。

正式版验证包名、名称、版本号、签名、模块 ID/版本/更新通道、内嵌管理器及四种原生架构。已有正式版本默认不覆盖；显式 revision 发布也保留旧正式附件。只有版本号高于 live 最新版并包名和签名一致才允许晋升 Latest；GitHub 网络/权限错误按错误处理，而非当成无历史版本。

## 本地测试

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile scripts/*.py
```

上游：https://github.com/frknkrc44/HMA-OSS 。应用与模块源码的许可见上游仓库。每个产物记录精确上游 SHA 与构建仓库 SHA。
