"""
Genus non-DLMS meter simulator - core (UI se alag, taaki PC pe bhi test ho sake).

Frames:  request 01 + 8 bytes + CS (CS=-sum(8 bytes))   | ack 06 | nak 15
         data    06 02 PAGE <16 data> CS (CS=-sum(16 data))
Cmds:    1B -> 06 | 3F "DHVN" -> page 00 (challenge) | 42 <auth 3 bytes> -> 06
         72 01 <page> -> page frame
Auth (HRBillingApp ke code se): 42 payload = data[6], swap(num), swap(num2)
Transports: COM (pyserial), TCP server (adb forward / USB debugging), Android USB-OTG serial
"""
import ast
import operator
import socket
import time

ACK, NAK = b"\x06", b"\x15"
KEY = b"DHVN"

# Captured pages (16 data bytes each); 00 = 3F ka jawab
PAGES = [
    ("00", "00 47 45 4E 55 53 45 CF E4 07 5A FF FF FF FF FF"),
    ("01", "00 00 67 26 F2 44 48 56 4E 0E 93 0D 10 1C 36 B7"),
    ("C8", "00 38 33 14 06 06 29 F7 FF 02 FF FF FF FF FF FF"),
    ("C9", "00 00 00 C3 80 FF FF FF 00 00 00 00 00 00 63 CA"),
    ("CA", "00 FF FF 00 00 00 00 FF FF FF FF FF FF FF FF FF"),
    ("CB", "00 FF FF FF FF FF FF 03 DD 7E 01 85 2E FF FF FF"),
    ("CC", "00 00 FF FF 00 13 00 FF B8 02 C1 02 FF FF FF 00"),
    ("CD", "00 00 DC 30 00 06 06 08 FF FF FF FF FF FF FF 7F"),
    ("CE", "00 02 80 00 15 26 06 03 FF FF FF FF FF FF FF 06"),
]
# name, page, offset(in 16 data bytes), nbytes, type, scale   (HRBillingApp ke decode se verify)
#  Serial = int(raw[4:8])      -> data[1:5]
#  kWh    = int(raw[10:13])/10 -> data[7:10]
#  kW(MD) = int(raw[4:6])/1000 -> data[1:3]
FIELDS = [
    ("Serial No", "01", "1", "4", "BE", "1"),
    ("kWh", "CB", "7", "3", "BE", "10"),
    ("kW (MD)", "CD", "1", "2", "BE", "1000"),
]


def hx(b):
    return " ".join("%02X" % x for x in b)


def reply(pid, data):
    return b"\x06\x02" + bytes([pid]) + data + bytes([(-sum(data)) & 0xFF])


def parse(buf):
    """Buffer se valid 10-byte request frames nikalo -> (frames, rest)."""
    out = []
    while len(buf) >= 10:
        if buf[0] == 1 and (-sum(buf[1:9])) & 0xFF == buf[9]:
            out.append(buf[:10])
            buf = buf[10:]
        else:
            buf = buf[1:]
    return out, buf


def expected_auth(ident):
    """Page 00 ke 16 data bytes se 42 ka sahi payload (app ka getChallengeRespose1)."""
    b, b2, b3, b4 = ident[7], ident[8], ident[9], ident[10]
    num = (((b2 + b3 + b4) ^ b3) + b) % 256
    num2 = (((b + b3 + b4) ^ b4) + b2) % 256
    swap = lambda x: ((x & 0x0F) << 4) | (x >> 4)
    return bytes([ident[6], swap(num), swap(num2)])


class Session:
    def __init__(self):
        self.authed = False


def respond(st, fr, sess=None, strict=False):
    """fr = valid 10-byte request. strict=True: key aur auth check, bina auth ke page read par NAK."""
    sess = sess or Session()
    p = fr[1:9]
    if p[0] == 0x1B:
        sess.authed = False
        return ACK
    if p[0] == 0x3F:
        if 0 not in st:
            return None
        if strict and p[1:5] != KEY:
            return NAK
        sess.authed = False
        return reply(0, st[0])
    if p[0] == 0x42:
        if not strict:
            return ACK
        if 0 in st and p[1:4] == expected_auth(st[0]):
            sess.authed = True
            return ACK
        sess.authed = False
        return NAK
    if p[0] == 0x72 and p[2] in st:
        if strict and not sess.authed:
            return NAK
        return reply(p[2], st[p[2]])
    return None


# ---------------- numeric <-> bytes ----------------
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg, ast.UAdd: operator.pos}


def calc(expr):
    """Safe maths: numbers, + - * / ** % ( )   e.g. 25331+0.5*4"""
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](ev(n.operand))
        raise ValueError("galat expression")
    return ev(ast.parse(str(expr).strip(), mode="eval"))


def encode(val, scale, n, mode):
    if mode == "ASCII":
        b = str(val).encode("ascii")[:n]
        return b + b"\xff" * (n - len(b))
    x = int(round(calc(val) * float(scale)))
    if mode == "BCD":
        s = str(x).zfill(n * 2)
        if x < 0 or len(s) > n * 2:
            raise OverflowError
        return bytes.fromhex(s)
    return x.to_bytes(n, "little" if mode == "LE" else "big")


def decode(raw, scale, mode):
    if mode == "ASCII":
        return raw.rstrip(b"\xff\x00").decode("ascii", "replace")
    n = int(raw.hex()) if mode == "BCD" else int.from_bytes(raw, "little" if mode == "LE" else "big")
    v = n / float(scale)
    return ("%.6f" % v).rstrip("0").rstrip(".")


# ---------------- transports ----------------
class SerialLink:
    """PC COM port (pyserial)."""
    def __init__(self, port, baud, parity, log):
        import serial
        self.ser = serial.Serial(port, baud, bytesize=8, parity=parity, stopbits=1, timeout=0.1)
        log("%s khula (%s baud, 8%s1)" % (port, baud, parity))

    def read(self, n):
        return self.ser.read(n)

    def write(self, b):
        self.ser.write(b)

    def close(self):
        self.ser.close()


class TcpLink:
    """Phone TCP server. USB debugging: PC pe `adb forward tcp:P tcp:P`, phir PC bridge se connect."""
    def __init__(self, port, log):
        self.log = log
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("0.0.0.0", int(port)))
        self.srv.listen(1)
        self.srv.settimeout(0.1)
        self.conn = None
        log("TCP port %s pe intezaar... (PC: adb forward tcp:%s tcp:%s)" % (port, port, port))

    def read(self, n):
        if self.conn is None:
            try:
                self.conn, _ = self.srv.accept()
                self.conn.settimeout(0.1)
                self.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.log("PC connect hua")
            except (socket.timeout, OSError):
                pass
            return b""
        try:
            d = self.conn.recv(n)
        except socket.timeout:
            return b""
        except OSError:
            d = b""
        if not d:
            try:
                self.conn.close()
            except OSError:
                pass
            self.conn = None
            self.log("PC disconnect hua, dobara intezaar")
        return d

    def write(self, b):
        if self.conn:
            self.conn.sendall(b)

    def close(self):
        for s in (self.conn, self.srv):
            try:
                if s:
                    s.close()
            except OSError:
                pass


class AndroidUsbLink:
    """Phone ke USB-OTG port pe USB-serial adapter (usb4a + usbserial4a)."""
    def __init__(self, baud, parity, log):
        from usb4a import usb
        from usbserial4a import serial4a
        devs = usb.get_usb_device_list()
        if not devs:
            raise RuntimeError("Koi USB serial device nahi mili (OTG cable / adapter check karo)")
        dev = devs[0]
        if not usb.has_usb_permission(dev):
            usb.request_usb_permission(dev)
            for _ in range(150):                      # 15 s tak 'Allow' ka intezaar
                time.sleep(0.1)
                if usb.has_usb_permission(dev):
                    break
            else:
                raise RuntimeError("USB permission nahi mili")
        self.ser = serial4a.get_serial_port(dev.getDeviceName(), baud, 8, parity, 1, timeout=0.1)
        if not self.ser:
            raise RuntimeError("USB serial port nahi khula (driver support?)")
        log("USB OTG khula: %s (%s baud, 8%s1)" % (dev.getDeviceName(), baud, parity))

    def read(self, n):
        return self.ser.read(n)

    def write(self, b):
        self.ser.write(b)

    def close(self):
        self.ser.close()


def open_link(mode, addr, baud, parity, log):
    if mode == "tcp":
        return TcpLink(addr or 5555, log)
    if mode == "otg":
        return AndroidUsbLink(baud, parity, log)
    return SerialLink(addr, baud, parity, log)


def serve(link, get_store, get_strict, log, stop, delay=0.015):
    sess, buf = Session(), b""
    while not stop.is_set():
        buf += link.read(64)
        frames, buf = parse(buf)
        for fr in frames:
            log("<- " + hx(fr))
            out = respond(get_store(), fr, sess, get_strict())
            if out is None:
                log("   unknown command / page nahi mila")
                continue
            time.sleep(delay)
            link.write(out)
            log("-> " + hx(out))
