"""
    .. module:: pwshfilewriter
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`PwshFileWriter` which
                   writes bytes to a file on the Hyper-V host through the
                   package's ``pwsh`` transport: on the runner's private
                   stdin when it declares one, otherwise base64 in bounded
                   command-line chunks.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import base64
import hashlib
import logging
import os
import re
import sys

from typing import List, Optional, Union

from ccai.errors.exceptions import SemanticError

from ccai.interop.hyperv.aspectshyperv import AspectsRunner
from ccai.interop.hyperv.exceptions.hypervcmdleterror import (
    HypervCmdletError
)
from ccai.interop.hyperv.pwsh.powershelldispatcher import (
    PWSH_ARGV_PREFIX, PowershellDispatcher, REDACTED_TEXT
)
from ccai.interop.hyperv.pwsh.pwshquote import pwsh_quote


#: The tightest command-line limit of the transports the package supports:
#: ``cmd.exe`` (the default shell of Windows OpenSSH) accepts 8191
#: characters; ``CreateProcess`` (WinRM / local) accepts 32767.
PWSH_COMMAND_LINE_LIMIT = 8191

#: Characters of the limit left for the runner's own quoting and escaping
#: of the argv.
PWSH_COMMAND_LINE_HEADROOM = 1024

#: The smallest base64 chunk worth sending; a target path so long that a
#: chunk this size no longer fits is rejected.
MIN_BASE64_CHUNK_CHARS = 1024

#: Suffix of the temporary file a write goes to before it is verified and
#: renamed over the target.
PARTIAL_SUFFIX = ".ccai-partial"

# Every generated script stops on the first error and reports only the
# exception message (never the script text, which carries the content).
_SCRIPT_PREAMBLE = "$ErrorActionPreference = 'Stop'"
_SCRIPT_CATCH = ("catch { [Console]::Error.WriteLine($_.Exception.Message); "
                 "exit 1 }")

# A Windows absolute path: drive-rooted (C:\\ or C:/) or UNC (\\\\server).
_WINDOWS_ABSOLUTE = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/])")

# Characters Windows does not accept in a file or directory name.
_INVALID_NAME_CHARS = '<>:"|?*'

BytesLike = Union[bytes, bytearray, memoryview]


def require_bytes(*, content: BytesLike, what: str) -> bytes:
    """
        Check that file content is bytes and return it as ``bytes``.

        :param content: The content (``bytes``, ``bytearray`` or
            ``memoryview``).
        :param what: The calling API, named in the error.

        :returns: The content as ``bytes``.
        :raises: SemanticError
    """
    if not isinstance(content, (bytes, bytearray, memoryview)):
        err_msg_lines = ["{} requires 'content' as bytes.".format(what)]
        err_msg_lines.append("ACTUAL: {}".format(type(content).__name__))
        err_msg = os.linesep.join(err_msg_lines)
        raise SemanticError(err_msg)
    rtnval = bytes(content)
    return rtnval


def require_windows_absolute_path(*, path: str, name: str,
                                  what: str) -> str:
    """
        Check that a host path is an absolute Windows path (drive-rooted
        or UNC) that can be quoted for PowerShell.

        :param path: The candidate path.
        :param name: The parameter name, named in the error.
        :param what: The calling API, named in the error.

        :returns: The path, unchanged.
        :raises: SemanticError
    """
    if not isinstance(path, str) or len(path) == 0:
        raise SemanticError(
            "{} requires a non-empty str '{}'.".format(what, name)
        )
    if _WINDOWS_ABSOLUTE.match(path) is None:
        err_msg_lines = [
            "{} requires an absolute Windows path for '{}' (C:\\... or "
            "\\\\server\\share\\...).".format(what, name)
        ]
        err_msg_lines.append("{}: {!r}".format(name.upper(), path))
        err_msg = os.linesep.join(err_msg_lines)
        raise SemanticError(err_msg)
    # Rejects newline and NUL characters.
    pwsh_quote(value=path)
    rtnval = path
    return rtnval


def normalize_guest_path(*, guest_path: str, what: str) -> str:
    """
        Normalise a path relative to a volume root to Windows form.

        ``/`` and ``\\`` both separate components, and a leading separator
        means the volume root.  Empty, ``.`` and ``..`` components, drive
        qualifiers, control characters and characters Windows does not
        allow in names are rejected.

        :param guest_path: The path inside the volume
            (e.g. ``Windows/Setup/Scripts/SetupComplete.cmd``).
        :param what: The calling API, named in the error.

        :returns: The relative path with ``\\`` separators.
        :raises: SemanticError
    """
    if not isinstance(guest_path, str) or len(guest_path) == 0:
        raise SemanticError(
            "{} requires a non-empty str 'guest_path'.".format(what)
        )

    stripped = guest_path.replace("\\", "/").lstrip("/")
    parts = stripped.split("/")
    problem: Optional[str] = None
    if len(stripped) == 0:
        problem = "it names the volume root, not a file"
    else:
        for part in parts:
            if part in ("", ".", ".."):
                problem = "it has an empty, '.' or '..' component"
                break
            if any(ch in _INVALID_NAME_CHARS or ord(ch) < 32 for ch in part):
                problem = ("it has a character Windows does not allow in a "
                           "name")
                break
            if part.endswith(".") or part.endswith(" "):
                problem = "a component ends with '.' or a space"
                break

    if problem is not None:
        err_msg_lines = [
            "{} rejected 'guest_path': {}.".format(what, problem)
        ]
        err_msg_lines.append("GUEST-PATH: {!r}".format(guest_path))
        err_msg = os.linesep.join(err_msg_lines)
        raise SemanticError(err_msg)

    rtnval = "\\".join(parts)
    return rtnval


def compose_script(*, body: List[str]) -> str:
    """
        Compose a single-line script that stops on the first error and
        reports only the exception message.

        :param body: The statements run inside the ``try`` block.

        :returns: The script text.
    """
    rtnval = "{}; try {{ {} }} {}".format(_SCRIPT_PREAMBLE,
                                          "; ".join(body), _SCRIPT_CATCH)
    return rtnval


def command_line_length(*, script: str) -> int:
    """
        Return the length of the command line a script is dispatched as.

        :param script: The script text.

        :returns: The length of ``pwsh ... -Command <script>`` joined with
            spaces.
    """
    argv = list(PWSH_ARGV_PREFIX)
    argv.append(script)
    rtnval = len(" ".join(argv))
    return rtnval


def command_line_budget() -> int:
    """
        Return the command-line length every dispatched script must fit.

        :returns: :data:`PWSH_COMMAND_LINE_LIMIT` less
            :data:`PWSH_COMMAND_LINE_HEADROOM`.
    """
    rtnval = PWSH_COMMAND_LINE_LIMIT - PWSH_COMMAND_LINE_HEADROOM
    return rtnval


def require_fits(*, script: str, what: str) -> None:
    """
        Check that a script fits the transport command-line budget.

        :param script: The script text (without content).
        :param what: The calling API, named in the error.

        :raises: SemanticError
    """
    length = command_line_length(script=script)
    if length > command_line_budget():
        err_msg_lines = [
            "{} cannot fit its command in the transport's command-line "
            "limit; the path is too long.".format(what)
        ]
        err_msg_lines.append("LENGTH: {}".format(length))
        err_msg_lines.append("BUDGET: {}".format(command_line_budget()))
        err_msg = os.linesep.join(err_msg_lines)
        raise SemanticError(err_msg)
    return


def report_cleanup_failure(*, primary: Optional[BaseException],
                           cleanup_error: HypervCmdletError,
                           summary: str,
                           aspects: AspectsRunner) -> None:
    """
        Report a failed cleanup step without hiding the failure that
        caused it.

        * No primary failure: the cleanup error is raised as is.
        * An ordinary (``Exception``) primary failure: a
          :class:`HypervCmdletError` naming both is raised, chained from
          the primary failure.
        * A ``BaseException`` primary failure (``SemanticError``,
          ``ConfigurationError``, ``KeyboardInterrupt``): it is never
          replaced, so the cleanup failure is logged at error level and
          the primary failure keeps propagating.

        :param primary: The failure in flight when cleanup ran, or None.
        :param cleanup_error: The cleanup step's error.
        :param summary: One line naming the cleanup step and its target.
        :param aspects: AspectsRunner (``logger_name`` routes the log).

        :raises: HypervCmdletError
    """
    if primary is None:
        raise cleanup_error

    err_msg_lines = [summary]
    err_msg_lines.append("CLEANUP-ERROR: {}".format(cleanup_error))
    err_msg_lines.append("ORIGINAL-ERROR: {}: {}".format(
        type(primary).__name__, primary
    ))
    err_msg = os.linesep.join(err_msg_lines)

    if isinstance(primary, Exception):
        raise HypervCmdletError(err_msg,
                                command_line=cleanup_error.command_line,
                                exit_code=cleanup_error.exit_code,
                                stderr=cleanup_error.stderr) from primary

    logger_name = aspects.logger_name
    if logger_name is None:
        logger_name = __name__
    logging.getLogger(logger_name).error(err_msg)
    return


class PwshFileWriter:
    """
        Writes bytes to a file on the Hyper-V host through ``pwsh``.

        The content is written to ``<target>.ccai-partial``, whose size and
        SHA-256 are then checked before it is renamed over the target, so
        the target is either the complete new content or left as it was.
        A failed write removes the partial file.  Content never appears in
        an error message: the reported command lines carry ``<redacted>``
        in its place, and stderr quoted in an error is scrubbed.

        How the content travels depends on what the runner declares through
        ``runner_capabilities(runner)``:

        * ``private_stdin`` and ``binary_stdin``: the raw bytes go on the
          script's standard input in one dispatch and are copied into the
          partial file.
        * ``private_stdin`` only: the content goes on standard input as
          base64 text in one dispatch, read with ``[Console]::In`` and
          decoded with ``[Convert]::FromBase64String``.
        * Neither (the fallback, unchanged from 1.4.0): base64 in chunks
          sized to keep every command line within
          :data:`PWSH_COMMAND_LINE_LIMIT` (less
          :data:`PWSH_COMMAND_LINE_HEADROOM`), appended one dispatch per
          chunk.  The chunks travel inside the PowerShell command lines, so
          with a remote SSH runner a chunk can briefly appear in the host's
          process list while its command runs, and a runner that logs its
          argv logs them.  Use a runner that declares ``private_stdin`` to
          keep the content off command lines.

        Empty content needs no transfer and always takes the chunk path's
        create-then-commit steps.

        Every dispatch uses ``aspects.connection_timeout``; on the stdin
        paths the whole content goes in one dispatch, so a large file needs
        a timeout long enough for its transfer.  Writes are not
        idempotent, so no step is retried; a caller retries the whole
        write.

        The multi-statement one-liners are a documented exception to the
        single-statement rule (D47); every caller value in them still goes
        through :func:`pwsh_quote`.
    """

    def __init__(self, *, dispatcher: PowershellDispatcher) -> None:
        """
            Initialise a PwshFileWriter.

            :param dispatcher: The PowershellDispatcher used for scripts.
        """
        self._dispatcher: PowershellDispatcher = dispatcher
        return

    def write(self, *, target_path: str, content: bytes, what: str,
              aspects: AspectsRunner) -> None:
        """
            Write bytes to a host file, creating its parent directory.

            :param target_path: The absolute target path on the host.
            :param content: The bytes to write.
            :param what: The calling API, named in errors.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: SemanticError, HypervCmdletError
        """
        partial_path = target_path + PARTIAL_SUFFIX
        capabilities = self._dispatcher.runner_capabilities()
        use_stdin = capabilities.private_stdin is True and len(content) > 0
        binary_stdin = capabilities.binary_stdin is True

        if use_stdin is True:
            stdin_script = self._stdin_script(partial_path=partial_path,
                                              binary=binary_stdin)
            require_fits(script=stdin_script, what=what)
        else:
            chunk_chars = self.chunk_chars(partial_path=partial_path,
                                           what=what)
            chunk_bytes = (chunk_chars // 4) * 3
            begin_script = self._begin_script(partial_path=partial_path)
            require_fits(script=begin_script, what=what)

        commit_script = self._commit_script(partial_path=partial_path,
                                            target_path=target_path,
                                            content=content)
        require_fits(script=self._commit_display(partial_path=partial_path,
                                                 target_path=target_path,
                                                 size=len(content)),
                     what=what)

        committed = False
        try:
            if use_stdin is True:
                self._send_stdin(script=stdin_script, content=content,
                                 binary=binary_stdin, aspects=aspects)
            else:
                self._dispatcher.dispatch_script(script=begin_script,
                                                 display=begin_script,
                                                 aspects=aspects)
                for offset in range(0, len(content), chunk_bytes):
                    piece = content[offset:offset + chunk_bytes]
                    self._append(partial_path=partial_path, piece=piece,
                                 aspects=aspects)
            self._dispatcher.dispatch_script(
                script=commit_script,
                display=self._commit_display(partial_path=partial_path,
                                             target_path=target_path,
                                             size=len(content)),
                aspects=aspects)
            committed = True
        finally:
            if committed is False:
                # The failure in flight; nothing is caught here.
                primary = sys.exc_info()[1]
                self._discard(partial_path=partial_path, primary=primary,
                              aspects=aspects)
        return

    def chunk_chars(self, *, partial_path: str, what: str) -> int:
        """
            Return the base64 characters each append command carries.

            :param partial_path: The partial file the chunks go to.
            :param what: The calling API, named in errors.

            :returns: A multiple of 4, at least
                :data:`MIN_BASE64_CHUNK_CHARS`.
            :raises: SemanticError
        """
        overhead = command_line_length(
            script=self._append_script(partial_path=partial_path, chunk="")
        )
        available = command_line_budget() - overhead
        rtnval = (available // 4) * 4
        if rtnval < MIN_BASE64_CHUNK_CHARS:
            err_msg_lines = [
                "{} cannot fit a content chunk in the transport's "
                "command-line limit; the path is too long.".format(what)
            ]
            err_msg_lines.append("PATH-LENGTH: {}".format(len(partial_path)))
            err_msg_lines.append("BUDGET: {}".format(command_line_budget()))
            err_msg = os.linesep.join(err_msg_lines)
            raise SemanticError(err_msg)
        return rtnval

    def _append(self, *, partial_path: str, piece: bytes,
                aspects: AspectsRunner) -> None:
        """
            Append one chunk of content to the partial file.

            :param partial_path: The partial file.
            :param piece: The raw bytes of the chunk.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: HypervCmdletError
        """
        chunk = base64.b64encode(piece).decode("ascii")
        script = self._append_script(partial_path=partial_path, chunk=chunk)
        display = self._append_script(
            partial_path=partial_path,
            chunk="{} ({} bytes)".format(REDACTED_TEXT, len(piece))
        )
        self._dispatcher.dispatch_script(script=script, display=display,
                                         aspects=aspects, redact=[chunk])
        return

    def _send_stdin(self, *, script: str, content: bytes, binary: bool,
                    aspects: AspectsRunner) -> None:
        """
            Write the whole content to the partial file through the
            runner's private stdin, in one dispatch.

            The script carries no content, so it is its own display; the
            base64 text sent on stdin is still scrubbed from any stderr
            quoted in an error.

            :param script: The stdin script from :meth:`_stdin_script`.
            :param content: The bytes to write (not empty).
            :param binary: True to send the raw bytes (the runner declares
                ``binary_stdin``), False to send base64 text.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: SemanticError, HypervCmdletError
        """
        if binary is True:
            payload = content
            redact = []
        else:
            payload = base64.b64encode(content).decode("ascii")
            redact = [payload]
        self._dispatcher.dispatch_script(script=script, display=script,
                                         aspects=aspects, redact=redact,
                                         stdin=payload)
        return

    def _discard(self, *, partial_path: str,
                 primary: Optional[BaseException],
                 aspects: AspectsRunner) -> None:
        """
            Remove the partial file after a failed write.

            :param partial_path: The partial file.
            :param primary: The failure that stopped the write.
            :param aspects: AspectsRunner controlling behaviour.

            :raises: HypervCmdletError
        """
        quoted = pwsh_quote(value=partial_path)
        script = compose_script(body=[
            "$p = {}".format(quoted),
            "if ([IO.File]::Exists($p)) { [IO.File]::Delete($p) }",
        ])
        try:
            self._dispatcher.dispatch_script(script=script, display=script,
                                             aspects=aspects)
        except HypervCmdletError as cleanup_error:
            report_cleanup_failure(
                primary=primary, cleanup_error=cleanup_error,
                summary="Could not remove the partial file {} after a "
                        "failed write.".format(partial_path),
                aspects=aspects)
        return

    @staticmethod
    def _begin_script(*, partial_path: str) -> str:
        """
            Render the script that creates the parent directory and an
            empty partial file.

            :param partial_path: The partial file.

            :returns: The script text.
        """
        quoted = pwsh_quote(value=partial_path)
        rtnval = compose_script(body=[
            "$p = {}".format(quoted),
            "[void][IO.Directory]::CreateDirectory("
            "[IO.Path]::GetDirectoryName($p))",
            "[IO.File]::WriteAllBytes($p, [byte[]]::new(0))",
        ])
        return rtnval

    @staticmethod
    def _stdin_script(*, partial_path: str, binary: bool) -> str:
        """
            Render the script that creates the parent directory and writes
            the partial file from standard input.

            :param partial_path: The partial file.
            :param binary: True to copy raw bytes from the standard input
                stream; False to read base64 text with ``[Console]::In``
                and decode it.

            :returns: The script text.
        """
        body = [
            "$p = {}".format(pwsh_quote(value=partial_path)),
            "[void][IO.Directory]::CreateDirectory("
            "[IO.Path]::GetDirectoryName($p))",
        ]
        if binary is True:
            body.append("$i = [Console]::OpenStandardInput()")
            body.append("$f = [IO.File]::Open($p, [IO.FileMode]::Create, "
                        "[IO.FileAccess]::Write)")
            body.append("try { $i.CopyTo($f) } finally { $f.Dispose() }")
        else:
            body.append("$b = [Convert]::FromBase64String("
                        "[Console]::In.ReadToEnd())")
            body.append("[IO.File]::WriteAllBytes($p, $b)")
        rtnval = compose_script(body=body)
        return rtnval

    @staticmethod
    def _append_script(*, partial_path: str, chunk: str) -> str:
        """
            Render the script that appends one base64 chunk.

            :param partial_path: The partial file.
            :param chunk: The base64 text (or its redacted stand-in).

            :returns: The script text.
        """
        rtnval = compose_script(body=[
            "$b = [Convert]::FromBase64String({})".format(
                pwsh_quote(value=chunk)
            ),
            "$f = [IO.File]::Open({}, [IO.FileMode]::Append, "
            "[IO.FileAccess]::Write)".format(pwsh_quote(value=partial_path)),
            "try { $f.Write($b, 0, $b.Length) } finally { $f.Dispose() }",
        ])
        return rtnval

    @staticmethod
    def _commit_body(*, partial_path: str, target_path: str, size: int,
                     digest: str) -> List[str]:
        """
            Render the statements that verify the partial file and rename
            it over the target.

            :param partial_path: The partial file.
            :param target_path: The target file.
            :param size: The expected size in bytes.
            :param digest: The expected SHA-256 (upper-case hex).

            :returns: The statements.
        """
        rtnval = [
            "$p = {}".format(pwsh_quote(value=partial_path)),
            "$s = [IO.File]::OpenRead($p)",
            "try { $n = $s.Length; "
            "$h = [Security.Cryptography.SHA256]::Create(); "
            "try { $x = [BitConverter]::ToString($h.ComputeHash($s))"
            ".Replace('-', '') } finally { $h.Dispose() } } "
            "finally { $s.Dispose() }",
            "if ($n -ne {} -or $x -ne '{}') {{ [Console]::Error.WriteLine("
            "'The written file does not match the content sent (size or "
            "SHA-256).'); exit 1 }}".format(size, digest),
            "[IO.File]::Move($p, {}, $true)".format(
                pwsh_quote(value=target_path)
            ),
        ]
        return rtnval

    def _commit_script(self, *, partial_path: str, target_path: str,
                       content: bytes) -> str:
        """
            Render the commit script for the given content.

            :param partial_path: The partial file.
            :param target_path: The target file.
            :param content: The content written.

            :returns: The script text.
        """
        digest = hashlib.sha256(content).hexdigest().upper()
        rtnval = compose_script(body=self._commit_body(
            partial_path=partial_path, target_path=target_path,
            size=len(content), digest=digest))
        return rtnval

    def _commit_display(self, *, partial_path: str, target_path: str,
                        size: int) -> str:
        """
            Render the commit script with the digest redacted.

            :param partial_path: The partial file.
            :param target_path: The target file.
            :param size: The expected size in bytes.

            :returns: The redacted script text (same length class as the
                real one: a SHA-256 hex digest is 64 characters).
        """
        rtnval = compose_script(body=self._commit_body(
            partial_path=partial_path, target_path=target_path,
            size=size, digest=REDACTED_TEXT.ljust(64, "-")))
        return rtnval


__all__ = ["BytesLike", "MIN_BASE64_CHUNK_CHARS", "PARTIAL_SUFFIX",
           "PWSH_COMMAND_LINE_HEADROOM", "PWSH_COMMAND_LINE_LIMIT",
           "PwshFileWriter", "command_line_budget", "command_line_length",
           "compose_script", "normalize_guest_path", "report_cleanup_failure",
           "require_bytes", "require_fits", "require_windows_absolute_path"]
