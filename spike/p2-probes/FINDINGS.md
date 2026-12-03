# M-02 and M-03 live probes, Apple container 1.7.1, 2026-12-03 (S230)

Raw output: results.txt, results2.txt, results3.txt. Script: probe.sh plus the commands in decisions S230. No root.

| Claim | Result | Consequence for P2 |
|---|---|---|
| CPU cap (`--cpus N`) | Enforced as a VM size; `nproc` shows N+1 (1 -> 2, 3 -> 4, default 5) | Use `--cpus`; tests assert a bound, not an exact `nproc` |
| RAM cap (`-m`) | Enforced: 900 MB in a 512M VM was killed, exit 137 | Use `-m` |
| PID cap | No PID flag. `--ulimit nproc=64:64` with a non-root `-u` user is enforced ("Cannot fork"). 3000 forks without it stay inside the VM (exit 2), host unaffected | Run the worker as non-root with `--ulimit nproc`; the VM is the outer bound |
| 2 GiB disk cap | Root fs is a 504G sparse disk, no cap (3 GiB write succeeded). A sized volume (`container volume create -s 2G`, ext4) caps writes at 2.0 GiB. `--read-only` root works. tmpfs is bounded by VM memory | Read-only root; worktree and scratch on a per-slot sized volume; tmpfs only for /tmp. Bind mounts of host folders are not capped |
| `--network none` | Works: only `lo`, outbound HTTPS fails (EAI_AGAIN) | P3 offline verification can use it |
| Offline run by digest | FAILS: `image@sha256:...` and a bare image id go to registry-1.docker.io even when the image is local (401) | Run by local tag; before spawn, `container image inspect <tag>` digest must equal `vm_images.lock`. Residual: a host process could retag between inspect and run (host operator only, low) |
