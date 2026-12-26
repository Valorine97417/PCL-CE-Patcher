# PCL-CE-Patcher

针对 **PCL2 CE（PCL 社区版）2.15.1 x64** 单文件 exe 的两处 IL 补丁工具：

| 补丁 | 位置 | 效果 |
|---|---|---|
| 解除地区限制 | `PCL.Core.dll` → `PCL.Core.App.Region.RegionPolicy.Evaluate` | 恒返回 `RegionAssessment(true, ...)`，不再因系统地区/时区限制下载 |
| 解除首次登录正版验证 | `Plain Craft Launcher 2.dll` → `PCL.ProfileUi.CanCreateOtherProfile` | 恒返回 `true`，「新建档案」直接提供 **第三方验证 / 离线验证**，不用先登录微软正版账号 |

纯 Python 实现（仅依赖 [`dnfile`](https://pypi.org/project/dnfile/) 解析 .NET 元数据），**原地修改、不改变 exe 大小、不破坏 .NET 单文件 bundle 结构**。

## 免责声明

- 本项目仅供学习、研究与个人使用，修改对象为开源项目 [PCL-Community/PCL-CE](https://github.com/PCL-Community/PCL-CE)（Apache-2.0）。
- 请勿将修改后的程序用于商业用途或二次分发牟利；因使用修改版产生的任何问题（包括但不限于无法更新、账号异常、数据丢失）由使用者自行承担。
- 如果条件允许，请支持并使用官方原版启动器。
- 本项目与 PCL / PCL-CE 官方无关，未获得官方认可或授权。

## 原理

PCL CE 发布为 .NET 单文件（single-file bundle），托管程序集以未压缩形式拼接在 exe 内。脚本流程：

1. 从 exe 固定偏移 `0x24F38` 读取 bundle 头部偏移，解析出 93 个条目的偏移/大小；
2. 用 `dnfile` 找到目标方法 RVA 并换算成文件偏移；
3. 原地重写方法体。

两处方法体改动：

- **`CanCreateOtherProfile`**（原为 tiny 方法头 `0x9a`，38 字节 IL）：
  改成标准 **fat 方法头**，代码仅 `ldc.i4.1; ret`（12 字节头 + 2 字节 IL），剩余补 `0x00`。
  > 注意：直接保留 tiny 头、用 `nop` 填充末尾在 .NET 10 上会被 JIT 判为 `InvalidProgramException`，必须改成 fat 头并声明代码长度。
- **`RegionPolicy.Evaluate`**（fat 头，389 字节）：
  复用原 IL 中已有的 `ldstr` 与 `newobj RegionAssessment` 的 token，改成
  `ldc.i4.1; ldstr <原字符串>; newobj <RegionAssessment 构造>; ret`，其余补 `0x00`。

修改前后 exe 大小、所有条目偏移均不变。

## 使用方法

```bash
pip install dnfile
python patch_pcl_ce.py PCL2_CE_Release_x64.exe PCL2_CE_patched.exe
```

- 输入必须是 **PCL CE 2.15.1 x64 原版 exe**（脚本会校验方法体特征，不匹配会报错，不会产出坏文件）；
- 不传输出路径时默认生成 `PCL2_CE_Release_x64.patched.exe`；
- 如果 PCL CE 更新后 apphost 的占位符偏移变化，可用 `--header-offset 0x...` 指定；方法名/结构变化则需要自行调整脚本。

示例输出：

```
bundle: tR2YJ92NbG-5, 93 个条目, header@0x16648DC
  [+] CanCreateOtherProfile: RVA 0x4F5AC, 39 字节 tiny 头 -> fat 头 ldc.i4.1; ret
  [+] Evaluate: RVA 0x48938, 389 字节 -> 返回 RegionAssessment(true)
完成 -> PCL2_CE_patched.exe (23486024 字节)
```

## 使用前提醒

- 请先备份原版 exe；不要用修改版执行启动器自动更新（更新会覆盖补丁，新版也可能不再适用）。
- 修改版启动器首次启动仍可能显示提示文本「需要先进行一次正版验证才能使用其他验证方式」，这是 UI 文案，不影响按钮选项。
- 第三方登录需要你的验证服务器（如 LittleSkin 等 Yggdrasil 服务）正常可用；外置登录下请勿同时使用微软账号登录。
- 本工具只改启动器本地判断逻辑，不涉及任何网络请求拦截或服务端校验绕过。

## 文件

```
patch_pcl_ce.py   补丁脚本（核心）
LICENSE           MIT
```

## 许可

本项目代码采用 MIT 许可；所修改的上游 PCL-CE 项目采用 Apache License 2.0。
