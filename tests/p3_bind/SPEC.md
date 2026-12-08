# P3-BIND: a per-slot holder container so the gateway exists before BridgeProxy binds

Defect (confirmed live, wiki/status/p2-canary/P3-BIND-FINDINGS.md): the gateway address of a
slot network (`vm.gateway`, 10.77.N.1) exists on the host only while a container is attached to
that network. `runs.py` starts `BridgeProxy` (which binds `vm.gateway`) after `create` and
`copy_in`, when nothing is attached, so the first real run fails with EADDRNOTAVAIL.

Ruling (coordinator): holder container.

## Required behaviour

1. `create` is unchanged: it starts no container. `AppleContainerBackend.ensure_gateway(vm)`
   starts one holder per slot, named `subagent-hold-<slot>`, attached to `vm.network`, if none
   is running, and returns only once the holder runs (`run -d` succeeded and the container is
   running). It is idempotent: a second call starts no second holder. A holder that exists but
   is not running is replaced. `bridge_proxy(vm, ...)` calls `ensure_gateway(vm)` before it
   builds `BridgeProxy`, so a direct caller is safe too.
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
4. If the holder cannot be started, `ensure_gateway` removes any holder it made and raises
   `IsolationError` with reason `holder_failed`; no holder is left behind, `bridge_proxy`
   builds nothing, and `ensure_gateway` can be retried. `destroy` still cleans the slot.
5. Through `runs.py` the holder is running when `BridgeProxy` is built and before `proxy.start()`
   (via `bridge_proxy`, which the real backend runs in these tests; only the `BridgeProxy`
   class is stubbed). A holder failure ends the run in an error without a proxy start,
   without a worker run, and leaves no resources.
6. The holder is gone after the run (destroy), so a finished run leaves no container.

## Not in scope

The existing tests are not edited. `create` starting no container keeps the existing exact-
sequence and container-set assertions valid. The P3 `proxy` fixture stubs `bridge_proxy`
itself, so existing P3 lane tests never start a holder.
