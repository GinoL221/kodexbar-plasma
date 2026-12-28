"""Tests for install.sh system dependency preflight checks."""

from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL_SH = ROOT / "install.sh"


def _write_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class InstallShPreflightTest(unittest.TestCase):
    """Verify QtQuick.LocalStorage preflight handling in install.sh."""

    def _prepare_stub_env(self, root_dir: Path, qml_dirs: str) -> tuple[Path, dict[str, str]]:
        fake_home = root_dir / "home"
        fake_bin = root_dir / "bin"
        fake_home.mkdir()
        fake_bin.mkdir()

        _write_executable(
            fake_bin / "kpackagetool6",
            "#!/bin/sh\nmkdir -p \"$HOME/.local/share/plasma/plasmoids/org.kde.plasma.kodexbar.plasma\"\nexit 0\n",
        )
        _write_executable(fake_bin / "python3", "#!/bin/sh\nexit 0\n")
        _write_executable(fake_bin / "codexbar", "#!/bin/sh\nexit 0\n")

        env = os.environ.copy()
        env["HOME"] = str(fake_home)
        env["PATH"] = f"{fake_bin}:/usr/bin:/bin"
        env["KODEXBAR_QT6_QML_DIRS"] = qml_dirs
        return fake_home, env

    def test_missing_qtquick_localstorage_fails_with_install_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            empty_qml = tmp_path / "qml-empty"
            empty_qml.mkdir()
            fake_home, env = self._prepare_stub_env(tmp_path, str(empty_qml))

            proc = subprocess.run(
                ["sh", str(INSTALL_SH)],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertNotEqual(proc.returncode, 0)
            self.assertIn("QtQuick.LocalStorage", proc.stderr)
            self.assertIn("qml6-module-qtquick-localstorage", proc.stderr)
            self.assertEqual(list(fake_home.iterdir()), [])

    def test_present_qtquick_localstorage_passes_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            qml_dir = tmp_path / "qml"
            mod_dir = qml_dir / "QtQuick" / "LocalStorage"
            mod_dir.mkdir(parents=True)
            (mod_dir / "qmldir").write_text("module QtQuick.LocalStorage\n", encoding="utf-8")
            fake_home, env = self._prepare_stub_env(tmp_path, str(qml_dir))

            proc = subprocess.run(
                ["sh", str(INSTALL_SH)],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("QtQuick.LocalStorage (Qt 6) encontrado", proc.stdout)
            self.assertTrue((fake_home / ".local" / "bin" / "codexbar-nan").is_file())

    def test_installs_cost_sync_script_and_units_without_enabling_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            qml_dir = tmp_path / "qml"
            mod_dir = qml_dir / "QtQuick" / "LocalStorage"
            mod_dir.mkdir(parents=True)
            (mod_dir / "qmldir").write_text("module QtQuick.LocalStorage\n", encoding="utf-8")
            fake_home, env = self._prepare_stub_env(tmp_path, str(qml_dir))
            systemctl_calls = tmp_path / "systemctl.txt"
            _write_executable(
                tmp_path / "bin" / "systemctl",
                f'#!/bin/sh\necho "$@" >> "{systemctl_calls}"\nexit 0\n',
            )

            proc = subprocess.run(
                ["sh", str(INSTALL_SH)],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            script = fake_home / ".local" / "bin" / "kodexbar-cost-sync"
            self.assertTrue(script.is_file())
            self.assertTrue(os.access(script, os.X_OK))
            units = fake_home / ".config" / "systemd" / "user"
            for name in ("kodexbar-cost-sync.service", "kodexbar-cost-sync.timer"):
                self.assertEqual(
                    (units / name).read_text(encoding="utf-8"),
                    (ROOT / "deploy" / "cost-sync" / name).read_text(encoding="utf-8"),
                )
            timer = (units / "kodexbar-cost-sync.timer").read_text(encoding="utf-8").splitlines()
            self.assertIn("OnCalendar=*:0/15", timer)
            self.assertIn("RandomizedDelaySec=60", timer)
            self.assertIn("Persistent=true", timer)
            self.assertFalse(any(line.startswith(("OnBootSec=", "OnUnitActiveSec=")) for line in timer))
            calls = systemctl_calls.read_text().splitlines() if systemctl_calls.exists() else []
            self.assertEqual([call for call in calls if "enable" in call or "start" in call], [])
            self.assertIn("systemctl --user enable --now kodexbar-cost-sync.timer", proc.stdout)

    def test_creates_local_bin_before_installing_cost_sync(self) -> None:
        lines = INSTALL_SH.read_text(encoding="utf-8").splitlines()
        install = next(i for i, line in enumerate(lines) if "install -m 755" in line and "kodexbar-cost-sync" in line)
        self.assertTrue(
            any('mkdir -p "$HOME/.local/bin"' in line for line in lines[install - 3 : install]),
            "mkdir -p \"$HOME/.local/bin\" must directly precede the cost-sync install",
        )


if __name__ == "__main__":
    unittest.main()
