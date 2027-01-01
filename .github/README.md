# MSE 包发布自动化

本目录的脚本直接以 `Trenttouch/data` 的 `Trent‘s-branch` 为包源，不再依赖单独的测试包源仓库。

- 包目录（`*.mse-*`）和 MSE 可执行文件 `magicseteditor.exe` 都位于本分支根目录。
- `.github/scripts/build_packs.py` 会把选中的包、它们的传递依赖、中英文 locale 和可执行文件临时组合成一个 MSE 运行目录，再调用 MSE 自己的 `--create-installer`，最后生成与 MSE 更新页兼容的 `packages.txt` 和可选图标。
- 不指定 `--only` 时处理所有包。指定 `--only` 时，脚本会自动把所选包的传递依赖和 `*.mse-locale` 语言包一起构建并写入清单，避免向全新分发仓库只发布本体而缺少依赖；配合 `--merge-manifest` 可保留分发仓库已有的其他条目。
- 分发目标仍是 `Trenttouch/mse-ttversion-update-dist` 的 `main` 分支，`DIST_RAW_BASE` 指向其 raw 地址。

## 触发与安全开关

- 手动运行 Actions（`workflow_dispatch`）总是允许，可在 `only` 输入框填写空格分隔的包目录名，重建这些包及其传递依赖、语言包；留空会重建全部包。
- 推送不会自动发布，除非在仓库 **Settings → Secrets and variables → Actions → Variables** 中设置 `MSE_AUTO_PUBLISH=true`。默认保持未设置或 `false`，可直接在 Actions 页面手动触发。
- 跨仓库推送使用仓库 Secret `DIST_REPO_TOKEN`，该 Secret 必须配置在本 `Trenttouch/data` 仓库，而不是旧测试仓库。

## 本地验证

在分支根目录运行（示例只构建两个包并写入本地临时输出目录）：

```bash
python .github/scripts/build_packs.py --dist ../dist-check --merge-manifest --only magic-m15-social-mixed-HD.mse-style mood-swings-1ed.mse-style
```

`packages` 是本机 MSE 运行生成的包数据库，不属于包源，提交改动时不要加入。
