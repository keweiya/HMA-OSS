from pathlib import Path
import struct
import unittest
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[1]
class IconTests(unittest.TestCase):
    def test_overlay_contains_only_required_resources(self):
        names={str(p.relative_to(ROOT/'assets/icon')) for p in (ROOT/'assets/icon').rglob('*') if p.is_file()}
        expected={'mipmap-anydpi-v26/ic_launcher.xml','values/brand_icon.xml'}
        expected.update(f'mipmap-{density}/brand_icon_foreground.png' for density in ('mdpi','hdpi','xhdpi','xxhdpi','xxxhdpi'))
        self.assertEqual(names,expected)
    def test_png_dimensions(self):
        for density,size in [('mdpi',108),('hdpi',162),('xhdpi',216),('xxhdpi',324),('xxxhdpi',432)]:
            b=(ROOT/f'assets/icon/mipmap-{density}/brand_icon_foreground.png').read_bytes()
            self.assertEqual(b[:8],b'\x89PNG\r\n\x1a\n')
            self.assertEqual(struct.unpack('>II',b[16:24]),(size,size))
    def test_xml_valid(self):
        for p in (ROOT/'assets/icon').rglob('*.xml'):
            ET.parse(p)

if __name__=='__main__':unittest.main()
