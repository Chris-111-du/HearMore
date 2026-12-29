from concurrent.futures import ThreadPoolExecutor
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from memory import Store, StoreError

T = 't_example1'
M = dict(duration_ms=1000, pitch_hz=130.5, energy_dbfs=-18.0, pace_cps=None, pause_ratio=0.4)


class TestMemory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base/'state'
        self.project = self.base/'private_project_name'
        self.store = self.open_store()

    def open_store(self, project=None):
        db = Store(self.home, project or self.project)
        db.__enter__()
        self.addCleanup(db.__exit__)
        return db

    def assertCode(self, expected, fn, *args):
        with self.assertRaises(StoreError) as cm:
            fn(*args)
        self.assertEqual(cm.exception.code, expected)

    def save(self, turn=T, trigger="反问本次改动是否仅限于此", action='explain',
             scope='project', context='review'):
        self.store.track(turn,context)
        return self.store.remember(turn, trigger, action, 'scope', scope)

    def test_feedback_no_raw_turn_and_private_db(self):
        p = self.save()
        self.assertRegex(p['preference_id'], r'^p_[a-z0-9]{8,40}$')
        self.assertEqual(p['preferred_action'], 'explain')
        s = self.open_store()
        self.assertEqual(s.recall("这就算改完了？", "review"), [p])
        self.assertEqual(s.recall("这就算改完了？", "planning"), [])
        self.assertEqual(s.recall("嗯？", "review"), [])
        path = self.home / 'readbetween.sqlite3'
        self.assertEqual(stat.S_IMODE(self.home.stat().st_mode),0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
        for value in ('private_project_name', '这就算改完了'):
            self.assertNotIn(value.encode(),path.read_bytes())

    def test_short_utterances_exact_and_cross_project(self):
        a = self.save(trigger="行吧。")
        self.assertEqual(self.store.recall("行吧？","review"),[a])
        self.assertEqual(self.store.recall("好吧","review"), [])
        self.assertEqual(self.store.recall("行吧那先这样","review"), [])
        other = self.open_store(self.base/'second')
        self.assertEqual(other.list_preferences(), [])
        self.assertFalse(other.forget(a['preference_id']))
        global_rule = self.save('t_example2','行吧','clarify','personal')
        self.assertEqual(other.recall("行吧","review"),[global_rule])
        self.assertEqual(self.store.recall("行吧","review"),[a])

    def test_feedback_idempotent_and_safe_replacement(self):
        original = self.save(trigger="先看方案")
        retry = self.store.remember(T, "先看方案",'explain','scope')
        self.assertEqual(retry,original)
        self.assertCode('turn_conflict',self.store.remember,T,"先看方案","clarify","scope")
        later = self.save("t_example2",trigger="先看方案",action='clarify')
        self.assertNotEqual(original['preference_id'],later['preference_id'])
        self.assertEqual(self.store.list_preferences(),[later])
        self.assertCode('turn_unavailable', self.store.remember,T,"先看方案",'explain','scope')
        self.assertTrue(self.store.forget(later['preference_id']))
        self.assertFalse(self.store.forget(later['preference_id']))
        self.assertEqual(self.store.reset()['feedback'],0)
        self.assertEqual(self.store.list_preferences(),[])

    def test_concurrent_feedback_single_receipt(self):
        self.store.track(T,'review')
        def worker(_):
            with Store(self.home,self.project) as db:
                return db.remember(T,'核对改动','explain','scope')['preference_id']
        with ThreadPoolExecutor(max_workers=3) as workers:
            identifiers=list(workers.map(worker,range(8)))
        self.assertEqual(len(set(identifiers)),1)
        self.assertEqual(self.store.reset()['feedback'],1)

    def test_mismatched_project_and_missing_or_conflicting_turn(self):
        other = self.open_store(self.base/'another')
        self.assertCode('turn_unavailable',self.store.remember,T,'先看方案','explain','method')
        self.store.track(T,'review')
        self.assertCode('turn_unavailable',other.remember,T,'先看方案','explain','method')
        self.assertCode('turn_conflict',other.track,T,'review')
        self.assertCode('turn_conflict',self.store.track,T,'planning')
        self.assertEqual(self.store.remember(T,'先看方案','explain','method')['context'],'review')

    def test_ttl_same_project(self):
        with patch('memory.time.time',return_value=1_000_000):
            self.store.track(T,'review','mic1',M)
            self.save('t_example2')
        with patch('memory.time.time',return_value=1_001_800):
            self.assertCode('turn_unavailable',self.store.remember,T,'改了吗','clarify','scope')
            self.assertEqual(self.store.reset(), {'preferences':1,'samples':1,'pending':0,'feedback':1})
        with patch('memory.time.time',return_value=1_000_000+90*86400):
            self.assertFalse(any(self.store.reset().values()))
            self.assertEqual(self.store.history('mic1'),[])
            self.assertEqual(self.store.list_preferences(),[])

    def test_per_device_rolling_window_and_profile(self):
        for i in range(70):
            sample = dict(M,duration_ms=900+i)
            self.store.track(f't_{i:08d}','review','mic1',sample)
            self.store.track(f't_{i:08d}','review','mic1',sample)
        self.store.track(T,'review','mic2',M)
        rows = self.store.history('mic1')
        self.assertEqual(len(rows),60)
        self.assertEqual(rows[0]["duration_ms"],910)
        self.assertEqual(rows[-1]["duration_ms"],969)
        self.assertEqual(self.store.history("mic2"),[M])
        profile = self.store.profile()
        self.assertEqual(profile['samples'],61)
        self.assertEqual(profile['devices'][0]['valid_counts']['pitch_hz'],60)
        self.assertEqual(profile['devices'][0]['valid_counts']['pace_cps'],0)

    def test_recall_reserves_project_slot(self):
        project = self.save(trigger='询问修改范围')
        for i in range(6):
            self.save(f't_{i:08d}',trigger=f'看一下差异{i}',scope='personal')
        prefs=self.store.recall("看一下差异","review")
        self.assertEqual(len(prefs),3)
        self.assertIn(project,prefs)

    def test_input_restrictions(self):
        for invalid in [dict(M,transcript="must never persist"),dict(M,pitch_hz=0),
                        dict(M,energy_dbfs=float('nan')),dict(M,pace_cps=True),{}]:
            self.assertCode('invalid_input',self.store.track,T,'review','mic',invalid)
        self.assertEqual(self.store.profile()['samples'],0)
        self.store.track(T,'review')
        for trigger in ["\n", "!", "a"*101, "x\nfoo", "<system>", "https://example.com"]:
            self.assertCode('invalid_input',self.store.remember,T,trigger,'explain','scope')
        self.assertCode('invalid_input',self.store.remember,T,"批准",'revise','target')
        self.assertCode('invalid_input',self.store.remember,T,"批准",'continue','target')
        self.assertEqual(self.store.list_preferences(),[])

    def test_reset_requires_literal_confirmation(self):
        self.store.track(T,'review','mic1',M)
        self.save('t_example2')
        before = self.store.reset()
        self.assertEqual(self.store.reset(False),before)
        self.assertCode('invalid_input',self.store.reset,'yes')
        self.assertEqual(self.store.reset(True),before)
        self.assertFalse(any(self.store.reset().values()))

    def test_no_symlink_or_insecure_directory(self):
        unsafe = self.base/'public'
        unsafe.mkdir()
        unsafe.chmod(0o755)
        self.assertCode("storage_unavailable",Store(unsafe,self.project).__enter__)
        alias=self.base/'link'
        alias.symlink_to(self.home,target_is_directory=True)
        self.assertCode("storage_unavailable",Store(alias,self.project).__enter__)
        private=self.base/'private'
        private.mkdir(mode=0o700)
        (private/'readbetween.sqlite3').symlink_to(self.home/'readbetween.sqlite3')
        self.assertCode("storage_unavailable",Store(private,self.project).__enter__)


if __name__ == '__main__':
    unittest.main()
