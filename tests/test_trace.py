"""A stop leaves a trace: errors that nothing caught, crashes, ordinary ends, and logs that stay small."""
import ctypes
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import sandbox  # noqa: F401
import collectors
import pystray
import widget
from PIL import Image


def log():
    path = widget.HERE / 'clawus-debug.log'
    return path.read_text(encoding='utf-8') if path.exists() else ''


class Logs(unittest.TestCase):
    def setUp(self):
        for name in ('clawus-debug.log', 'clawus-fault.log'):
            (widget.HERE / name).unlink(missing_ok=True)


class Stops(Logs):
    """Each in a program of its own that ends the way ClaWus would."""

    def run_main(self, app):
        """(debug log, fault log) after widget.main() ran with `app` as the body of App."""
        code = f"""
import sys
sys.path.insert(0, {sys.path[0]!r})
import widget
import faulthandler, threading
from pathlib import Path
class App:
    ended = 'quit'
    def __init__(self, single):
        {app}
widget.App, widget.claim_single = App, lambda: 0
widget.HERE = Path({str(widget.HERE)!r})
widget.collectors.__file__ = str(widget.HERE / 'collectors.py')
widget.main()
"""
        subprocess.run([sys.executable, '-X', 'utf8', '-c', code], timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return log(), (widget.HERE / 'clawus-fault.log').read_text(encoding='utf-8')

    def test_a_normal_end_is_one_start_and_one_exit_line(self):
        said, fault = self.run_main('pass')
        lines = [line.split(' ', 1)[1] for line in said.splitlines()]
        self.assertEqual(lines, [f'start: ClaWus {collectors.VERSION}, source', 'exit: quit'])
        self.assertEqual(len(fault.splitlines()), 1)

    def test_an_error_leaves_its_type_and_place_but_not_its_text(self):
        said, _ = self.run_main("open('C:/Users/someone/secret')")
        self.assertRegex(said, r'main: \w+Error at <string>:\d+ < widget\.py:\d+')
        self.assertNotIn('secret', said)
        self.assertNotIn('exit:', said)

    def test_an_error_in_a_thread_leaves_a_trace(self):
        said, _ = self.run_main('t = threading.Thread(target=lambda: 1 / 0); t.start(); t.join()')
        self.assertRegex(said, r'thread: ZeroDivisionError at <string>:\d+')
        self.assertIn('exit: quit', said)

    def test_a_crash_is_in_the_fault_file(self):
        said, fault = self.run_main('faulthandler._sigsegv()')
        self.assertIn('start: ClaWus', fault)
        self.assertRegex(fault, 'access violation|Segmentation fault')
        self.assertNotIn('exit:', said)


class Ends(Logs):
    def test_every_way_out_has_its_reason(self):
        app = widget.App.__new__(widget.App)
        app._icon, app._root = mock.Mock(), mock.Mock()
        self.assertEqual(app.ended, 'window closed')
        app._do_quit()
        self.assertEqual(app.ended, 'quit')
        app._do_quit('update')
        self.assertEqual(app.ended, 'update')
        app._root.destroy.assert_called()

    def test_an_update_ends_as_an_update(self):
        app = widget.App.__new__(widget.App)
        app._root, app._update, app._show_update = mock.Mock(), {'version': '9.9.9'}, mock.Mock()
        with mock.patch.object(widget.updater, 'installed_here', return_value=True), \
                mock.patch.object(widget.updater, 'download'), mock.patch.object(widget.updater, 'start'):
            app._do_update()
            for _ in range(100):
                if app._root.after.called:
                    break
                time.sleep(.02)
        app._root.after.assert_called_once_with(0, app._do_quit, 'update')

    def test_a_second_start_leaves_no_line(self):
        with mock.patch.object(widget, 'claim_single', return_value=None), mock.patch.object(widget, 'App') as app, \
                mock.patch.object(widget.screens, 'per_monitor'), \
                mock.patch.object(sys, 'excepthook'), mock.patch.object(threading, 'excepthook'):
            widget.main()
        app.assert_not_called()
        self.assertEqual(log(), '')

    @unittest.skipUnless(sys.platform == 'win32', 'the messages of Windows')
    def test_the_end_of_the_windows_session_is_allowed_and_logged(self):
        app = widget.App.__new__(widget.App)
        icon = pystray.Icon('clawus-test', Image.new('RGB', (16, 16)), 'test')
        app._watch_session(icon)
        icon.run_detached(setup=lambda _icon: None)          # without a visible icon
        self.addCleanup(icon.stop)
        send = ctypes.WinDLL('user32').SendMessageW
        send.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        for _ in range(100):
            if icon._hwnd in icon._HWND_TO_ICON:
                break
            time.sleep(.02)
        with mock.patch.object(threading, 'excepthook'):
            self.assertEqual(send(icon._hwnd, 0x11, None, None), 1)
            send(icon._hwnd, 0x16, None, None)                      # called off
            self.assertEqual((log(), app.ended), ('', 'window closed'))
            send(icon._hwnd, 0x16, 1, None)
        self.assertIsNone(app.ended)
        self.assertEqual(log().count('exit: Windows ends the session'), 1)


class Size(Logs):
    def test_the_log_keeps_its_newest_lines_under_the_limit(self):
        path = widget.HERE / 'clawus-debug.log'
        path.write_bytes(b'old\r\n' * collectors.LOG_MAX)            # from a version without a limit
        with mock.patch.object(collectors, 'LOG_MAX', 4000):
            for n in range(300):
                collectors._dbg(f'line {n}')
                self.assertLessEqual(path.stat().st_size, 4000)
        lines = log().splitlines()
        numbers = [int(line.split()[-1]) for line in lines]
        self.assertEqual(numbers, list(range(numbers[0], 300)))
        self.assertGreater(len(numbers), 30)

    def test_a_log_that_cannot_be_cut_still_gets_the_line(self):
        with mock.patch.object(collectors, 'LOG_MAX', 10), mock.patch.object(collectors, 'shorten', side_effect=OSError):
            collectors._dbg('first line')
            collectors._dbg('exit: test')
        self.assertIn('first line', log())
        self.assertIn('exit: test', log())

    def test_two_processes_write_without_losing_or_tearing_a_line(self):
        code = (f'import sys; sys.path.insert(0, {sys.path[0]!r}); import collectors\n'
                f'collectors.__file__ = {str(widget.HERE / "collectors.py")!r}; collectors.LOG_MAX = 7000\n'
                "for n in range(150): collectors._dbg(f'{sys.argv[1]} {n:04}')")
        both = [subprocess.Popen([sys.executable, '-X', 'utf8', '-c', code, name]) for name in 'ab']
        self.assertEqual([p.wait(60) for p in both], [0, 0])
        lines = log().splitlines()
        self.assertLessEqual((widget.HERE / 'clawus-debug.log').stat().st_size, 7000)
        for name in 'ab':
            seen = [int(line.split()[2]) for line in lines if line.split()[1] == name]
            self.assertEqual(seen, list(range(150 - len(seen), 150)))
        self.assertTrue(all(len(line.split()) == 3 for line in lines))

    @unittest.skipUnless(os.name == 'nt', 'Windows only')
    def test_a_line_waits_for_a_writer_that_is_slow(self):
        with open(widget.HERE / 'clawus-debug.log', 'a+b') as f:
            self.assertTrue(collectors._hold(f))
            late = threading.Thread(target=collectors._dbg, args=('late',))
            late.start()
            time.sleep(.5)
            self.assertEqual(log(), '')
        late.join(5)
        self.assertIn('late', log())

    def test_the_fault_file_is_cut_while_it_is_open(self):
        with open(widget.HERE / 'clawus-fault.log', 'a+b', buffering=0) as f, mock.patch.object(widget, '_fault', f):
            f.write(b'frame\n' * widget.FAULT_MAX)
            widget.trim_fault()
            f.write(b'newest\n')
            f.seek(0)
            text = f.read()
        self.assertLessEqual(len(text), widget.FAULT_MAX)
        self.assertTrue(text.endswith(b'frame\nnewest\n'))

    def test_the_counting_process_has_no_trace(self):
        done = subprocess.run([sys.executable, '-X', 'utf8', '-c', f"""
import sys
sys.path.insert(0, {sys.path[0]!r})
import collectors, token_usage, runpy
from pathlib import Path
collectors.__file__ = {str(widget.HERE / 'collectors.py')!r}
collectors.HOME = Path({str(widget.HERE)!r})
token_usage.work = lambda *a: 0
sys.argv = ['widget.py', '--count-tokens', 'x.db']
runpy.run_path({str(Path(widget.__file__))!r}, run_name='__main__')
"""], timeout=60)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(log(), '')
        self.assertFalse((widget.HERE / 'clawus-fault.log').exists())


if __name__ == '__main__':
    unittest.main()
