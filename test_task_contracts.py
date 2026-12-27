from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import sys

class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from acceptance.contracts import assess_contract,validate,equivalent
        cls.assess=staticmethod(assess_contract);cls.validate=staticmethod(validate);cls.equal=staticmethod(equivalent)

    def trial(self,folder):
        trial=SimpleNamespace(case='quantstats',source=Path(folder)/'original',repo=Path(folder)/'candidate',output=Path(folder),
            versions={'dependency':'pandas','source_version':'2.3.3','target_version':'3.0.0'})
        trial.save=lambda name,value:None
        return trial

    def observation(self,ok=True):return {'ok':ok,'observations':{'case':[1.,2.]},'exit':0 if ok else 1}

    def history(self,trial,source,version):
        return {'outside-task':{'status':'failed' if version=='new' else 'passed','detail':'existing failure'}}

    def test_preexisting_out_of_task_failures_do_not_block(self):
        with tempfile.TemporaryDirectory() as folder,patch('acceptance.contracts.observe',return_value=self.observation()),patch('acceptance.contracts.history_observe',side_effect=self.history):
            result=self.assess(self.trial(folder),'quantstats-distribution-v1')
            self.assertTrue(result['passed']);self.assertEqual(result['historical_checks']['new']['pre_existing'],['outside-task'])

    def test_new_out_of_task_regression_still_blocks(self):
        def history(trial,source,version):return {'elsewhere':{'status':'passed' if source==trial.source else 'failed','detail':''}}
        with tempfile.TemporaryDirectory() as folder,patch('acceptance.contracts.observe',return_value=self.observation()),patch('acceptance.contracts.history_observe',side_effect=history):
            result=self.assess(self.trial(folder),'quantstats-distribution-v1')
            self.assertFalse(result['passed']);self.assertIn('elsewhere',result['historical_checks']['new']['new_regressions'])

    def test_target_mismatch_blocks(self):
        counter=[]
        def observe(*args):
            counter.append(1);value=self.observation();value['observations']={'case':[3.]} if len(counter)==3 else value['observations'];return value
        with tempfile.TemporaryDirectory() as folder,patch('acceptance.contracts.observe',side_effect=observe),patch('acceptance.contracts.history_observe',side_effect=self.history):
            self.assertFalse(self.assess(self.trial(folder),'quantstats-distribution-v1')['passed'])

    def test_invalid_old_baseline_blocks(self):
        with tempfile.TemporaryDirectory() as folder,patch('acceptance.contracts.observe',return_value=self.observation(False)),patch('acceptance.contracts.history_observe',side_effect=self.history):
            self.assertFalse(self.assess(self.trial(folder),'quantstats-distribution-v1')['passed'])

    def test_wrong_package_or_version_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            trial=self.trial(folder)
            with self.assertRaises(ValueError):self.validate(trial,'ta-volume-price-trend-v1')
            trial.versions['target_version']='4.0.0'
            with self.assertRaises(ValueError):self.validate(trial,'quantstats-distribution-v1')

    def test_existing_test_failure_and_review_blocker_remain_required(self):
        checks={stage:{version:{'ok':True} for version in ('old','new')} for stage in ('visible','holdout')}
        checks['holdout']['new']['ok']=False
        with tempfile.TemporaryDirectory() as folder,patch('acceptance.contracts.observe',return_value=self.observation()),patch('acceptance.contracts.history_observe',side_effect=self.history):
            result=self.assess(self.trial(folder),'quantstats-distribution-v1',checks,['Reviewer did not approve'])
            self.assertFalse(result['passed']);self.assertIn('Reviewer did not approve',result['blockers'])

    def test_boolean_type_and_float_tolerance(self):
        self.assertFalse(self.equal(True,1));self.assertTrue(self.equal([1.],[1.+1e-12]));self.assertFalse(self.equal([1.],[1.01]))


if __name__=='__main__':unittest.main()
