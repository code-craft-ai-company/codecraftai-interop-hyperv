"""
    .. module:: hostgroup
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`HostGroup` API group for
                   querying Hyper-V host capability information and
                   writing files on the host.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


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
    PwshFileWriter, require_bytes, require_windows_absolute_path
)
from ccai.interop.hyperv.pwsh.pwshscriptbuilder import PwshScriptBuilder


class HostGroup:
    """
        API group covering Hyper-V host capability information and host
        file writes.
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

            The content goes over the ``pwsh`` transport as base64 in
            chunks that keep every command line within the transport's
            limit (see :class:`PwshFileWriter`), into
            ``<path>.ccai-partial``.  Its size and SHA-256 are checked on
            the host before it is renamed over ``path``, so ``path`` holds
            either the complete content or what it held before.  The parent
            directory is created when absent; an existing file is replaced.
            A failed write removes the partial file.  The content never
            appears in an error message.

            The content travels base64-encoded inside the PowerShell
            commands, so with a remote SSH runner a chunk can briefly
            appear in the host's process list.  A later foundations change
            (a bytes or stdin channel on ``ICommandRunner``) will move it to
            stdin.

            Every dispatch uses ``aspects.connection_timeout``.  No step is
            retried (an append is not idempotent); calling ``write_file``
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


__all__ = ["HostGroup"]
