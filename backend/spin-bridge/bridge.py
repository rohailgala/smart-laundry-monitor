"""USB -> authenticated SSH tunnel -> Oracle. Never replays stale samples."""
import argparse
import ctypes
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
import serial
from serial.tools import list_ports

LEGACY_HEADER = 'elapsed_ms,rms_raw,filtered_raw,state,quiet_s,valid_window'
HEADER = LEGACY_HEADER + ',load_elapsed_s'
STATES = {'IDLE', 'MONITORING', 'RUNNING', 'CHECKING_END', 'DONE', 'SENSOR_ERROR'}
CREATE_NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


class SessionRecording:
    """One CSV per USB session; flush each row so saved data survives a stop."""
    fields = ['recorded_at_utc', 'elapsed_ms', 'rms_raw', 'filtered_raw', 'state',
              'quiet_s', 'valid_window', 'load_elapsed_s']

    def __init__(self, directory):
        self.directory = Path(directory)
        self.session = None
        self.file = None
        self.failed = False

    def record(self, session, row):
        if self.failed:
            return
        if session != self.session:
            self.close()
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / ('spin-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f') + '.csv')
            self.file = path.open('x', newline='', encoding='utf-8')
            self.writer = csv.DictWriter(self.file, fieldnames=self.fields)
            self.writer.writeheader()
            self.session = session
            print('Recording detector summaries to: ' + str(path), flush=True)
        self.writer.writerow(dict(recorded_at_utc=datetime.now(timezone.utc).isoformat(),
            elapsed_ms=row['uptime'], rms_raw=row.get('rms'), filtered_raw=row.get('filtered'),
            state=row['state'], quiet_s=row['quiet_s'], valid_window=int(row['valid']),
            load_elapsed_s=row.get('load_elapsed_s')))
        self.file.flush()

    def close(self):
        file = self.file
        self.file = None
        self.session = None
        if file:
            file.close()


def parse_row(line):
    fields = line.strip().split(',')
    if len(fields) not in (6, 7) or fields[3] not in STATES or fields[5] not in ('0', '1'):
        return None
    try:
        result = dict(uptime=int(fields[0]), rms=float(fields[1]) if fields[1] else None,
                      filtered=float(fields[2]) if fields[2] else None, state=fields[3],
                      quiet_s=int(fields[4]), valid=fields[5] == '1')
        if len(fields) == 7:
            result['load_elapsed_s'] = int(fields[6]) if fields[6] else None
            elapsed = result['load_elapsed_s']
            if elapsed is not None and not 0 <= elapsed <= result['uptime'] // 1000:
                return None
        if not 0 <= result['uptime'] < 2**32 or not 0 <= result['quiet_s'] <= 600:
            return None
        for key in ('rms', 'filtered'):
            n = result[key]
            if n is not None and (not math.isfinite(n) or not 0 <= n <= 120000):
                return None
        return result
    except ValueError:
        return None


class Bridge:
    def __init__(self, config, port=None):
        self.config, self.port = config, port
        self.stop = threading.Event()
        self.latest = queue.Queue(maxsize=1)
        self.commands = queue.Queue(maxsize=1)
        self.tunnel = None
        self.recording = SessionRecording(Path(__file__).parent / 'recordings')
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(self, path, body):
        req = urllib.request.Request('http://127.0.0.1:18765' + path,
            data=json.dumps(body, allow_nan=False).encode(),
            headers={'Authorization': 'Bearer ' + self.config['device_token'], 'Content-Type': 'application/json'})
        with self.http.open(req, timeout=5) as response:
            return json.load(response)

    def check_connection(self):
        """Read-only test of the same SSH tunnel and token used for real readings."""
        print('Checking the secure connection to Oracle...', flush=True)
        deadline = time.monotonic() + 20
        try:
            self.ensure_tunnel()
            while time.monotonic() < deadline:
                if self.tunnel.poll() is not None:
                    raise RuntimeError('SSH could not connect. Check internet, the saved key, and whether Spin is already running.')
                try:
                    req = urllib.request.Request('http://127.0.0.1:18765/api/device/health',
                        headers={'Authorization':'Bearer ' + self.config['device_token']})
                    with self.http.open(req, timeout=3) as response:
                        result = json.load(response)
                    if result.get('ok') is not True or result.get('protocol') != 1:
                        raise RuntimeError('The server did not return the expected Spin connection check.')
                    print('PASS: secure SSH connection and device authentication work. No washer state changed.', flush=True)
                    return
                except urllib.error.HTTPError as exc:
                    if exc.code in (401, 403):
                        raise RuntimeError('Device authentication failed. The private bridge settings need to be checked.') from None
                    if exc.code == 404:
                        raise RuntimeError('The server needs the Spin connection-check update.') from None
                except (urllib.error.URLError, TimeoutError, OSError):
                    pass
                time.sleep(0.3)
            raise RuntimeError('Oracle did not respond in time. Check internet and the running laundry service.')
        finally:
            self.close_tunnel()

    def close_tunnel(self):
        if self.tunnel and self.tunnel.poll() is None:
            self.tunnel.terminate()
            self.tunnel.wait(timeout=10)

    @staticmethod
    def replace(q, value):
        try:
            q.get_nowait()
        except queue.Empty:
            pass
        try:
            q.put_nowait(value)
        except queue.Full:
            pass

    def ensure_tunnel(self):
        if self.tunnel and self.tunnel.poll() is None:
            return
        root = Path(self.config['ssh_key_root'])
        sid = subprocess.check_output(['powershell.exe', '-NoProfile', '-Command',
            '[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value'],
            text=True, creationflags=CREATE_NO_WINDOW).strip()
        key = root / ('keys-' + sid) / 'server.key'
        if not key.exists():
            raise RuntimeError('The saved Oracle key is unavailable for this Windows account.')
        self.tunnel = subprocess.Popen([
            str(Path(os.environ.get('WINDIR', 'C:/Windows')) / 'System32/OpenSSH/ssh.exe'),
            '-N', '-T', '-i', str(key), '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes',
            '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + str(root / 'known_hosts'),
            '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=10',
            '-o', 'ServerAliveInterval=10', '-o', 'ServerAliveCountMax=2',
            '-L', '127.0.0.1:18765:127.0.0.1:8765', self.config['ssh_host']],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW)

    def network(self):
        registered = None
        connected = False
        reported_failure = False
        while not self.stop.is_set():
            try:
                frame, received = self.latest.get(timeout=1)
            except queue.Empty:
                continue
            if time.monotonic() - received > 3:
                continue
            try:
                self.ensure_tunnel()
                if registered != frame['session']:
                    self.post('/api/device/session', {'session': frame['session']})
                    registered = frame['session']
                if time.monotonic() - received > 3:
                    continue
                response = self.post('/api/device/frame', frame)
                if not connected:
                    print('LIVE: Oracle is receiving detector readings.', flush=True)
                    connected = True
                    reported_failure = False
                command = response.get('command')
                if command:
                    self.replace(self.commands, (frame['session'], command))
            except Exception as exc:
                if not reported_failure:
                    print('Oracle connection unavailable. Retrying; the dashboard will show offline. Check internet and your Oracle access key.', flush=True)
                    reported_failure = True
                connected = False
                # Do not echo HTTP exceptions: they may contain sensitive request information.
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 409:
                    registered = None
                self.stop.wait(3)

    def choose_port(self):
        if self.port:
            return self.port
        matches = [p.device for p in list_ports.comports() if p.vid in (0x2341, 0x2A03, 0x1A86, 0x0403)]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise RuntimeError('Multiple USB boards found. Run Start-Spin.ps1 -Port COM5 (use your port).')
        raise RuntimeError('Waiting for the Arduino USB cable...')

    def run(self):
        if os.name == 'nt':
            # Keeps the system awake while running; display may turn off. Reverted in finally.
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        thread = threading.Thread(target=self.network, daemon=True)
        thread.start()
        previous_message = None
        try:
            while not self.stop.is_set():
                try:
                    port = self.choose_port()
                    with serial.Serial(port, 115200, timeout=1, write_timeout=1) as device:
                        print('Connected to ' + port + '. Waiting for LaundryDetector...', flush=True)
                        # Opening an Uno resets it. Discard old bytes before accepting its header.
                        time.sleep(2.5)
                        device.reset_input_buffer()
                        session, seq, last_uptime, ack = str(uuid.uuid4()), 0, -1, None
                        last_valid = time.monotonic()
                        last_reported_state = None
                        previous_message = None
                        while not self.stop.is_set():
                            line = device.readline(256).decode('ascii', errors='replace').strip()
                            if 'ax_raw,ay_raw,az_raw' in line or re.match(r'^\d+,-?\d+,-?\d+,-?\d+,[01]$', line):
                                raise RuntimeError('LaundryCapture is installed. Upload LaundryDetector.ino, then reopen Spin.')
                            if line.startswith('# LaundryDetector') or line in (HEADER, LEGACY_HEADER):
                                if last_uptime >= 0:
                                    session, seq, last_uptime, ack = str(uuid.uuid4()), 0, -1, None
                            match = re.fullmatch(r'# ack=([a-zA-Z0-9]{12})', line)
                            if match:
                                ack = match[1]
                            row = parse_row(line)
                            if row:
                                if row['uptime'] <= last_uptime:
                                    session, seq, ack = str(uuid.uuid4()), 0, None
                                last_uptime = row['uptime']
                                last_valid = time.monotonic()
                                row.update(session=session, seq=seq, ack=ack)
                                try:
                                    self.recording.record(session, row)
                                except OSError:
                                    self.recording.failed = True
                                    try:
                                        self.recording.close()
                                    except OSError:
                                        pass
                                    print('CSV recording failed. Check disk space and folder access. Live monitoring continues.', flush=True)
                                if row['state'] != last_reported_state:
                                    print('Arduino: ' + row['state'], flush=True)
                                    last_reported_state = row['state']
                                seq += 1
                                self.replace(self.latest, (row, time.monotonic()))
                            try:
                                command_session, command = self.commands.get_nowait()
                                if command_session == session and command.get('action') in ('ARM', 'COLLECT') and re.fullmatch(r'[a-zA-Z0-9]{12}', command.get('id', '')):
                                    device.write((command['action'] + ':' + command['id'] + '\n').encode('ascii'))
                            except queue.Empty:
                                pass
                            if time.monotonic() - last_valid > 15:
                                raise RuntimeError('No detector readings. Check USB and upload LaundryDetector; close Serial Monitor.')
                except (serial.SerialException, RuntimeError, OSError) as exc:
                    message = str(exc) if isinstance(exc, RuntimeError) else 'USB unavailable. Close Serial Monitor and check the cable.'
                    if message != previous_message:
                        print(message, flush=True)
                        previous_message = message
                    self.stop.wait(5)
        except KeyboardInterrupt:
            print('\nSpin stopped. The dashboard will show offline within 15 seconds.')
        finally:
            self.stop.set()
            thread.join(timeout=6)
            self.recording.close()
            self.close_tunnel()
            if os.name == 'nt':
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port')
    parser.add_argument('--check', action='store_true', help='Check Oracle connectivity without opening USB or changing washer state')
    parser.add_argument('--config', default=str(Path(__file__).parent / 'private/bridge.json'))
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding='utf-8-sig'))
    bridge = Bridge(config, args.port)
    if args.check:
        try:
            bridge.check_connection()
        except RuntimeError as error:
            raise SystemExit(str(error))
    else:
        print('Spin USB bridge | Ctrl+C to stop | keep this window running.\nThe laptop stays awake while Spin is running. Keep the lid open and plug in power.', flush=True)
        bridge.run()
