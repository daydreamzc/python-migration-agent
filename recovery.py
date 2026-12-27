"""Atomic JSON checkpoints for the existing synchronous LangGraph controller."""
import hashlib
import json
from pathlib import Path


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path,value):
    temporary=path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');temporary.replace(path)


class Recovery:
    def __init__(self,trial,report,configuration):
        self.trial,self.report=trial,report
        self.path=trial.output/'graph-checkpoint.json'
        self.pending=trial.output/'tool-pending.json'
        self.configuration=configuration
        self.origin={str(path.relative_to(trial.source)):sha(path) for path in trial.source.rglob('*.py') if path.is_file()}

    def restore(self):
        if not self.path.exists():return None
        data=json.loads(self.path.read_text(encoding='utf-8'))
        if data['configuration']!=self.configuration or data['origin']!=self.origin:
            raise ValueError('Resume configuration or original source snapshot changed')
        pending=json.loads(self.pending.read_text(encoding='utf-8')) if self.pending.exists() else None
        if set(data['files'])!=set(self.trial.files):raise ValueError('Working source file set changed')
        for name,expected in data['files'].items():
            current=sha(self.trial.files[name])
            allowed=pending and pending.get('path')==name and current==pending.get('after') and data['next']=='tool'
            if current!=expected and not allowed:raise ValueError('Working source changed outside the saved task: '+name)
        self.trial.modified=set(data['modified'])
        if pending and data['next']=='tool' and sha(self.trial.files[pending['path']])==pending['after']:
            self.trial.modified.add(pending['path'])
        self.report.update(data['report'])
        return {'values':data['values'],'next':data['next']}

    def wrap(self,name,function,next_node):
        def execute(state):
            previous_edit=self.trial.edit
            if name=='tool':
                try:
                    action=json.loads(state['raw'].strip().removeprefix('```json').removesuffix('```').strip())
                except ValueError:action={}
                if action.get('action')=='edit' and action.get('path') in self.trial.files:
                    path=self.trial.files[action['path']]
                    if self.pending.exists():
                        pending=json.loads(self.pending.read_text(encoding='utf-8'))
                        if pending['path']==action['path'] and sha(path)==pending['after']:
                            self.trial.edit=lambda *args,**kwargs:self.trial.modified.add(action['path'])
                    elif isinstance(action.get('old'),str) and isinstance(action.get('new'),str):
                        text=path.read_text(encoding='utf-8')
                        if action['old'] and text.count(action['old'])==1:
                            updated=text.replace(action['old'],action['new']).replace('\r\n','\n')
                            write(self.pending,{'path':action['path'],'before':sha(path),'after':hashlib.sha256(updated.encode()).hexdigest()})
            try:update=function(state)
            finally:self.trial.edit=previous_edit
            values={**state,**update}
            write(self.path,{'configuration':self.configuration,'origin':self.origin,'values':values,'next':next_node(values),
                             'modified':sorted(self.trial.modified),'files':{key:sha(path) for key,path in self.trial.files.items()},
                             'report':self.report})
            if name=='tool':self.pending.unlink(missing_ok=True)
            return update
        return execute
