"""
    .. module:: hostgroup
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`HostGroup` API group for
                   querying Hyper-V host capability information and
                   writing and deleting files on the host.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import json
import os

from ccai.interop.hyperv.aspectshyperv import (
    AspectsRunner, DEFAULT_HYPERV_ASPECTS
)
from ccai.interop.hyperv.exceptions.hypervcmdleterror import (
    HypervCmdletError
)
from ccai.interop.hyperv.model.hypervhostinfo import HypervHostInfo
from ccai.interop.hyperv.pwsh.powershelldispatcher import (
    PowershellDispatcher
)
from ccai.interop.hyperv.pwsh.pwshfilewriter import (
    PwshFileWriter, compose_script, require_bytes, require_fits,
    require_windows_absolute_path
)
from ccai.interop.hyperv.pwsh.pwshquote import pwsh_quote
from ccai.interop.hyperv.pwsh.pwshscriptbuilder import PwshScriptBuilder


#: Exit code of the delete script when the path names a directory;
#: ``delete_file`` removes files only and leaves the directory in place.
EXIT_PATH_IS_DIRECTORY = 5


class HostGroup:
    """
        API group covering Hyper-V host capability information and host
        file writes and deletes.
    """

    def __init__(self, *, dispatcher: PowershellDispatcher) -> None:
        """
            Initialise a HostGroup.

            :param dispatcher: The PowershellDispatcher used for cmdlets.
        """
        self._dispatcher: PowershellDispatcher = dispatcher
        self._writer: PwshFileWriter = PwshFileWriter(dispatcher=dispatcher)
        return

    def host_info(self, *,
                  aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                  ) -> HypervHostInfo:
        """
            Query the Hyper-V host with ``Get-VMHost``.

            :param aspects: AspectsRunner controlling behaviour.

            :returns: A HypervHostInfo record.
            :raises: HypervCmdletError
        """
        builder = PwshScriptBuilder(cmdlet="Get-VMHost")
        record = self._dispatcher.dispatch_record(builder=builder,
                                                  aspects=aspects)
        if record is None or not isinstance(record, dict):
            raise HypervCmdletError(
                "Get-VMHost returned no host record.",
                command_line=builder.render()
            )

        rtnval = HypervHostInfo.from_json(record)
        return rtnval

    def write_file(self, *, path: str, content: bytes,
                   aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                   ) -> None:
        """
            Write bytes to a file on the Hyper-V host (for example a
            locally built NoCloud ``cidata`` ISO).

            The content is written to ``<path>.ccai-partial``; its size
            and SHA-256 are checked on the host before it is renamed over
            ``path``, so ``path`` holds either the complete content or what
            it held before.  The parent directory is created when absent;
            an existing file is replaced.  A failed write removes the
            partial file.  The content never appears in an error message.

            When the runner declares ``private_stdin``
            (``runner_capabilities(runner)``), the content goes on the
            script's standard input in one dispatch: raw bytes when the
            runner also declares ``binary_stdin``, base64 text otherwise.
            It then never appears on a command line.

            Otherwise (the fallback, unchanged from 1.4.0) the content goes
            base64-encoded inside the PowerShell commands, in chunks that
            keep every command line within the transport's limit (see
            :class:`PwshFileWriter`).  With a remote SSH runner a chunk can
            then briefly appear in the host's process list, and a runner
            that logs its argv logs the chunks.

            Every dispatch uses ``aspects.connection_timeout`` (on the
            stdin path the whole content goes in one dispatch).  No step is
            retried (a write is not idempotent); calling ``write_file``
            again rewrites the file from the start.

            :param path: The absolute Windows path of the file on the host
                (``C:\\...`` or ``\\\\server\\share\\...``).
            :param content: The bytes to write.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: SemanticError for a non-bytes content or a path that is
                not absolute or cannot be sent; HypervCmdletError when a
                step fails on the host.
        """
        what = "HostGroup.write_file"
        require_windows_absolute_path(path=path, name="path", what=what)
        data = require_bytes(content=content, what=what)
        self._writer.write(target_path=path, content=data, what=what,
                           aspects=aspects)
        return

    def delete_file(self, *, path: str,
                    aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                    ) -> bool:
        """
            Delete a file on the Hyper-V host (for example a ``cidata`` ISO
            written with :meth:`write_file`).

            The file is removed with ``Remove-Item -LiteralPath <path>
            -Force`` (no wildcard expansion; read-only and hidden files are
            removed too).  A missing file is not an error: the call returns
            ``False`` and changes nothing.  A directory is refused (it is
            left in place and a HypervCmdletError with ``exit_code``
            :data:`EXIT_PATH_IS_DIRECTORY` is raised).  Any other failure
            on the host (access denied, file in use) is raised.

            The script is one dispatch using ``aspects.connection_timeout``;
            it is not retried here, but calling ``delete_file`` again is
            safe (a second call returns ``False``).

            :param path: The absolute Windows path of the file on the host
                (``C:\\...`` or ``\\\\server\\share\\...``).
            :param aspects: AspectsRunner controlling behaviour.

            :returns: True when the file existed and was removed, False when
                there was no file at ``path``.
            :raises: SemanticError for a path that is not absolute or cannot
                be sent; HypervCmdletError when ``path`` is a directory or
                the delete fails on the host.
        """
        what = "HostGroup.delete_file"
        require_windows_absolute_path(path=path, name="path", what=what)
        script = self._delete_script(path=path)
        require_fits(script=script, what=what)

        run_result = self._dispatcher.dispatch_script(script=script,
                                                      display=script,
                                                      aspects=aspects)
        rtnval = self._parse_existed(stdout=run_result.stdout,
                                     command_line=script)
        return rtnval

    @staticmethod
    def _delete_script(*, path: str) -> str:
        """
            Render the script that removes a file and prints
            ``{"existed": true|false}``.

            ``Get-Item`` raising ``ItemNotFoundException`` means there is
            nothing to delete; any other error (access denied, unreachable
            share) is reported.  Exits :data:`EXIT_PATH_IS_DIRECTORY`
            without removing anything when the path is a directory.

            :param path: The file path on the host.

            :returns: The script text.
        """
        quoted = pwsh_quote(value=path)
        rtnval = compose_script(body=[
            "$p = {}".format(quoted),
            "try { $i = Get-Item -LiteralPath $p -Force } "
            "catch [Management.Automation.ItemNotFoundException] "
            "{ $i = $null }",
            "if ($null -eq $i) { $e = $false } "
            "elseif ($i.PSIsContainer) { [Console]::Error.WriteLine("
            "'The path is a directory; delete_file removes files only.'); "
            "exit " + str(EXIT_PATH_IS_DIRECTORY) + " } "
            "else { Remove-Item -LiteralPath $p -Force; $e = $true }",
            "ConvertTo-Json -Compress -InputObject @{ existed = $e }",
        ])
        return rtnval

    @staticmethod
    def _parse_existed(*, stdout: str, command_line: str) -> bool:
        """
            Parse the delete script's ``{"existed": ...}`` output.

            :param stdout: The delete script's standard output.
            :param command_line: The delete script, for errors.

            :returns: The ``existed`` flag.
            :raises: HypervCmdletError
        """
        existed = None
        # The record is the script's last output line.
        lines = [line for line in (stdout or "").splitlines()
                 if len(line.strip()) > 0]
        last_line = lines[-1].strip() if len(lines) > 0 else ""
        try:
            record = json.loads(last_line)
        except ValueError:
            record = None
        if isinstance(record, dict):
            existed = record.get("existed", None)
        if not isinstance(existed, bool):
            err_msg_lines = [
                "The host delete script did not print its JSON record."
            ]
            err_msg_lines.append("STDOUT (first 512 chars):")
            err_msg_lines.append("    {}".format((stdout or "")[:512]))
            err_msg = os.linesep.join(err_msg_lines)
            raise HypervCmdletError(err_msg, command_line=command_line)
        rtnval = existed
        return rtnval


__all__ = ["EXIT_PATH_IS_DIRECTORY", "HostGroup"]
