=========================================
Code Craft AI Interop - Hyper-V
=========================================

The ``codecraftai-interop-hyperv`` package is the venue-specific client for Microsoft
Hyper-V. The native automation surface for Hyper-V is PowerShell — the ``Hyper-V`` module
cmdlets plus a small set of related modules — invoked remotely over WinRM. To stay aligned
with the suite-wide "one transport per package" rule, this client speaks PowerShell
exclusively, executed through an ``ICommandRunner`` from ``codecraftai-foundations``;
``RestClientBase`` does not apply.

Highlights
==========

- ``HypervClient`` — the venue client driving Hyper-V PowerShell cmdlets; host capability and node enumeration.
- Switch and disk management — virtual switch management (External / Internal / Private) and virtual disk (VHDX) management.
- Host files — ``client.host.write_file(path=..., content=b"...")`` writes bytes to a file on the host (a locally built ``cidata`` ISO, for example), ``client.host.delete_file(path=...)`` removes a host file (returns ``False`` when there was none; a directory is refused), and ``client.vhdx.inject_file(vhdx_path=..., guest_path=..., content=b"...")`` writes a file into a VHDX's Windows volume (``Windows/Setup/Scripts/SetupComplete.cmd``), mounting it and always dismounting it. Written content is verified (size and SHA-256) before it is renamed into place and never appears in an error message. When the runner declares ``private_stdin`` (``ccai.interfaces.icommandrunner.runner_capabilities``), the content goes on the script's standard input in one dispatch (raw bytes with ``binary_stdin``, base64 text otherwise) and never on a command line. With a runner that does not declare ``private_stdin``, the content goes base64-encoded inside the PowerShell commands, in chunks within the transport's command-line limit; with a remote SSH runner a chunk can then briefly appear in the host's process list, and a runner that logs its argv logs the chunks. These multi-statement one-liners are a documented exception to the single-statement command rule (D47).
- VM lifecycle — New/Start/Stop/Restart/Shutdown/Remove, hardware configuration (processors, memory, generation, secure boot), and virtual NIC/disk attach-detach. (Template / sysprep-from-VHDX provisioning is out of scope here and lives in ``codecraftai-provisioning/venues/hyperv``.)
- Checkpoints — checkpoint (snapshot) management. (Long-running background-job task handles such as import/export are not yet implemented; the current operations are synchronous.)
- Aspects-driven transport — transport is ``ICommandRunner.run(["pwsh", ...])`` over WinRM or SSH; the injected ``ICommandRunner`` carries the transport authentication, while ``HypervWinrmCredential`` describes the WinRM endpoint and auth material for callers that configure the runner; every behaviour-bearing call accepts ``aspects: AspectsRunner = DEFAULT_HYPERV_ASPECTS``. Bounded waits delegate to ``codecraftai-foundations``.

Repository Structure
====================

- ``development/`` - Runtime environment scripts.
- ``repository-setup/`` - Repository homing and setup scripts.
- ``source/packages/ccai/interop/hyperv/`` - Package source code.
- ``source/testroots/testbase/ccai/tests/interop/hyperv/`` - TestBase test roots.
- ``specs/`` - Requirements, design, and task documentation (Kiro-style).
- ``userguide/`` - Standards, conventions, and documentation.

Environment Setup
=================

When working in a Codex container:

.. code-block:: bash

   ./development/setup-agent-container

For local development:

.. code-block:: bash

   ./repository-setup/rehome-repository
   ./development/setup-environment

Running Tests
=============

.. code-block:: bash

   source .venv/bin/activate
   testbase testing run --root ./source/testroots/testbase --includes=testbase.ccai.tests

Standards and Conventions
=========================

- Naming conventions: ``userguide/10-02-naming-conventions.rst``
- Code organization: ``userguide/10-01-code-organization.rst``
- Coding standards: ``userguide/10-00-coding-standards.rst``

Additional Resources
====================

- User guide entry point: ``userguide/userguide.rst``
