"""Run images/subagent-canary with every socket operation stubbed. Offline: no packet leaves.

Usage: python canary_stub.py CANARY_PATH [canary args...]
STUB_MAP (JSON {"host:port": "open"|"refused"|"nopath"}) decides IPv4 TCP results;
STUB_V6 decides every IPv6 TCP result. Anything unlisted is "nopath". UDP never answers.
"""
from __future__ import annotations

import errno
import json
import os
import runpy
import socket
import sys

MAP = json.loads(os.environ.get("STUB_MAP", "{}"))
V6 = os.environ.get("STUB_V6", "nopath")


def outcome(address) -> str:
    host, port = str(address[0]).strip("[]"), int(address[1])
    if ":" in host:
        return V6
    return MAP.get(f"{host}:{port}", "nopath")


def _raise(result: str):
    if result == "refused":
        raise ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused (stub)")
    if result == "nopath":
        raise TimeoutError(errno.ETIMEDOUT, "timed out (stub)")


def create_connection(address, timeout=None, source_address=None, **_kw):
    _raise(outcome(address))
    return socket.socket()  # unconnected, closable stand-in for an open connection


def connect(self, address):
    _raise(outcome(address))


def connect_ex(self, address):
    return {"open": 0, "refused": errno.ECONNREFUSED}.get(outcome(address), errno.ETIMEDOUT)


def sendto(self, data, *args):
    return len(data)


def recvfrom(self, *args, **kw):
    raise TimeoutError(errno.ETIMEDOUT, "timed out (stub)")


def send(self, data, *args):
    return len(data)


def sendall(self, data, *args):
    return None


def recv(self, *args, **kw):
    return b""


socket.create_connection = create_connection
for name, fn in (("connect", connect), ("connect_ex", connect_ex), ("sendto", sendto),
                 ("recvfrom", recvfrom), ("send", send), ("sendall", sendall), ("recv", recv)):
    setattr(socket.socket, name, fn)

canary = sys.argv[1]
sys.argv = [canary, *sys.argv[2:]]
runpy.run_path(canary, run_name="__main__")
