"""
    .. module:: hypervenums
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains :func:`enum_name`, which maps the
                   numeric form of a .NET enumeration value written by
                   ``ConvertTo-Json`` onto the enumeration member name the
                   typed records compare against.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


from typing import Any, Dict


# Microsoft.HyperV.PowerShell.VMState (values mirror the
# Msvm_ComputerSystem EnabledState / extended states).
VM_STATE_NAMES: Dict[int, str] = {
    1: "Other",
    2: "Running",
    3: "Off",
    4: "Stopping",
    6: "Saved",
    9: "Paused",
    10: "Starting",
    11: "Reset",
    32773: "Saving",
    32776: "Pausing",
    32777: "Resuming",
    32779: "FastSaved",
    32780: "FastSaving",
    32781: "ForceShutdown",
    32782: "ForceReboot",
    32783: "Hibernated",
    32784: "ComponentServicing",
}

# Microsoft.Vhd.PowerShell.VhdType.
VHD_TYPE_NAMES: Dict[int, str] = {
    0: "Unknown",
    2: "Fixed",
    3: "Dynamic",
    4: "Differencing",
}

# Microsoft.HyperV.PowerShell.VMSwitchType.
VM_SWITCH_TYPE_NAMES: Dict[int, str] = {
    0: "Private",
    1: "Internal",
    2: "External",
}

# System.Management.Automation.JobState.
JOB_STATE_NAMES: Dict[int, str] = {
    0: "NotStarted",
    1: "Running",
    2: "Completed",
    3: "Failed",
    4: "Stopped",
    5: "Blocked",
    6: "Suspended",
    7: "Disconnected",
    8: "Suspending",
    9: "Stopping",
    10: "AtBreakpoint",
}


def enum_name(*, value: Any, names: Dict[int, str]) -> str:
    """
        Normalise an enumeration value from ``ConvertTo-Json`` output to
        its member name.

        With ``-EnumsAsStrings`` the value already arrives as the name;
        without it (or from older recorded output) it arrives as the
        underlying integer, possibly as a numeric string.  Unknown numbers
        are returned as their decimal text so nothing is silently lost.

        :param value: The raw JSON value (str, int, or None).
        :param names: Mapping of integer value to member name.

        :returns: The member name, or ``""`` when the value is None.
    """
    if value is None:
        rtnval = ""
        return rtnval

    if isinstance(value, bool):
        rtnval = str(value)
        return rtnval

    if isinstance(value, int):
        rtnval = names.get(value, str(value))
        return rtnval

    text = str(value)
    stripped = text.strip()
    if stripped.isdigit():
        rtnval = names.get(int(stripped), stripped)
        return rtnval

    rtnval = text
    return rtnval


__all__ = [
    "JOB_STATE_NAMES",
    "VHD_TYPE_NAMES",
    "VM_STATE_NAMES",
    "VM_SWITCH_TYPE_NAMES",
    "enum_name",
]
