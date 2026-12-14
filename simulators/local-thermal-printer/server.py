#!/usr/bin/env python3
"""Local thermal printer simulator.

Acts like an 80 mm network receipt printer: anything that prints raw ESC/POS to
``<host>:9100`` (IoT box / CUPS ``socket://``, python-escpos, ``nc``...) gets each
receipt rendered as a PNG instead of on paper. The same port serves a web page
showing every receipt, latest on top:

    python3 server.py                     # listen on 0.0.0.0:9100
    open http://127.0.0.1:9100/

One port, two protocols: a connection starting with an HTTP verb is handled as HTTP,
anything else is a raw print job. ``POST /`` with raw ESC/POS as the body prints too.

Each paper cut (``GS V`` / ``ESC i``) starts a new receipt. Receipts are saved in
``receipts/`` (see --receipts-dir) and survive restarts. Requires Pillow; ``qrcode``
is used when installed to draw real QR codes.
"""

import argparse
import base64
import binascii
import json
import re
import socket
import threading
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
except ImportError:
    raise SystemExit("Pillow is required: pip install Pillow")

try:
    import qrcode
except ImportError:
    qrcode = None

HERE = Path(__file__).resolve().parent
STATIC_DIR = HERE / "static"
PAPER_WIDTH = 576  # 80 mm paper at 203 dpi: 48 columns of font A (12x24)
FONT_A = (12, 24, 20)  # cell width, cell height, font size
FONT_B = (9, 17, 15)
LINE_GAP = 6
MARGIN = 16
HTTP_VERBS = (b"GET ", b"POST", b"HEAD", b"PUT ", b"OPTI", b"DELE", b"PATC")
INVERT = bytes(255 - b for b in range(256))
CODEPAGES = {0: "cp437", 2: "cp850", 3: "cp860", 4: "cp863", 5: "cp865", 16: "cp1252",
             17: "cp866", 18: "cp852", 19: "cp858"}
RECEIPT_FILE = re.compile(r"^/receipts/(\d+)\.(png|bin)$")
EPOS_PATH = "/cgi-bin/epos/service.cgi"
EPOS_NS = "{http://www.epson-pos.com/schemas/2011/03/epos-print}"
EPOS_ALIGN = {"left": 0, "center": 1, "right": 2}
EPOS_PRINT_SUCCESS = 2  # ASB_PRINT_SUCCESS; no paper-end or cover-open bits

# Number of argument bytes of the fixed-length commands (unknown ones are assumed to take 1).
ESC_ARGS = {"@": 0, "2": 0, "<": 0, "i": 0, "m": 0, "S": 0, "L": 0, "$": 2, "\\": 2, "c": 2,
            "p": 3, "W": 8}
GS_ARGS = {":": 0, "L": 2, "W": 2, "P": 2, "$": 2, "\\": 2, "^": 3}


@dataclass(frozen=True)
class Style:
    bold: bool = False
    underline: int = 0
    reverse: bool = False
    small: bool = False
    wmul: int = 1
    hmul: int = 1
    codepage: str = "cp437"


@lru_cache(maxsize=None)
def get_font(bold, size):
    names = ["DejaVuSansMono-Bold.ttf", "LiberationMono-Bold.ttf"] if bold else []
    names += ["DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "NotoSansMono-Regular.ttf"]
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def decode_text(raw, codepage):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode(codepage, errors="replace")


def u16(data, i):
    return data[i] | data[i + 1] << 8


class EscPosRenderer:
    """Turns an ESC/POS byte stream into one image per cut receipt."""

    def __init__(self):
        self.style = Style()
        self.align = 0
        self.blocks = []  # (image, align, is_content)
        self.spans = []  # [bytearray, Style]
        self.after_image = False
        self.notes = []
        self.cut = False
        self.graphics = None
        self.qr_data = b""
        self.qr_module = 4
        self.barcode_height = 120
        self.barcode_module = 2
        self.receipts = []  # (image, raw bytes, notes)

    # -- parsing -------------------------------------------------------------------------

    def render(self, data):
        i, n, start = 0, len(data), 0
        while i < n:
            b = data[i]
            if b == 0x0A:
                self._newline()
                i += 1
            elif b == 0x09:
                column = sum(len(span) for span, _style in self.spans)
                self._text(b" " * (8 - column % 8))
                i += 1
            elif b == 0x1B:
                i = self._esc(data, i)
            elif b == 0x1D:
                i = self._gs(data, i)
            elif b == 0x10:
                i = self._dle(data, i)
            elif b == 0x1C:
                i = self._fs(data, i)
            elif b >= 0x20:
                j = i
                while j < n and data[j] >= 0x20:
                    j += 1
                self._text(data[i:j])
                i = j
            else:
                i += 1  # CR, FF, CAN... nothing to draw
            if self.cut:
                self._finish(data[start:i])
                start = i
        self._flush_line()
        self._finish(data[start:], cut=False)
        return self.receipts

    def _esc(self, data, i):
        n = len(data)
        if i + 1 >= n:
            return n
        cmd = chr(data[i + 1])
        if cmd == "*":  # column bit image
            if i + 5 > n:
                return n
            mode, dots = data[i + 2], u16(data, i + 3)
            size = dots * (3 if mode in (32, 33) else 1)
            self._column_image(mode, dots, data[i + 5:i + 5 + size])
            return i + 5 + size
        if cmd == "D":  # tab positions, NUL terminated
            end = data.find(b"\x00", i + 2)
            return n if end < 0 else end + 1
        if cmd == "(":
            return self._skip_len_prefixed(data, i + 3)
        nargs = ESC_ARGS.get(cmd, 1)
        if i + 2 + nargs > n:
            return n
        arg = data[i + 2] if nargs else 0
        if cmd == "@":
            self.style, self.align = Style(), 0
        elif cmd == "!":
            self.style = replace(self.style, small=bool(arg & 1), bold=bool(arg & 8),
                                 hmul=2 if arg & 16 else 1, wmul=2 if arg & 32 else 1,
                                 underline=1 if arg & 128 else 0)
        elif cmd in "EG":
            self.style = replace(self.style, bold=bool(arg & 1))
        elif cmd == "-":
            self.style = replace(self.style, underline=arg % 48)
        elif cmd == "M":
            self.style = replace(self.style, small=arg in (1, 49))
        elif cmd == "t":
            self.style = replace(self.style, codepage=CODEPAGES.get(arg, "cp437"))
        elif cmd == "a":
            self.align = arg % 48 if arg % 48 <= 2 else 0
        elif cmd == "d":
            self._flush_line()
            for _ in range(arg):
                self._blank(FONT_A[1] + LINE_GAP)
        elif cmd == "J":
            self._flush_line()
            self._blank(arg)
        elif cmd in "im":
            self.cut = True
        elif cmd == "p":
            self.notes.append("cash drawer opened")
        return i + 2 + nargs

    def _gs(self, data, i):
        n = len(data)
        if i + 1 >= n:
            return n
        cmd = chr(data[i + 1])
        if cmd == "V":  # cut
            if i + 2 >= n:
                return n
            self.cut = True
            return i + (4 if data[i + 2] in (65, 66, 97, 98, 103, 104) else 3)
        if cmd == "v":  # GS v 0 raster image
            if i + 8 > n:
                return n
            mode, xbytes, height = data[i + 3], u16(data, i + 4), u16(data, i + 6)
            size = xbytes * height
            self._image_block(self._raster(data[i + 8:i + 8 + size], xbytes * 8, height), mode)
            return i + 8 + size
        if cmd == "(":
            if i + 5 > n:
                return n
            end = i + 5 + u16(data, i + 3)
            params = data[i + 5:end]
            if data[i + 2] == ord("L"):
                self._graphics(params)
            elif data[i + 2] == ord("k"):
                self._qr(params)
            return end
        if cmd == "8":  # GS 8 L: graphics with a 4-byte length
            if i + 7 > n:
                return n
            end = i + 7 + int.from_bytes(data[i + 3:i + 7], "little")
            if data[i + 2] == ord("L"):
                self._graphics(data[i + 7:end])
            return end
        if cmd == "k":  # barcode
            if i + 3 > n:
                return n
            kind = data[i + 2]
            if kind <= 6:
                end = data.find(b"\x00", i + 3)
                end = n if end < 0 else end
                self._barcode(data[i + 3:end])
                return end + 1
            length = data[i + 3] if i + 3 < n else 0
            self._barcode(data[i + 4:i + 4 + length])
            return i + 4 + length
        if cmd == "*":  # define downloaded bit image
            if i + 4 > n:
                return n
            return i + 4 + data[i + 2] * data[i + 3] * 8
        nargs = GS_ARGS.get(cmd, 1)
        if i + 2 + nargs > n:
            return n
        arg = data[i + 2] if nargs else 0
        if cmd == "!":
            self.style = replace(self.style, wmul=(arg >> 4 & 7) + 1, hmul=(arg & 7) + 1)
        elif cmd == "B":
            self.style = replace(self.style, reverse=bool(arg & 1))
        elif cmd == "h":
            self.barcode_height = max(arg, 20)
        elif cmd == "w":
            self.barcode_module = max(1, min(arg, 6))
        return i + 2 + nargs

    def _dle(self, data, i):
        if i + 1 >= len(data):
            return len(data)
        return i + {0x04: 3, 0x05: 3, 0x14: 5}.get(data[i + 1], 2)

    def _fs(self, data, i):
        if i + 1 >= len(data):
            return len(data)
        cmd = chr(data[i + 1])
        if cmd == "(":
            return self._skip_len_prefixed(data, i + 3)
        return i + {"&": 2, ".": 2, "p": 4, "S": 4}.get(cmd, 3)

    def _skip_len_prefixed(self, data, i):
        return len(data) if i + 2 > len(data) else i + 2 + u16(data, i)

    # -- graphics commands ---------------------------------------------------------------

    def _graphics(self, params):
        """GS ( L / GS 8 L: store (fn 112) then print (fn 50) a raster graphic."""
        if len(params) < 2:
            return
        fn = params[1]
        if fn in (112, 67) and len(params) >= 10:
            scale_x, scale_y = params[3], params[4]
            width, height = u16(params, 6), u16(params, 8)
            image = self._raster(params[10:], width, height)
            if scale_x == 2 or scale_y == 2:
                image = image.resize((width * scale_x, height * scale_y), Image.NEAREST)
            self.graphics = image
        elif fn in (50, 2) and self.graphics is not None:
            self._image_block(self.graphics)

    def _qr(self, params):
        if len(params) < 3 or params[0] != 49:  # cn 49 = QR code
            return
        fn = params[1]
        if fn == 67 and len(params) >= 3:
            self.qr_module = max(1, min(params[2], 16))
        elif fn == 80:
            self.qr_data = bytes(params[3:])
        elif fn == 81 and self.qr_data:
            self._image_block(self._qr_image(decode_text(self.qr_data, "cp437")))

    def _qr_image(self, text):
        if qrcode:
            code = qrcode.QRCode(border=1, box_size=self.qr_module)
            code.add_data(text)
            code.make(fit=True)
            return code.make_image().convert("L")
        image = Image.new("L", (200, 200), 255)
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 199, 199), outline=0, width=4)
        draw.text((100, 80), "QR", font=get_font(True, 40), fill=0, anchor="mm")
        draw.text((100, 140), text[:22], font=get_font(False, 13), fill=0, anchor="mm")
        return image

    def _barcode(self, payload):
        text = decode_text(bytes(payload), "cp437")
        if text[:1] == "{":  # CODE128 code set prefix
            text = text[2:]
        bits = "".join(f"{ord(c) & 0xFF:08b}" for c in text) or "0"
        module = max(1, min(self.barcode_module, PAPER_WIDTH // (len(bits) + 20)))
        width = (len(bits) + 20) * module
        height = min(self.barcode_height, 160)
        image = Image.new("L", (width, height + 26), 255)
        draw = ImageDraw.Draw(image)
        for x, bit in enumerate("101" + bits + "101"):
            if bit == "1":
                left = (x + 7) * module
                draw.rectangle((left, 0, left + module - 1, height), fill=0)
        draw.text((width // 2, height + 14), text, font=get_font(False, 16), fill=0, anchor="mm")
        self._image_block(image)

    def _column_image(self, mode, dots, payload):
        bytes_per_column = 3 if mode in (32, 33) else 1
        height = bytes_per_column * 8
        image = Image.new("L", (dots, height), 255)
        pixels = image.load()
        for x in range(min(dots, len(payload) // bytes_per_column)):
            for b in range(bytes_per_column):
                byte = payload[x * bytes_per_column + b]
                for bit in range(8):
                    if byte & (0x80 >> bit):
                        pixels[x, b * 8 + bit] = 0
        scale_x = 2 if mode in (0, 32) else 1
        scale_y = 3 if mode in (0, 1) else 1
        if scale_x > 1 or scale_y > 1:
            image = image.resize((dots * scale_x, height * scale_y), Image.NEAREST)
        self._image_block(image)
        self.after_image = True  # stripes are stacked by the LF that follows each of them

    @staticmethod
    def _raster(payload, width, height):
        stride = (width + 7) // 8
        payload = bytes(payload[:stride * height]).ljust(stride * height, b"\x00")
        image = Image.frombytes("1", (stride * 8, height), payload.translate(INVERT)).convert("L")
        return image.crop((0, 0, width, height)) if width != stride * 8 else image

    def _image_block(self, image, mode=0):
        mode %= 48  # GS v 0 m: 1 double width, 2 double height, 3 both
        if mode in (1, 2, 3):
            scale_x, scale_y = (2 if mode & 1 else 1), (2 if mode & 2 else 1)
            image = image.resize((image.width * scale_x, image.height * scale_y), Image.NEAREST)
        self._flush_line()
        self.blocks.append((image, self.align, True))

    # -- text ----------------------------------------------------------------------------

    def _text(self, raw):
        if self.spans and self.spans[-1][1] == self.style:
            self.spans[-1][0].extend(raw)
        else:
            self.spans.append([bytearray(raw), self.style])

    def _newline(self):
        if self.spans:
            self._flush_line()
        elif self.after_image:
            self.after_image = False
        else:
            self._blank(FONT_A[1] * self.style.hmul + LINE_GAP)

    def _blank(self, height):
        if height > 0:
            self.blocks.append((Image.new("L", (1, height), 255), 0, False))

    def _flush_line(self):
        if not self.spans:
            return
        images = [self._render_span(decode_text(bytes(raw), style.codepage), style)
                  for raw, style in self.spans]
        self.spans = []
        self.after_image = False
        width = sum(image.width for image in images)
        height = max(image.height for image in images) + LINE_GAP
        line = Image.new("L", (width, height), 255)
        x = 0
        for image in images:
            line.paste(image, (x, height - image.height))
            x += image.width
        self.blocks.append((line, self.align, True))

    @staticmethod
    def _render_span(text, style):
        cell_w, cell_h, size = FONT_B if style.small else FONT_A
        font = get_font(style.bold, size)
        image = Image.new("L", (max(len(text), 1) * cell_w, cell_h), 255)
        draw = ImageDraw.Draw(image)
        for col, char in enumerate(text):
            if char != " ":
                draw.text((col * cell_w + cell_w / 2, cell_h / 2), char, font=font, fill=0, anchor="mm")
        if style.underline:
            draw.line((0, cell_h - 2, image.width, cell_h - 2), fill=0, width=style.underline)
        if style.reverse:
            image = ImageOps.invert(image)
        if style.wmul > 1 or style.hmul > 1:
            image = image.resize((image.width * style.wmul, cell_h * style.hmul), Image.NEAREST)
        return image

    # -- output --------------------------------------------------------------------------

    def _finish(self, raw, cut=True):
        self.cut = False
        blocks, notes = self.blocks, self.notes
        self.blocks, self.notes = [], []
        if not any(is_content for _image, _align, is_content in blocks):
            return
        width = max([PAPER_WIDTH] + [image.width for image, _align, _content in blocks])
        height = sum(image.height for image, _align, _content in blocks) + 2 * MARGIN
        receipt = Image.new("L", (width + 2 * MARGIN, height), 255)
        y = MARGIN
        for image, align, _content in blocks:
            x = MARGIN + (0, (width - image.width) // 2, width - image.width)[align]
            receipt.paste(image, (x, y))
            y += image.height
        if not cut:
            notes.append("no cut")
        self.receipts.append((receipt, bytes(raw), notes))


def sample_job():
    """A test receipt exercising text styles, raster image, QR code, barcode and cut."""
    esc, gs = b"\x1b", b"\x1d"
    now = datetime.now()

    def row(left, right, width=48):
        return f"{left:<{width - len(right)}}{right}\n".encode()

    logo_w, logo_h = 96, 48
    logo = bytes((0xFF if (x // 2 + y // 16) % 2 == 0 else 0x00)
                 for y in range(logo_h) for x in range(logo_w // 8))
    qr = b"https://www.odoo.com/app/point-of-sale"
    items = [("Large Desk", 1, 299.00), ("Office Chair", 2, 120.50), ("Desk Lamp", 3, 19.90)]
    total = sum(qty * price for _name, qty, price in items)

    job = esc + b"@" + esc + b"a\x01"
    job += gs + b"v0\x00" + bytes([logo_w // 8, 0, logo_h, 0]) + logo + b"\n"
    job += gs + b"!\x11" + b"LOCAL PRINTER\n" + gs + b"!\x00"
    job += b"Test receipt\n" + now.strftime("%Y-%m-%d %H:%M:%S").encode() + b"\n\n"
    job += esc + b"a\x00" + esc + b"E\x01" + row("Item", "Amount") + esc + b"E\x00"
    job += b"-" * 48 + b"\n"
    for name, qty, price in items:
        job += row(f"{qty} x {name}", f"{qty * price:.2f}")
    job += b"-" * 48 + b"\n"
    job += esc + b"!\x30" + row("TOTAL", f"{total:.2f}", 24) + esc + b"!\x00"
    job += row("Cash", f"{total + 0.60:.2f}") + row("Change", "0.60") + b"\n"
    job += esc + b"a\x01" + gs + b"B\x01" + b" THANK YOU! \n" + gs + b"B\x00" + b"\n"
    job += gs + b"(k\x03\x00\x31\x43\x06"
    job += gs + b"(k" + (len(qr) + 3).to_bytes(2, "little") + b"\x31\x50\x30" + qr
    job += gs + b"(k\x03\x00\x31\x51\x30" + b"\n"
    job += gs + b"h\x50" + gs + b"k\x49\x0e{BTEST-0001234" + b"\n"
    job += esc + b"d\x03" + gs + b"V\x42\x00"
    return job


def epos_response(success=True, code="", status=EPOS_PRINT_SUCCESS):
    """SOAP answer read by point_of_sale's EpsonPrinter: <response success code status>."""
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
        f'<response success="{"true" if success else "false"}" code="{code}" status="{status}" battery="0" '
        'xmlns="http://www.epson-pos.com/schemas/2011/03/epos-print"/>'
        '</s:Body></s:Envelope>'
    ).encode()


def epos_image(element):
    """Decode an ePOS <image>: base64 of a 1-bit raster (1 = black) packed as one continuous bit stream."""
    width, height = int(element.get("width")), int(element.get("height"))
    payload = base64.b64decode("".join((element.text or "").split()))
    if width % 8 == 0:
        return EscPosRenderer._raster(payload, width, height)
    payload = payload.ljust((width * height + 7) // 8, b"\x00")
    stream = Image.frombytes("1", (len(payload) * 8, 1), payload.translate(INVERT))
    image = Image.new("1", (width, height), 1)
    for y in range(height):  # rows are not byte aligned when the width isn't a multiple of 8
        image.paste(stream.crop((y * width, 0, (y + 1) * width, 1)), (0, y))
    return image.convert("L")


def epos_to_escpos(body):
    """Translate an ePOS-Print XML document into ESC/POS so EscPosRenderer can draw it."""
    root = ElementTree.fromstring(body)
    document = root if root.tag == f"{EPOS_NS}epos-print" else root.find(f".//{EPOS_NS}epos-print")
    if document is None:
        raise ValueError("no <epos-print> element")
    job, notes = bytearray(b"\x1b@"), []
    size = [1, 1]
    for element in document:
        tag, attrs = element.tag.replace(EPOS_NS, ""), element.attrib
        if "align" in attrs:
            job += b"\x1ba" + bytes([EPOS_ALIGN.get(attrs["align"], 0)])
        if tag == "image":
            decoded = epos_image(element)
            stride = (decoded.width + 7) // 8
            image = Image.new("L", (stride * 8, decoded.height), 255)  # white row padding
            image.paste(decoded, (0, 0))
            image = image.convert("1", dither=Image.Dither.NONE)
            job += (b"\x1dv0\x00" + stride.to_bytes(2, "little") + image.height.to_bytes(2, "little")
                    + image.tobytes().translate(INVERT))
        elif tag == "text":
            if "em" in attrs:
                job += b"\x1bE" + bytes([attrs["em"] == "true"])
            if "ul" in attrs:
                job += b"\x1b-" + bytes([attrs["ul"] == "true"])
            if "reverse" in attrs:
                job += b"\x1dB" + bytes([attrs["reverse"] == "true"])
            if "dw" in attrs:
                size[0] = 2 if attrs["dw"] == "true" else 1
            if "dh" in attrs:
                size[1] = 2 if attrs["dh"] == "true" else 1
            size = [int(attrs.get("width", size[0])), int(attrs.get("height", size[1]))]
            job += b"\x1d!" + bytes([(min(size[0], 8) - 1) << 4 | (min(size[1], 8) - 1)])
            job += (element.text or "").encode()
        elif tag == "feed":
            if "line" in attrs:
                job += b"\x1bd" + bytes([min(int(attrs["line"]), 255)])
            elif "unit" in attrs:
                job += b"\x1bJ" + bytes([min(int(attrs["unit"]), 255)])
            else:
                job += b"\n"
        elif tag == "cut":
            job += b"\x1dVB\x00"
        elif tag == "pulse":
            job += b"\x1bp\x00\x19\xfa"
        else:
            notes.append(f"<{tag}> not rendered")
    return bytes(job), notes


class ReceiptStore:
    def __init__(self, directory, keep):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.keep = keep
        self.lock = threading.Lock()
        self.entries = []
        for meta_file in sorted(self.directory.glob("*.json")):
            try:
                self.entries.append(json.loads(meta_file.read_text()))
            except (OSError, ValueError):
                continue
        self.entries.sort(key=lambda entry: entry["id"])
        self.next_id = self.entries[-1]["id"] + 1 if self.entries else 1

    def add(self, image, raw, source, notes):
        buffer = BytesIO()
        image.save(buffer, "PNG", optimize=True)
        with self.lock:
            entry = {
                "id": self.next_id,
                "time": datetime.now().isoformat(timespec="seconds"),
                "source": source,
                "bytes": len(raw),
                "width": image.width,
                "height": image.height,
                "notes": notes,
            }
            self.next_id += 1
            stem = self.directory / f"{entry['id']:06d}"
            stem.with_suffix(".png").write_bytes(buffer.getvalue())
            stem.with_suffix(".bin").write_bytes(raw)
            stem.with_suffix(".json").write_text(json.dumps(entry))
            self.entries.append(entry)
            while len(self.entries) > self.keep:
                self._delete_files(self.entries.pop(0)["id"])
        return entry

    def list(self, after=0):
        with self.lock:
            return [entry for entry in reversed(self.entries) if entry["id"] > after]

    def file(self, receipt_id, suffix):
        path = self.directory / f"{receipt_id:06d}.{suffix}"
        return path.read_bytes() if path.is_file() else None

    def clear(self):
        with self.lock:
            for entry in self.entries:
                self._delete_files(entry["id"])
            self.entries = []

    def _delete_files(self, receipt_id):
        for suffix in ("png", "bin", "json"):
            (self.directory / f"{receipt_id:06d}.{suffix}").unlink(missing_ok=True)


class PrinterServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, store, idle_timeout, quiet):
        super().__init__(address, Handler)
        self.store = store
        self.idle_timeout = idle_timeout
        self.quiet = quiet

    def print_job(self, raw, source, original=None, extra_notes=()):
        """``original``: request body stored instead of ``raw`` (ePOS XML translated to ESC/POS)."""
        try:
            receipts = EscPosRenderer().render(raw)
        except Exception as error:  # a malformed job must not kill the connection thread
            print(f"[printer] failed to render {len(raw)} bytes from {source}: {error!r}", flush=True)
            return []
        entries = [self.store.add(image, chunk if original is None else original, source, [*extra_notes, *notes])
                   for image, chunk, notes in receipts]
        print(f"[printer] {len(raw)} bytes from {source} -> "
              f"{len(entries)} receipt(s) {[entry['id'] for entry in entries]}", flush=True)
        return entries


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalThermalPrinter/1.0"

    def handle(self):
        sock = self.request
        sock.settimeout(self.server.idle_timeout * 4)
        try:
            head = sock.recv(4, socket.MSG_PEEK)
        except OSError:
            return
        if not head:
            return
        if head in HTTP_VERBS:
            sock.settimeout(30)
            return super().handle()
        self._handle_raw(sock)

    def _handle_raw(self, sock):
        """Raw port-9100 print job: read until the client closes or stays idle."""
        source = self.client_address[0]
        buffer = bytearray()
        idle_rounds = 0
        sock.settimeout(self.server.idle_timeout)
        while True:
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                if buffer:
                    self.server.print_job(bytes(buffer), source)
                    buffer.clear()
                idle_rounds += 1
                if idle_rounds * self.server.idle_timeout > 60:
                    break
                continue
            except OSError:
                break
            if not chunk:
                break
            idle_rounds = 0
            if not buffer and chunk.startswith(b"\x10\x04"):
                try:  # real-time status request: online, no error
                    sock.sendall(b"\x12" * chunk.count(b"\x10\x04"))
                except OSError:
                    break
            buffer += chunk
        if buffer:
            self.server.print_job(bytes(buffer), source)

    # -- HTTP ----------------------------------------------------------------------------

    def log_message(self, fmt, *args):
        if not self.server.quiet and not self.path.startswith("/api/receipts"):
            super().log_message(fmt, *args)

    def _send(self, body, content_type="application/json", status=HTTPStatus.OK):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html"):
            return self._send((STATIC_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/receipts":
            after = int((parse_qs(url.query).get("after") or ["0"])[0] or 0)
            return self._send({"receipts": self.server.store.list(after)})
        if url.path == "/api/status":
            return self._send({"status": "running", "receipts": len(self.server.store.list())})
        match = RECEIPT_FILE.match(url.path)
        if match:
            content = self.server.store.file(int(match[1]), match[2])
            if content is not None:
                content_type = "image/png" if match[2] == "png" else "application/octet-stream"
                return self._send(content, content_type)
        self._send({"error": "not found"}, status=HTTPStatus.NOT_FOUND)

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == EPOS_PATH:
            return self._epos_print()
        if path == "/api/test":
            raw = sample_job()
        elif path == "/api/clear":
            self.server.store.clear()
            return self._send({"status": "cleared"})
        elif path in ("/", "/print"):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        else:
            return self._send({"error": "not found"}, status=HTTPStatus.NOT_FOUND)
        entries = self.server.print_job(raw, self.client_address[0])
        self._send({"status": "received", "bytes": len(raw), "receipts": [e["id"] for e in entries]})

    def _epos_print(self):
        """Epson ePOS-Print endpoint, as called by point_of_sale's EpsonPrinter."""
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        content_type = "text/xml; charset=utf-8"
        source = self.client_address[0]
        devid = (parse_qs(urlsplit(self.path).query).get("devid") or [""])[0]
        if devid != "local_printer":
            return self._send(epos_response(False, "DeviceNotFound", 0), content_type)
        try:
            job, notes = epos_to_escpos(body)
        except (ElementTree.ParseError, ValueError, binascii.Error) as error:
            print(f"[printer] invalid ePOS request from {source}: {error}", flush=True)
            return self._send(epos_response(False, "SchemaError", 0), content_type)
        self.server.print_job(job, source, original=body, extra_notes=["ePOS", *notes])
        self._send(epos_response(), content_type)

    def do_DELETE(self):
        if urlsplit(self.path).path == "/api/receipts":
            self.server.store.clear()
            return self._send({"status": "cleared"})
        self._send({"error": "not found"}, status=HTTPStatus.NOT_FOUND)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=9100)
    parser.add_argument("--receipts-dir", default=str(HERE / "receipts"))
    parser.add_argument("--keep", type=int, default=200, help="number of receipts kept (oldest are deleted)")
    parser.add_argument("--idle-timeout", type=float, default=1.5,
                        help="seconds of silence that end a raw job on a connection left open")
    parser.add_argument("--quiet", action="store_true", help="no HTTP request log")
    parser.add_argument("--epos-port", type=int,
                        help="also listen on this port (e.g. 80, needs root) so the ePOS printer IP can be plain 127.0.0.1")
    args = parser.parse_args()

    store = ReceiptStore(args.receipts_dir, args.keep)
    server = PrinterServer((args.host, args.port), store, args.idle_timeout, args.quiet)
    servers = [server]
    print(f"Thermal printer listening on {args.host}:{args.port} (raw ESC/POS + HTTP)")
    if args.epos_port:
        servers.append(PrinterServer((args.host, args.epos_port), store, args.idle_timeout, args.quiet))
        threading.Thread(target=servers[-1].serve_forever, daemon=True).start()
        print(f"Also listening on {args.host}:{args.epos_port}")
    print(f"ePOS: http://127.0.0.1:{args.epos_port or args.port}{EPOS_PATH}?devid=local_printer")
    print(f"Receipts: http://127.0.0.1:{args.port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for running in servers:
            running.server_close()


if __name__ == "__main__":
    main()
