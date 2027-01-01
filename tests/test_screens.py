"""The popup on the screen of the tray icon, at that screen's scaling; the tray icon after a loss."""
import ctypes
import types
import unittest
from unittest.mock import patch

import screens
import widget
import sandbox  # noqa: F401
from test_dashboard import WidgetLayout as _Layout


def look(top):
    """Size options, fonts and packing of every widget under `top`."""
    out, stack = [], [top]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        out.append(({k: str(w.cget(k)) for k in ('font', 'padx', 'width', 'height', 'wraplength') if k in w.keys()},
                    str(w.pack_info()['padx']) if w.winfo_manager() == 'pack' else ''))
    return out


class ScaleTests(_Layout):
    def on(self, work, scale):
        return patch.object(screens, 'area', return_value=(work, scale))

    def show(self):
        a = self.app
        with patch.object(a, '_rescan'):
            a._show()
        a._pop.update()
        self.addCleanup(setattr, a, '_visible', False)

    def test_opens_in_the_corner_of_the_clicked_screen(self):
        a = self.app
        a._clicked = (-900, 1070)
        with self.on((-1920, 0, 0, 1032), 1) as area:
            self.show()
        area.assert_called_once_with((-900, 1070))
        self.assertIsNone(a._clicked)
        self.assertEqual((a._pop.winfo_x() + a._W, a._pop.winfo_y() + a._H), (0, 1032))

    def test_grows_with_the_screen_and_comes_back_exactly(self):
        a = self.app
        a._prebuild()
        before, size = look(a._outer), (a._W, a._H)
        a._pop.update()
        for scale in (1.25, 1.5, 2):
            with self.on((0, 0, 3840, 2100), scale):
                self.show()
            self.assertEqual(a._W, round(widget.popup_width(a._cols) * scale))
            self.assertTrue(scale * .96 < a._H / size[1] < scale * 1.12)     # Segoe UI's lines grow a little faster
        self.assertEqual(a._logo_photo.width(), 56)
        with self.on((0, 0, 1920, 1032), 1):
            self.show()
        self.assertEqual((a._W, a._H), size)
        after = look(a._outer)
        self.assertEqual([p for _o, p in after], [p for _o, p in before])
        for (new, _p), (old, _q) in zip(after, before):
            self.assertEqual({k: v for k, v in new.items() if k != 'font'}, {k: v for k, v in old.items() if k != 'font'})

    def test_everything_fits_at_every_scale(self):
        a = self.app
        big = patch.object(a, '_work_area', return_value=(0, 0, 3840, 2100))     # a small screen never gets the big scales
        big.start()
        self.addCleanup(big.stop)
        for n in (0, 2, 4, 5):
            for i, key in enumerate(widget.SERVICES):
                a.S['services'][key]['enabled'] = i < n
            for style in widget.STYLES:
                a.S['style'] = style
                a._apply_style()
                a._relayout()
                for scale in (.8, 1, 1.25, 1.5, 1.75, 2, 2.5, 3):
                    a._set_scale(scale)
                    a._fit_height()
                    with self.subTest(n=n, style=style, scale=scale):
                        a._pop.update_idletasks()
                        self.assertLessEqual(a._panel.winfo_reqwidth(), a._W - 62 * scale)
                        self.assertLessEqual(a._panel.winfo_reqheight() + widget.screens.px(50, scale), a._H)
                        head = a._settings_btn.master.master
                        self.assertLessEqual(sum(w.winfo_reqwidth() + 8 * scale for w in head.pack_slaves()), a._W)
                        self.assertLessEqual(a._outer.winfo_reqwidth(), a._W)

    def test_a_popup_built_at_a_scale_equals_a_rescaled_one(self):
        a = self.app
        a._set_scale(1.5)
        moved = look(a._outer)
        a._relayout()
        self.assertEqual(look(a._outer), moved)

    def test_shrinks_where_it_would_not_fit(self):
        a = self.app
        with self.on((0, 0, 1280, 680), 1.5):
            self.show()
        self.assertLessEqual(a._W, 1280)
        self.assertLessEqual(a._H, 690)

    def test_the_settings_fit_on_a_small_screen_with_a_big_scale(self):
        a = self.app
        for i, key in enumerate(widget.SERVICES):
            a.S['services'][key]['enabled'] = i < 2
        for style in widget.STYLES:
            a.S['style'] = style
            a._apply_style()
            a._relayout()
            with self.subTest(style=style), self.on((0, 0, 1280, 720), 3):
                self.show()
                self.assertLessEqual(a._H, 720)
                self.assertLessEqual(a._panel.winfo_reqheight() + widget.screens.px(50, a._scale), a._H)
            a._hide()

    def test_dialogs_stay_on_the_popups_screen(self):
        a = self.app
        with self.on((-1920, 0, 0, 1032), 1.25):
            self.show()
            with patch.object(widget, 'reveal'):
                a._open_config('claude')
            a._cfg_dlg.update_idletasks()
            x = int(a._cfg_dlg.geometry().split('+', 1)[1].split('+')[0])
            a._cfg_dlg.destroy()
            self.assertTrue(-1920 <= x < 0, x)
            with patch.object(a, '_reveal'):
                a._office.details()
            x = int(a._office.dialog.geometry().split('+', 1)[1].split('+')[0])
            a._office.close()
            self.assertTrue(-1920 <= x < 0, x)

    def test_without_an_answer_from_windows_the_main_screen_counts(self):
        a = self.app
        with patch.object(screens, 'area', return_value=None):
            self.show()
        self.assertEqual(a._pop.winfo_x() + a._W, a._root.winfo_screenwidth())


for _name in [n for n in dir(_Layout) if n.startswith('test')]:      # only the set-up is shared
    setattr(ScaleTests, _name, None)
del _Layout


class TrayTests(unittest.TestCase):
    def test_a_lost_icon_is_added_once(self):
        from pystray._util import win32
        shown = []
        icon = types.SimpleNamespace(_hwnd=1, visible=True, title='ClaWus', _show=lambda: shown.append(1))
        for there, times in ((1, 0), (0, 1)):
            with patch.object(win32, 'Shell_NotifyIcon', return_value=there):
                self.assertEqual(screens.keep_icon(icon), not there)
            self.assertEqual(len(shown), times)
        icon.visible = False
        self.assertFalse(screens.keep_icon(icon))

    def test_main_screen(self):
        (left, top, right, bottom), scale = screens.area()
        self.assertGreater(right - left, 600)
        self.assertGreater(bottom - top, 400)
        self.assertGreaterEqual(scale, 1)


if __name__ == '__main__':
    unittest.main()
