import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from apply_branding import PatchError, replace, preflight, patch_minimal, patch_label, alias_compatibility
from configure_signing import escape

class BrandingTests(unittest.TestCase):
    def test_whitespace_tolerant_patch(self):
        self.assertEqual(replace('id  =  "old"', r'(id\s*=\s*)"[^"]*"', lambda m: m[1]+'"new"', 'id'), 'id  =  "new"')
    def test_patch_count_mismatch(self):
        with self.assertRaisesRegex(PatchError, 'found 0'):
            replace('unknown', r'id="old"', 'new', 'id')
    def test_ambiguous_patch(self):
        with self.assertRaisesRegex(PatchError, 'found 2'):
            replace('old old', 'old', 'new', 'ambiguous')
    def test_xml_attribute_order(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); p = root/'app/src/main/res/values/strings.xml';p.parent.mkdir(parents=True)
            p.write_text('<resources><string translatable="false" name="app_name">Upstream</string></resources>')
            patch_label(root, {'appLabel':'Quarry & Co'})
            self.assertIn('Quarry &amp; Co',p.read_text())
    def test_minimal_preserves_namespace(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for name,content in {
                'app/build.gradle.kts':'android { namespace = rootProject.extra["appPackageName"] as String\n defaultConfig {\n } }',
                'common/build.gradle.kts':'buildConfigField("String", "APP_PACKAGE_NAME", "\\"$appPackageName\\"")',
                'app/src/main/AndroidManifest.xml':'<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application><activity android:name="org.frknkrc44.hma_oss.ui.activity.MainActivity"/><activity-alias android:name=".MainActivityLauncher" android:targetActivity="org.frknkrc44.hma_oss.ui.activity.MainActivity"/></application></manifest>',
            }.items():
                p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(content)
            patch_minimal(root, {'appId':'io.moonlit.quarry'})
            alias_compatibility(root, {'appId':'io.moonlit.quarry'})
            self.assertIn('applicationId = "io.moonlit.quarry"',(root/'app/build.gradle.kts').read_text())
            self.assertIn('namespace = rootProject.extra',(root/'app/build.gradle.kts').read_text())
            manifest=(root/'app/src/main/AndroidManifest.xml').read_text()
            self.assertIn('io.moonlit.quarry.MainActivityLauncher',manifest)
            self.assertIn('org.frknkrc44.hma_oss.ui.activity.MainActivity',manifest)
            self.assertIn('io.moonlit.quarry.ui.activity.MainActivity',manifest)
    def test_properties_escape(self):
        self.assertEqual(escape('a b:c=d\\e\n'), 'a\\ b\\:c\\=d\\\\e\\n')

if __name__ == '__main__':
    unittest.main()
