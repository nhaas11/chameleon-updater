"""The update installer and the helper's password-free job (no root needed: paths are temporary)."""
import importlib.machinery
import importlib.util
import os
import pwd
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]


def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(HERE / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


helper = load("chameleon-updater-helper")
installer = load("chameleon-updater-install")


class InstallerArguments(unittest.TestCase):
    def test_allowed(self):
        self.assertEqual(installer.update_arguments([], "dup"), ["--check", "--", "--non-interactive", "dup"])
        self.assertEqual(installer.update_arguments(["--licenses", "--auto-free"], "update"),
                         ["--check", "--auto-free", "--", "--non-interactive", "update", "--auto-agree-with-licenses"])
        self.assertEqual(installer.update_arguments(["--no-check"], "dup"), ["--no-check", "--", "--non-interactive", "dup"])

    def test_refused(self):
        for options in (["--from", "x"], ["dup"], ["--licenses", "--licenses"], ["--auto-free", "--no-check"],
                        ["--allow-vendor-change"], ["-y; rm"]):
            self.assertIsNone(installer.update_arguments(options, "dup"), options)
        self.assertIsNone(installer.update_arguments([], None))

    def test_helper_accepts_them(self):
        # what the installer passes must pass the helper's own checks (it refuses with exit code 2)
        with mock.patch.object(helper, "say"), mock.patch.object(helper.os, "execv") as execv:
            self.assertNotEqual(helper.cmd_update(["--no-check", "--", "--non-interactive", "dup",
                                                   "--auto-agree-with-licenses"]), 2)
            execv.assert_called_once()

    def test_subcommand(self):
        with tempfile.TemporaryDirectory() as folder:
            release = Path(folder, "os-release")
            for text, expected in (('NAME="openSUSE Tumbleweed-Slowroll"\nID="opensuse-slowroll"\n', "dup"),
                                   ('NAME="openSUSE Tumbleweed"\nID="opensuse-tumbleweed"\n', "dup"),
                                   ('NAME="openSUSE Leap"\nID="opensuse-leap"\n', "update"),
                                   ('NAME="openSUSE MicroOS"\nID="opensuse-microos"\nID_LIKE="opensuse-tumbleweed"\n', None),
                                   ('NAME="Fedora"\n', None)):
                release.write_text(text)
                self.assertEqual(installer.zypper_subcommand(str(release)), expected, text)

    def test_needs_root(self):
        if os.geteuid() != 0:
            self.assertEqual(installer.main(["system"]), 1)


class PasswordFree(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.rules = os.path.join(self.folder.name, "rules.d", "49-chameleon-updater.rules")
        self.state = os.path.join(self.folder.name, "lib", "password-free-users")
        self.me = pwd.getpwuid(os.getuid()).pw_name

    def tearDown(self):
        self.folder.cleanup()

    def run_job(self, args, uid=None):
        environ = {} if uid is False else {"PKEXEC_UID": str(os.getuid() if uid is None else uid)}
        with mock.patch.dict(os.environ, environ, clear=False), mock.patch.object(helper, "say"):
            if uid is False:
                os.environ.pop("PKEXEC_UID", None)
            return helper.cmd_password_free(args, self.rules, self.state)

    def test_on_off(self):
        self.assertEqual(self.run_job(["on"]), 0)
        rule = Path(self.rules).read_text()
        self.assertIn('action.id == "tech.gumshoe.chameleon-updater.install"', rule)
        self.assertIn("subject.local && subject.active", rule)
        self.assertIn(f'["{self.me}"].indexOf(subject.user)', rule)
        self.assertEqual(helper.password_free_users(self.state), [self.me])
        self.assertEqual(oct(os.stat(self.rules).st_mode & 0o777), "0o644")
        self.assertEqual(self.run_job(["on"]), 0)           # twice: still one entry
        self.assertEqual(helper.password_free_users(self.state), [self.me])
        self.assertEqual(self.run_job(["off"]), 0)
        self.assertFalse(os.path.exists(self.rules) or os.path.exists(self.state))

    def test_other_users_kept(self):
        os.makedirs(os.path.dirname(self.state))
        Path(self.state).write_text("tv\n")
        self.run_job(["on"])
        self.assertEqual(helper.password_free_users(self.state), ["tv", self.me])
        self.run_job(["off"])
        self.assertEqual(helper.password_free_users(self.state), ["tv"])
        self.assertIn('["tv"]', Path(self.rules).read_text())

    def test_refused(self):
        self.assertEqual(self.run_job(["on", "someone"]), 2)    # never a name from the command line
        self.assertEqual(self.run_job(["maybe"]), 2)
        self.assertEqual(self.run_job(["on"], uid=False), 2)    # not through pkexec
        self.assertEqual(self.run_job(["on"], uid=0), 2)        # root needs no rule
        self.assertFalse(os.path.exists(self.rules))


if __name__ == "__main__":
    unittest.main()
