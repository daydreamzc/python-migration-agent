"""Conservative local HTTP-attempt ledger, shared by both projects. No keys stored."""
from contextlib import closing
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4


class BudgetExhausted(RuntimeError):
    def __init__(self,details):
        self.details=details
        super().__init__('Local request budget exhausted')


class RequestLedger:
    def __init__(self,database,scope,*,free=True,clock,limit=None,reserve=None,batch=None,batch_limit=None):
        self.database=Path(database);self.scope=scope;self.clock=clock
        self.limit=int(os.getenv('AGENT_MODEL_DAILY_LIMIT','100' if free else '0')) if limit is None else limit
        self.reserve=int(os.getenv('AGENT_MODEL_REQUEST_RESERVE','10' if free else '0')) if reserve is None else reserve
        self.batch=batch if batch is not None else os.getenv('AGENT_MODEL_BATCH_ID','')
        self.batch_limit=int(os.getenv('AGENT_MODEL_BATCH_LIMIT','0')) if batch_limit is None else batch_limit
        if min(self.limit,self.reserve,self.batch_limit)<0 or self.limit and self.reserve>=self.limit:
            raise ValueError('Invalid local request budget')
        self.database.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.database)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS request_usage (id TEXT PRIMARY KEY,scope TEXT,day TEXT,batch TEXT,tokens INTEGER)')
            db.execute('CREATE INDEX IF NOT EXISTS request_usage_scope_day ON request_usage(scope,day)')

    def day(self):return datetime.fromtimestamp(self.clock(),timezone.utc).date().isoformat()

    def _snapshot(self,db):
        used,tokens=db.execute('SELECT COUNT(*),COALESCE(SUM(tokens),0) FROM request_usage WHERE scope=? AND day=?',
                              (self.scope,self.day())).fetchone()
        batch_used=db.execute('SELECT COUNT(*) FROM request_usage WHERE scope=? AND batch=?',(self.scope,self.batch)).fetchone()[0] if self.batch else 0
        remaining=max(0,self.limit-self.reserve-used) if self.limit else None
        batch_remaining=max(0,self.batch_limit-batch_used) if self.batch and self.batch_limit else None
        return {'utc_day':self.day(),'known_attempts':used,'reported_tokens':tokens,'daily_limit':self.limit,
                'reserve':self.reserve,'remaining_estimate':remaining,'batch_id':self.batch,'batch_used':batch_used,
                'batch_remaining':batch_remaining,'basis':'Local attempts only; other account activity is unknown'}

    def snapshot(self):
        with closing(sqlite3.connect(self.database)) as db:return self._snapshot(db)

    def claim(self):
        with closing(sqlite3.connect(self.database,timeout=10)) as db,db:
            db.execute('BEGIN IMMEDIATE');state=self._snapshot(db)
            if state['remaining_estimate']==0 or state['batch_remaining']==0:
                raise BudgetExhausted({'category':'budget_limited','http_status':None,'budget':state,
                                       'message':'Local daily or batch HTTP-attempt budget reached'})
            identifier=uuid4().hex
            db.execute('INSERT INTO request_usage VALUES (?,?,?,?,0)',(identifier,self.scope,self.day(),self.batch))
        return identifier

    def settle(self,identifier,usage):
        tokens=int((usage or {}).get('total_tokens') or 0)
        with closing(sqlite3.connect(self.database)) as db,db:
            db.execute('UPDATE request_usage SET tokens=? WHERE id=? AND scope=?',(tokens,identifier,self.scope))

    def import_events(self,events):
        added=0
        with closing(sqlite3.connect(self.database)) as db,db:
            for event in events:
                if not event.get('sent',True) or not event.get('at'):continue
                instant=datetime.fromisoformat(event['at'].replace('Z','+00:00'))
                if instant.tzinfo is None:raise ValueError('Historical request timestamps must include timezone')
                day=instant.astimezone(timezone.utc).date().isoformat()
                identity=event.get('budget_event_id') or hashlib.sha256((self.scope+'\0'+json.dumps(
                    {k:event.get(k) for k in ('at','role','attempt','elapsed_ms','http_status','error')},sort_keys=True)).encode()).hexdigest()
                cursor=db.execute('INSERT OR IGNORE INTO request_usage VALUES (?,?,?,?,?)',
                    (identity,self.scope,day,'historical',int((event.get('usage') or {}).get('total_tokens') or 0)))
                added+=cursor.rowcount
        return added
