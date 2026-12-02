#!/usr/bin/env python3
"""
PC <-> Phone bridge (USB debugging / ADB).
Phone app 'USB debugging / ADB (TCP)' mode me START ho. Phir PC pe:

    pip install pyserial
    python adb_bridge.py --com COM4 --baud 9600

Ye `adb forward tcp:5555 tcp:5555` chalata hai, COM4 (virtual pair ka meter side) kholta hai aur
bytes dono taraf pass karta hai. Reader software pair ke doosre port (COM3) se connect rahe.
(Agar reader pyserial hai to seedha  socket://127.0.0.1:5555  bhi use kar sakte ho - bridge nahi chahiye.)
"""
import argparse
import socket
import subprocess
import sys
import threading
import time

import serial


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--com", required=True)
    ap.add_argument("--baud", type=int, default=9600)
    ap.add_argument("--parity", default="N")
    ap.add_argument("--port", type=int, default=5555)
    ap.add_argument("--adb", default="adb")
    ap.add_argument("--no-forward", action="store_true", help="adb forward khud kar chuke ho to")
    a = ap.parse_args()

    if not a.no_forward:
        r = subprocess.run([a.adb, "forward", "tcp:%d" % a.port, "tcp:%d" % a.port], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit("adb forward fail: " + (r.stderr or r.stdout).strip() + "\n(USB debugging ON? `adb devices` me phone dikhe)")
        print("adb forward OK (tcp:%d)" % a.port)

    ser = serial.Serial(a.com, a.baud, bytesize=8, parity=a.parity, stopbits=1, timeout=0.02)
    sock = socket.create_connection(("127.0.0.1", a.port), timeout=5)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    sock.settimeout(0.05)
    print("Bridge chal raha hai: %s <-> phone:%d   (Ctrl+C = band)" % (a.com, a.port))
    stop = threading.Event()

    def sock_to_ser():
        while not stop.is_set():
            try:
                d = sock.recv(256)
                if not d:
                    print("Phone ne connection band kiya (app me START hai?)")
                    stop.set()
                    return
                ser.write(d)
            except socket.timeout:
                pass
            except OSError:
                stop.set()

    t = threading.Thread(target=sock_to_ser, daemon=True)
    t.start()
    try:
        while not stop.is_set():
            d = ser.read(ser.in_waiting or 1)
            if d:
                sock.sendall(d)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        sock.close()
        ser.close()


if __name__ == "__main__":
    main()
