# ADP-1e: the oMLX key stays with oMLX (Fable B3)

Written by a non-builder against head ab2a898. Locked by `gates/adp1e.LOCK.txt`.

`OMLX_API_KEY` belongs to the oMLX server. The smoke (`scripts/smoke_lanes.py`) must never send it
to another host. Required: with `OMLX_API_KEY` set to a dummy value, a smoke run of a gpubox-shaped
strip_sampling provider (its own `base_url` on a loopback llama.cpp-shaped fake, its own dummy
key) sends no request carrying the oMLX key to that fake: no header of any request it receives
contains the value. Both forms of the fix pass: drop the read, or read the limit with the lane's
own key or none. For `omlx` the key is still sent to the oMLX upstream (`Authorization: Bearer`
on the `/v1/models` read).

The tests run the real `smoke.main` with a one-provider config, the fake CLI from
`tests/omlx_pin`, and `smoke.OMLX_UPSTREAM` pointed at a separate oMLX fake. They require the
lane to have started (`provider: gpubox` in the output) so a config failure cannot pass them.
Dummy values only; the real oMLX port is forbidden by the same guard as `omlx_pin`.

Base (ab2a898): 2 red, 1 green guard.
