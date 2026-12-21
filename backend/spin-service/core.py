"""Durable household state. A missing reading never means an empty washer."""
import json
import math
import sqlite3
import time
import uuid
from contextlib import contextmanager

STATES = {'IDLE', 'MONITORING', 'RUNNING', 'CHECKING_END', 'DONE', 'SENSOR_ERROR'}
OFFLINE_SECONDS = 15


class Conflict(ValueError):
    pass


class Store:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = str(path), clock
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS household (id INTEGER PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS outbox (
                    id TEXT PRIMARY KEY, body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL, delivered_at REAL, last_error TEXT);
            ''')
            initial = dict(session=None, seq=-1, uptime=-1, last_seen=0, device_state=None,
                           status='unknown', owner='', cycle_id=None, started_at=None,
                           finished_at=None, rms=None, filtered=None, quiet_s=0,
                           queue=[], activity=[], pending=None, last_command=None)
            db.execute('INSERT OR IGNORE INTO household VALUES (1, ?)', (json.dumps(initial),))

    def _open(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def connect(self):
        db = self._open()
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        db = self._open()
        try:
            db.execute('BEGIN IMMEDIATE')
            state = json.loads(db.execute('SELECT body FROM household WHERE id=1').fetchone()[0])
            yield db, state
            db.execute('UPDATE household SET body=? WHERE id=1', (json.dumps(state),))
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def event(self, s, message):
        s['activity'].insert(0, dict(message=message, at=self.clock()))
        del s['activity'][20:]

    def expire_command(self, s):
        if s['pending'] and self.clock() - s['pending']['at'] > 30:
            self.event(s, 'The sensor did not confirm the request. Please try again.')
            s['pending'] = None

    def view(self):
        with self.transaction() as (db, s):
            self.expire_command(s)
            result = dict(s)
            result['online'] = bool(s['last_seen'] and self.clock() - s['last_seen'] < OFFLINE_SECONDS)
            result['last_status'] = s['status']
            if not result['online']:
                result['status'] = 'offline'
            result['server_time'] = self.clock()
            result.pop('session')
            result.pop('seq')
            result.pop('uptime')
            result['notification'] = dict(db.execute(
                'SELECT status, created_at, delivered_at, last_error FROM outbox ORDER BY created_at DESC LIMIT 1'
            ).fetchone() or {})
            return result

    def register(self, session):
        if not isinstance(session, str) or len(session) != 36:
            raise ValueError('Invalid device session')
        uuid.UUID(session)
        with self.transaction() as (db, s):
            if s['session'] == session:
                return
            if db.execute('SELECT 1 FROM sessions WHERE id=?', (session,)).fetchone():
                raise Conflict('This USB session has ended. Reconnect the bridge.')
            if s['last_seen'] and self.clock() - s['last_seen'] < OFFLINE_SECONDS:
                raise Conflict('Another USB bridge is still connected. Wait 15 seconds.')
            db.execute('INSERT INTO sessions VALUES (?)', (session,))
            s.update(session=session, seq=-1, uptime=-1, last_seen=0, device_state=None,
                     status='unknown', cycle_id=None, started_at=None, finished_at=None,
                     pending=None, last_command=None, rms=None, filtered=None, quiet_s=0)
            self.event(s, 'USB sensor reconnected. Machine status needs confirmation.')

    @staticmethod
    def validate_frame(f):
        if not isinstance(f, dict) or f.get('state') not in STATES:
            raise ValueError('Unknown detector state')
        for key, maximum in [('seq', 2**53), ('uptime', 2**32-1), ('quiet_s', 600)]:
            if type(f.get(key)) is not int or not 0 <= f[key] <= maximum:
                raise ValueError('Invalid ' + key)
        if type(f.get('valid')) is not bool:
            raise ValueError('Invalid validity flag')
        elapsed = f.get('load_elapsed_s')
        if elapsed is not None and (type(elapsed) is not int or not 0 <= elapsed <= f['uptime'] // 1000):
            raise ValueError('Invalid load elapsed time')
        for key in ('rms', 'filtered'):
            n = f.get(key)
            if n is not None and (type(n) not in (float, int) or not math.isfinite(n) or not 0 <= n <= 120000):
                raise ValueError('Invalid vibration measurement')
        ack = f.get('ack')
        if ack is not None and (not isinstance(ack, str) or len(ack) != 12 or not ack.isalnum()):
            raise ValueError('Invalid command acknowledgment')

    def ingest(self, f):
        self.validate_frame(f)
        with self.transaction() as (db, s):
            if f.get('session') != s['session']:
                raise Conflict('Register the USB session first')
            if f['seq'] <= s['seq']:
                return {'accepted': False, 'command': None}
            if f['uptime'] <= s['uptime']:
                raise Conflict('Arduino restarted. Start a new USB session.')
            self.expire_command(s)
            old_raw, old_status = s['device_state'], s['status']
            s.update(seq=f['seq'], uptime=f['uptime'], last_seen=self.clock(),
                     device_state=f['state'], rms=f.get('rms'), filtered=f.get('filtered'), quiet_s=f['quiet_s'])
            raw = f['state']
            if not f['valid'] or raw == 'SENSOR_ERROR':
                s['status'] = 'sensor_error'
            elif raw in ('RUNNING', 'CHECKING_END'):
                if not s['cycle_id']:
                    # v4 includes the qualifying start period; older firmware has no offset.
                    elapsed = f.get('load_elapsed_s') or 0
                    s.update(cycle_id=uuid.uuid4().hex, started_at=self.clock() - elapsed, finished_at=None)
                    self.event(s, 'The sensor detected a running load.')
                s['status'] = 'checking' if raw == 'CHECKING_END' else 'running'
            elif raw == 'DONE':
                if old_status != 'finished':
                    self.event(s, 'Cycle finished. Clothes are ready to collect.')
                    s['finished_at'] = self.clock()
                s['status'] = 'finished'
                if s['cycle_id']:
                    body = 'Spin: ' + (s['owner'] + "’s load" if s['owner'] else 'The laundry') + ' is finished. Clothes are ready to collect. The washer is available after collection is confirmed.'
                    db.execute('INSERT OR IGNORE INTO outbox(id,body,created_at) VALUES (?,?,?)',
                               (s['cycle_id'], body, self.clock()))
            elif raw == 'MONITORING':
                s['status'] = 'monitoring'
                if old_raw != raw:
                    s.update(cycle_id=None, started_at=None, finished_at=None)
                    self.event(s, 'Monitoring armed. Waiting for sustained vibration.')
            elif raw == 'IDLE':
                if old_raw == 'DONE':
                    self.collected(s)
                elif old_status not in ('available', 'unknown'):
                    s['status'] = 'unknown'

            pending = s['pending']
            if pending and f.get('ack') == pending['id'] and f['valid']:
                if pending['action'] == 'ARM' and raw == 'MONITORING':
                    s['owner'] = pending['name']
                    s['queue'] = [n for n in s['queue'] if n.casefold() != s['owner'].casefold()]
                    s['last_command'] = pending['id']
                    s['pending'] = None
                elif pending['action'] == 'COLLECT' and raw == 'IDLE':
                    if s['status'] != 'available':
                        self.collected(s)
                    s['last_command'] = pending['id']
                    s['pending'] = None
            return {'accepted': True, 'command': s['pending']}

    def collected(self, s):
        s.update(status='available', owner='', cycle_id=None, started_at=None, finished_at=None)
        self.event(s, 'Clothes collected. Washer available.')

    def action(self, action, name=''):
        if not isinstance(name, str):
            raise ValueError('Enter a display name')
        name = ' '.join(name.split())
        if len(name) > 24 or any(ord(c) < 32 for c in name):
            raise ValueError('Use a name of 1–24 characters')
        with self.transaction() as (db, s):
            self.expire_command(s)
            if action == 'join':
                if not name:
                    raise ValueError('Enter a display name')
                if len(s['queue']) >= 7 or name.casefold() in [n.casefold() for n in s['queue'] + [s['owner']]]:
                    raise Conflict('That name is already listed, or the queue is full.')
                s['queue'].append(name)
                self.event(s, name + ' joined the queue.')
            elif action == 'leave':
                s['queue'] = [n for n in s['queue'] if n.casefold() != name.casefold()]
            elif action in ('arm', 'collect'):
                if not s['last_seen'] or self.clock() - s['last_seen'] >= OFFLINE_SECONDS or s['status'] == 'sensor_error':
                    raise Conflict('Reconnect the sensor before changing machine status.')
                if s['pending']:
                    raise Conflict('Waiting for the sensor to confirm the previous request.')
                if action == 'arm' and (s['device_state'] != 'IDLE' or not name):
                    raise Conflict('Confirm the washer is empty first, then enter a name.')
                if action == 'collect' and s['device_state'] not in ('DONE', 'IDLE'):
                    raise Conflict('The detector is still monitoring a load.')
                s['pending'] = dict(id=uuid.uuid4().hex[:12], action=action.upper(), name=name, at=self.clock())
            elif action == 'name':
                if not name or s['status'] not in ('monitoring', 'running', 'checking', 'finished'):
                    raise Conflict('There is no active load to name.')
                s['owner'] = name
                s['queue'] = [n for n in s['queue'] if n.casefold() != name.casefold()]
            else:
                raise ValueError('Unknown action')

    def notification_attempt(self, sender):
        """One worker. Durable retries; Telegram does not offer an idempotency key."""
        now = self.clock()
        with self.connect() as db:
            row = db.execute("SELECT * FROM outbox WHERE status='pending' AND next_at<=? ORDER BY created_at LIMIT 1", (now,)).fetchone()
            if not row:
                return False
            if now - row['created_at'] > 86400:
                db.execute("UPDATE outbox SET status='expired',last_error='Alert is over 24 hours old' WHERE id=?", (row['id'],))
                return True
        try:
            sender(row['body'])
        except Exception as exc:
            # Never retain exception text: a library error might include the bot token URL.
            error = type(exc).__name__
            with self.connect() as db:
                db.execute('UPDATE outbox SET attempts=attempts+1,next_at=?,last_error=? WHERE id=?',
                           (now + min(300, 10 * 2**min(row['attempts'], 5)), error, row['id']))
        else:
            with self.connect() as db:
                db.execute("UPDATE outbox SET status='sent',delivered_at=?,last_error=NULL WHERE id=?", (self.clock(), row['id']))
        return True
