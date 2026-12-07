# P3-BIND: a per-slot holder container so the gateway exists before BridgeProxy binds

Defect (confirmed live, wiki/status/p2-canary/P3-BIND-FINDINGS.md): the gateway address of a
slot network (`vm.gateway`, 10.77.N.1) exists on the host only while a container is attached to
that network. `runs.py` starts `BridgeProxy` (which binds `vm.gateway`) after `create` and
`copy_in`, when nothing is attached, so the first real run fails with EADDRNOTAVAIL.

Ruling (coordinator): holder container.

## Required behaviour

1. `AppleContainerBackend.create` starts one holder container per slot, named
   `subagent-hold-<slot>`, attached to `vm.network`, after the network and the volume exist and
   before `create` returns. `create` returns only after the holder was started (`run -d`
   succeeded and the container is running).
2. The holder is hardened at least as strictly as the worker run argv:
   - detached (`-d`), `--read-only`, `--cap-drop ALL`;
   - a non-root user (`-u`, never root, uid 0 or an empty value);
   - the same image reference as the slot (`vm.image_tag`, the digest-locked tag);
   - `--cpus`, `-m` and a `--ulimit nproc=...` like the worker;
   - no volume, no mount, no published port, no `-e`, no env file, no `--cap-add`;
   - the process environment of the CLI call holds none of the parent's secrets;
   - a command that only sleeps (`sleep N`, directly or through `sh -c "sleep N"`) and
     starts no listener, shell pipeline or network tool.
3. `destroy` removes the holder together with the network and the volume. When removing the
   holder fails, `destroy` still attempts the volume and the network, and raises
   `DestroyFailed` naming the holder.
4. If the holder cannot be started, `create` removes everything it made (network, volume and
   any holder) and raises `IsolationError` with reason `holder_failed`. Nothing is left behind
   and the slot can be created again afterwards.
5. Through `runs.py` the order is: `create` (holder running) before `bridge_proxy(...)` and
   before `proxy.start()`. A holder failure ends the run in an error without a proxy start,
   without a worker run, and leaves no resources.
6. The holder is gone after the run (destroy), so a finished run leaves no container.

## Not in scope

The existing exact-sequence tests are not edited. Tests listed in the delivery note as
needing a test change request are those whose assertions assume `containers` holds only the
worker after create.
