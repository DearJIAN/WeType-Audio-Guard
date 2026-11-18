import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid
import winreg

import tray_startup
from wetype_audio_tray import build_menu


class StartupTests(unittest.TestCase):
    def test_toggle_menu_writes_and_removes_only_its_own_entry(self):
        path = r'Software\WeTypeAudioGuardTest-' + uuid.uuid4().hex
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, path)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
            winreg.SetValueEx(key, 'OtherApp', 0, winreg.REG_SZ, 'keep')
        with patch.object(tray_startup, 'RUN_KEY', path):
            controller = type('Controller', (), {'snapshot': lambda self: dict(enabled=False, pending=False, error='', restored=0)})()
            menu = build_menu(controller, lambda *_: None)
            entry = next(item for item in menu.items if item.text == '开机自动启动')
            self.assertFalse(entry.checked)
            entry(None)
            self.assertTrue(entry.checked)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                self.assertEqual(winreg.QueryValueEx(key, tray_startup.VALUE_NAME),
                                 (tray_startup.startup_command(), winreg.REG_SZ))
            entry(None)
            tray_startup.set_startup(False)
            self.assertFalse(entry.checked)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                self.assertEqual(winreg.QueryValueEx(key, 'OtherApp')[0], 'keep')

    def test_frozen_command_quotes_executable_path(self):
        exe = r'C:\Program Files\WeType Audio Guard\WeTypeAudioGuard.exe'
        with patch.object(sys, 'frozen', True, create=True), patch.object(sys, 'executable', exe):
            self.assertEqual(tray_startup.startup_command(), f'"{exe}"')

    def test_source_command_can_start_from_another_directory(self):
        command = tray_startup.startup_command()
        self.assertIn('wetype_audio_tray.py', command)
        # Use the console interpreter to observe the same script's help exit.
        from pathlib import Path
        script = Path(tray_startup.__file__).with_name('wetype_audio_tray.py')
        result = subprocess.run([sys.executable, str(script), '--help'],
                                cwd=script.anchor, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
