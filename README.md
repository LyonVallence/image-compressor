# 图片批量压缩工具（跨平台开发 / Windows 发布）

## 重要约定

`compress.py` 是原始业务脚本。请将你现有的完整脚本原样放在项目根目录，**不要用其他版本覆盖，也不要为了打包重写压缩算法**。

本工程只增加依赖声明、自动化测试和构建流程。测试通过后才会构建 Windows EXE。

## 项目结构

```text
image-compressor/
├── compress.py                 # 放入原始脚本，保持不变
├── requirements.txt
├── build_windows.bat
├── README.md
├── .gitignore
├── tests/
│   └── test_compress.py
└── .github/
    └── workflows/
        └── build-windows.yml
```

## macOS 本地运行

建议使用 Python 3.11，并在项目目录执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install "Pillow>=9.0"
```

交互模式：

```bash
python compress.py
```

命令行模式：

```bash
python compress.py "/path/to/images" --total-limit-mb 10
python compress.py "/path/to/images" --total-limit-mb 10 --zip
```

运行自动化测试：

```bash
python -m unittest discover -s tests -v
```

macOS 本地运行仍然是 Python 运行原脚本，不需要也不应该运行 Windows EXE。

## Windows 本地构建（可选）

在 Windows 安装 Python 3.11 x64 后，双击 `build_windows.bat`。脚本会先安装依赖、运行测试，再构建 EXE。

产物：

```text
dist/图片批量压缩工具.exe
```

## GitHub Actions 云端构建（无需 Windows 电脑）

1. 在 GitHub 创建一个仓库。
2. 将本工程文件上传到仓库。
3. 将你原有的完整 `compress.py` 放到仓库根目录。
4. 推送到 `main` 分支，或在 GitHub 仓库的 Actions 页面手动运行 `Test and Build Windows EXE`。
5. 工作流先分别在 `windows-latest` 和 `macos-latest` 运行测试。
6. 两个平台测试都通过后，才会在 Windows Runner 上打包 EXE。
7. 在该次 Actions 运行记录底部的 Artifacts 下载 `图片批量压缩工具-Windows-x64`。

也可以推送 `v1.0.0` 这样的 `v*` 标签触发构建。

## 自动化测试覆盖范围

- 中文文件名和 PNG 透明通道
- 损坏图片进入 `skip` 子目录
- ZIP 中文路径 UTF-8 标志位与 CRC
- 已存在输出目录被重建
- 原始图片不被修改

这些是回归测试，不替代对真实图片样本、极端文件大小和目标 Windows 版本的人工验收。

## 关于逻辑和兼容性

- 不修改 JPEG / PNG 压缩算法、总量配额计算、文件筛选、异常图片处理、暂存交付和 ZIP 打包逻辑。
- macOS 和 Windows 使用同一份 Python 源码。
- Windows EXE 使用 `--console`，保留原有交互输入和日志输出。
- 当前工程不会把 EXE 作为 macOS 程序；Windows EXE 不能在 macOS 原生双击运行。
- 你的原脚本中路径校验使用 `os.path.commonpath()`。若源目录和目标目录在 Windows 不同盘符，可能抛出 `ValueError`。本工程不擅自改变该逻辑；如确实需要支持跨盘符路径，应单独确认后再做最小修复并增加对应测试。

## 安全提醒

原脚本会删除已存在的输出目录及其内容。运行前请确认 `--out-dir` 指向专用输出目录，不要把重要数据放在其中。
