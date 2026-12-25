import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QT_QUICK_CONTROLS_STYLE', 'org.kde.desktop')
# settings and the login entry go to a temporary folder, never the real ones
_config = tempfile.TemporaryDirectory()
os.environ['XDG_CONFIG_HOME'] = _config.name
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tumbleweed_updater as t  # noqa: E402
from PyQt6.QtCore import Qt, QTimer, QUrl  # noqa: E402
from PyQt6.QtQml import QQmlApplicationEngine  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

REPO = {'alias': 'packman', 'name': 'Packman', 'url': 'https://ftp.fau.de/packman/suse/openSUSE_Tumbleweed/',
        'priority': 90, 'enabled': True, 'autorefresh': True, 'gpgcheck': True}


class RepositoryChecks(unittest.TestCase):
    def test_problem(self):
        self.assertEqual(t.repo_problem('', 'x', 'https://a/', []), 'Give the repository a name.')
        self.assertIn('alias', t.repo_problem('X', 'bad alias', 'https://a/', []))
        self.assertIn('already exists', t.repo_problem('X', 'packman', 'https://a/', [REPO]))
        self.assertIn('https://', t.repo_problem('X', 'x', 'file:///tmp', []))
        self.assertEqual(t.repo_problem('X', 'x', 'https://example.org/repo/', [REPO]), '')

    def test_already_added(self):
        preset = {'match': '/packman/suse/'}
        self.assertEqual(t.already_added(preset, '', [REPO]), REPO)
        self.assertEqual(t.already_added(None, 'https://FTP.fau.de/packman/suse/openSUSE_Tumbleweed', [REPO]), REPO)
        self.assertIsNone(t.already_added(None, 'https://example.org/', [REPO]))

    def test_changes(self):
        self.assertEqual(t.repo_changes(REPO, 'Packman', 90, True, True), [])
        self.assertEqual(t.repo_changes(REPO, ' Codecs ', 70, False, False),
                         ['--disable', '--no-refresh', '--priority', '70', '--name', 'Codecs'])


class TvNoticeChecks(unittest.TestCase):
    def test_in_bigscreen(self):
        self.assertTrue(t.in_bigscreen({'PLASMA_DEFAULT_SHELL': 'org.kde.plasma.bigscreen'}))
        self.assertTrue(t.in_bigscreen({'DESKTOP_SESSION': 'plasma-bigscreen-wayland'}))
        self.assertFalse(t.in_bigscreen({'DESKTOP_SESSION': 'plasma', 'PLASMA_DEFAULT_SHELL': 'org.kde.plasma.desktop'}))
        self.assertFalse(t.in_bigscreen({}))

    def test_text(self):
        self.assertEqual(t.updates_text(1, 0), '1 system update')
        self.assertEqual(t.updates_text(12, 2), '12 system updates and 2 app updates')
        self.assertEqual(t.updates_text(0, 1), '1 app update')

    def test_due(self):
        now = 1_000_000.0
        never = {'time': 0, 'system': 0, 'flatpak': 0}
        self.assertFalse(t.tv_notice_due(0, 0, never, now))
        self.assertTrue(t.tv_notice_due(3, 0, never, now))
        shown = {'time': now - 3600, 'system': 3, 'flatpak': 1}
        self.assertFalse(t.tv_notice_due(3, 1, shown, now))         # the same, an hour later
        self.assertTrue(t.tv_notice_due(4, 1, shown, now))          # more
        self.assertTrue(t.tv_notice_due(3, 2, shown, now))
        self.assertTrue(t.tv_notice_due(3, 1, dict(shown, time=now - 25 * 3600), now))   # a day later

    def test_bigscreen_hold(self):
        with tempfile.TemporaryDirectory() as user, tempfile.TemporaryDirectory() as system:
            self.assertTrue(t.bigscreen_keeps_screen_on([user, system]))        # Bigscreen's default
            Path(system, 'plasmabigscreenrc').write_text('[General]\npmInhibitionEnabled=false\n')
            self.assertFalse(t.bigscreen_keeps_screen_on([user, system]))
            Path(user, 'plasmabigscreenrc').write_text('[General]\nnavigationSoundEnabled=true\npmInhibitionEnabled=true\n')
            self.assertTrue(t.bigscreen_keeps_screen_on([user, system]))        # the user's file wins
        shell = ['org.kde.plasmashell', 'Plasma Bigscreen has enabled system-wide inhibition']
        player = ['Plank Stream', 'Playing a video']
        self.assertEqual(t.app_inhibitions([shell]), [])
        self.assertEqual(t.app_inhibitions([shell, player]), [player])

    def test_window_loads(self):
        self.app = QApplication.instance() or QApplication([])
        engine = QQmlApplicationEngine()
        engine.load(QUrl.fromLocalFile(str(t.qml_file('TvNotice.qml'))))
        self.assertTrue(engine.rootObjects())
        window = engine.rootObjects()[0]
        window.setProperty('message', '3 system updates are ready.')
        t.QMetaObject.invokeMethod(window, 'present')
        self.assertTrue(window.isVisible())


class TvUpdateTests(unittest.TestCase):
    """The Update Now page with tests/fake_tv.sh standing in for zypper, flatpak and pkexec."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test'])

    def run_page(self, system='ok', press=None, wait=4000):
        os.environ['CHAMELEON_TV_FAKE'] = str(Path(__file__).with_name('fake_tv.sh'))
        os.environ['FAKE_SYSTEM'] = system
        tv = t.TvUpdate()
        states = []
        tv.changed.connect(lambda: states.append(tv.state))
        loop = t.QEventLoop()

        def step():
            if tv.state == 'ready' and 'pressed' not in states:
                states.append('pressed')
                tv.updateNow()
            elif tv.state not in ('checking', 'updating', 'ready') and not tv.process:
                loop.quit()
        tv.changed.connect(lambda: QTimer.singleShot(0, step))
        QTimer.singleShot(wait, loop.quit)
        tv.check()
        loop.exec()
        os.environ.pop('CHAMELEON_TV_FAKE')
        return tv, states

    def test_progress_lines(self):
        self.assertEqual(t.zypper_progress('(12/15) Installing: libfoo-1.2-3.x86_64 ....[done]'),
                         ('Installing', 12, 15, 'libfoo-1.2-3.x86_64'))
        self.assertEqual(t.zypper_progress('Retrieving: bar-2.x86_64 (Main Repository) (3/15), 1.2 MiB')[:3],
                         ('Retrieving', 3, 15))
        self.assertIsNone(t.zypper_progress('Checking for file conflicts: ....[done]'))
        self.assertAlmostEqual(t.progress_fraction('Retrieving', 15, 15), 1 / 3)
        self.assertAlmostEqual(t.progress_fraction('Installing', 15, 15), 1.0)

    def test_outcomes(self):
        for system, state in (('ok', 'done'), ('reboot', 'restart'), ('space', 'space'), ('license', 'licenses'),
                              ('conflict', 'problem'), ('cancel', 'ready')):
            tv, states = self.run_page(system)
            self.assertIn('updating', states, system)
            self.assertEqual(tv.state, state, system)
        self.assertIn('5.4 GB', self.run_page('space')[0].message)

    def test_remote(self):
        os.environ['CHAMELEON_TV_FAKE'] = str(Path(__file__).with_name('fake_tv.sh'))
        pressed = []

        class Remote(t.TvUpdate):
            @t.pyqtSlot()
            def updateNow(self):
                pressed.append('update')

            @t.pyqtSlot()
            def close(self):                                # "Not now"
                pressed.append('close')

        tv = Remote()
        engine = QQmlApplicationEngine()
        engine.setInitialProperties({'backend': tv})
        engine.load(QUrl.fromLocalFile(str(t.qml_file('TvUpdate.qml'))))
        self.assertTrue(engine.rootObjects())
        window = engine.rootObjects()[0]
        window.show()
        tv._show('ready', 'Updates are ready')
        from PyQt6.QtTest import QTest
        loop = t.QEventLoop()
        QTimer.singleShot(300, loop.quit)
        loop.exec()
        QTest.keyClick(window, Qt.Key.Key_Return)          # the first button has the focus: Update now
        QTest.keyClick(window, Qt.Key.Key_Right)
        QTest.keyClick(window, Qt.Key.Key_Return)          # Not now
        os.environ.pop('CHAMELEON_TV_FAKE')
        self.assertEqual(pressed, ['update', 'close'])


class UpdaterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(['test'])

    def setUp(self):
        self.updater = t.Updater()

    def test_ask_answered_and_cancelled(self):
        u = self.updater
        asked = []

        def reply(question):
            asked.append(question)
            key = 'go' if len(asked) == 1 else ''
            QTimer.singleShot(0, lambda: u.answer(question['id'], key, 'typed', 1))
        u.askRequested.connect(reply)
        answer = u.ask('Title', 'Text', [('go', 'Go')], field='x',
                       choices=[{'title': 'A', 'text': ''}, {'title': 'B', 'text': ''}])
        self.assertEqual(answer, {'button': 'go', 'text': 'typed', 'choice': 1})
        self.assertEqual(asked[0]['buttons'][0], {'key': 'go', 'label': 'Go', 'primary': True, 'destructive': False})
        self.assertEqual(asked[0]['choice'], 1)        # the last choice (cancel) is picked at first
        self.assertTrue(asked[0]['field'])
        self.assertIsNone(u.ask('Title', 'Text', [('go', 'Go')]))
        self.assertEqual(u.asks, {})

    def test_solution_choice(self):
        u = self.updater
        problem = {'problem': 'nothing provides libfoo', 'solutions': [('1', 'do not install bar'), ('2', 'break bar')]}
        u.askRequested.connect(lambda q: QTimer.singleShot(0, lambda: u.answer(q['id'], 'ok', '', 1)))
        self.assertEqual(u.choose_solution(problem, waiting=True), ('2', 'break bar'))

    def test_output(self):
        u = self.updater
        appended, replaced = [], []
        u.outputAppended.connect(appended.append)
        u.outputReplaced.connect(replaced.append)
        u._clear()
        u._append('\x1b[1mbold\x1b[0m line\r\n')
        self.assertEqual(u.output_text, 'bold line\n')
        self.assertEqual(appended, ['bold line\n'])
        u._clear()
        self.assertEqual((u.output_text, replaced[-1]), ('', ''))

    def test_finish_check_texts(self):
        u = self.updater
        with mock.patch.object(t, 'flatpak_wanted', return_value=True):
            u.system_count, u.flatpak_count = 12, 0
            u._show_update_state(12, False)
            u._finish_check()
            self.assertEqual(u.updatesText, 'System: 12 · Flatpak: up to date')
            self.assertEqual(u.installText, 'Install Updates (12)')
            self.assertEqual(u.flatpakText, 'Flatpak Apps Up to Date')
            self.assertFalse(u.canUpdateFlatpak)
        u._show_update_state(0, False)
        self.assertFalse(u.canInstall or u.updates_available)

    def test_licenses_in_command(self):
        u = self.updater
        u.licenses = True
        self.assertTrue(u.upgrade_command().endswith('--auto-agree-with-licenses'))

    def test_bigscreen_hold(self):
        with tempfile.TemporaryDirectory() as user, tempfile.TemporaryDirectory() as system:
            self.assertTrue(t.bigscreen_keeps_screen_on([user, system]))        # Bigscreen's default
            Path(system, 'plasmabigscreenrc').write_text('[General]\npmInhibitionEnabled=false\n')
            self.assertFalse(t.bigscreen_keeps_screen_on([user, system]))
            Path(user, 'plasmabigscreenrc').write_text('[General]\nnavigationSoundEnabled=true\npmInhibitionEnabled=true\n')
            self.assertTrue(t.bigscreen_keeps_screen_on([user, system]))        # the user's file wins
        shell = ['org.kde.plasmashell', 'Plasma Bigscreen has enabled system-wide inhibition']
        player = ['Plank Stream', 'Playing a video']
        self.assertEqual(t.app_inhibitions([shell]), [])
        self.assertEqual(t.app_inhibitions([shell, player]), [player])

    def test_window_loads(self):
        self.app = QApplication.instance() or QApplication([])
        engine = QQmlApplicationEngine()
        engine.setInitialProperties({'backend': self.updater})
        engine.load(QUrl.fromLocalFile(str(t.qml_file())))
        if not engine.rootObjects():
            self.skipTest('Kirigami or Kirigami Addons is not installed')
        window = engine.rootObjects()[0]
        self.assertTrue(window.property('title').startswith('Chameleon Updater'))
        self.updater._append('hello\n')
        details = window.findChild(__import__('PyQt6.QtCore').QtCore.QObject, 'details')
        self.assertIn('hello', details.property('text'))


if __name__ == '__main__':
    unittest.main()
