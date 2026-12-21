import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'templates'))
from verify_steps import verify

STUB = """
import json,os,sys
from pathlib import Path
stage, mode=sys.argv[1:]
print(stage)
with open('calls','a') as f:
    print(stage,file=f)
if stage == mode:
    sys.exit(1)
if stage == 'build':
    Path('binary').write_text('ok')
elif stage == 'focus' and mode in ('binary','config','src'):
    Path(mode).write_text('changed')
elif mode != 'missing':
    Path(os.environ['RELAY_REPORT']).write_text(json.dumps(dict(
        passed=int(mode!='zero'),failed=int(mode=='failed'),complete=mode!='incomplete')))
"""

class Steps(unittest.TestCase):
    def execute(self, mode):
        args = {s:[sys.executable,'-c',STUB,s,mode] for s in ('build','focus','full')}
        return verify(args, lambda:['src','config'], lambda:['binary'], self.logs)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir,Path.cwd())
        self.logs=Path(temp.name)
        for w in ['a','b']:
            folder=self.logs/w
            folder.mkdir()
            for name in ('src','config'):
                (folder/name).write_text('same')
        os.chdir(self.logs/'a')

    def test_stops(self):
        for mode in ('build','focus','full','zero','missing','incomplete','failed','binary','config','src'):
            with self.subTest(mode=mode):
                Path('calls').write_text('')
                with self.assertRaises((subprocess.CalledProcessError,ValueError,FileNotFoundError)):
                    self.execute(mode)
                expected=['build','focus','full'][:{'build':1,'full':3}.get(mode,2)]
                self.assertEqual(Path('calls').read_text().splitlines(),expected)

    def test_no_replay_or_cross_tree_reuse(self):
        for name in ['a','b']:
            os.chdir(self.logs/name)
            run=self.execute('ok')
            for _ in range(2):
                self.assertEqual((run/'full.log').read_text(),'full\n')
            self.assertEqual(Path('calls').read_text().splitlines(),['build','focus','full'])
