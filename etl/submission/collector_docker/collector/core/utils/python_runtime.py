"""Use console Python with redirected handles for hidden workers' child processes."""
from pathlib import Path
import sys


def child_python():
    executable = Path(sys.executable)
    return str(executable.with_name('python.exe')) if executable.name.lower() == 'pythonw.exe' else sys.executable
