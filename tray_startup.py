"""Manage the current user's opt-in Windows logon entry."""
from pathlib import Path
import subprocess
import sys
import winreg

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
VALUE_NAME = 'WeTypeAudioGuard'


def startup_command():
    executable = Path(sys.executable).resolve()
    args = [str(executable)]
    if not getattr(sys, 'frozen', False):
        windowless = executable.with_name('pythonw.exe')
        if windowless.is_file():
            args[0] = str(windowless)
        args.append(str(Path(__file__).resolve().with_name('wetype_audio_tray.py')))
    command = subprocess.list2cmdline(args)
    if len(command.encode('utf-16-le')) // 2 > 260:
        raise ValueError('Windows logon command exceeds the Run key length limit')
    return command


def startup_enabled():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return bool(winreg.QueryValueEx(key, VALUE_NAME)[0])
    except FileNotFoundError:
        return False


def set_startup(enabled):
    if enabled:
        command = startup_command()
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, VALUE_NAME, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, VALUE_NAME)
        except FileNotFoundError:
            pass
