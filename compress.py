#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
批量压缩目录下的 JPG/JPEG/PNG 图片，限制输出图片的总大小（默认 10MB）。

规则：
  - 仅统计当前目录下的 .jpg/.jpeg/.png 文件，不递归，扩展名不区分大小写；
  - 总上限按文件字节数计算：1MB=1,000,000 字节，不包含磁盘块分配产生的额外占用；
  - 单张配额 KB = floor(总大小 MB * 1,000,000 / 1024 / 可处理图片数量)；
  - 单张配额按 1KB=1024 字节向下取整，保证所有文件的总字节数不超限；
  - --kb-base 保留用于大小展示和压缩接口换算，不改变总量和单张字节上限；
  - JPG/JPEG：保留格式，使用 JPEG quality 二分法，必要时缩小尺寸；
  - PNG：保留格式和透明通道，使用 optimize=True，必要时缩小尺寸；
  - 已满足单张配额的图片原样复制，其余图片持续压缩，必要时缩小至 1×1；
  - 无法解码的异常图片（如文件截断、损坏）原样复制到输出目录下的 skip 子目录，
    不参与单张配额和总大小统计，也不影响其余图片的处理；
  - 全部可处理图片先暂存，文件名、数量和总大小全部校验通过后，才交付完整输出目录；
  - 可处理图片必须全部输出；可处理图片压缩后仍超配额则整个任务失败并返回非零退出码；
  - 不修改/移动原图片；默认输出到同级 <原目录名>_compressed；
  - 输出目录已存在时，先删除整个目录及其内容，再重新创建，请勿存放其他数据；
  - 拒绝将源目录、源目录的祖先目录或符号链接作为输出目录；
  - 加 --zip 时，交付完成后把输出目录整体打包成 ZIP，文件名以 UTF-8 写入
    并设置 UTF-8 标志位（bit 11），在 Windows 资源管理器解压中文名不会乱码；
    ZIP 默认放在输出目录同级，名称为 <输出目录名>.zip，不含 __MACOSX 等垃圾条目。

用法：
    source /Users/super/miniconda3/bin/activate dev
    python compress.py "/path/to/images" --total-limit-mb 10
    python compress.py "/path/to/images" --total-limit-mb 10 --out-dir "/path/to/output"
    python compress.py "/path/to/images" --total-limit-mb 10 --zip

不带参数时进入交互模式。
运行环境：Python >= 3.7，Pillow >= 9.0。
"""

import os
import io
import sys
import shutil
import tempfile
import argparse
import zipfile
import unicodedata
from decimal import Decimal, InvalidOperation
from fractions import Fraction

from PIL import Image


BYTES_PER_MB = 1_000_000

# 无法解码的图片统一存放在输出目录下的该子目录，不参与配额统计。
SKIP_DIR_NAME = "skip"


# ============================================================
# Pillow 版本兼容
# ============================================================

try:
    RESAMPLE_LANCZOS = Image.Resampling.LANCZOS
except AttributeError:
    RESAMPLE_LANCZOS = Image.LANCZOS


# ============================================================
# 工具方法
# ============================================================

def configure_console_encoding():
    """统一控制台输出编码，避免 Windows 下中文输出出现 UnicodeEncodeError。"""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(
                encoding="utf-8",
                errors="replace"
            )

def get_size_kb(data: bytes, kb_base: int = 1000) -> float:
    """计算数据大小 KB。"""
    return len(data) / kb_base


def save_jpeg(img: Image.Image, quality: int) -> bytes:
    """
    将图片保存为 JPEG。

    JPEG 不支持透明通道，因此：
      RGBA / P / LA -> RGB

    返回 JPEG 二进制数据。
    """
    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def save_png(img: Image.Image) -> bytes:
    """
    将图片保存为 PNG。

    不改变图片模式，因此：
      RGBA -> RGBA
      P    -> P
      RGB  -> RGB
      L    -> L

    可以保留 PNG 的透明通道。
    """
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


# ============================================================
# JPEG 压缩
# ============================================================

def compress_jpeg_to_target(
    img: Image.Image,
    target_kb: float,
    min_quality: int = 1,
    max_quality: int = 92,
    kb_base: int = 1000,
):
    """
    对 JPEG 使用二分法寻找最大的可用 quality。

    返回：

        (data, quality)

    如果 quality 降到最低仍然超过目标大小：

        (None, None)

    表示需要缩小图片尺寸。
    """
    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")

    low = min_quality
    high = max_quality
    best_data = None
    best_quality = None

    # 先尝试最高质量
    data = save_jpeg(img, high)
    if get_size_kb(data, kb_base) <= target_kb:
        return data, high

    # 再尝试最低质量
    data = save_jpeg(img, low)
    if get_size_kb(data, kb_base) > target_kb:
        return None, None

    # 二分寻找最大的满足条件的 quality
    while low <= high:
        mid = (low + high) // 2
        data = save_jpeg(img, mid)
        size_kb = get_size_kb(data, kb_base)

        if size_kb <= target_kb:
            best_data = data
            best_quality = mid
            # 当前满足要求，尝试更高质量
            low = mid + 1
        else:
            # 当前质量太高，继续降低
            high = mid - 1

    return best_data, best_quality


def compress_jpeg(
    img: Image.Image,
    target_kb: float,
    min_quality: int = 1,
    scale_step: float = 0.9,
    min_side: int = 10,
    kb_base: int = 1000,
):
    """
    压缩 JPEG。

    先降低 quality。
    如果 quality 已经最低仍然超标，则缩小尺寸。

    返回：

        data,
        quality_used,
        final_size
    """
    current_img = img

    while True:
        data, quality = compress_jpeg_to_target(
            current_img,
            target_kb,
            min_quality=min_quality,
            kb_base=kb_base,
        )
        if data is not None:
            return data, quality, current_img.size

        # quality 已经最低仍然超标，开始缩小图片尺寸
        w, h = current_img.size
        new_w = max(1, int(w * scale_step))
        new_h = max(1, int(h * scale_step))

        # 防止尺寸不再变化
        if (new_w, new_h) == (w, h):
            data = save_jpeg(current_img, min_quality)
            return data, min_quality, current_img.size

        # 达到最小尺寸
        if min(new_w, new_h) < min_side:
            data = save_jpeg(current_img, min_quality)
            return data, min_quality, current_img.size

        current_img = current_img.resize(
            (new_w, new_h),
            RESAMPLE_LANCZOS,
        )


# ============================================================
# PNG 压缩
# ============================================================

def compress_png(
    img: Image.Image,
    target_kb: float,
    scale_step: float = 0.9,
    min_side: int = 10,
    kb_base: int = 1000,
):
    """
    压缩 PNG。

    PNG 没有 JPEG 那样的 quality 参数。

    因此策略是：

        optimize=True
              ↓
        如果超标
              ↓
        缩小尺寸 10%
              ↓
        optimize=True
              ↓
        重复

    PNG 始终保持 PNG 格式，并保留透明通道。

    返回：

        data,
        quality_used,
        final_size

    PNG 没有 quality 参数，因此 quality 返回 None。
    """
    current_img = img

    while True:
        # PNG 无损优化
        data = save_png(current_img)
        size_kb = get_size_kb(data, kb_base)
        if size_kb <= target_kb:
            return data, None, current_img.size

        # PNG optimize 后仍然超标，开始缩小尺寸
        w, h = current_img.size
        new_w = max(1, int(w * scale_step))
        new_h = max(1, int(h * scale_step))

        # 防止尺寸不再变化
        if (new_w, new_h) == (w, h):
            return data, None, current_img.size

        # 达到最小尺寸
        if min(new_w, new_h) < min_side:
            return data, None, current_img.size

        current_img = current_img.resize(
            (new_w, new_h),
            RESAMPLE_LANCZOS,
        )


# ============================================================
# 单张图片压缩
# ============================================================

def compress_image_data(
    img: Image.Image,
    target_kb: float,
    image_type: str,
    min_quality: int = 1,
    scale_step: float = 0.9,
    min_side: int = 10,
    kb_base: int = 1000,
):
    """
    根据图片类型选择压缩策略。

    image_type：

        "jpeg"
        "png"
    """
    if image_type == "jpeg":
        return compress_jpeg(
            img,
            target_kb,
            min_quality=min_quality,
            scale_step=scale_step,
            min_side=min_side,
            kb_base=kb_base,
        )
    elif image_type == "png":
        return compress_png(
            img,
            target_kb,
            scale_step=scale_step,
            min_side=min_side,
            kb_base=kb_base,
        )
    else:
        raise ValueError(f"不支持的图片类型: {image_type}")


# ============================================================
# 异常图片处理
# ============================================================

def probe_image(path: str):
    """
    完整解码一次，确认图片可用。

    返回：

        (True, None)        图片可用
        (False, 原因字符串)  图片损坏、截断或格式不受支持

    截断文件只有在 load() 解码时才会报错，因此不能只做 open()。
    """
    try:
        with Image.open(path) as img:
            img.load()
    except Exception as e:
        return False, str(e)
    return True, None


def split_problem_images(directory: str, image_files):
    """
    把无法解码的图片从待压缩列表中分离出来。

    返回：

        good_files, problem_files

    其中 problem_files 为 [(文件名, 失败原因), ...]。
    分离后单张损坏图片不再中断整批任务。
    """
    good_files = []
    problem_files = []

    for fname in image_files:
        ok, reason = probe_image(os.path.join(directory, fname))
        if ok:
            good_files.append(fname)
        else:
            problem_files.append((fname, reason))
            print(
                f"  [异常] 无法解码，将原样复制到 {SKIP_DIR_NAME} 目录: "
                f"{fname} ({reason})"
            )

    return good_files, problem_files


def copy_problem_images(directory: str, problem_files, skip_dir: str):
    """把异常图片原样复制到 skip 目录，便于人工排查或重新导出。"""
    os.makedirs(skip_dir, exist_ok=True)

    for fname, _reason in problem_files:
        src_path = os.path.join(directory, fname)
        dst_path = os.path.join(skip_dir, fname)
        try:
            shutil.copy2(src_path, dst_path)
            if os.path.getsize(dst_path) != os.path.getsize(src_path):
                raise OSError("复制后的文件大小不完整")
        except Exception as e:
            raise RuntimeError(f"复制异常图片失败: {fname} ({e})") from e


# ============================================================
# 总量配额与输出目录校验
# ============================================================

def parse_total_limit_mb(value) -> Decimal:
    """读取有限正数，保留十进制精度，避免向下取整时的浮点误差。"""
    try:
        limit = Decimal(str(value))
    except InvalidOperation:
        raise argparse.ArgumentTypeError("总大小上限 MB 必须是有限正数")

    if not limit.is_finite() or limit <= 0:
        raise argparse.ArgumentTypeError("总大小上限 MB 必须是有限正数")
    return limit


def calculate_quota(total_limit_mb: Decimal, image_count: int):
    """返回总字节上限、向下取整的单张 KB 配额和单张字节上限。"""
    if image_count <= 0:
        raise ValueError("图片数量必须大于 0")

    # Fraction 保证除法和向下取整精确，不受浮点或 Decimal 精度限制。
    limit = Fraction(parse_total_limit_mb(total_limit_mb))
    total_limit_bytes = (limit.numerator * BYTES_PER_MB) // limit.denominator
    quota_kb = total_limit_bytes // (1024 * image_count)
    return total_limit_bytes, quota_kb, quota_kb * 1024


def validate_output_directory(directory: str, out_dir: str, image_files):
    """删除输出目录前检查路径，防止误删源目录或待处理图片。"""
    source_real = os.path.realpath(directory)
    output_real = os.path.realpath(out_dir)

    if os.path.commonpath([source_real, output_real]) == output_real:
        raise ValueError("输出目录不能是源目录或源目录的祖先目录")
    if os.path.islink(out_dir):
        raise ValueError("输出目录不能是符号链接，请指定独立的真实目录")
    if os.path.lexists(out_dir) and not os.path.isdir(out_dir):
        raise ValueError("输出路径已存在，但不是目录")

    # 源图片可能通过符号链接指向输出目录，清理前也需要保护。
    for fname in image_files:
        image_real = os.path.realpath(os.path.join(directory, fname))
        if os.path.commonpath([image_real, output_real]) == output_real:
            raise ValueError(f"源图片指向输出目录，不能清理: {fname}")


# ============================================================
# ZIP 打包
# ============================================================

# macOS 生成的资源分支等条目，Windows 侧只会变成垃圾文件。
ZIP_JUNK_NAMES = ("__MACOSX", ".DS_Store")


def is_zip_junk(name: str) -> bool:
    """判断是否为 macOS 生成、Windows 侧不需要的条目。"""
    return name in ZIP_JUNK_NAMES or name.startswith("._")


def validate_zip_path(directory: str, out_dir: str, zip_path: str) -> None:
    """ZIP 不能写进源目录或输出目录，避免污染原图或打包自身。"""
    if os.path.isdir(zip_path):
        raise ValueError("ZIP 输出路径已存在，但它是目录")

    source_real = os.path.realpath(directory)
    output_real = os.path.realpath(out_dir)
    zip_real = os.path.realpath(zip_path)

    if os.path.commonpath([source_real, zip_real]) == source_real:
        raise ValueError("ZIP 路径不能位于源目录内，原图目录必须保持不变")
    if os.path.commonpath([output_real, zip_real]) == output_real:
        raise ValueError("ZIP 路径不能位于输出目录内，否则会把 ZIP 自身也打进去")


def package_output_dir(out_dir: str, zip_path: str) -> int:
    """
    把输出目录整体打包成 Windows 可直接解压的 ZIP。

    文件名统一转成 NFC 并用 UTF-8 写入，zipfile 会同时设置通用标志位
    bit 11（0x800）。缺少该标志位时，Windows 资源管理器会按本地代码页
    解读 UTF-8 字节，中文文件名就会显示成乱码。

    先写临时文件，校验通过后再原子替换，不留下残缺 ZIP。
    返回 ZIP 内的文件条目数。
    """
    root_name = unicodedata.normalize(
        "NFC", os.path.basename(os.path.normpath(out_dir))
    )
    fd, temp_zip = tempfile.mkstemp(
        prefix=".compress_zip_",
        suffix=".tmp",
        dir=os.path.dirname(zip_path) or ".",
    )
    os.close(fd)
    entries = []

    try:
        with zipfile.ZipFile(
            temp_zip, "w", zipfile.ZIP_DEFLATED, allowZip64=True
        ) as zf:
            for dirpath, dirnames, filenames in os.walk(out_dir):
                dirnames[:] = sorted(d for d in dirnames if not is_zip_junk(d))
                rel = os.path.relpath(dirpath, out_dir)
                arc_dir = (
                    root_name
                    if rel == "."
                    else root_name + "/" + rel.replace(os.sep, "/")
                )
                for fname in sorted(filenames):
                    if is_zip_junk(fname):
                        continue
                    src_path = os.path.join(dirpath, fname)
                    arcname = arc_dir + "/" + unicodedata.normalize("NFC", fname)
                    zf.write(src_path, arcname, zipfile.ZIP_DEFLATED)
                    entries.append((arcname, os.path.getsize(src_path)))

        with zipfile.ZipFile(temp_zip) as zf:
            infos = zf.infolist()
            if sorted(info.filename for info in infos) != sorted(
                name for name, _size in entries
            ):
                raise RuntimeError("ZIP 内文件清单与输出目录不一致")
            for info, (_name, size) in zip(infos, entries):
                if info.file_size != size:
                    raise RuntimeError(f"ZIP 内文件大小不一致: {info.filename}")
                if not info.filename.isascii() and not info.flag_bits & 0x800:
                    raise RuntimeError(
                        f"ZIP 缺少 UTF-8 文件名标志位: {info.filename}"
                    )
            if zf.testzip() is not None:
                raise RuntimeError("ZIP 内文件 CRC 校验失败")

        os.replace(temp_zip, zip_path)
    except Exception:
        if os.path.exists(temp_zip):
            os.remove(temp_zip)
        raise

    return len(entries)


# ============================================================
# 交互模式
# ============================================================

def run_interactive():
    """双击运行 / 不带命令行参数时进入交互模式。"""
    print("=== JPG / PNG 批量压缩工具 ===\n")
    print("注意：已有输出目录及其全部内容会被删除并重建。\n")
    print("提示：无法解码的异常图片会被原样复制到输出目录下的 skip 子目录，"
          "不参与配额统计。\n")

    directory = input(
        "请输入图片所在目录路径，然后回车："
    ).strip().strip('"')
    if not directory:
        print("未输入目录，程序退出。")
        input("按回车键关闭窗口...")
        sys.exit(1)

    limit_input = input(
        "请输入所有输出图片的总大小上限 MB（1MB=1,000,000 字节，直接回车默认 10）："
    ).strip()
    try:
        total_limit_mb = parse_total_limit_mb(limit_input or "10")
    except argparse.ArgumentTypeError:
        print("输入无效，使用默认值 10MB")
        total_limit_mb = Decimal("10")

    out_input = input(
        "请输入输出目录（直接回车使用默认 <原目录名>_compressed）："
    ).strip().strip('"')
    out_dir = out_input if out_input else None

    zip_input = input(
        "是否需要打包成 ZIP 发回 Windows（直接回车默认打包，输入 n 跳过）："
    ).strip().lower()
    make_zip = zip_input not in ("n", "no")

    print()
    completed = run_compress(
        directory,
        total_limit_mb,
        min_quality=1,
        out_dir=out_dir,
        kb_base=1000,
        make_zip=make_zip,
    )
    print()
    message = "全部处理成功" if completed else "处理失败，请查看上方错误并重试"
    input(f"{message}，按回车键关闭窗口...")
    return 0 if completed else 1


# ============================================================
# 批量处理
# ============================================================

def compress_all_images(
    directory: str,
    image_files,
    staging_dir: str,
    target_bytes: int,
    min_quality: int,
    kb_base: int,
):
    """将全部图片写入暂存目录；任何一张失败都中止，不返回缺图结果。"""
    target_kb = target_bytes / kb_base
    success = 0
    copied_small = 0

    for fname in image_files:
        src_path = os.path.join(directory, fname)
        dst_path = os.path.join(staging_dir, fname)
        try:
            original_size = os.path.getsize(src_path)
        except OSError as e:
            raise RuntimeError(f"无法读取图片大小: {fname} ({e})") from e
        original_size_kb = original_size / kb_base
        ext = os.path.splitext(fname)[1].lower()
        image_type = "jpeg" if ext in (".jpg", ".jpeg") else "png"

        # 原图已经满足大小要求，直接复制到暂存目录。
        if original_size <= target_bytes:
            try:
                with open(src_path, "rb") as f:
                    data = f.read()
                if len(data) > target_bytes:
                    raise ValueError("源文件大小已变化，超过单张配额，请重新运行")
                with open(dst_path, "wb") as f:
                    f.write(data)
                if os.path.getsize(dst_path) != len(data):
                    raise OSError("复制后的文件大小不完整")
            except Exception as e:
                raise RuntimeError(f"复制失败: {fname} ({e})") from e
            copied_small += 1
            print(
                f"  已满足（原样复制到暂存目录）: {fname} "
                f"({original_size_kb:.1f}KB)"
            )
            continue

        # 打开图片
        try:
            img = Image.open(src_path)
            try:
                img.load()
            except Exception:
                img.close()
                raise
        except Exception as e:
            raise RuntimeError(f"无法打开图片: {fname} ({e})") from e

        # 保留原压缩策略，将批量任务的最小边长放宽至 1，继续缩小而不跳过。
        try:
            data, used_quality, final_size = compress_image_data(
                img,
                target_kb,
                image_type=image_type,
                min_quality=min_quality,
                min_side=1,
                kb_base=kb_base,
            )
        except Exception as e:
            raise RuntimeError(f"压缩失败: {fname} ({e})") from e
        finally:
            img.close()

        if len(data) > target_bytes:
            raise RuntimeError(
                f"{fname} 已缩小至 {final_size}，按当前压缩策略仍需 {len(data)} 字节，"
                f"超过单张配额 {target_bytes} 字节。"
                "无法同时满足全部图片输出和当前上限，请提高 --total-limit-mb 后重试。"
            )

        try:
            with open(dst_path, "wb") as f:
                f.write(data)
            if os.path.getsize(dst_path) != len(data):
                raise OSError("写入后的文件大小不完整")
        except Exception as e:
            raise RuntimeError(f"写入失败: {fname} ({e})") from e

        new_size_kb = get_size_kb(data, kb_base)
        quality_info = (
            f"quality={used_quality}"
            if image_type == "jpeg"
            else "PNG optimize"
        )
        print(
            f"  {fname}: {original_size_kb:.1f}KB -> {new_size_kb:.1f}KB "
            f"({quality_info}, 尺寸={final_size}) [已暂存]"
        )
        success += 1

    return success, copied_small


def run_compress(
    directory: str,
    total_limit_mb: Decimal,
    min_quality: int = 1,
    out_dir: str = None,
    kb_base: int = 1000,
    make_zip: bool = False,
    zip_out: str = None,
):
    """仅在全部图片成功交付且总大小达标时返回 True。"""
    directory = os.path.abspath(os.path.expanduser(directory))
    if not os.path.isdir(directory):
        print(f"目录不存在: {directory}")
        return False

    try:
        total_limit_mb = parse_total_limit_mb(total_limit_mb)
        if kb_base not in (1000, 1024):
            raise ValueError("kb_base 必须为 1000 或 1024")
    except (argparse.ArgumentTypeError, ValueError) as e:
        print(f"[错误] 参数无效: {e}")
        return False

    # 默认输出目录
    out_dir = os.path.abspath(os.path.expanduser(
        out_dir or (directory.rstrip("/\\") + "_compressed")
    ))

    # 指定 --zip-out 时隐含启用打包。
    zip_path = None
    if make_zip or zip_out:
        zip_path = os.path.abspath(os.path.expanduser(
            zip_out or (out_dir.rstrip("/\\") + ".zip")
        ))

    try:
        # 仅统计当前目录内支持的图片文件，保留原脚本的扩展名筛选规则。
        image_files = sorted(
            f for f in os.listdir(directory)
            if f.lower().endswith((".jpg", ".jpeg", ".png"))
            and os.path.isfile(os.path.join(directory, f))
        )
        validate_output_directory(directory, out_dir, image_files)
        if zip_path:
            validate_zip_path(directory, out_dir, zip_path)
    except (OSError, ValueError) as e:
        print(f"[错误] 目录校验失败: {e}")
        return False

    # 已存在的目录无论是否为空，都必须删除后重新创建。
    try:
        if os.path.exists(out_dir):
            print(f"删除并重建输出目录: {out_dir}")
            shutil.rmtree(out_dir)
        os.makedirs(out_dir)
    except OSError as e:
        print(f"[错误] 无法清理或创建输出目录: {out_dir} ({e})")
        return False

    if not image_files:
        print("目录下没有找到 .jpg / .jpeg / .png 文件，输出目录为空。")
        return True

    # 先完整解码一次，把损坏/截断的图片分离出去，避免单张异常中断整批任务。
    print(f"正在检查图片完整性（异常图片将复制到 {SKIP_DIR_NAME} 目录）...")
    good_files, problem_files = split_problem_images(directory, image_files)

    total_limit_bytes = 0
    quota_kb = 0
    target_bytes = 0
    if good_files:
        total_limit_bytes, quota_kb, target_bytes = calculate_quota(
            total_limit_mb, len(good_files)
        )
        if target_bytes == 0:
            print(
                f"[错误] 任务失败：{len(good_files)} 张可处理图片的单张配额向下取整后为 0KB，"
                "无法输出全部图片，请提高 --total-limit-mb 后重试。"
            )
            return False

    print(
        f"共找到 {len(image_files)} 张图片：{len(good_files)} 张参与压缩，"
        f"{len(problem_files)} 张无法解码将复制到 {SKIP_DIR_NAME} 目录。"
    )
    if good_files:
        print(
            f"总大小上限 <= {total_limit_mb}MB（{total_limit_bytes} 字节），"
            f"单张配额 <= {quota_kb}KB（{target_bytes} 字节，1KB=1024 字节）"
        )
        print(f"下方图片大小展示按 1KB={kb_base} 字节计算。")
    print(f"全部图片校验通过后统一交付到: {out_dir}\n")

    # 暂存目录与输出目录同级，保证同一文件系统内整体重命名。
    # 任一可处理图片失败时自动清理暂存内容，不在输出目录留下缺图的半成品。
    problem_names = sorted(fname for fname, _reason in problem_files)

    try:
        with tempfile.TemporaryDirectory(
            prefix=".compress_",
            dir=os.path.dirname(out_dir),
        ) as staging_dir:
            skip_dir = os.path.join(staging_dir, SKIP_DIR_NAME)
            if problem_files:
                copy_problem_images(directory, problem_files, skip_dir)

            success = 0
            copied_small = 0
            if good_files:
                success, copied_small = compress_all_images(
                    directory, good_files, staging_dir,
                    target_bytes, min_quality, kb_base,
                )
                if success + copied_small != len(good_files):
                    raise RuntimeError("处理数量不一致，未交付结果")

            # 正常图片必须与可处理清单一致，skip 子目录只包含异常图片。
            expected_names = sorted(
                good_files + ([SKIP_DIR_NAME] if problem_files else [])
            )
            if sorted(os.listdir(staging_dir)) != expected_names:
                raise RuntimeError("输出文件名或数量与源图片不一致，未交付结果")
            if problem_files and sorted(os.listdir(skip_dir)) != problem_names:
                raise RuntimeError(
                    f"{SKIP_DIR_NAME} 目录内容与异常图片不一致，未交付结果"
                )

            sizes = [
                os.path.getsize(os.path.join(staging_dir, fname))
                for fname in good_files
            ]
            output_bytes = sum(sizes)
            if good_files and (
                any(size > target_bytes for size in sizes)
                or output_bytes > total_limit_bytes
            ):
                raise RuntimeError("输出大小校验未通过，未交付结果")

            # skip 目录的异常图片不计入配额，仅用于告知占用体积。
            skip_bytes = sum(
                os.path.getsize(os.path.join(skip_dir, fname))
                for fname in problem_names
            )

            # 只替换前面重建的空目录；若有其他程序写入则停止，不覆盖额外数据。
            if os.path.islink(out_dir) or os.listdir(out_dir):
                raise RuntimeError("输出目录被其他程序修改，未交付结果")

            # Windows 不允许 os.replace() 直接覆盖一个已存在的目录。
            # 这里已经确认输出目录为空，因此先删除空目录，再交付暂存目录。
            os.rmdir(out_dir)
            os.replace(staging_dir, out_dir)
    except Exception as e:
        print(f"\n[错误] 任务失败: {e}")
        print("未交付缺图结果，全部原图保持不变。请解决上述问题后重新运行。")
        return False

    # 交付完成后再打包 ZIP；打包失败时保留已交付的图片目录。
    if zip_path:
        try:
            entry_count = package_output_dir(out_dir, zip_path)
        except Exception as e:
            print(f"\n[错误] ZIP 打包失败: {e}")
            print(f"图片结果已输出到: {out_dir}，但 ZIP 未生成。")
            return False
        zip_size = os.path.getsize(zip_path)
        print(
            f"\nZIP 打包完成（UTF-8 文件名，Windows 解压不会乱码）："
            f"{entry_count} 个文件，{zip_size} 字节，"
            f"ZIP 内顶层目录为 {os.path.basename(out_dir)}"
        )
        print(f"发送该 ZIP 到 Windows 即可: {zip_path}")

    if not good_files:
        print(
            f"\n[警告] 全部 {len(image_files)} 张图片都无法解码，"
            f"已原样复制到 {SKIP_DIR_NAME} 目录，未生成任何压缩结果。"
        )
        print(f"结果目录: {out_dir}")
        return False

    print(
        f"\n完成：共 {len(image_files)} 张图片，"
        f"压缩 {success} 张，原样复制 {copied_small} 张，"
        f"异常转入 {SKIP_DIR_NAME} {len(problem_files)} 张，数量和文件名校验通过。"
    )
    print(
        f"输出总大小（文件字节数）: {output_bytes} 字节 "
        f"（{output_bytes / BYTES_PER_MB:.6f}MB），"
        f"上限 {total_limit_bytes} 字节"
    )
    if problem_files:
        print(
            f"{SKIP_DIR_NAME} 目录不参与配额统计，占用 {skip_bytes} 字节: "
            f"{os.path.join(out_dir, SKIP_DIR_NAME)}"
        )
    print(f"全部原图未做任何修改，结果均在: {out_dir}")
    return True


# ============================================================
# main
# ============================================================

def main():
    # 双击运行 / 不带参数
    if len(sys.argv) == 1:
        return run_interactive()

    parser = argparse.ArgumentParser(
        description=(
            "批量压缩全部 JPG/JPEG/PNG，确保数量一致且总大小不超限"
            "（不修改原图；无法解码的图片复制到输出目录的 skip 子目录且不计入配额；"
            "已有输出目录及其全部内容会被删除并重建）"
        )
    )
    parser.add_argument("directory", help="原图片所在目录")
    parser.add_argument(
        "--total-limit-mb",
        type=parse_total_limit_mb,
        default=Decimal("10"),
        help=(
            "所有输出图片的文件总大小上限（MB），默认 10，1MB=1,000,000 字节；"
            "不按磁盘实际占用计算"
        ),
    )
    parser.add_argument(
        "--min-quality",
        type=int,
        default=1,
        help="JPEG 允许的最低 quality，默认 1",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help=(
            "输出目录，默认是与原目录同级的 <原目录名>_compressed；"
            "已有目录及其全部内容会被删除并重建"
        ),
    )
    parser.add_argument(
        "--kb-base",
        type=int,
        default=1000,
        choices=[1000, 1024],
        help=(
            "图片大小展示及压缩接口换算的 KB 基数：1000（默认）或 1024；"
            "总上限固定按 1MB=1,000,000 字节，单张配额按 1KB=1024 字节向下取整"
        ),
    )
    parser.add_argument(
        "--zip",
        dest="make_zip",
        action="store_true",
        help=(
            "处理完成后把输出目录打包成 ZIP，文件名带 UTF-8 标志位，"
            "在 Windows 解压中文名不会乱码"
        ),
    )
    parser.add_argument(
        "--zip-out",
        default=None,
        help="ZIP 输出路径，默认与输出目录同级的 <输出目录名>.zip",
    )
    args = parser.parse_args()
    completed = run_compress(
        args.directory,
        args.total_limit_mb,
        min_quality=args.min_quality,
        out_dir=args.out_dir,
        kb_base=args.kb_base,
        make_zip=args.make_zip,
        zip_out=args.zip_out,
    )
    return 0 if completed else 1


if __name__ == "__main__":
    configure_console_encoding()
    sys.exit(main())
