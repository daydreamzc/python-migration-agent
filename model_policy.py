"""Bounded retry and shared credential-scoped pacing; no credentials are persisted."""
import asyncio
from contextlib import closing
from datetime import datetime,timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import time
from urllib.parse import urlsplit
try:
    from .request_budget import RequestLedger,BudgetExhausted
except ImportError:
    from request_budget import RequestLedger,BudgetExhausted


class ServiceFailure(RuntimeError):
    def __init__(self,details):
        self.details=details
        super().__init__(f"Model service {details['category']} (HTTP {details.get('http_status') or 'unavailable'})")


def redact(value,secret=''):
    text=str(value or '')
    if secret:text=text.replace(secret,'[REDACTED]')
    text=re.sub(r'(?i)Bearer\s+[^\s\"\']+','Bearer [REDACTED]',text)
    text=re.sub(r'\bsk-[A-Za-z0-9_-]{8,}','[REDACTED]',text)
    return text[:700]


def retry_seconds(headers,now):
    for name in ('retry-after-ms','retry-after'):
        value=headers.get(name)
        if value is None:continue
        try:return max(0,float(value)/(1000 if name.endswith('-ms') else 1))
        except (ValueError,TypeError):
            if name=='retry-after':
                try:return max(0,parsedate_to_datetime(value).timestamp()-now)
                except (ValueError,TypeError,OverflowError):pass
    return None


def describe(error,secret='',now=None):
    now=time.time() if now is None else now
    response=getattr(error,'response',None)
    status=getattr(error,'status_code',getattr(error,'code',None))
    headers=getattr(response,'headers',None) if response is not None else getattr(error,'headers',None)
    headers={str(key).lower():str(value) for key,value in (headers.items() if headers else ())}
    body=getattr(error,'body',None)
    if body is None and hasattr(error,'read') and status:
        try:body=json.loads(error.read(16384).decode('utf-8'))
        except (ValueError,OSError,UnicodeError):body=None
    nested=body.get('error',body) if isinstance(body,dict) else {}
    nested=nested if isinstance(nested,dict) else {}
    code=str(nested.get('code') or nested.get('type') or '')
    message=redact(nested.get('message') or error,secret)
    lower=(code+' '+message).lower()
    quota=(status==429 and any(term in lower for term in ('free model quota','insufficient_quota','daily quota',
        'quota_exhausted','quota exceeded','billing_hard_limit','余额不足','每日限额','日配额')))
    if not isinstance(status,int):status=None
    network=isinstance(error,OSError) or type(error).__name__ in ('APIConnectionError','APITimeoutError','TimeoutError','ConnectError','ReadError','ReadTimeout')
    category='quota_limited' if quota else 'rate_limited' if status==429 else 'authentication' if status in (401,403) else 'request_invalid' if status in (400,404,422) else 'server_error' if status and status>=500 else 'connection_error' if status is None and network else 'protocol_error' if status is None else 'http_error'
    cause=getattr(error,'__cause__',None) or getattr(error,'reason',None)
    request_id=headers.get('x-request-id') or headers.get('request-id')
    if not request_id:
        match=re.search(r'\btid:\s*([A-Za-z0-9_-]+)',message)
        request_id=match[1] if match else None
    return {'category':category,'error':type(error).__name__,'http_status':status,'code':redact(code,secret),
        'message':message,'request_id':redact(request_id,secret) or None,'retry_after':retry_seconds(headers,now),
        'should_retry':headers.get('x-should-retry','').lower()!='false','cause_type':type(cause).__name__ if cause else None,
        'cause':redact(cause,secret) if cause else None,'headers':{key:redact(value,secret) for key,value in headers.items()
            if key in ('retry-after','retry-after-ms','x-request-id','request-id','x-should-retry','x-ratelimit-remaining-requests')}}


class Policy:
    def __init__(self,url,key,model,*,database=None,interval=None,clock=time.time,sleep=time.sleep,asleep=asyncio.sleep,
                 max_attempts=3,deadline=120,max_retry_wait=30,quota_cooldown=300):
        host=urlsplit(url).hostname or ''
        bucket='free-catalog' if host=='aihubmix.com' and model.endswith('-free') else model
        self.scope=hashlib.sha256((host+'\0'+bucket+'\0'+key).encode()).hexdigest()
        default=Path.home()/'Documents/Codex/agent-runtime/model-limits.sqlite3'
        self.database=Path(database or os.getenv('AGENT_MODEL_STATE_DB') or default)
        self.database.parent.mkdir(parents=True,exist_ok=True)
        self.interval=float(os.getenv('AGENT_MODEL_MIN_INTERVAL','15' if model.endswith('-free') else '1')) if interval is None else interval
        self.clock,self.sleep,self.asleep=clock,sleep,asleep
        self.max_attempts,self.deadline,self.max_retry_wait,self.quota_cooldown=max_attempts,deadline,max_retry_wait,quota_cooldown
        self.secret=key;self.events=[]
        with closing(sqlite3.connect(self.database)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS limits (scope TEXT PRIMARY KEY,next_at REAL,blocked_until REAL,reason TEXT)')
            db.execute('INSERT OR IGNORE INTO limits VALUES (?,0,0,NULL)',(self.scope,))
        self.budget=RequestLedger(self.database,self.scope,free=model.endswith('-free'),clock=clock)

    def claim_budget(self,role):
        try:return self.budget.claim()
        except BudgetExhausted as exc:
            error=ServiceFailure(exc.details);self.blocked(error,role);raise error from None

    def slot(self):
        with closing(sqlite3.connect(self.database,timeout=5)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            next_at,blocked,reason=db.execute('SELECT next_at,blocked_until,reason FROM limits WHERE scope=?',(self.scope,)).fetchone()
            now=self.clock()
            if blocked>now:
                detail=json.loads(reason);detail.update(category='circuit_open',original_category=detail['category'],retry_after=round(blocked-now,3))
                raise ServiceFailure(detail)
            delay=max(0,next_at-now)
            if delay==0:db.execute('UPDATE limits SET next_at=?,blocked_until=0,reason=NULL WHERE scope=?',(now+self.interval,self.scope))
        return delay

    def block(self,detail,seconds):
        with closing(sqlite3.connect(self.database)) as db,db:
            db.execute('UPDATE limits SET blocked_until=MAX(blocked_until,?),reason=? WHERE scope=?',
                       (self.clock()+seconds,json.dumps(detail),self.scope))

    def retry_delay(self,detail,attempt):
        if detail['category']=='quota_limited':
            self.block(detail,max(self.quota_cooldown,detail.get('retry_after') or 0));return None
        if not detail['should_retry']:return None
        retryable=detail['http_status'] in (408,409,429,500,502,503,504) or detail['category']=='connection_error'
        if not retryable:return None
        delay=detail['retry_after']
        if delay is not None and delay>self.max_retry_wait:
            self.block(detail,delay);return None
        if attempt>=self.max_attempts:
            self.block(detail,max(delay or 0,30));return None
        return delay if delay is not None else min(2**(attempt-1)+random.uniform(0,.25),10)

    def failed(self,error,attempt,role,started):
        detail=describe(error,self.secret,self.clock())
        self.events.append({**detail,'role':role,'attempt':attempt,'sent':True,'at':datetime.fromtimestamp(started,timezone.utc).isoformat(),
                            'elapsed_ms':round((self.clock()-started)*1000)})
        return detail,self.retry_delay(detail,attempt)

    def blocked(self,error,role):
        self.events.append({**error.details,'role':role,'sent':False,'error':'LocalServiceGate','elapsed_ms':0})

    def call(self,send,role):
        end=self.clock()+self.deadline
        for attempt in range(1,self.max_attempts+1):
            while True:
                try:delay=self.slot()
                except ServiceFailure as exc:self.blocked(exc,role);raise
                if not delay:break
                if self.clock()+delay>=end:raise ServiceFailure({'category':'deadline','http_status':None})
                self.sleep(delay)
            reservation=self.claim_budget(role)
            started=self.clock()
            try:value,metadata=send(max(1,min(90,end-started)))
            except Exception as error:
                detail,delay=self.failed(error,attempt,role,started)
                self.events[-1]['budget_event_id']=reservation
                if delay is None or self.clock()+delay>=end:raise ServiceFailure(detail) from None
                self.sleep(delay)
            else:
                self.budget.settle(reservation,metadata.get('usage'))
                self.events.append({**metadata,'role':role,'attempt':attempt,'sent':True,'http_status':200,
                                    'budget_event_id':reservation,
                                    'at':datetime.fromtimestamp(started,timezone.utc).isoformat(),'elapsed_ms':round((self.clock()-started)*1000)})
                return value
        raise AssertionError('Unreachable retry loop')

    async def acall(self,send,role):
        end=self.clock()+self.deadline
        for attempt in range(1,self.max_attempts+1):
            while True:
                try:delay=self.slot()
                except ServiceFailure as exc:self.blocked(exc,role);raise
                if not delay:break
                if self.clock()+delay>=end:raise ServiceFailure({'category':'deadline','http_status':None})
                await self.asleep(delay)
            reservation=self.claim_budget(role)
            started=self.clock()
            try:value,metadata=await asyncio.wait_for(send(max(1,min(90,end-started))),timeout=max(1,end-started))
            except Exception as error:
                detail,delay=self.failed(error,attempt,role,started)
                self.events[-1]['budget_event_id']=reservation
                if delay is None or self.clock()+delay>=end:raise ServiceFailure(detail) from None
                await self.asleep(delay)
            else:
                self.budget.settle(reservation,metadata.get('usage'))
                self.events.append({**metadata,'role':role,'attempt':attempt,'sent':True,'http_status':200,
                                    'budget_event_id':reservation,
                                    'at':datetime.fromtimestamp(started,timezone.utc).isoformat(),'elapsed_ms':round((self.clock()-started)*1000)})
                return value
        raise AssertionError('Unreachable retry loop')
