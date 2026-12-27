"""Single-service durable jobs with an OS lock, atomic transitions and request idempotency."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4


class JobJournal:
    def __init__(self,folder,name='jobs'):
        folder=Path(folder);folder.mkdir(parents=True,exist_ok=True)
        self.path=folder/(name+'.sqlite3')
        self.lock=(folder/(name+'.lock')).open('a+b')
        try:
            self.lock.seek(0)
            if self.lock.read(1)==b'':self.lock.write(b'0');self.lock.flush()
            self.lock.seek(0)
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.lock.close();raise RuntimeError('Another service owns this task directory') from None
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('''CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY,token TEXT UNIQUE,digest TEXT,
                task TEXT,status TEXT,stage TEXT,result TEXT,error TEXT,attempts INTEGER DEFAULT 0,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
            db.execute("UPDATE jobs SET status='interrupted',error='Service stopped before completion' WHERE status IN ('running','queued')")

    def close(self):
        if self.lock.closed:return
        self.lock.seek(0)
        if os.name=='nt':
            import msvcrt
            msvcrt.locking(self.lock.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(self.lock,fcntl.LOCK_UN)
        self.lock.close()

    @staticmethod
    def decode(row):
        if row is None:return None
        value=dict(row);value['task']=json.loads(value['task']);value['result']=json.loads(value['result']) if value['result'] else None
        value.pop('token',None);value.pop('digest',None)
        return value

    def get(self,identifier):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory=sqlite3.Row
            return self.decode(db.execute('SELECT * FROM jobs WHERE id=?',(identifier,)).fetchone())

    def list(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory=sqlite3.Row
            return [self.decode(row) for row in db.execute('SELECT * FROM jobs ORDER BY updated_at DESC,rowid DESC LIMIT 30')]

    def submit(self,task,token=None):
        encoded=json.dumps(task,ensure_ascii=False,sort_keys=True);digest=hashlib.sha256(encoded.encode()).hexdigest()
        if token is not None and (not isinstance(token,str) or not 1<=len(token)<=120):raise ValueError('Invalid idempotency key')
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('BEGIN IMMEDIATE');db.row_factory=sqlite3.Row
            if token:
                existing=db.execute('SELECT * FROM jobs WHERE token=?',(token,)).fetchone()
                if existing:
                    if existing['digest']!=digest:raise ValueError('Idempotency key belongs to a different request')
                    return self.decode(existing),False
            identifier=uuid4().hex[:24]
            db.execute('INSERT INTO jobs (id,token,digest,task,status,stage) VALUES (?,?,?,?,?,?)',
                       (identifier,token,digest,encoded,'queued','queued'))
        return self.get(identifier),True

    def claim(self,identifier,resume=False):
        allowed=('interrupted','failed') if resume else ('queued',)
        with closing(sqlite3.connect(self.path)) as db,db:
            placeholders=','.join('?' for _ in allowed)
            changed=db.execute("UPDATE jobs SET status='running',error=NULL,attempts=attempts+1,updated_at=CURRENT_TIMESTAMP "
                               f'WHERE id=? AND status IN ({placeholders})',(identifier,*allowed)).rowcount
        return bool(changed)

    def update(self,identifier,**fields):
        if set(fields)-{'status','stage','result','error'}:raise ValueError('Invalid job update')
        if not fields:return
        values={key:json.dumps(value,ensure_ascii=False) if key=='result' else value for key,value in fields.items()}
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('UPDATE jobs SET '+','.join(key+'=?' for key in values)+',updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (*values.values(),identifier))
