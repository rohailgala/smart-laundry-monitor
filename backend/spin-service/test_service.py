import json
from pathlib import Path
import tempfile
import unittest
import uuid
from app import create_app
from core import Store, Conflict


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / 'spin.sqlite3')
        self.now = 1000
        self.store = Store(self.path, clock=lambda: self.now)
        self.sid = str(uuid.uuid4())
        self.store.register(self.sid)
        self.seq = 0

    def frame(self, state='IDLE', **kwargs):
        self.seq += 1
        self.now += 1
        f = dict(session=self.sid, seq=self.seq, uptime=self.seq*1000,
                 state=state, rms=100, filtered=100, quiet_s=0, valid=True)
        f.update(kwargs)
        return self.store.ingest(f)

    def test_boot_idle_does_not_mean_available(self):
        self.frame()
        self.assertEqual(self.store.view()['status'], 'unknown')

    def test_v4_confirmation_time_is_included_in_load_start(self):
        self.frame('MONITORING',uptime=1000)
        self.frame('RUNNING',uptime=40000,load_elapsed_s=30)
        started=self.store.view()['started_at']
        self.assertEqual(started,self.now-30)
        self.frame('RUNNING',uptime=41000,load_elapsed_s=31)
        self.assertEqual(self.store.view()['started_at'],started)

    def test_invalid_load_duration_cannot_move_start_clock(self):
        for elapsed in (-1,True,1.5,41):
            with self.subTest(elapsed=elapsed),self.assertRaises(ValueError):
                self.frame('RUNNING',uptime=40000,load_elapsed_s=elapsed)

    def test_commands_wait_for_matching_ack(self):
        self.frame()
        self.store.action('collect')
        cmd = self.store.view()['pending']
        self.frame(ack='wrongwrong12')
        self.assertEqual(self.store.view()['status'], 'unknown')
        self.frame(ack=cmd['id'])
        self.assertEqual(self.store.view()['status'], 'available')
        self.store.action('arm', 'User A')
        cmd = self.store.view()['pending']
        self.assertEqual(self.store.view()['status'], 'available')
        self.frame('MONITORING', ack=cmd['id'])
        self.assertEqual(self.store.view()['owner'], 'User A')

    def test_done_only_once_and_persists_restart(self):
        self.frame('MONITORING')
        self.frame('RUNNING')
        self.frame('CHECKING_END', quiet_s=299)
        self.frame('DONE')
        self.frame('DONE')
        sent = []
        self.store.notification_attempt(sent.append)
        self.store = Store(self.path, clock=lambda: self.now)
        self.frame('DONE')
        self.store.notification_attempt(sent.append)
        self.assertEqual(len(sent), 1)
        self.assertEqual(self.store.view()['status'], 'finished')
        self.frame('IDLE')
        self.assertEqual(self.store.view()['status'], 'available')

    def test_no_finish_for_disconnect_or_sensor_fault(self):
        self.frame('RUNNING')
        self.frame('SENSOR_ERROR', valid=False)
        self.assertEqual(self.store.view()['status'], 'sensor_error')
        self.now += 16
        self.assertEqual(self.store.view()['status'], 'offline')
        self.assertFalse(self.store.notification_attempt(lambda _: self.fail('False alert')))

    def test_reconnect_done_without_observed_run_does_not_notify(self):
        self.frame('RUNNING')
        self.now += 20
        self.sid = str(uuid.uuid4())
        self.store.register(self.sid)
        self.frame('DONE')
        self.assertEqual(self.store.view()['status'], 'finished')
        self.assertFalse(self.store.notification_attempt(lambda _: self.fail('False alert')))

    def test_repeated_frame_cannot_keep_sensor_online(self):
        self.frame('RUNNING')
        self.now += 16
        self.frame('RUNNING', seq=1, uptime=1000)
        self.assertEqual(self.store.view()['status'], 'offline')

    def test_old_session_and_reset_are_rejected(self):
        self.frame()
        with self.assertRaises(Conflict):
            self.frame(uptime=0)
        old = self.sid
        self.now += 20
        self.sid = str(uuid.uuid4())
        self.store.register(self.sid)
        with self.assertRaises(Conflict):
            self.store.register(old)
        with self.assertRaises(Conflict):
            self.frame(session=old)

    def test_queue_shared_casefold_and_restart(self):
        self.store.action('join', 'User A')
        with self.assertRaises(Conflict):
            self.store.action('join', 'user a')
        other = Store(self.path, clock=lambda: self.now)
        self.assertEqual(other.view()['queue'], ['User A'])
        other.action('leave', 'User A')
        self.assertEqual(self.store.view()['queue'], [])

    def test_notification_retries_then_stops(self):
        self.frame('RUNNING')
        self.frame('DONE')
        def fail(_):
            raise TimeoutError('SECRET_MUST_NOT_BE_SAVED')
        self.store.notification_attempt(fail)
        self.assertEqual(self.store.view()['notification']['last_error'], 'TimeoutError')
        self.now += 11
        sent = []
        self.store.notification_attempt(sent.append)
        self.store.notification_attempt(sent.append)
        self.assertEqual(len(sent), 1)

    def test_offline_collection_and_running_collection_blocked(self):
        with self.assertRaises(Conflict):
            self.store.action('collect')
        self.frame('RUNNING')
        with self.assertRaises(Conflict):
            self.store.action('collect')

    def test_pending_request_expires(self):
        self.frame()
        self.store.action('collect')
        self.now += 31
        self.assertIsNone(self.store.view()['pending'])

    def test_invalid_numbers(self):
        for value in (float('nan'), float('inf'), -1, '200'):
            with self.assertRaises(ValueError):
                self.frame(rms=value)

    def test_http_auth_csrf_cookies_and_secret_separation(self):
        app = create_app(dict(TESTING=True, SECRET_KEY='test-session-secret', HOUSEHOLD_PASSWORD='test-pass',
                              DEVICE_TOKEN='test-device-token', DATABASE=self.path))
        client = app.test_client()
        self.assertEqual(client.get('/api/state').status_code, 401)
        self.assertEqual(client.post('/api/device/session', json={}).status_code, 401)
        self.assertEqual(client.get('/api/device/health').status_code, 401)
        before = self.store.view()
        probe = client.get('/api/device/health', headers={'Authorization':'Bearer test-device-token'})
        self.assertEqual(probe.json, {'ok':True, 'protocol':1})
        self.assertEqual(self.store.view(), before)
        self.assertEqual(client.post('/api/login', json={'password':'test-pass'}).status_code, 403)
        headers = {'X-Spin-Request': '1'}
        self.assertEqual(client.post('/api/login', json={'password':'wrong'}, headers=headers).status_code, 401)
        response = client.post('/api/login', json={'password':'test-pass'}, headers=headers)
        self.assertEqual(response.status_code, 200)
        for flag in ('Secure', 'HttpOnly', 'SameSite=Strict'):
            self.assertIn(flag, response.headers['Set-Cookie'])
        self.assertEqual(client.get('/api/state').status_code, 200)
        self.assertNotIn('test-device-token', client.get('/api/state').text)
        self.assertEqual(client.post('/api/action', json={'action':'join', 'name':'A'},
                         headers={**headers, 'Origin':'https://evil.example'}).status_code, 403)
        self.assertEqual(client.post('/api/action', json={'action':'join', 'name':'A'}, headers=headers).status_code, 200)
        self.assertEqual(client.get('/.env').status_code, 404)


if __name__ == '__main__':
    unittest.main()
