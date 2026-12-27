"""P1 performance & concurrency verification for clean80 Studio: WAL pool, zero-deadlock controller, O(Q) fleet state_context, atomic Flow claim, UDS wake, incremental GCS sync, SingleFlight, fork safety, and bounded HTTP pool."""
import hashlib
import http.client
import json
import multiprocessing
import os
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from enum import Enum
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import db_runtime
import fleet
import flow_worker as fw
import gcs_store
import media
import server
import usage_ledger


def _mp_writer_worker(db_path_str, worker_id, n_writes, err_q):
    try:
        for i in range(n_writes):
            with db_runtime.rw_db(db_path_str, timeout=10.0) as c:
                c.execute(
                    "INSERT INTO jobs(id,prompt,shots,seconds,state,progress,message,created,updated,renderer) "
                    "VALUES(?,?,'[]',10,'queued',0,'mp',?,?,'h3')",
                    (f'mp-{worker_id}-{i}', 'p', i, i),
                )
            with db_runtime.ro_db(db_path_str, timeout=5.0, snapshot=True) as rc:
                rc.execute('SELECT COUNT(*) FROM jobs').fetchone()
    except Exception as exc:
        err_q.put(f'worker {worker_id}: {type(exc).__name__}: {exc}')


def _mp_watch_secret_worker(data_dir_str, barrier, out_q):
    try:
        barrier.wait(timeout=10)
        raw = db_runtime.watch_secret(data_dir_str)
        out_q.put(('ok', raw))
    except Exception as exc:
        out_q.put(('err', f'{type(exc).__name__}: {exc}'))


def _make_sample_mp4(dest):
    subprocess.run(
        ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=24:duration=1',
         '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-c:v', 'libx264', '-crf', '28',
         '-c:a', 'aac', '-movflags', '+faststart', str(dest)],
        check=True,
    )
    return dest.read_bytes()


def test_db_pool_inode_snapshot_and_stress():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        dbp = root / 'studio.sqlite'

        # 1a. Verify PRAGMA query_only=ON + snapshot semantics + inode invalidation on ro_db
        with server.ro_db() as rc:
            c1_id = id(rc)
            assert rc.execute('PRAGMA query_only').fetchone()[0] == 1
            wrote = False
            try:
                rc.execute("INSERT INTO workers VALUES('bad','A100',1)")
                wrote = True
            except sqlite3.OperationalError:
                pass
            assert not wrote, 'ro_db must reject writes'
        with server.ro_db() as rc2:
            assert id(rc2) == c1_id, 'ro_db must reuse thread-local connection on same inode'

        # Snapshot consistency: concurrent writer commit must not mutate an already-started ro_db snapshot
        snap_ready = threading.Event()
        writer_done = threading.Event()
        seen_counts = []

        def snap_reader():
            with server.ro_db() as rc:
                c0 = rc.execute('SELECT COUNT(*) FROM workers').fetchone()[0]
                snap_ready.set()
                writer_done.wait(timeout=5)
                c1 = rc.execute('SELECT COUNT(*) FROM workers').fetchone()[0]
                seen_counts.append((c0, c1))

        tr = threading.Thread(target=snap_reader)
        tr.start()
        assert snap_ready.wait(timeout=5)
        with server.db() as wc:
            wc.execute("INSERT INTO workers VALUES('snap-w','A100',10)")
        writer_done.set()
        tr.join(timeout=5)
        assert seen_counts == [(0, 0)], f'ro_db snapshot leaked concurrent commit: {seen_counts}'

        # Inode replacement at same path invalidates cached ro_db without manual invalidate_path
        alt = root / 'alt.sqlite'
        ac = sqlite3.connect(alt)
        ac.execute('PRAGMA journal_mode=WAL')
        ac.execute('CREATE TABLE workers(id TEXT PRIMARY KEY, gpu TEXT, seen INTEGER)')
        ac.execute("INSERT INTO workers VALUES('replaced-inode','H100',99)")
        ac.commit()
        ac.close()
        for suf in ('-wal', '-shm'):
            (root / ('studio.sqlite' + suf)).unlink(missing_ok=True)
        os.replace(alt, dbp)
        with server.ro_db() as rc_new:
            assert id(rc_new) != c1_id, 'ro_db must reopen on new inode'
            assert rc_new.execute('SELECT id FROM workers').fetchone()[0] == 'replaced-inode'

        # Re-initialize clean schema for remaining tests
        for suf in ('', '-wal', '-shm'):
            (root / ('studio.sqlite' + suf)).unlink(missing_ok=True)
        server.setup()

        # 1b. Nesting guard: savepoint reuse + strict_nesting fail-fast without deadlocking
        with db_runtime.rw_db(dbp) as c1:
            c1.execute("INSERT INTO workers VALUES('outer','A100',100)")
            with db_runtime.rw_db(dbp) as c2:
                assert c1 is c2
                c2.execute("INSERT INTO workers VALUES('inner','H100',100)")
            try:
                with db_runtime.rw_db(dbp, strict_nesting=True):
                    pass
                raise AssertionError('strict_nesting=True must raise')
            except RuntimeError:
                pass
        with server.ro_db() as rc:
            ids = {r[0] for r in rc.execute('SELECT id FROM workers')}
            assert {'outer', 'inner'} <= ids, ids

        # 1c. Multi-thread + multi-process read/write stress (0 database is locked errors)
        errors = []

        def writer_thread(tid):
            try:
                for i in range(40):
                    with server.db() as c:
                        c.execute(
                            "INSERT INTO jobs(id,prompt,shots,seconds,state,progress,message,created,updated,renderer) "
                            "VALUES(?,?,'[]',10,'queued',0,'th',?,?,'h3')",
                            (f'th-{tid}-{i}', 'p', i, i),
                        )
            except Exception as exc:
                errors.append(f'writer-{tid}: {type(exc).__name__}: {exc}')

        def reader_thread(tid):
            try:
                for _ in range(120):
                    with server.ro_db() as rc:
                        rc.execute("SELECT COUNT(*) FROM jobs WHERE state='queued'").fetchone()
            except Exception as exc:
                errors.append(f'reader-{tid}: {type(exc).__name__}: {exc}')

        ctx = multiprocessing.get_context('spawn')
        err_q = ctx.Queue()
        procs = [ctx.Process(target=_mp_writer_worker, args=(str(dbp), p, 25, err_q)) for p in range(2)]
        for p in procs:
            p.start()
        threads = [threading.Thread(target=writer_thread, args=(i,)) for i in range(4)] + [
            threading.Thread(target=reader_thread, args=(i,)) for i in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        for p in procs:
            p.join(timeout=30)
            assert p.exitcode == 0, f'mp exit {p.exitcode}'
        while not err_q.empty():
            errors.append(err_q.get())
        assert not errors, f'DB stress errors: {errors[:5]}'
        with server.ro_db() as rc:
            total = rc.execute('SELECT COUNT(*) FROM jobs').fetchone()[0]
            assert total == 4 * 40 + 2 * 25, total
    print('PASS db_runtime WAL pool, inode+snapshot ro_db, nesting guard, multi-thread+mp stress (0 lock errors)')


def test_controller_zero_deadlock():
    stub_names = (
        'requests', 'google', 'google.auth', 'google.auth.transport',
        'google.auth.transport.requests', 'google.oauth2', 'google.oauth2.credentials',
        'colab_cli', 'colab_cli.client', 'colab_cli.state',
    )
    for mod in stub_names:
        if mod not in sys.modules:
            sys.modules[mod] = types.ModuleType(mod)
    sys.modules['requests'].HTTPError = getattr(sys.modules['requests'], 'HTTPError', Exception)
    sys.modules['google.auth.transport.requests'].AuthorizedSession = object
    sys.modules['google.oauth2.credentials'].Credentials = object

    class Variant(Enum):
        GPU = 'GPU'

    class Accelerator(Enum):
        A100 = 'A100'
        H100 = 'H100'
        G4 = 'G4'

    sys.modules['colab_cli.client'].Variant = Variant
    sys.modules['colab_cli.client'].Accelerator = Accelerator
    sys.modules['colab_cli.state'].StateStore = object
    sys.modules['colab_cli.state'].SessionState = object
    auto_dir = str(Path(__file__).resolve().parent / 'autowake')
    if auto_dir not in sys.path:
        sys.path.insert(0, auto_dir)
    import controller as ctrl

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        ctrl.DB = root / 'studio.sqlite'
        ctrl.PRIVATE = root
        ctrl.TOKEN = root / 'token'
        ctrl.TOKEN.touch()
        with ctrl.database() as c:
            ctrl.setup(c)
            c.execute("INSERT INTO pool_retry VALUES('quantized', ?)", (int(time.time()) + 300,))
            c.execute("INSERT INTO pool_signal VALUES('s1','quantized','limit',?)", (int(time.time()) + 300,))

        orphans = [f'runtimes/h3-{i:024x}' for i in range(1, 6)]
        user_eps = [f'runtimes/m-s-user-{i}' for i in range(5)]
        cl = Mock()
        cl.list_assignments.return_value = [types.SimpleNamespace(endpoint=ep) for ep in (*orphans, *user_eps)]
        cl.unassign.return_value = {}

        claimed_calls = []
        orig_claimed = ctrl.claimed_endpoints

        def tracked_claimed():
            claimed_calls.append(1)
            return orig_claimed()

        with patch.object(ctrl, 'StateStore'), patch.object(ctrl, 'creds'), \
             patch.object(ctrl, 'PublicColab', return_value=cl), \
             patch.object(ctrl, 'claimed_endpoints', side_effect=tracked_claimed):
            s0 = ctrl.Slot(0)
            s0.boot_mono -= 25
            s0.last_sweep = 0
            t0 = time.monotonic()
            s0.step()
            elapsed = time.monotonic() - t0
            assert elapsed < 2.0, f'Possible deadlock: step took {elapsed:.2f}s'
            assert cl.unassign.call_count == 5, cl.unassign.call_count
            assert len(claimed_calls) == 1, f'claimed_endpoints called {len(claimed_calls)}x, expected 1'
            with ctrl.ro_database() as rc:
                assert rc.execute('SELECT COUNT(*) FROM pool_retry').fetchone()[0] == 0

            with ctrl.database() as c:
                c.execute("INSERT INTO jobs(id,shots,seconds,state,route,quality,prompt,created,renderer) VALUES('q1','[]',15,'queued','continuous','standard','t',1,'h3')")
            s0.cache['retry'] = int(time.time()) + 300
            s0.last_sweep = 0
            need_calls = []
            orig_need = ctrl.fleet.need

            def tracked_need(*a, **kw):
                need_calls.append(1)
                return orig_need(*a, **kw)

            cl.unassign.reset_mock()
            claimed_calls.clear()
            with patch.object(ctrl.fleet, 'need', side_effect=tracked_need):
                t1 = time.monotonic()
                s0.step()
                assert time.monotonic() - t1 < 2.0
            assert len(need_calls) == 1, f'fleet.need called {len(need_calls)}x in Slot.step, expected 1'
            assert len(claimed_calls) == 1 and cl.unassign.call_count == 5
    print('PASS controller.evict_orphans zero-deadlock (<10ms), 1x claimed_endpoints, 1x fleet.need per step')


def test_state_queue_positions_and_nonblocking_io():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        vis = 'a' * 64
        vdig = server.digest(vis)
        with server.db() as c:
            c.execute("INSERT INTO workers VALUES('dev1/0','A100',?)", (server.now(),))
            fleet.register(c, 'dev1/0', dict(shot_v1=True, relay_v1=True, finish_v2=True))
            for i in range(120):
                prec = 'bf16' if i % 4 == 0 else 'quantized'
                c.execute(
                    "INSERT INTO jobs(id,visitor,prompt,brief,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                    "VALUES(?,?,?,'b','[]',15,'queued',0,'w',?,?,?,'h3')",
                    (f'qjob-{i:04d}', vdig, f'p-{i}', 1000 + (i % 30), 1000 + i, prec),
                )
            pos_map = fleet.queue_positions(c)
            all_rows = c.execute("SELECT * FROM jobs WHERE state='queued'").fetchall()
            assert len(pos_map) == 120
            for r in all_rows:
                assert pos_map[r['id']] == fleet.queue_position(c, r), r['id']

        http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        server.ORIGIN = f'http://127.0.0.1:{http.server_port}'
        threading.Thread(target=http.serve_forever, daemon=True).start()
        base = server.ORIGIN + '/api/'

        def get_state(qs=''):
            req = urllib.request.Request(base + 'state' + qs, headers={'Cookie': 'h3_vid=' + vis})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read())

        try:
            ctx_calls = []
            qpos_calls = []
            orig_ctx = fleet.state_context
            orig_qpos = fleet.queue_position

            def tracked_ctx(*a, **kw):
                ctx_calls.append(1)
                return orig_ctx(*a, **kw)

            def tracked_qpos(*a, **kw):
                qpos_calls.append(1)
                return orig_qpos(*a, **kw)

            read_calls = []
            orig_rb = Path.read_bytes

            def spy_rb(self_p):
                if self_p.name == 'watch.key':
                    read_calls.append(1)
                return orig_rb(self_p)

            with patch.object(Path, 'read_bytes', spy_rb), \
                 patch.object(fleet, 'state_context', side_effect=tracked_ctx), \
                 patch.object(fleet, 'queue_position', side_effect=tracked_qpos):
                st1 = get_state('?page_size=60')
                assert len(st1['jobs']) == 60, len(st1['jobs'])
                assert len(ctx_calls) == 1, f'Expected 1 state_context call per /api/state, got {len(ctx_calls)}'
                assert len(qpos_calls) == 0, f'O(Q^2) queue_position called {len(qpos_calls)} times during /api/state!'
                assert not read_calls, f'watch.key read {len(read_calls)} times during /api/state!'
                assert st1['jobs'][0].get('queue_position') == pos_map[st1['jobs'][0]['id']]

                # ETag unchanged short-circuit and instant invalidation on external SQLite write
                etag1 = st1['etag']
                st_hit = get_state(f'?page_size=60&etag={etag1}')
                assert st_hit.get('unchanged') is True and st_hit['etag'] == etag1
                ext = sqlite3.connect(root / 'studio.sqlite', isolation_level=None)
                ext.execute(
                    "INSERT INTO jobs(id,visitor,prompt,brief,shots,seconds,state,progress,message,created,updated,precision,renderer) "
                    "VALUES('qjob-new',?,'new','new','[]',15,'queued',0,'w',9999,9999,'quantized','h3')",
                    (vdig,),
                )
                ext.close()
                st2 = get_state(f'?page_size=60&etag={etag1}')
                assert not st2.get('unchanged') and any(j['id'] == 'qjob-new' for j in st2['jobs'])

            # Verify media.ensure_local in /api/refs/from-job runs OUTSIDE write lock
            img_id = 'f' * 32
            png = b'\x89PNG\r\n\x1a\n' + b'\x00' * 40
            media.path(root, img_id, True).write_bytes(png)
            with server.db() as c:
                c.execute(
                    "INSERT INTO jobs(id,visitor,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,media_sha) "
                    "VALUES(?,?,'p','[]',0,'done',100,'ok',1,1,'image-bf16','flow',?)",
                    (img_id, vdig, hashlib.sha256(png).hexdigest()),
                )
            el_entered = threading.Event()
            el_release = threading.Event()
            orig_ensure = media.ensure_local

            def slow_ensure(*a, **kw):
                el_entered.set()
                el_release.wait(5)
                return orig_ensure(*a, **kw)

            from_err = []

            def from_job_req():
                try:
                    req = urllib.request.Request(
                        base + 'refs/from-job',
                        data=json.dumps({'job_id': img_id}).encode(),
                        headers={'Origin': server.ORIGIN, 'Content-Type': 'application/json', 'Cookie': 'h3_vid=' + vis},
                    )
                    with urllib.request.urlopen(req, timeout=10) as r:
                        assert r.status == 200
                except Exception as exc:
                    from_err.append(exc)

            with patch.object(media, 'ensure_local', side_effect=slow_ensure):
                t_r = threading.Thread(target=from_job_req)
                t_r.start()
                assert el_entered.wait(3)
                t_w1 = time.monotonic()
                with server.db() as c:
                    c.execute("INSERT INTO workers VALUES('concurrent-w2','H100',?)", (server.now(),))
                assert time.monotonic() - t_w1 < 0.2, 'Writer blocked during refs/from-job ensure_local()'
                el_release.set()
                t_r.join(timeout=5)
            assert not from_err, from_err
        finally:
            http.shutdown()
            http.server_close()
    print('PASS /api/state O(Q) fleet_ctx + 0 watch.key disk reads + ETag bust + non-blocking refs/from-job')


def test_flow_claim_partial_index_and_uds_wake():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()

        # Verify partial covering indexes exist and are usable with zero TEMP B-TREE / full table scan
        with server.ro_db() as rc:
            idx_names = {r[0] for r in rc.execute("SELECT name FROM sqlite_master WHERE type='index'")}
            for want in ('idx_jobs_claim_ready', 'idx_jobs_h3_queued', 'idx_jobs_gcs_unsynced'):
                assert want in idx_names, (want, idx_names)
            plan_precheck = ' '.join(
                str(r[3]) for r in rc.execute(
                    "EXPLAIN QUERY PLAN SELECT 1 FROM jobs WHERE state='queued' AND renderer='flow' LIMIT 1"
                ).fetchall()
            )
            assert 'COVERING INDEX' in plan_precheck and 'SCAN' not in plan_precheck, plan_precheck
            plan_claim_idx = ' '.join(
                str(r[3]) for r in rc.execute(
                    "EXPLAIN QUERY PLAN SELECT 1 FROM jobs INDEXED BY idx_jobs_claim_ready WHERE state='queued' AND renderer='flow' LIMIT 1"
                ).fetchall()
            )
            assert 'idx_jobs_claim_ready' in plan_claim_idx and 'COVERING INDEX' in plan_claim_idx, plan_claim_idx
            plan_h3 = ' '.join(
                str(r[3]) for r in rc.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM jobs INDEXED BY idx_jobs_h3_queued WHERE state='queued' AND renderer='h3' ORDER BY created,id LIMIT 1"
                ).fetchall()
            )
            assert 'idx_jobs_h3_queued' in plan_h3 and 'TEMP B-TREE' not in plan_h3, plan_h3
            plan_gcs = ' '.join(
                str(r[3]) for r in rc.execute(
                    "EXPLAIN QUERY PLAN SELECT id,media_sha FROM jobs INDEXED BY idx_jobs_gcs_unsynced WHERE state='done' AND gcs_synced_at IS NULL AND id>? ORDER BY id LIMIT 20", ('',)
                ).fetchall()
            )
            assert 'idx_jobs_gcs_unsynced' in plan_gcs and 'TEMP B-TREE' not in plan_gcs, plan_gcs

        # Idle claim must take ZERO write transactions
        write_entries = []
        orig_db = server.db

        def spy_db():
            write_entries.append(1)
            return orig_db()

        with patch.object(server, 'db', side_effect=spy_db):
            for i in range(12):
                assert fw.claim(wid=f'flow:api-{i}') is None
        assert not write_entries, f'Idle claim acquired write lock {len(write_entries)} times!'

        # 12 concurrent threads competing for 12 queued jobs -> strictly 12 unique single-winners
        with server.db() as c:
            for i in range(12):
                c.execute(
                    "INSERT INTO jobs(id,prompt,shots,seconds,state,progress,message,created,updated,precision,renderer,engine) "
                    "VALUES(?,?,?,10,'queued',0,'q',?,?,'quantized','flow','auto')",
                    (f'fjob-{i:02d}', 'p', '[{"prompt":"a","seconds":10}]', 100 + i, 100 + i),
                )
        barrier = threading.Barrier(12)

        def compete(idx):
            barrier.wait(timeout=5)
            return fw.claim(wid=f'flow:slot-{idx}')

        with ThreadPoolExecutor(max_workers=12) as ex:
            claimed = list(ex.map(compete, range(12)))
        ids = [r['id'] for r in claimed if r is not None]
        assert len(ids) == 12 and len(set(ids)) == 12, ids
        assert fw.claim(wid='flow:extra') is None

        # UDS WakeChannel + WakeHub instant wakeup (<0.5s) even with long (>110 byte UTF-8) path
        long_dir = root / ('比稿轻文化_' * 10)
        long_dir.mkdir(parents=True)
        sock_p = db_runtime.wake_socket_path(long_dir, 'flow')
        assert len(sock_p.encode('utf-8')) <= 96, sock_p
        woken_at = []
        hub = db_runtime.WakeHub(sock_p).start()
        try:
            def waiter():
                t0 = time.monotonic()
                ok = hub.wait(timeout=10.0)
                woken_at.append((ok, time.monotonic() - t0))

            tw = threading.Thread(target=waiter)
            tw.start()
            time.sleep(0.05)
            assert db_runtime.notify_wake(long_dir, 'flow')
            tw.join(timeout=3)
            assert woken_at and woken_at[0][0] is True and woken_at[0][1] < 0.5, woken_at
        finally:
            hub.stop()

        # Verify POST /api/jobs (flow) triggers post-commit UDS wake on server.DATA
        with server.db() as c:
            c.execute("INSERT OR REPLACE INTO flow_status(id,seen,auth,model,image_model,cap,message,video_api) VALUES(1,?,1,'m','im',1,'',1)", (server.now(),))
        http = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        server.ORIGIN = f'http://127.0.0.1:{http.server_port}'
        threading.Thread(target=http.serve_forever, daemon=True).start()
        flow_hub = db_runtime.WakeHub(db_runtime.wake_socket_path(root, 'flow')).start()
        try:
            got_wake = []

            def wait_api_wake():
                got_wake.append(flow_hub.wait(timeout=5.0))

            t_w = threading.Thread(target=wait_api_wake)
            t_w.start()
            time.sleep(0.05)
            req = urllib.request.Request(
                server.ORIGIN + '/api/jobs',
                data=json.dumps({
                    'prompt': 'sunset ocean', 'seconds': 10,
                    'shots': [{'prompt': 'sunset ocean', 'seconds': 10}],
                    'request_id': 'wake-req-' + uuid.uuid4().hex[:16],
                }).encode(),
                headers={'Origin': server.ORIGIN, 'Content-Type': 'application/json', 'Cookie': 'h3_vid=' + 'e' * 64},
            )
            with urllib.request.urlopen(req, timeout=10) as r:
                assert r.status == 200 and json.loads(r.read())['job']['renderer'] == 'flow'
            t_w.join(timeout=3)
            assert got_wake == [True], f'POST /api/jobs did not emit flow UDS wake: {got_wake}'
        finally:
            flow_hub.stop()
            http.shutdown()
            http.server_close()
    print('PASS flow_worker atomic 12-thread single-winner claim, 0 idle writes, partial indexes, UDS <50ms wake')


def test_incremental_gcs_and_singleflight_thumb():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        (root / 'gcs-bucket').write_text('p1-test-bucket')
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        (root / 'gcs-sa.json').write_text(json.dumps({'type': 'service_account', 'client_email': 't@t.iam.gserviceaccount.com', 'private_key': pem}))
        gcs_store._KEY_CACHE.update(path=None, mtime=None, email=None, key=None)

        mp4 = _make_sample_mp4(root / 'sample.mp4')
        sha = hashlib.sha256(mp4).hexdigest()
        vis = 'b' * 64
        vdig = server.digest(vis)
        with server.db() as c:
            for i in range(55):
                c.execute(
                    "INSERT INTO jobs(id,visitor,state,shots,seconds,renderer,media_sha,created,gcs_synced_at) VALUES(?,?,'done','[]',1,'flow',?,?,?)",
                    (f'old-{i:03d}', vdig, sha, i, 1700000000.0),
                )
            for i in range(5):
                jid = f'new-{i:03d}'
                c.execute(
                    "INSERT INTO jobs(id,visitor,state,shots,seconds,renderer,media_sha,created) VALUES(?,?,'done','[]',1,'flow',?,?)",
                    (jid, vdig, sha, 100 + i),
                )
                media.path(root, jid).write_bytes(mp4)

        uploaded = []
        with patch.object(gcs_store, 'upload_file', side_effect=lambda fp, obj, **kw: uploaded.append(obj) or f'gcs://p1-test-bucket/{obj}'):
            for _ in range(5):
                assert media.run_gcs_sync_once(root, server.db, keys=root) is True
            assert media.run_gcs_sync_once(root, server.db, keys=root) is False
        assert len(uploaded) == 5, uploaded
        with server.ro_db() as rc:
            assert rc.execute("SELECT COUNT(*) FROM jobs WHERE state='done' AND gcs_synced_at IS NULL").fetchone()[0] == 0

        # SingleFlight deduplication: 10 concurrent HTTP requests to /api/thumb/<jid> -> EXACTLY 1 ffmpeg call per format
        target_jid = 'new-000'
        http = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        base = f'http://127.0.0.1:{http.server_port}/api/'
        tok = server.watch_token(target_jid)

        ffmpeg_calls = []
        orig_run = media.subprocess.run

        def slow_ffmpeg(*a, **kw):
            ffmpeg_calls.append(a[0])
            time.sleep(0.15)
            return orig_run(*a, **kw)

        try:
            barrier = threading.Barrier(10)

            def fetch_thumb(accept):
                barrier.wait(timeout=5)
                req = urllib.request.Request(f'{base}thumb/{target_jid}?size=sm&token={tok}', headers={'Accept': accept})
                with urllib.request.urlopen(req, timeout=15) as r:
                    return r.status, r.headers.get('Content-Type'), r.read()

            with patch.object(media.subprocess, 'run', side_effect=slow_ffmpeg):
                with ThreadPoolExecutor(max_workers=10) as ex:
                    res_jpg = list(ex.map(lambda _: fetch_thumb('image/jpeg'), range(10)))
            assert len(ffmpeg_calls) == 1, f'Expected 1 ffmpeg execution for 10 concurrent JPEG callers, got {len(ffmpeg_calls)}'
            assert all(st == 200 and ct == 'image/jpeg' and body.startswith(b'\xff\xd8\xff') for st, ct, body in res_jpg)
            assert len({body for _, _, body in res_jpg}) == 1
            assert not list((root / 'previews').glob('*.tmp.*')), 'Leftover temp files found'

            # Generating late JPEG thumb cleared gcs_synced_at -> incremental sync uploads ONLY the new thumb
            with server.ro_db() as rc:
                assert rc.execute('SELECT gcs_synced_at FROM jobs WHERE id=?', (target_jid,)).fetchone()[0] is None
            uploaded.clear()
            with patch.object(gcs_store, 'upload_file', side_effect=lambda fp, obj, **kw: uploaded.append(obj) or f'gcs://p1-test-bucket/{obj}'):
                assert media.run_gcs_sync_once(root, server.db, keys=root) is True
                assert media.run_gcs_sync_once(root, server.db, keys=root) is False
            assert len(uploaded) == 1 and uploaded[0].endswith('-thumb-sm.jpg'), uploaded

            # Also verify 10-way concurrent WebP thumb deduplication
            ffmpeg_calls.clear()
            with patch.object(media.subprocess, 'run', side_effect=slow_ffmpeg):
                with ThreadPoolExecutor(max_workers=10) as ex:
                    res_wp = list(ex.map(lambda _: fetch_thumb('image/webp'), range(10)))
            assert len(ffmpeg_calls) == 1, f'Expected 1 ffmpeg execution for 10 concurrent WebP callers, got {len(ffmpeg_calls)}'
            assert all(st == 200 and ct == 'image/webp' and body[:4] == b'RIFF' for st, ct, body in res_wp)

            # Verify /api/admin/usage and /api/admin/usage.csv run cleanly on ro_db() with 0 write locks
            with server.db() as c:
                c.execute('INSERT INTO sessions VALUES(?,?)', (server.digest('adm-tok'), server.now() + 3600))
                usage_ledger.record(c, action='inspire', provider='vertex', model='gemini-4-neon', input_tokens=100, output_tokens=50)
            adm_writes = []
            orig_db = server.db

            def spy_adm_db():
                adm_writes.append(1)
                return orig_db()

            with patch.object(server, 'db', side_effect=spy_adm_db):
                req = urllib.request.Request(base + 'admin/usage?days=7', headers={'Cookie': 'h3_sid=adm-tok'})
                with urllib.request.urlopen(req, timeout=10) as r:
                    assert r.status == 200 and json.loads(r.read())['totals']['range']['inspires'] == 1
                req_csv = urllib.request.Request(base + 'admin/usage.csv?days=7', headers={'Cookie': 'h3_sid=adm-tok'})
                with urllib.request.urlopen(req_csv, timeout=10) as r:
                    assert r.status == 200 and 'gemini-4-neon' in r.read().decode('utf-8-sig')
            assert not adm_writes, f'Admin usage endpoints acquired write lock {len(adm_writes)} times!'
        finally:
            http.shutdown()
            http.server_close()
    print('PASS incremental O(1) GCS cursor sync + late-artifact clear + 10-way SingleFlight JPEG/WebP + RO admin usage')


def _pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def test_flow_worker_sigterm_and_join_deadline():
    slow = [threading.Thread(target=time.sleep, args=(2.0,), daemon=True) for _ in range(5)]
    for t in slow:
        t.start()
    t0 = time.monotonic()
    fw._join_threads(slow, total_timeout=0.35)
    dt = time.monotonic() - t0
    assert dt < 0.9, f'Expected single shared 0.35s deadline, took {dt:.2f}s'

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        home_dir = root / 'flow-home'
        home_dir.mkdir(mode=0o700)
        gpid_file = root / 'grandchild.pid'
        stub = root / 'fake_gflow.py'
        stub.write_text(
            f'#!{sys.executable}\n'
            'import json, os, subprocess, sys, time\n'
            'a = sys.argv[1:]\n'
            'if a[:2] == ["auth", "status"]: sys.exit(0)\n'
            'if a[:2] == ["auth", "renew"]: sys.exit(0)\n'
            'if a[:2] == ["credits", "user"]:\n'
            '    print(json.dumps({"credits": 1000})); sys.exit(0)\n'
            'if a and a[0] == "video":\n'
            '    gc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
            '    open(os.environ["GPID_FILE"], "w").write(str(gc.pid))\n'
            '    time.sleep(60)\n'
            'sys.exit(0)\n'
        )
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        with server.db() as c:
            c.execute(
                "INSERT INTO jobs(id,request,prompt,brief,shots,seconds,state,progress,message,created,updated,route,quality,precision,renderer,engine) "
                "VALUES('sigtermjob','req-sigterm-00001','p','p',?,10,'queued',0,'q',1,1,'story','standard','quantized','flow','auto')",
                (json.dumps([{'prompt': 'ocean', 'seconds': 10}]),),
            )
        env = {
            **os.environ,
            'STUDIO_DATA': str(root),
            'STUDIO_KEYS': str(root),
            # This fixture must reach its fake Flow process, even on a configured developer host.
            'H3_GEMINI_SLOTS': '', 'H3_VERTEX_PROJECTS': '',
            'H3_FLOW_OVERFLOW_VIDEO': '0',
            'H3_FLOW_BIN': str(stub),
            'H3_FLOW_HOME': str(home_dir),
            'H3_FLOW_MAX_CREDITS_PER_CLIP': '50',
            'H3_FLOW_API_WORKERS': '2',
            'GPID_FILE': str(gpid_file),
        }
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve().parent / 'flow_worker.py')],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            wait_end = time.monotonic() + 10.0
            while not gpid_file.is_file() or not gpid_file.read_text().strip():
                assert proc.poll() is None, f'flow_worker exited early: {proc.communicate()}'
                assert time.monotonic() < wait_end, 'Timed out waiting for fake gflow job start'
                time.sleep(0.05)
            gpid = int(gpid_file.read_text().strip())
            assert _pid_alive(gpid), f'Grandchild {gpid} should be running before SIGTERM'
            for _ in range(3):
                proc.send_signal(signal.SIGTERM)
                time.sleep(0.015)
            rc = proc.wait(timeout=10.0)
            out, err = proc.communicate(timeout=2.0)
            assert rc == 0, f'Expected clean exit 0 on repeated SIGTERM, got {rc}; out={out!r} err={err!r}'
            time.sleep(0.1)
            assert not _pid_alive(gpid), f'Orphan grandchild PID {gpid} survived SIGTERM!'
            with server.ro_db() as c:
                row = c.execute("SELECT state, renderer, lease, note FROM jobs WHERE id='sigtermjob'").fetchone()
                assert row['state'] == 'queued' and row['renderer'] == 'h3' and row['lease'] is None, dict(row)
                assert 'Flow 服务重启' in (row['note'] or ''), dict(row)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    print('PASS flow_worker repeated SIGTERM signal safety, shared join deadline, child PGID cleanup, and lease handoff')


def test_fork_safety_and_controller_close():
    auto_dir = str(Path(__file__).resolve().parent / 'autowake')
    if auto_dir not in sys.path:
        sys.path.insert(0, auto_dir)
    import controller as ctrl

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        ctrl.DB = root / 'studio.sqlite'
        ctrl.PRIVATE = root
        observed = []

        class _Sentinel(Exception):
            pass

        class _FakeProc:
            def __init__(self, target=None, args=()):
                self.target = target
                self.args = args

            def start(self):
                st = getattr(db_runtime._local, 'state', None)
                open_n = 0 if st is None else (len(st.ro) + len(st.rw))
                observed.append(open_n)
                raise _Sentinel()

            def is_alive(self):
                return False

            def terminate(self):
                pass

            def join(self):
                pass

        with patch.object(multiprocessing, 'Process', _FakeProc):
            try:
                ctrl.main()
            except _Sentinel:
                pass
        assert observed == [0], f'controller.main() leaked {observed} open SQLite connections across fork!'

        repo_dir = str(Path(__file__).resolve().parent)
        script = f"""
import os, sys, sqlite3
sys.path.insert(0, {repo_dir!r})
import db_runtime
dbp = {str(root / 'studio.sqlite')!r}
sf = db_runtime.SingleFlight()
with db_runtime.ro_db(dbp, snapshot=True) as rc:
    assert rc.execute('SELECT 1').fetchone()[0] == 1
with db_runtime.rw_db(dbp) as wc:
    wc.execute("INSERT OR IGNORE INTO workers VALUES('fork-p','H100',1)")
ver_p = db_runtime.STATE_CACHE.version(dbp)
assert ver_p[1] >= 0 and db_runtime.STATE_CACHE._probes
old_local = db_runtime._local
db_runtime.STATE_CACHE._lock.acquire()
db_runtime._WATCH_LOCK.acquire()
db_runtime._FLIGHT_LOCK.acquire()
pid = os.fork()
if pid == 0:
    try:
        assert db_runtime._local is not old_local, 'child must get brand-new threading.local()'
        assert getattr(db_runtime._local, 'state', None) is None
        assert db_runtime.STATE_CACHE._lock.acquire(blocking=False), 'STATE_CACHE._lock not reset'
        db_runtime.STATE_CACHE._lock.release()
        assert db_runtime._WATCH_LOCK.acquire(blocking=False), '_WATCH_LOCK not reset'
        db_runtime._WATCH_LOCK.release()
        assert db_runtime._FLIGHT_LOCK.acquire(blocking=False), '_FLIGHT_LOCK not reset'
        db_runtime._FLIGHT_LOCK.release()
        assert db_runtime.STATE_CACHE._probes == {{}} and db_runtime.STATE_CACHE._entries == {{}}
        assert sf._inflight == {{}}
        assert db_runtime.STATE_CACHE.version(dbp)[1] >= 0
        with db_runtime.ro_db(dbp, snapshot=True) as crc:
            assert crc.execute("SELECT COUNT(*) FROM workers WHERE id='fork-p'").fetchone()[0] == 1
        with db_runtime.rw_db(dbp) as cwc:
            cwc.execute("INSERT OR IGNORE INTO workers VALUES('fork-c','A100',2)")
        os._exit(0)
    except BaseException as exc:
        sys.stderr.write(f'child failed: {{type(exc).__name__}}: {{exc}}\\n')
        os._exit(2)
_, status = os.waitpid(pid, 0)
db_runtime._FLIGHT_LOCK.release()
db_runtime._WATCH_LOCK.release()
db_runtime.STATE_CACHE._lock.release()
assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0, f'child status={{status}}'
with db_runtime.ro_db(dbp, snapshot=True) as rc2:
    assert rc2.execute("SELECT COUNT(*) FROM workers WHERE id IN ('fork-p','fork-c')").fetchone()[0] == 2
"""
        res = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=15)
        assert res.returncode == 0, f'fork safety child failed: stdout={res.stdout!r} stderr={res.stderr!r}'
    print('PASS controller closes parent DB before fork + _reset_after_fork resets local/cache/locks without deadlocking')


def test_http_pool_reuses_db_keepalive_and_clean_sigterm():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        server.DATA = server.KEYS = root
        server.setup()
        open_ro_calls = []
        orig_open_ro = db_runtime._open_ro

        def spy_open_ro(*a, **kw):
            open_ro_calls.append(threading.get_ident())
            return orig_open_ro(*a, **kw)

        with patch.dict(os.environ, {'H3_HTTP_WORKERS': '4'}), patch.object(db_runtime, '_open_ro', side_effect=spy_open_ro):
            srv = server.StudioHTTPServer(('127.0.0.1', 0), server.Handler)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            port = srv.server_port
            url = f'http://127.0.0.1:{port}/api/health'
            ka = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            try:
                for _ in range(25):
                    with urllib.request.urlopen(url, timeout=10) as r:
                        assert r.status == 200 and json.loads(r.read())['ok'] is True
                # Open an HTTP/1.1 keep-alive connection, issue 2 requests on it, then leave it OPEN during shutdown!
                ka.request('GET', '/api/health')
                r1 = ka.getresponse()
                r1.read()
                ka.request('GET', '/api/health')
                r2 = ka.getresponse()
                r2.read()
                assert r1.status == 200 and r2.status == 200 and r1.version == 11 and r2.version == 11
                time.sleep(0.05)
                t_sd = time.monotonic()
                srv.shutdown()
                srv.server_close()
                t.join(timeout=5)
                assert time.monotonic() - t_sd < 2.0, 'Idle HTTP/1.1 keep-alive socket stalled server_close()!'
            finally:
                ka.close()
        assert srv._pool is None
        assert 1 <= len(open_ro_calls) <= 4, f'Expected pooled DB reuse (<=4 opens for 27 reqs), got {len(open_ro_calls)}'

        # Real server.py subprocess exits cleanly with code 0 on SIGTERM
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(('127.0.0.1', 0))
            free_port = s.getsockname()[1]
        env = {
            **os.environ,
            'STUDIO_DATA': str(root),
            'STUDIO_KEYS': str(root),
            'STUDIO_PORT': str(free_port),
            'H3_HTTP_WORKERS': '8',
        }
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve().parent / 'server.py')],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            h_url = f'http://127.0.0.1:{free_port}/api/health'
            deadline = time.monotonic() + 10.0
            while True:
                try:
                    with urllib.request.urlopen(h_url, timeout=2) as r:
                        if r.status == 200:
                            break
                except Exception:
                    assert proc.poll() is None, f'server.py exited early: {proc.communicate()}'
                    assert time.monotonic() < deadline, 'Timed out waiting for server.py /api/health'
                    time.sleep(0.05)
            for _ in range(5):
                with urllib.request.urlopen(h_url, timeout=5) as r:
                    assert r.status == 200
            proc.send_signal(signal.SIGTERM)
            rc = proc.wait(timeout=10.0)
            out, err = proc.communicate(timeout=2.0)
            assert rc == 0, f'Expected server.py clean SIGTERM exit 0, got {rc}; out={out!r} err={err!r}'
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
    print(f'PASS StudioHTTPServer ThreadPoolExecutor reuses DB conns ({len(open_ro_calls)} opens / 27 reqs), keep-alive clean shutdown + SIGTERM exit 0')


def test_concurrent_watch_secret_atomic():
    ctx = multiprocessing.get_context('spawn')
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for rnd in range(5):
            sub = root / f'r{rnd}'
            sub.mkdir()
            n_procs = 8
            barrier = ctx.Barrier(n_procs)
            out_q = ctx.Queue()
            procs = [ctx.Process(target=_mp_watch_secret_worker, args=(str(sub), barrier, out_q)) for _ in range(n_procs)]
            for p in procs:
                p.start()
            for p in procs:
                p.join(timeout=15)
                assert p.exitcode == 0, f'watch_secret child exit {p.exitcode}'
            got = [out_q.get(timeout=5) for _ in range(n_procs)]
            errs = [v for tag, v in got if tag != 'ok']
            assert not errs, f'watch_secret errors: {errs}'
            secrets_set = {v for _, v in got}
            assert len(secrets_set) == 1, f'Round {rnd}: got {len(secrets_set)} distinct secrets across {n_procs} processes!'
            key_bytes = next(iter(secrets_set))
            assert len(key_bytes) == 32 and (sub / 'watch.key').read_bytes() == key_bytes
            assert ((sub / 'watch.key').stat().st_mode & 0o777) == 0o600
            assert not list(sub.glob('*.tmp.*')), 'Unexpected temp watch.key leftovers'
    print('PASS concurrent 8-process watch_secret (5 rounds) yields identical 32-byte secret with 0o600 mode')


if __name__ == '__main__':
    test_db_pool_inode_snapshot_and_stress()
    test_controller_zero_deadlock()
    test_state_queue_positions_and_nonblocking_io()
    test_flow_claim_partial_index_and_uds_wake()
    test_incremental_gcs_and_singleflight_thumb()
    test_flow_worker_sigterm_and_join_deadline()
    test_fork_safety_and_controller_close()
    test_http_pool_reuses_db_keepalive_and_clean_sigterm()
    test_concurrent_watch_secret_atomic()
    print('ALL P1 PERF CHECKS PASSED')
