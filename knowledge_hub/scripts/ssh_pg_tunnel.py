"""本项目PostgreSQL转发；凭据只读取本项目本地忽略文件。"""

import argparse
import json
import select
import socketserver
from pathlib import Path

import paramiko


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--credentials", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.credentials.read_text(encoding="utf-8"))
    client = paramiko.SSHClient()
    client.load_system_host_keys()
    client.set_missing_host_key_policy(paramiko.RejectPolicy())
    client.connect(
        config["ssh_host"], username=config["ssh_user"], password=config["ssh_password"],
        look_for_keys=False, allow_agent=False, timeout=8, auth_timeout=8,
    )
    transport = client.get_transport()
    transport.set_keepalive(30)

    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            channel = None
            try:
                channel = transport.open_channel(
                    "direct-tcpip", ("127.0.0.1", 5432), self.client_address, timeout=8,
                )
                if channel is None:
                    return
                while True:
                    ready, _, _ = select.select([self.request, channel], [], [], 30)
                    if not transport.is_active():
                        break
                    if self.request in ready:
                        data = self.request.recv(65536)
                        if not data:
                            break
                        channel.sendall(data)
                    if channel in ready:
                        data = channel.recv(65536)
                        if not data:
                            break
                        self.request.sendall(data)
            except (OSError, EOFError, paramiko.SSHException):
                # 只关闭本次连接，不输出包含连接凭据的配置或异常参数。
                pass
            finally:
                if channel is not None:
                    channel.close()

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    try:
        with Server(("127.0.0.1", config["local_pg_port"]), Handler) as server:
            server.timeout = 1
            print(f"PostgreSQL tunnel ready on 127.0.0.1:{config['local_pg_port']}", flush=True)
            while transport.is_active():
                server.handle_request()
    finally:
        client.close()


if __name__ == "__main__":
    main()
