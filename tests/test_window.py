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
from PyQt6.QtCore import QTimer, QUrl  # noqa: E402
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

    def test_window_loads(self):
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
