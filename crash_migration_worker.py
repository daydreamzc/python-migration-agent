"""Crash after an actual edit, before its test/checkpoint commit; never calls an external model."""
from argparse import Namespace
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from repository_migration import investigate,RepositoryTrial
from repository_migration import prepare_images as real_prepare_images

def arguments(source):
    return Namespace(source=str(source),dependency='packaging',old='21.3',new='22.0',extra=[],test_requirement=[],
        test_path=[],timeout=45,steps=4,env_file=None,model='offline',knowledge_db=None,retrieval=None,team=False,review_steps=5,team_rounds=2)

def main():
    source,identifier=sys.argv[1:]
    original_check=RepositoryTrial.check
    def crash_after_edit(trial,stage):
        if trial.modified:os._exit(74)
        return original_check(trial,stage)
    def cached_images(trial,args):
        real_prepare_images(trial,args)
    class Model:
        name='offline'
        def __init__(self,*args):pass
        def decide(self,messages):
            return json.dumps({'action':'edit','path':'catalog.py','old':(Path(source)/'catalog.py').read_text(encoding='utf-8'),
                               'new':'def release_label(value):\n    return str(value)\n','reason':'offline recovery fixture'}),'offline',{'total_tokens':1}
    with patch('repository_migration.prepare_images',cached_images),patch('repository_migration.Model',Model),patch.object(RepositoryTrial,'check',crash_after_edit):
        investigate(arguments(source),run_id=identifier)

if __name__=='__main__':main()
