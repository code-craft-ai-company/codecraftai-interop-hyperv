"""
    .. module:: pwshscriptbuilder
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`PwshScriptBuilder` which
                   composes deterministic, single-statement PowerShell
                   commands for dispatch through an :class:`ICommandRunner`.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import os

from typing import List, Optional

from ccai.errors.exceptions import SemanticError

from ccai.interop.hyperv.pwsh.pwshquote import pwsh_quote


class PwshScriptBuilder:
    """
        Composer for a single-statement PowerShell cmdlet invocation.

        A builder is created for one cmdlet (``New-VM``, ``Get-VMSwitch``,
        ...).  Switch flags and quoted parameters are appended in a
        deterministic order, and :meth:`render` produces the final command
        line.  By default the rendered command is piped through
        ``ConvertTo-Json -Compress -EnumsAsStrings`` (see
        :func:`render_json_pipe`) so the runner returns a structured wire
        shape with enumeration values rendered by name.

        A builder may also extend the statement into a pipeline
        (:meth:`where_equals`, :meth:`pipe_to`) or guard it on the
        existence of a path (:meth:`only_if_path_exists`).
    """

    def __init__(self, *, cmdlet: str) -> None:
        """
            Initialise a PwshScriptBuilder.

            :param cmdlet: The PowerShell cmdlet name (e.g. ``New-VM``).

            :raises: SemanticError
        """
        if cmdlet is None or len(cmdlet) == 0:
            raise SemanticError(
                "PwshScriptBuilder requires a non-empty 'cmdlet' name."
            )
        if "\n" in cmdlet or "\r" in cmdlet or ";" in cmdlet:
            raise SemanticError(
                "PwshScriptBuilder 'cmdlet' must be a single bare token."
            )

        self._cmdlet: str = cmdlet
        self._tokens: List[str] = []
        self._pipeline: List[str] = []
        self._guard_path: Optional[str] = None
        self._convert_to_json: bool = True
        self._json_depth: int = 6
        return

    def parameter(self, *, name: str, value: str) -> "PwshScriptBuilder":
        """
            Append a named parameter with a quoted string value.

            :param name: The cmdlet parameter name (without leading dash).
            :param value: The raw string value; quoted safely.

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._validate_param_name(name=name)
        quoted = pwsh_quote(value=value)
        self._tokens.append("-{} {}".format(name, quoted))
        rtnval = self
        return rtnval

    def literal_parameter(self, *, name: str,
                          value: str) -> "PwshScriptBuilder":
        """
            Append a named parameter with an unquoted literal value.

            Used for numeric and enumeration values that are not
            caller-supplied free text (e.g. ``-Count 4``,
            ``-SwitchType External``).  The value is validated to contain
            only safe characters.

            :param name: The cmdlet parameter name (without leading dash).
            :param value: The literal value (numbers, enum tokens).

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._validate_param_name(name=name)
        for ch in value:
            is_alnum = ch.isalnum()
            is_allowed = ch in ".-_"
            if not is_alnum and not is_allowed:
                err_msg_lines = [
                    "PwshScriptBuilder.literal_parameter rejected a value."
                ]
                err_msg_lines.append("NAME: {}".format(name))
                err_msg_lines.append("VALUE: {!r}".format(value))
                err_msg = os.linesep.join(err_msg_lines)
                raise SemanticError(err_msg)
        self._tokens.append("-{} {}".format(name, value))
        rtnval = self
        return rtnval

    def bool_parameter(self, *, name: str,
                       value: bool) -> "PwshScriptBuilder":
        """
            Append a named ``[bool]`` parameter bound to a PowerShell
            Boolean (``-Name:$true`` / ``-Name:$false``).

            A bare word such as ``true`` is a String argument, which the
            parameter binder rejects for a ``[bool]`` parameter.

            :param name: The cmdlet parameter name (without leading dash).
            :param value: The Python boolean value.

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._validate_param_name(name=name)
        if not isinstance(value, bool):
            err_msg_lines = [
                "PwshScriptBuilder.bool_parameter requires a bool value."
            ]
            err_msg_lines.append("NAME: {}".format(name))
            err_msg_lines.append("VALUE: {!r}".format(value))
            err_msg = os.linesep.join(err_msg_lines)
            raise SemanticError(err_msg)
        if value is True:
            self._tokens.append("-{}:$true".format(name))
        else:
            self._tokens.append("-{}:$false".format(name))
        rtnval = self
        return rtnval

    def where_equals(self, *, property_name: str,
                     value: str) -> "PwshScriptBuilder":
        """
            Append a ``| Where-Object <Property> -eq '<value>'`` filter
            stage to the pipeline.

            Filtering a listing never raises a not-found error, so a lookup
            rendered this way exits 0 whether or not anything matched.

            :param property_name: The object property to compare.
            :param value: The raw string value; quoted safely.

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._validate_param_name(name=property_name)
        quoted = pwsh_quote(value=value)
        self._pipeline.append("Where-Object {} -eq {}".format(
            property_name, quoted
        ))
        rtnval = self
        return rtnval

    def pipe_to(self, *, cmdlet: str) -> "PwshScriptBuilder":
        """
            Append a bare cmdlet stage (``| <Cmdlet>``) to the pipeline;
            the stage receives the previous stage's objects as input.

            :param cmdlet: The PowerShell cmdlet name.

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._validate_cmdlet(cmdlet=cmdlet)
        self._pipeline.append(cmdlet)
        rtnval = self
        return rtnval

    def only_if_path_exists(self, *, path: str) -> "PwshScriptBuilder":
        """
            Guard the statement with ``if (Test-Path -LiteralPath '<path>')``.

            ``Test-Path`` reports an absent path as ``$false`` without
            writing an error, so a guarded lookup of an absent item exits 0
            with empty output, while errors raised by the guarded statement
            itself still produce a non-zero exit.

            :param path: The path whose existence gates the statement.

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._guard_path = path
        pwsh_quote(value=path)
        rtnval = self
        return rtnval

    def switch(self, *, name: str) -> "PwshScriptBuilder":
        """
            Append a boolean switch flag.

            :param name: The switch name (without leading dash).

            :returns: This builder, for chaining.
            :raises: SemanticError
        """
        self._validate_param_name(name=name)
        self._tokens.append("-{}".format(name))
        rtnval = self
        return rtnval

    def without_json(self) -> "PwshScriptBuilder":
        """
            Disable the trailing ``ConvertTo-Json`` pipe.

            Used for cmdlets that have no useful object output
            (``Start-VM``, ``Stop-VM``).

            :returns: This builder, for chaining.
        """
        self._convert_to_json = False
        rtnval = self
        return rtnval

    def render(self) -> str:
        """
            Render the deterministic, single-statement command line.

            :returns: The PowerShell command string.
        """
        parts: List[str] = [self._cmdlet]
        parts.extend(self._tokens)
        stages: List[str] = [" ".join(parts)]
        stages.extend(self._pipeline)

        if self._convert_to_json is True:
            stages.append(render_json_pipe(depth=self._json_depth))

        statement = " | ".join(stages)

        if self._guard_path is not None:
            rtnval = "if (Test-Path -LiteralPath {}) {{ {} }}".format(
                pwsh_quote(value=self._guard_path), statement
            )
            return rtnval

        rtnval = statement
        return rtnval

    def render_argv(self, *,
                    elevated_unused: Optional[bool] = None) -> List[str]:
        """
            Render the full ``pwsh`` argument vector for the runner.

            :param elevated_unused: Reserved for symmetry; elevation is a
                runner concern passed via the ICommandRunner ``elevated``
                keyword, not an argv entry.

            :returns: The argv list passed to ``ICommandRunner.run``.
        """
        rtnval = ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
                  self.render()]
        return rtnval

    @staticmethod
    def _validate_cmdlet(*, cmdlet: str) -> None:
        """
            Validate a pipeline-stage cmdlet name is a single bare token.

            :param cmdlet: The candidate cmdlet name.

            :raises: SemanticError
        """
        if cmdlet is None or len(cmdlet) == 0:
            raise SemanticError(
                "PwshScriptBuilder requires a non-empty 'cmdlet' name."
            )
        for ch in cmdlet:
            if not ch.isalnum() and ch != "-":
                raise SemanticError(
                    "PwshScriptBuilder 'cmdlet' must be a single bare "
                    "token, got {!r}.".format(cmdlet)
                )
        return

    @staticmethod
    def _validate_param_name(*, name: str) -> None:
        """
            Validate a parameter or switch name is a safe bare token.

            :param name: The candidate name.

            :raises: SemanticError
        """
        if name is None or len(name) == 0:
            raise SemanticError(
                "PwshScriptBuilder parameter 'name' must be non-empty."
            )
        for ch in name:
            if not ch.isalnum():
                raise SemanticError(
                    "PwshScriptBuilder parameter 'name' must be "
                    "alphanumeric, got {!r}.".format(name)
                )
        return


def render_json_pipe(*, depth: int = 6) -> str:
    """
        Render the ``ConvertTo-Json`` stage every structured cmdlet output
        is piped through.

        ``-EnumsAsStrings`` makes .NET enumeration values (``VMState``,
        ``VhdType``, ``VMSwitchType``, ...) serialise by name; without it
        ``ConvertTo-Json`` writes their numeric values.  The models still
        accept numeric values for compatibility.

        :param depth: The ``-Depth`` passed to ``ConvertTo-Json``.

        :returns: The pipeline stage text (without the leading ``|``).
    """
    rtnval = "ConvertTo-Json -Depth {} -Compress -EnumsAsStrings".format(
        depth
    )
    return rtnval


__all__ = ["PwshScriptBuilder", "render_json_pipe"]
