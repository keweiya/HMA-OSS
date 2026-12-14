import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import prepare

class ResolveTests(unittest.TestCase):
    def run_prepare(self, args, responses):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'provenance.json'
            with patch('sys.argv',['prepare.py','--output',str(p)]+args),patch('prepare.gh_json',side_effect=responses),patch.dict('os.environ',{'GITHUB_OUTPUT':''}):
                prepare.main()
                return json.loads(p.read_text())
    def test_latest_resolves_version_and_sha(self):
        data=self.run_prepare([],[{'tag_name':'oss-179'},{'sha':'a'*40}])
        self.assertEqual(data['upstreamRef'],'oss-179')
        self.assertEqual(data['upstreamSha'],'a'*40)
    def test_pinned_sha_matches(self):
        data=self.run_prepare(['--ref','oss-179','--sha','a'*40],[{'sha':'a'*40}])
        self.assertEqual(data['upstreamRef'],'oss-179')
    def test_moving_ref_fails(self):
        with self.assertRaisesRegex(ValueError,'ref moved'):
            self.run_prepare(['--ref','main','--sha','b'*40],[{'sha':'a'*40}])
    def test_unsafe_ref(self):
        with self.assertRaisesRegex(ValueError,'Invalid upstream ref'):
            self.run_prepare(['--ref','bad\nref'],[])

if __name__=='__main__':unittest.main()
