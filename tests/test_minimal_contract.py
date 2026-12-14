from pathlib import Path
import sys
import unittest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from apply_branding import properties

class MinimalOnlyContractTests(unittest.TestCase):
    def test_one_workflow(self):
        self.assertEqual([p.name for p in (ROOT/'.github/workflows').glob('*.yml')],['build.yml'])
    def test_no_legacy_rewriter(self):
        self.assertFalse((ROOT/'scripts/legacy_branding.py').exists())
        script=(ROOT/'scripts/apply_branding.py').read_text()
        self.assertNotIn('legacy_branding',script)
        self.assertIn("choices=['minimal']",script)
    def test_workflow_uses_only_minimal(self):
        text=(ROOT/'.github/workflows/build.yml').read_text()
        self.assertNotIn('identity_mode:',text)
        self.assertNotIn('compat',text)
        self.assertIn('Start version-named run of this same workflow',text)
        self.assertIn('--allow-replace --promote',text)
    def test_identity_stable(self):
        cfg=properties(ROOT/'branding.properties')
        self.assertEqual(cfg['appId'],'io.moonlit.quarry')
        self.assertEqual(cfg['codename'],'quarry')
        self.assertEqual(cfg['signerSha256'],'332e2d228364395bb1a601550076234adfacbc8d3ca4449a26c2625ec2fd3f42')

if __name__=='__main__':unittest.main()
