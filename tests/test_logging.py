"""Spec 006 T8: the app's log lines really reach the output (plan section 5, step 9)."""
import subprocess
import sys

# A new process, set up as uvicorn does it: caplog would lower the level itself, and other
# tests change the logging of this process.
SCRIPT = """
import logging
from uvicorn.config import Config
from app.config import configure_logging

Config("app.main:app")        # applies uvicorn's default logging configuration
{setup}
logging.getLogger("app.ask").info("an app line")
logging.getLogger("uvicorn.error").info("a uvicorn line")
"""


def output_of(setup):
    """Supports spec 006 AC-6.5: what the process writes to stderr after `setup`."""
    result = subprocess.run([sys.executable, "-c", SCRIPT.format(setup=setup)],
                            capture_output=True, text=True, check=True, timeout=60)
    return result.stderr


class TestConfigureLogging:

    def test_info_lines_are_printed_once(self):
        """Spec 006 AC-6.5: under uvicorn, an INFO line of app.* is printed, with its level
        and logger, once even if the setup runs twice, and uvicorn's own lines still are."""
        output = output_of("configure_logging(); configure_logging()")

        assert output.count("INFO: app.ask: an app line") == 1
        assert output.count("a uvicorn line") == 1
