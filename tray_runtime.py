"""Tray-only guard orchestration. The validated CLI is imported, never modified."""
from __future__ import annotations

import contextlib
from collections import Counter
import gc
import io
import logging
import multiprocessing as mp
import sys
import threading
import time
from tray_platform import awake_time
from wetype_audio_guard import GuardPolicy, WindowsAudio

LOG = logging.getLogger('wetype_audio_guard.tray')
LOG.addHandler(logging.NullHandler())
MEETING_MUTE_LOOKBACK = .32
EMPTY_EVENT_CONTEXT = '{00000000-0000-0000-0000-000000000000}'


def _is_meeting(item):
    return item.label.casefold().startswith('wemeetapp.exe (')


class GuardEngine:
    """Value state only; all methods run on the owning audio thread."""
    def __init__(self):
        self.enabled = False
        self.recording = None
        self.restored = 0
        self.error = ''
        self.policy = GuardPolicy(per_session_baseline=True)
        self.topology = None
        self._reported_playback = None
        self._meeting_unmuted = {}
        # Expensive CLI process inspection belongs to the supervisor at enable-time,
        # never to the latency-sensitive audio restoration loop.
        self._last_error = None
        self._last_error_time = 0.0
        self._last_slow_snapshot_warning = 0.0
        self._pending_readback = set()

    def reset(self):
        self.policy = GuardPolicy(per_session_baseline=True)
        self.topology = None
        self._reported_playback = None
        self._meeting_unmuted.clear()
        self._pending_readback.clear()

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        self.recording = None
        self.error = ''
        self.reset()
        LOG.info('Protection %s', 'enabled' if enabled else 'paused')

    def fault(self, code):
        self.reset()
        self.recording = None
        self.error = code
        now = time.monotonic()
        if code != self._last_error or now - self._last_error_time >= 30:
            LOG.warning('Audio error: %s', code)
            self._last_error, self._last_error_time = code, now

    def status(self):
        return dict(enabled=self.enabled, recording=self.recording,
                    restored=self.restored, error=self.error,
                    ready=bool(self.policy.baseline))

    def _meeting_skip_reason(self, item, now):
        event = item.mute_event() if item.mute_event else None
        if event is None:
            return 'mute-event-unavailable'
        changed, untagged = event
        if not untagged:
            return 'tagged-mute-preserved'
        if not 0 <= now - changed <= MEETING_MUTE_LOOKBACK:
            return 'mute-event-too-old'
        if (self.policy.baseline[item.key] is False and
                self.policy.active_since <= changed):
            return None
        unmuted = self._meeting_unmuted.get(item.key)
        if unmuted is None or not 0 <= changed - unmuted <= MEETING_MUTE_LOOKBACK:
            return 'no-recent-unmuted-state'
        return None

    def _log_playback_state(self, items, candidates, now):
        """Report changed counts, with no session identities or extra audio calls."""
        selected = {item.key for item in candidates}
        counts = Counter()
        for key, item in items.items():
            if key.startswith('endpoint:'):
                group = 'output'
            elif _is_meeting(item):
                group = 'meeting'
            else:
                group = 'other'
            if not item.muted:
                reason = 'unmuted'
            elif key in selected:
                reason = 'selected'
            elif key not in self.policy.baseline:
                reason = 'no-baseline'
            elif key in self.policy.attempted:
                reason = 'still-or-again-muted'
            elif group == 'meeting' and (skip := self._meeting_skip_reason(item, now)):
                reason = skip
            elif self.policy.baseline[key]:
                reason = 'already-muted-before-dictation'
            else:
                reason = 'outside-window'
            counts[group, reason] += 1
        if counts != self._reported_playback:
            self._reported_playback = counts
            summary = ', '.join(f'{group}/{reason}={count}'
                                for (group, reason), count in sorted(counts.items()))
            LOG.info('Dictation playback at %.2fs: %s', now - self.policy.active_since,
                     summary or 'no playback sessions')

    def poll(self, audio, now, allowed=lambda: True):
        try:
            scan_started = time.monotonic()
            recording, items, topology = audio.snapshot()
            scan_seconds = time.monotonic() - scan_started
            if (scan_seconds >= 1.0 and
                    scan_started - self._last_slow_snapshot_warning >= 15.0):
                # Deliberately omit process names, device IDs and raw exceptions.
                LOG.warning('Slow Windows audio snapshot: %.2fs', scan_seconds)
                self._last_slow_snapshot_warning = scan_started
            if not allowed():
                return self.status()
            # Confirm the outcome on the next existing snapshot, without
            # calling Windows audio APIs again on the critical restore path.
            if self._pending_readback:
                pending = self._pending_readback
                still_muted = sum(k in items and items[k].muted for k in pending)
                now_unmuted = sum(k in items and not items[k].muted for k in pending)
                missing = len(pending) - still_muted - now_unmuted
                LOG.info('Restore readback: unmuted=%d muted=%d missing=%d recording=%s',
                         now_unmuted, still_muted, missing, 'ON' if recording else 'OFF')
                self._pending_readback = set()
            if recording != self.recording:
                LOG.info('WeType recording %s', 'ON' if recording else 'OFF')
            self.recording = recording
            if not self.enabled:
                self.reset()
                return self.status()
            if self.topology != topology:
                self.reset()
                self.topology = topology
            now += scan_seconds
            for key in self._meeting_unmuted.keys() - items.keys():
                del self._meeting_unmuted[key]

            def mute_allowed(item, baseline_muted):
                if _is_meeting(item):
                    return self._meeting_skip_reason(item, now) is None
                return not baseline_muted

            candidates = self.policy.tick(recording, items, now, mute_allowed=mute_allowed)
            # Keep a failed write visible until idle / a deliberate toggle.
            if not recording:
                self.error = ''
                self._reported_playback = None
                for key, item in items.items():
                    if _is_meeting(item) and not item.muted and self.policy.baseline.get(key) is False:
                        self._meeting_unmuted[key] = now
            for item in candidates:
                if not allowed():
                    break
                if _is_meeting(item) and self._meeting_skip_reason(item, now):
                    continue
                # No psutil/process enumeration here: it was observed taking
                # ~2 seconds per candidate on a real Windows desktop.
                # The supervisor checks for incompatible CLI protection before
                # accepting an explicit enable request.
                try:
                    restore_started = time.monotonic()
                    item.controller.SetMute(0, None)
                    restore_seconds = time.monotonic() - restore_started
                    if restore_seconds >= 1.0:
                        LOG.warning('Slow audio mute restore call: %.2fs', restore_seconds)
                    self.restored += 1
                    self._pending_readback.add(item.key)
                    age = (time.monotonic() - self.policy.active_since
                           if self.policy.active_since is not None else 0.0)
                    # No labels: these may contain paths, device IDs and PIDs.
                    LOG.info('Playback mute restored; total=%d, delay_since_detect=%.2fs',
                             self.restored, age)
                except Exception:
                    self.error = 'restore-failed'
                    LOG.warning('Playback restore failed; no retry this recording')
            if recording:
                self._log_playback_state(items, candidates, now)
            return self.status()
        except Exception:
            self.fault('snapshot-failed')
            return self.status()


class ComAudio:
    """Own the backend and balance explicit COM initialization on one thread."""
    def __init__(self, *, multithreaded=False):
        from comtypes import CoInitialize, CoUninitialize
        self.owner = threading.get_ident()
        self._uninitialize = CoUninitialize
        self.backend = None
        self.initialized = False
        if multithreaded:
            from comtypes import COINIT_MULTITHREADED, CoInitializeEx
            CoInitializeEx(COINIT_MULTITHREADED)
        else:
            CoInitialize()
        self.initialized = True
        try:
            self.backend = StrictWindowsAudio()
        except Exception:
            self.close()
            raise

    def snapshot(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError('COM owner thread mismatch')
        return self.backend.snapshot()

    def close(self):
        if threading.get_ident() != self.owner:
            raise RuntimeError('COM owner thread mismatch')
        close = getattr(self.backend, 'close', None)
        if close is not None:
            close()
        self.backend = None
        gc.collect()
        if self.initialized:
            self._uninitialize()
            self.initialized = False


class _CompleteSession:
    """Require a playback volume interface instead of silently dropping it."""
    def __init__(self, session):
        self._session = session

    def __getattr__(self, name):
        return getattr(self._session, name)

    @property
    def SimpleAudioVolume(self):
        volume = self._session.SimpleAudioVolume
        if volume is None:
            raise RuntimeError('Missing playback volume interface')
        return volume


class StrictWindowsAudio(WindowsAudio):
    """Convert the CLI's partial-enumeration warnings into fail-closed snapshots."""
    def __init__(self):
        super().__init__()
        self._meeting_watches = {}

    def _observe_session(self, session, item):
        if not _is_meeting(item):
            return
        if item.key not in self._meeting_watches:
            from pycaw.callbacks import AudioSessionEvents

            class MuteEvents(AudioSessionEvents):
                def __init__(self, muted):
                    super().__init__()
                    self.muted = muted
                    self.last_event = None

                def on_simple_volume_changed(self, new_volume, new_mute, event_context):
                    if bool(new_mute) != self.muted:
                        self.muted = bool(new_mute)
                        untagged = not event_context or str(event_context.contents) == EMPTY_EVENT_CONTEXT
                        self.last_event = (time.monotonic(), untagged) if self.muted else None

            watch = MuteEvents(item.muted)
            try:
                session.register_notification(watch)
            except Exception:
                return
            self._meeting_watches[item.key] = (session, watch)
        watch = self._meeting_watches[item.key][1]
        item.mute_event = lambda: watch.last_event

    def _discard_watches(self, keys):
        for key in keys:
            session, _ = self._meeting_watches.pop(key)
            with contextlib.suppress(Exception):
                session.unregister_notification()

    def playback(self):
        items = super().playback(self._observe_session)
        self._discard_watches(self._meeting_watches.keys() - items.keys())
        return items

    def close(self):
        self._discard_watches(list(self._meeting_watches))

    def _sessions(self, dev):
        obj = dev.Activate(self._mgr_type._iid_, self._clsctx, None)
        manager = obj.QueryInterface(self._mgr_type)
        sessions = manager.GetSessionEnumerator()
        for index in range(sessions.GetCount()):
            control = sessions.GetSession(index)
            if control is None:
                raise RuntimeError('Incomplete session enumeration')
            sc2 = control.QueryInterface(self._sc_type)
            if sc2 is None:
                raise RuntimeError('Incomplete session control')
            yield _CompleteSession(self._audio_session(sc2)), index

    def _devices(self, flow):
        for device in super()._devices(flow):
            self._seen[flow].append(str(device.GetId()))
            yield device

    def snapshot(self):
        self._seen = {0: [], 1: []}
        warnings = io.StringIO()
        # Redirect only inside the isolated audio process, never the tray UI.
        with contextlib.redirect_stderr(warnings):
            recording = False
            for device in self._devices(1):
                for session, _ in self._sessions(device):
                    if int(session.State) == 1:
                        name = self._process_name(session.ProcessId)
                        if name.startswith('pid:'):
                            raise RuntimeError('Capture process cannot be inspected')
                        if name.casefold() == 'wetype_update.exe':
                            recording = True
            items = self.playback()
        capture = tuple(sorted(self._seen[1]))
        render = tuple(sorted(self._seen[0]))
        if warnings.getvalue() or not capture or not render:
            raise RuntimeError('Incomplete audio snapshot')
        return recording, items, (render, capture)


def _audio_child(connection, factory, interval, log_dir):
    """Spawn target: this process's main thread is the sole COM/audio owner."""
    from tray_platform import configure_logging
    if log_dir:
        configure_logging(log_dir, role='audio')
    engine = GuardEngine()
    audio = None
    revision = 0
    def release():
        nonlocal audio
        if audio is not None:
            close = getattr(audio, 'close', None)
            if close:
                close()
            audio = None
        gc.collect()
    try:
        while True:
            # Commands are serialized on this same audio thread.
            while connection.poll():
                command, revision, enabled = connection.recv()
                if command == 'stop':
                    return
                release()
                engine.set_enabled(enabled)
            if engine.enabled:
                try:
                    if audio is None:
                        if factory is None:
                            # comtypes uses this only for its first import in the
                            # isolated worker. An MTA receives COM callbacks while
                            # the owner thread is waiting on the supervisor pipe.
                            sys.coinit_flags = 0
                            audio = ComAudio(multithreaded=True)
                        else:
                            audio = factory()
                    engine.poll(audio, time.monotonic(), allowed=lambda: not connection.poll())
                    if engine.error in ('snapshot-failed', 'cli-conflict'):
                        release()
                except Exception:
                    release()
                    engine.fault('audio-init-failed')
            connection.send((revision, engine.status()))
            connection.poll(interval)
    except (EOFError, BrokenPipeError, OSError):
        pass
    finally:
        release()
        connection.close()
        LOG.info('Audio worker stopped')
        logging.shutdown()


class TrayController:
    """One supervisor thread, one contained audio process, non-blocking UI commands."""
    def __init__(self, factory=None, interval=.2, timeout=12.0, log_dir=None,
                 conflict_check=None):
        from tray_platform import cli_protect_running
        self.factory, self.interval, self.timeout, self.log_dir = factory, interval, timeout, log_dir
        self.conflict_check = conflict_check or cli_protect_running
        self._lock = threading.Lock()
        self._closing = threading.Event()
        self._thread = None
        self._process = None
        self._revision = 0
        self._desired_enabled = False
        self._state = dict(enabled=False, recording=None, restored=0, error='',
                           ready=False, pending=False)
        self._stopped = False
        self._failed = threading.Event()
        self.on_update = None
        self._last_published = None

    def start(self):
        with self._lock:
            if self._thread is not None:
                return
            if self._stopped:
                raise RuntimeError('Controller already closed')
            self._thread = threading.Thread(target=self._supervise, name='WeTypeTraySupervisor')
            self._thread.start()

    def snapshot(self):
        with self._lock:
            return dict(self._state)

    def set_enabled(self, enabled):
        # Process inspection must not run in the UI callback; worker rechecks.
        with self._lock:
            if self._closing.is_set() or self._failed.is_set():
                return
            self._revision += 1
            self._desired_enabled = bool(enabled)
            self._state.update(enabled=self._desired_enabled, pending=True,
                               ready=False, recording=None)
        LOG.info('Protection %s requested', 'enable' if enabled else 'pause')

    def _notify_if_changed(self):
        """Deliver only changed snapshots; avoid continuous idle PostMessage calls."""
        callback = self.on_update
        if callback is None:
            return
        state = self.snapshot()
        if state == self._last_published:
            return
        try:
            callback(state)
        except Exception:
            LOG.warning('Tray status refresh failed')
        else:
            self._last_published = state

    @staticmethod
    def _reap(process):
        if process is None:
            return
        if process.is_alive():
            process.terminate()
        process.join(1)
        if process.is_alive():
            process.kill()
            process.join()
        process.close()

    def _run_worker(self, context):
        process = None
        with self._lock:
            restored_before = self._state['restored']
        connection, child = context.Pipe()
        with connection, child:
            try:
                process = context.Process(target=_audio_child,
                    args=(child, self.factory, self.interval, self.log_dir),
                    name='WeTypeAudioWorker')
                process.start()
                child.close()
                self._process = process
                last_reply = awake_time()
                sent_revision = 0
                while not self._closing.is_set():
                    with self._lock:
                        revision, enabled = self._revision, self._desired_enabled
                    if revision != sent_revision:
                        blocked = enabled and self.conflict_check()
                        with self._lock:
                            if revision != self._revision or self._closing.is_set():
                                continue
                            if blocked:
                                self._desired_enabled = False
                                self._state.update(enabled=False, error='cli-conflict')
                            connection.send(('set', revision, enabled and not blocked))
                        sent_revision = revision
                    while connection.poll():
                        revision, state = connection.recv()
                        last_reply = awake_time()
                        with self._lock:
                            if revision == self._revision:
                                if self._state['error'] == 'cli-conflict' and not state['enabled']:
                                    state['error'] = 'cli-conflict'
                                if self._state['error'] == 'worker-recovering':
                                    LOG.info('Audio worker recovered')
                                state['restored'] += restored_before
                                self._state.update(state, pending=False)
                    if not process.is_alive():
                        raise RuntimeError(f'Audio worker exited with code {process.exitcode}')
                    elapsed = awake_time() - last_reply
                    if elapsed > self.timeout:
                        raise TimeoutError(f'Audio worker heartbeat late: {elapsed:.2f}s')
                    self._notify_if_changed()
                    self._closing.wait(.03)
            finally:
                if process is not None and process.pid is not None:
                    if self._closing.is_set():
                        with contextlib.suppress(OSError, EOFError):
                            connection.send(('stop', 0, False))
                            process.join(self.timeout)
                    self._process = None
                    self._reap(process)

    def _supervise(self):
        context = mp.get_context('spawn')
        retry_delay = .5
        try:
            if self.conflict_check():
                with self._lock:
                    self._state['error'] = 'cli-conflict'
                LOG.warning('CLI protection conflict or process inspection unavailable')
            while not self._closing.is_set():
                started = awake_time()
                try:
                    self._run_worker(context)
                except (OSError, EOFError, RuntimeError) as exc:
                    if self._closing.is_set():
                        break
                    if awake_time() - started >= 30:
                        retry_delay = .5
                    reason = str(exc) if isinstance(exc, TimeoutError) else type(exc).__name__
                    LOG.warning('Audio worker unavailable (%s); retrying in %.1fs',
                                reason, retry_delay)
                else:
                    break
                with self._lock:
                    self._state.update(pending=True, ready=False, recording=None,
                                       error='worker-recovering')
                self._notify_if_changed()
                self._closing.wait(retry_delay)
                retry_delay = min(retry_delay * 2, 8)
        except Exception:
            self._failed.set()
            with self._lock:
                self._state.update(pending=True, ready=False,
                                   recording=None, error='worker-stopped')
            LOG.error('Audio worker supervisor stopped; restart tray to retry')
        finally:
            with self._lock:
                self._state.update(enabled=False, pending=False, ready=False, recording=None)
            self._notify_if_changed()

    def close(self):
        self._closing.set()
        if self._thread:
            self._thread.join()
        self._stopped = True
        LOG.info('Tray controller stopped')
