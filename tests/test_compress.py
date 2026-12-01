import tempfile
import unittest
import zipfile
from decimal import Decimal
from pathlib import Path

from PIL import Image

import compress


def make_png(path, size=(32, 32), color=(255, 0, 0, 100)):
    Image.new("RGBA", size, color).save(path, format="PNG")


class CompressToolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "原始图片"
        self.source.mkdir()

    def test_png_alpha_and_chinese_filename_are_preserved(self):
        make_png(self.source / "透明图片.png")
        output = self.root / "输出结果"

        self.assertTrue(compress.run_compress(
            str(self.source), Decimal("1"), out_dir=str(output)
        ))

        result = output / "透明图片.png"
        self.assertTrue(result.is_file())

        with Image.open(result) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.mode, "RGBA")
            self.assertEqual(image.getpixel((0, 0))[3], 100)

    def test_corrupt_image_is_copied_to_output_root(self):
        corrupt_content = b"not a real jpeg"
        (self.source / "损坏图片.jpg").write_bytes(corrupt_content)
        make_png(self.source / "正常图片.png")
        output = self.root / "结果"

        self.assertTrue(compress.run_compress(
            str(self.source), Decimal("1"), out_dir=str(output)
        ))

        # 损坏图片直接复制到输出目录根目录
        self.assertEqual(
            (output / "损坏图片.jpg").read_bytes(),
            corrupt_content
        )

        # 正常图片仍然正常压缩
        self.assertTrue((output / "正常图片.png").is_file())

        # 不再创建 skip 子目录
        self.assertFalse((output / "skip").exists())

    def test_zip_contains_chinese_names_and_passes_crc(self):
        make_png(self.source / "中文文件名.png")
        output = self.root / "压缩结果"
        zip_path = self.root / "压缩结果.zip"

        self.assertTrue(compress.run_compress(
            str(self.source),
            Decimal("1"),
            out_dir=str(output),
            make_zip=True,
            zip_out=str(zip_path),
        ))

        # ZIP 文件成功生成
        self.assertTrue(zip_path.is_file())

        # ZIP 打包成功后，自动删除原输出目录
        self.assertFalse(output.exists())

        # 验证 ZIP 内文件及 CRC
        with zipfile.ZipFile(zip_path) as archive:
            names = archive.namelist()
            self.assertIn("压缩结果/中文文件名.png", names)
            self.assertIsNone(archive.testzip())

            info = archive.getinfo("压缩结果/中文文件名.png")
            self.assertTrue(info.flag_bits & 0x800)

    def test_existing_output_directory_is_recreated(self):
        make_png(self.source / "a.png")
        output = self.root / "output"
        output.mkdir()
        (output / "old-data.txt").write_text(
            "remove me", encoding="utf-8"
        )

        self.assertTrue(compress.run_compress(
            str(self.source), Decimal("1"), out_dir=str(output)
        ))

        self.assertFalse((output / "old-data.txt").exists())
        self.assertTrue((output / "a.png").is_file())

    def test_original_files_are_not_modified(self):
        source_file = self.source / "原图.png"
        make_png(source_file)
        before = source_file.read_bytes()

        self.assertTrue(compress.run_compress(
            str(self.source),
            Decimal("1"),
            out_dir=str(self.root / "output")
        ))

        self.assertEqual(source_file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main(verbosity=2)
