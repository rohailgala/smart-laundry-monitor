"""Loopback HTTP interface. The device connects through authenticated SSH."""
import hmac
import os
import time
from collections import defaultdict, deque
from pathlib import Path
from threading import Lock
from datetime import timedelta
from flask import Flask, jsonify, request, session, send_from_directory
from werkzeug.exceptions import HTTPException
from core import Store, Conflict


def create_app(config=None):
    app = Flask(__name__, static_folder=None)
    app.config.update(SECRET_KEY=os.environ.get('SESSION_SECRET'),
                      HOUSEHOLD_PASSWORD=os.environ.get('HOUSEHOLD_PASSWORD'),
                      DEVICE_TOKEN=os.environ.get('DEVICE_TOKEN'),
                      DATABASE=os.environ.get('SPIN_DB', '/data/spin.sqlite3'),
                      WEB_DIR=os.environ.get('WEB_DIR', str(Path(__file__).parent / 'web')),
                      SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                      SESSION_COOKIE_SAMESITE='Strict', PERMANENT_SESSION_LIFETIME=timedelta(days=30),
                      MAX_CONTENT_LENGTH=4096)
    if config:
        app.config.update(config)
    for key in ('SECRET_KEY', 'HOUSEHOLD_PASSWORD', 'DEVICE_TOKEN'):
        if not app.config.get(key):
            raise RuntimeError('Missing private configuration: ' + key)
    store = Store(app.config['DATABASE'])
    app.extensions['store'] = store
    attempts, lock = defaultdict(deque), Lock()

    @app.before_request
    def authorize():
        if request.path.startswith('/api/device/'):
            if not hmac.compare_digest(request.headers.get('Authorization', ''), 'Bearer ' + app.config['DEVICE_TOKEN']):
                return jsonify(error='Device authentication required'), 401
        elif request.path.startswith('/api/'):
            if request.method == 'POST' and (request.headers.get('X-Spin-Request') != '1' or
                    (request.headers.get('Origin') and request.headers['Origin'] != request.host_url.rstrip('/'))):
                # Caddy preserves Host and forwards HTTPS scheme; gunicorn trusts loopback only.
                return jsonify(error='Open the dashboard and try again'), 403
            if request.path != '/api/login' and not session.get('household'):
                return jsonify(error='Sign in to your household'), 401

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Content-Security-Policy'] = "default-src 'self'; style-src 'self' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        return response

    @app.errorhandler(ValueError)
    def invalid(error):
        return jsonify(error=str(error)), 409 if isinstance(error, Conflict) else 400

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.description), error.code

    def body():
        value = request.get_json()
        if not isinstance(value, dict):
            raise ValueError('Expected a JSON object')
        return value

    @app.get('/healthz')
    def health():
        return jsonify(ok=True)

    @app.get('/api/device/health')
    def device_health():
        # Authenticated connection check; never registers a session or changes washer state.
        return jsonify(ok=True, protocol=1)

    @app.post('/api/login')
    def login():
        now = time.monotonic()
        # Global cap as a second bound; no unbounded per-client dictionary growth.
        key = request.headers.get('X-Real-IP', request.remote_addr)
        with lock:
            for k in list(attempts):
                while attempts[k] and now - attempts[k][0] > 300:
                    attempts[k].popleft()
                if not attempts[k]:
                    del attempts[k]
            if len(attempts.get(key, [])) >= 10 or sum(map(len, attempts.values())) >= 100:
                return jsonify(error='Too many attempts. Try again in five minutes.'), 429
            attempts[key].append(now)
        password = body().get('password', '')
        if not isinstance(password, str) or not hmac.compare_digest(password, app.config['HOUSEHOLD_PASSWORD']):
            return jsonify(error='That household password did not match.'), 401
        session.clear()
        session['household'] = True
        session.permanent = True
        return jsonify(ok=True)

    @app.post('/api/logout')
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get('/api/state')
    def state():
        return jsonify(store.view())

    @app.post('/api/action')
    def action():
        data = body()
        store.action(data.get('action'), data.get('name', ''))
        return jsonify(store.view())

    @app.post('/api/device/session')
    def register():
        store.register(body().get('session'))
        return jsonify(ok=True)

    @app.post('/api/device/frame')
    def frame():
        return jsonify(store.ingest(body()))

    @app.get('/')
    def index():
        return send_from_directory(app.config['WEB_DIR'], 'index.html')

    @app.get('/<path:name>')
    def asset(name):
        if name not in ('styles.css', 'app.js'):
            return jsonify(error='Not found'), 404
        return send_from_directory(app.config['WEB_DIR'], name)

    return app
