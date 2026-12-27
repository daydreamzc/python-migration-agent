import asyncio
from datetime import datetime,timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from model_policy import Policy,ServiceFailure,describe,retry_seconds,redact


class Error(Exception):
    def __init__(self,status,message,headers=None,code=None):
        super().__init__(message);self.status_code=status;self.body={'error':{'message':message,'code':code}}
        self.response=type('Response',(),{'headers':headers or {}})()


class Clock:
    def __init__(self):self.now=1700000000.;self.waits=[]
    def __call__(self):return self.now
    def sleep(self,seconds):self.waits.append(seconds);self.now+=seconds
    async def asleep(self,seconds):self.sleep(seconds)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.folder=TemporaryDirectory();self.addCleanup(self.folder.cleanup)
        self.clock=Clock()
        self.policy=self.make()

    def make(self,**options):
        return Policy('https://aihubmix.com/v1','secret-test','coding-glm-5-free',database=Path(self.folder.name)/'limits.db',
                      interval=0,clock=self.clock,sleep=self.clock.sleep,asleep=self.clock.asleep,**options)

    def test_success_records_usage(self):
        self.assertEqual(self.policy.call(lambda timeout:('ok',{'usage':{'total_tokens':2}}),'repairer'),'ok')
        self.assertTrue(self.policy.events[0]['sent']);self.assertEqual(self.policy.events[0]['http_status'],200)

    def test_quota_is_not_retried_and_is_shared_across_projects(self):
        calls=[]
        def send(timeout):calls.append(1);raise Error(429,'limit of the free model quota')
        with self.assertRaises(ServiceFailure):self.policy.call(send,'investigator')
        other=self.make()
        with self.assertRaises(ServiceFailure):other.call(send,'repairer')
        self.assertEqual(len(calls),1);self.assertFalse(other.events[-1]['sent'])

    def test_free_catalog_models_share_the_same_quota_bucket(self):
        other=Policy('https://aihubmix.com/v1','secret-test','other-free',database=Path(self.folder.name)/'limits.db',interval=0,clock=self.clock)
        self.assertEqual(self.policy.scope,other.scope)

    def test_authentication_failure_is_not_retried(self):
        calls=[]
        def send(timeout):calls.append(1);raise Error(401,'invalid credentials')
        with self.assertRaises(ServiceFailure):self.policy.call(send,'repairer')
        self.assertEqual(len(calls),1)

    def test_retry_after_is_honored(self):
        calls=[]
        def send(timeout):
            calls.append(self.clock())
            if len(calls)==1:raise Error(429,'rate limit',{'Retry-After':'8'})
            return 'ok',{}
        self.assertEqual(self.policy.call(send,'repairer'),'ok')
        self.assertGreaterEqual(calls[1]-calls[0],8)

    def test_long_retry_after_is_deferred_not_shortened(self):
        calls=[]
        def send(timeout):calls.append(1);raise Error(429,'rate limit',{'Retry-After':'120'})
        with self.assertRaises(ServiceFailure):self.policy.call(send,'repairer')
        self.assertEqual(len(calls),1);self.assertEqual(self.clock.waits,[])

    def test_server_opt_out_prevents_retry(self):
        calls=[]
        def send(timeout):calls.append(1);raise Error(503,'busy',{'x-should-retry':'false'})
        with self.assertRaises(ServiceFailure):self.policy.call(send,'repairer')
        self.assertEqual(len(calls),1)

    def test_connection_failure_has_bounded_attempts(self):
        calls=[]
        def send(timeout):calls.append(1);raise ConnectionResetError('peer closed')
        with patch('model_policy.random.uniform',return_value=0),self.assertRaises(ServiceFailure):self.policy.call(send,'repairer')
        self.assertEqual(len(calls),3)
        self.assertEqual(len(self.policy.events),3)

    def test_non_transport_programming_errors_are_not_retried(self):
        calls=[]
        def send(timeout):calls.append(1);raise ValueError('invalid JSON')
        with self.assertRaises(ServiceFailure):self.policy.call(send,'repairer')
        self.assertEqual(len(calls),1);self.assertEqual(self.policy.events[0]['category'],'protocol_error')

    def test_shared_pacing_reserves_separate_request_times(self):
        self.policy.interval=15;other=self.make();other.interval=15
        calls=[]
        self.policy.call(lambda timeout:(calls.append(self.clock()) or 'ok',{}),'repairer')
        other.call(lambda timeout:(calls.append(self.clock()) or 'ok',{}),'investigator')
        self.assertGreaterEqual(calls[1]-calls[0],15)

    def test_quota_cooldown_can_be_rechecked_after_expiry(self):
        self.policy.block({'category':'quota_limited','http_status':429},300)
        self.clock.now+=301
        self.assertEqual(self.policy.call(lambda timeout:('ok',{}),'repairer'),'ok')

    def test_metadata_redacts_credentials(self):
        detail=describe(Error(429,'secret-test Bearer secret-test',{'x-request-id':'req-1','Retry-After':'3'}),'secret-test',self.clock())
        self.assertNotIn('secret-test',json.dumps(detail));self.assertEqual(detail['request_id'],'req-1')

    def test_retry_after_date_and_milliseconds(self):
        self.assertEqual(retry_seconds({'retry-after-ms':'2500'},0),2.5)
        self.assertEqual(retry_seconds({'retry-after':'Thu, 01 Jan 1970 00:01:00 GMT'},0),60)

    def test_async_and_sync_share_the_same_quota_gate(self):
        calls=[]
        async def send(timeout):calls.append(1);raise Error(429,'limit of the free model quota')
        with self.assertRaises(ServiceFailure):asyncio.run(self.policy.acall(send,'investigator'))
        with self.assertRaises(ServiceFailure):self.make().call(lambda timeout:('no',{}),'repairer')
        self.assertEqual(len(calls),1)


if __name__=='__main__':unittest.main()
