"""
    .. module:: vhdxgroup
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`VhdxGroup` API group for
                   managing VHDX virtual disks and placing files in them.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import json
import os
import sys

from typing import Optional

from ccai.interop.hyperv.aspectshyperv import (
    AspectsRunner, DEFAULT_HYPERV_ASPECTS
)
from ccai.interop.hyperv.exceptions.hypervcmdleterror import (
    HypervCmdletError
)
from ccai.interop.hyperv.model.hypervvhdxinfo import HypervVhdxInfo
from ccai.interop.hyperv.pwsh.powershelldispatcher import (
    PowershellDispatcher
)
from ccai.interop.hyperv.pwsh.pwshfilewriter import (
    PwshFileWriter, compose_script, normalize_guest_path,
    report_cleanup_failure, require_bytes, require_fits,
    require_windows_absolute_path
)
from ccai.interop.hyperv.pwsh.pwshquote import pwsh_quote
from ccai.interop.hyperv.pwsh.pwshscriptbuilder import PwshScriptBuilder
from ccai.interop.hyperv.specs.hypervvhdxspec import HypervVhdxSpec


#: Exit code of the mount script when the VHDX is already attached on the
#: host; ``inject_file`` then neither mounts nor dismounts it.
EXIT_ALREADY_ATTACHED = 3

#: Exit code of the mount script when no single Windows volume is found.
EXIT_NO_WINDOWS_VOLUME = 4


class VhdxGroup:
    """
        API group covering VHDX virtual disk lifecycle.
    """

    def __init__(self, *, dispatcher: PowershellDispatcher) -> None:
        """
            Initialise a VhdxGroup.

            :param dispatcher: The PowershellDispatcher used for cmdlets.
        """
        self._dispatcher: PowershellDispatcher = dispatcher
        self._writer: PwshFileWriter = PwshFileWriter(dispatcher=dispatcher)
        return

    def get_vhdx(self, *, path: str,
                 aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                 ) -> Optional[HypervVhdxInfo]:
        """
            Look up a VHDX with ``Get-VHD``.

            The lookup is guarded with ``Test-Path``: ``Get-VHD`` writes an
            error for an absent path, which makes ``pwsh`` exit non-zero
            even under ``-ErrorAction SilentlyContinue``.

            :param path: The VHDX file path.
            :param aspects: AspectsRunner controlling behaviour.

            :returns: A HypervVhdxInfo or None when absent.
            :raises: HypervCmdletError
        """
        builder = PwshScriptBuilder(cmdlet="Get-VHD")
        builder.parameter(name="Path", value=path)
        builder.only_if_path_exists(path=path)

        record = self._dispatcher.dispatch_record(builder=builder,
                                                  aspects=aspects)
        if record is None or not isinstance(record, dict):
            rtnval = None
            return rtnval

        rtnval = HypervVhdxInfo.from_json(record)
        return rtnval

    def new_vhdx(self, *, spec: HypervVhdxSpec,
                 aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                 ) -> HypervVhdxInfo:
        """
            Create a VHDX with ``New-VHD`` (idempotent).

            An existing VHDX at the same path matching the requested size
            and dynamic flag is returned without mutation.

            :param spec: The HypervVhdxSpec describing the disk.
            :param aspects: AspectsRunner controlling behaviour.

            :returns: The created or pre-existing HypervVhdxInfo.
            :raises: HypervCmdletError
        """
        existing = self.get_vhdx(path=spec.path, aspects=aspects)
        if existing is not None:
            size_matches = existing.size_bytes == spec.size_bytes
            dynamic_matches = existing.is_dynamic == spec.dynamic
            if size_matches is True and dynamic_matches is True:
                rtnval = existing
                return rtnval

        builder = PwshScriptBuilder(cmdlet="New-VHD")
        builder.parameter(name="Path", value=spec.path)

        if spec.parent_path is not None:
            builder.parameter(name="ParentPath", value=spec.parent_path)
            builder.switch(name="Differencing")
        else:
            builder.literal_parameter(name="SizeBytes",
                                      value=str(spec.size_bytes))
            if spec.dynamic is True:
                builder.switch(name="Dynamic")
            else:
                builder.switch(name="Fixed")

        record = self._dispatcher.dispatch_record(builder=builder,
                                                  aspects=aspects)
        if record is None or not isinstance(record, dict):
            raise HypervCmdletError(
                "New-VHD returned no disk record.",
                command_line=builder.render()
            )

        rtnval = HypervVhdxInfo.from_json(record)
        return rtnval

    def resize_vhdx(self, *, path: str, size_bytes: int,
                    aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                    ) -> None:
        """
            Resize a VHDX with ``Resize-VHD``.

            :param path: The VHDX file path.
            :param size_bytes: The new size in bytes.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: HypervCmdletError
        """
        builder = PwshScriptBuilder(cmdlet="Resize-VHD")
        builder.parameter(name="Path", value=path)
        builder.literal_parameter(name="SizeBytes", value=str(size_bytes))
        builder.without_json()
        self._dispatcher.dispatch_void(builder=builder, aspects=aspects)
        return

    def delete_vhdx(self, *, path: str,
                    aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                    ) -> None:
        """
            Delete a VHDX with ``Remove-Item``.

            Deleting an absent path is a no-op.

            :param path: The VHDX file path.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: HypervCmdletError
        """
        existing = self.get_vhdx(path=path, aspects=aspects)
        if existing is None:
            return

        builder = PwshScriptBuilder(cmdlet="Remove-Item")
        builder.parameter(name="Path", value=path)
        builder.switch(name="Force")
        builder.without_json()
        self._dispatcher.dispatch_void(builder=builder, aspects=aspects)
        return

    def inject_file(self, *, vhdx_path: str, guest_path: str, content: bytes,
                    aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
                    ) -> None:
        """
            Write a file into the Windows volume of a VHDX (for example
            ``Windows/Setup/Scripts/SetupComplete.cmd``).

            The VHDX is mounted on the host with ``Mount-VHD``; the Windows
            volume is the one partition holding ``Windows\\System32``
            (reached by its drive letter, or by its ``\\\\?\\Volume{...}``
            path when it has none).  The file is written there the way
            :meth:`HostGroup.write_file` writes (verified, renamed into
            place; missing directories are created, an existing file is
            replaced), and the VHDX is always dismounted
            in a ``finally``.  A failed dismount is raised: on its own when
            the write succeeded, or as a HypervCmdletError naming both
            failures (chained from the write failure) when the write also
            failed.  The content never appears in an error message.

            When the runner declares ``private_stdin``
            (``runner_capabilities(runner)``), the content goes on the
            script's standard input in one dispatch: raw bytes when the
            runner also declares ``binary_stdin``, base64 text otherwise.
            Otherwise (the fallback, unchanged from 1.4.0) it goes
            base64-encoded inside the PowerShell commands in bounded
            chunks, so with a remote SSH runner a chunk can briefly appear
            in the host's process list, and a runner that logs its argv
            logs the chunks.

            A VHDX that is already attached on the host is refused and left
            attached.  The VHDX must not be in use by a running VM.

            Every dispatch uses ``aspects.connection_timeout``; no step is
            retried.

            :param vhdx_path: The absolute Windows path of the VHDX on the
                host.
            :param guest_path: The file path inside the Windows volume,
                relative to its root; ``/`` or ``\\`` separate components.
            :param content: The bytes to write.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: SemanticError for a non-bytes content or an invalid
                path; HypervCmdletError when the VHDX is already attached,
                has no single Windows volume, or a step (including the
                dismount) fails on the host.
        """
        what = "VhdxGroup.inject_file"
        require_windows_absolute_path(path=vhdx_path, name="vhdx_path",
                                      what=what)
        relative_path = normalize_guest_path(guest_path=guest_path,
                                             what=what)
        data = require_bytes(content=content, what=what)

        mount_script = self._mount_script(vhdx_path=vhdx_path)
        dismount_script = self._dismount_script(vhdx_path=vhdx_path)
        require_fits(script=mount_script, what=what)
        require_fits(script=dismount_script, what=what)

        may_be_mounted = False
        try:
            may_be_mounted = True
            try:
                run_result = self._dispatcher.dispatch_script(
                    script=mount_script, display=mount_script,
                    aspects=aspects)
            except HypervCmdletError as mount_error:
                if mount_error.exit_code == EXIT_ALREADY_ATTACHED:
                    # Attached by someone else: not ours to dismount.
                    may_be_mounted = False
                raise

            root = self._parse_volume_root(stdout=run_result.stdout,
                                           command_line=mount_script)
            target_path = root + relative_path
            self._writer.write(target_path=target_path, content=data,
                               what=what, aspects=aspects)
        finally:
            if may_be_mounted is True:
                # The failure in flight, if any; nothing is caught here.
                primary = sys.exc_info()[1]
                try:
                    self._dispatcher.dispatch_script(
                        script=dismount_script, display=dismount_script,
                        aspects=aspects)
                except HypervCmdletError as dismount_error:
                    report_cleanup_failure(
                        primary=primary, cleanup_error=dismount_error,
                        summary="Dismount-VHD failed for {}; the VHDX may "
                                "still be mounted on the host.".format(
                                    vhdx_path),
                        aspects=aspects)
        return

    @staticmethod
    def _mount_script(*, vhdx_path: str) -> str:
        """
            Render the script that mounts a VHDX and prints the root of its
            Windows volume as ``{"root": "<root>"}``.

            Exits :data:`EXIT_ALREADY_ATTACHED` without mounting when the
            VHDX is already attached, and :data:`EXIT_NO_WINDOWS_VOLUME`
            when no partition, or more than one, holds
            ``Windows\\System32``.

            :param vhdx_path: The VHDX path on the host.

            :returns: The script text.
        """
        quoted = pwsh_quote(value=vhdx_path)
        rtnval = compose_script(body=[
            "$p = {}".format(quoted),
            "if ((Get-VHD -Path $p).Attached) {{ [Console]::Error.WriteLine("
            "'The VHDX is already attached on the host; it was not "
            "mounted.'); exit {} }}".format(EXIT_ALREADY_ATTACHED),
            "$n = (Mount-VHD -Path $p -Passthru | Get-Disk).Number",
            "$roots = @()",
            "foreach ($pt in @(Get-Partition -DiskNumber $n)) { "
            "$c = @(); "
            "if ([int]$pt.DriveLetter -ne 0) "
            "{ $c += ('{0}:\\' -f $pt.DriveLetter) }; "
            "$c += @($pt.AccessPaths | Where-Object "
            "{ $_ -and $_.StartsWith('\\\\?\\Volume') }); "
            "foreach ($r in $c) { if ([IO.Directory]::Exists("
            "[IO.Path]::Combine($r, 'Windows', 'System32'))) "
            "{ $roots += $r; break } } }",
            "if ($roots.Count -ne 1) {{ [Console]::Error.WriteLine("
            "('Expected one Windows volume (a partition holding "
            "Windows\\System32) on the VHDX, found ' + $roots.Count + '.'));"
            " exit {} }}".format(EXIT_NO_WINDOWS_VOLUME),
            "ConvertTo-Json -Compress -InputObject @{ root = $roots[0] }",
        ])
        return rtnval

    @staticmethod
    def _dismount_script(*, vhdx_path: str) -> str:
        """
            Render the script that dismounts a VHDX when it is attached.

            :param vhdx_path: The VHDX path on the host.

            :returns: The script text.
        """
        quoted = pwsh_quote(value=vhdx_path)
        rtnval = compose_script(body=[
            "$p = {}".format(quoted),
            "if ((Test-Path -LiteralPath $p) -and (Get-VHD -Path $p).Attached)"
            " { Dismount-VHD -Path $p }",
        ])
        return rtnval

    @staticmethod
    def _parse_volume_root(*, stdout: str, command_line: str) -> str:
        """
            Parse the mount script's ``{"root": ...}`` output.

            :param stdout: The mount script's standard output.
            :param command_line: The mount script, for errors.

            :returns: The volume root, ending with ``\\``.
            :raises: HypervCmdletError
        """
        root = None
        # The record is the script's last output line.
        lines = [line for line in (stdout or "").splitlines()
                 if len(line.strip()) > 0]
        last_line = lines[-1].strip() if len(lines) > 0 else ""
        try:
            record = json.loads(last_line)
        except ValueError as parse_err:
            err_msg_lines = [
                "The VHDX mount script did not print its JSON record."
            ]
            err_msg_lines.append("STDOUT (first 512 chars):")
            err_msg_lines.append("    {}".format((stdout or "")[:512]))
            err_msg = os.linesep.join(err_msg_lines)
            raise HypervCmdletError(err_msg,
                                    command_line=command_line) from parse_err
        if isinstance(record, dict):
            root = record.get("root", None)
        if not isinstance(root, str) or len(root) == 0:
            err_msg_lines = [
                "The VHDX mount script printed no Windows volume root."
            ]
            err_msg_lines.append("STDOUT (first 512 chars):")
            err_msg_lines.append("    {}".format((stdout or "")[:512]))
            err_msg = os.linesep.join(err_msg_lines)
            raise HypervCmdletError(err_msg, command_line=command_line)
        if not root.endswith("\\"):
            root = root + "\\"
        rtnval = root
        return rtnval


__all__ = ["EXIT_ALREADY_ATTACHED", "EXIT_NO_WINDOWS_VOLUME", "VhdxGroup"]
