"""
    Tests for the host-side file API added for codecraftai-provisioning's
    Hyper-V venue (MYT-082, W10): ``HostGroup.write_file`` and
    ``VhdxGroup.inject_file``.

    PowerShell cannot run here, so the MockCommandRunner records the
    commands that would go on the wire and the tests assert on them (and on
    the content they carry, reassembled from the base64 chunks).
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


from ccai import testbase


import base64
import hashlib
import inspect
import json
import os
import re

from typing import List

from ccai.errors.exceptions import SemanticError, SkipError
from ccai.testbase.properties import given
from ccai.testbase.properties import strategies as st

from ccai.interop.hyperv.aspectshyperv import AspectsRunner
from ccai.interop.hyperv.exceptions.hypervcmdleterror import (
    HypervCmdletError
)
from ccai.interop.hyperv.hypervclient import HypervClient
from ccai.interop.hyperv.hypervwinrmcredential import (
    HypervWinrmCredential
)
from ccai.interop.hyperv.pwsh.powershelldispatcher import scrub_text
from ccai.interop.hyperv.pwsh.pwshfilewriter import (
    PARTIAL_SUFFIX, PWSH_COMMAND_LINE_HEADROOM, PWSH_COMMAND_LINE_LIMIT
)
from ccai.interop.hyperv.pwsh.pwshquote import pwsh_quote

from .mockcommandrunner import MockCommandRunner


ISO_PATH = "C:\\ccai\\isos\\vm1-cidata.iso"
VHDX_PATH = "D:\\vhdx\\win1-boot.vhdx"
SETUP_COMPLETE = "Windows/Setup/Scripts/SetupComplete.cmd"

_CHUNK = re.compile(r"FromBase64String\('([^']*)'\)")


def _credential() -> HypervWinrmCredential:
    rtnval = HypervWinrmCredential(
        endpoint="hv-host.local", username="Administrator",
        password="p@ss", transport="winrm",
    )
    return rtnval


def _client(runner: MockCommandRunner) -> HypervClient:
    rtnval = HypervClient(runner=runner, credential=_credential())
    return rtnval


def _is_begin(command: str) -> bool:
    rtnval = "WriteAllBytes" in command
    return rtnval


def _is_append(command: str) -> bool:
    rtnval = "FromBase64String" in command
    return rtnval


def _is_commit(command: str) -> bool:
    rtnval = "[IO.File]::Move(" in command
    return rtnval


def _is_discard(command: str) -> bool:
    rtnval = "[IO.File]::Delete(" in command
    return rtnval


def _is_mount(command: str) -> bool:
    rtnval = "Mount-VHD" in command
    return rtnval


def _is_dismount(command: str) -> bool:
    rtnval = "Dismount-VHD" in command
    return rtnval


def _kinds(runner: MockCommandRunner) -> List[str]:
    """
        Classify every recorded command, in order.
    """
    kinds = []
    for command in runner.invocations:
        if _is_mount(command):
            kinds.append("mount")
        elif _is_dismount(command):
            kinds.append("dismount")
        elif _is_begin(command):
            kinds.append("begin")
        elif _is_append(command):
            kinds.append("append")
        elif _is_commit(command):
            kinds.append("commit")
        elif _is_discard(command):
            kinds.append("discard")
        else:
            kinds.append("other")
    rtnval = kinds
    return rtnval


def _sent_content(runner: MockCommandRunner) -> bytes:
    """
        Reassemble the content carried by the append commands.
    """
    data = b""
    for command in runner.invocations:
        if _is_append(command):
            match = _CHUNK.search(command)
            assert match is not None, command
            data += base64.b64decode(match.group(1), validate=True)
    rtnval = data
    return rtnval


def _budget() -> int:
    rtnval = PWSH_COMMAND_LINE_LIMIT - PWSH_COMMAND_LINE_HEADROOM
    return rtnval


def _mount_ok(runner: MockCommandRunner, root: str = "F:\\") -> None:
    runner.seed_predicate(predicate=_is_mount,
                          stdout=json.dumps({"root": root}))
    return


# Consumer shape ------------------------------------------------------------

def test_consumer_probe_shape_matches_provisioning():
    # codecraftai-provisioning venues/hyperv/hvapplystages.py probes
    # getattr(client.host, "write_file") / getattr(client.vhdx,
    # "inject_file") and calls them with these keywords.
    client = _client(MockCommandRunner())

    assert callable(getattr(client.host, "write_file", None))
    assert callable(getattr(client.vhdx, "inject_file", None))

    write_params = inspect.signature(client.host.write_file).parameters
    assert list(write_params) == ["path", "content", "aspects"]
    inject_params = inspect.signature(client.vhdx.inject_file).parameters
    assert list(inject_params) == ["vhdx_path", "guest_path", "content",
                                   "aspects"]
    for params in (write_params, inject_params):
        for param in params.values():
            assert param.kind == inspect.Parameter.KEYWORD_ONLY, param
    return


# HostGroup.write_file ------------------------------------------------------

_PATH_NAME_TEXT = st.text(
    alphabet=st.sampled_from(list("ab ;$`'\u2018\u2019\u201a\u201b")),
    min_size=1, max_size=30,
)


@given(content=st.binary(min_size=0, max_size=12000), name=_PATH_NAME_TEXT)
def test_write_file_property_content_and_path_round_trip(content, name):
    runner = MockCommandRunner()
    path = "C:\\ccai\\" + name + ".iso"

    _client(runner).host.write_file(path=path, content=content)

    assert _sent_content(runner) == content
    assert pwsh_quote(value=path) in runner.invocations[-1]
    for argv in runner.argv_invocations:
        assert len(" ".join(argv)) <= _budget()
        assert "\n" not in argv[-1] and "\r" not in argv[-1]
    return


def test_write_file_small_content_begin_append_commit():
    runner = MockCommandRunner()
    content = b"\x00\x01cidata\xff" * 10

    _client(runner).host.write_file(path=ISO_PATH, content=content)

    assert _kinds(runner) == ["begin", "append", "commit"], runner.invocations
    for argv in runner.argv_invocations:
        assert argv[:4] == ["pwsh", "-NoProfile", "-NonInteractive",
                            "-Command"], argv
    partial = pwsh_quote(value=ISO_PATH + PARTIAL_SUFFIX)
    assert partial in runner.invocations[0]
    assert "CreateDirectory" in runner.invocations[0]
    assert partial in runner.invocations[1]
    assert "[IO.FileMode]::Append" in runner.invocations[1]
    assert _sent_content(runner) == content

    commit = runner.invocations[2]
    digest = hashlib.sha256(content).hexdigest().upper()
    assert "$n -ne {}".format(len(content)) in commit, commit
    assert "$x -ne '{}'".format(digest) in commit, commit
    assert "[IO.File]::Move($p, {}, $true)".format(
        pwsh_quote(value=ISO_PATH)) in commit, commit
    return


def test_write_file_chunks_fit_the_command_line_limit():
    runner = MockCommandRunner()
    content = os.urandom(200 * 1024)

    _client(runner).host.write_file(path=ISO_PATH, content=content)

    kinds = _kinds(runner)
    assert kinds[0] == "begin" and kinds[-1] == "commit", kinds
    assert kinds.count("append") > 1, kinds
    assert _sent_content(runner) == content
    for argv in runner.argv_invocations:
        assert len(" ".join(argv)) <= _budget(), len(" ".join(argv))
    for command in runner.invocations:
        if _is_append(command):
            chunk = _CHUNK.search(command).group(1)
            assert len(chunk) % 4 == 0, len(chunk)
    return


def test_write_file_empty_content_writes_an_empty_file():
    runner = MockCommandRunner()

    _client(runner).host.write_file(path=ISO_PATH, content=b"")

    assert _kinds(runner) == ["begin", "commit"], runner.invocations
    assert "$n -ne 0" in runner.invocations[1]
    return


def test_write_file_quotes_unicode_single_quotes_in_the_path():
    runner = MockCommandRunner()
    path = "C:\\it's\u2019\u2018\u201a\u201b dir\\a.iso"

    _client(runner).host.write_file(path=path, content=b"abc")

    quoted_partial = pwsh_quote(value=path + PARTIAL_SUFFIX)
    assert "''" in quoted_partial
    for ch in "\u2018\u2019\u201a\u201b":
        assert ch + ch in quoted_partial, ch
    assert quoted_partial in runner.invocations[0]
    assert pwsh_quote(value=path) in runner.invocations[-1]
    return


def test_write_file_passes_timeout_and_elevation_from_aspects():
    runner = MockCommandRunner()
    aspects = AspectsRunner(connection_timeout=17.5, elevated=False)

    _client(runner).host.write_file(path=ISO_PATH, content=b"abc",
                                    aspects=aspects)

    assert len(runner.run_keywords) == 3
    for keywords in runner.run_keywords:
        assert keywords["timeout"] == 17.5, keywords
        assert keywords["elevated"] is False, keywords
    return


def test_write_file_rejects_bad_arguments_without_dispatching():
    runner = MockCommandRunner()
    client = _client(runner)

    for bad_content in ("text", None, 5):
        with testbase.raises(SemanticError):
            client.host.write_file(path=ISO_PATH, content=bad_content)
    for bad_path in ("", "relative\\a.iso", "\\rooted\\no-drive.iso",
                     "C:no-separator.iso", "C:\\a\nb.iso", "C:\\a\x00.iso",
                     None):
        with testbase.raises(SemanticError):
            client.host.write_file(path=bad_path, content=b"x")
    with testbase.raises(SemanticError):
        client.host.write_file(path="C:\\" + "d" * 8000, content=b"x")

    assert runner.invocations == []
    return


def test_write_file_accepts_unc_and_forward_slash_paths():
    runner = MockCommandRunner()
    client = _client(runner)

    client.host.write_file(path="\\\\fs01\\share\\a.iso", content=b"x")
    client.host.write_file(path="C:/ccai/isos/a.iso", content=bytearray(b"x"))

    assert _kinds(runner).count("commit") == 2
    return


def test_write_file_failed_append_is_redacted_and_discards_partial():
    runner = MockCommandRunner()
    content = b"ssh-ed25519 AAAA-secret-key-material " * 20
    chunk = base64.b64encode(content).decode("ascii")
    # Model a PowerShell error view echoing the script line, wrapped.
    echoed = "At line:1 char:40\n+ {}\n+ {}".format(chunk[:60], chunk[60:])
    runner.seed_predicate(predicate=_is_append, exit_code=1, stderr=echoed)

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).host.write_file(path=ISO_PATH, content=content)

    err = ctx.value
    assert _kinds(runner) == ["begin", "append", "discard"], runner.invocations
    for text in (str(err), err.command_line, err.stderr):
        assert chunk[:30] not in text, text
        assert chunk[60:90] not in text, text
        assert "secret-key-material" not in text, text
    assert "<redacted>" in err.command_line
    assert pwsh_quote(value=ISO_PATH + PARTIAL_SUFFIX) in runner.invocations[2]
    return


def test_write_file_failed_commit_names_no_digest_and_discards():
    runner = MockCommandRunner()
    content = b"payload"
    digest = hashlib.sha256(content).hexdigest().upper()
    runner.seed_predicate(
        predicate=_is_commit, exit_code=1,
        stderr="The written file does not match the content sent.")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).host.write_file(path=ISO_PATH, content=content)

    assert _kinds(runner) == ["begin", "append", "commit", "discard"]
    assert digest not in str(ctx.value)
    assert digest not in ctx.value.command_line
    return


def test_write_file_failed_discard_reports_both_failures():
    runner = MockCommandRunner()
    runner.seed_predicate(predicate=_is_append, exit_code=1,
                          stderr="disk full")
    runner.seed_predicate(predicate=_is_discard, exit_code=1,
                          stderr="access denied")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).host.write_file(path=ISO_PATH, content=b"abc")

    message = str(ctx.value)
    assert "partial file" in message, message
    assert "access denied" in message, message
    assert "disk full" in message, message
    assert isinstance(ctx.value.__cause__, HypervCmdletError)
    assert "disk full" in str(ctx.value.__cause__)
    return


def test_write_file_timeout_is_reported():
    runner = MockCommandRunner()
    runner.seed_predicate(predicate=_is_append, timed_out=True,
                          exit_code=None)

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).host.write_file(
            path=ISO_PATH, content=b"abc",
            aspects=AspectsRunner(connection_timeout=3.0))

    assert "timed out" in str(ctx.value)
    assert _kinds(runner)[-1] == "discard"
    return


# VhdxGroup.inject_file -----------------------------------------------------

def test_inject_file_mounts_writes_and_dismounts():
    runner = MockCommandRunner()
    _mount_ok(runner)
    content = b"@echo off\r\nexit /b 0\r\n"

    _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                     guest_path=SETUP_COMPLETE,
                                     content=content)

    assert _kinds(runner) == ["mount", "begin", "append", "commit",
                              "dismount"], runner.invocations
    mount = runner.invocations[0]
    assert "Mount-VHD -Path {} -Passthru".format(
        "$p") in mount and pwsh_quote(value=VHDX_PATH) in mount, mount
    assert "Windows', 'System32'" in mount
    target = "F:\\Windows\\Setup\\Scripts\\SetupComplete.cmd"
    assert pwsh_quote(value=target + PARTIAL_SUFFIX) in runner.invocations[1]
    assert pwsh_quote(value=target) in runner.invocations[3]
    assert _sent_content(runner) == content
    assert pwsh_quote(value=VHDX_PATH) in runner.invocations[4]
    return


def test_inject_file_uses_a_volume_guid_root_without_a_drive_letter():
    runner = MockCommandRunner()
    _mount_ok(runner, root="\\\\?\\Volume{1234}")

    _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                     guest_path="\\Windows\\x.cmd",
                                     content=b"x")

    target = "\\\\?\\Volume{1234}\\Windows\\x.cmd"
    assert pwsh_quote(value=target) in runner.invocations[3]
    return


def test_inject_file_dismounts_after_a_failed_write():
    runner = MockCommandRunner()
    _mount_ok(runner)
    runner.seed_predicate(predicate=_is_append, exit_code=1,
                          stderr="disk full")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    assert "disk full" in str(ctx.value)
    assert _kinds(runner) == ["mount", "begin", "append", "discard",
                              "dismount"], runner.invocations
    return


def test_inject_file_dismount_failure_is_raised_after_success():
    runner = MockCommandRunner()
    _mount_ok(runner)
    runner.seed_predicate(predicate=_is_dismount, exit_code=1,
                          stderr="The disk is in use.")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    assert "The disk is in use." in str(ctx.value)
    assert "Dismount-VHD" in ctx.value.command_line
    return


def test_inject_file_dismount_failure_after_failed_write_reports_both():
    runner = MockCommandRunner()
    _mount_ok(runner)
    runner.seed_predicate(predicate=_is_append, exit_code=1,
                          stderr="disk full")
    runner.seed_predicate(predicate=_is_dismount, exit_code=1,
                          stderr="The disk is in use.")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    message = str(ctx.value)
    assert "may still be mounted" in message, message
    assert "The disk is in use." in message, message
    assert "disk full" in message, message
    assert "disk full" in str(ctx.value.__cause__)
    return


def test_inject_file_bad_mount_record_and_dismount_failure_reports_both():
    runner = MockCommandRunner()
    # A mount record without a usable root: the write never starts.
    runner.seed_predicate(predicate=_is_mount, stdout="not json")
    runner.seed_predicate(predicate=_is_dismount, exit_code=1,
                          stderr="The disk is in use.")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    message = str(ctx.value)
    assert "may still be mounted" in message, message
    assert "did not print its JSON record" in message, message
    assert _kinds(runner) == ["mount", "dismount"]
    return


def test_inject_file_semantic_error_is_not_replaced_by_dismount_failure():
    runner = MockCommandRunner()
    # A volume root so long that no content chunk fits the command line:
    # the writer raises SemanticError while the VHDX is mounted.
    _mount_ok(runner, root="F:\\" + "d" * 7000)
    runner.seed_predicate(predicate=_is_dismount, exit_code=1,
                          stderr="The disk is in use.")

    with testbase.raises(SemanticError):
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    assert _kinds(runner) == ["mount", "dismount"], runner.invocations
    return


def test_inject_file_already_attached_is_refused_and_left_attached():
    runner = MockCommandRunner()
    runner.seed_predicate(predicate=_is_mount, exit_code=3,
                          stderr="The VHDX is already attached on the host.")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    assert ctx.value.exit_code == 3
    assert _kinds(runner) == ["mount"], runner.invocations
    return


def test_inject_file_no_windows_volume_still_dismounts():
    runner = MockCommandRunner()
    runner.seed_predicate(predicate=_is_mount, exit_code=4,
                          stderr="Expected one Windows volume, found 0.")

    with testbase.raises(HypervCmdletError) as ctx:
        _client(runner).vhdx.inject_file(vhdx_path=VHDX_PATH,
                                         guest_path=SETUP_COMPLETE,
                                         content=b"abc")

    assert ctx.value.exit_code == 4
    assert _kinds(runner) == ["mount", "dismount"], runner.invocations
    return


def test_inject_file_rejects_bad_arguments_without_dispatching():
    runner = MockCommandRunner()
    client = _client(runner)

    for bad_guest in ("", "/", "..\\x.cmd", "Windows/../x.cmd", "C:/x.cmd",
                      "Windows//x.cmd", "Windows/./x.cmd", "a\x01b",
                      "Windows/x?.cmd", "Windows/dir./x", None):
        with testbase.raises(SemanticError):
            client.vhdx.inject_file(vhdx_path=VHDX_PATH,
                                    guest_path=bad_guest, content=b"x")
    with testbase.raises(SemanticError):
        client.vhdx.inject_file(vhdx_path="boot.vhdx",
                                guest_path=SETUP_COMPLETE, content=b"x")
    with testbase.raises(SemanticError):
        client.vhdx.inject_file(vhdx_path=VHDX_PATH,
                                guest_path=SETUP_COMPLETE, content="x")

    assert runner.invocations == []
    return


def test_inject_file_quotes_unicode_single_quotes_in_paths():
    runner = MockCommandRunner()
    _mount_ok(runner)
    vhdx_path = "D:\\o'neil\u2019s\\boot.vhdx"

    _client(runner).vhdx.inject_file(vhdx_path=vhdx_path,
                                     guest_path="Windows/it\u2018s.cmd",
                                     content=b"x")

    assert pwsh_quote(value=vhdx_path) in runner.invocations[0]
    assert pwsh_quote(value=vhdx_path) in runner.invocations[-1]
    assert "it\u2018\u2018s.cmd" in runner.invocations[1]
    return


# Redaction helper ----------------------------------------------------------

def test_scrub_text_removes_values_and_wrapped_fragments():
    secret = base64.b64encode(os.urandom(90)).decode("ascii")
    text = "error near {} and {}; UnauthorizedAccessExceptionXYZ".format(
        secret[:40], secret[40:])

    scrubbed = scrub_text(text=text, redact=[secret])

    assert secret[:40] not in scrubbed
    assert secret[40:] not in scrubbed
    assert "UnauthorizedAccessExceptionXYZ" in scrubbed
    assert scrub_text(text="plain", redact=[]) == "plain"
    return


# Real host -----------------------------------------------------------------

def test_real_host_write_and_inject_round_trip():
    # Needs a Hyper-V host reachable through a real ICommandRunner (write a
    # multi-MB file, read it back with Get-FileHash, inject into a
    # sysprepped Windows VHDX and check the file after dismount).
    raise SkipError("Needs a real Hyper-V host and a Windows VHDX; run "
                    "manually (see fixes/codecraftai-interop-hyperv-w10.json "
                    "needs_run).")
