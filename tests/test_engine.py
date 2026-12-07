import unittest
from wetype_audio_guard import AudioItem, GuardPolicy
try:
    from tray_runtime import GuardEngine
except ImportError:
    GuardEngine = None


class Control:
    def __init__(self, fail=False):
        self.calls = 0
        self.fail = fail
    def SetMute(self, value, context):
        assert (value, context) == (0, None)
        self.calls += 1
        if self.fail:
            raise OSError('private device details must not be logged')


class Audio:
    def __init__(self):
        self.recording = False
        self.muted = False
        self.topology = ('mic', 'speaker')
        self.error = False
        self.extra = False
        self.control = Control()
        self.intentional = Control()
        self.new = Control()
    def snapshot(self):
        if self.error:
            raise OSError('private path')
        items = {'session:app': AudioItem('session:app', 'app.exe (PID 123)', self.muted, self.control),
                 'session:muted': AudioItem('session:muted', 'muted.exe', True, self.intentional)}
        if self.extra:
            items['session:new'] = AudioItem('session:new', 'new.exe', True, self.new)
        return self.recording, items, self.topology


class EngineFixture(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(GuardEngine, 'GuardEngine is not implemented')
        self.engine = GuardEngine()
        self.audio = Audio()
        self.now = 0
    def tick(self):
        self.now += .2
        return self.engine.poll(self.audio, self.now)
    def prime(self):
        self.engine.set_enabled(True)
        for _ in range(3): self.tick()


class EngineTests(EngineFixture):
    def test_default_paused_never_writes(self):
        for _ in range(3): self.tick()
        self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertFalse(self.engine.status()['enabled'])
        self.assertEqual(self.audio.control.calls, 0)
    def test_restores_once_and_preserves_intentional_and_new_mutes(self):
        self.prime()
        self.audio.recording = self.audio.muted = self.audio.extra = True
        self.tick(); self.tick()
        self.assertEqual(self.audio.control.calls, 1)
        self.assertEqual(self.audio.intentional.calls, 0)
        self.assertEqual(self.audio.new.calls, 0)
        self.assertEqual(self.engine.status()['restored'], 1)
    def test_enable_during_recording_waits_for_new_idle_baseline(self):
        self.audio.recording = self.audio.muted = True
        self.engine.set_enabled(True)
        for _ in range(5): self.tick()
        self.assertEqual(self.audio.control.calls, 0)
        self.audio.recording = self.audio.muted = False
        for _ in range(3): self.tick()
        self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 1)
    def test_pause_and_reenable_during_same_capture_does_not_repeat(self):
        self.prime(); self.audio.recording = self.audio.muted = True
        self.tick()
        self.engine.set_enabled(False); self.tick()
        self.engine.set_enabled(True)
        for _ in range(4): self.tick()
        self.assertEqual(self.audio.control.calls, 1)
    def test_error_invalidates_baseline_and_recovers_only_after_idle(self):
        self.prime(); self.audio.error = True
        self.tick()
        self.assertTrue(self.engine.status()['error'])
        self.audio.error = False
        self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 0)
        self.audio.recording = self.audio.muted = False
        for _ in range(3): self.tick()
        self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 1)
    def test_device_change_invalidates_baseline(self):
        self.prime()
        self.audio.topology = ('mic', 'other-speaker')
        self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 0)
    def test_failed_restore_not_retried_and_not_counted(self):
        self.prime(); self.audio.control.fail = True
        self.audio.recording = self.audio.muted = True
        self.tick(); self.tick()
        self.assertEqual(self.audio.control.calls, 1)
        self.assertEqual(self.engine.status()['restored'], 0)
    def test_outside_window_not_restored(self):
        self.prime(); self.audio.recording = True
        self.tick(); self.now += 3; self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 0)
    def test_unrelated_session_change_keeps_existing_baseline(self):
        self.prime(); self.audio.extra = True
        self.tick(); self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 1)
        self.assertEqual(self.audio.new.calls, 0)

    def test_reappearing_session_needs_three_new_idle_polls(self):
        class ChurnAudio(Audio):
            present = True

            def snapshot(self):
                recording, items, topology = super().snapshot()
                if not self.present:
                    del items['session:app']
                return recording, items, topology

        self.audio = ChurnAudio()
        self.prime()
        self.audio.present = False
        self.tick()
        self.audio.present = True
        self.tick()
        self.tick()
        self.audio.recording = self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 0)

    def test_late_mute_is_logged_without_playback_identifiers(self):
        from unittest.mock import patch

        self.prime()
        self.audio.recording = True
        self.tick()
        self.now += 3
        self.audio.muted = True
        with patch('tray_runtime.LOG') as logger:
            self.tick()
            self.tick()
        logger.info.assert_called_once()
        report = logger.info.call_args.args
        self.assertIn('other/outside-window=1', report[2])
        self.assertIn('other/already-muted-before-dictation=1', report[2])
        self.assertNotIn('app.exe', report[2])
        self.assertNotIn('PID', report[2])
        self.assertEqual(self.audio.control.calls, 0)
    def test_two_candidate_restores_without_slow_process_enumeration(self):
        # The validated CLI calls SetMute directly. No process scan belongs
        # in the timing-critical loop, even with multiple affected apps.
        from unittest.mock import patch
        class TwoAppAudio(Audio):
            def __init__(self):
                super().__init__()
                self.second = Control()
            def snapshot(self):
                recording, items, topology = super().snapshot()
                items['session:second'] = AudioItem(
                    'session:second', 'second.exe', self.muted, self.second)
                return recording, items, topology
        self.audio = TwoAppAudio()
        self.prime()
        self.audio.recording = self.audio.muted = True
        with patch('tray_platform.cli_protect_running',
                   side_effect=AssertionError('Unexpected real-time process scan')) as check:
            self.tick()
        self.assertEqual(self.audio.control.calls, 1)
        self.assertEqual(self.audio.second.calls, 1)
        self.assertEqual(self.engine.status()['restored'], 2)
        check.assert_not_called()

    def test_post_restore_readback_reports_repeated_muting(self):
        from unittest.mock import patch
        self.prime()
        self.audio.recording = self.audio.muted = True
        with patch('tray_runtime.LOG') as logger:
            self.tick()
            self.assertEqual(self.audio.control.calls, 1)
            # Deliberately leave the fake app muted to mimic re-muting.
            self.tick()
            reports = [call.args for call in logger.info.call_args_list
                       if call.args and str(call.args[0]).startswith('Restore readback:')]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0][1:], (0, 1, 0, 'ON'))
        self.assertEqual(self.audio.control.calls, 1)

class PrivacyTests(unittest.TestCase):
    def test_error_payload_and_session_label_never_enter_log(self):
        import tempfile
        import logging
        from pathlib import Path
        from tray_platform import configure_logging
        with tempfile.TemporaryDirectory() as directory:
            logger=configure_logging(directory)
            try:
                engine=GuardEngine(); audio=Audio(); engine.set_enabled(True)
                for now in (.2,.4,.6): engine.poll(audio,now)
                audio.recording=audio.muted=True; audio.control.fail=True
                engine.poll(audio,.8)
                audio.error=True; engine.poll(audio,1.0)
                text=Path(directory,'tray.log').read_text(encoding='utf-8')
                self.assertIn('restore failed',text)
                for private in ('private device','private path','PID 123','app.exe'):
                    self.assertNotIn(private,text)
            finally:
                for handler in logger.handlers[:]:
                    handler.close(); logger.removeHandler(handler)


class MeetingMuteTests(EngineFixture):
    def test_recent_untagged_meeting_mute_carries_across_capture_boundary(self):
        self.audio = MeetingAudio()
        self.prime()
        self.audio.muted = True
        self.audio.event = (self.now + .1, True)
        self.tick()  # Capturer is still reported idle and the normal baseline becomes muted.
        self.assertTrue(self.engine.policy.baseline['session:app'])
        self.audio.recording = True
        self.tick()
        self.tick()
        self.assertEqual(self.audio.control.calls, 1)

    def test_tagged_manual_mute_is_preserved_near_capture_start(self):
        self.audio = MeetingAudio()
        self.prime()
        self.audio.muted = True
        self.audio.event = (self.now + .1, False)
        self.tick()
        self.audio.recording = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 0)

    def test_later_untagged_meeting_mute_can_be_restored_inside_normal_window(self):
        self.audio = MeetingAudio()
        self.prime()
        self.audio.recording = True
        for _ in range(4):
            self.tick()
        self.audio.event = (self.now + .1, True)
        self.audio.muted = True
        self.tick()
        self.assertEqual(self.audio.control.calls, 1)

    def test_old_or_missing_event_does_not_authorize_meeting_unmute(self):
        for event in (None, (0.1, True)):
            with self.subTest(event=event):
                self.engine = GuardEngine()
                self.audio = MeetingAudio()
                self.audio.event = event
                self.audio.muted = True
                self.prime()
                self.audio.recording = True
                self.tick()
                self.assertEqual(self.audio.control.calls, 0)


class MeetingAudio(Audio):
    event = None

    def snapshot(self):
        recording, items, topology = super().snapshot()
        item = items['session:app']
        item.label = 'wemeetapp.exe (PID 123)'
        item.mute_event = lambda: self.event
        return recording, items, topology

