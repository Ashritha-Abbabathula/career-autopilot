"""Make a resume for one mail, with the owner's own builder script, which lives with her private files.

The builder is run as `python build_resume.py --for mail.txt --out resume.pdf` and picks, from texts she has
already approved, what fits that mail. Nothing here writes resume content. If it fails, the caller attaches
the general resume instead.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Optional, Tuple


class Tailor:
    def __init__(self, builder, out_dir, filename: str = "Resume.pdf", python: str = "", run=subprocess.run):
        self.builder, self.out_dir, self.filename = Path(builder), Path(out_dir), filename
        self.python, self._run = python or sys.executable, run

    def make(self, mail: dict) -> Optional[Tuple[Path, str]]:
        """(the PDF, its focus), or None when no tailored resume could be made."""
        if not self.builder.is_file():
            return None
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(str(mail.get("target_id") or mail.get("title", "mail"))).stem)
        folder = self.out_dir / (name or "mail")
        folder.mkdir(parents=True, exist_ok=True)
        text, out = folder / "mail.txt", folder / self.filename
        text.write_text(f"{mail.get('title', '')} {mail.get('subject', '')}\n{mail.get('body', '')}", encoding="utf-8")
        out.unlink(missing_ok=True)
        try:
            done = self._run([self.python, str(self.builder), "--for", str(text.resolve()), "--out", str(out.resolve())],
                             capture_output=True, text=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if done.returncode != 0 or not out.is_file():
            return None
        focus = re.search(r"^focus: (\w+)", done.stdout or "", re.M)
        return out, focus.group(1) if focus else "tailored"
