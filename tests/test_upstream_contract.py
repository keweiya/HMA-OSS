"""Small upstream fixtures verify patch compatibility independently of network."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
from apply_branding import preflight, PatchError

class PreflightTests(unittest.TestCase):
    def fixture(self, root, java='21'):
        for name in ('build.gradle.kts','app/build.gradle.kts','common/build.gradle.kts','zygote/build.gradle.kts',
                     'app/src/main/AndroidManifest.xml','app/src/main/res/values/strings.xml','gradlew'):
            p=root/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_text('')
        (root/'build.gradle.kts').write_text('val javaVersion = JavaVersion.VERSION_'+java)
        return {'appId':'io.moonlit.quarry','appLabel':'Quarry','codename':'quarry','updateCheckApi':'https://example.test','moduleUpdateJson':'https://example.test'}
    def test_missing_required_file(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(PatchError,'required upstream file missing'):
                preflight(Path(d),{},'21')
    def test_jdk_drift_fails_early(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);cfg=self.fixture(root,'25')
            with patch('apply_branding.files',return_value=[]):
                with self.assertRaisesRegex(PatchError,'configured JDK 21'):
                    preflight(root,cfg,'21')
    def test_valid_contract(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);cfg=self.fixture(root)
            with patch('apply_branding.files',return_value=[]):
                preflight(root,cfg,'21')

if __name__=='__main__':
    unittest.main()
