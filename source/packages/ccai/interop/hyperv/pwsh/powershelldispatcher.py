"""
    .. module:: powershelldispatcher
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`PowershellDispatcher` which
                   builds a cmdlet invocation, dispatches it through an
                   :class:`ICommandRunner`, and parses the JSON output.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import os
import re

from typing import Any, Dict, List, Sequence

from ccai.interfaces.icommandrunner import ICommandRunner, RunResult

from ccai.interop.hyperv.aspectshyperv import AspectsRunner
from ccai.interop.hyperv.exceptions.hypervcmdleterror import (
    HypervCmdletError
)
from ccai.interop.hyperv.pwsh.pwshjsonparser import (
    parse_json_output, parse_json_records
)
from ccai.interop.hyperv.pwsh.pwshscriptbuilder import PwshScriptBuilder


#: The leading ``pwsh`` arguments every dispatched command is run with.
PWSH_ARGV_PREFIX = ["pwsh", "-NoProfile", "-NonInteractive", "-Command"]

#: Replacement text for redacted values in error messages.
REDACTED_TEXT = "<redacted>"

# A run of base64-alphabet characters long enough to be a fragment of a
# redacted value (PowerShell may wrap the echoed script text in stderr).
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/=]{24,}")


class PowershellDispatcher:
    """
        Builds and dispatches PowerShell cmdlet invocations.

        The dispatcher is the single seam between the typed API-group code
        and the injected :class:`ICommandRunner`.  It renders the argv,
        passes the elevation aspect through, reclassifies non-zero exits
        into :class:`HypervCmdletError`, and parses ``ConvertTo-Json``
        stdout into typed records.
    """

    def __init__(self, *, runner: ICommandRunner) -> None:
        """
            Initialise a PowershellDispatcher.

            :param runner: The ICommandRunner used to execute cmdlets.
        """
        self._runner: ICommandRunner = runner
        return

    def dispatch_record(self, *, builder: PwshScriptBuilder,
                        aspects: AspectsRunner) -> Any:
        """
            Dispatch a cmdlet and return its parsed JSON object.

            :param builder: A configured PwshScriptBuilder.
            :param aspects: AspectsRunner controlling behaviour.

            :returns: A dict, list, scalar, or ``None``.
            :raises: HypervCmdletError
        """
        command_line = builder.render()
        run_result = self._run(builder=builder, aspects=aspects)
        rtnval = parse_json_output(stdout=run_result.stdout,
                                   command_line=command_line)
        return rtnval

    def dispatch_records(self, *, builder: PwshScriptBuilder,
                         aspects: AspectsRunner) -> List[Dict[str, Any]]:
        """
            Dispatch a cmdlet and return a list of parsed JSON records.

            :param builder: A configured PwshScriptBuilder.
            :param aspects: AspectsRunner controlling behaviour.

            :returns: A list of dict records (possibly empty).
            :raises: HypervCmdletError
        """
        command_line = builder.render()
        run_result = self._run(builder=builder, aspects=aspects)
        rtnval = parse_json_records(stdout=run_result.stdout,
                                    command_line=command_line)
        return rtnval

    def dispatch_void(self, *, builder: PwshScriptBuilder,
                      aspects: AspectsRunner) -> None:
        """
            Dispatch a cmdlet with no useful object output.

            :param builder: A configured PwshScriptBuilder.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: HypervCmdletError
        """
        self._run(builder=builder, aspects=aspects)
        return

    def dispatch_script(self, *, script: str, display: str,
                        aspects: AspectsRunner,
                        redact: Sequence[str] = ()) -> RunResult:
        """
            Dispatch a composed PowerShell script (several statements) and
            return the RunResult.

            Used by the file-transfer helpers, whose scripts carry content
            that must not reach an error message: ``display`` is the
            redacted rendering reported as the command line, and every
            ``redact`` value (and any fragment of one) is removed from the
            stderr quoted in a :class:`HypervCmdletError`.

            :param script: The PowerShell script text passed to
                ``pwsh -Command``.
            :param display: The redacted script text used in errors.
            :param aspects: AspectsRunner controlling behaviour.
            :param redact: Values that must not appear in error text.

            :returns: The RunResult (exit code 0).
            :raises: HypervCmdletError
        """
        argv = list(PWSH_ARGV_PREFIX)
        argv.append(script)
        rtnval = self._run_argv(argv=argv, command_line=display,
                                aspects=aspects, redact=redact)
        return rtnval

    def _run(self, *, builder: PwshScriptBuilder,
             aspects: AspectsRunner) -> RunResult:
        """
            Execute the rendered cmdlet through the runner and check the
            exit code.

            :param builder: A configured PwshScriptBuilder.
            :param aspects: AspectsRunner controlling behaviour.

            :returns: The RunResult.
            :raises: HypervCmdletError
        """
        argv = builder.render_argv()
        command_line = builder.render()
        rtnval = self._run_argv(argv=argv, command_line=command_line,
                                aspects=aspects)
        return rtnval

    def _run_argv(self, *, argv: List[str], command_line: str,
                  aspects: AspectsRunner,
                  redact: Sequence[str] = ()) -> RunResult:
        """
            Execute an argv through the runner and check the exit code.

            :param argv: The ``pwsh`` argument vector.
            :param command_line: The command text reported in errors.
            :param aspects: AspectsRunner controlling behaviour.
            :param redact: Values removed from the stderr quoted in errors.

            :returns: The RunResult.
            :raises: HypervCmdletError
        """
        run_result = self._runner.run(
            argv,
            elevated=aspects.elevated,
            timeout=aspects.connection_timeout,
        )

        if run_result.timed_out is True:
            err_msg_lines = ["Hyper-V cmdlet timed out."]
            err_msg_lines.append("COMMAND: {}".format(command_line))
            err_msg_lines.append("TIMEOUT: {}".format(
                aspects.connection_timeout
            ))
            err_msg = os.linesep.join(err_msg_lines)
            raise HypervCmdletError(err_msg, command_line=command_line,
                                    exit_code=run_result.exit_code,
                                    stderr=scrub_text(
                                        text=run_result.stderr,
                                        redact=redact))

        if run_result.exit_code is not None and run_result.exit_code != 0:
            err_msg_lines = ["Hyper-V cmdlet exited non-zero."]
            err_msg_lines.append("COMMAND: {}".format(command_line))
            err_msg_lines.append("EXIT-CODE: {}".format(
                run_result.exit_code
            ))
            stderr = scrub_text(text=run_result.stderr, redact=redact)
            err_msg_lines.append("STDERR:")
            err_msg_lines.append("    {}".format(stderr.strip()))
            err_msg = os.linesep.join(err_msg_lines)
            raise HypervCmdletError(err_msg, command_line=command_line,
                                    exit_code=run_result.exit_code,
                                    stderr=stderr)

        rtnval = run_result
        return rtnval


def scrub_text(*, text: str, redact: Sequence[str]) -> str:
    """
        Remove redacted values from text quoted in an error.

        Each value is replaced wherever it occurs whole; a run of 24 or more
        base64-alphabet characters that is part of a value (a wrapped
        fragment) is replaced too.  Text is returned unchanged when there
        is nothing to redact.

        :param text: The text to scrub (``None`` is treated as empty).
        :param redact: The values that must not appear.

        :returns: The scrubbed text.
    """
    values = [value for value in redact if value]
    scrubbed = text if text is not None else ""
    if len(values) == 0:
        rtnval = scrubbed
        return rtnval

    for value in values:
        scrubbed = scrubbed.replace(value, REDACTED_TEXT)

    def _fragment(match: "re.Match[str]") -> str:
        run = match.group(0)
        for value in values:
            if run in value:
                rtnval = REDACTED_TEXT
                return rtnval
        rtnval = run
        return rtnval

    rtnval = _BASE64_RUN.sub(_fragment, scrubbed)
    return rtnval


__all__ = ["PWSH_ARGV_PREFIX", "PowershellDispatcher", "REDACTED_TEXT",
           "scrub_text"]
