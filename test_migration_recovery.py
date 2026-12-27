import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4


from repository_migration import investigate,ROOT
from recovery import Recovery
from job_journal import JobJournal
from test_rag_team import SourceTrial
from crash_migration_worker import arguments


class JournalTests(unittest.TestCase):
    def test_request_idempotency_and_restart_detection(self):
        with TemporaryDirectory() as folder:
            store=JobJournal(folder)
            first,_=store.submit({'a':1},'key')
            second,created=store.submit({'a':1},'key')
            self.assertFalse(created);self.assertEqual(first['id'],second['id'])
            with self.assertRaises(ValueError):store.submit({'a':2},'key')
            self.assertTrue(store.claim(first['id']));self.assertFalse(store.claim(first['id']))
            queued,_=store.submit({'a':3},'queued-key')
            store.close();store=JobJournal(folder)
            self.assertEqual(store.get(first['id'])['status'],'interrupted')
            self.assertEqual(store.get(queued['id'])['status'],'interrupted')
            self.assertEqual(store.get(queued['id'])['attempts'],0);store.close()

    def test_only_one_service_can_own_the_task_directory(self):
        with TemporaryDirectory() as folder:
            store=JobJournal(folder)
            try:
                with self.assertRaises(RuntimeError):JobJournal(folder)
            finally:store.close()


class RecoveryTests(unittest.TestCase):
    def test_candidate_mutation_invalidates_checkpoint(self):
        with TemporaryDirectory() as folder:
            trial=SourceTrial(folder);recovery=Recovery(trial,{'steps':[]},{'task':'test'})
            recovery.wrap('decide',lambda state:{'steps':1},lambda state:'tool')({'steps':0})
            trial.path.write_text('def convert(value):\n    return 999\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'outside'):recovery.restore()

    def test_configuration_change_invalidates_checkpoint(self):
        with TemporaryDirectory() as folder:
            trial=SourceTrial(folder);recovery=Recovery(trial,{'steps':[]},{'task':'test'})
            recovery.wrap('decide',lambda state:{'steps':1},lambda state:'tool')({'steps':0})
            with self.assertRaisesRegex(ValueError,'configuration'):Recovery(trial,{}, {'task':'different'}).restore()

    def test_hard_crash_after_edit_resumes_without_second_model_call_or_duplicate_edit(self):
        with TemporaryDirectory() as folder:
            source=Path(folder)/'source';(source/'tests').mkdir(parents=True)
            (source/'catalog.py').write_text('from packaging.version import LegacyVersion\n\ndef release_label(value):\n    return str(LegacyVersion(value))\n',encoding='utf-8')
            (source/'tests/test_catalog.py').write_text('from catalog import release_label\n\ndef test_label():\n    assert release_label("2.3.4")=="2.3.4"\n',encoding='utf-8')
            identifier='recovery-check-'+uuid4().hex[:12]
            process=subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('crash_migration_worker.py')),str(source),identifier],
                                   cwd=str(ROOT),capture_output=True,text=True,timeout=60)
            self.assertEqual(process.returncode,74,process.stdout+process.stderr)
            output=ROOT/'artifacts'/('repository-'+identifier)
            self.assertTrue((output/'tool-pending.json').is_file())
            class NoMoreCalls:
                name='offline'
                def __init__(self,*args):pass
                def decide(self,*args):raise AssertionError('Completed model decision must not repeat')
            with patch('repository_migration.Model',NoMoreCalls),patch('repository_migration.prepare_images',side_effect=AssertionError('Completed environments must not rebuild')):
                self.assertTrue(investigate(arguments(source),run_id=identifier,resume=True))
            report=json.loads((output/'report.json').read_text(encoding='utf-8'))
            self.assertEqual(len(report['steps']),1)
            self.assertTrue(json.loads((output/'acceptance.json').read_text(encoding='utf-8'))['passed'])
            self.assertFalse((output/'tool-pending.json').exists())
            self.assertIn('return str(value)',(output/'repository/catalog.py').read_text(encoding='utf-8'))


if __name__=='__main__':unittest.main()
