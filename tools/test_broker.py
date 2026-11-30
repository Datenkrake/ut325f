#!/usr/bin/env python3
"""A tiny MQTT broker for the tests: it accepts one client and prints what
it publishes.

    python3 tools/test_broker.py [port]

The broker speaks just enough of MQTT 3.1.1 for the publisher: it sends the
CONNACK, answers PINGREQ and prints every PUBLISH.
"""
import socket
import struct
import sys


def read_remaining_length(sock):
    """The remaining length of a packet."""
    value = 0
    multiplier = 1
    while True:
        byte = sock.recv(1)
        if not byte:
            return None
        value += (byte[0] & 0x7F) * multiplier
        multiplier *= 128
        if not byte[0] & 0x80:
            return value


def encode_remaining_length(length):
    out = bytearray()
    while True:
        byte = length % 128
        length //= 128
        if length:
            byte |= 0x80
        out.append(byte)
        if not length:
            break
    return bytes(out)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18884
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", port))
    server.listen(5)
    print("the test broker listens on 127.0.0.1:%d" % port, flush=True)

    while True:
        conn, _ = server.accept()
        print("a client connected", flush=True)
        try:
            while True:
                header = conn.recv(1)
                if not header:
                    break
                packet_type = header[0] >> 4
                length = read_remaining_length(conn)
                if length is None:
                    break
                payload = b""
                while len(payload) < length:
                    chunk = conn.recv(length - len(payload))
                    if not chunk:
                        break
                    payload += chunk

                if packet_type == 1:  # CONNECT
                    conn.send(b"\x20\x02\x00\x00")
                elif packet_type == 3:  # PUBLISH
                    topic_len = struct.unpack(">H", payload[:2])[0]
                    topic = payload[2:2 + topic_len].decode("utf-8", "replace")
                    body = payload[2 + topic_len:]
                    print("PUBLISH %s = %s" % (topic, body.decode("utf-8", "replace")),
                          flush=True)
                elif packet_type == 12:  # PINGREQ
                    conn.send(b"\xd0\x00")
                elif packet_type == 14:  # DISCONNECT
                    break
        except OSError:
            pass
        finally:
            conn.close()
            print("the client disconnected", flush=True)


if __name__ == "__main__":
    main()
