"""Malware scan, before any file is opened."""
import socket
import struct

EICAR = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE"


class SignatureScanner:
    """Local stand-in: knows only the standard harmless test signature."""

    def scan(self, data: bytes) -> bool:
        return EICAR not in data


class ClamAv:
    def __init__(self, host: str, port: int):
        self.addr = (host, port)

    def scan(self, data: bytes) -> bool:
        with socket.create_connection(self.addr, timeout=60) as c:
            c.sendall(b"zINSTREAM\0")
            for i in range(0, len(data), 65536):
                chunk = data[i:i + 65536]
                c.sendall(struct.pack("!I", len(chunk)) + chunk)
            c.sendall(struct.pack("!I", 0))
            answer = b""
            while part := c.recv(4096):
                answer += part
                if b"\0" in part:
                    break
        if b"FOUND" in answer:
            return False
        if answer.strip(b"\0\n ").endswith(b"OK"):
            return True
        raise RuntimeError("scanner gave no verdict")  # never treat this as clean
