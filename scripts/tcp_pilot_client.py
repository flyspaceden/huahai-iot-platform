"""TLS pilot smoke client. Token is read from a private file, never argv."""

import argparse
import json
import socket
import ssl
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=10011)
    parser.add_argument("--node", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--ca-file")
    parser.add_argument("--packet-file", required=True, help="UTF-8 JSONL; do not put secrets here")
    args = parser.parse_args()
    path = Path(args.token_file)
    if path.stat().st_mode & 0o077:
        parser.error("token file must have private permissions")
    token = path.read_text().strip()
    if not 32 <= len(token) <= 256:
        parser.error("invalid token length")
    context = ssl.create_default_context(cafile=args.ca_file)
    with (
        socket.create_connection((args.host, args.port), timeout=15) as tcp,
        context.wrap_socket(tcp, server_hostname=args.host) as connection,
        connection.makefile("rb") as stream,
    ):
        auth = {"op": "auth", "node_id": args.node, "token": token}
        connection.sendall((json.dumps(auth) + "\n").encode())
        response = json.loads(stream.readline(8192))
        print(json.dumps(response, ensure_ascii=False))
        if response.get("status") != "AUTHENTICATED":
            raise SystemExit(1)
        with Path(args.packet_file).open("rb") as packets:
            for line in packets:
                if not line.endswith(b"\n") or len(line) > 4096:
                    raise SystemExit("packet requires newline and <=4096 bytes")
                connection.sendall(line)
                response = json.loads(stream.readline(8192))
                print(json.dumps(response, ensure_ascii=False))
                if response.get("status") not in {"QUEUED", "DUPLICATE", "ACCEPTED"}:
                    raise SystemExit(1)


if __name__ == "__main__":
    main()
