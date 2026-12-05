"""
    .. module:: jobsgroup
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`JobsGroup` API group for
                   querying background PowerShell jobs.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import os

from ccai.errors.exceptions import SemanticError

from ccai.interop.hyperv.aspectshyperv import (
    AspectsRunner, DEFAULT_HYPERV_ASPECTS
)
from ccai.interop.hyperv.model.hypervjobinfo import HypervJobInfo
from ccai.interop.hyperv.pwsh.powershelldispatcher import (
    PowershellDispatcher
)


class JobsGroup:
    """
        API group covering background PowerShell job introspection.

        .. deprecated:: 1.3.0
            ``Get-Job`` only sees jobs started in the *current* PowerShell
            session, and every dispatch runs in a fresh ``pwsh -Command``
            process, so no job can ever be observed through this group.
            :meth:`get` raises :class:`SemanticError` explaining this.  The
            group is kept for API compatibility until long-running
            operations are redesigned around a host-scoped mechanism.
    """

    def __init__(self, *, dispatcher: PowershellDispatcher) -> None:
        """
            Initialise a JobsGroup.

            :param dispatcher: The PowershellDispatcher used for cmdlets.
        """
        self._dispatcher: PowershellDispatcher = dispatcher
        return

    def get(self, *, job_id: str,
            aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS
            ) -> HypervJobInfo:
        """
            Query a background job with ``Get-Job``.

            .. deprecated:: 1.3.0
                Always raises :class:`SemanticError`; see :class:`JobsGroup`.

            :param job_id: The PowerShell job identifier.
            :param aspects: AspectsRunner controlling behaviour.

            :returns: Never returns.
            :raises: SemanticError
        """
        err_msg_lines = [
            "JobsGroup.get cannot observe a PowerShell background job and is "
            "deprecated."
        ]
        err_msg_lines.append(
            "WHY: Get-Job only reports jobs started in the current PowerShell "
            "session, and every Hyper-V cmdlet is dispatched in a fresh "
            "'pwsh -NoProfile -NonInteractive -Command' process, so a job "
            "started by one dispatch is never visible to the next."
        )
        err_msg_lines.append(
            "INSTEAD: run the operation synchronously through the API groups "
            "(they block until the cmdlet completes) and poll the resulting "
            "state, e.g. HypervClient.wait_for_state."
        )
        err_msg_lines.append("JOB-ID: {}".format(job_id))
        err_msg = os.linesep.join(err_msg_lines)
        raise SemanticError(err_msg)


__all__ = ["JobsGroup"]
