"""
    Regression tests for the Mythos 2026-12 findings (MYT-051, MYT-149,
    MYT-150, MYT-151, MYT-273, MYT-562, MYT-747, MYT-861).

    PowerShell cannot run here, so the MockCommandRunner fakes model the
    documented PowerShell behaviour each finding depends on (cited per
    test).
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


from ccai import testbase


import json
import re


from ccai.testbase.properties import given
from ccai.testbase.properties import strategies as st

from ccai.errors.exceptions import SemanticError
from ccai.interfaces.icommandrunner import RunResult

from ccai.interop.hyperv.aspectshyperv import AspectsRunner
from ccai.interop.hyperv.hypervclient import HypervClient
from ccai.interop.hyperv.hypervwinrmcredential import (
    HypervWinrmCredential
)
from ccai.interop.hyperv.model.hypervjobinfo import HypervJobInfo
from ccai.interop.hyperv.model.hypervvhdxinfo import HypervVhdxInfo
from ccai.interop.hyperv.model.hypervvirtualswitch import (
    HypervVirtualSwitch
)
from ccai.interop.hyperv.model.hypervvm import HypervVm
from ccai.interop.hyperv.pwsh.pwshquote import (
    PWSH_SINGLE_QUOTE_CHARS, pwsh_quote, pwsh_unquote
)
from ccai.interop.hyperv.pwsh.pwshscriptbuilder import PwshScriptBuilder
from ccai.interop.hyperv.specs.hypervswitchspec import HypervSwitchSpec
from ccai.interop.hyperv.specs.hypervvhdxspec import HypervVhdxSpec
from ccai.interop.hyperv.specs.hypervvmcreatespec import (
    HypervVmCreateSpec
)

from .mockcommandrunner import MockCommandRunner


GIB2 = 2 * 1024 * 1024 * 1024


def _credential() -> HypervWinrmCredential:
    rtnval = HypervWinrmCredential(
        endpoint="hv-host.local", username="Administrator",
        password="p@ss", transport="winrm",
    )
    return rtnval


def _fast_aspects() -> AspectsRunner:
    rtnval = AspectsRunner(completion_interval=0.001,
                           completion_timeout=0.05)
    return rtnval


def _bool_bound(command: str, name: str) -> bool:
    """
        True when -<name> is given a PowerShell Boolean ($true/$false or
        1/0), not a bare-word string ('true'/'false').
    """
    pattern = r"-{}(:|\s+)(\$true|\$false|1|0)\b".format(name)
    rtnval = re.search(pattern, command, flags=re.IGNORECASE) is not None
    return rtnval


# MYT-051 -------------------------------------------------------------------

def test_myt051_remove_adapter_targets_only_the_matching_mac():
    runner = MockCommandRunner()
    adapters = [
        {"VMName": "vm1", "Name": "nic-a", "SwitchName": "mgmt",
         "MacAddress": "00155D000001"},
        {"VMName": "vm1", "Name": "nic-b", "SwitchName": "data",
         "MacAddress": "00155D000002"},
    ]
    runner.seed(contains="Get-VMNetworkAdapter",
                stdout=json.dumps(adapters))
    client = HypervClient(runner=runner, credential=_credential())

    client.adapters.remove_vm_network_adapter(name="vm1",
                                              mac="00155D000002")

    removes = [c for c in runner.invocations
               if "Remove-VMNetworkAdapter" in c]
    assert len(removes) == 1
    command = removes[0]
    # Remove-VMNetworkAdapter -VMName alone removes every adapter of the
    # VM (cmdlet docs); the removal must be scoped to the MAC.
    assert command == ("Get-VMNetworkAdapter -VMName 'vm1' | Where-Object "
                       "MacAddress -eq '00155D000002' | "
                       "Remove-VMNetworkAdapter"), command
    return


def test_myt051_remove_adapter_normalises_mac_notation():
    runner = MockCommandRunner()
    adapters = [{"VMName": "vm1", "Name": "nic-b", "SwitchName": "data",
                 "MacAddress": "00155D00000B"}]
    runner.seed(contains="Get-VMNetworkAdapter",
                stdout=json.dumps(adapters))
    client = HypervClient(runner=runner, credential=_credential())

    client.adapters.remove_vm_network_adapter(name="vm1",
                                              mac="00:15:5d:00:00:0b")

    removes = [c for c in runner.invocations
               if "Remove-VMNetworkAdapter" in c]
    assert len(removes) == 1
    assert "MacAddress -eq '00155D00000B'" in removes[0], removes[0]
    return


# MYT-149 -------------------------------------------------------------------

def test_myt149_set_vm_memory_binds_dynamicmemoryenabled_as_boolean():
    runner = MockCommandRunner()
    vm_record = {"Name": "vm1", "Id": "vm-1", "State": "Off",
                 "Generation": 2, "ProcessorCount": 2,
                 "MemoryStartup": 1024 * 1024 * 1024}
    runner.seed(contains="Get-VM ", stdout=json.dumps(vm_record))
    client = HypervClient(runner=runner, credential=_credential())

    client.hardware.set_vm_memory(name="vm1", startup_bytes=GIB2)

    sets = [c for c in runner.invocations if c.startswith("Set-VMMemory")]
    assert len(sets) == 1
    assert _bool_bound(sets[0], "DynamicMemoryEnabled"), sets[0]
    assert "-DynamicMemoryEnabled:$false" in sets[0]
    return


def test_myt149_new_switch_binds_allowmanagementos_as_boolean():
    runner = MockCommandRunner()
    created = {"Name": "ext", "SwitchType": 2, "Id": "sw-9"}
    runner.seed(contains="Get-VMSwitch", stdout="")
    runner.seed(contains="New-VMSwitch", stdout=json.dumps(created))
    client = HypervClient(runner=runner, credential=_credential())
    spec = HypervSwitchSpec(name="ext", switch_type="External",
                            net_adapter_name="Ethernet 2")

    switch = client.switches.new_switch(spec=spec)

    news = [c for c in runner.invocations if c.startswith("New-VMSwitch")]
    assert len(news) == 1
    assert _bool_bound(news[0], "AllowManagementOS"), news[0]
    assert "-AllowManagementOS:$true" in news[0]
    assert switch.switch_type == "External"
    return


def test_myt149_bool_parameter_rejects_non_bool():
    builder = PwshScriptBuilder(cmdlet="Set-VMMemory")
    with testbase.raises(SemanticError):
        builder.bool_parameter(name="DynamicMemoryEnabled", value="true")
    return


# MYT-150 -------------------------------------------------------------------

def _absent_lookup_runner() -> MockCommandRunner:
    """
        Model of 'pwsh -Command' for lookups of objects that do not exist.

        'Get-VM -Name x' / 'Get-VHD -Path x' write a non-terminating error
        for an absent object, $? is $false and the process exits 1, even
        under -ErrorAction SilentlyContinue (about_Error_Handling '$?',
        about_Pwsh '-Command' exit code).  Filtering the 'Get-VM' listing
        with Where-Object, or guarding with Test-Path (which returns $false
        without an error), exits 0 with empty output.
    """
    runner = MockCommandRunner()

    def _guarded_or_filtered(command: str) -> bool:
        rtnval = (command.startswith("if (Test-Path ")
                  or command.startswith("Get-VM | Where-Object"))
        return rtnval

    def _erroring_lookup(command: str) -> bool:
        rtnval = (command.startswith("Get-VM -Name")
                  or command.startswith("Get-VHD"))
        return rtnval

    runner.seed_predicate(predicate=_guarded_or_filtered, stdout="")
    runner.seed_predicate(predicate=_erroring_lookup, exit_code=1,
                          stderr="Hyper-V was unable to find the object.")
    rtnval = runner
    return rtnval


def test_myt150_new_vm_proceeds_when_lookup_finds_nothing():
    runner = _absent_lookup_runner()
    created = {"Name": "new-vm", "Id": "vm-9", "State": 3,
               "Generation": 2, "ProcessorCount": 1,
               "MemoryStartup": GIB2}
    runner.seed(contains="New-VM ", stdout=json.dumps(created))
    client = HypervClient(runner=runner, credential=_credential())

    vm = client.vms.new_vm(spec=HypervVmCreateSpec(
        name="new-vm", memory_startup_bytes=GIB2))

    assert vm.name == "new-vm"
    assert vm.state == "Off"
    lookups = [c for c in runner.invocations if c.startswith("Get-VM")]
    assert lookups[0].startswith(
        "Get-VM | Where-Object Name -eq 'new-vm' | ConvertTo-Json")
    return


def test_myt150_new_vhdx_proceeds_when_lookup_finds_nothing():
    runner = _absent_lookup_runner()
    created = {"Path": "C:\\d.vhdx", "Size": 1024, "VhdType": "Dynamic"}
    runner.seed(contains="New-VHD ", stdout=json.dumps(created))
    client = HypervClient(runner=runner, credential=_credential())

    info = client.vhdx.new_vhdx(spec=HypervVhdxSpec(
        path="C:\\d.vhdx", size_bytes=1024, dynamic=True))

    assert info.is_dynamic is True
    lookups = [c for c in runner.invocations if "Get-VHD" in c]
    assert lookups[0].startswith(
        "if (Test-Path -LiteralPath 'C:\\d.vhdx') { Get-VHD ")
    assert lookups[0].endswith("-EnumsAsStrings }")
    return


def test_myt150_remove_absent_vm_and_vhdx_are_noops():
    runner = _absent_lookup_runner()
    client = HypervClient(runner=runner, credential=_credential())

    client.vms.remove_vm(name="ghost")
    client.vhdx.delete_vhdx(path="C:\\ghost.vhdx")

    removes = [c for c in runner.invocations
               if c.startswith("Remove-")]
    assert removes == []
    return


def test_myt150_lookup_errors_other_than_absence_still_raise():
    from ccai.interop.hyperv.exceptions.hypervcmdleterror import (
        HypervCmdletError
    )
    runner = MockCommandRunner()
    runner.seed(contains="Get-VM", exit_code=1,
                stderr="You do not have the required permission.")
    client = HypervClient(runner=runner, credential=_credential())
    with testbase.raises(HypervCmdletError):
        client.vms.get_vm(name="vm1")
    return


# MYT-151 -------------------------------------------------------------------

def _enum_or_name(command: str, number: int, name: str):
    """
        ConvertTo-Json writes .NET enums as their numeric value unless
        -EnumsAsStrings is used (ConvertTo-Json docs, Example 4:
        "DayOfWeek": 5, "Kind": 2).
    """
    if "EnumsAsStrings" in command:
        return name
    return number


def test_myt151_wait_for_state_matches_running_vm_from_real_json():

    class _EnumModellingRunner(MockCommandRunner):
        """
            Answers Get-VM with the JSON pwsh would print for the rendered
            command; VMState.Running is 2.
        """

        def run(self, args, **kwargs):
            command = args[-1]
            self.invocations.append(command)
            self.argv_invocations.append(list(args))
            stdout = ""
            if command.startswith("Get-VM"):
                record = {"Name": "vm1", "Id": "vm-1",
                          "State": _enum_or_name(command, 2, "Running"),
                          "Generation": 2, "ProcessorCount": 2,
                          "MemoryStartup": GIB2}
                stdout = json.dumps(record)
            rtnval = RunResult(exit_code=0, stdout=stdout, stderr="",
                               timed_out=False)
            return rtnval

    runner = _EnumModellingRunner()
    client = HypervClient(runner=runner, credential=_credential())

    vm = client.wait_for_state(name="vm1", desired_state="Running",
                               aspects=_fast_aspects())

    assert vm is not None
    assert vm.state == "Running"
    return


def test_myt151_models_accept_numeric_enum_values():
    # Recorded output without -EnumsAsStrings: VMState Running=2, VhdType
    # Fixed=2/Dynamic=3/Differencing=4, VMSwitchType Private=0/Internal=1/
    # External=2, JobState Completed=2.
    vm = HypervVm.from_json({"Name": "vm1", "State": 2})
    assert vm.state == "Running"
    vm_off = HypervVm.from_json({"Name": "vm1", "State": "3"})
    assert vm_off.state == "Off"
    vhd = HypervVhdxInfo.from_json({"Path": "C:\\d.vhdx", "Size": 1024,
                                    "VhdType": 3})
    assert vhd.is_dynamic is True
    fixed = HypervVhdxInfo.from_json({"Path": "C:\\f.vhdx", "Size": 1024,
                                      "VhdType": 2})
    assert fixed.vhd_type == "Fixed"
    switch = HypervVirtualSwitch.from_json({"Name": "int", "SwitchType": 1})
    assert switch.switch_type == "Internal"
    job = HypervJobInfo.from_json({"Id": 1, "State": 2})
    assert job.is_terminal is True
    return


def test_myt151_models_keep_string_and_unknown_values():
    vm = HypervVm.from_json({"Name": "vm1", "State": "Running"})
    assert vm.state == "Running"
    unknown = HypervVm.from_json({"Name": "vm1", "State": 99999})
    assert unknown.state == "99999"
    return


# MYT-273 -------------------------------------------------------------------

def test_myt273_pwsh_quote_escapes_typographic_single_quotes():
    for quote_char in PWSH_SINGLE_QUOTE_CHARS:
        value = "x{}; Remove-VM -Name * -Force; {}".format(quote_char,
                                                           quote_char)
        quoted = pwsh_quote(value=value)
        inner = quoted[1:-1]
        # Inside a verbatim string every single-quote-character must be
        # doubled (lang-spec 2.3.5.2), otherwise it terminates the literal.
        index = 0
        while index < len(inner):
            ch = inner[index]
            if ch in PWSH_SINGLE_QUOTE_CHARS:
                follows = index + 1 < len(inner) and \
                    inner[index + 1] in PWSH_SINGLE_QUOTE_CHARS
                assert follows, "unescaped U+{:04X} in {!r}".format(
                    ord(ch), quoted)
                index += 2
                continue
            index += 1
        assert pwsh_unquote(literal=quoted) == value
    return


_QUOTE_HEAVY_TEXT = st.text(
    alphabet=st.sampled_from(list("ab;$` '\u2018\u2019\u201a\u201b")),
    min_size=0, max_size=40,
)


@given(value=_QUOTE_HEAVY_TEXT)
def test_myt273_quote_roundtrip_with_typographic_quotes(value):
    quoted = pwsh_quote(value=value)
    assert pwsh_unquote(literal=quoted) == value
    return


# MYT-562 -------------------------------------------------------------------

def test_myt562_external_switch_omits_switchtype():
    runner = MockCommandRunner()
    created = {"Name": "ext", "SwitchType": 2, "Id": "sw-9"}
    runner.seed(contains="Get-VMSwitch", stdout="")
    runner.seed(contains="New-VMSwitch", stdout=json.dumps(created))
    client = HypervClient(runner=runner, credential=_credential())
    spec = HypervSwitchSpec(name="ext", switch_type="External",
                            net_adapter_name="Ethernet 2",
                            allow_management_os=False)

    client.switches.new_switch(spec=spec)

    news = [c for c in runner.invocations if c.startswith("New-VMSwitch")]
    assert len(news) == 1
    assert "-SwitchType" not in news[0], news[0]
    assert "-NetAdapterName 'Ethernet 2'" in news[0]
    assert "-AllowManagementOS:$false" in news[0]
    return


def test_myt562_internal_switch_keeps_switchtype():
    runner = MockCommandRunner()
    created = {"Name": "int", "SwitchType": "Internal", "Id": "sw-1"}
    runner.seed(contains="Get-VMSwitch", stdout="")
    runner.seed(contains="New-VMSwitch", stdout=json.dumps(created))
    client = HypervClient(runner=runner, credential=_credential())
    spec = HypervSwitchSpec(name="int", switch_type="Internal")

    client.switches.new_switch(spec=spec)

    news = [c for c in runner.invocations if c.startswith("New-VMSwitch")]
    assert "-SwitchType Internal" in news[0], news[0]
    assert "NetAdapterName" not in news[0]
    assert "AllowManagementOS" not in news[0]
    return


# MYT-747 -------------------------------------------------------------------

def test_myt747_set_vm_memory_disables_dynamic_memory_with_same_startup():
    runner = MockCommandRunner()
    vm_record = {"Name": "vm1", "Id": "vm-1", "State": "Off",
                 "Generation": 2, "ProcessorCount": 2,
                 "MemoryStartup": GIB2, "DynamicMemoryEnabled": True}
    runner.seed(contains="Get-VM ", stdout=json.dumps(vm_record))
    client = HypervClient(runner=runner, credential=_credential())

    client.hardware.set_vm_memory(name="vm1", startup_bytes=GIB2,
                                  dynamic=False)

    sets = [c for c in runner.invocations if c.startswith("Set-VMMemory")]
    assert len(sets) == 1
    assert "-DynamicMemoryEnabled:$false" in sets[0]
    return


def test_myt747_set_vm_memory_noop_when_static_and_matching():
    runner = MockCommandRunner()
    vm_record = {"Name": "vm1", "Id": "vm-1", "State": "Off",
                 "Generation": 2, "ProcessorCount": 2,
                 "MemoryStartup": GIB2, "DynamicMemoryEnabled": False}
    runner.seed(contains="Get-VM ", stdout=json.dumps(vm_record))
    client = HypervClient(runner=runner, credential=_credential())

    client.hardware.set_vm_memory(name="vm1", startup_bytes=GIB2,
                                  dynamic=False)

    sets = [c for c in runner.invocations if c.startswith("Set-VMMemory")]
    assert sets == []
    return


# MYT-861 -------------------------------------------------------------------

def test_myt861_jobs_get_raises_semantic_error_explaining_why():
    runner = MockCommandRunner()
    client = HypervClient(runner=runner, credential=_credential())
    with testbase.raises(SemanticError) as excinfo:
        client.jobs.get(job_id="7")
    assert "current PowerShell session" in str(excinfo.value)
    # Nothing was dispatched: the call can never observe a job.
    assert runner.invocations == []
    return
