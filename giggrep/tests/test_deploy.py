from __future__ import annotations

import os
import stat
import subprocess
import tempfile
from pathlib import Path

from django.conf import settings
from django.test import SimpleTestCase


class EntrypointScriptTests(SimpleTestCase):
    def _run_entrypoint_with_stubs(self, extra_env: dict[str, str] | None = None) -> list[str]:
        entrypoint = Path(settings.BASE_DIR) / "deploy" / "entrypoint.sh"
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            log_file = tmp_path / "calls.log"
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()

            for cmd in ("python", "gunicorn"):
                stub = bin_dir / cmd
                stub.write_text(
                    f'#!/usr/bin/env sh\nprintf "%s\\n" "{cmd} $*" >> "{log_file}"\n',
                    encoding="utf-8",
                )
                stub.chmod(stub.stat().st_mode | stat.S_IXUSR)

            env = {
                "PATH": f"{bin_dir}:{os.environ.get('PATH', '/usr/bin:/bin')}",
            }
            if extra_env:
                env.update(extra_env)

            result = subprocess.run(  # noqa: S603
                ["/bin/sh", str(entrypoint)],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)
            return log_file.read_text(encoding="utf-8").splitlines()

    def test_entrypoint_defaults_gunicorn_bind(self):
        calls = self._run_entrypoint_with_stubs()
        self.assertEqual(
            calls,
            [
                "python manage.py migrate --noinput",
                "python manage.py load_seed",
                "gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120",
            ],
        )

    def test_entrypoint_empty_gunicorn_bind_falls_back_to_default(self):
        calls = self._run_entrypoint_with_stubs({"GUNICORN_BIND": ""})
        self.assertEqual(
            calls[-1],
            "gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120",
        )

    def test_entrypoint_respects_custom_gunicorn_bind(self):
        calls = self._run_entrypoint_with_stubs({"GUNICORN_BIND": "127.0.0.1:9094"})
        self.assertEqual(
            calls[-1],
            "gunicorn config.wsgi:application --bind 127.0.0.1:9094 --workers 2 --timeout 120",
        )

    def test_env_example_documents_gunicorn_bind(self):
        env_example = (Path(settings.BASE_DIR) / "deploy" / ".env.example").read_text(
            encoding="utf-8"
        )
        self.assertIn("GUNICORN_BIND=0.0.0.0:8000", env_example)
