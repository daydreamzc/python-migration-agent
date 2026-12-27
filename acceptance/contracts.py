"""Explicit task contracts plus a guard against newly introduced historical regressions."""
import json
import math
from pathlib import Path
from hashlib import sha256

from runner import ROOT,run_container,IMAGES
HERE=Path(__file__).resolve().parent

CONTRACTS={
    'quantstats-distribution-v1':{'package':'quantstats','kind':'distribution','dependency':'pandas','versions':('2.3.3','3.0.0'),
        'scope':'daily-return distribution calendar summaries, compounded/summed values and input preservation'},
    'ta-volume-price-trend-v1':{'package':'ta','kind':'vpt','dependency':'pandas','versions':('2.3.3','3.0.0'),
        'scope':'VolumePriceTrendIndicator values, missing observations, index labels, series name and input preservation'},
    'mplfinance-annotation-range-v1':{'package':'mplfinance','kind':'annotation','dependency':'pandas','versions':('2.3.3','3.0.0'),
        'scope':'mplfinance.plot annotation date boundaries in both directions and valid in-range coordinates'},
    'packaging-release-labels-v1':{'kind':'labels','dependency':'packaging','versions':('21.3','22.0'),
        'scope':'release_label preserves input string labels exactly'},
    'packaging-version-classification-v1':{'kind':'versions','dependency':'packaging','versions':('21.3','22.0'),
        'scope':'is_public_version accepts PEP440 versions and returns False for invalid strings'}
}


def validate(trial,identifier):
    if identifier not in CONTRACTS:raise ValueError('Unknown acceptance contract')
    contract=CONTRACTS[identifier]
    if contract.get('package') and trial.case!=contract['package']:raise ValueError('Acceptance contract belongs to another package')
    versions=getattr(trial,'versions',{'dependency':'pandas','source_version':'2.3.3','target_version':'3.0.0'})
    if versions['dependency']!=contract['dependency'] or (versions['source_version'],versions['target_version'])!=contract['versions']:
        raise ValueError('Acceptance contract does not match the dependency versions')
    return contract


def equivalent(first,second):
    if isinstance(first,bool) or isinstance(second,bool):return type(first) is type(second) and first==second
    if isinstance(first,(int,float)) and isinstance(second,(int,float)):
        return math.isclose(first,second,rel_tol=1e-10,abs_tol=1e-12)
    if isinstance(first,dict) and isinstance(second,dict):
        return first.keys()==second.keys() and all(equivalent(first[key],second[key]) for key in first)
    if isinstance(first,list) and isinstance(second,list):
        return len(first)==len(second) and all(equivalent(a,b) for a,b in zip(first,second))
    return type(first) is type(second) and first==second


def observe(trial,source,version,kind):
    images=getattr(trial,'images',None) or IMAGES
    driver=HERE/'task_driver.py'
    command=['python','-B','-c',f"import os,runpy;os.environ['MIGRATION_CONTRACT_KIND']={kind!r};runpy.run_path('/task_contract.py',run_name='__main__')"]
    code,stdout,stderr=run_container(images[version],source,command,mounts=[(driver,'/task_contract.py')],
                                     pythonpath='/repo/src:/repo',timeout=getattr(trial,'timeout',55))
    markers=[line.removeprefix('TASK_CONTRACT_RESULT ') for line in stdout.splitlines() if line.startswith('TASK_CONTRACT_RESULT ')]
    value=None;error=None
    if code==0 and len(markers)==1:
        try:value=json.loads(markers[0])
        except ValueError:error='Invalid contract output'
    else:error='Contract did not complete'
    return {'ok':value is not None and error is None,'exit':code,'observations':value,'error':error,
            'log':(stderr+'\n'+stdout)[-18000:]}


def history_observe(trial,source,version):
    from . import SCRIPT,behavior_results
    from .scenarios import CHECKS
    script=trial.output/'historical-behavior-checks.py'
    script.write_text((ROOT/'acceptance/scenarios.py').read_text(encoding='utf-8')+f'\ncase={trial.case!r}\n'+SCRIPT,encoding='utf-8')
    images=getattr(trial,'images',None) or IMAGES
    code,stdout,stderr=run_container(images[version],source,['python','-B','/check.py'],mounts=[(script,'/check.py')],
                                     pythonpath='/repo/src:/repo',timeout=getattr(trial,'timeout',55))
    packed={version:{'ok':code==0,'exit':code,'log':stderr+'\n'+stdout}}
    return behavior_results(packed,[check.id for check in CHECKS[trial.case]])[version]


def assess_contract(trial,identifier,checks=None,blockers=(),source=None):
    contract=validate(trial,identifier);candidate=Path(source or trial.repo);blockers=list(blockers)
    driver=HERE/'task_driver.py'
    if contract['kind']=='annotation':
        # The existing annotation contract already covers the current task exactly.
        from . import assess_legacy
        result=assess_legacy(trial,checks or {},blockers)
        result['contract_id']=identifier;result['contract_scope']=contract['scope']
        trial.save('acceptance.json',result);return result
    baseline=observe(trial,trial.source,'old',contract['kind'])
    candidates={version:observe(trial,candidate,version,contract['kind']) for version in ('old','new')}
    comparisons={version:baseline['ok'] and result['ok'] and equivalent(baseline['observations'],result['observations'])
                 for version,result in candidates.items()}
    if not baseline['ok']:blockers.append('Task contract did not establish a valid old-version source baseline')
    for version,passed in comparisons.items():
        if not passed:blockers.append('Task contract behavior mismatch: '+version)
    if checks:
        for stage in ('visible','holdout'):
            for version in ('old','new'):
                if not checks.get(stage,{}).get(version,{}).get('ok'):blockers.append(f'{stage}/{version} did not pass')
    history={}
    if contract.get('package'):
        for version in ('old','new'):
            before=history_observe(trial,trial.source,version);after=history_observe(trial,candidate,version)
            introduced=[key for key,row in before.items() if row['status']=='passed' and after[key]['status']!='passed']
            pre_existing=[key for key,row in before.items() if row['status']!='passed']
            history[version]={'before':before,'after':after,'new_regressions':introduced,'pre_existing':pre_existing}
            if introduced:blockers.append('New historical regressions in '+version+': '+','.join(introduced))
        trial.save('historical-acceptance.json',history)
    result={'passed':not blockers,'contract_id':identifier,'scope':contract['scope'],'blockers':blockers,
        'driver_sha256':sha256(driver.read_bytes()).hexdigest(),'baseline':baseline,'candidate':candidates,'comparisons':comparisons,
        'historical_checks':history,'history_policy':'Existing out-of-task failures are informational; new regressions block delivery',
        'coverage':'Frozen task-specific behavior checks plus original tests and newly introduced historical regressions'}
    trial.save('acceptance.json',result)
    (trial.output/'acceptance.md').write_text('# Task-bound acceptance\n\n'+('PASS' if result['passed'] else 'FAIL')+'\n\n'+
        identifier+'\n\n'+contract['scope']+'\n\n'+'\n'.join('- '+item for item in blockers)+'\n',encoding='utf-8')
    return result
